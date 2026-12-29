"""Tests for Net worth: the readings the loader takes from Bank of America's running balance and a
Fidelity positions file, recording a balance on the page, and the measures (queries.net_worth).
Everything here is made up, on the accounts in tests/accounts.toml."""

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import actions
import categorize
import config
import db
import load
import queries

TODAY = date(2026, 11, 7)

BOFA = """\
Description,,Summary Amt.
Beginning balance as of 10/01/2026,,"5,000.00"

Date,Description,Amount,Running Bal.
10/01/2026,Beginning balance as of 10/01/2026,,"5,000.00"
10/02/2026,"AMERICAN EXPRESS DES:ACH PMT ID:W00000001 INDN:REDACTED CO ID:0000000002 WEB","-1,235.00","3,765.00"
10/03/2026,"ACME CORP DES:PAYROLL ID:000003 INDN:REDACTED CO ID:0000000004 PPD","3,000.00","6,765.00"
10/04/2026,CTA VENTRA,-2.50,"6,762.50"
10/04/2026,CTA VENTRA,-2.50,"6,760.00"
"""
POSITIONS_HEADER = ("Account number,Account name,Symbol,Description,Quantity,Last price,Last price change,Current value,"
                    "Today's gain/loss dollar,Today's gain/loss percent,Total gain/loss dollar,Total gain/loss percent,"
                    "Percent of account,Cost basis total,Average cost basis,Type")
HOLDINGS = [  # every row ends with a trailing comma, as Fidelity's do
    'Z00000001,Cash Management,SPAXX**,HELD IN MONEY MARKET,,,,"$1,250.00",,,,,10.00%,,,Cash,',
    'Z00000002,Individual,SPAXX**,HELD IN MONEY MARKET,,,,$100.00,,,,,0.80%,,,Cash,',
    'Z00000002,Individual,FXAIX,FIDELITY 500 INDEX FUND,10.000,$250.00,$1.00,"$2,500.00",$10.00,0.40%,$500.00,25.00%,'
    '20.00%,"$2,000.00",$200.00,Cash,',
    '00004,ACME CORP,RFVTX,AF TRGT DATE 2065 R6,100.00,$80.00,$0.50,"$8,000.00",$50.00,0.63%,$400.00,5.26%,64.00%,'
    '"$7,600.00",$76.00,,',
    'Z00000009,Someone Else,FXAIX,FIDELITY 500 INDEX FUND,1.000,$250.00,$1.00,$250.00,$1.00,0.40%,$50.00,25.00%,'
    '2.00%,$200.00,$200.00,Cash,',
]
FOOTER = ["", '"The data and information in this spreadsheet is provided to you solely for your use."', "",
          "Date downloaded Nov-07-2026 at 1:42 a.m ET", ""]


def positions(footer: bool = True) -> str:
    return "\r\n".join([POSITIONS_HEADER, *HOLDINGS, *(FOOTER if footer else [""])])


