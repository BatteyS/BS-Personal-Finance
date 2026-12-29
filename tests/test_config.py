"""Tests for reading accounts files. Nothing here is real data."""

import codecs
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import config
import queries

HERE = Path(__file__).resolve().parent
GOOD = """
[contributions_per_year]
401k = 24
hsa = 24
roth = 12

[planned]
caps = ["hsa"]

[[account]]
key = "cash"
name = "Cash Management"
institution = "fidelity"
kind = "cash"
fidelity_label = "CASH MANAGEMENT"

[[account]]
key = "card"
institution = "amex"
kind = "credit"

[[transfer]]
accounts = ["cash", "card"]
hints = { card = "PAYMENT" }
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "accounts.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_good_file_reads_into_the_shapes_the_code_uses(tmp_path):
    settings = config.read_accounts(write(tmp_path, GOOD))
    assert settings["accounts"]["cash"] == {"institution": "fidelity", "kind": "cash", "cap_key": None,
                                            "name": "Cash Management", "fidelity_label": "CASH MANAGEMENT"}
    assert settings["accounts"]["card"]["name"] == "card"  # the key, when no name is given
    assert settings["transfer_pairs"] == [{"accounts": ("cash", "card"), "hints": {"card": "PAYMENT"}}]
    assert settings["planned_caps"] == {"hsa"}
    assert settings["contributions_per_year"] == {"401k": 24, "hsa": 24, "roth": 12}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (('institution = "amex"', 'institution = "Big Bank!"'), "institution must be a short lowercase name"),
        (('kind = "credit"', 'kind = "mortgage"'), "kind must be one of"),
        (('kind = "credit"', 'kind = "credit"\ncap = "ira"'), "cap must be one of"),
        (('fidelity_label = "CASH MANAGEMENT"', ''), "needs a fidelity_label"),
        (('key = "card"', 'key = "cash"'), "a key of its own"),
        (('accounts = ["cash", "card"]', 'accounts = ["cash", "savings"]'), "two different accounts"),
        (('hints = { card = "PAYMENT" }', 'hints = { bofa = "PAYMENT" }'), "a hint must belong"),
        (('caps = ["hsa"]', 'caps = ["pension"]'), r"\[planned\] caps"),
        (('roth = 12', ''), "contributions_per_year"),
        (('roth = 12', 'roth = 0'), "contributions_per_year"),
        (('[[account]]', '[[account'), "isn't valid TOML"),
        (('[[account]]\nkey = "cash"', '[account]\nkey = "cash"'), "isn't valid TOML.*; write each account under its own"),
        (('[[account]]\nkey = "card"', '[account]  # mine\nkey = "card"'), "isn't valid TOML.*; write each account under its own"),
        (('[[transfer]]', '[transfer]'), r"write each transfer under its own \[\[transfer\]\] header"),
        (('[planned]', '[[planned]]'), r"write planned as one \[planned\] table"),
        (('[contributions_per_year]', '[[contributions_per_year]]'), "write contributions_per_year as one"),
        (('fidelity_label = "CASH MANAGEMENT"', 'fidelity_names = "CASH MANAGEMENT"'), "fidelity_names must be a list"),
        (('fidelity_label = "CASH MANAGEMENT"', 'fidelity_names = []'), "needs a fidelity_label"),
        (('kind = "credit"', 'kind = "credit"\nfidelity_label = "cash  management"'), "is cash's too"),
        (('kind = "credit"', 'kind = "credit"\nfidelity_names = ["Cash Management"]'), "is cash's too"),
        (('fidelity_label = "CASH MANAGEMENT"', 'fidelity_label = 401'), "fidelity_label must be text in quotes"),
        (('kind = "credit"', 'kind = ["credit"]'), "kind must be text in quotes"),
        (('name = "Cash Management"', 'name = 401'), "name must be text in quotes"),
        (('key = "card"', 'key = 5'), "key must be text in quotes"),
        (('key = "card"', 'key = ["card"]'), "key must be text in quotes"),
        (('accounts = ["cash", "card"]', 'accounts = 5'), "two different accounts"),
        (('accounts = ["cash", "card"]', 'accounts = [["cash"], "card"]'), "two different accounts"),
        (('hints = { card = "PAYMENT" }', 'hints = 5'), "hints must be a table"),
        (('hints = { card = "PAYMENT" }', 'hints = { card = 5 }'), "hints must be a table"),
        (('caps = ["hsa"]', 'caps = 5'), r"\[planned\] caps"),
        (('caps = ["hsa"]', 'caps = [["hsa"]]'), r"\[planned\] caps"),
    ],
)
def test_problems_are_named(tmp_path, change, message):
    old, new = change
    with pytest.raises(config.AccountsError, match=message):
        config.read_accounts(write(tmp_path, GOOD.replace(old, new, 1)))


def test_a_settings_file_not_saved_as_utf_8_is_named(tmp_path):
    accounts, categories = tmp_path / "accounts.toml", tmp_path / "categories.toml"
    accounts.write_bytes(GOOD.replace("Cash Management", "Caf\u00e9 cash").encode("cp1252"))
    categories.write_bytes('spending = ["caf\u00e9"]\n'.encode("cp1252"))
    with pytest.raises(config.AccountsError, match="^accounts.toml isn't saved as UTF-8"):
        config.read_accounts(accounts)
    for read in (config.read_categories, config.read_source_categories, config.read_subcategories):
        with pytest.raises(config.CategoriesError, match="^categories.toml isn't saved as UTF-8"):
            read(categories)


def test_names_the_page_learned_do_for_a_fidelity_label(tmp_path):
    text = GOOD.replace('fidelity_label = "CASH MANAGEMENT"', 'fidelity_names = ["CASH MANAGEMENT", "CASH MGMT"]')
    cash = config.read_accounts(write(tmp_path, text))["accounts"]["cash"]
    assert cash["fidelity_names"] == ["CASH MANAGEMENT", "CASH MGMT"] and "fidelity_label" not in cash


def in_image(path: str) -> bool:
    """Whether .dockerignore lets a file into the image. Each line is matched against the path and the
    folders it is in, from the top, and the last one that matches decides, as Docker does: * stays
    within a folder, **/ is any number of folders, and upper and lower case differ."""
    parts, kept = path.split("/"), True
    for line in (HERE.parent / ".dockerignore").read_text(encoding="utf-8").splitlines():
        pattern = line.strip().removeprefix("!").rstrip("/")
        if not pattern or pattern.startswith("#"):
            continue
        body = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*", "[^/]*").replace(r"\[", "[").replace(r"\]", "]")
        if any(re.fullmatch(body, "/".join(parts[:end])) for end in range(1, len(parts) + 1)):
            kept = line.startswith("!")
    return kept


def test_the_image_keeps_the_code_and_every_example_file():
    """The page copies the examples into an empty data folder, so one left out crashes the
    container's first import."""
    examples = sorted(path.name for path in HERE.parent.glob("*.example.*"))
    assert "item_rules.example.csv" in examples and "rules.example.csv" in examples
    for name in (*examples, "dashboard.py", "db.py", "pyproject.toml", "uv.lock", "assets/tokens.css", ".streamlit/config.toml"):
        assert in_image(name), f"{name} is left out of the image"


