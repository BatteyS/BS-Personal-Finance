"""What the page can change: saving uploads, importing them, adding a rule and re-running the rules,
adding, renaming and removing a category of your own, teaching a file, adding an account,
recording a balance, and editing the budget, its tax assumptions and the pay schedule.

dashboard.py calls these; they write files and the database, and compute nothing for display.
"""

from __future__ import annotations

import csv
import functools
import hashlib
import io
import itertools
import os
import threading
import time
import tomllib
import uuid
from collections import Counter
from collections.abc import Iterable
from contextlib import closing, contextmanager, suppress
from datetime import date, datetime
from pathlib import Path

import re

import tomlkit

import budget
import categorize
import config
import db
import desk_send
import formats
import load
import receipts
from load import normalize

# The kinds an account added on the page can be, with how the form words each.
KINDS = {"credit": "a credit card", "cash": "checking or savings", "brokerage": "a brokerage account",
         "retirement": "a retirement account (a 401(k), an IRA)", "hsa": "a health savings account", "loan": "a loan"}
# The kinds a Fidelity account added on the page can be, and the caps a retirement one can count
# toward, with how the form words each.
FIDELITY_KINDS = {"brokerage": "a brokerage account", "retirement": "a retirement account: a 401(k) or an IRA",
                  "hsa": "a health savings account", "cash": "cash management, checking or savings"}
RETIREMENT_CAPS = {"401k": "a 401(k) or 403(b)", "roth": "a Roth IRA", None: "neither: a traditional or rollover IRA"}
# What a first accounts.toml starts with when the page writes it: the pay schedule and no planned
# caps, but none of the example's accounts, which aren't the user's.
FIRST_ACCOUNTS = """# Your accounts, started by the page when you taught it your first file. Add more there, or here
# by hand: accounts.example.toml explains every field, including the caps for a 401(k), Roth IRA
# or HSA and the transfer pairs between your accounts.

# Contributions a year toward each cap: 26 if you're paid every two weeks, 24 twice a month, 12 monthly.
[contributions_per_year]
401k = 26
hsa = 26
roth = 12

[planned]
caps = []
"""
# What a first budget.toml starts with when the page writes it, in place of the example's first
# lines; the example's explanation of the file follows.
FIRST_BUDGET = """# Your budget, started on the page from budget.example.toml, so any amount you haven't changed yet
# is the example's made-up one. Edit it on the page (the Edit switches on the Budget and
# Assumptions & taxes tabs), here by hand, or with `uv run budget.py --interview`.
#
"""


# Streamlit serves every tab from one process, so this keeps two tabs' saves to a file in the data
# folder from reading the same old file and the later one dropping the earlier's change.
WRITE_LOCK = threading.RLock()


def trial_path(path: Path) -> Path:
    """A trial file beside path that no other writer uses at the same moment."""
    return path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.new")


def locked(function):
    """Run a change to a file in the data folder wholly under WRITE_LOCK, from reading the file to
    writing it, so two tabs changing it at once both keep their change."""
    @functools.wraps(function)
    def run(*args, **kwargs):
        with WRITE_LOCK:
            return function(*args, **kwargs)
    return run


def save_upload(name: str, data: bytes, now: datetime | None = None, exports_dir: Path | None = None) -> Path:
    """Keep an uploaded export as EXPORTS_DIR/YYYYMMDD-HHMMSS_<name>, so a bank's reused download
    name never overwrites last month's file. Only the file name from the browser is used."""
    folder = exports_dir or config.EXPORTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = Path(name).name or "export.csv"
    target = folder / f"{stamp}_{base}"
    copy = 2
    while True:
        try:
            with open(target, "xb") as handle:  # "x": made only if no file has the name, so two uploads can't share one
                handle.write(data)
            return target
        except FileExistsError:
            target = folder / f"{stamp}_{copy}_{base}"
            copy += 1


@locked
def rerun_rules() -> Counter[str]:
    """Recategorize every row with the current categories.toml and rules.csv, both read again so a
    hand edit counts; return the count per category. One at a time: a run that read splits.csv before
    another tab saved a split must not write its rows after that tab's. Raises config.CategoriesError or
    categorize.RulesError naming the problem, and then changes nothing."""
    config.reload_categories()
    rules = categorize.read_rules(categorize.ensure_rules_file())
    receipts.ensure_item_rules_file()  # item_rules.csv is read by the rebuild, and a problem in it is listed there
    with closing(db.connect()) as connection:
        return categorize.categorize(connection, rules)


def kept_copy(path: Path) -> Path | None:
    """The upload already saved in EXPORTS_DIR under this file's name with the same bytes, if any."""
    name = re.compile(r"\d{8}-\d{6}_(\d+_)?" + re.escape(path.name))
    if not config.EXPORTS_DIR.is_dir():
        return None
    size, data = path.stat().st_size, path.read_bytes()
    return next((other for other in sorted(config.EXPORTS_DIR.iterdir()) if name.fullmatch(other.name)
                 and other.stat().st_size == size and other.read_bytes() == data), None)


def built_in_layout(institution: str, header: list[str]) -> dict:
    """How the loader reads a Bank of America or Amex file, in the shape of a taught layout: what
    another account's layout starts from when the file turns out to be that account's."""
    return {"name": load.BANK_NAMES[institution], "headers": [formats.header_key(cell) for cell in header if cell.strip()],
            "account": load.BUILT_IN_ACCOUNTS[institution], "date": "date", "amount": "amount",
            "spending_is": "positive" if institution == "amex" else "negative", "debit": None, "credit": None,
            "description": ["description"], "written_with_minus": None, "sign_not_seen": [], "day_first": False}


def read_known(path: Path, layouts: list[dict]) -> tuple[list[list[str]], int, str, dict | None] | None:
    """A CSV's rows, its header row's index, its institution and the taught layout the loader would
    read it with (None for a built-in one); None for a file that isn't a CSV the loader knows."""
    if path.suffix.lower() == ".zip":
        return None
    try:
        text = load.read_text(path)
        if load.ofx.is_ofx(text):
            return None
        rows = load.csv_rows(text)
        index, institution, layout = load.find_header(rows, text, layouts)
    except (OSError, load.LoadError):  # the loader says what is wrong with it
        return None
    return rows, index, institution, layout


def taught_accounts(layouts: list[dict], headers: list[str]) -> set[str]:
    """The accounts with a CSV layout for exactly these columns, in any order."""
    return {layout["account"] for layout in layouts if sorted(layout["headers"]) == sorted(headers)}


def plain_amex_columns(header: list[str]) -> bool:
    """Whether a header has only the columns other banks use too: Amex's plain three, or those and Reference."""
    return {formats.header_key(cell) for cell in header} - {"", "reference"} == load.AMEX_PLAIN_COLUMNS


def mostly_negative(rows: list[list[str]], index: int) -> bool:
    """Whether most amounts under a header are below zero, as spending is in other banks' files. In
    Amex's those are payments and refunds, and a file can hold just one."""
    column = load.column_positions(rows[index])["amount"]
    amounts = [amount for row in rows[index + 1:] if (amount := cell_amount(load.cell(row, column)))]
    return sum(amount < 0 for amount in amounts) * 2 > len(amounts)


def amex_imported() -> bool:
    """Whether any file was imported as Amex's before."""
    with closing(db.connect()) as connection:
        return connection.execute("SELECT 1 FROM imports WHERE institution = 'amex'").fetchone() is not None


def built_in_fits(rows: list[list[str]], index: int, institution: str, known: dict) -> list[str]:
    """The accounts a file with Bank of America's or Amex's columns could be for; empty when there is
    nothing to ask. Those are the built-in reader's own and those of yours like it at the same bank (a
    second checking or savings account, a second card) that have had no file of their own.

    A file with only Amex's plain columns may be another bank's. It is asked about when its amounts are
    mostly negative, or when no Amex file came before it and an account at another bank has had no
    file either. Then every account of yours is one it could be for, less Fidelity's, loans and Bank
    of America checking, whose files never look like this."""
    if institution not in load.BUILT_IN_ACCOUNTS:
        return []
    own, kind, yours = load.BUILT_IN_ACCOUNTS[institution], {"bofa": "cash", "amex": "credit"}[institution], your_accounts()
    own_files = {other["account"] for other in [*known["csv"], *known["ofx"]]}
    others = {key: spec for key, spec in yours.items() if key not in load.BUILT_IN_ACCOUNTS.values()
              and spec["institution"] != "fidelity" and spec["kind"] != "loan"}
    if institution == "amex" and plain_amex_columns(rows[index]):
        no_files_yet = own in yours and not others.keys() <= own_files and not amex_imported()
        if mostly_negative(rows, index) or no_files_yet:
            return [*others, own]
    alike = [key for key, spec in others.items()
             if (spec["institution"], spec["kind"]) == (institution, kind) and key not in own_files]
    return [own, *alike] if alike else []


def accounts_it_fits(path: Path) -> list[str]:
    """The accounts a file in a taught CSV layout could be for, since the file itself never says:
    those of yours taught this layout, those at the same bank that have had no file of their own yet
    (no CSV layout, no OFX match) or whose earlier files had the same columns as one of those (the bank
    changed them, and this account's new files haven't come yet), and Amex or Bank of America checking
    when its own files have these columns, last when it isn't yours yet. A loan exports nothing, and a Fidelity account has files of its own. Empty for any other file."""
    try:
        known = formats.read_formats()
    except formats.FormatsError:  # the loader names the problem
        return []
    layouts = known["csv"]
    found, yours = read_known(path, layouts), your_accounts()
    layout = found[3] if found else None
    if layout is None or layout["account"] not in yours:
        return []
    bank = yours[layout["account"]]["institution"]
    same = taught_accounts(layouts, layout["headers"])
    before = set().union(*(taught_accounts(layouts, other["headers"]) for other in layouts if other["account"] in same))
    built_in = load.BUILT_IN_ACCOUNTS.get(load.detect_institution(set(layout["headers"])))
    own_files = {other["account"] for other in [*layouts, *known["ofx"]]} - before | set(load.BUILT_IN_ACCOUNTS.values())
    fits = [key for key, spec in yours.items() if key in same or key == built_in or (
        spec["institution"] == bank != "fidelity" and spec["kind"] != "loan" and key not in own_files)]
    return fits + [built_in] * (built_in is not None and built_in not in yours)


def accounts_to_ask(path: Path) -> list[str]:
    """The accounts to choose from when nothing in a file settles which one it is for: those its
    taught layout fits (accounts_it_fits), or a built-in reader's file could be for (built_in_fits).
    Empty when there is nothing to ask, and for a file the loader rejects."""
    try:
        known = formats.read_formats()
    except formats.FormatsError:  # the loader names the problem
        return []
    found = read_known(path, known["csv"])
    if found and found[3] is None:
        return built_in_fits(*found[:3], known)
    fits = accounts_it_fits(path)
    return fits if len(fits) > 1 else []


def load_for(path: Path, account: str, imported_at: str) -> dict:
    """Load one file with its taught CSV layout's rows on `account`, whichever account the layout
    names; return its result as load.load_files does. The account's own layout goes first. Amex and
    Bank of America checking are read with no other's, so their own files keep their own signs."""
    try:
        known = formats.read_formats()
        layouts = sorted(known["csv"], key=lambda layout: layout["account"] != account)
        known["csv"] = [{**layout, "account": account} for layout in layouts
                        if layout["account"] == account or account not in load.BUILT_IN_ACCOUNTS.values()]
        with closing(db.connect()) as connection:
            return load.load_file(path, connection, imported_at, known)
    except (formats.FormatsError, load.LoadError) as error:
        return {"file": path.name, "error": str(error)}


