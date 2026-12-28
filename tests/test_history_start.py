"""Tests for the day the net worth history starts on ([net_worth] start in accounts.toml): the
setting and its checked write, what the Net worth tab and Finance mode show from that day, and the
control on the page. Everything here is made up, on the accounts in tests/accounts.toml."""

import json
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

import actions
import config
import db
import queries
import statements
from test_net_worth import account_row, database, row

HERE = Path(__file__).resolve().parent
DASHBOARD = str(HERE.parent / "dashboard.py")
START = date(2026, 12, 22)


def start_on(monkeypatch, day: date | None = START) -> None:
    monkeypatch.setattr(config, "NET_WORTH_START", day)


def funded(tmp_path: Path, readings: tuple = ()) -> Path:
    """An old brokerage whose money moved to a new one on 10 December: history from October, a
    reading of the old one in early November, and both read on the start day."""
    return database(tmp_path, rows=(
        row("a", "fidelity_brokerage", "2026-10-05", 5.0, "investment", None),
        row("b", "fidelity_brokerage", "2026-12-10", -6000.0),
        row("c", "fidelity_household", "2026-12-10", 6000.0),
    ), readings=(("fidelity_brokerage", "2026-11-02", 10000.0), ("fidelity_brokerage", "2026-12-22", 4100.0),
                 ("fidelity_household", "2026-12-22", 6050.0), *readings))


# ---------------------------------------------------------------- the setting


def accounts_file(tmp_path: Path, extra: str) -> Path:
    path = tmp_path / "other.toml"
    path.write_text((HERE / "accounts.toml").read_text(encoding="utf-8") + extra, encoding="utf-8")
    return path


def test_the_start_is_read_from_the_accounts_file_and_none_without_it(tmp_path):
    assert config.read_accounts(accounts_file(tmp_path, ""))["net_worth_start"] is None
    path = accounts_file(tmp_path, "\n[net_worth]\nstart = 2026-12-22\n")
    assert config.read_accounts(path)["net_worth_start"] == START


@pytest.mark.parametrize("extra", ['\n[net_worth]\nstart = "2026-12-22"\n', "\n[net_worth]\nstart = 2026-12-22T10:00:00\n",
                                   "\n[net_worth]\nstrat = 2026-12-22\n"])
def test_a_start_that_is_not_a_date_is_named(tmp_path, extra):
    with pytest.raises(config.AccountsError, match="net_worth"):
        config.read_accounts(accounts_file(tmp_path, extra))


def own_accounts(monkeypatch) -> str:
    text = "# my accounts\n" + (HERE / "accounts.toml").read_text(encoding="utf-8")
    config.ACCOUNTS_PATH.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", config.ACCOUNTS_PATH)
    monkeypatch.setattr(config, "NET_WORTH_START", None)
    return text


def test_saving_the_start_keeps_the_file_and_clearing_it_gives_the_file_back(monkeypatch):
    before = own_accounts(monkeypatch)
    assert actions.save_net_worth_start(START)
    written = config.ACCOUNTS_PATH.read_text(encoding="utf-8")
    assert written.startswith(before) and "[net_worth]\nstart = 2026-12-22\n" in written
    assert config.NET_WORTH_START == START
    assert not actions.save_net_worth_start(START)
    assert actions.save_net_worth_start(date(2026, 12, 1))
    assert "start = 2026-12-01" in config.ACCOUNTS_PATH.read_text(encoding="utf-8")
    assert actions.save_net_worth_start(None)
    assert config.NET_WORTH_START is None
    assert config.ACCOUNTS_PATH.read_text(encoding="utf-8").rstrip() == before.rstrip()


def test_an_account_added_after_the_start_keeps_it(monkeypatch):
    own_accounts(monkeypatch)
    actions.save_net_worth_start(START)
    actions.add_account("Student loan", "loan", "nelnet")
    assert config.NET_WORTH_START == START and "student_loan" in config.ACCOUNTS


