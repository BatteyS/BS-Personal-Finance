"""Copy the shareable part of this tracker into another folder, and check that nothing personal
goes with it. The public repository, BS-Personal-Finance, is made from these exports.

    uv run export_public.py ../BS-Personal-Finance   # export HEAD into a clone of the public repo
    uv run export_public.py --ref origin/main --label BS-Personal-Finance-v1.20 ../BS-Personal-Finance
    uv run export_public.py --check                   # only check this copy; CI runs it on every push

What is shared is the engine: the code, the example files, the tests and the README, listed in
ENGINE below. Personal files never are: the data folder (which git ignores anyway), the spec,
the scrubbed samples and the accounts they came from, and the export hook. Only files git tracks
are exported, and only as they stand in a commit (HEAD, or the ref --ref names, so an export of
origin/main needs no checkout), so an export is a commit and not whatever is on disk. --label
writes the release's label into VERSION in the target, which a copy with no git history to read
(the container) shows as its version.

An export goes into a missing or empty folder, or into a clone of the public repo with nothing
uncommitted in the files git tracks, since it overwrites and deletes those. It refuses a checkout of
this repository and a clone that holds no earlier export.

Before anything is written, every file that would be shared, its name included, is checked for:

  * email addresses, apart from example.com ones and GitHub's noreply ones;
  * US phone numbers, apart from 555 ones;
  * home-network addresses: the private IPv4 and IPv6 ranges, and the ones Tailscale gives out;
  * your name and email as git knows them;
  * your own accounts' names and Fidelity labels and names, from data/accounts.toml and from the
    private tests/accounts.samples.toml, apart from ones the example files use too and Fidelity's
    own names for its kinds of account (FIDELITY_STOCK_NAMES);
  * your salary, the other amounts you typed under [income] and [hsa], and those of your lines and
    adjustments, in data/budget.toml, from $1,000 up, also with a $ in front or .00 behind. Left
    out: the [tax] figures, which are the law's, and under [income] and [hsa] an IRS limit
    (config.CAPS) or a whole thousand up to $10,000, which any code holds;
  * your server's address, from data/server.url, and the domain it is in;
  * this Mac's tailnet address and names, from data/phone.json, if the data folder still has one
    from phone access (removed 18 Dec 2026), so an old one can never ship.

Those data files are read in two places: the main checkout's data folder, also from a worktree and
whatever FINANCE_DATA_DIR says, and the folder FINANCE_DATA_DIR names when that is another one.
With no server.url the check says that it looked for no server's address, and goes on.
When neither has accounts.toml or budget.toml, as in CI or a fresh copy of the public repo, the
check still passes (there is nothing personal there to read) but says what it didn't look for. An
export stops then and writes nothing.

A hit stops it and names the file, the line (or "its name") and what was found. On real data,
run it in your own terminal: it reads the data folder.
"""

from __future__ import annotations

import argparse
import fnmatch
import ipaddress
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import config
import updates

ROOT = Path(__file__).resolve().parent

# What a copy of the tracker is made of. Everything else stays private.
ENGINE = [
    ".claude/settings.json", ".github/*", ".gitignore", ".python-version", ".streamlit/config.toml",
    "CLAUDE.md", "LICENSE", "README.md", "pyproject.toml", "uv.lock",
    "accounts.example.toml", "budget.example.toml", "categories.example.toml", "formats.example.toml",
    "rules.example.csv", "item_rules.example.csv",
    "actions.py", "budget.py", "categorize.py", "config.py", "dashboard.py", "db.py", "desk_send.py", "export_public.py",
    "feeds.py", "formats.py", "fund_prices.py", "load.py", "ofx.py", "queries.py", "receipts.py", "scrub.py", "statements.py", "updates.py",
    "install.sh", "launch.sh", "install.ps1", "launch.pyw", "hosts.py", "phone_cleanup.py", "icon.py", "tokens.py", "assets/*",
    "Dockerfile", ".dockerignore", "docker-compose.yml", "deploy/*",
    "tests/*",
]
# Never shared, even where a pattern above would take it.
PRIVATE = ["tests/accounts.samples.toml", "tests/test_samples.py", "tests/test_export_due.py"]
# Written into the target by --label, never part of the engine, and left alone by an export without one.
VERSION_FILE = "VERSION"
# Files whose terms are generic by definition: a term that appears in them is never personal.
GENERIC = ["accounts.example.toml", "tests/accounts.toml"]
# Fidelity's own names for its kinds of account, which an account goes by until you give it a
# nickname. The page records them as fidelity_names, but they say nothing about whose the account
# is, so they're never personal terms. An employer's plan name or a nickname of your own still is.
FIDELITY_STOCK_NAMES = {
    "INDIVIDUAL", "INDIVIDUAL - TOD", "JOINT WROS", "JOINT WROS - TOD", "CASH MANAGEMENT",
    "CASH MANAGEMENT (INDIVIDUAL)", "CASH MANAGEMENT (JOINT WROS)", "ROTH IRA", "TRADITIONAL IRA",
    "ROLLOVER IRA", "SEP IRA", "SIMPLE IRA", "HEALTH SAVINGS ACCOUNT",
}
SAMPLE_ACCOUNTS = ROOT / "tests" / "accounts.samples.toml"
PHONE = config.DATA_DIR / "phone.json"
SERVER = config.DATA_DIR / "server.url"