def load_or_ask(path: Path, imported_at: str, account: str | None = None) -> dict:
    """Load one file, onto `account` when the page has asked. A file that could be for another
    account (accounts_to_ask) is not loaded: its result has "unknown" "account" and the "accounts" to
    choose from, and the page asks."""
    if account:
        return load_for(path, account, imported_at)
    fits = accounts_to_ask(path)
    if fits:
        return {"file": path.name, "path": str(path), "unknown": "account", "accounts": fits,
                "error": "more than one account could have this file"}
    [result] = load.load_files([path], imported_at=imported_at)
    return result


def import_files(paths: list[Path], account: str | None = None) -> list[dict]:
    """Load saved exports, then recategorize everything; return load's result for each file. With
    `account`, files in a taught CSV layout go to it; without, one that fits several accounts
    waits for an answer (load_or_ask).

    If rules.csv or categories.toml can't be read, the files stay loaded (their new rows show as
    uncategorized) and the error is added as one more result. Positions then go on to
    analyst-desk, if that is set up (desk_send).
    """
    imported_at = datetime.now().astimezone().isoformat(timespec="seconds")  # one run, whatever the number of files
    results = recategorize_after([load_or_ask(path, imported_at, account) for path in paths])
    desk_send.after_import(paths, results)
    open_forms_again(results)
    return results


def without_download_time(path: Path) -> bytes:
    """A file's bytes less Fidelity's "Date downloaded" line, which differs on every download."""
    return re.sub(rb"(?im)^.*date downloaded.*$", b"", path.read_bytes())


def uploaded_before(path: Path) -> bool:
    """Whether another saved upload holds this file's bytes, the download time aside."""
    data = without_download_time(path)
    return any(other != path and other.is_file() and without_download_time(other) == data
               for other in path.parent.iterdir())


def open_forms_again(results: list[dict]) -> None:
    """A positions file uploaded a second time while some of its accounts still aren't yours was most
    likely uploaded to get past the message: mark it as waiting on them, so the page opens the form
    by itself, as Add them does. So is one the inbox had already kept ("kept_before")."""
    for result in results:
        if result.get("skipped") and "path" in result and (
                result.get("kept_before") or uploaded_before(Path(result["path"]))):
            result.update(unknown="fidelity", labels=result["skipped"])


def open_forms_for_skipped_again(results: list[dict], earlier: list[dict]) -> None:
    """The same for an upload that skips an account an earlier import on this page already skipped,
    whatever else differs in it (a later download has other prices). It takes over the key of a
    form open for one of those accounts, so what was typed there stays."""
    seen = {load.normalize(label) for result in earlier for label in result.get("skipped", [])}
    open_forms = [result for result in earlier if result.get("unknown") == "fidelity" and result.get("skipped")]
    for result in results:
        names = set(map(load.normalize, result.get("skipped", [])))
        if not names & seen:
            continue
        result.update(unknown="fidelity", labels=result["skipped"])
        for old in open_forms:
            if names & set(map(load.normalize, old["skipped"])):
                result["form_key"] = old.get("form_key", old["file"])
                open_forms.remove(old)  # two forms must not share a key
                break


def with_waiting_forms(results: list[dict], earlier: list[dict]) -> list[dict]:
    """An upload's results, after the earlier ones that still wait: an open form, or accounts Add them
    offers. The same file uploaded again, once or more, gets no second form: its new result takes the
    old one's place, under the old file's name, so what was typed there stays. One that imports now
    needs no form any more. When another file took a form over (open_forms_for_skipped_again), the
    old one goes back to its offer, so saving that form imports it again too."""
    kept, new = [], list(results)
    for old in earlier:
        if not old.get("unknown") and not old.get("skipped"):
            continue
        key = old.get("form_key", old["file"])
        heir = next((result for result in results if old.get("unknown") and result.get("form_key") == key), None)
        again = sorted((result for result in new if same_upload(old, result)), key=lambda result: result is not heir)
        new = [result for result in new if result not in again[1:] or not result.get("unknown")]
        if again and again[0].get("unknown") and old.get("unknown") and not heir:
            new.remove(again[0])
            old = {**old, **again[0], "file": old["file"], "path": old["path"]}
        elif again and (again[0].get("unknown") or "error" not in again[0]):
            continue
        elif heir:  # a key of its own, since the new file's form has the old one
            old = {name: value for name, value in old.items() if name != "unknown"} | {"form_key": heir["file"]}
        kept.append(old)
    return [*kept, *new]


def same_upload(one: dict, other: dict) -> bool:
    """Whether two results are for saved copies of the same file, the download time aside."""
    first, second = (Path(result.get("path") or config.EXPORTS_DIR / result["file"]) for result in (one, other))
    return first.is_file() and second.is_file() and without_download_time(first) == without_download_time(second)


def recategorize_after(results: list[dict]) -> list[dict]:
    """Re-run the rules after a load, adding a rules.csv or categories.toml problem to the results."""
    try:
        rerun_rules()
    except (categorize.RulesError, config.CategoriesError) as error:
        name = config.CATEGORIES_PATH.name if isinstance(error, config.CategoriesError) else "rules.csv"
        results.append({"file": name, "error": f"{error}. The files were loaded; fix it and click Re-run rules."})
    return results


# ---------------------------------------------------------------- the inbox

# What the inbox picks up: the uploader's file types.
INBOX_SUFFIXES = {".csv", ".ofx", ".qfx", ".zip"}  # a zip is an Amazon order history
# A file changed this recently may still be downloading or copying; it waits for the next check.
INBOX_SETTLE_SECONDS = 5
# A lock older than this was left by an import that died; it is taken over.
INBOX_LOCK_SECONDS = 600
LOCK_NAME = ".importing"
# A claim on a lock older than this was left by a session that died removing it; the next number is taken.
TAKEOVER_GUARD_SECONDS = 30
HELD = "held"  # files the page couldn't import by itself, each with <name>.why.txt beside it


def changed_at(status: os.stat_result, moment: float) -> float:
    """When a file was last written, as far as the inbox can tell: the later of its modified time,
    which a copy may carry over from the original (so a file still copying can look old), and its
    change time, which the file system sets itself as it is written (on Windows, when it was made).
    A time more than a minute ahead of this clock is from another machine's clock, and is passed over."""
    times = [stamp for stamp in (status.st_mtime, status.st_ctime) if stamp <= moment + 60]
    return max(times, default=moment - INBOX_SETTLE_SECONDS)


def inbox_files(inbox: Path | None = None, now: float | None = None, settled: Iterable[str] = ()) -> list[Path]:
    """The files waiting in the inbox, by name: the uploader's types only, never a hidden file (the
    lock, .DS_Store, the ._ files a Mac leaves on a network share), and never one still being written
    or still empty (Firefox makes the final name empty while it downloads into a .part file). Names
    in `settled` are known to be whole (held files just put back) and are taken at once."""
    folder = inbox or config.INBOX_DIR
    if not folder.is_dir():
        return []
    moment = time.time() if now is None else now
    waiting = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []  # a folder the page can't read counts as empty; one it can't write says so when checked
    for path in entries:
        try:
            status = path.stat()
            if (path.is_file() and not path.name.startswith(".") and path.suffix.lower() in INBOX_SUFFIXES
                    and status.st_size > 0
                    and (path.name in settled or moment - changed_at(status, moment) >= INBOX_SETTLE_SECONDS)):
                waiting.append(path)  # an empty file is a download that hasn't started writing yet
        except OSError:
            continue  # gone, or not ours to read: the next check sees it again
    return sorted(waiting, key=lambda path: path.name)


def held_files(inbox: Path | None = None) -> list[Path]:
    """Files the inbox set aside, by name."""
    folder = (inbox or config.INBOX_DIR) / HELD
    try:
        return sorted((path for path in folder.iterdir() if path.is_file() and not path.name.startswith(".")
                       and path.suffix.lower() in INBOX_SUFFIXES), key=lambda path: path.name)
    except OSError:  # none held yet, or a folder the page can't read
        return []


def free_name(folder: Path, name: str) -> Path:
    """name in folder, or "name (2).csv" and so on when a file already has it: banks reuse a
    download's name month after month, and one file must never take another's place."""
    target, copy = folder / name, 2
    while target.exists():
        target = folder / f"{Path(name).stem} ({copy}){Path(name).suffix}"
        copy += 1
    return target


def create_lock(lock: Path) -> str | None:
    """Create the lock with O_EXCL, so only one session can, and return the token it holds (a time
    and a random id), or None when a lock is already there."""
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None
    written = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {uuid.uuid4().hex}"
    try:
        os.write(handle, written.encode())
    finally:
        os.close(handle)
    return written


def read_lock(lock: Path) -> tuple[str, float]:
    """What tells this lock from every other, and when it was made: its token, or for one whose maker
    died before writing it, its time to the nanosecond. Both come from one open file, so they are of
    the same lock."""
    with open(lock, "rb") as file:
        token, status = file.read(), os.fstat(file.fileno())
    return token.decode("utf-8", errors="replace") or f"no token, made {status.st_mtime_ns}", status.st_mtime


def claims_on(lock: Path, token: str) -> str:
    """How the names of the claims on the lock with this token start: hidden, as the lock is."""
    return f"{lock.name}.{hashlib.sha256(token.encode()).hexdigest()[:32]}."


def claim_lock(lock: Path, token: str) -> Path | None:
    """The one right to remove the lock with this token: a claim file made with O_EXCL, or None when
    another session has it. A claim older than TAKEOVER_GUARD_SECONDS was left by a session that
    died; it stays, and the next number is taken, so two sessions that both find it can't both go on."""
    for number in itertools.count():
        claim = lock.with_name(f"{claims_on(lock, token)}{number}")
        try:
            os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return claim
        except FileExistsError:
            try:
                if time.time() - claim.stat().st_mtime <= TAKEOVER_GUARD_SECONDS:
                    return None
            except OSError:
                return None  # cleared just now: that session is done with the lock


def clear_claims(lock: Path, token: str, others: bool = False) -> None:
    """Remove the claims on the lock with this token, once it is gone; or with `others`, for the
    session that holds it, those on every lock before it."""
    with suppress(OSError):
        for path in lock.parent.glob(f"{lock.name}.*"):
            if path.name.startswith(claims_on(lock, token)) != others:
                with suppress(OSError):
                    path.unlink()


def remove_lock(lock: Path, token: str) -> bool:
    """Remove the lock if it is still the one with this token, whether to release or to take it over,
    and return whether that one is gone. Only the session with the claim on that token removes it,
    after reading the lock again; a token is never used twice, so a late session never removes a
    newer lock, unless it stood still for TAKEOVER_GUARD_SECONDS between making its claim and the
    removing. One that can't be removed (open in another program on Windows, say) stays."""
    claim = claim_lock(lock, token)
    if claim is None:
        return False
    try:
        if read_lock(lock)[0] == token:
            lock.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        with suppress(OSError):
            claim.unlink()  # this session's own, and it is done
        return False
    clear_claims(lock, token)
    return True


def take_over_stale(lock: Path, moment: float) -> str | None:
    """Take over a lock seen to be stale: return the new lock's token, or None when another session
    is doing it, the lock turns out to be fresh, or it can't be read or removed (see remove_lock)."""
    try:
        token, made = read_lock(lock)
    except FileNotFoundError:
        return create_lock(lock)  # released or taken over already: the create decides
    except OSError:
        return None
    if moment - made <= INBOX_LOCK_SECONDS:
        return None  # a fresh lock, made since it was seen as stale: never touched
    return create_lock(lock) if remove_lock(lock, token) else None


