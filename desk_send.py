"""Send what a Fidelity positions download says is held to analyst-desk, and nothing else.

It is off unless the data folder has desk.url (where `desk receive` listens) and desk.token. After an import the
page builds a message of its own from the file's values, field by field: the day and, for each holding in an
investment account, a label made from the account's kind, the symbol, quantity, price, value and cost basis. No
row, file or stored record is forwarded, so account numbers and names, descriptions and every other column stay
here. A message waits in desk_outbox.json until analyst-desk accepts it, and goes again when the page is opened
or on Send now.
"""

from __future__ import annotations

import csv
import hashlib
import http.client
import io
import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import config
import load

TIMEOUT_SECONDS = 5
NEEDED = ("Account number", "Account name", "Symbol", "Quantity", "Last price", "Current value", "Cost basis total")
# The label an account goes by there: from its kind, and for a retirement account from the cap it counts toward.
LABELS = {("brokerage", None): "Brokerage", ("retirement", "401k"): "401(k)", ("retirement", "roth"): "Roth IRA",
          ("retirement", None): "IRA", ("retirement", "hsa"): "HSA"}
TICKER = re.compile(r"[A-Z]{1,6}([./][A-Z]{1,2})?")
OPTION = re.compile(r"-?[A-Z]{1,6}[0-9]{6}[CP][0-9]{1,6}(\.[0-9]{1,3})?")
ACCOUNT_SHAPE = re.compile(r"[0-9]{8,}|[A-Za-z][0-9]{7,}")
RETRY_WORDS = "Not sent yet. It goes again when you next open this page, or click **Send now**."
ADD_THEM_WORDS = "Not sent: click **Add them** first. A form opens at the top of the page."
OTHER_FILE_WORDS = "Not sent: another file of this day couldn't be imported."
NO_DAY_WORDS = "Not sent: a positions file in this upload couldn't be imported and has no date."
LOCK = threading.RLock()  # one Streamlit process serves every tab


class Unsendable(Exception):
    """Why a file is not sent. It names rows and columns, never what they hold."""


@dataclass
class Export:
    """What one positions file would send: each account's holdings, by the account's key here."""

    day: str
    accounts: dict[str, list[dict]]
    not_set_up: bool


@dataclass(frozen=True)
class Outcome:
    state: str  # "sent", "waiting" (it goes again) or "refused"
    text: str
    final: bool = False  # refused for what it holds: sending it again would not help
    unreachable: bool = False  # no connection, or no answer in time: another message would fare no better


def enabled() -> bool:
    return config.DESK_URL_PATH.exists()


# ---------------------------------------------------------------- building the message


def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text)


def _check(row: int, symbol: str, figures: dict[str, float | None], numbers: set[str]) -> None:
    """Refuse a row that would carry an account number out."""
    plain = symbol.upper()
    long_numbers = [digits for digits in map(_digits, numbers) if len(digits) >= 8]
    if (ACCOUNT_SHAPE.fullmatch(symbol) or any(number in plain for number in numbers)
            or any(digits in _digits(plain) for digits in long_numbers)):  # split around an option's C or P
        raise Unsendable(f"row {row}, Symbol, looks like an account number.")
    for column, figure in figures.items():
        # repr is what json writes, so every digit that would be sent is looked at
        if figure is not None and any(digits in _digits(repr(figure)) for digits in long_numbers):
            raise Unsendable(f"row {row}, {column}, looks like an account number.")