def write(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.write_text(text, newline="", encoding="utf-8")
    return path


def stored_readings(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as connection:
        return connection.execute("SELECT account, as_of, balance, source FROM balances ORDER BY account, as_of").fetchall()


def database(tmp_path: Path, rows: tuple = (), readings: tuple = ()) -> Path:
    """A database holding (id, account, date, amount, description, category, transfer_id) rows and
    (account, as_of, balance) readings."""
    path = tmp_path / "finance.db"
    with closing(db.connect(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, transfer_id, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'test')",
            [(*row, row[2][:7]) for row in rows],
        )
        connection.executemany(
            "INSERT INTO balances (account, as_of, balance, source, recorded_at) VALUES (?, ?, ?, 'test', 'test')", readings)
    return path


def row(row_id: str, account: str, day: str, amount: float, category: str = "transfer", transfer_id: str | None = "x",
        description: str = "MOVE") -> tuple:
    return (row_id, account, day, amount, description, category, transfer_id)


def account_row(worth: dict, key: str) -> dict:
    return worth["accounts"].set_index("key").loc[key].to_dict()


# ---------------------------------------------------------------- readings from files


def test_bofa_gives_one_reading_per_day_the_balance_after_the_days_last_row(tmp_path):
    db_path = tmp_path / "finance.db"
    [result] = load.load_files([write(tmp_path, "stmt.csv", BOFA)], db_path)
    assert result["rows_read"] == 4  # the transactions, as before
    assert stored_readings(db_path) == [
        ("bofa_checking", "2026-10-01", 5000.0, "bofa"),  # the beginning balance counts
        ("bofa_checking", "2026-10-02", 3765.0, "bofa"),
        ("bofa_checking", "2026-10-03", 6765.0, "bofa"),
        ("bofa_checking", "2026-10-04", 6760.0, "bofa"),  # after the second of the day's two rows
    ]


def test_a_bofa_file_listed_newest_first_reads_the_same(tmp_path):
    lines = BOFA.splitlines()
    newest_first = "\n".join([*lines[:4], *reversed(lines[4:])]) + "\n"
    db_path = tmp_path / "finance.db"
    load.load_files([write(tmp_path, "stmt.csv", newest_first)], db_path)
    assert [(day, balance) for _, day, balance, _ in stored_readings(db_path)] == [
        ("2026-10-01", 5000.0), ("2026-10-02", 3765.0), ("2026-10-03", 6765.0), ("2026-10-04", 6760.0)]


def bofa_day(*rows: str) -> str:
    """A Bank of America export of 17 October alone, with these rows."""
    return "\n".join(["Date,Description,Amount,Running Bal.",
                      '10/17/2026,Beginning balance as of 10/17/2026,,"1,000.00"', *rows]) + "\n"


NOON = ['10/17/2026,CORNER CAFE,-10.00,"990.00"']
EVENING = [*NOON, '10/17/2026,GROCERY TOWN,-40.00,"950.00"']


@pytest.mark.parametrize(("files", "expected"), [
    ([EVENING, NOON], 950.0),  # downloaded at noon, imported last: its balance is the older one
    ([EVENING, []], 950.0),  # downloaded before anything posted that day
    ([NOON, EVENING], 950.0),
    ([EVENING, NOON, EVENING], 950.0),
    ([EVENING, ['10/17/2026,GROCERY TOWN #12,-40.00,"960.00"']], 960.0),  # a row not seen before: news
])
def test_an_older_bofa_file_never_puts_back_a_days_older_balance(tmp_path, files, expected):
    db_path = tmp_path / "finance.db"
    for number, rows in enumerate(files):
        load.load_files([write(tmp_path, f"stmt{number}.csv", bofa_day(*rows))], db_path)
    assert stored_readings(db_path) == [("bofa_checking", "2026-10-17", expected, "bofa")]


def test_a_bofa_file_that_runs_past_a_day_settles_its_balance(tmp_path):
    """That day was over when it was downloaded, though the bank has since reworded a row stored for it."""
    db_path = tmp_path / "finance.db"
    pending = ['10/17/2026,CORNER CAFE PENDING,-10.00,"990.00"']
    later = [*EVENING, '10/18/2026,TEA HOUSE,-1.00,"949.00"']
    for number, rows in enumerate((EVENING, pending, later)):
        load.load_files([write(tmp_path, f"stmt{number}.csv", bofa_day(*rows))], db_path)
    assert [reading[1:3] for reading in stored_readings(db_path)] == [("2026-10-17", 950.0), ("2026-10-18", 949.0)]


def test_an_older_bofa_file_still_gives_a_day_without_a_reading_its_balance(tmp_path):
    path = database(tmp_path, (row("a", "bofa_checking", "2026-10-17", -40.0),))
    load.load_files([write(tmp_path, "stmt.csv", bofa_day())], path)
    assert stored_readings(path) == [("bofa_checking", "2026-10-17", 1000.0, "bofa")]


def test_a_complete_bofa_file_corrects_a_days_older_balance(tmp_path):
    """A day an older file had already put back, before the loader looked: importing the newer file again mends it."""
    db_path = tmp_path / "finance.db"
    newer = write(tmp_path, "newer.csv", bofa_day(*EVENING))
    load.load_files([newer], db_path)
    with closing(db.connect(db_path)) as connection, connection:
        connection.execute("UPDATE balances SET balance = 990.0")
    load.load_files([newer], db_path)
    assert [reading[2] for reading in stored_readings(db_path)] == [950.0]


def test_a_positions_file_records_one_reading_per_account_as_of_the_day_in_its_name(tmp_path):
    db_path = tmp_path / "finance.db"
    path = write(tmp_path, "20261107-090000_Portfolio_Positions_Nov-02-2026.csv", positions())
    [result] = load.load_files([path], db_path)
    assert result["institution"] == "fidelity positions"
    assert (result["rows_read"], result["rows_new"], result["rows_duplicate"]) == (5, 3, 0)
    assert (result["as_of"], result["accounts"], result["skipped"]) == ("2026-11-02", 3, ["Someone Else"])
    assert stored_readings(db_path) == [
        ("fidelity_401k", "2026-11-02", 8000.0, "fidelity_positions"),
        ("fidelity_brokerage", "2026-11-02", 2600.0, "fidelity_positions"),  # cash plus the fund
        ("fidelity_cash", "2026-11-02", 1250.0, "fidelity_positions"),
    ]
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT count(*) FROM transactions").fetchone() == (0,)


def test_importing_the_same_positions_again_changes_nothing_and_a_new_value_replaces(tmp_path):
    db_path = tmp_path / "finance.db"
    path = write(tmp_path, "Portfolio_Positions_Nov-02-2026.csv", positions())
    load.load_files([path], db_path)
    [again] = load.load_files([path], db_path)
    assert (again["rows_new"], again["rows_duplicate"]) == (0, 3)
    later = write(tmp_path, "later", positions().replace('"$8,000.00"', '"$8,100.00"'))
    [changed] = load.load_files([later.rename(tmp_path / "Portfolio_Positions_Nov-02-2026 (1).csv")], db_path)
    assert (changed["rows_new"], changed["rows_duplicate"]) == (1, 2)
    assert [balance for account, _, balance, _ in stored_readings(db_path) if account == "fidelity_401k"] == [8100.0]


def test_the_day_falls_back_to_the_footer_then_to_the_import_day(tmp_path):
    db_path = tmp_path / "finance.db"
    [footer] = load.load_files([write(tmp_path, "positions.csv", positions())], db_path)
    assert footer["as_of"] == "2026-11-07"
    [none] = load.load_files([write(tmp_path, "undated.csv", positions(footer=False))], db_path)
    assert none["as_of"] == date.today().isoformat()


# ---------------------------------------------------------------- recording a balance


def test_record_balance_stores_what_is_owed_negative_and_replaces_the_same_day(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "finance.db")
    actions.record_balance("amex", date(2026, 10, 31), 250.0)
    actions.record_balance("fidelity_cash", date(2026, 10, 31), 100.0)
    actions.record_balance("amex", date(2026, 10, 31), 300.0)
    assert stored_readings(tmp_path / "finance.db") == [
        ("amex", "2026-10-31", -300.0, "page"), ("fidelity_cash", "2026-10-31", 100.0, "page")]
    with pytest.raises(config.AccountsError, match="isn't one of your accounts"):
        actions.record_balance("nowhere", date(2026, 10, 31), 1.0)


def test_loan_is_a_kind_the_page_can_add(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS_PATH", tmp_path / "accounts.toml")
    key = actions.add_account("Student loan", "loan", "nelnet")
    assert key == "student_loan" and config.ACCOUNTS[key]["kind"] == "loan"
    config.reload_accounts()  # the autouse fixture restores the test accounts afterwards


# ---------------------------------------------------------------- the measures


def test_a_cash_reading_is_brought_to_the_month_end_by_the_transactions_since(tmp_path):
    path = database(tmp_path, rows=(
        row("a", "bofa_checking", "2026-10-29", -50.0, "groceries", None, "GROCERY TOWN"),
        row("b", "bofa_checking", "2026-10-30", 200.0, "income", None, "ACME PAYROLL"),
        row("c", "bofa_checking", "2026-11-01", -999.0, "housing", None, "RENT"),  # next month: not counted
    ), readings=(("bofa_checking", "2026-10-28", 1000.0),))
    worth = queries.net_worth(TODAY, path)
    assert worth["months"] == ["2026-10"]
    bofa = account_row(worth, "bofa_checking")
    assert (bofa["balance"], bofa["as_of"], bofa["exact"]) == (1150.0, date(2026, 10, 28), True)
    assert worth["total"]["2026-10"] == 1150.0 and worth["by_kind"].loc["2026-10", "cash"] == 1150.0
    assert worth["change"] is None and bofa["change"] is None  # no month before it


def test_a_cash_reading_after_the_month_end_is_brought_back_by_the_transactions_between(tmp_path):
    path = database(tmp_path, rows=(row("a", "fidelity_cash", "2026-11-01", -100.0, "dining", None, "CAFE"),),
                    readings=(("fidelity_cash", "2026-11-02", 500.0),))
    worth = queries.net_worth(TODAY, path)
    assert worth["months"] == ["2026-10"]  # a reading on the 2nd stands for the month just ended
    assert account_row(worth, "fidelity_cash")["balance"] == 600.0


def test_an_investment_reading_within_a_week_of_the_month_end_stands_for_it(tmp_path):
    path = database(tmp_path, rows=(row("d", "fidelity_brokerage", "2026-11-01", 40.0, "investment", None, "DIVIDEND RECEIVED"),
                                    row("a", "fidelity_brokerage", "2026-11-03", 400.0)),  # after the reading
                    readings=(("fidelity_brokerage", "2026-11-02", 5000.0),))
    brokerage = account_row(queries.net_worth(TODAY, path), "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["as_of"], brokerage["exact"]) == (5000.0, date(2026, 11, 2), True)
    assert not brokerage["adjusted"]
    assert queries.as_of_label("brokerage", brokerage["as_of"], True, "2026-10") == "Nov 2"


@pytest.mark.parametrize(("category", "transfer_id", "amount", "october"), [
    ("transfer", "x", 400.0, 4600.0), ("retirement", None, 400.0, 4600.0), ("employer_match", None, 400.0, 4600.0),
    ("transfer", "x", -400.0, 5400.0),  # taken out since: added back
    ("income", None, 400.0, 4600.0), ("health", None, -400.0, 5400.0),  # pay into the account, a bill paid from it
    ("uncategorized", None, 400.0, 5000.0),  # not known to be money in: stays in
])
def test_money_that_came_after_the_month_end_is_taken_off_the_reading(tmp_path, category, transfer_id, amount, october):
    path = database(tmp_path, rows=(row("a", "fidelity_brokerage", "2026-11-02", amount, category, transfer_id),
                                    row("b", "fidelity_brokerage", "2026-10-31", 70.0)),  # October's own: stays in
                    readings=(("fidelity_brokerage", "2026-11-02", 5000.0),))
    brokerage = account_row(queries.net_worth(TODAY, path), "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["exact"], brokerage["adjusted"]) == (october, True, october != 5000.0)
    assert queries.as_of_label("brokerage", brokerage["as_of"], True, "2026-10", adjusted=True) == "Nov 2, from transactions"


def test_money_moved_early_in_the_next_month_counts_once(tmp_path):
    """Moved from the bank on the 2nd, positions downloaded on the 7th: October has it in the bank,
    November in the brokerage, and neither month shows it as the market's."""
    path = database(tmp_path, rows=(
        row("t1", "bofa_checking", "2026-11-02", -1850.0, "transfer", "t2"),
        row("t2", "fidelity_brokerage", "2026-11-02", 1850.0, "transfer", "t1"),
    ), readings=(("bofa_checking", "2026-09-30", 3000.0), ("fidelity_brokerage", "2026-09-30", 4000.0),
                 ("fidelity_brokerage", "2026-11-07", 5950.0),  # 4,000 and the 1,850, and 100 from the market
                 ("fidelity_brokerage", "2026-11-30", 6000.0)))
    october = queries.net_worth(TODAY, path)
    assert october["total"].to_dict() == {"2026-09": 7000.0, "2026-10": 7100.0}
    brokerage = account_row(october, "fidelity_brokerage")
    assert (brokerage["change"], brokerage["money_in"], brokerage["growth"]) == (100.0, 0.0, 100.0)
    assert (october["change"], october["market"], october["you"]) == (100.0, 100.0, 0.0)
    november = queries.net_worth(date(2026, 12, 5), path)
    assert november["total"]["2026-11"] == 7150.0
    brokerage = account_row(november, "fidelity_brokerage")
    assert (brokerage["change"], brokerage["money_in"], brokerage["growth"]) == (1900.0, 1850.0, 50.0)
    assert (november["change"], november["market"], november["you"]) == (50.0, 50.0, 0.0)


def test_money_moved_between_a_reading_and_the_month_end_is_added_to_it(tmp_path):
    """Read on the 26th, 1,850 moved from the bank on the 28th: it is in the brokerage at the month
    end, not gone, and the market did nothing."""
    path = database(tmp_path, rows=(
        row("t1", "bofa_checking", "2026-10-28", -1850.0, "transfer", "t2"),
        row("t2", "fidelity_brokerage", "2026-10-28", 1850.0, "transfer", "t1"),
        row("t0", "fidelity_brokerage", "2026-10-26", 70.0),  # the reading's own day: in it already
    ), readings=(("bofa_checking", "2026-09-30", 3000.0), ("fidelity_brokerage", "2026-09-30", 3930.0),
                 ("fidelity_brokerage", "2026-10-26", 4000.0)))
    worth = queries.net_worth(TODAY, path)
    assert worth["total"]["2026-10"] == 1150.0 + 5850.0
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["exact"], brokerage["adjusted"]) == (5850.0, True, True)
    assert (brokerage["growth"], worth["market"]) == (0.0, 0.0)


@pytest.mark.parametrize("start", [None, date(2026, 10, 5)])  # with a start day, the reading is from before it
def test_a_carried_reading_leaves_out_the_money_taken_out_since(tmp_path, monkeypatch, start):
    monkeypatch.setattr(config, "NET_WORTH_START", start)
    path = database(tmp_path, rows=(
        row("t1", "fidelity_brokerage", "2026-10-10", -4000.0, "transfer", "t2"),
        row("t2", "bofa_checking", "2026-10-10", 4000.0, "transfer", "t1"),
    ), readings=(("fidelity_brokerage", "2026-09-30", 4000.0), ("bofa_checking", "2026-09-30", 3000.0)))
    worth = queries.net_worth(TODAY, path)
    assert worth["total"]["2026-10"] == 7000.0
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["exact"], brokerage["adjusted"]) == (0.0, False, True)
    assert queries.as_of_label("brokerage", brokerage["as_of"], False, "2026-10", adjusted=True) == "Sep 30, carried"


def test_todays_point_has_the_money_moved_since_the_last_download(tmp_path):
    path = database(tmp_path, rows=(row("a", "fidelity_brokerage", "2026-11-20", 500.0),),
                    readings=(("fidelity_brokerage", "2026-11-15", 5000.0),))
    assert account_row(queries.net_worth(date(2026, 11, 20), path), "fidelity_brokerage")["balance"] == 5500.0


def test_buying_inside_a_fidelity_cash_account_is_not_spending(tmp_path):
    """Its reading is the sum of all it holds, so a T-bill bought and matured, or a dividend
    reinvested, changes what is held and not how much. Income, fees and spending still do."""
    path = database(tmp_path, rows=(
        row("buy", "fidelity_cash", "2026-08-10", -10000.0, "investment", None, "YOU BOUGHT UNITED STATES TREAS BILLS"),
        row("div", "fidelity_cash", "2026-08-31", 60.0, "investment", None, "DIVIDEND RECEIVED ACME MONEY MARKET"),
        row("rei", "fidelity_cash", "2026-08-31", -60.0, "investment", None, "REINVESTMENT ACME DIVIDEND MONEY MARKET"),
        row("fee", "fidelity_cash", "2026-09-05", -5.0, "investment", None, "WIRE FEE"),
        row("due", "fidelity_cash", "2026-09-10", 10000.0, "investment", None, "REDEMPTION PAYOUT UNITED STATES TREAS BILLS"),
        row("eat", "fidelity_cash", "2026-10-10", -100.0, "dining", None, "CAFE"),
    ), readings=(("fidelity_cash", "2026-07-31", 30000.0),))
    assert queries.net_worth(TODAY, path)["total"].to_dict() == {
        "2026-07": 30000.0, "2026-08": 30060.0, "2026-09": 30055.0, "2026-10": 29955.0}
    assert categorize.investment_category("REDEMPTION PAYOUT UNITED STATES TREAS BILLS", None) == "investment"
    # worked back from a later reading just the same
    later = database(tmp_path / "later", rows=(
        row("buy", "fidelity_cash", "2026-11-01", -10000.0, "investment", None, "YOU BOUGHT UNITED STATES TREAS BILLS"),),
                     readings=(("fidelity_cash", "2026-11-02", 30000.0),))
    assert queries.net_worth(TODAY, later)["total"]["2026-10"] == 30000.0


def test_money_sent_to_an_outside_broker_leaves_a_fidelity_cash_account(tmp_path):
    """A rule of the user's own can file it as investment; it bought nothing in this account."""
    path = database(tmp_path, rows=(
        row("out", "fidelity_cash", "2026-10-10", -2000.0, "investment", None, "DIRECT DEBIT OTHER BROKER SECURITIES"),
    ), readings=(("fidelity_cash", "2026-09-30", 10000.0),))
    assert queries.net_worth(TODAY, path)["total"]["2026-10"] == 8000.0


@pytest.mark.parametrize("reading", [("2026-09-20", 50000.0), ("2026-10-09", 0.0)])  # it grew since, or a 0 typed early
def test_an_emptied_investment_account_never_holds_less_than_nothing(tmp_path, reading):
    path = database(tmp_path, rows=(
        row("t1", "fidelity_brokerage", "2026-10-10", -51200.0, "transfer", "t2"),
        row("t2", "fidelity_roth", "2026-10-10", 51200.0, "transfer", "t1"),
    ), readings=(("fidelity_brokerage", *reading), ("fidelity_roth", "2026-10-31", 52300.0)))
    worth = queries.net_worth(TODAY, path)
    assert worth["total"]["2026-10"] == 52300.0
    assert account_row(worth, "fidelity_brokerage")["balance"] == 0.0


def test_an_account_funded_after_the_month_end_was_never_below_zero_before(tmp_path):
    """1,000 went in on 2 Nov and was 960 on the first reading: the 40 is November's loss, not a debt in October."""
    path = database(tmp_path, rows=(
        row("div", "fidelity_roth", "2026-08-03", 5.0, "investment", None, "DIVIDEND RECEIVED"),  # the history reaches back
        row("t1", "bofa_checking", "2026-11-02", -1000.0, "transfer", "t2"),
        row("t2", "fidelity_brokerage", "2026-11-02", 1000.0, "transfer", "t1"),
    ), readings=(("bofa_checking", "2026-10-31", 3000.0), ("fidelity_brokerage", "2026-11-05", 960.0),
                 ("fidelity_brokerage", "2026-11-30", 960.0)))
    worth = queries.net_worth(date(2026, 12, 5), path)
    assert worth["by_account"]["fidelity_brokerage"].tolist() == [0.0, 0.0, 0.0, 960.0]  # August and September estimated
    assert worth["total"]["2026-10"] == 3000.0
    assert account_row(worth, "fidelity_brokerage")["growth"] == -40.0


def test_a_banks_running_balance_counts_every_row(tmp_path):
    path = database(tmp_path, rows=(row("a", "bofa_checking", "2026-10-29", -500.0, "investment", None, "YOU BOUGHT"),),
                    readings=(("bofa_checking", "2026-10-28", 1000.0),))
    assert account_row(queries.net_worth(TODAY, path), "bofa_checking")["balance"] == 500.0


def test_net_worth_says_how_much_is_counted_for_the_first_time(tmp_path):
    first = (("bofa_checking", "2026-09-30", 1000.0),)
    path = database(tmp_path, readings=(*first, ("fidelity_roth", "2026-10-31", 7000.0), ("amex", "2026-10-31", -300.25)))
    worth = queries.net_worth(TODAY, path)
    assert (worth["change"], worth["first_counted"]) == (6699.75, 6699.75)
    assert queries.net_worth(date(2026, 10, 7), path)["first_counted"] is None  # no month before
    assert queries.net_worth(TODAY, database(tmp_path / "same", readings=first))["first_counted"] is None
    assert queries.net_worth(TODAY, database(tmp_path / "empty"))["first_counted"] is None


def test_net_worth_names_the_accounts_with_transactions_and_no_balance(tmp_path):
    rows = (row("a", "amex", "2026-10-10", -80.0, "groceries", None), row("b", "bofa_checking", "2026-10-11", 5.0))
    path = database(tmp_path, rows=rows, readings=(("bofa_checking", "2026-10-31", 1000.0),))
    assert queries.net_worth(TODAY, path)["without_balance"] == ["amex"]
    assert queries.net_worth(TODAY, database(tmp_path / "none", rows=rows))["without_balance"] == ["bofa_checking", "amex"]
    owed = database(tmp_path / "owed", rows=rows, readings=(("bofa_checking", "2026-10-31", 1000.0), ("amex", "2026-10-31", -80.0)))
    assert queries.net_worth(TODAY, owed)["without_balance"] == []


def test_an_older_investment_reading_is_carried_forward_and_marked(tmp_path):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-10-15", 4000.0),))
    worth = queries.net_worth(TODAY, path)
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["as_of"], brokerage["exact"]) == (4000.0, date(2026, 10, 15), False)
    assert brokerage["growth"] is None and worth["market"] is None


def test_growth_is_the_change_the_money_put_in_does_not_explain(tmp_path):
    path = database(tmp_path, rows=(
        row("t1", "fidelity_cash", "2026-10-10", -600.0, "transfer", "t2"),
        row("t2", "fidelity_brokerage", "2026-10-10", 600.0, "transfer", "t1"),
        row("d", "fidelity_brokerage", "2026-10-20", 20.0, "investment", None, "DIVIDEND RECEIVED"),
        row("b", "fidelity_brokerage", "2026-10-21", -300.0, "investment", None, "YOU BOUGHT"),
    ), readings=(("fidelity_brokerage", "2026-09-30", 4000.0), ("fidelity_brokerage", "2026-10-31", 5000.0),
                 ("fidelity_cash", "2026-09-30", 1000.0)))
    worth = queries.net_worth(TODAY, path)
    assert worth["months"] == ["2026-09", "2026-10"]
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["change"], brokerage["money_in"], brokerage["growth"]) == (1000.0, 600.0, 400.0)
    cash = account_row(worth, "fidelity_cash")
    assert (cash["balance"], cash["change"], cash["money_in"], cash["growth"]) == (400.0, -600.0, None, None)
    assert (worth["change"], worth["market"], worth["you"]) == (400.0, 400.0, 0.0)  # the move itself nets to nothing


@pytest.mark.parametrize(("key", "category", "amount", "money_in"), [
    ("fidelity_hsa", "health", -500.0, -500.0), ("fidelity_hsa", "health", 120.0, 120.0),  # a bill, a refund
    ("fidelity_brokerage", "income", 3000.0, 3000.0),
    ("fidelity_brokerage", "uncategorized", 3000.0, 0.0),  # not known to be money in: the market's until it is
])
def test_bills_and_pay_in_an_investment_account_are_not_the_markets(tmp_path, key, category, amount, money_in):
    path = database(tmp_path, rows=(row("a", key, "2026-10-10", amount, category, None),),
                    readings=((key, "2026-09-30", 4000.0), (key, "2026-10-31", 4000.0 + amount + 70)))
    worth = queries.net_worth(TODAY, path)
    account = account_row(worth, key)
    assert (account["money_in"], account["growth"]) == (money_in, amount + 70 - money_in)
    assert (worth["market"], worth["you"]) == (amount + 70 - money_in, money_in)


@pytest.mark.parametrize(("row_category", "second", "money_in"), [
    ("uncategorized", "shopping", -500.0), ("health", "shopping", -500.0), ("health", "uncategorized", -300.0)])
def test_an_itemized_bill_counts_by_its_lines(tmp_path, row_category, second, money_in):
    """As in the cash flow, whatever category the row itself has: in the month, and in a reading from after it."""
    for day, readings in (("2026-10-10", (("2026-09-30", 4000.0), ("2026-10-31", 3500.0))), ("2026-11-02", (("2026-11-03", 3500.0),))):
        path = database(tmp_path / day, rows=(row("a", "fidelity_hsa", day, -500.0, row_category, None),),
                        readings=tuple(("fidelity_hsa", *reading) for reading in readings))
        with closing(db.connect(path)) as connection, connection:
            connection.executemany("INSERT INTO splits (id, line, category, parent, amount, memo) VALUES ('a', ?, ?, ?, ?, '')",
                                   [(1, "health", "health", -300.0), (2, second, second, -200.0)])
        account = account_row(queries.net_worth(TODAY, path), "fidelity_hsa")
        if day < "2026-11":
            assert (account["money_in"], account["growth"]) == (money_in, -500.0 - money_in)
            assert queries.in_investment_accounts("2026-10", "2026-10", path) == money_in
        else:
            assert account["balance"] == 3500.0 - money_in


def test_growth_needs_a_real_reading_at_both_month_ends(tmp_path):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-09-15", 4000.0), ("fidelity_brokerage", "2026-10-31", 5000.0)))
    worth = queries.net_worth(TODAY, path)
    brokerage = account_row(worth, "fidelity_brokerage")
    assert brokerage["change"] == 1000.0 and brokerage["growth"] is None  # September's reading was carried
    assert (worth["change"], worth["market"], worth["you"]) == (1000.0, None, None)


def test_growth_needs_two_different_readings(tmp_path):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-11-02", 5000.0), ("bofa_checking", "2026-10-31", 1000.0),
                                        ("bofa_checking", "2026-11-08", 1200.0)))
    worth = queries.net_worth(date(2026, 11, 8), path)  # 2 Nov stands for October's end and for today
    assert (worth["today"], worth["change"]) == (date(2026, 11, 8), 200.0)
    assert (account_row(worth, "fidelity_brokerage")["growth"], worth["market"], worth["you"]) == (None, None, None)


