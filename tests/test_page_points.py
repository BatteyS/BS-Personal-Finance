"""Tests of small promises the page makes: accounts that share a name can still be told apart, the
mode button can't be cleared, a pay schedule written by hand opens in the editor, and Net worth says
what its figures leave out or count for the first time. Everything here is made up."""

import json
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import actions
import config
import load
import queries
from test_holdings import positions
from test_net_worth import balance_page, database, row, stored_readings
from test_teach import CARD, ONE_COLUMN, POSITIONS, open_page, stored, write

HERE = Path(__file__).resolve().parent
DASHBOARD = str(HERE.parent / "dashboard.py")


@pytest.fixture(autouse=True)
def data_folder(tmp_path, monkeypatch):
    """The test accounts copied into conftest's empty data folder as accounts.toml."""
    shutil.copyfile(HERE / "accounts.toml", tmp_path / "accounts.toml")
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")


def said(captions) -> list[str]:
    return [caption.value.replace("\\", "") for caption in captions]


def worth_page(monkeypatch, path: Path, today: date = date(2026, 11, 7)):
    """The page on a made-up database, on a made-up day."""
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(queries, "date", type("Today", (date,), {"today": staticmethod(lambda: today)}))
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    return page


# ---------------------------------------------------------------- accounts that share a name


def test_a_balance_lands_on_the_account_chosen_of_those_with_one_name():
    keys = [actions.add_account("Savings", "cash", bank) for bank in ("chase", "ally", "ally")]
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    offered = page.selectbox(key="balance_account").options
    assert offered[-4:] == ["Savings", "Savings (ally)", "Savings (savings_3)", "A new account…"]
    assert "Amex" in offered  # a name of its own stays as it is
    for key, amount in zip(keys, (100.0, 200.0, 300.0)):
        page.selectbox(key="balance_account").set_value(key).run()
        page.number_input(key="balance_amount").set_value(amount)
        page.button(key="balance_save").click().run()
        assert not page.exception
    assert [(account, balance) for account, _, balance, _ in stored_readings(config.DB_PATH)] == [
        ("savings", 100.0), ("savings_2", 200.0), ("savings_3", 300.0)]


def test_a_label_another_account_has_as_its_name_is_not_given_twice():
    import dashboard

    for name, bank in (("Savings (ally)", "ally"), ("Savings", "chase"), ("Savings", "ally")):
        actions.add_account(name, "cash", bank)
    assert list(dashboard.account_labels(config.ACCOUNTS).values())[-3:] == ["Savings (ally)", "Savings", "Savings (savings_2)"]


def test_a_new_account_with_a_name_already_taken_stays_picked_after_its_save(tmp_path, monkeypatch):
    page = balance_page(tmp_path, monkeypatch)
    page.selectbox(key="balance_account").set_value("new").run()
    page.text_input(key="balance_name").set_value("Amex")
    page.text_input(key="balance_institution").set_value("other")
    page.radio(key="balance_kind").set_value("credit").run()
    for owed in (40.0, 50.0):
        page.number_input(key="balance_amount").set_value(owed)
        page.button(key="balance_save").click().run()
        assert not page.exception and page.selectbox(key="balance_account").value == "amex_2"
    assert [(account, balance) for account, _, balance, _ in stored_readings(config.DB_PATH)] == [("amex_2", -50.0)]


def test_a_taught_file_goes_to_the_account_chosen_of_two_with_one_name(tmp_path):
    first, second = (actions.add_account("Rewards card", "credit", "chase") for _ in range(2))
    path = write(tmp_path, "one.csv", CARD)
    actions.teach_csv(path, ONE_COLUMN, actions.read_unknown(path)["header"], first)
    page = open_page(actions.import_files([write(tmp_path, "two.csv", CARD.replace("CORNER CAFE", "OTHER CAFE"))]))
    assert page.selectbox(key="which_two.csv_account").options[:2] == ["Rewards card", f"Rewards card ({second})"]
    page.selectbox(key="which_two.csv_account").set_value(first).run()
    page.button(key="which_two.csv_save").click().run()
    assert not page.exception
    assert [account for account, *_, description in stored() if "OTHER CAFE" in description] == [first]


def test_a_card_is_paid_by_the_account_chosen_of_two_with_one_name(tmp_path):
    first, _ = (actions.add_account("Checking", "cash", bank) for bank in ("chase", "ally"))
    page = open_page(actions.import_files([write(tmp_path, "new.csv", CARD)]))
    page.selectbox(key="csv_new.csv_payer").set_value(first).run()
    assert not page.exception and page.selectbox(key="csv_new.csv_payer").value == first


def test_a_renamed_fidelity_account_is_the_one_chosen_of_two_with_one_name(tmp_path):
    second = {"key": "joint", "name": "Joint", "institution": "fidelity", "kind": "brokerage", "fidelity_label": "OTHER JOINT"}
    config.ACCOUNTS_PATH.write_text(config.ACCOUNTS_PATH.read_text(encoding="utf-8") + actions.account_block(second),
                                    encoding="utf-8")
    config.reload_accounts()
    [result] = actions.import_files([write(tmp_path, "Portfolio_Positions_Nov-02-2026.csv", POSITIONS)])
    page = open_page([result])
    page.button(key=f"add_{result['file']}").click().run()
    picker = f"fidelity_{result['file']}_KIDS SAVINGS_account"
    page.selectbox(key=picker).set_value("fidelity_household").run()
    assert not page.exception and page.selectbox(key=picker).value == "fidelity_household"