@contextmanager
def inbox_lock(inbox: Path, now: float | None = None):
    """Yield True while this import holds the inbox, or False when another does. Created with
    O_EXCL, so two sessions can't both take it. A lock older than INBOX_LOCK_SECONDS, by its
    file's time (a process id means nothing after a container restart), is taken over, one session
    at a time (see take_over_stale). The lock holds a token of its own, and is released only if it
    still does (see remove_lock): one taken over from this session is another's by then, and is left alone."""
    lock = inbox / LOCK_NAME
    moment = time.time() if now is None else now
    written = create_lock(lock)
    if written is None:
        try:
            if moment - lock.stat().st_mtime > INBOX_LOCK_SECONDS:
                written = take_over_stale(lock, moment)
            else:
                written = None
        except FileNotFoundError:
            written = create_lock(lock)  # released just now: one more try
    if written is None:
        yield False
        return
    clear_claims(lock, written, others=True)  # left by sessions that died: the locks they were on are gone
    try:
        yield True
    finally:
        with suppress(OSError):  # left behind, it is taken over once it is INBOX_LOCK_SECONDS old
            remove_lock(lock, written)


def why_held(result: dict) -> str:
    """What the page says about a held file, in its .why.txt. Never the file's own lines, which a
    rejection otherwise quotes."""
    if result.get("skipped"):
        return ("Its other accounts imported; these aren't among yours yet: " + ", ".join(result["skipped"])
                + ". Open the page and click Add them (a form opens at the top of the page), or Try held files again.\n")
    if result.get("unknown") == "account":
        return ("More than one account could have this file: open the page and click Try held files again, "
                "then say there which one it is.\n")
    if result.get("unknown"):
        return "This file needs teaching: open the page and click Try held files again, then teach it there.\n"
    return f"The page couldn't import this file: {result.get('error', 'no reason given')}\n"


def hold(path: Path, reason: str) -> Path:
    """Move an inbox file into inbox/held/, with its reason beside it; return where it went."""
    folder = path.parent / HELD
    folder.mkdir(exist_ok=True)
    target = free_name(folder, path.name)
    path.replace(target)
    target.with_name(target.name + ".why.txt").write_text(reason, encoding="utf-8")
    return target


def release_held(name: str, inbox: Path | None = None) -> None:
    """Forget a held file once it has been taught and imported from its saved copy in exports."""
    folder = (inbox or config.INBOX_DIR) / HELD
    for path in (folder / name, folder / f"{name}.why.txt"):
        path.unlink(missing_ok=True)


def retry_held(inbox: Path | None = None) -> list[str]:
    """Put every held file back in the inbox; return their names there, which import_inbox takes
    as settled (they were whole when they were held)."""
    folder = inbox or config.INBOX_DIR
    names = []
    for path in held_files(folder):
        path.with_name(path.name + ".why.txt").unlink(missing_ok=True)
        target = free_name(folder, path.name)
        path.replace(target)
        names.append(target.name)
    return names


def import_inbox(inbox: Path | None = None, now: float | None = None, settled: Iterable[str] = ()) -> dict:
    """Import every file waiting in the inbox exactly as an upload is imported: saved to
    EXPORTS_DIR under a timestamped name, loaded, then the rules re-run once. A file leaves the
    inbox only after its load returned, so a crash leaves it there for the next check (re-importing
    adds nothing twice). One the loader rejects, or that needs teaching, moves to inbox/held/. A file
    whose copy is already in EXPORTS_DIR (one that couldn't be removed, or a held one tried again) is
    loaded from that copy, not saved again.

    Returns {"busy": True} when another session is importing, else {"busy": False, "results": [...]},
    one result per file as import_files gives, each with "inbox" (its name in the inbox, or in
    held/ once held), "held" True when held, and "inbox_error" when it couldn't be moved or removed
    (it then stays where it was, and the next check tries it again, adding nothing twice).
    Raises OSError when the inbox itself can't be made or locked, a permissions problem the page shows."""
    folder = inbox or config.INBOX_DIR
    folder.mkdir(parents=True, exist_ok=True)
    saved_files: list[Path] = []  # where each was saved, for desk_send
    with inbox_lock(folder, now) as mine:
        if not mine:
            return {"busy": True}
        results: list[dict] = []
        imported_at = datetime.now().astimezone().isoformat(timespec="seconds")  # one run, as one upload is
        for path in inbox_files(folder, now, settled):
            try:
                kept = kept_copy(path)
                saved = kept or save_upload(path.name, path.read_bytes())
                saved_files.append(saved)
                result = load_or_ask(saved, imported_at)
                if kept:
                    result["kept_before"] = True
            except Exception as error:  # noqa: BLE001: one bad file must not stop every check after it
                result = {"file": path.name, "error": f"it couldn't be imported ({type(error).__name__}: {error})"}
            result["inbox"] = path.name
            to_hold = "error" in result or bool(result.get("skipped"))  # a file to teach, or with accounts to add
            try:
                if to_hold:
                    result["inbox"] = hold(path, why_held(result)).name
                    result["held"] = True
                else:
                    path.unlink(missing_ok=True)
            except OSError as error:
                result["inbox_error"] = (f"{path.name} couldn't be {'held' if to_hold else 'removed'} in the inbox "
                                         f"({error.strerror or error}); check the folder's permissions")
            results.append(result)
        if results:
            results = recategorize_after(results)
            desk_send.after_import(saved_files, results)
            open_forms_again(results)
        return {"busy": False, "results": results}


def add_rule(pattern: str, category: str, match: str = "contains", rules_path: Path | None = None,
             examples: list | None = None, account: str | None = None, low: float | None = None,
             high: float | None = None, items: bool = False) -> None:
    """Append one rule to rules.csv, with its conditions (account, and the amount without its sign
    from low to high) where given. It is written under the file's own header, which gains the
    condition columns the first time a rule uses one, so a hand-ordered file stays aligned. The
    whole file is checked first, so a bad rule raises categorize.RulesError and the file is left as
    it was. With examples (the rows the rule is meant for, as rows with description, account and
    amount, or as descriptions alone), a rule that applies to none of them is refused the same way.
    With items, the rule goes to item_rules.csv (or rules_path), whose categories are spending ones only."""
    ensure, read = ((receipts.ensure_item_rules_file, receipts.read_item_rules) if items
                    else (categorize.ensure_rules_file, categorize.read_rules))
    with WRITE_LOCK:
        path = ensure(rules_path)
        current = categorize.read_text(path, categorize.RulesError).read().replace("\r\n", "\n")
        lines = current.splitlines(keepends=True)
        header = next(csv.reader([lines[0]])) if lines else ["pattern", "category", "match"]
        values = {"pattern": pattern.strip(), "category": category, "match": match, "account": account or "",
                  "min": "" if low is None else f"{low:.2f}", "max": "" if high is None else f"{high:.2f}"}
        wanted = [name for name in categorize.CONDITIONS if values[name] and name not in header]
        if wanted or not current.strip():  # an empty file gets its header too
            header = [*header, *wanted]
            head = io.StringIO()
            csv.writer(head, lineterminator="\n").writerow(header)
            lines = [head.getvalue(), *lines[1:]]
        current = "".join(lines)
        if current and not current.endswith("\n"):
            current += "\n"
        line = io.StringIO()
        csv.DictWriter(line, fieldnames=header, lineterminator="\n", extrasaction="ignore").writerow(values)
        trial = trial_path(path)
        trial.write_text((current + line.getvalue()).replace("\n", line_end(path)), encoding="utf-8", newline="")
        try:
            new_rule = read(trial)[-1]
        except categorize.RulesError as error:
            trial.unlink()
            raise categorize.RulesError(str(error).replace(trial.name, path.name)) from None
        if examples and not any(categorize.rule_matches(new_rule, example) for example in examples):
            trial.unlink()
            raise categorize.RulesError(f"{pattern.strip()!r} doesn't match any of this merchant's rows, so nothing would change")
        rows = [example for example in examples or () if isinstance(example, dict)]
        if rows:  # the first rule that matches a row decides it, so one above may take them all
            rules = read(trial)
            first = [next(rule for rule in rules if categorize.rule_matches(rule, row))
                     for row in rows if categorize.rule_matches(new_rule, row)]
            if first and all(rule is not rules[-1] for rule in first):
                ahead = first[0]
                trial.unlink()
                raise categorize.RulesError(
                    f"the rule on line {ahead['line']} of {path.name} ({ahead['pattern']} → {ahead['category']}) comes "
                    f"first and takes these rows, so nothing would change; put the new rule above it in {path.name}")
        trial.replace(path)


def add_item_rules(rows: list[dict], rules_path: Path | None = None) -> dict[str, str]:
    """add_rules for item_rules.csv: one rule per row (merchant, the item's key; pattern, category, match,
    descriptions, and rows of {"description" (the item's name), "account", "amount"} as examples), each
    checked as add_rule checks one, with spending categories only, then the rules re-run once if any
    was saved, which rebuilds the receipts' items. Returns the refusals by key."""
    return add_rules(rows, rules_path, items=True)


def add_rules(rows: list[dict], rules_path: Path | None = None, items: bool = False) -> dict[str, str]:
    """Add one rule per row (merchant, pattern, category, match, descriptions), each checked as
    add_rule checks one, then re-run the rules once if any was saved. Returns the refusals by
    merchant; the other rows are saved all the same. A rerun problem raises as rerun_rules does."""
    config.reload_categories()  # a categories.toml that can't be read stops it here, before any rule is written
    refused: dict[str, str] = {}
    saved = 0
    for row in rows:
        if not row.get("category"):
            refused[row["merchant"]] = "choose a category first"
            continue
        if not (row.get("pattern") or "").strip():
            refused[row["merchant"]] = "type a pattern first"
            continue
        try:
            add_rule(row["pattern"], row["category"], row.get("match") or "contains", rules_path,
                     examples=row.get("rows") or row["descriptions"], account=row.get("account"),
                     low=row.get("min"), high=row.get("max"), items=items)
            saved += 1
        except categorize.RulesError as error:
            refused[row["merchant"]] = str(error)
    if saved:
        rerun_rules()
    return refused


# ---------------------------------------------------------------- categories of your own

CATEGORIES_HEADER = """# Categories of your own, added on the page. You can edit this by hand too, then click Re-run rules.
# A spending category counts as spending (the ring, Budget vs actual, the income statement's
# expenses); an income category counts as income. The built-in categories are in config.py.
"""
# What the page writes after a header it adds.
SUB_NOTE = "# subcategories: a parent = its subcategories, which count toward the parent"
SOURCE_NOTE = "# the bank's own category = the one a new rule is offered"


def category_name(name: str) -> str:
    """A category name as rules.csv and budget.toml spell it: lowercase, single spaces."""
    return " ".join(name.split()).lower()


def kind_of_yours(name: str, yours: dict[str, list[str]]) -> str:
    """Whether one of your categories is spending or income. Raises CategoriesError for a name
    that isn't yours: the built-in categories are the code's, and stay."""
    for kind in config.CATEGORY_KINDS:
        if name in yours[kind]:
            return kind
    raise config.CategoriesError(f"{name!r} isn't one of your categories; the built-in ones can't be changed")


def save_categories(yours: dict[str, list[str]], mappings: dict[str, dict[str, str]] | None = None,
                    subs: dict[str, list[str]] | None = None) -> None:
    """Write your categories to categories.toml through a trial file that must read cleanly, then
    reload them in place, so every picker on the page offers them at once. The file's comments and
    layout are kept, and so are the banks' category mappings and the subcategories in it, unless
    `mappings` adds or changes some, or `subs` replaces them."""
    with WRITE_LOCK:
        write_categories(yours, mappings, subs)