def test_the_split_needs_growth_for_every_investment_account_with_a_balance(tmp_path):
    path = database(tmp_path, readings=(
        ("fidelity_brokerage", "2026-09-30", 4000.0), ("fidelity_brokerage", "2026-10-31", 5000.0),
        ("fidelity_401k", "2026-10-31", 9000.0),  # its first reading: no growth yet
    ))
    worth = queries.net_worth(TODAY, path)
    assert worth["change"] == 10000.0 and worth["market"] is None


def test_debts_count_against_net_worth_by_kind(tmp_path):
    path = database(tmp_path, readings=(("amex", "2026-10-31", -300.0), ("bofa_checking", "2026-10-31", 1000.0)))
    worth = queries.net_worth(TODAY, path)
    assert worth["by_kind"].loc["2026-10"].to_dict() == {"cash": 1000.0, "credit": -300.0}
    assert worth["total"]["2026-10"] == 700.0


def test_the_months_run_from_the_first_reading_to_the_month_end_before_today(tmp_path):
    path = database(tmp_path, readings=(("bofa_checking", "2026-09-10", 100.0), ("bofa_checking", "2026-10-20", 200.0)))
    assert queries.net_worth(TODAY, path)["months"] == ["2026-09", "2026-10"]
    assert queries.net_worth(date(2026, 10, 15), path)["months"] == ["2026-09"]
    mid_month = database(tmp_path / "later", readings=(("bofa_checking", "2026-11-15", 100.0),))
    worth = queries.net_worth(date(2026, 11, 20), mid_month)
    assert worth["months"] == ["2026-11"] and worth["today"] == date(2026, 11, 20)  # November hasn't ended: today