@pytest.mark.parametrize("folder", ["", "old/", "old/2026/october/"])
def test_no_folder_lets_real_data_into_the_image(folder):
    for kind in ("csv", "xls", "xlsx", "ofx", "qfx", "qbo", "db", "sqlite", "sqlite3"):
        for name in (f"stmt.{kind}", f"Chase1234.{kind.upper()}"):
            assert not in_image(folder + name), folder + name
    for name in ("finance.db-wal", "budget.toml", "accounts.toml", ".env", "data/rules.toml", "exports/notes.txt",
                 "orders.zip", "Orders.ZIP", "finance.db.bak", ".env.local"):
        assert not in_image(folder + name), folder + name
    assert in_image(f"{folder}notes.toml") and not in_image("CLAUDE.local.md")


def git_ignores(*paths: str) -> set[str]:
    """Which of these paths .gitignore covers, whether they are tracked or not. Upper and lower case differ,
    as on Linux, also where git's own setting for this machine says otherwise (macOS, Windows)."""
    asked = subprocess.run(["git", "-c", "core.ignorecase=false", "-c", "core.excludesFile=", "check-ignore", "--no-index", "-z", "--stdin"],
                           cwd=HERE.parent, input="\0".join(paths).encode(), capture_output=True)  # bytes: Windows would write \r\n
    assert asked.returncode in (0, 1), asked.stderr
    return {path for path in asked.stdout.decode().split("\0") if path}


@pytest.mark.parametrize("folder", ["", "old/", "old/2026/october/", "samples/", "tests/"])
def test_git_never_takes_a_bank_file_in_capitals_or_not(folder):
    if not (HERE.parent / ".git").exists():
        pytest.skip("not a git checkout")
    names = [f"{folder}{name}" for kind in ("csv", "xls", "xlsx", "ofx", "qfx", "qbo")
             for name in (f"stmt.{kind}", f"Chase1234.{kind.upper()}", f"Export.{kind.capitalize()}")]
    names += [f"{folder}finance.{kind}" for kind in ("db", "sqlite", "sqlite3")]
    assert git_ignores(*names) == set(names)