def change_names(table, key: str, names: list[str]) -> None:
    """Change a list of names in a tomlkit table, entry by entry, into `names`, so the comments and
    layout of what stays are kept. A list tomlkit can't change cleanly is written anew, without its comments."""
    def reads_right(array) -> bool:
        try:
            written = tomllib.loads(f"names = {array.as_string()}\n")["names"]
        except tomllib.TOMLDecodeError:
            return False
        return [category_name(name) for name in written] == names

    array = table[key]
    now = [category_name(name) for name in array]
    if len(now) == len(names):
        for index, name in enumerate(names):
            if now[index] != name:
                array[index] = name
    else:
        for index in reversed(range(len(now))):
            if now[index] not in names:
                del array[index]
        new = [name for name in names if name not in now]
        text, last = array.as_string(), array[-1].as_string() if array else ""
        array.extend(new)
        if new and last and not reads_right(array):
            # tomlkit leaves out the comma between a last entry with a comment under it and a new one
            for found in reversed(list(re.finditer(re.escape(last), text))):  # a comment may name the entry too
                array = tomlkit.value("[]")
                with suppress(tomlkit.exceptions.TOMLKitError):
                    array = tomlkit.value(f"{text[:found.end()]},{text[found.end():]}")
                array.extend(new)
                if reads_right(array):
                    table[key] = array
                    return
            array = table[key]
    if not reads_right(array):
        array.clear()
        array.extend(names)


def with_entry(text: str, tables: tuple[str, ...], key: str, value) -> str:
    """categories.toml's text with a key it doesn't have yet, at the top or in a table. It goes on a
    line of its own under the last entry there, so a comment further down stays above what it is
    about; a table that isn't there yet goes at the end; and a file that writes the table another
    way (inline, or as dotted keys) gets it that way. The first of these that reads back right counts."""
    meant = inner = tomllib.loads(text)
    for name in tables:
        inner = inner.setdefault(name, {})
    inner[key] = value
    line = f"{budget.toml_value(key) if tables else key} = {budget.toml_value(value)}\n"

    def under_the_last() -> str:
        document = table = tomlkit.parse(text)
        for name in tables:
            table = table[name]
        entries = [entry for entry in table.values() if tables or not isinstance(entry, dict)]
        if entries or tables:
            (entries[-1] if entries else table).trivia.trail += line
            return tomlkit.dumps(document)
        start = re.search(r"(?m)^[ \t]*\[", text).start()  # only tables: above the first one and its comment
        above, gap, comment = text[:start].rpartition("\n\n")
        return (f"{above}\n{line}\n{comment}" if gap else f"{line}\n{comment}") + text[start:]

    def new_table() -> str:
        return f"{text.rstrip(chr(10))}\n\n[{'.'.join(tables)}]  {SUB_NOTE if tables == ('sub',) else SOURCE_NOTE}\n{line}"

    def tomlkits_way() -> str:
        document = table = tomlkit.parse(text)
        for name in tables:
            if name not in table:
                table[name] = tomlkit.inline_table()
            table = table[name]
        table[key] = tomlkit.value(budget.toml_value(value))
        return tomlkit.dumps(document)

    for way in (under_the_last, new_table, tomlkits_way):
        try:
            written = way()
            if tomllib.loads(written) == meant:
                return written
        except (ValueError, KeyError, AttributeError):  # not TOML, or not a form this way can change
            continue
    raise config.CategoriesError(f"categories.toml is written in a way the page can't add {key!r} to, so nothing was "
                                 "saved. Add it by hand, then click Re-run rules.")


def with_categories(text: str, yours: dict[str, list[str]], mappings: dict[str, dict[str, str]],
                    subs: dict[str, list[str]]) -> str:
    """categories.toml's text changed to hold these categories, mappings and subcategories, keeping
    its comments, its order and the way it writes everything that stays. Names are compared as
    config reads them; of two keys it reads as one name, the last counts, as there."""
    text = text if text.endswith("\n") else text + "\n"
    document = tomlkit.parse(text)
    new: list[tuple] = []  # what isn't there yet: (tables, key, value)
    for kind in config.CATEGORY_KINDS:
        if kind in document:
            change_names(document, kind, yours[kind])
        elif yours[kind]:
            new.append(((), kind, yours[kind]))
    table = document.get("sub", {})
    written, had = {category_name(key): key for key in table}, len(table)
    for top, children in subs.items():
        if top in written:
            change_names(table, written[top], children)
        elif children:
            new.append((("sub",), top, children))
    for key in list(table):
        if not subs.get(category_name(key)) and tomllib.loads(text)["sub"][key]:
            change_names(table, key, [])
            if "#" not in table[key].as_string():  # else the empty list stays, for its comments
                del table[key]
    for bank, entries in mappings.items():
        table = document.get("source_categories", {}).get(bank, {})
        written = {key.strip(): key for key in table}
        for theirs, mine in entries.items():
            if theirs not in written:
                new.append((("source_categories", bank), theirs, mine))
            elif category_name(table[written[theirs]]) != mine:
                budget.set_toml_value(table, written[theirs], mine)
    emptied = had and not document["sub"]
    text = tomlkit.dumps(document)
    if emptied:
        document = tomlkit.parse(text)
        table = document.get("sub")
        if (isinstance(table, tomlkit.items.Table) and not table and "#" not in table.as_string()
                and table.trivia.comment in ("", SUB_NOTE)):  # no comment of yours goes with it
            del document["sub"]
            text = tomlkit.dumps(document)
    for tables, key, value in new:
        text = with_entry(text, tables, key, value)
    return text


def write_categories(yours: dict[str, list[str]], mappings: dict[str, dict[str, str]] | None,
                     subs: dict[str, list[str]] | None = None) -> None:
    """save_categories' work, under its lock. The trial must read back exactly what was meant."""
    path = config.CATEGORIES_PATH
    if mappings is None:
        mappings = config.read_source_categories(path)
    if subs is None:
        subs = config.read_subcategories(path, yours)
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    if not text.strip():
        text = CATEGORIES_HEADER + "".join(f"{kind} = []\n" for kind in config.CATEGORY_KINDS)
    text = with_categories(text, yours, mappings, subs)

    def filled(tables: dict) -> dict:
        return {name: table for name, table in tables.items() if table}

    def check(trial: Path) -> None:
        read = config.read_categories(trial), filled(config.read_source_categories(trial)), config.read_subcategories(trial)
        if read != (yours, filled(mappings), filled(subs)):
            raise config.CategoriesError("categories.toml didn't read back the way the page meant to write it, so nothing "
                                         "was saved. Look it over and make the change again.")

    replace_checked(path, text, check)
    config.reload_categories()


def map_source_category(bank: str, theirs: str, mine: str) -> None:
    """Save that a bank's own category (Amex's "Restaurant-Restaurant") suggests one of yours."""
    with WRITE_LOCK:
        mappings = config.read_source_categories(config.CATEGORIES_PATH)
        mappings.setdefault(bank, {})[theirs.strip()] = category_name(mine)
        save_categories(config.read_categories(config.CATEGORIES_PATH), mappings)


@locked
def add_category(name: str, kind: str) -> str:
    """Add a spending or income category of your own; returns its name as stored. A name that is
    taken, or that a rule couldn't spell, raises CategoriesError and changes nothing."""
    if kind not in config.CATEGORY_KINDS:
        raise config.CategoriesError(f"a category counts as {' or '.join(config.CATEGORY_KINDS)}, not {kind!r}")
    if not category_name(name):
        raise config.CategoriesError("type a name for the new category")
    yours = config.read_categories(config.CATEGORIES_PATH)  # the file as it stands, hand edits included
    yours[kind].append(category_name(name))
    save_categories(yours)
    return category_name(name)


def lines_naming(name: str, path: Path) -> int | None:
    """How many lines of a CSV file of yours (rules, splits or receipts) name a category, whether or
    not they are used; None when the file can't be read, since what it uses can't be told."""
    if not path.exists():
        return 0
    try:
        with categorize.read_text(path, ValueError) as file:
            return sum(category_name(row.get("category") or "") == name for row in csv.DictReader(file))
    except (OSError, ValueError, csv.Error):
        return None


def budget_lines_naming(name: str) -> list[str]:
    """The budget lines whose own `category` is this one. A budget.toml that can't be read is named
    instead, since what it uses can't be told."""
    if not config.BUDGET_PATH.exists():
        return []
    try:
        lines = config.table_list(config.load_toml(config.BUDGET_PATH, ValueError), "line", config.BUDGET_PATH.name, ValueError)
    except ValueError:  # not TOML, not UTF-8, or single brackets
        return [f"in {config.BUDGET_PATH.name}, which can't be read right now"]
    return [str(line.get("item", "?")) for line in lines if category_name(str(line.get("category", ""))) == name]


def category_uses(name: str) -> str:
    """What uses a category or a subcategory (parent/child), in words ("2 rules, the budget line Vet
    and 14 transactions"), or "" when nothing does. Only a category nothing uses is renamed or
    removed, so no rule, budget line, split or row is ever left pointing at a name that is gone. A
    parent's subcategories count as uses of it."""
    uses = []

    def count_lines(path: Path, what: str, where: str = "") -> None:
        found = lines_naming(name, path)
        if found is None:
            uses.append(f"{path.name}, which can't be read right now")
        elif found:
            uses.append(f"{found} {what}{'s' * (found != 1)}{where}")

    children = config.SUBCATEGORIES.get(name, [])
    if children:
        uses.append(f"its subcategor{'ies' if len(children) != 1 else 'y'} {', '.join(children)}")
    count_lines(config.RULES_PATH, "rule")
    count_lines(config.ITEM_RULES_PATH, "item rule")
    lines = budget_lines_naming(name)
    if lines:
        uses.append(f"the budget line{'s' * (len(lines) != 1)} {', '.join(lines)}")
    column = "subcategory" if config.SUB in name else "category"
    with closing(db.connect()) as connection:
        rows = connection.execute(f"SELECT COUNT(*) FROM transactions WHERE {column} = ?", (name,)).fetchone()[0]
    if rows:
        uses.append(f"{rows} transaction{'s' * (rows != 1)}")
    count_lines(config.SPLITS_PATH, "line", " of splits.csv")
    count_lines(config.RECEIPTS_PATH, "line", " of receipts.csv")
    try:
        mappings = config.read_source_categories(config.CATEGORIES_PATH)
    except config.CategoriesError:  # a hand edit gone wrong: keep the category until the file reads again
        mappings = {}
        uses.append("a bank's category in categories.toml, which can't be read")
    for bank, table in mappings.items():
        mapped = [theirs for theirs, mine in table.items() if mine == name]
        if mapped:
            uses.append(f"{load.BANK_NAMES.get(bank, bank)}'s {', '.join(mapped)}")
    return ", ".join(uses[:-1]) + " and " + uses[-1] if len(uses) > 1 else "".join(uses)


def refuse_if_used(name: str, change: str) -> None:
    """Raise CategoriesError when something uses the category, saying what."""
    uses = category_uses(name)
    if uses:
        raise config.CategoriesError(f"{name} is used by {uses}, so it can't be {change}. Move those to another "
                                     "category first (rules.csv, item_rules.csv, splits.csv, receipts.csv and budget.toml), then click Re-run rules.")


@locked
def add_subcategory(parent: str, name: str) -> str:
    """Add a subcategory under a spending or income category, built in or yours; returns its full
    name, parent/child. A name that is taken or can't be spelled raises CategoriesError."""
    top, child = category_name(parent), category_name(name)
    if not child:
        raise config.CategoriesError("type a name for the new subcategory")
    if config.SUB in child:
        raise config.CategoriesError("a subcategory's name can't have a slash; subcategories go one level deep")
    yours = config.read_categories(config.CATEGORIES_PATH)
    subs = config.read_subcategories(config.CATEGORIES_PATH, yours)
    subs.setdefault(top, []).append(child)
    save_categories(yours, subs=subs)  # the check refuses a parent that can't have one, or a name twice
    return f"{top}{config.SUB}{child}"