def test_nothing_recorded_means_nothing_to_show(tmp_path):
    worth = queries.net_worth(TODAY, database(tmp_path))
    assert worth["months"] == [] and worth["latest"] is None and worth["accounts"].empty


@pytest.mark.parametrize(("day", "month"), [
    (date(2026, 11, 2), "2026-10"), (date(2026, 11, 7), "2026-10"), (date(2026, 11, 8), "2026-11"),
    (date(2026, 10, 25), "2026-10"),
])
def test_which_month_end_a_reading_stands_for(day, month):
    assert queries.served_month(day) == month


# ---------------------------------------------------------------- reaching back before the first reading


def test_a_cash_account_reaches_back_through_its_institutions_transactions(tmp_path):
    path = database(tmp_path, rows=(
        row("a", "fidelity_brokerage", "2026-08-03", 50.0, "investment", None, "DIVIDEND RECEIVED"),  # Fidelity's earliest
        row("b", "fidelity_cash", "2026-09-10", -100.0, "dining", None, "CAFE"),
        row("c", "fidelity_cash", "2026-10-12", 300.0, "income", None, "ACME PAYROLL"),
    ), readings=(("fidelity_cash", "2026-11-02", 1000.0),))
    worth = queries.net_worth(TODAY, path)
    assert worth["months"] == ["2026-08", "2026-09", "2026-10"]
    _, balances = queries.month_end_balances(TODAY, path)
    cash = balances["fidelity_cash"]
    assert {month: found["balance"] for month, found in cash.items()} == {
        "2026-08": 800.0, "2026-09": 700.0, "2026-10": 1000.0}
    assert all(found["exact"] and not found["estimated"] for found in cash.values())
    assert worth["estimated"] == []


