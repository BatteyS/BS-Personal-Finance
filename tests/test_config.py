"""Tests for reading accounts files. Nothing here is real data."""

import fnmatch
import os
import subprocess
import sys
from pathlib import Path

import pytest

import config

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
        (('fidelity_label = "CASH MANAGEMENT"', 'fidelity_names = "CASH MANAGEMENT"'), "fidelity_names must be a list"),
        (('fidelity_label = "CASH MANAGEMENT"', 'fidelity_names = []'), "needs a fidelity_label"),
        (('kind = "credit"', 'kind = "credit"\nfidelity_label = "cash  management"'), "is cash's too"),
        (('kind = "credit"', 'kind = "credit"\nfidelity_names = ["Cash Management"]'), "is cash's too"),
    ],
)
def test_problems_are_named(tmp_path, change, message):
    old, new = change
    with pytest.raises(config.AccountsError, match=message):
        config.read_accounts(write(tmp_path, GOOD.replace(old, new, 1)))


def test_names_the_page_learned_do_for_a_fidelity_label(tmp_path):
    text = GOOD.replace('fidelity_label = "CASH MANAGEMENT"', 'fidelity_names = ["CASH MANAGEMENT", "CASH MGMT"]')
    cash = config.read_accounts(write(tmp_path, text))["accounts"]["cash"]
    assert cash["fidelity_names"] == ["CASH MANAGEMENT", "CASH MGMT"] and "fidelity_label" not in cash


def test_the_shipped_files_load():
    for path in (config.ACCOUNTS_EXAMPLE, HERE / "accounts.toml", HERE / "accounts.samples.toml"):
        if path.exists():  # the samples' accounts are only in the private copy
            assert config.read_accounts(path)["accounts"], path


def test_the_image_keeps_every_example_file():
    """.dockerignore leaves every *.csv out of the image and lets the examples back in by name. The
    page copies them into an empty data folder, so one left out crashes the container's first import.
    Each line is matched against the name, and the last one that matches decides, as Docker does."""
    lines = (HERE.parent / ".dockerignore").read_text(encoding="utf-8").splitlines()
    patterns = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    examples = sorted(path.name for path in HERE.parent.glob("*.example.*"))
    assert "item_rules.example.csv" in examples and "rules.example.csv" in examples
    for name in examples:
        kept = True
        for pattern in patterns:
            if fnmatch.fnmatchcase(name, pattern.removeprefix("!").rstrip("/")):
                kept = pattern.startswith("!")
        assert kept, f"{name} is left out of the image"


def test_the_tests_never_use_the_data_folders_accounts():
    assert config.ACCOUNTS_SOURCE == HERE / "accounts.toml"
    assert config.ACCOUNTS["fidelity_cash"]["name"] == "Cash Management"


def test_2027_caps_are_the_irs_figures_and_cite_their_notice():
    """401(k) deferral and IRA: IRS Notice 2026-66 (12 Nov 2026). The HSA figure is as before."""
    assert config.CAPS[2027] == {"401k": 25_500, "roth": 7_500, "hsa": 4_500}
    source = (HERE.parent / "config.py").read_text(encoding="utf-8")
    row = next(line for line in source.splitlines() if line.strip().startswith("2027:"))
    assert "Notice 2026-66" in row and "hsa official" in row
    assert "projected" not in row  # a later year's row may still be projected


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