# A line that may name a person: the copyright holder.
ALLOWED_LINES = {"LICENSE": re.compile(r"^Copyright \(c\) ")}
NOT_SCANNED = {"uv.lock"}  # hashes and versions, written by uv

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Not addresses: the examples' own, GitHub's, Claude's co-author line, and the @2x.png that names a
# Retina image in the Desktop app's iconset (icon.py).
SAFE_EMAIL = re.compile(r"@example\.(com|org|net)$|^git@github\.com$|@users\.noreply\.github\.com$|"
                        r"^noreply@anthropic\.com$|@\dx\.png$", re.I)
PHONE_NUMBER = re.compile(r"(?<![\d.])\(?(\d{3})(?:\)[ .-]?|[ .-])(\d{3})[ .-]\d{4}(?!\d|\.\d)")
# An address on a home network: 10.*, 172.16-31.*, 192.168.*, Tailscale's 100.64-127.*, and IPv6's fc and fd.
OCTET = r"\.(?:25[0-5]|2[0-4]\d|1\d\d|\d\d?)"
HOME_ADDRESS = re.compile(
    rf"(?<![A-Za-z0-9.])(?:10{OCTET}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
    rf"{OCTET}{OCTET}(?![A-Za-z0-9]|\.\d)|(?<![\w:])f[cd][0-9a-f]{{2}}(?::[0-9a-f]{{0,4}}){{2,7}}(?!\w)", re.I)


def is_engine(path: str) -> bool:
    """Whether a repo path is part of what's shared."""
    return path not in PRIVATE and any(fnmatch.fnmatch(path, pattern) for pattern in ENGINE)


def git(*args: str, errors: str = "strict") -> str:
    # UTF-8, not the platform's: Windows would decode git's output as cp1252 and fail on a file's text.
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          errors=errors, check=True).stdout


def git_paths(*args: str) -> list[str]:
    """What a git command given -z lists. Without -z git quotes a name that isn't plain ASCII."""
    return [entry for entry in git(*args, errors="surrogateescape").split("\0") if entry]


def tree_files(ref: str) -> dict[str, str]:
    """Every path in a commit's tree, with its mode ("100644", or "100755" for an executable)."""
    found = {}
    for entry in git_paths("ls-tree", "-r", "-z", ref):
        meta, _, path = entry.partition("\t")
        found[path] = meta.split()[0]
    return found


def engine_files() -> list[str]:
    """The shared files of the working copy, untracked ones that aren't ignored included."""
    listed = git_paths("ls-files", "-z") + git_paths("ls-files", "-z", "--others", "--exclude-standard")
    return sorted({path for path in listed if is_engine(path) and (ROOT / path).is_file()})


def account_terms(path: Path) -> list[str]:
    """Account names, Fidelity labels and the Fidelity names the page learned, in one accounts file."""
    if not path.exists():
        return []
    raw = config.load_toml(path, ValueError)
    return [str(text) for entry in raw.get("account", [])
            for text in [entry.get("name"), entry.get("fidelity_label"), *entry.get("fidelity_names", [])] if text]