def test_a_start_is_not_saved_without_accounts_of_your_own_or_ahead_of_today(monkeypatch):
    monkeypatch.setattr(config, "NET_WORTH_START", None)
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", config.ACCOUNTS_EXAMPLE)
    with pytest.raises(config.AccountsError):
        actions.save_net_worth_start(START)
    own_accounts(monkeypatch)
    with pytest.raises(config.AccountsError, match="after today"):
        actions.save_net_worth_start(date(2999, 1, 1))
    assert "net_worth" not in config.ACCOUNTS_PATH.read_text(encoding="utf-8")


# ---------------------------------------------------------------- what the Net worth tab shows


def test_without_a_start_a_new_account_is_estimated_back(tmp_path, monkeypatch):
    start_on(monkeypatch, None)
    worth = queries.net_worth(START, funded(tmp_path))
    assert worth["months"] == ["2026-10", "2026-11", "2026-12"]
    assert worth["estimated"]


@pytest.mark.parametrize("today", [START, date(2026, 12, 31)])
def test_on_and_after_the_start_day_there_is_only_todays_point(tmp_path, monkeypatch, today):
    start_on(monkeypatch)
    worth = queries.net_worth(today, funded(tmp_path))
    assert worth["months"] == ["2026-12"] and worth["today"] == today
    assert worth["total"]["2026-12"] == 10150.0
    assert worth["previous"] is None and worth["change"] is None and worth["estimated"] == []
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["change"], brokerage["money_in"], brokerage["growth"]) == (None, None, None)


def test_the_starts_month_end_takes_the_points_place_once_the_month_is_over(tmp_path, monkeypatch):
    start_on(monkeypatch)
    worth = queries.net_worth(date(2027, 1, 5), funded(tmp_path))
    assert worth["months"] == ["2026-12"] and worth["today"] is None
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["as_of"], brokerage["exact"], brokerage["estimated"]) == (4100.0, START, False, False)


def test_a_start_on_a_months_last_day_shows_that_day_then_that_month_end(tmp_path, monkeypatch):
    start_on(monkeypatch, date(2026, 11, 30))
    db_path = database(tmp_path, readings=(("fidelity_brokerage", "2026-11-30", 500.0),))
    on_the_day = queries.net_worth(date(2026, 11, 30), db_path)
    assert (on_the_day["months"], on_the_day["today"], on_the_day["total"]["2026-11"]) == (["2026-11"], date(2026, 11, 30), 500.0)
    later = queries.net_worth(date(2026, 12, 3), db_path)
    assert (later["months"], later["today"], later["total"]["2026-11"]) == (["2026-11"], None, 500.0)


def test_a_start_early_in_a_month_shows_today_though_its_reading_stands_for_the_month_before(tmp_path, monkeypatch):
    start_on(monkeypatch, date(2026, 12, 2))
    db_path = database(tmp_path, readings=(("fidelity_brokerage", "2026-12-02", 500.0),))
    worth = queries.net_worth(START, db_path)
    assert (worth["months"], worth["today"], worth["total"]["2026-12"]) == (["2026-12"], START, 500.0)


def test_changes_show_once_the_month_before_is_on_or_after_the_start(tmp_path, monkeypatch):
    start_on(monkeypatch)
    db_path = funded(tmp_path, readings=(("fidelity_brokerage", "2027-01-30", 4200.0),
                                         ("fidelity_household", "2027-01-30", 6100.0)))
    worth = queries.net_worth(date(2027, 2, 10), db_path)
    assert worth["months"] == ["2026-12", "2027-01"] and worth["previous"] == "2026-12"
    assert worth["change"] == 150.0
    assert account_row(worth, "fidelity_brokerage")["money_in"] == 0.0


def test_an_account_not_read_since_the_start_still_counts_carried_with_its_date(tmp_path, monkeypatch):
    start_on(monkeypatch)
    db_path = funded(tmp_path, readings=(("fidelity_401k", "2026-12-20", 800.0),))
    worth = queries.net_worth(START, db_path)
    old = account_row(worth, "fidelity_401k")
    assert (old["balance"], old["as_of"], old["exact"], old["estimated"]) == (800.0, date(2026, 12, 20), False, False)
    assert worth["total"]["2026-12"] == 10950.0
    assert worth["before_start"] == ["fidelity_401k"]