def subcategory_parts(name: str, subs: dict[str, list[str]]) -> tuple[str, str]:
    """A subcategory's parent and child, or CategoriesError when there is no such subcategory."""
    top, _, child = name.partition(config.SUB)
    if child not in subs.get(top, []):
        raise config.CategoriesError(f"{name!r} isn't a subcategory")
    return top, child


@locked
def rename_category(name: str, new_name: str) -> str:
    """Rename one of your categories, or a subcategory (parent/child, given a new child name), that
    nothing uses yet (a typo just made, say); returns the new name as stored."""
    yours = config.read_categories(config.CATEGORIES_PATH)
    if not category_name(new_name):
        raise config.CategoriesError("type the category's new name")
    if config.SUB in name:
        subs = config.read_subcategories(config.CATEGORIES_PATH, yours)
        top, child = subcategory_parts(name, subs)
        new_child = category_name(new_name).rpartition(config.SUB)[2]
        refuse_if_used(name, "renamed")
        subs[top][subs[top].index(child)] = new_child
        save_categories(yours, subs=subs)
        return f"{top}{config.SUB}{new_child}"
    kind = kind_of_yours(name, yours)
    refuse_if_used(name, "renamed")
    yours[kind][yours[kind].index(name)] = category_name(new_name)
    save_categories(yours)
    return category_name(new_name)


@locked
def remove_category(name: str) -> None:
    """Remove one of your categories, or a subcategory (parent/child), that nothing uses."""
    yours = config.read_categories(config.CATEGORIES_PATH)
    if config.SUB in name:
        subs = config.read_subcategories(config.CATEGORIES_PATH, yours)
        top, child = subcategory_parts(name, subs)
        refuse_if_used(name, "removed")
        subs[top].remove(child)
        save_categories(yours, subs=subs)
        return
    kind = kind_of_yours(name, yours)
    refuse_if_used(name, "removed")
    yours[kind].remove(name)
    save_categories(yours)


# ---------------------------------------------------------------- itemizing a row

def split_lines_spent(row_id: str, splits_path: Path | None = None) -> list[dict]:
    """A row's lines in splits.csv as the Itemize table shows them: category, amount spent (money out
    positive, the opposite of the row's sign) and memo; empty when it isn't itemized or the file
    can't be read."""
    try:
        lines = categorize.read_splits(splits_path).get(row_id, [])
    except categorize.SplitsError:
        return []
    return [{"category": line["category"], "amount": 0.0 if line["amount"] is None else round(-line["amount"], 2) + 0.0,
             "memo": line["memo"]} for line in lines]


def lines_signed(lines: list[dict]) -> list[dict]:
    """Itemize lines typed as amounts spent, signed as rows are (money out negative), for save_split."""
    return [{**line, "amount": round(-float(line["amount"]), 2) + 0.0} for line in lines]


def write_split_file(existing: dict[str, list[dict]], path: Path) -> None:
    """Write splits.csv from {row id: lines} (as read_splits gives them), through a trial file that
    must read cleanly."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=categorize.SPLIT_COLUMNS, lineterminator=line_end(path), extrasaction="ignore")
    writer.writeheader()
    for split_id, split_lines in existing.items():
        for number, entry in enumerate(split_lines, start=1):
            amount = entry.get("raw_amount", "") if entry["amount"] is None else f"{entry['amount']:.2f}"
            writer.writerow({"id": split_id, "line": number, "category": entry["category"],
                             "amount": amount, "memo": entry["memo"]})
    replace_checked(path, out.getvalue(), categorize.read_splits, as_is=True)  # a memo's own line ends stay


def save_split(row_id: str, lines: list[dict], splits_path: Path | None = None) -> None:
    """Itemize one row: replace its lines in splits.csv with `lines` (category, amount signed as the
    row's is, memo), or remove its split when `lines` is empty, then re-run the rules. The split is
    checked against the row first, so one that wouldn't be used raises categorize.SplitsError and
    the file is left as it was. A row has one kind of hand itemizing, so saving a split removes the
    row's typed receipt (its attachment stays on disk). A rerun problem raises as rerun_rules does."""
    with WRITE_LOCK:
        path = splits_path or config.SPLITS_PATH
        existing = categorize.read_splits(path)
        cleaned = [{"line": number, "category": category_name(entry.get("category") or ""),
                    "amount": round(float(entry["amount"]), 2), "memo": (entry.get("memo") or "").strip(),
                    "file_line": number} for number, entry in enumerate(lines, start=1)]
        if cleaned:
            config.reload_categories()
            with closing(db.connect()) as connection:
                found = connection.execute(
                    "SELECT amount, category, date, description FROM transactions WHERE id = ?", (row_id,)).fetchone()
            rows = {} if found is None else {row_id: dict(zip(("amount", "category", "date", "description"), found))}
            _, problems = categorize.check_splits({row_id: cleaned}, rows)
            if problems:
                raise categorize.SplitsError(problems[0]["reason"].replace("splits.csv line", "line"))
            existing[row_id] = cleaned
            if row_id in receipts.read_typed():
                receipts.set_typed(row_id, [])
        else:
            existing.pop(row_id, None)
        write_split_file(existing, path)
    rerun_rules()


def stop_itemizing(row_id: str, splits_path: Path | None = None) -> None:
    """Take a row's hand itemizing away, its split and its typed receipt both, then re-run the rules.
    An attachment file stays in RECEIPTS_DIR, unlinked: the user's files are never deleted. An
    imported receipt isn't touched, and so counts again."""
    with WRITE_LOCK:
        path = splits_path or config.SPLITS_PATH
        existing = categorize.read_splits(path)
        receipts.set_typed(row_id, [])  # first: a receipts.csv that can't be read is refused before anything is written
        if existing.pop(row_id, None) is not None:
            write_split_file(existing, path)
    rerun_rules()


# ---------------------------------------------------------------- moves between your accounts

def write_moves(lines: list[dict]) -> None:
    """Write moves.csv from its lines (as read_moves gives them), through a trial file that must read cleanly."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=categorize.MOVE_COLUMNS, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(lines)
    replace_checked(config.MOVES_PATH, out.getvalue(), categorize.read_moves)


@locked
def mark_move(row_id: str, choice: str | None) -> None:
    """Keep what you chose for one row under Between your accounts (categorize.MINE, OUTSIDE or UNDECIDED), or
    with None take it back, then re-run the rules. A moves.csv that can't be read raises
    categorize.MovesError and is left as it was; a rerun problem raises as rerun_rules does."""
    others = [line for line in categorize.read_moves() if line["id"] != row_id or line["choice"].startswith(categorize.NOT_WITH)]
    write_moves(others + ([{"id": row_id, "choice": choice}] if choice else []))
    rerun_rules()


@locked
def separate_pair(out_id: str, in_id: str) -> None:
    """Never pair these two rows with each other again, and leave both undecided, then re-run the rules. What was
    chosen for them before stays in the file, above this line, for rejoin_pair."""
    write_moves(categorize.read_moves() + [{"id": out_id, "choice": categorize.NOT_WITH + in_id}])
    rerun_rules()


@locked
def rejoin_pair(out_id: str, in_id: str) -> None:
    """Take a separate_pair back, then re-run the rules."""
    said = [(out_id, categorize.NOT_WITH + in_id), (in_id, categorize.NOT_WITH + out_id)]
    write_moves([line for line in categorize.read_moves() if (line["id"], line["choice"]) not in said])
    rerun_rules()


@locked
def categorize_move(row_id: str, category: str, always: bool = False) -> None:
    """Give one row under Between your accounts a category: with `always` by a rule for its text
    (categorize.suggested_pattern), refused when other rows with that text count as moves, else for this row alone, as
    one itemized line. The row is marked UNDECIDED first: a transfer can't be itemized, and the mark tells Undo
    (undo_category) where the category came from. A `transfer` rule marks the row MINE as well, so it is settled.
    Raises as add_rules, save_split and mark_move do."""
    with closing(db.connect()) as connection:
        found = connection.execute("SELECT account, amount, description FROM transactions WHERE id = ?", (row_id,)).fetchone()
        moved = [text for (text,) in connection.execute(
            "SELECT description FROM transactions WHERE category = 'transfer' AND id != ?", (row_id,))]
    if found is None:
        raise categorize.MovesError("that row isn't among the transactions")
    account, amount, description = found
    before = categorize.read_moves()
    if always:
        pattern = categorize.suggested_pattern([description])
        count = sum(pattern in normalize(text) for text in moved)
        if count and category != "transfer":
            raise categorize.RulesError(f"{count} other row{'s' * (count != 1)} with {pattern} in the text count{'s' * (count == 1)} as "
                                        "a move between your accounts, and the rule could change that. Save without Always for this text")
        refused = add_rules([{"merchant": description, "pattern": pattern, "category": category,
                              "descriptions": [description], "rows": [{"description": description, "account": account, "amount": amount}]}])
        if refused:
            raise categorize.RulesError(refused[description])
        if category == "transfer":
            mark_move(row_id, categorize.MINE)
        return
    mark_move(row_id, categorize.UNDECIDED)
    try:
        save_split(row_id, [{"category": category, "amount": amount, "memo": ""}])
    except Exception:
        write_moves(before)
        rerun_rules()
        raise


@locked
def undo_category(row_id: str) -> None:
    """Take back a category categorize_move gave a row for itself alone, as Stop itemizing does, and its mark."""
    stop_itemizing(row_id)
    mark_move(row_id, None)


# ---------------------------------------------------------------- typed receipts

ATTACHMENT_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".tif", ".tiff", ".txt"}
ATTACHMENT_MAX_BYTES = 50 * 1024 * 1024


def save_attachment(row_id: str, name: str, data: bytes) -> str:
    """Keep a PDF or photo attached to a row's receipt in RECEIPTS_DIR and return its file name there:
    the row's id (a short form) and the file's own name, cleaned to plain characters, and never one
    that is already there (free_name). The file is stored and opened from the page, never read.
    Raises ValueError for a type the page won't open, or one over 50 MB."""
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(name.replace("\\", "/")).name).strip(" .") or "receipt"
    suffix = Path(base).suffix.lower()
    if suffix not in ATTACHMENT_SUFFIXES:
        raise ValueError(f"a receipt can be attached as {', '.join(sorted(ATTACHMENT_SUFFIXES))}, not {suffix or 'a file with no type'}")
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValueError("that file is over 50 MB")
    stem = Path(base).stem[:80].strip(" .") or "receipt"
    prefix = re.sub(r"[^A-Za-z0-9]", "", row_id)[:8]
    with WRITE_LOCK:
        config.RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
        target = free_name(config.RECEIPTS_DIR, f"{prefix}-{stem}{suffix}" if prefix else f"{stem}{suffix}")
        target.write_bytes(data)
    assert receipts.safe_attachment_name(target.name)
    return target.name


def dollars_to_cents(value, what: str) -> int:
    """An amount typed in dollars (a number or text) as integer cents. Raises receipts.ReceiptError."""
    cents = receipts.to_cents(str(value if value is not None else ""), what, "the amount")
    if cents is None:
        raise receipts.ReceiptError(f"{what}: type an amount")
    return cents