def amount_patterns(value: float) -> list[str]:
    """How an amount of $1,000 or more might be written: 2150, 2,150, 2_150, and with its cents when it
    has any (2,150.5 as well as 2,150.50). amount_pattern adds the $ and the .00."""
    value = round(value, 2)
    whole = int(value)
    forms = {f"{whole}", f"{whole:,}", f"{whole:_}"}
    if value != whole:
        cents = f"{value:.2f}".partition(".")[2]
        forms |= {f"{form}.{part}" for form in forms for part in (cents, cents.rstrip("0")) if part}
    return sorted(forms)


def main_data() -> Path:
    """The main checkout's data folder, which a worktree doesn't have one of."""
    return updates.main_checkout(ROOT) / "data"


def data_files(path: Path, main: Path) -> list[Path]:
    """Where one personal file is: `path` (in the folder FINANCE_DATA_DIR names, else this checkout's
    data/) and the file of that name in `main`, whichever exist, each once."""
    return list({found.resolve(): found for found in (main / path.name, path) if found.exists()}.values())


ROUND_FIGURES = range(1_000, 10_001, 1_000)  # in any code: the Dockerfile's user is 1000


def budget_amounts(plan: dict) -> list[float]:
    """Every amount in a budget that says something about its owner, whatever its size."""
    typed = [value for section in ("income", "hsa") for key, value in plan.get(section, {}).items()
             if (section, key) != ("income", "salary")]
    limits = {limit for caps in config.CAPS.values() for limit in caps.values()}
    amounts = [plan.get("income", {}).get("salary", 0)]
    amounts += [value for value in typed if is_amount(value) and value not in limits and value not in ROUND_FIGURES]
    amounts += [line.get("monthly", 0) for line in plan.get("line", [])]
    amounts += [adjustment.get(key, 0) for adjustment in plan.get("adjustment", []) for key in ("set", "add")]
    return [abs(amount) for amount in amounts if is_amount(amount)]


def is_amount(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def server_terms(text: str) -> list[str]:
    """What gives a server away, from server.url's text: its name or address, and the domain that name
    is in when it is a home's own (home.example.com, not example.com, which a site of yours may use)."""
    address = next(iter(text.split()), "")
    try:
        host = urlsplit(address if "//" in address else f"//{address}").hostname or ""
    except ValueError:  # not an address at all: look for it as it stands
        return [address]
    host = host.rstrip(".")
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    if "." not in host:
        return [f"//{host}"] if host else []  # a bare name, such as "server", is a word too
    domain = host.partition(".")[2]
    return [host, domain] if domain.count(".") >= 2 else [host]


def no_server_note() -> str:
    """What to add to a pass when there was no server.url to read."""
    return "" if data_files(SERVER, main_data()) else " No server.url in the data folder, so no server's address was looked for."


def unchecked() -> list[str]:
    """The kinds of personal terms there is no file to read from."""
    main = main_data()
    kinds = {"your account names (accounts.toml)": config.ACCOUNTS_PATH,
             "your salary and budget amounts (budget.toml)": config.BUDGET_PATH}
    return [kind for kind, path in kinds.items() if not data_files(path, main)]


def unchecked_note(kinds: list[str]) -> str:
    return (f"Not checked: {' and '.join(kinds)}. No such file in the main checkout's data folder "
            "or the one FINANCE_DATA_DIR names.")


def upper(term: str) -> str:
    """A term uppercased with its spaces collapsed, the form account names are compared in."""
    return " ".join(term.upper().split())


def personal_terms() -> list[tuple[str, re.Pattern]]:
    """(what it is, pattern) for everything that would identify this copy's owner, read from
    their own files."""
    found: list[tuple[str, str]] = []
    amounts: set[str] = set()
    for key in ("name", "email"):
        value = subprocess.run(["git", "config", f"user.{key}"], cwd=ROOT, capture_output=True, text=True,
                               encoding="utf-8", errors="replace").stdout.strip()
        if value:
            found.append((f"your git user.{key}", value))
    generic = {upper(term) for name in GENERIC for term in account_terms(ROOT / name)} | FIDELITY_STOCK_NAMES
    main = main_data()
    for source in (*data_files(config.ACCOUNTS_PATH, main), SAMPLE_ACCOUNTS):
        for term in account_terms(source):
            if upper(term) not in generic and len(term) >= 4:
                found.append((f"an account in {source.name}", term))
    for budget in data_files(config.BUDGET_PATH, main):
        for amount in budget_amounts(config.load_toml(budget, ValueError)):
            if amount >= 1_000:
                amounts.update(amount_patterns(amount))
    for server in data_files(SERVER, main):
        found += [("your server's address", term) for term in server_terms(server.read_text("utf-8-sig", "replace"))]
    for phone in data_files(PHONE, main):
        access = json.loads(phone.read_text())
        host = str(access.get("host") or "")
        if host:
            mac, _, rest = host.partition(".")
            found += [("your Mac's tailnet address", host), ("your Mac's name on your tailnet", mac),
                      ("your tailnet's name", rest.partition(".")[0])]
        if access.get("login"):
            found.append(("your Tailscale login", str(access["login"])))
    unique = {(label, term) for label, term in found if len(term) >= 3}
    return ([(label, term_pattern(term)) for label, term in sorted(unique)]
            + [("an amount in your budget", amount_pattern(form)) for form in sorted(amounts)])


def term_pattern(term: str) -> re.Pattern:
    """A term as a whole word, without regard to case. Underscores and hyphens count as breaks
    between words, so a name inside a snake_case identifier is found too, and a space in the term
    matches a space, underscore or hyphen: "Rainy Day" finds test_from_rainy_day."""
    body = r"[ _-]".join(re.escape(part) for part in term.split())
    return re.compile(rf"(?<![A-Za-z0-9$]){body}(?![A-Za-z0-9]|[,.]\d)", re.I)


def amount_pattern(form: str) -> re.Pattern:
    """An amount as a whole number, also with a dollar sign in front ($2,150) or zero cents behind it
    (2,150.00), but not as part of a longer one (12,150 or 2,150.75)."""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(form)}(?:\.0+)?(?![A-Za-z0-9]|[,.]\d)")