@pytest.mark.parametrize("folder", ["", "old/", "old/2026/october/", "samples/", "old/tests/"])
def test_git_never_takes_a_personal_settings_file_or_an_order_zip(folder):
    if not (HERE.parent / ".git").exists():
        pytest.skip("not a git checkout")
    names = [f"{folder}{name}" for name in ("accounts.toml", "budget.toml", "categories.toml", "formats.toml",
                                            "orders.zip", "Orders.ZIP", "Your Orders.Zip")]
    assert git_ignores(*names) == set(names)


def test_git_still_takes_the_examples_and_the_scrubbed_samples():
    if not (HERE.parent / ".git").exists():
        pytest.skip("not a git checkout")
    assert git_ignores("rules.example.csv", "item_rules.example.csv", "samples/made-up.scrubbed.csv", "accounts.example.toml",
                       "categories.example.toml", "formats.example.toml", "tests/accounts.toml", "samples/raw.csv",
                       "samples/raw.txt", "samples/raw.pdf") == {"samples/raw.csv", "samples/raw.txt", "samples/raw.pdf"}
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=HERE.parent, capture_output=True, check=True).stdout.decode().split("\0")
    tracked = [path for path in tracked if path]
    assert "rules.example.csv" in tracked and not git_ignores(*tracked)


def test_the_tests_never_use_the_data_folders_accounts():
    assert config.ACCOUNTS_SOURCE == HERE / "accounts.toml"
    assert config.ACCOUNTS["fidelity_cash"]["name"] == "Cash Management"


def test_2027_caps_are_the_irs_figures():
    """401(k) deferral and IRA: IRS Notice 2026-66 (12 Nov 2026). The HSA figure is as before."""
    assert config.CAPS[2027] == {"401k": 25_500, "roth": 7_500, "hsa": 4_500}


def test_the_suite_never_uses_a_data_folder_inside_the_repository():
    """tests/conftest.py names a temporary folder before config is imported; a process a test starts
    must inherit it, and no inbox from elsewhere."""
    root = HERE.parent
    assert not config.DATA_DIR.resolve().is_relative_to(root)
    assert "FINANCE_INBOX_DIR" not in os.environ
    shown = subprocess.run([sys.executable, "-c", "import config; print(config.DATA_DIR); print(config.INBOX_DIR)"],
                           cwd=root, capture_output=True, text=True, check=True)
    for folder in shown.stdout.splitlines():
        assert not Path(folder).resolve().is_relative_to(root)


def test_one_account_under_single_brackets_is_named(tmp_path):
    text = GOOD.partition("[[account]]")[0] + '[account]\nkey = "cash"\ninstitution = "bofa"\nkind = "cash"\n'
    with pytest.raises(config.AccountsError, match=r"^accounts.toml: write each account under its own \[\[account\]\] header"):
        config.read_accounts(write(tmp_path, text))


def test_a_byte_order_mark_and_windows_line_ends_are_read(tmp_path):
    accounts, categories = tmp_path / "accounts.toml", tmp_path / "categories.toml"
    accounts.write_bytes(codecs.BOM_UTF8 + GOOD.replace("\n", "\r\n").encode())
    categories.write_bytes(codecs.BOM_UTF8 + b'spending = ["pets"]\r\n')
    read = config.read_accounts(accounts)
    assert read == config.read_accounts(write(tmp_path, GOOD))
    assert config.read_categories(categories)["spending"] == ["pets"]


PAGE_ON_A_BROKEN_FILE = """
import os, sys
from pathlib import Path
from streamlit.testing.v1 import AppTest
broken = Path(os.environ["FINANCE_DATA_DIR"], sys.argv[2])
page = AppTest.from_file(sys.argv[1], default_timeout=60).run()
assert not page.exception, page.exception
print(page.error[0].value)
assert "refresh this page" in page.info[0].value and not page.tabs
broken.unlink()
page.run()  # put right (here: gone), a refresh starts the page
assert not page.exception and not page.error and page.tabs
"""


@pytest.mark.parametrize(("name", "text", "message"), [
    ("accounts.toml", '[account]\nkey = "cash"\n', "accounts.toml: write each account under its own [[account]] header"),
    ("categories.toml", 'spending = ["groceries"]\n', "categories.toml: 'groceries' is already a category"),
])
def test_the_page_names_a_file_it_can_t_start_with(tmp_path, name, text, message):
    (tmp_path / name).write_text(text, encoding="utf-8")
    run = subprocess.run([sys.executable, "-c", PAGE_ON_A_BROKEN_FILE, str(HERE.parent / "dashboard.py"), name],
                         cwd=HERE.parent, env={**os.environ, "FINANCE_DATA_DIR": str(tmp_path)},
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith(queries.plain_markdown(message))