def test_nothing_reaches_back_before_the_institutions_earliest_transaction(tmp_path):
    path = database(tmp_path, rows=(
        row("a", "bofa_checking", "2026-06-02", -10.0, "dining", None, "CAFE"),  # another bank's history
        row("b", "fidelity_cash", "2026-09-10", -100.0, "dining", None, "CAFE"),
    ), readings=(("fidelity_cash", "2026-11-02", 1000.0),))
    months, balances = queries.month_end_balances(TODAY, path)
    assert sorted(balances["fidelity_cash"]) == ["2026-09", "2026-10"]  # August's end isn't covered
    assert months == ["2026-09", "2026-10"]  # and BofA, with no reading, has no balance to start earlier


def test_without_transactions_a_reading_reaches_back_only_its_week(tmp_path):
    path = database(tmp_path, readings=(("fidelity_roth", "2026-11-02", 7000.0), ("amex", "2026-11-20", -300.0)))
    months, balances = queries.month_end_balances(date(2026, 11, 25), path)
    assert months == ["2026-10"] and list(balances["fidelity_roth"]) == ["2026-10"] and balances["amex"] == {}


def test_before_its_first_reading_an_investment_balance_is_an_estimate(tmp_path):
    path = database(tmp_path, rows=(
        row("t1", "fidelity_cash", "2026-09-15", -600.0, "transfer", "t2"),
        row("t2", "fidelity_brokerage", "2026-09-15", 600.0, "transfer", "t1"),
        row("p", "fidelity_401k", "2026-10-10", 500.0, "retirement", None, "CONTRIBUTIONS"),
        row("m", "fidelity_401k", "2026-10-10", 50.0, "employer_match", None, "EMPLOYER CONTRIBUTION"),
        row("d", "fidelity_brokerage", "2026-10-20", 20.0, "investment", None, "DIVIDEND RECEIVED"),  # the market's
        row("b", "fidelity_brokerage", "2026-10-21", -300.0, "investment", None, "YOU BOUGHT"),  # not money in
        row("t3", "fidelity_brokerage", "2026-11-01", -200.0, "transfer", "t4"),  # taken out, before the reading
        row("t4", "bofa_checking", "2026-11-01", 200.0, "transfer", "t3"),
    ), readings=(("fidelity_brokerage", "2026-11-02", 5000.0), ("fidelity_401k", "2026-11-02", 9000.0),
                 ("fidelity_cash", "2026-11-02", 1000.0)))
    worth = queries.net_worth(TODAY, path)
    assert worth["months"] == ["2026-09", "2026-10"]
    _, balances = queries.month_end_balances(TODAY, path)
    september = balances["fidelity_brokerage"]["2026-09"]
    # 5,000 less what came in after September 30: nothing in October, 200 taken out in November
    assert september == {"balance": 5200.0, "as_of": date(2026, 11, 2), "exact": False, "estimated": True,
                         "adjusted": False}
    assert balances["fidelity_401k"]["2026-09"]["balance"] == 8450.0  # less October's 500 and 50
    assert balances["fidelity_brokerage"]["2026-10"]["exact"]  # the reading on the 2nd stands for October
    assert worth["estimated"] == ["2026-09"]
    assert worth["total"]["2026-09"] == 5200.0 + 8450.0 + 1000.0
    brokerage = account_row(worth, "fidelity_brokerage")
    assert brokerage["growth"] is None and worth["market"] is None  # never growth from an estimate
    assert queries.as_of_label("brokerage", september["as_of"], False, "2026-09", True) == "est. from Nov 2"