def read_export(path: Path) -> Export:
    """A positions file as what would be sent. Raises Unsendable with the reason when it must not be."""
    text = load.read_text(path)
    rows = list(csv.reader(io.StringIO(text, newline="")))
    header_index, _, _ = load.find_header(rows, text)
    columns = load.column_positions(rows[header_index])
    for name in NEEDED:
        if name.lower() not in columns:
            raise Unsendable(f"no '{name}' column. The layout may have changed.")
    day = load.positions_date(path.name, rows, header_index)
    if not day:
        raise Unsendable("the file has no date.")

    def cell(row: list[str], name: str) -> str:
        return load.cell(row, columns[name.lower()]).strip()

    below = rows[header_index + 1:]
    numbers = {number.upper() for number in (cell(row, "Account number") for row in below)
               if len(number) >= 4 and re.search(r"[0-9]", number) and not re.search(r"\s", number)}
    accounts: dict[str, list[dict]] = {}
    not_set_up = False
    for number, row in enumerate(below, start=header_index + 2):
        label, value_text = cell(row, "Account name"), cell(row, "Current value")
        if not label or not value_text:
            continue
        account = load.match_fidelity_label(label)
        if account is None:
            not_set_up = True
            continue
        if config.ACCOUNTS[account]["kind"] not in config.INVESTMENT_KINDS:
            continue  # cash management works as a bank account: it stays here
        value = load.parse_number(value_text)
        if value is None:  # Finance left the account out, and the desk would take the day without it as the whole
            raise Unsendable(f"a positions file of this day has a Current value this app can't read (row {number}).")
        value = round(value, 2)
        cost = load.parse_number(cell(row, "Cost basis total"))
        holding = {
            "symbol": cell(row, "Symbol").rstrip("*").strip(),
            "quantity": load.parse_number(cell(row, "Quantity")),
            "price": load.parse_number(cell(row, "Last price")),
            "value": value,
            "cost_basis": None if cost is None else round(cost, 2) + 0.0,
        }
        _check(number, holding["symbol"], {"Quantity": holding["quantity"], "Last price": holding["price"],
                                           "Current value": value, "Cost basis total": holding["cost_basis"]}, numbers)
        accounts.setdefault(account, []).append(holding)
    return Export(day, accounts, not_set_up)


def labels() -> dict[str, str]:
    """Each investment account at Fidelity: its label there, numbered when two are of one kind. Nothing is typed,
    and the numbering follows accounts.toml, so an account keeps its label from one download to the next."""
    found: dict[str, str] = {}
    seen: dict[str, int] = {}
    for key, spec in config.ACCOUNTS.items():
        if spec["institution"] != "fidelity" or spec["kind"] not in config.INVESTMENT_KINDS:
            continue
        kind = spec["kind"]
        base = "HSA" if kind == "hsa" else LABELS.get((kind, spec["cap_key"] if kind == "retirement" else None), "IRA")
        seen[base] = seen.get(base, 0) + 1
        found[key] = base if seen[base] == 1 else f"{base} {seen[base]}"
    return found


def is_cusip(text: str) -> bool:
    """Nine characters whose last is the CUSIP check digit of the first eight."""
    if not re.fullmatch(r"[0-9A-Z]{8}[0-9]", text):
        return False
    total = 0
    for index, character in enumerate(text[:8]):
        value = int(character, 36) * (2 if index % 2 else 1)
        total += value // 10 + value % 10
    return (10 - total % 10) % 10 == int(text[8])


def message(day: str, accounts: dict[str, list[dict]]) -> dict:
    """The message, built afresh. A ticker, an option symbol or a CUSIP passes (an all-digit one never gets here:
    _check takes it for an account number); "Pending activity" is PENDING; anything else is OTHER1, OTHER2 and so
    on, so no free text leaves."""
    others: dict[str, str] = {}

    def symbol(text: str) -> str:
        if text.lower() == "pending activity":
            return "PENDING"
        if TICKER.fullmatch(text) or OPTION.fullmatch(text) or is_cusip(text):
            return text
        return others.setdefault(text, f"OTHER{len(others) + 1}")

    positions = [
        {"account": label, "symbol": symbol(holding["symbol"]), "quantity": holding["quantity"],
         "price": holding["price"], "value": holding["value"], "cost_basis": holding["cost_basis"]}
        for key, label in labels().items() for holding in accounts.get(key, [])
    ]
    return {"version": 1, "day": day, "positions": positions}


# ---------------------------------------------------------------- the outbox