def found_in(line: str, terms: list[tuple[str, re.Pattern]]) -> list[str]:
    """What one line, or a file's name, holds of personal data."""
    found = ["an email address" for address in EMAIL.findall(line) if not SAFE_EMAIL.search(address)]
    found += ["a phone number" for match in PHONE_NUMBER.finditer(line) if match.group(2) != "555"]
    if HOME_ADDRESS.search(line):
        found.append("a home-network address")
    return found + [label for label, pattern in terms if pattern.search(line)]


def scan(texts: dict[str, str], terms: list[tuple[str, re.Pattern]]) -> list[str]:
    """Every file name and line that carries personal data, as 'path: its name: what was found' and
    'path:line: what was found'."""
    hits = []
    for path, text in texts.items():
        hits += [f"{path}: its name: {what}" for what in found_in(path, terms)]
        if path in NOT_SCANNED:
            continue
        allowed = ALLOWED_LINES.get(path)
        for number, line in enumerate(text.splitlines(), start=1):
            if allowed and allowed.search(line):
                continue
            hits += [f"{path}:{number}: {what}" for what in found_in(line, terms)]
    return hits


def committed_texts(files: list[str], ref: str = "HEAD") -> dict[str, str]:
    """Each file as it stands in a commit, to be checked. A picture or a font isn't UTF-8, so what
    can't be decoded is replaced, as --check does; export copies the bytes themselves."""
    return {path: git("show", f"{ref}:{path}", errors="replace") for path in files}


def tracked_in(target: Path) -> list[str] | None:
    """The files target's own git tracks: none for a missing or empty folder, and None for a place no
    export may go, a file or a folder that holds something and isn't the top of a git clone."""
    if not target.exists() or (target.is_dir() and not any(target.iterdir())):
        return []
    if not target.is_dir():
        return None
    # Naming the git folder keeps git from finding a repository further up instead.
    listed = subprocess.run(["git", f"--git-dir={target / '.git'}", f"--work-tree={target}", "ls-files", "-z"], cwd=target,
                            capture_output=True, text=True, encoding="utf-8", errors="surrogateescape")
    return [path for path in listed.stdout.split("\0") if path] if listed.returncode == 0 else None


def refusal(target: Path, tracked: list[str]) -> str | None:
    """Why no export may go into the git clone target, which tracks these files; None when one may."""
    if updates.main_checkout(target).resolve() == updates.main_checkout(ROOT).resolve():
        return "is a checkout of this repository"
    if "export_public.py" not in tracked:
        return "is a git clone with no earlier export in it (no export_public.py)"
    changes = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=target, capture_output=True)
    if changes.returncode != 0 or changes.stdout.strip():
        return "has changes that are not committed"
    return None


