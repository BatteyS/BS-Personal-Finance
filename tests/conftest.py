"""Every test runs against the made-up accounts in tests/accounts.toml, never the data folder's,
and with only the built-in categories, never the data folder's categories.toml.

Tests that load the scrubbed samples (tests/test_samples.py, which stays private) ask for
`sample_accounts` instead: the samples carry their owner's account names, which
tests/accounts.samples.toml describes. Where that file isn't there, as in the public copy, those
tests skip.

No run uses a real data folder: before anything imports config, FINANCE_DATA_DIR is set to a new
empty folder, whatever it said before, and FINANCE_INBOX_DIR is unset. Processes a test starts
inherit both.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

os.environ["FINANCE_DATA_DIR"] = tempfile.mkdtemp(prefix="finance-tests-")
os.environ.pop("FINANCE_INBOX_DIR", None)
atexit.register(shutil.rmtree, os.environ["FINANCE_DATA_DIR"], ignore_errors=True)

import pytest

import config  # noqa: E402  (reads the two settings above)
import export_public  # noqa: E402
import feeds  # noqa: E402
import fund_prices  # noqa: E402
import updates  # noqa: E402

HERE = Path(__file__).resolve().parent


def use_accounts(monkeypatch, path: Path) -> None:
    """Point config's account settings at one accounts file for the rest of the test."""
    settings = config.read_accounts(path)
    monkeypatch.setattr(config, "ACCOUNTS", settings["accounts"])
    monkeypatch.setattr(config, "TRANSFER_PAIRS", settings["transfer_pairs"])
    monkeypatch.setattr(config, "PLANNED_CAPS", settings["planned_caps"])
    monkeypatch.setattr(config, "CONTRIBUTIONS_PER_YEAR", settings["contributions_per_year"])
    monkeypatch.setattr(config, "NET_WORTH_START", settings["net_worth_start"])
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", path)


@pytest.fixture(autouse=True)
def test_accounts(monkeypatch, tmp_path, request):
    use_accounts(monkeypatch, HERE / "accounts.toml")
    # Never the main checkout's data folder either, which the personal-data check reads even from a
    # worktree: a made-up one that isn't there unless a test writes it.
    monkeypatch.setattr(export_public, "main_data", lambda: tmp_path / "main-data")
    monkeypatch.setattr(config, "FORMATS_PATH", tmp_path / "formats.toml")  # no taught layouts unless a test writes some
    # No test asks Yahoo Finance: one that needs prices gives its own answer.
    def no_answer(first, last):
        raise OSError("no network in tests")

    monkeypatch.setattr(fund_prices, "fetch", no_answer)
    # Nor SimpleFIN or SnapTrade, and none reads or writes the data folder's keys.
    monkeypatch.setattr(feeds, "open_url", lambda request: no_answer(None, None))
    monkeypatch.setattr(feeds, "SETTINGS_PATH", tmp_path / "feeds.toml")
    monkeypatch.setattr(feeds, "STATUS_PATH", tmp_path / "feeds_status.json")
    # Nor does a page start fetch from git, as it does on main; test_updates.py checks made-up repositories.
    if request.path.name != "test_updates.py":
        monkeypatch.setattr(updates, "check", lambda root=None: None)
    # Every page start checks the inbox: a test's own, empty unless the test puts a file there.
    monkeypatch.setattr(config, "INBOX_DIR", tmp_path / "inbox")
    # Never the data folder's database, rules, exports or budget, even for a test that forgets to
    # point them somewhere: opening the real finance.db would rewrite its accounts table.
    for name, file in {"DB_PATH": "finance.db", "RULES_PATH": "rules.csv", "EXPORTS_DIR": "exports",
                       "BUDGET_PATH": "budget.toml", "ACCOUNTS_PATH": "accounts.toml",
                       "SPLITS_PATH": "splits.csv", "MOVES_PATH": "moves.csv", "ITEM_RULES_PATH": "item_rules.csv",
                       "RECEIPTS_PATH": "receipts.csv", "RECEIPTS_DIR": "receipts",
                       # never the data folder's desk.url: a test would send to the real desk
                       "DESK_URL_PATH": "desk.url", "DESK_TOKEN_PATH": "desk.token",
                       "DESK_OUTBOX_PATH": "desk_outbox.json", "FUND_PRICES_PATH": "fund_prices.json"}.items():
        monkeypatch.setattr(config, name, tmp_path / file, raising=False)
    # Only the built-in categories unless a test adds some. Fresh lists, since adding one updates
    # them in place.
    monkeypatch.setattr(config, "CATEGORIES_PATH", tmp_path / "categories.toml")
    yours = {kind: [] for kind in config.CATEGORY_KINDS}
    spending, income = config.with_yours(yours)
    monkeypatch.setattr(config, "YOUR_CATEGORIES", yours)
    monkeypatch.setattr(config, "SPENDING_CATEGORIES", spending)
    monkeypatch.setattr(config, "INCOME_CATEGORIES", income)
    monkeypatch.setattr(config, "SUBCATEGORIES", {})


@pytest.fixture
def sample_accounts(monkeypatch):
    """The accounts the scrubbed samples were exported from."""
    path = HERE / "accounts.samples.toml"
    if not path.exists():
        pytest.skip("the scrubbed samples' accounts aren't in this copy")
    use_accounts(monkeypatch, path)