def _read_state() -> dict:
    """{"pending": {day: message}, "held": {day: [file paths]}}; empty when there is none or it cannot be read."""
    try:
        state = json.loads(config.DESK_OUTBOX_PATH.read_text(encoding="utf-8"))
        return {"pending": dict(state["pending"]), "held": dict(state["held"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"pending": {}, "held": {}}


def _write_state(state: dict) -> None:
    trial = config.DESK_OUTBOX_PATH.with_name(config.DESK_OUTBOX_PATH.name + ".new")
    trial.write_text(json.dumps(state, allow_nan=False), encoding="utf-8")
    os.replace(trial, config.DESK_OUTBOX_PATH)


def waiting() -> bool:
    """Whether a message is still to be accepted."""
    return enabled() and bool(_read_state()["pending"])


# ---------------------------------------------------------------- sending


def _day_words(day: str) -> str:
    when = date.fromisoformat(day)
    return f"{when:%b} {when.day}"


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'s' * (number != 1)}"


def _post(body: dict) -> Outcome:
    """Send one message. No proxy and no redirect, so the token goes to desk.url and nowhere else."""
    try:
        address = urlsplit(config.DESK_URL_PATH.read_text(encoding="utf-8").strip())
        kind = {"http": http.client.HTTPConnection, "https": http.client.HTTPSConnection}[address.scheme]
        if not address.hostname:
            raise ValueError("no host")
        connection = kind(address.hostname, address.port, timeout=TIMEOUT_SECONDS)
    except (OSError, ValueError, KeyError):
        return Outcome("refused", "Not sent: desk.url doesn't hold an http address.")
    try:
        token = config.DESK_TOKEN_PATH.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        token = ""
    if not re.fullmatch(r"[!-~]{32,}", token):
        return Outcome("refused", "Not sent: desk.token is missing or unreadable.")
    try:
        connection.request("POST", address.path or "/", body=json.dumps(body, allow_nan=False).encode(),
                           headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        response = connection.getresponse()
        status, answered = response.status, response.read(65536)
    except (ConnectionResetError, BrokenPipeError, http.client.HTTPException, ValueError):
        return Outcome("waiting", RETRY_WORDS)  # it is there, and gave no proper answer to this message
    except OSError:
        return Outcome("waiting", RETRY_WORDS, unreachable=True)
    finally:
        connection.close()
    try:
        answer = json.loads(answered)
    except ValueError:
        answer = {}
    answer = answer if isinstance(answer, dict) else {}
    if status == 200 and answer.get("ok") is True:
        latest = answer.get("latest")
        if isinstance(latest, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", latest) and latest > body["day"]:
            return Outcome("sent", f"Sent. analyst-desk still shows {_day_words(latest)}, which is newer.")
        accounts = len({position["account"] for position in body["positions"]})
        return Outcome("sent", f"Sent to analyst-desk: {_count(len(body['positions']), 'position')} in "
                               f"{_count(accounts, 'account')} as of {_day_words(body['day'])}.")
    if status in (400, 401, 403, 404, 405, 411, 413):
        why = str(answer.get("error") or f"error {status}")[:200].rstrip(".")
        # A wrong token or address can be put right and the message sent again; rejected content cannot.
        return Outcome("refused", f"Not sent: analyst-desk refused it: {why}.", final=status in (400, 413))
    return Outcome("waiting", RETRY_WORDS)


def _deliver(state: dict, day: str) -> Outcome:
    """Send a waiting day, and forget it unless it is to be tried again."""
    body = state["pending"][day]
    outcome = _post(body)
    if outcome.state == "sent" or outcome.final:
        del state["pending"][day]
    return outcome


def send_pending() -> dict[str, Outcome]:
    """Try every waiting day again: what the page does when it opens and on Send now. Once analyst-desk
    can't be reached, the later days wait untried, since each try would take its whole timeout."""
    if not enabled():
        return {}
    with LOCK:
        try:
            state = _read_state()
            outcomes: dict[str, Outcome] = {}
            outcome = None
            for day in sorted(state["pending"]):
                if outcome is None or not outcome.unreachable:
                    outcome = _deliver(state, day)
                outcomes[day] = outcome
            if outcomes:
                _write_state(state)
        except Exception as error:  # noqa: BLE001: the page calls this while it is drawn
            return {"": _refusal(error)}
    return outcomes


def _same_batch(held: list[str], paths: list[Path]) -> list[Path]:
    """The files of an upload that was held for an account to add, when one of them is imported again: the whole
    batch, so the day goes out complete. An upload of other files replaces the day instead."""
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    earlier = {digest(Path(name)): Path(name) for name in held if Path(name).is_file()}
    now = {digest(path): path for path in paths}
    if not earlier.keys() & now.keys():
        return paths
    if now.keys() - earlier.keys():  # a file new to the day may stand in for a held one that was refused
        earlier = {key: path for key, path in earlier.items() if _readable(path)}
    return [*{**earlier, **now}.values()]


def _readable(path: Path) -> bool:
    try:
        read_export(path)
    except Exception:  # noqa: BLE001
        return False
    return True


def _send_day(state: dict, day: str, files: list[tuple[Path, Export]]) -> Outcome:
    """Merge one day's files and send them. A later file's account replaces an earlier one's."""
    paths = [path for path, _ in files]
    batch = _same_batch(state["held"].get(day, []), paths)
    exports = [dict(files).get(path) or read_export(path) for path in batch]
    state["pending"].pop(day, None)  # a later upload of a day wins, even one that cannot be sent
    if any(export.not_set_up for export in exports):
        state["held"][day] = [str(path) for path in batch]
        return Outcome("refused", ADD_THEM_WORDS)
    state["held"].pop(day, None)
    accounts: dict[str, list[dict]] = {}
    for export in exports:
        accounts.update(export.accounts)
    body = message(day, accounts)
    if not body["positions"]:
        return Outcome("refused", "Not sent: the file has no investment account.")
    state["pending"][day] = body
    _write_state(state)  # kept before it is tried, so a page closed meanwhile loses nothing
    return _deliver(state, day)


def _refusal(error: Exception) -> Outcome:
    if isinstance(error, Unsendable):
        return Outcome("refused", f"Not sent: {error}")
    if isinstance(error, load.LoadError):  # its words may quote a cell, so they stay with the import's own line
        return Outcome("refused", OTHER_FILE_WORDS)
    return Outcome("refused", f"Not sent: something went wrong ({type(error).__name__}).")


def _positions_file(path: Path) -> tuple[bool, str | None]:
    """Whether a file reads as a positions download (by its name, its header or, where the header is not one
    Finance knows, its "Date downloaded" line), and its day when that can be told."""
    named = bool(load.POSITIONS_DATE.search(path.name))
    try:
        content = load.read_text(path)
        rows = list(csv.reader(io.StringIO(content, newline="")))
        try:
            header_index, institution, _ = load.find_header(rows, content)
        except load.LoadError:
            header_index, institution = -1, None
        footer = institution is None and any(load.DOWNLOADED.search(" ".join(row)) for row in rows)
        if not (named or footer or institution == load.POSITIONS):
            return False, None
        return True, load.positions_date(path.name, rows, header_index)
    except Exception:  # noqa: BLE001: a file that can't be read is known by its name alone
        return named, load.positions_date(path.name, [], 0) if named else None


def after_import(paths: list[Path], results: list[dict]) -> None:
    """Send what an import brought, and put each positions file's line on its result as "desk" and
    "desk_state". A day goes out whole or not at all: analyst-desk replaces the day it is sent. It never
    raises: the import has happened, whatever becomes of the sending."""
    if not enabled():
        return
    by_name = {result.get("file"): result for result in results}
    days: dict[str, list[tuple[Path, Export]]] = {}
    failed: dict[str, Outcome] = {}  # days with a file that can't go
    refused: dict[str | None, list[Path]] = {}  # those files, by day; None where it can't be told
    names: dict[str, list[str]] = {}
    outcomes: dict[str, Outcome] = {}
    with LOCK:
        state = _read_state()
        for path in paths:
            result = by_name.get(path.name)
            imported = result is not None and "error" not in result
            if imported and (result.get("institution") != load.POSITIONS or result.get("downloaded")):
                continue  # a feed's day isn't sent over the one from your own download
            if imported:
                try:
                    export = read_export(path)
                except Exception as error:  # noqa: BLE001: said on the page, and the import stands
                    outcomes[path.name] = why = _refusal(error)
                    day = _positions_file(path)[1]
                else:
                    days.setdefault(export.day, []).append((path, export))
                    names.setdefault(export.day, []).append(path.name)
                    continue
            else:
                positions, day = _positions_file(path)
                if not positions:
                    continue
                why = Outcome("refused", OTHER_FILE_WORDS)
            refused.setdefault(day, []).append(path)
            if day:
                failed[day] = why
        undated = refused.get(None, [])
        for day in {*failed, *(days if undated else ())}:  # nor does its older message stay
            state["pending"].pop(day, None)
            files = days.get(day, [])
            if any(export.not_set_up for _, export in files):  # so "Add them" can't send part of the day
                state["held"][day] = [str(path) for path in
                                      [*(path for path, _ in files), *refused.get(day, []), *undated]]
            else:
                state["held"].pop(day, None)
        for day in sorted(days):
            try:
                blocked = failed.get(day) or (Outcome("refused", NO_DAY_WORDS) if undated else None)
                outcome = blocked or _send_day(state, day, days[day])
            except Exception as error:  # noqa: BLE001
                outcome = _refusal(error)
            outcomes.update(dict.fromkeys(names[day], outcome))
        if outcomes or refused:
            try:
                _write_state(state)
            except OSError:
                pass  # the line on the page still says what happened
    day_of = {path.name: day for day, files in days.items() for path, _ in files}
    for name, outcome in outcomes.items():
        by_name[name] |= {"desk": outcome.text, "desk_state": outcome.state, "desk_day": day_of.get(name)}