def test_a_reading_after_a_month_end_does_not_rewrite_it(tmp_path, monkeypatch):
    start_on(monkeypatch)
    db_path = funded(tmp_path, readings=(("fidelity_401k", "2026-12-01", 800.0), ("fidelity_401k", "2027-02-15", 900.0),
                                         ("fidelity_hsa", "2027-02-15", 70.0)))
    worth = queries.net_worth(date(2027, 3, 3), db_path)
    assert worth["months"] == ["2026-12", "2027-01", "2027-02"]
    assert list(worth["by_account"]["fidelity_401k"]) == [800.0, 800.0, 900.0]  # carried, never estimated back
    assert worth["by_account"]["fidelity_hsa"]["2026-12"] == 70.0  # first read later: estimated, as without a start
    assert "2026-12" in worth["estimated"]


def test_cash_is_still_brought_to_a_month_end_from_a_reading_before_the_start(tmp_path, monkeypatch):
    start_on(monkeypatch)
    db_path = database(tmp_path, rows=(row("a", "bofa_checking", "2026-11-05", -100.0, "dining", None),
                                       row("b", "bofa_checking", "2026-12-28", -40.0, "dining", None)),
                       readings=(("bofa_checking", "2026-11-01", 1000.0),))
    today = queries.net_worth(START, db_path)
    assert (today["months"], today["total"]["2026-12"]) == (["2026-12"], 900.0)
    later = queries.net_worth(date(2027, 1, 5), db_path)
    assert later["total"]["2026-12"] == 860.0


def test_before_the_start_day_nothing_shows(tmp_path, monkeypatch):
    start_on(monkeypatch)
    assert queries.net_worth(date(2026, 12, 1), funded(tmp_path))["months"] == []


def test_the_suggested_day_is_the_newest_positions_reading(tmp_path):
    db_path = database(tmp_path, readings=(("bofa_checking", "2026-12-23", 1.0),))
    assert queries.newest_positions_day(db_path) is None
    with closing(db.connect(db_path)) as connection, connection:
        connection.execute("INSERT INTO balances (account, as_of, balance, source, recorded_at)"
                           " VALUES ('fidelity_cash', '2026-12-21', 1, 'fidelity_positions', 'test')")
    assert queries.newest_positions_day(db_path) == date(2026, 12, 21)


# ---------------------------------------------------------------- Finance mode


def test_finance_shows_no_balances_before_the_start(tmp_path, monkeypatch):
    start_on(monkeypatch)
    db_path = funded(tmp_path)
    today = date(2027, 1, 5)
    november = {**queries.period_of("Month", "2026-11"), "previous": queries.period_of("Month", "2026-10")}
    december = {**queries.period_of("Month", "2026-12"), "previous": queries.period_of("Month", "2026-11")}
    before = statements.balance_sheet(november, today, db_path)
    assert before["end"] is None and before["lines"]["amount"].isna().all()
    assert "Dec 22, 2026" in statements.start_note(november)
    flow = statements.cash_flow(november, today, db_path)["figures"]
    assert (flow["cash_start"], flow["cash_end"], flow["unexplained"]) == (None, None, None)
    across = statements.balance_sheet(december, today, db_path)
    assert across["end"] == "2026-12" and across["prior_end"] is None
    assert "Nov 2026" in statements.start_note(december) or "November 2026" in statements.start_note(december)
    assert statements.cash_flow(december, today, db_path)["figures"]["unexplained"] is None
    start_on(monkeypatch, None)
    assert statements.start_note(november) is None


# ---------------------------------------------------------------- the page


def the_page(monkeypatch, db_path: Path):
    from streamlit.testing.v1 import AppTest

    own_accounts(monkeypatch)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    return AppTest.from_file(DASHBOARD, default_timeout=60).run()