def remove_stale(target: Path, stale: list[str]) -> None:
    """Delete these files from target, and each folder that leaves empty. A file behind a linked
    folder is somewhere else, so it stays."""
    target = target.resolve()
    for path in stale:
        existing = target / path
        if existing.parent.resolve() != existing.parent or not (existing.is_file() or existing.is_symlink()):
            continue
        existing.unlink()
        for folder in existing.parents:
            if folder == target or any(folder.iterdir()):
                break
            folder.rmdir()


def export(target: Path, ref: str = "HEAD", label: str | None = None) -> int:
    """Check, then write the engine files of a commit into target, a clone of the public repo with
    nothing uncommitted or a missing or empty folder, removing the files its git tracks that the
    export no longer has. What git doesn't track there (a data folder, .venv), .git and VERSION are
    left alone, and stops the export where it would write; with a label, VERSION is written."""
    if ref == "HEAD" and git("status", "--porcelain", "--untracked-files=no").strip():
        print("Commit or stash your changes first: an export is a commit, not what's on disk.", file=sys.stderr)
        return 1
    tracked = tracked_in(target)
    if tracked is None:
        print(f"Not exported: {target} is neither an empty folder nor the top of a git clone. Nothing there was changed.",
              file=sys.stderr)
        return 1
    if tracked and (why := refusal(target, tracked)):
        print(f"Not exported: {target} {why}. Nothing there was changed.", file=sys.stderr)
        return 1
    if missing := unchecked():
        print(f"Not exported. {unchecked_note(missing)}", file=sys.stderr)
        return 1
    commit = git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()  # once: a fetch can move the ref meanwhile
    modes = tree_files(commit)
    files = sorted(path for path in modes if is_engine(path))
    texts = committed_texts(files, commit)
    hits = scan(texts, personal_terms())
    if hits:
        print("Not exported: these lines carry personal data.", *hits, sep="\n  ", file=sys.stderr)
        return 1
    top = target.resolve()
    written = [*files, *([VERSION_FILE] if label else [])]
    if clash := [path for path in written if (path not in tracked and os.path.lexists(target / path))
                 or not (target / path).resolve().is_relative_to(top)]:
        print(f"Not exported: {target} has files of its own, or links, where the export would write: {', '.join(clash)}. "
              "Nothing there was changed.", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)
    remove_stale(target, [path for path in tracked if path not in texts and path != VERSION_FILE])
    for path in files:
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(subprocess.run(["git", "show", f"{commit}:{path}"], cwd=ROOT,
                                               capture_output=True, check=True).stdout)
        destination.chmod(0o755 if modes[path] == "100755" else 0o644)  # keeps install.sh executable
    if label:
        (target / VERSION_FILE).write_text(label + "\n")
    short = git("rev-parse", "--short", commit).strip()
    named = f", labeled {label}" if label else ""
    print(f"Exported {len(files)} files from {ref} ({short}) to {target}{named}. Read the diff there, then commit and push."
          f"{no_server_note()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the shareable files, or check them for personal data.")
    parser.add_argument("target", nargs="?", type=Path, help="the folder to export into")
    parser.add_argument("--check", action="store_true", help="only check this copy, untracked files included")
    parser.add_argument("--ref", default="HEAD", help="the commit to export (default HEAD; origin/main needs no checkout)")
    parser.add_argument("--label", help="the release's label, written into VERSION in the target")
    args = parser.parse_args(argv)
    if args.check:
        files = engine_files()
        hits = scan({path: (ROOT / path).read_text(encoding="utf-8", errors="replace") for path in files},
                    personal_terms())
        missing = unchecked()
        if hits:
            print("Personal data in files that would be shared:", *hits, sep="\n  ", file=sys.stderr)
            if missing:
                print(unchecked_note(missing), file=sys.stderr)
            return 1
        if missing:
            # Still 0: CI and a public copy have no data folder by design, and must go on passing.
            print(f"{len(files)} files checked: no hits, but not everything was looked for.")
            print(f"{unchecked_note(missing)}{no_server_note()}")
        else:
            print(f"{len(files)} files checked: nothing personal.{no_server_note()}")
        return 0
    if not args.target:
        parser.error("give a folder to export into, or --check")
    return export(args.target.resolve(), args.ref, args.label)


if __name__ == "__main__":
    sys.exit(main())
