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

Before anything is written, every file that would be shared is checked for:

  * email addresses, apart from example.com ones and GitHub's noreply ones;
  * US phone numbers, apart from 555 ones;
  * your name and email as git knows them;
  * your own accounts' names and Fidelity labels and names, from data/accounts.toml and from the
    private tests/accounts.samples.toml, apart from ones the example files use too and Fidelity's
    own names for its kinds of account (FIDELITY_STOCK_NAMES);
  * your salary and the typed amounts in data/budget.toml, from $1,000 up;
  * this Mac's tailnet address and names, from data/phone.json, if the data folder still has one
    from phone access (removed 18 Dec 2026), so an old one can never ship.

Those data files are read in two places: the main checkout's data folder, also from a worktree and
whatever FINANCE_DATA_DIR says, and the folder FINANCE_DATA_DIR names when that is another one.
When neither has accounts.toml or budget.toml, as in CI or a fresh copy of the public repo, the
check still passes (there is nothing personal there to read) but says what it didn't look for. An
export stops then and writes nothing.

A hit stops it and names the file, the line and what was found. On real data, run it in your own
terminal: it reads the data folder.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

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
    "formats.py", "fund_prices.py", "load.py", "ofx.py", "queries.py", "receipts.py", "scrub.py", "statements.py", "updates.py",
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

# A line that may name a person: the copyright holder.
ALLOWED_LINES = {"LICENSE": re.compile(r"^Copyright \(c\) ")}
NOT_SCANNED = {"uv.lock"}  # hashes and versions, written by uv

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Not addresses: the examples' own, GitHub's, Claude's co-author line, and the @2x.png that names a
# Retina image in the Desktop app's iconset (icon.py).
SAFE_EMAIL = re.compile(r"@example\.(com|org|net)$|^git@github\.com$|@users\.noreply\.github\.com$|"
                        r"^noreply@anthropic\.com$|@\dx\.png$", re.I)
PHONE_NUMBER = re.compile(r"(?<![\d.])\(?(\d{3})\)?[ .-](\d{3})[ .-]\d{4}(?![\d.])")


def is_engine(path: str) -> bool:
    """Whether a repo path is part of what's shared."""
    return path not in PRIVATE and any(fnmatch.fnmatch(path, pattern) for pattern in ENGINE)


def git(*args: str) -> str:
    # UTF-8, not the platform's: Windows would decode git's output as cp1252 and fail on a file's text.
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout


def tree_files(ref: str) -> dict[str, str]:
    """Every path in a commit's tree, with its mode ("100644", or "100755" for an executable)."""
    found = {}
    for line in git("ls-tree", "-r", ref).splitlines():
        meta, _, path = line.partition("\t")
        found[path] = meta.split()[0]
    return found


def engine_files(untracked: bool = False, ref: str = "HEAD") -> list[str]:
    """The shared files in a commit's tree (HEAD unless ref says otherwise); or, when asked, the
    shared files of the working copy, untracked ones that aren't ignored included."""
    if untracked:
        listed = git("ls-files").splitlines() + git("ls-files", "--others", "--exclude-standard").splitlines()
        return sorted({path for path in listed if is_engine(path) and (ROOT / path).is_file()})
    return sorted(path for path in tree_files(ref) if is_engine(path))


def account_terms(path: Path) -> list[str]:
    """Account names, Fidelity labels and the Fidelity names the page learned, in one accounts file."""
    if not path.exists():
        return []
    with path.open("rb") as file:
        raw = tomllib.load(file)
    return [str(text) for entry in raw.get("account", [])
            for text in [entry.get("name"), entry.get("fidelity_label"), *entry.get("fidelity_names", [])] if text]


def amount_patterns(value: float) -> list[str]:
    """How an amount of $1,000 or more might be written: 2150, 2,150, 2_150, with or without cents."""
    whole = int(value)
    forms = {f"{whole}", f"{whole:,}", f"{whole:_}"}
    if value != whole:
        forms |= {f"{value:.2f}", f"{value:,.2f}"}
    return sorted(forms)


def main_data() -> Path:
    """The main checkout's data folder, which a worktree doesn't have one of."""
    return updates.main_checkout(ROOT) / "data"