def test_the_page_saves_a_start_and_shows_everything_again(tmp_path, monkeypatch):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-08-31", 10.0),))
    with closing(db.connect(path)) as connection, connection:
        connection.execute("INSERT INTO balances (account, as_of, balance, source, recorded_at)"
                           " VALUES ('fidelity_brokerage', '2026-09-15', 20, 'fidelity_positions', 'test')")
    page = the_page(monkeypatch, path)
    [day] = [box for box in page.date_input if box.label == "Start the history on"]
    assert day.value == date(2026, 9, 15)
    assert any("Nothing is deleted" in caption.value for caption in page.caption)
    assert not [button for button in page.button if button.label == "Show everything again"]
    page = [button for button in page.button if button.key == "history_save"][0].click().run()
    assert not page.exception and config.NET_WORTH_START == date(2026, 9, 15)
    page = [button for button in page.button if button.label == "Show everything again"][0].click().run()
    assert not page.exception and config.NET_WORTH_START is None


def test_one_point_gets_an_axis_from_zero_and_no_estimated_band(tmp_path, monkeypatch):
    today = date.today()
    path = database(tmp_path, readings=(("fidelity_brokerage", today.isoformat(), 4100.0),
                                        ("fidelity_household", today.isoformat(), 6050.0)))
    own_accounts(monkeypatch)
    actions.save_net_worth_start(today)
    monkeypatch.setattr(config, "DB_PATH", path)
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    spec = json.loads(next(iter(page.tabs[1].get("plotly_chart"))).proto.spec)
    assert spec["layout"]["yaxis"]["rangemode"] == "tozero" and "Estimated" not in json.dumps(spec["layout"].get("annotations"))
    assert any(f"History starts on {today:%b} {today.day}, {today.year}" in text.label for text in page.tabs[1].expander)
    [table] = [table.value for table in page.tabs[1].table if "Money in" in table.value]
    total = table.iloc[-1]
    assert (total["Account"], total["Money in"], total["Growth"]) == ("Total", "—", "—")


def test_finance_mode_says_that_balances_start_later(tmp_path, monkeypatch):
    path = database(tmp_path, rows=(row("a", "bofa_checking", "2026-03-05", -10.0, "dining", None),),
                    readings=(("bofa_checking", "2026-03-31", 100.0),))
    own_accounts(monkeypatch)
    actions.save_net_worth_start(date.today())
    monkeypatch.setattr(config, "DB_PATH", path)
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(DASHBOARD, default_timeout=60)
    page.query_params["mode"] = "finance"
    page = page.run()
    assert not page.exception
    assert any("Balances start on" in info.value for info in page.info)


def test_the_cash_flow_says_why_the_earlier_column_has_no_balances(tmp_path, monkeypatch):
    """The first full period after the start: its earlier column opens before the start."""
    start_on(monkeypatch)
    january = {**queries.period_of("Month", "2027-01"), "previous": queries.period_of("Month", "2026-12")}
    assert statements.start_note(january) is None  # the balance sheet has both its ends
    note = statements.flow_start_note(january)
    assert "Dec 22, 2026" in note and "Nov" in note
    november = {**queries.period_of("Month", "2026-11"), "previous": queries.period_of("Month", "2026-10")}
    assert statements.flow_start_note(november).endswith("the end of November 2026, October 2026 or September 2026.")
    february = {**queries.period_of("Month", "2027-02"), "previous": queries.period_of("Month", "2027-01")}
    assert statements.flow_start_note(february) is None


def test_the_cash_flows_note_for_year_to_date_names_the_december_it_opens_with(monkeypatch):
    def note(month: str) -> str | None:
        period = queries.period_of("Year to date", month)
        return statements.flow_start_note({**period, "previous": queries.previous_period("Year to date", period)})

    start_on(monkeypatch)
    assert note("2027-03").endswith("the end of Jan–Mar 2026 or 2025.")  # 2026 ends after the start
    assert note("2026-10").endswith("the end of Jan–Oct 2026, 2025, Jan–Oct 2025 or 2024.")
    assert note("2028-01") is None  # its earlier column opens with the end of 2026