def test_an_investment_account_with_no_activity_is_estimated_at_its_reading(tmp_path):
    path = database(tmp_path, rows=(row("a", "fidelity_cash", "2026-09-10", -100.0, "dining", None, "CAFE"),),
                    readings=(("fidelity_roth", "2026-11-02", 7000.0),))
    _, balances = queries.month_end_balances(TODAY, path)
    assert balances["fidelity_roth"]["2026-09"] == {"balance": 7000.0, "as_of": date(2026, 11, 2), "exact": False,
                                                    "estimated": True, "adjusted": False}


def test_a_late_first_reading_is_estimated_back_to_the_month_before(tmp_path):
    path = database(tmp_path, rows=(row("a", "fidelity_brokerage", "2026-10-03", 100.0),),
                    readings=(("fidelity_brokerage", "2026-11-20", 3000.0),))
    worth = queries.net_worth(date(2026, 11, 25), path)
    assert worth["months"] == ["2026-10", "2026-11"] and worth["estimated"] == ["2026-10"]
    assert worth["by_account"]["fidelity_brokerage"].tolist() == [3000.0, 3000.0]  # the 100 came in before Oct 31
    _, balances = queries.month_end_balances(date(2026, 11, 25), path)
    october = balances["fidelity_brokerage"]["2026-10"]
    assert (october["balance"], october["estimated"], october["exact"]) == (3000.0, True, False)