def data_files(path: Path, main: Path) -> list[Path]:
    """Where one personal file is: `path` (in the folder FINANCE_DATA_DIR names, else this checkout's
    data/) and the file of that name in `main`, whichever exist, each once."""
    return list({found.resolve(): found for found in (main / path.name, path) if found.exists()}.values())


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
        with budget.open("rb") as file:
            plan = tomllib.load(file)
        amounts = [plan.get("income", {}).get("salary", 0)]
        amounts += [line.get("monthly", 0) for line in plan.get("line", [])]
        amounts += [adjustment.get(key, 0) for adjustment in plan.get("adjustment", []) for key in ("set", "add")]
        for amount in amounts:
            if isinstance(amount, (int, float)) and not isinstance(amount, bool) and abs(amount) >= 1_000:
                amount = abs(amount)
                found += [("an amount in your budget", form) for form in amount_patterns(amount)]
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
    return [(label, term_pattern(term)) for label, term in sorted(unique)]


def term_pattern(term: str) -> re.Pattern:
    """A term as a whole word, without regard to case. Underscores and hyphens count as breaks
    between words, so a name inside a snake_case identifier is found too, and a space in the term
    matches a space, underscore or hyphen: "Rainy Day" finds test_from_rainy_day."""
    body = r"[ _-]".join(re.escape(part) for part in term.split(" "))
    return re.compile(rf"(?<![A-Za-z0-9$]){body}(?![A-Za-z0-9]|[,.]\d)", re.I)


def scan(texts: dict[str, str], terms: list[tuple[str, re.Pattern]]) -> list[str]:
    """Every line that carries personal data, as 'path:line: what was found'."""
    hits = []
    for path, text in texts.items():
        if path in NOT_SCANNED:
            continue
        allowed = ALLOWED_LINES.get(path)
        for number, line in enumerate(text.splitlines(), start=1):
            if allowed and allowed.search(line):
                continue
            for address in EMAIL.findall(line):
                if not SAFE_EMAIL.search(address):
                    hits.append(f"{path}:{number}: an email address")
            for match in PHONE_NUMBER.finditer(line):
                if match.group(2) != "555":
                    hits.append(f"{path}:{number}: a phone number")
            for label, pattern in terms:
                if pattern.search(line):
                    hits.append(f"{path}:{number}: {label}")
    return hits


def committed_texts(files: list[str], ref: str = "HEAD") -> dict[str, str]:
    """Each file as it stands in a commit."""
    return {path: git("show", f"{ref}:{path}") for path in files}


def export(target: Path, ref: str = "HEAD", label: str | None = None) -> int:
    """Check, then write the engine files of a commit into target, removing files the export no
    longer has. target's own .git and VERSION are left alone; with a label, VERSION is written."""
    if ref == "HEAD" and git("status", "--porcelain", "--untracked-files=no").strip():
        print("Commit or stash your changes first: an export is a commit, not what's on disk.", file=sys.stderr)
        return 1
    if missing := unchecked():
        print(f"Not exported. {unchecked_note(missing)}", file=sys.stderr)
        return 1
    modes = tree_files(ref)
    files = sorted(path for path in modes if is_engine(path))
    texts = committed_texts(files, ref)
    hits = scan(texts, personal_terms())
    if hits:
        print("Not exported: these lines carry personal data.", *hits, sep="\n  ", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)
    for existing in sorted(target.rglob("*"), reverse=True):
        relative = existing.relative_to(target).as_posix()
        if relative in (".git", VERSION_FILE) or relative.startswith(".git/"):
            continue
        if existing.is_file() and relative not in texts:
            existing.unlink()
        elif existing.is_dir() and not any(existing.iterdir()):
            existing.rmdir()
    for path in files:
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(subprocess.run(["git", "show", f"{ref}:{path}"], cwd=ROOT,
                                               capture_output=True, check=True).stdout)
        destination.chmod(0o755 if modes[path] == "100755" else 0o644)  # keeps install.sh executable
    if label:
        (target / VERSION_FILE).write_text(label + "\n")
    commit = git("rev-parse", "--short", ref).strip()
    named = f", labeled {label}" if label else ""
    print(f"Exported {len(files)} files from {ref} ({commit}) to {target}{named}. Read the diff there, then commit and push.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the shareable files, or check them for personal data.")
    parser.add_argument("target", nargs="?", type=Path, help="the folder to export into")
    parser.add_argument("--check", action="store_true", help="only check this copy, untracked files included")
    parser.add_argument("--ref", default="HEAD", help="the commit to export (default HEAD; origin/main needs no checkout)")
    parser.add_argument("--label", help="the release's label, written into VERSION in the target")
    args = parser.parse_args(argv)
    if args.check:
        files = engine_files(untracked=True)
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
            print(unchecked_note(missing))
        else:
            print(f"{len(files)} files checked: nothing personal.")
        return 0
    if not args.target:
        parser.error("give a folder to export into, or --check")
    return export(args.target.resolve(), args.ref, args.label)


if __name__ == "__main__":
    sys.exit(main())