def test_the_cash_flow_page_shows_that_note(tmp_path, monkeypatch):
    last = date.today().replace(day=1) - timedelta(days=1)
    before = last.replace(day=1) - timedelta(days=1)
    path = database(tmp_path, rows=(row("a", "bofa_checking", before.isoformat(), -10.0, "dining", None),
                                    row("b", "bofa_checking", last.isoformat(), -10.0, "dining", None)),
                    readings=(("bofa_checking", last.isoformat(), 100.0),))
    own_accounts(monkeypatch)
    actions.save_net_worth_start(before.replace(day=1))  # both of this period's ends are on or after it
    monkeypatch.setattr(config, "DB_PATH", path)
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(DASHBOARD, default_timeout=60)
    page.query_params["mode"] = "finance"
    page = page.run()
    assert not page.exception
    [note] = [info.value for info in page.info if "Balances start on" in info.value]
    assert "change in card balances" in note and "totals" in note


@pytest.mark.parametrize("extra", [
    "\n[net_worth]\nstart = 2026-12-01  # why\n\n# My loan, keep this\n[[account]]\nkey = \"extra_loan\"\n"
    "name = \"Extra loan\"\ninstitution = \"nelnet\"\nkind = \"loan\"\n",
    "\n[net_worth]\n# My loan, keep this\nstart = 2026-12-01\n",
    "\n[net_worth]\nstart = 2026-12-01\n# My loan, keep this\n",
])
def test_showing_everything_again_keeps_the_comments_around_it(monkeypatch, extra):
    own_accounts(monkeypatch)
    with config.ACCOUNTS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(extra)
    config.reload_accounts()
    assert config.NET_WORTH_START == date(2026, 12, 1)
    assert actions.save_net_worth_start(None)
    written = config.ACCOUNTS_PATH.read_text(encoding="utf-8")
    assert "# My loan, keep this" in written and "[net_worth]" not in written and "start =" not in written


def test_a_start_written_another_way_is_still_taken_out(monkeypatch):
    text = own_accounts(monkeypatch)
    config.ACCOUNTS_PATH.write_text("net_worth = { start = 2026-12-01 }\n" + text, encoding="utf-8")
    config.reload_accounts()
    assert actions.save_net_worth_start(None) and config.NET_WORTH_START is None


def test_a_broken_accounts_file_is_named_and_not_written(monkeypatch):
    text = own_accounts(monkeypatch) + "[oops\n"
    config.ACCOUNTS_PATH.write_text(text, encoding="utf-8")
    with pytest.raises(config.AccountsError):
        actions.save_net_worth_start(START)
    assert config.ACCOUNTS_PATH.read_text(encoding="utf-8") == text


def test_the_tab_says_which_day_a_zero_for_an_emptied_account_takes(tmp_path, monkeypatch):
    today = date.today()
    path = database(tmp_path, readings=(("fidelity_brokerage", today.isoformat(), 4100.0),
                                        ("fidelity_401k", (today - timedelta(days=20)).isoformat(), 800.0)))
    own_accounts(monkeypatch)
    actions.save_net_worth_start(today)
    monkeypatch.setattr(config, "DB_PATH", path)
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    [hint] = [caption.value for caption in page.caption if "Still counted" in caption.value]
    assert f"already empty on {statements.day_words(today)}" in hint and "with that date" in hint


def test_without_a_start_one_points_axis_is_as_it_was(tmp_path, monkeypatch):
    path = database(tmp_path, readings=(("fidelity_brokerage", date.today().isoformat(), 4100.0),))
    page = the_page(monkeypatch, path)
    assert not page.exception
    spec = json.loads(next(iter(page.tabs[1].get("plotly_chart"))).proto.spec)
    assert spec["layout"]["yaxis"].get("rangemode", "normal") == "normal"