def save_typed_receipt(row_id: str, lines: list[dict], tax=0, shipping=0, discount=0, attachment: str | None = None) -> None:
    """Itemize one row from a typed receipt: `lines` are its items ({"name", "quantity" optional,
    "amount" in dollars as typed, positive, "category" optional, a spending one}); tax, shipping and
    discount are dollars too, the discount typed positive. Written to receipts.csv, replacing the row's
    old receipt, and the row's split is removed (a row has one kind of hand itemizing); then the rules
    re-run. `attachment` is a name save_attachment returned, linked to the receipt; None keeps the
    link the old receipt had. The receipt is checked against the row first: it must exist and not be a
    transfer, contribution, investment or income row, every item needs a name and an amount, and items plus
    tax and shipping less the discount must equal the row's amount to the cent, else
    receipts.ReceiptError says why and nothing changes. A rerun problem raises as rerun_rules does."""
    with WRITE_LOCK:
        config.reload_categories()
        with closing(db.connect()) as connection:
            found = connection.execute("SELECT amount, category FROM transactions WHERE id = ?", (row_id,)).fetchone()
        if found is None:
            raise receipts.ReceiptError("that row isn't among the transactions")
        if found[1] in config.OTHER_CATEGORIES or found[1] in config.INCOME_CATEGORIES:  # an income category of your own too
            raise receipts.ReceiptError(f"it is a {found[1]} row, which can't be itemized")
        if found[0] >= 0:
            raise receipts.ReceiptError("a receipt itemizes a charge, not a deposit")
        if attachment and not (receipts.safe_attachment_name(attachment) and (config.RECEIPTS_DIR / attachment).is_file()):
            raise receipts.ReceiptError("that attachment isn't in the receipts folder")
        spending = set(config.spending_names())
        items = []
        for number, line in enumerate(lines, start=1):
            name = (line.get("name") or "").strip()
            category = category_name(line.get("category") or "")
            if not name:
                raise receipts.ReceiptError(f"item {number}: type a name")
            if category and category not in spending:
                raise receipts.ReceiptError(f"item {number}: {category!r} isn't a spending category")
            quantity = receipts.to_quantity(str(line.get("quantity") or ""), f"item {number}")
            items.append({"kind": "item", "name": name, "quantity": quantity, "category": category,
                          "cents": dollars_to_cents(line.get("amount"), f"item {number}")})
        extras = {"tax": dollars_to_cents(tax or 0, "the tax"), "shipping": dollars_to_cents(shipping or 0, "the shipping"),
                  "discount": dollars_to_cents(discount or 0, "the discount")}
        if not items:
            raise receipts.ReceiptError("a receipt needs at least one item")
        total = sum(item["cents"] for item in items) + extras["tax"] + extras["shipping"] - extras["discount"]
        row_cents = categorize.cents_of(found[0])
        if total != row_cents:
            raise receipts.ReceiptError(f"the items, tax and shipping less the discount add up to "
                                        f"{receipts.format_cents(total)}, not the row's {receipts.format_cents(row_cents)}")
        old = receipts.read_typed().get(row_id, [])
        link = attachment or next((entry["attachment"] for entry in old if entry["attachment"]), "")
        saved = [*items, *({"kind": kind, "name": "", "quantity": 1, "category": "", "cents": cents}
                           for kind, cents in extras.items() if cents)]
        if link:
            saved[0]["attachment"] = link
        existing = categorize.read_splits()  # before the receipt is written: a file that can't be read stops it
        receipts.set_typed(row_id, saved)
        if existing.pop(row_id, None) is not None:
            write_split_file(existing, config.SPLITS_PATH)
    rerun_rules()


# ---------------------------------------------------------------- teaching a new file

def plain_name(file_name: str) -> list[str]:
    """The words of an uploaded file's name, without the upload stamp, digits or punctuation, for
    the teaching form's first guesses: "20270201-093000_Chase1234_Activity.CSV" gives
    ["Chase", "Activity"]. Digits go, since a bank may put part of an account number there."""
    stem = re.sub(r"^\d{8}-\d{6}_(\d+_)?", "", Path(file_name).stem)
    return re.findall(r"[A-Za-z]+", stem)


def cell_amount(text: str) -> float | None:
    """A cell as a number, or None when it's empty or isn't one."""
    try:
        return load.parse_amount(text, 0)
    except load.LoadError:
        return None


def is_date(text: str) -> bool:
    return load.parse_date(text) is not None


def read_unknown(path: Path) -> dict:
    """What the teaching form shows for a file no layout matches: for a CSV, its header row, its
    first rows and first guesses at each column; for OFX, nothing more than its kind."""
    text = load.read_text(path)
    if load.ofx.is_ofx(text):
        return {"kind": "ofx"}
    rows = list(csv.reader(io.StringIO(text, newline="")))
    index = formats.guess_header(rows, is_date)
    if index is None:
        return {"kind": "csv", "header": None}
    header, below = rows[index], [row for row in rows[index + 1:] if any(cell.strip() for cell in row)]
    return {"kind": "csv", "header": header, "rows": below[:8],
            "suggest": formats.suggest(header, below[:50], is_date, cell_amount)}


def layout_from(fields: dict, header: list[str], account: str) -> dict:
    """A layout in the shape the loader reads, from the teaching form's choices alone (learn_layout
    adds what the file shows)."""
    one_column = fields["mode"] == "amount"
    return {
        "name": fields["name"].strip(), "headers": [formats.header_key(cell) for cell in header if cell.strip()],
        "account": account, "date": fields["date"],
        "amount": fields["amount"] if one_column else None,
        "spending_is": fields["spending_is"] if one_column else None,
        "debit": None if one_column else fields["debit"], "credit": None if one_column else fields["credit"],
        "description": list(fields["description"]),
    }


def rows_under(path: Path, header: list[str]) -> tuple[list[list[str]], int]:
    """A CSV's rows, and the index of this header row among them."""
    rows = list(csv.reader(io.StringIO(load.read_text(path), newline="")))
    return rows, next(index for index, row in enumerate(rows) if row == header)


def learn_layout(path: Path, fields: dict, header: list[str], account: str) -> dict:
    """The layout to save for a file: the form's choices, with what this file shows of how the bank
    writes it, decided here once for every later file. That is whether the day comes first in its
    dates (fields' "day_first" when the file can't tell), and which of its debit and credit columns
    are usually written with a minus sign (fields' "written_with_minus" for one it can't tell). A
    column without any amounts, whose sign the fields don't know either, is saved as "sign_not_seen".
    Raises load.LoadError when no row has a date."""
    (rows, index), layout = rows_under(path, header), layout_from(fields, header, account)
    date_column, amount_columns = load.date_and_amounts(header, layout["name"], layout)
    order = load.day_order(rows, index, date_column)
    layout["day_first"] = bool(fields.get("day_first")) if order is None else order
    if not layout["amount"]:
        dated = [row for _, row, _ in load.dated_rows(rows, index, date_column, amount_columns, layout["day_first"])]
        shown = {side: load.written_with_minus(dated, column) for side, column in zip(("debit", "credit"), amount_columns)}
        before, known = fields.get("written_with_minus") or [], fields.get("written_with_minus") is not None
        layout["written_with_minus"] = [side for side, minus in shown.items() if (side in before if minus is None else minus)]
        empty = [side for side, column in zip(("debit", "credit"), amount_columns)
                 if not any(load.parse_number(load.cell(row, column)) for row in dated)]
        layout["sign_not_seen"] = [side for side in empty if not known or side in fields.get("sign_not_seen", [])]
    return layout


def day_question(path: Path, header: list[str], date_name: str) -> dict | None:
    """When a file's dates don't tell whether the month or the day comes first, what the form asks
    with: {"example": one of its dates, "month_first" and "day_first": that date read each way}, best
    one where the two differ. None when they do tell."""
    rows, index = rows_under(path, header)
    column = load.column_positions(header)[date_name]
    if load.day_order(rows, index, column) is not None:
        return None
    read = [{"example": text.strip(), "month_first": load.parse_date(text), "day_first": load.parse_date(text, day_first=True)}
            for text in (load.cell(row, column) for row in rows[index + 1:]) if formats.SLASHED_DAY.match(text)]
    both = [entry for entry in read if entry["month_first"] and entry["day_first"]]
    return next((entry for entry in both if entry["month_first"] != entry["day_first"]), (both or read)[0])


def taught_fields(path: Path) -> dict | None:
    """What an account's layout starts from when its file has a layout taught for another account, or
    Bank of America's or Amex's columns (built_in_layout): the file's "header" and first "rows", that
    layout's columns as the teaching form's "fields", and the "spending_is" guessed from this file, and the "accounts" that have a layout for it. None when
    no layout matches the file any more."""
    layouts = formats.read_formats()["csv"]
    found = read_known(path, layouts)
    if found is None:
        return None
    rows, index, institution, layout = found
    if layout is None and institution not in load.BUILT_IN_ACCOUNTS:
        return None
    layout = layout or built_in_layout(institution, rows[index])
    header, below = rows[index], [row for row in rows[index + 1:] if any(cell.strip() for cell in row)]
    fields = {key: layout[key] for key in ("name", "date", "amount", "debit", "credit", "description", "written_with_minus",
                                         "sign_not_seen")}
    cells = formats.filled_cells(header, below).get(layout["amount"], [])
    return {"header": header, "rows": below[:8], "accounts": taught_accounts(layouts, layout["headers"]), "spending_is": formats.usual_sign(cells, cell_amount),
            "fields": {**fields, "mode": "amount" if layout["amount"] else "debit and credit"}}


def preview_layout(path: Path, fields: dict, header: list[str], limit: int = 6) -> list[dict]:
    """The first transactions a layout would store from the file, before anything is saved.
    Raises load.LoadError when a chosen column doesn't hold amounts."""
    return load.parse_layout(*rows_under(path, header), learn_layout(path, fields, header, "(preview)"))[:limit]


def your_accounts() -> dict[str, dict]:
    """The accounts that are the user's own: none while the page runs on the example accounts,
    whose Fidelity, BofA and Amex accounts belong to nobody."""
    return {} if config.ACCOUNTS_SOURCE == config.ACCOUNTS_EXAMPLE else dict(config.ACCOUNTS)


def account_key(name: str, taken: Iterable[str] = ()) -> str:
    """A key for a new account, from its name and not one already taken, by an account or by one
    of `taken`: "Chase Freedom" becomes chase_freedom, or chase_freedom_2. The page's own choices
    have the keys new (a new account) and total (net worth), so no account gets those."""
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "account"
    used = {"new", "total", *config.ACCOUNTS, *taken}
    key, number = base, 2
    while key in used:
        key, number = f"{base}_{number}", number + 1
    return key


def example_setup() -> tuple[dict[str, dict], list[dict]]:
    """accounts.example.toml's [[account]] entries by key, and its [[transfer]] entries, as written."""
    with config.ACCOUNTS_EXAMPLE.open("rb") as file:
        raw = tomllib.load(file)
    return {entry["key"]: entry for entry in raw.get("account", [])}, raw.get("transfer", [])


def keys_with_data() -> set[str]:
    """The accounts the database holds transactions or balance readings for."""
    with closing(db.connect()) as connection:
        return {key for (key,) in connection.execute("SELECT account FROM transactions UNION SELECT account FROM balances")}


def unclaimed_accounts() -> dict[str, dict]:
    """The example's accounts that rows were filed under but that aren't among yours: a Bank of
    America, Amex or Fidelity file imported while the page ran on the example, before an
    accounts.toml started without them (as the page started one before it kept them). Each as its
    example [[account]] entry. None while the page runs on the example, whose accounts they are."""
    if config.ACCOUNTS_SOURCE == config.ACCOUNTS_EXAMPLE:
        return {}
    examples, _ = example_setup()
    held = keys_with_data()
    return {key: entry for key, entry in examples.items() if key in held and key not in config.ACCOUNTS}