def test_the_tab_marks_estimates_in_the_chart_and_the_table(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    path = database(tmp_path, rows=(row("a", "fidelity_brokerage", "2026-08-03", 100.0),),
                    readings=(("fidelity_brokerage", "2026-11-20", 3000.0),))
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "RULES_PATH", tmp_path / "rules.csv")
    monkeypatch.setattr(config, "EXPORTS_DIR", tmp_path / "exports")
    monkeypatch.setattr(config, "BUDGET_PATH", tmp_path / "budget.toml")
    monkeypatch.setattr(queries, "date", type("Today", (date,), {"today": staticmethod(lambda: date(2026, 11, 25))}))
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    worth = page.tabs[1]
    chart = next(element for element in worth.get("plotly_chart"))
    assert '"Estimated"' in chart.proto.spec and "circle-open" in chart.proto.spec and '"Today"' in chart.proto.spec
    assert '"margin":{"l":0,"r":0' in chart.proto.spec.replace(" ", "")  # no room kept free beside the lines' names
    assert worth.table[0].value.set_index("Account").loc["Individual", "As of"] == "Nov 20"  # today's, from the reading


def test_each_account_has_its_own_line(tmp_path):
    path = database(tmp_path, rows=(row("a", "fidelity_cash", "2026-09-10", -40.0, "dining", None, "CAFE"),
                                    row("b", "fidelity_cash", "2026-10-10", -100.0, "dining", None, "CAFE")),
                    readings=(("fidelity_cash", "2026-11-02", 1000.0), ("amex", "2026-10-31", -300.0)))
    worth = queries.net_worth(TODAY, path)
    assert list(worth["by_account"].columns) == ["fidelity_cash", "amex"]
    assert worth["by_account"]["fidelity_cash"].tolist() == [1100.0, 1000.0]
    assert pd.isna(worth["by_account"].loc["2026-09", "amex"]) and worth["by_account"].loc["2026-10", "amex"] == -300.0


def test_the_lines_toggle_and_the_axis_fits_the_ones_shown(tmp_path, monkeypatch):
    """Net worth is the gold line and each account a cream one, named at its end; a pill per line
    shows or hides it, and the dollar axis fits what is drawn."""
    import json

    from streamlit.testing.v1 import AppTest

    path = database(tmp_path, readings=(("fidelity_401k", "2026-10-31", 90000.0), ("fidelity_cash", "2026-10-31", 2000.0),
                                        ("fidelity_401k", "2026-09-30", 88000.0), ("fidelity_cash", "2026-09-30", 1500.0)))
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "RULES_PATH", tmp_path / "rules.csv")
    monkeypatch.setattr(config, "EXPORTS_DIR", tmp_path / "exports")
    monkeypatch.setattr(config, "BUDGET_PATH", tmp_path / "budget.toml")
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60).run()
    assert not page.exception

    def drawn() -> dict:
        return json.loads(next(iter(page.tabs[1].get("plotly_chart"))).proto.spec)

    lines = page.tabs[1].pills[0]
    assert lines.value == ["total", "fidelity_cash", "fidelity_401k"]  # every line, to start
    figure = drawn()
    colors = {trace["name"]: trace["line"]["color"] for trace in figure["data"]}
    assert colors == {"Net worth": "#000001", "Cash Management": "#000002", "401(k)": "#000002"}  # gold, cream
    assert {note["text"] for note in figure["layout"]["annotations"]} == {"Net worth", "Cash Management", "401(k)"}
    assert figure["layout"]["yaxis"]["autorange"] is True

    lines.set_value(["fidelity_cash"]).run()  # just the small account: the axis fits it alone
    assert not page.exception
    assert [trace["name"] for trace in drawn()["data"]] == ["Cash Management"]
    lines.set_value([]).run()
    assert not page.tabs[1].get("plotly_chart")
    assert any("Pick a line" in caption.value for caption in page.tabs[1].caption)


# ---------------------------------------------------------------- today, before the month ends


def test_a_positions_download_late_in_the_month_shows_today_with_its_growth(tmp_path):
    """The download from the 28th stands for the 30th, which hasn't come: the tab shows it as today,
    after October, instead of waiting for December."""
    db_path = tmp_path / "finance.db"
    october = positions(footer=False).replace("$250.00,$1.00", "$240.00,$1.00").replace('"$2,500.00"', '"$2,400.00"')
    load.load_files([write(tmp_path, "Portfolio_Positions_Oct-31-2026.csv", october)], db_path)
    load.load_files([write(tmp_path, "Portfolio_Positions_Nov-28-2026.csv", positions(footer=False))], db_path)
    worth = queries.net_worth(date(2026, 11, 28), db_path)
    assert worth["months"] == ["2026-10", "2026-11"] and worth["latest"] == "2026-11"
    assert worth["today"] == date(2026, 11, 28)
    brokerage = account_row(worth, "fidelity_brokerage")
    assert (brokerage["balance"], brokerage["as_of"], brokerage["exact"]) == (2600.0, date(2026, 11, 28), True)
    assert (brokerage["change"], brokerage["growth"]) == (100.0, 100.0)  # the fund rose; nothing was put in
    held = queries.holdings(worth["accounts"], db_path)
    assert set(held.loc[held["key"] == "fidelity_brokerage", "as_of"]) == {date(2026, 11, 28)}
    assert worth["total"]["2026-11"] == 11850.0  # 401(k), brokerage and cash, all from the 28th


def test_a_mid_month_reading_is_today_carried(tmp_path):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-10-31", 5000.0), ("fidelity_brokerage", "2026-11-15", 5200.0)))
    worth = queries.net_worth(date(2026, 11, 28), path)
    brokerage = account_row(worth, "fidelity_brokerage")
    assert worth["today"] == date(2026, 11, 28) and brokerage["balance"] == 5200.0
    assert (brokerage["as_of"], brokerage["exact"], brokerage["growth"]) == (date(2026, 11, 15), False, None)
    assert queries.as_of_label("brokerage", date(2026, 11, 15), False, "2026-11", end=worth["today"]) == "Nov 15, carried"