def test_each_line_s_pill_is_its_own_with_two_accounts_of_one_name(tmp_path, monkeypatch):
    first, second = (actions.add_account("Savings", "cash", bank) for bank in ("chase", "ally"))
    page = worth_page(monkeypatch, database(tmp_path, readings=((first, "2026-10-31", 100.0), (second, "2026-10-31", 200.0))))
    page.tabs[1].pills[0].set_value([first]).run()
    assert not page.exception and page.tabs[1].pills[0].value == [first]
    [line] = json.loads(next(iter(page.tabs[1].get("plotly_chart"))).proto.spec)["data"]
    assert line["name"] == "Savings"


# ---------------------------------------------------------------- the mode, the pay schedule, the restart


def test_the_chosen_mode_can_t_be_cleared():
    page = AppTest.from_file(DASHBOARD, default_timeout=60)
    page.query_params["mode"] = "finance"
    page.run()
    assert not page.exception
    [mode] = page.segmented_control
    assert mode.value == "Finance" and mode.proto.required


def test_a_pay_schedule_above_weekly_opens_in_the_editor_and_saves():
    config.ACCOUNTS_PATH.write_text(config.ACCOUNTS_PATH.read_text(encoding="utf-8").replace("401k = 26", "401k = 60"),
                                    encoding="utf-8")
    page = AppTest.from_file(DASHBOARD, default_timeout=60)
    config.reload_accounts()
    page.run()
    page.toggle(key="edit_assumptions").set_value(True).run()
    assert not page.exception
    assert page.number_input(key="edit_per_year_401k").value == 60 and page.number_input(key="edit_per_year_hsa").max == 52
    actions.save_pay_schedule({"401k": 24, "hsa": 26, "roth": 12}, [])  # another tab, while this one shows 60
    page.number_input(key="edit_per_year_hsa").set_value(12)
    page.button(key="save_assumptions").click().run()
    assert not page.exception and not page.error
    assert (config.CONTRIBUTIONS_PER_YEAR["401k"], config.CONTRIBUTIONS_PER_YEAR["hsa"]) == (24, 12)


def test_restart_on_a_page_that_can_t_restart_itself_does_not_say_it_restarts(monkeypatch):
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    seen = sys.modules["finance_page_seen"].modules
    monkeypatch.setitem(seen, "categorize", (seen["categorize"][0], (0, 0)))  # as if its file changed since
    page.run()
    page.button(key="restart_stale").click().run()
    assert not page.exception and not page.success
    assert page.warning[1].value.startswith("This page can't restart itself: restart it where it was started")


# ---------------------------------------------------------------- what Net worth says of its figures


def test_the_headline_says_how_much_is_counted_for_the_first_time(tmp_path, monkeypatch):
    readings = (("fidelity_cash", "2026-09-30", 1000.0), ("fidelity_cash", "2026-10-31", 1500.0))
    worth = worth_page(monkeypatch, database(tmp_path, readings=readings)).tabs[1]
    assert not any("first time" in text for text in said(worth.caption))
    more = database(tmp_path / "more", readings=(*readings, ("fidelity_brokerage", "2026-10-31", 5000.0)))
    worth = worth_page(monkeypatch, more).tabs[1]
    assert worth.metric[0].delta.replace("\\", "") == "+$5,500 since Sep"
    assert "Of that change, +$5,000 is accounts counted for the first time." in said(worth.caption)


def test_an_account_with_transactions_and_no_balance_is_named(tmp_path, monkeypatch):
    monkeypatch.setitem(config.ACCOUNTS["amex"], "name", "Amex *blue*")
    cash, card = ("fidelity_cash", "2026-10-31", 1500.0), row("a", "amex", "2026-10-10", -40.0, "dining", None, "CAFE")
    checking = row("b", "bofa_checking", "2026-10-11", -10.0, "dining", None, "CAFE")

    def missing(name: str, rows: tuple, readings: tuple) -> list[str]:
        worth = worth_page(monkeypatch, database(tmp_path / name, rows=rows, readings=readings)).tabs[1]
        return [caption.value for caption in worth.caption if "Not counted yet" in caption.value]

    assert missing("one", (card,), (cash,)) == ["Not counted yet: Amex \\*blue\\*. Record a balance for it."]
    assert missing("two", (card, checking), (cash,)) == [
        "Not counted yet: BofA checking, Amex \\*blue\\*. Record a balance for each."]
    assert missing("none", (card,), (cash, ("amex", "2026-10-31", -40.0))) == []


@pytest.mark.parametrize(("amount", "balance", "moved"), [(1850.0, "$4,550", "$1,850 came in"),
                                                          (-300.0, "$2,400", "$300 went out")])
@pytest.mark.parametrize(("read", "day", "today", "until"), [
    ("Oct-27", "2026-10-29", date(2026, 11, 7), "the end of October 2026"),  # read near the month end
    ("Oct-15", "2026-10-20", date(2026, 11, 7), "the end of October 2026"),  # carried to it
    ("Nov-10", "2026-11-12", date(2026, 11, 14), "today, Nov 14"),
])
def test_money_that_moved_after_the_reading_is_named_under_the_holdings(tmp_path, monkeypatch, amount, balance, moved,
                                                                        read, day, today, until):
    path = database(tmp_path, rows=(("in", "fidelity_brokerage", day, amount, "MOVE", "transfer", "out"),))
    load.load_files([write(tmp_path, f"Portfolio_Positions_{read}-2026.csv", positions())], path)
    worth = worth_page(monkeypatch, path, today).tabs[1]
    [own] = [expander for expander in worth.expander if expander.label.startswith("Individual")]
    assert own.label.startswith(f"Individual · {balance} · ")
    assert own.table[0].value.set_index("Symbol").loc["Total", "Value"] == "$2,700"  # as the file said
    assert said(own.caption) == [f"What the account held on {read.replace('-', ' ')}. {moved} after that, by {until}; "
                                 "the balance above counts it."]