def unclaimed_match(label: str) -> str | None:
    """The unclaimed Fidelity account (unclaimed_accounts) whose example fidelity_label appears in a
    Fidelity Account cell, the longest when several do: where that Account's earlier rows are."""
    text = normalize(label)
    found = sorted(((len(normalize(entry["fidelity_label"])), key) for key, entry in unclaimed_accounts().items()
                    if entry.get("fidelity_label") and normalize(entry["fidelity_label"]) in text), reverse=True)
    return found[0][1] if found else None


def your_accounts_text() -> str:
    """accounts.toml as it stands. It is checked first, so one broken by hand since the page read it
    is named (config.AccountsError), not parsed."""
    config.read_accounts(config.ACCOUNTS_PATH)
    return config.ACCOUNTS_PATH.read_text(encoding="utf-8-sig")


def accounts_text(keep: Iterable[str] = ()) -> str:
    """accounts.toml's text or, while there is none, what the page starts one with: the pay
    schedule, and the example's accounts that rows were already filed under (or, in `keep`, are
    about to be), with the example's transfer pairs between them, so nothing imported while the page
    ran on the example is left without its account. None of the example's other accounts come."""
    if config.ACCOUNTS_PATH.exists():
        return your_accounts_text()
    examples, pairs = example_setup()
    kept = (keys_with_data() | set(keep)) & set(examples)
    return (FIRST_ACCOUNTS + "".join(account_block(entry) for key, entry in examples.items() if key in kept)
            + "".join(transfer_block(pair["accounts"], pair.get("hints")) for pair in pairs if set(pair["accounts"]) <= kept))


def account_block(fields: dict) -> str:
    """One [[account]] for accounts.toml: its fields in order, any without a value left out."""
    return "\n[[account]]\n" + "".join(f"{field} = {budget.toml_value(value)}\n"
                                       for field, value in fields.items() if value)


def transfer_block(accounts: list[str], hints: dict[str, str] | None = None) -> str:
    """One [[transfer]] for accounts.toml: the pair, and any hints."""
    text = f"\n[[transfer]]\naccounts = {budget.toml_value(list(accounts))}\n"
    if hints:
        text += "hints = { " + ", ".join(f"{budget.toml_value(key)} = {budget.toml_value(hint)}"
                                         for key, hint in hints.items()) + " }\n"
    return text


def line_end(path: Path) -> str:
    """How the file's first line ends, Windows' way or not; this computer's way when there is none."""
    first, newline, _ = path.read_bytes().partition(b"\n") if path.exists() else (b"", b"", b"")
    if not newline:
        return os.linesep
    return "\r\n" if first.endswith(b"\r") else "\n"


def replace_checked(path: Path, text: str, check, as_is: bool = False) -> None:
    """Write text to path through a trial file that `check` must read without an error first, so a
    bad addition never replaces a good file. The trial is removed either way, and an error names
    the real file, not the trial. The lines end as the file's own do (line_end), or with `as_is`,
    as they do in text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not as_is:
        text = text.replace("\r\n", "\n").replace("\n", line_end(path))
    trial = trial_path(path)
    trial.write_text(text, encoding="utf-8", newline="")
    try:
        check(trial)
    except Exception as error:
        trial.unlink()
        raise type(error)(str(error).replace(trial.name, path.name)) from None
    trial.replace(path)


def cap_for(kind: str, cap: str | None) -> str | None:
    """The yearly limit an account's deposits count toward: an HSA's is always hsa, a retirement
    account's the one chosen in the form (RETIREMENT_CAPS), and no other kind has one."""
    if kind == "retirement" and cap not in RETIREMENT_CAPS:
        raise config.AccountsError(f"A retirement account's cap is 401k, roth or none, not {cap!r}")
    return {"hsa": "hsa", "retirement": cap}.get(kind)


@locked
def add_account(name: str, kind: str, institution: str, paid_from: str | None = None, payment_hint: str = "",
                cap: str | None = None) -> str:
    """Add an account to accounts.toml, starting one when there is none yet (accounts_text), with
    the limit it counts toward (cap_for) and, for a card, the transfer pair with the account that
    pays it. Returns the new key; the accounts are reloaded in place."""
    if kind not in KINDS:
        raise config.AccountsError(f"kind must be one of {', '.join(KINDS)}")
    if paid_from and paid_from not in your_accounts():
        raise config.AccountsError(f"{paid_from} isn't one of your accounts, so it can't pay this card. "
                                   "Choose another, or None of these and add it later.")
    key = account_key(name)
    text = accounts_text().rstrip("\n") + "\n" + account_block(
        {"key": key, "name": name.strip(), "institution": institution.strip().lower(), "kind": kind,
         "cap": cap_for(kind, cap)})
    if paid_from:
        text += transfer_block([paid_from, key], {paid_from: payment_hint.strip().upper()} if payment_hint.strip() else None)
    replace_checked(config.ACCOUNTS_PATH, text, config.read_accounts)
    config.reload_accounts()
    return key


def record_balance(account: str, as_of: date, amount: float) -> None:
    """Store a balance typed on the page: what the account holds or, for a card or loan, what is
    owed, which is stored negative. A reading for the same account and day is replaced, and so
    are the holdings that came with it: a typed balance has none."""
    if account not in config.ACCOUNTS:
        raise config.AccountsError(f"{account} isn't one of your accounts")
    balance = -abs(amount) if config.ACCOUNTS[account]["kind"] in config.DEBT_KINDS else float(amount)
    with closing(db.connect()) as connection, connection:
        connection.execute(
            "INSERT OR REPLACE INTO balances (account, as_of, balance, source, recorded_at) VALUES (?, ?, ?, 'page', ?)",
            (account, as_of.isoformat(), round(balance, 2) + 0.0, datetime.now().astimezone().isoformat(timespec="seconds")),
        )
        connection.execute("DELETE FROM holdings WHERE account = ? AND as_of = ?", (account, as_of.isoformat()))


@locked
def add_to_formats(block: str) -> None:
    """Append one [[csv]], [[ofx]] or [[receipt]] block to formats.toml, checked against the accounts first."""
    formats.read_formats()  # a file broken since the page read it is named, not added to
    current = config.FORMATS_PATH.read_text(encoding="utf-8-sig").rstrip("\n") + "\n\n" if config.FORMATS_PATH.exists() else ""
    replace_checked(config.FORMATS_PATH, current + block, formats.read_formats)


def add_layout(layout: dict) -> None:
    """Append one CSV layout to formats.toml, less the fields it doesn't have."""
    lines = ["[[csv]]"] + [f"{key} = {budget.toml_value(value)}" for key, value in layout.items() if value is not None]
    add_to_formats("\n".join(lines) + "\n")


def teach_csv(path: Path, fields: dict, header: list[str], account: str) -> list[dict]:
    """Save a CSV layout for the file, then import it to the account; returns load's result."""
    add_layout(learn_layout(path, fields, header, account))
    return import_files([path], account)


def teach_receipt(path: Path, fields: dict, header: list[str]) -> list[dict]:
    """Save a store's order history as a [[receipt]] layout in formats.toml, then import the file; returns
    load's results. `fields` holds name, hint (what the charge's description contains), order_id, date,
    item, amount and spending_is, and optionally quantity, tax, shipping and total, each a column of
    `header`. The layout is checked before it is written (receipts.check_receipt_layout)."""
    if fields["name"].strip() in (receipts.AMAZON_SOURCE, "typed"):
        raise formats.FormatsError(f"{fields['name'].strip()}: give it another name; the page uses that one for its own receipts")
    layout = {"name": fields["name"].strip(), "headers": [formats.header_key(cell) for cell in header if cell.strip()],
              "hint": fields["hint"].strip(), "spending_is": fields["spending_is"]}
    for key in ("order_id", "date", "item", "amount", "quantity", "tax", "shipping", "total"):
        if fields.get(key):
            layout[key] = fields[key]
    lines = ["[[receipt]]"] + [f"{key} = {budget.toml_value(value)}" for key, value in layout.items() if value]
    add_to_formats("\n".join(lines) + "\n")
    return import_files([path])


def teach_ofx(path: Path, account_ends: str, account: str) -> list[dict]:
    """Match an OFX account to one of yours by its last four digits, then import the file."""
    add_to_formats(f"[[ofx]]\naccount_ends = {budget.toml_value(account_ends)}\naccount = {budget.toml_value(account)}\n")
    return import_files([path])


def fidelity_guess(label: str) -> dict:
    """What a Fidelity account probably is, from the name in its Account column: {"kind", "cap"}.
    Only the form's first answer, which it shows to be changed; nothing is saved on a guess."""
    text = normalize(label)
    words = set(re.findall(r"[A-Z0-9]+", text))
    if "HEALTH SAVINGS" in text or "HSA" in words:
        return {"kind": "hsa", "cap": "hsa"}
    if re.search(r"\b40[13]\s*\(?[BK]\b", text):
        return {"kind": "retirement", "cap": "401k"}
    if "ROTH" in words:
        return {"kind": "retirement", "cap": "roth"}
    if words & {"IRA", "ROLLOVER", "TRADITIONAL", "SEP"}:
        return {"kind": "retirement", "cap": None}
    if "CASH MANAGEMENT" in text:
        return {"kind": "cash", "cap": None}
    return {"kind": "brokerage", "cap": None}


def pairs_with_fidelity(entry: dict) -> bool:
    """Whether an [[account]] entry is a Fidelity account you move money in and out of yourself, so
    it's paired as a transfer with the others: cash, brokerage and IRAs, as the example pairs them,
    but not a 401(k) or an HSA, which payroll pays into."""
    return entry["institution"] == "fidelity" and (
        entry["kind"] in ("cash", "brokerage") or (entry["kind"] == "retirement" and entry.get("cap") != "401k"))


def fidelity_choices(choices: dict[str, dict]) -> dict[str, dict]:
    """The choices still to make, checked: those for Accounts none of your labels matches yet (one
    already matched was answered by another form, saved first), each a Fidelity account of yours or
    an unclaimed one used once, or a new one with a name, a Fidelity kind and a cap that fits."""
    choices = {label: choice for label, choice in choices.items() if load.match_fidelity_label(label) is None}
    names = [normalize(label) for label in choices]
    if len(set(names)) < len(names):
        raise config.AccountsError("Two of these accounts have the same name at Fidelity, so they're one account.")
    keys = [choice["key"] for choice in choices.values() if "key" in choice]
    if len(set(keys)) < len(keys):
        raise config.AccountsError("Two of the file's accounts can't both be the same one of yours.")
    fidelity = {key for key, spec in {**your_accounts(), **unclaimed_accounts()}.items()
                if spec["institution"] == "fidelity"}
    for label, choice in choices.items():
        if "key" in choice:
            if choice["key"] not in fidelity:
                raise config.AccountsError(f"{choice['key']} isn't one of your Fidelity accounts")
            continue
        if not choice["name"].strip():
            raise config.AccountsError(f"The account {label!r} needs a name.")
        if choice["kind"] not in FIDELITY_KINDS:
            raise config.AccountsError(f"A Fidelity account is one of {', '.join(FIDELITY_KINDS)}")
        cap_for(choice["kind"], choice.get("cap"))  # refuses a limit that doesn't exist
    return choices


def teach_fidelity(path: Path, choices: dict[str, dict], matched: Iterable[str] = (),
                   again: Iterable[Path] = ()) -> list[dict]:
    """Say what each Fidelity account a file names, and none of yours matches, is; then import the
    file, and the files in `again` (others waiting on Fidelity accounts), and return load's results.

    `choices` maps each such Account, as the file writes it, to {"key": ...} or a new account's
    {"name", "kind", "cap"}. A key is one of your Fidelity accounts whose name there changed, which
    keeps its old label and names so older downloads still find it, or an unclaimed one
    (unclaimed_accounts), added back under its key so its rows are found again. Either way the
    Account, uppercased, joins the account's fidelity_names, which match only a whole Account. An
    HSA's cap is hsa. Each account added is paired as a transfer with your other Fidelity accounts
    that pairs_with_fidelity, and one added back also brings the example's pairs between it and
    accounts of yours, Bank of America's included (example_pairs). `matched` is the accounts the
    files' other rows matched, kept if this starts accounts.toml (accounts_text). All of it is one
    write to accounts.toml, checked before it replaces the old."""
    write_fidelity(choices, matched)
    return import_files([path, *again])