def test_cash_is_brought_to_today_by_the_transactions_since_its_reading(tmp_path):
    path = database(tmp_path, rows=(row("c", "bofa_checking", "2026-11-20", -200.0, "dining", None, "CAFE"),),
                    readings=(("bofa_checking", "2026-11-10", 1000.0),))
    worth = queries.net_worth(date(2026, 11, 28), path)
    checking = account_row(worth, "bofa_checking")
    assert (checking["balance"], checking["as_of"]) == (800.0, date(2026, 11, 10))
    assert queries.as_of_label("cash", date(2026, 11, 28), True, "2026-11", end=date(2026, 11, 28)) == "Nov 28"
    assert queries.as_of_label("cash", date(2026, 11, 10), True, "2026-11", end=date(2026, 11, 28)) == "Nov 10, from transactions"


def test_a_reading_from_the_first_week_stands_for_the_month_just_ended_and_adds_no_today(tmp_path):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-11-02", 5000.0),))
    worth = queries.net_worth(date(2026, 11, 28), path)
    assert worth["months"] == ["2026-10"] and worth["today"] is None


def test_finance_modes_month_ends_never_include_the_month_under_way(tmp_path):
    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-10-31", 5000.0), ("fidelity_brokerage", "2026-11-28", 5200.0)))
    months, balances = queries.month_end_balances(date(2026, 11, 28), path)
    assert months == ["2026-10"] and set(balances["fidelity_brokerage"]) == {"2026-10"}


def test_the_tab_says_today_for_todays_point(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    path = database(tmp_path, readings=(("fidelity_brokerage", "2026-10-31", 5000.0), ("fidelity_brokerage", "2026-11-28", 5200.0)))
    for name, value in {"DB_PATH": path, "RULES_PATH": tmp_path / "rules.csv", "EXPORTS_DIR": tmp_path / "exports",
                        "BUDGET_PATH": tmp_path / "budget.toml"}.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(queries, "date", type("Today", (date,), {"today": staticmethod(lambda: date(2026, 11, 28))}))
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60).run()
    assert not page.exception
    worth = page.tabs[1]
    assert worth.metric[0].label == "Net worth, today, Nov 28" and worth.metric[0].value == "$5,200"
    assert "Accounts, today, Nov 28" in [heading.value for heading in worth.subheader]
    assert worth.table[0].value.set_index("Account").loc["Individual", "As of"] == "Nov 28"


def balance_page(tmp_path, monkeypatch):
    """The page with made-up accounts of its own to add to, and no balance yet."""
    from streamlit.testing.v1 import AppTest

    here = Path(__file__).resolve().parent
    accounts = tmp_path / "accounts.toml"
    accounts.write_bytes((here / "accounts.toml").read_bytes())
    for name, path in {"ACCOUNTS_PATH": accounts, "ACCOUNTS_SOURCE": accounts, "DB_PATH": tmp_path / "finance.db",
                       "BUDGET_PATH": tmp_path / "budget.toml", "RULES_PATH": tmp_path / "rules.csv"}.items():
        monkeypatch.setattr(config, name, path)
    return AppTest.from_file(str(here.parent / "dashboard.py"), default_timeout=60).run()


def test_a_saved_balance_is_confirmed_and_not_offered_for_the_next_account(tmp_path, monkeypatch):
    page = balance_page(tmp_path, monkeypatch)
    today = date.today()
    page.selectbox(key="balance_account").set_value("amex").run()
    page.number_input(key="balance_amount").set_value(250.0)
    page.button(key="balance_save").click().run()
    assert not page.exception
    assert [toast.value for toast in page.toast] == [queries.plain_markdown(
        f"Saved: Amex, $250.00 owed, as of {today:%b} {today.day}, {today.year}.")]
    assert page.number_input(key="balance_amount").value is None and page.selectbox(key="balance_account").value == "amex"
    page.selectbox(key="balance_account").set_value("fidelity_cash").run()
    assert page.number_input(key="balance_amount").value is None and not page.toast
    page.button(key="balance_save").click().run()  # an empty box is not a balance of 0
    assert "Type the balance first." in [error.value for error in page.error]
    page.number_input(key="balance_amount").set_value(0.0)  # a typed 0 is
    page.button(key="balance_save").click().run()
    assert stored_readings(tmp_path / "finance.db") == [("amex", today.isoformat(), -250.0, "page"),
                                                        ("fidelity_cash", today.isoformat(), 0.0, "page")]


def test_a_second_save_after_a_new_account_does_not_add_it_again(tmp_path, monkeypatch):
    page = balance_page(tmp_path, monkeypatch)
    before = set(config.ACCOUNTS)
    page.selectbox(key="balance_account").set_value("new").run()
    page.text_input(key="balance_name").set_value("Student loan")
    page.text_input(key="balance_institution").set_value("nelnet")
    page.radio(key="balance_kind").set_value("loan").run()
    page.number_input(key="balance_amount").set_value(10_000.0)
    page.button(key="balance_save").click().run()
    assert not page.exception and page.selectbox(key="balance_account").value == "student_loan"
    page.number_input(key="balance_amount").set_value(9_000.0)  # the amount corrected
    page.button(key="balance_save").click().run()
    assert not page.exception and set(config.ACCOUNTS) - before == {"student_loan"}
    assert stored_readings(tmp_path / "finance.db") == [("student_loan", date.today().isoformat(), -9_000.0, "page")]


@pytest.mark.parametrize("then", ["new", "amex"])
def test_an_account_added_before_its_balance_failed_is_picked_not_added_again(tmp_path, monkeypatch, then):
    """Saved again as it stands, it is that account's; for another account picked since, it is that one's."""
    page = balance_page(tmp_path, monkeypatch)
    before, record = set(config.ACCOUNTS), actions.record_balance

    def refuse(*_):
        raise config.AccountsError("no room")

    monkeypatch.setattr(actions, "record_balance", refuse)
    page.selectbox(key="balance_account").set_value("new").run()
    page.text_input(key="balance_name").set_value("Car")
    page.text_input(key="balance_institution").set_value("ally").run()
    page.number_input(key="balance_amount").set_value(700.0)
    page.button(key="balance_save").click().run()
    assert "no room" in [error.value for error in page.error]
    monkeypatch.setattr(actions, "record_balance", record)
    if then != "new":
        page.selectbox(key="balance_account").set_value(then).run()
        assert page.selectbox(key="balance_account").value == then
    page.button(key="balance_save").click().run()
    assert not page.exception and set(config.ACCOUNTS) - before == {"car"}
    assert [reading[0] for reading in stored_readings(tmp_path / "finance.db")] == ["car" if then == "new" else then]