@locked
def write_fidelity(choices: dict[str, dict], matched: Iterable[str]) -> None:
    """teach_fidelity's write to accounts.toml. The example's pairs come first, in the example's order,
    since pairs are matched top to bottom; then the pairs with no hint it doesn't have."""
    choices = fidelity_choices(choices)
    unclaimed = unclaimed_accounts()
    text = accounts_text(keep=matched)
    present = {entry["key"]: entry for entry in tomllib.loads(text).get("account", [])}
    renamed = {choice["key"]: normalize(label) for label, choice in choices.items() if choice.get("key") in present}
    if renamed:
        document = tomlkit.parse(text)
        for entry in document["account"]:
            if entry["key"] in renamed:
                names = [*entry.get("fidelity_names", []), renamed[entry["key"]]]
                budget.set_toml_value(entry, "fidelity_names", [str(name) for name in names])
        text = tomlkit.dumps(document)
    added: dict[str, dict] = {}
    for label, choice in choices.items():
        if choice.get("key") in present:
            continue
        if "key" in choice:  # its example label goes: the name it's found by now is the Account itself
            fields = {field: value for field, value in unclaimed[choice["key"]].items() if field != "fidelity_label"}
        else:
            name, kind = choice["name"].strip(), choice["kind"]
            key = account_key(name, taken={*present, *added, *unclaimed})
            fields = {"key": key, "name": name, "institution": "fidelity", "kind": kind,
                      "cap": cap_for(kind, choice.get("cap"))}
        added[fields["key"]] = {**fields, "fidelity_names": [normalize(label)]}
    blocks = [account_block(fields) for fields in added.values()]
    paired = {frozenset(pair["accounts"]) for pair in tomllib.loads(text).get("transfer", [])}
    back = [key for key in added if key in unclaimed]
    came = [pair for key in back for pair in example_pairs(key, {*present, *back})]
    for pair in example_setup()[1]:
        if pair in came and frozenset(pair["accounts"]) not in paired:
            paired.add(frozenset(pair["accounts"]))
            blocks.append(transfer_block(pair["accounts"], pair.get("hints")))
    movable = [key for key, entry in {**present, **added}.items() if pairs_with_fidelity(entry)]
    for key in (key for key in added if key in movable):
        for other in movable:
            if other != key and frozenset((other, key)) not in paired:
                paired.add(frozenset((other, key)))
                blocks.append(transfer_block([other, key]))
    replace_checked(config.ACCOUNTS_PATH, text.rstrip("\n") + "\n" + "".join(blocks), config.read_accounts)
    config.reload_accounts()


def example_pairs(key: str, accounts: Iterable[str]) -> list[dict]:
    """The example's [[transfer]] entries, as written, between its account `key` and one of
    `accounts`: the pairs that come with that account when it's added back (teach_built_in,
    teach_fidelity)."""
    _, pairs = example_setup()
    accounts = set(accounts)
    return [pair for pair in pairs if key in pair["accounts"]
            and all(side == key or side in accounts for side in pair["accounts"])]


def teach_built_in(path: Path, institution: str, name: str = "", paid_from: str | None = None,
                   payment_hint: str = "", again: Iterable[Path] = ()) -> list[dict]:
    """Add the account a Bank of America or Amex file goes to (load.BUILT_IN_ACCOUNTS) when it isn't
    among yours, then import the file, and the files in `again` (others waiting on the same
    account), and return load's results.

    The account is the example's, under its key, so rows already filed under that key (imported
    while the page ran on the example) are found again; `name`, when given, is what the page calls
    it. With it come the example's transfer pairs between it and accounts of yours (example_pairs).
    For a card, `paid_from` (one of your accounts) and its `payment_hint` add the pair that pays it,
    as add_account's do. All of it is one write to accounts.toml, checked before it replaces the
    old. An account already there (another form added it) is left as it is."""
    write_built_in(institution, name, paid_from, payment_hint)
    return import_files([path, *again], load.BUILT_IN_ACCOUNTS[institution])


@locked
def write_built_in(institution: str, name: str, paid_from: str | None, payment_hint: str) -> None:
    """teach_built_in's write to accounts.toml."""
    key = load.BUILT_IN_ACCOUNTS[institution]
    if key not in config.ACCOUNTS:
        examples, _ = example_setup()
        text = accounts_text()
        present = {entry["key"] for entry in tomllib.loads(text).get("account", [])}
        if paid_from and paid_from not in present:
            raise config.AccountsError(f"{paid_from} isn't one of your accounts, so it can't pay this card. "
                                       "Choose another, or None of these and add it later.")
        blocks = [] if key in present else [account_block({**examples[key], "name": name.strip() or examples[key]["name"]})]
        pairs = [(pair["accounts"], pair.get("hints")) for pair in example_pairs(key, present)]
        if paid_from:
            pairs.append(([paid_from, key], {paid_from: payment_hint.strip().upper()} if payment_hint.strip() else None))
        paired = {frozenset(pair["accounts"]) for pair in tomllib.loads(text).get("transfer", [])}
        for accounts, hints in pairs:
            if frozenset(accounts) not in paired:
                paired.add(frozenset(accounts))
                blocks.append(transfer_block(accounts, hints))
        replace_checked(config.ACCOUNTS_PATH, text.rstrip("\n") + "\n" + "".join(blocks), config.read_accounts)
        config.reload_accounts()


def budget_text() -> str:
    """budget.toml's text, or for a first save, the example's under a header that makes it yours."""
    if config.BUDGET_PATH.exists():
        return config.BUDGET_PATH.read_text(encoding="utf-8-sig")
    _, _, explanation = budget.BUDGET_EXAMPLE.read_text(encoding="utf-8").partition("\n#\n")
    return FIRST_BUDGET + explanation


@locked
def save_budget_inputs(changes: dict[str, dict]) -> bool:
    """Write changed inputs ({section: {key: value}}, from budget.changed_inputs) into budget.toml,
    keeping its comments and layout; a first save starts the file from the example. A budget that
    wouldn't load isn't written, and neither is one whose [[line]], [[adjustment]] and [[class]]
    tables are mixed. Returns whether anything was."""
    if not changes:
        return False
    text = budget_text()
    budget.check_tables_together(text)
    replace_checked(config.BUDGET_PATH, budget.with_inputs(text, changes), budget.load)
    return True


@locked
def save_budget(edit: dict, read: dict) -> bool:
    """Write an edit of the budget (from one of budget's edited_* functions: its lines, adjustments and
    classes) into budget.toml in one checked write, keeping comments and layout. `read` is the plan
    the page showed: if the file's lines, adjustments or classes have changed since, by hand or from
    another tab, nothing is written. Returns whether anything was."""
    if budget.edit_changes_nothing(edit, read):
        return False
    current = budget.load(config.BUDGET_PATH if config.BUDGET_PATH.exists() else budget.BUDGET_EXAMPLE)
    if [current.get(key) for key in ("line", "adjustment", "class")] != [read.get(key) for key in ("line", "adjustment", "class")]:
        raise budget.BudgetError("budget.toml changed after the page showed it, so nothing was saved. "
                                 "Look it over and make the change again.")
    text = budget_text()
    budget.check_tables_together(text)
    text = budget.with_lines(text, edit["line"])
    text = budget.with_adjustments(text, edit["adjustment"])
    text = budget.with_classes(text, edit["class"])

    def reads_back(trial: Path) -> None:
        """The trial file must load, and hold the lines, adjustments and classes the edit meant to write."""
        loaded = budget.load(trial)
        meant = {"line": [line for _, line in budget.gathered(edit["line"])], "adjustment": [adjustment for _, adjustment in edit["adjustment"]]}
        if any(loaded.get(key, []) != values for key, values in meant.items()) or budget.class_names(loaded) != [
                values["name"] for _, values in edit["class"]]:
            raise budget.BudgetError("budget.toml didn't read back the way the page meant to write it, so nothing was "
                                     "saved. Look it over and make the change again.")

    replace_checked(config.BUDGET_PATH, text, reads_back)
    return True


@locked
def save_pay_schedule(per_year: dict[str, int], planned: list[str],
                      shown: tuple[dict[str, int], set[str]] | None = None) -> bool:
    """Write the pay schedule (contributions a year toward each cap) and the planned caps into
    accounts.toml, keeping its comments and layout, and reload the accounts in place, so the
    verdict's pace slack uses them on the next run. Only what differs from `shown`, the two as the
    form showed them (or as the page has them now), is written, so a hand edit or another tab's save
    of the rest stays. Returns whether anything changed."""
    shown_per_year, shown_planned = shown or (config.CONTRIBUTIONS_PER_YEAR, config.PLANNED_CAPS)
    changed = {cap: count for cap, count in per_year.items() if count != shown_per_year[cap]}
    added, removed = set(planned) - shown_planned, shown_planned - set(planned)
    if not (changed or added or removed):
        return False
    if not your_accounts():
        raise config.AccountsError("The pay schedule is kept with your accounts, and there are none yet: "
                                   "import a bank export and teach it to the page first.")
    document = tomlkit.parse(your_accounts_text())
    for cap, count in changed.items():
        budget.set_toml_value(document["contributions_per_year"], cap, count)
    if added or removed:
        if "planned" not in document:
            document["planned"] = tomlkit.table()
        budget.set_toml_value(document["planned"], "caps", sorted((set(document["planned"].get("caps", [])) | added) - removed))
    replace_checked(config.ACCOUNTS_PATH, tomlkit.dumps(document), config.read_accounts)
    config.reload_accounts()
    return True


@locked
def save_net_worth_start(day: date | None) -> bool:
    """Write the day the net worth history starts on into accounts.toml ([net_worth] start), or take
    it out (None, to show everything again), keeping its comments and layout, and reload the accounts
    in place. Only the file changes: no reading or transaction is touched. Returns whether anything
    changed."""
    if day == config.NET_WORTH_START:
        return False
    if not your_accounts():
        raise config.AccountsError("The day is kept with your accounts, and there are none yet: import a bank "
                                   "export and teach it to the page first.")
    if day and day > date.today():
        raise config.AccountsError("The history can't start after today.")
    text = your_accounts_text()
    document = tomlkit.parse(text)
    if day is None and "start" not in document.get("net_worth", {}):  # taken out by hand since the page read it
        config.reload_accounts()
        return True
    if day is None:
        # Only the header and the start line go, as text: tomlkit would drop the comments after them too.
        written, found = re.subn(r"(?m)^[ \t]*\[net_worth\][ \t]*(?:#.*)?\n((?:[ \t]*(?:#.*)?\n)*)[ \t]*start[ \t]*=.*(?:\n|$)",
                                 r"\1", text)
        if not found:  # written another way, such as net_worth = { start = ... }
            document["net_worth"].pop("start")
            written = tomlkit.dumps(document)
        written = written.rstrip("\n") + "\n"
    elif "net_worth" in document:
        budget.set_toml_value(document["net_worth"], "start", day, render=date.isoformat)
        written = tomlkit.dumps(document)
    else:  # added as text at the end, so it never lands inside another table
        written = f"{text.rstrip(chr(10))}\n\n[net_worth]\nstart = {day.isoformat()}\n"
    replace_checked(config.ACCOUNTS_PATH, written, config.read_accounts)
    config.reload_accounts()
    return True
