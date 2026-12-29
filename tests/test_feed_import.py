"""Importing what the bank feeds bring, beside the banks' own files: a charge that both bring is stored
once, in any order. See docs/spec.md, Bank feeds. Every file and row is made up."""

import csv
import io
import itertools
import os
import random
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import actions
import config
import db
import load
import queries

DASHBOARD = str(Path(__file__).resolve().parent.parent / "dashboard.py")
HEADER = ["Feed", "Account", "Row Id", "Date", "Amount", "Description", "Balance", "Since"]
START = date(2026, 10, 1)


def day(number: int) -> str:
    """October's day by number; 32 is 1 November."""
    return (START + timedelta(days=number - 1)).isoformat()


def feed_text(*rows: tuple, since: int = 1, account: str = "amex", service: str = "simplefin", balance: tuple | None = None) -> str:
    """A feed file of (row id, day, amount, description) rows, and a (day, balance) line."""
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(HEADER)
    for row_id, number, amount, text in rows:
        writer.writerow([service, account, row_id, day(number), f"{amount:.2f}", text, "", day(since)])
    if balance:
        writer.writerow([service, account, "", day(balance[0]), "", "", f"{balance[1]:.2f}", day(since)])
    return out.getvalue()


def amex_text(*rows: tuple) -> str:
    """An Amex download of (day, amount, description) rows, amounts signed the app's way."""
    return "Date,Description,Amount\n" + "".join(
        f"{date.fromisoformat(day(number)):%m/%d/%Y},{text},{-amount:.2f}\n" for number, amount, text in rows)


def bofa_text(*rows: tuple) -> str:
    """A Bank of America download of (day, amount, description, running balance) rows."""
    return "Date,Description,Amount,Running Bal.\n" + "".join(
        f"{date.fromisoformat(day(number)):%m/%d/%Y},{text},{amount:.2f},{left:.2f}\n" for number, amount, text, left in rows)


COUNT = itertools.count()


def bring(text: str, name: str | None = None) -> dict:
    """Import one file as the page does, but for the rules; it must not be refused."""
    config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.EXPORTS_DIR / (name or f"file{next(COUNT)}.csv")
    path.write_text(text, encoding="utf-8", newline="")
    [result] = load.load_files([path])
    assert "error" not in result, result
    return result


def ask(sql: str) -> list[tuple]:
    with closing(db.connect()) as connection:
        return connection.execute(sql).fetchall()


def money() -> list[float]:
    """Every stored amount, smallest first."""
    return [amount for (amount,) in ask("SELECT amount FROM transactions ORDER BY amount")]


def every_order(files: list[str], expected: list[float], tmp_path: Path, monkeypatch) -> None:
    """Import the files in each order, all of them twice, each order into a database of its own."""
    for number, order in enumerate(itertools.permutations(files)):
        monkeypatch.setattr(config, "DB_PATH", tmp_path / f"order{number}.db")
        for text in order:
            bring(text)
        assert money() == sorted(expected), [files.index(text) for text in order]
        for text in reversed(order):
            assert bring(text)["rows_new"] == 0
        assert money() == sorted(expected)


# ---------------------------------------------------------------- the same charge from both


def test_a_charge_from_the_feed_and_the_banks_file_is_stored_once_in_any_order(tmp_path, monkeypatch):
    feed = feed_text(("t1", 5, -12.0, "Corner Cafe"), ("t2", 7, -80.0, "Paws Vet"))
    bank = amex_text((5, -12.0, "CORNER CAFE CHICAGO IL"), (8, -80.0, "AplPay PAWS VET"))
    every_order([feed, bank], [-12.0, -80.0], tmp_path, monkeypatch)


def test_overlapping_feed_files_and_bank_files_add_up_in_every_order(tmp_path, monkeypatch):
    charges = [(3, -10.0), (8, -20.0), (9, -20.0), (14, -30.0), (20, -40.0)]
    row = [(f"t{number}", when, amount, "Shop") for number, (when, amount) in enumerate(charges)]
    bank = [(when + 1, amount, "SHOP 12") for when, amount in charges]
    files = [feed_text(*row[:3]), feed_text(*row[1:], since=6), amex_text(*bank[:2]), amex_text(*bank[1:])]
    every_order(files, [amount for _, amount in charges], tmp_path, monkeypatch)


@pytest.mark.parametrize("days", [(5, 5), (5, 6)])
def test_two_equal_charges_are_both_kept(days, tmp_path, monkeypatch):
    feed = feed_text(("t1", days[0], -4.5, "Cafe"), ("t2", days[1], -4.5, "Cafe"))
    bank = amex_text(*((when, -4.5, "CAFE") for when in days))
    first_only = amex_text((days[0], -4.5, "CAFE"))
    every_order([feed, bank, first_only], [-4.5, -4.5], tmp_path, monkeypatch)


def test_equal_charges_on_neighbouring_days_find_their_own_day():
    bring(amex_text((5, -4.5, "MONDAY"), (6, -4.5, "TUESDAY"), (7, -4.5, "WEDNESDAY")))
    bring(feed_text(("c", 7, -4.5, "Cafe"), ("a", 5, -4.5, "Cafe"), ("b", 6, -4.5, "Cafe")))
    assert ask("SELECT feed_id, t.description FROM feed_rows JOIN transactions AS t USING (id) ORDER BY 1") == [
        ("a", "MONDAY"), ("b", "TUESDAY"), ("c", "WEDNESDAY")]


def test_neighbouring_equal_charges_both_dated_four_days_later_are_still_two(tmp_path, monkeypatch):
    feed = feed_text(("t1", 1, -4.5, "Cafe"), ("t2", 2, -4.5, "Cafe"))
    every_order([feed, amex_text((5, -4.5, "CAFE"), (6, -4.5, "CAFE"))], [-4.5, -4.5], tmp_path, monkeypatch)


def test_the_same_day_is_never_given_up_for_a_charge_further_off(tmp_path, monkeypatch):
    """The 5th is in both; the 1st is only in the feed and the 9th only in the bank's file."""
    feed = feed_text(("t1", 1, -4.5, "Cafe"), ("t2", 5, -4.5, "Cafe"))
    every_order([feed, amex_text((5, -4.5, "CAFE"), (9, -4.5, "CAFE"))], [-4.5] * 3, tmp_path, monkeypatch)


@pytest.mark.parametrize(("apart", "rows"), [(4, 1), (-4, 1), (5, 2), (-5, 2)])
def test_dates_up_to_four_days_apart_are_one_charge(apart, rows, tmp_path, monkeypatch):
    feed, bank = feed_text(("t1", 10, -9.0, "Shop")), amex_text((10 + apart, -9.0, "SHOP"))
    every_order([feed, bank], [-9.0] * rows, tmp_path, monkeypatch)


def test_a_charge_in_only_one_of_them_stays(tmp_path, monkeypatch):
    feed = feed_text(("t1", 5, -1.0, "Both"), ("t2", 6, -2.0, "Feed only"), ("t3", 6, 1.0, "Refund"))
    bank = amex_text((5, -1.0, "BOTH"), (6, -3.0, "FILE ONLY"))
    every_order([feed, bank], [-1.0, -2.0, -3.0, 1.0], tmp_path, monkeypatch)


def test_a_new_charge_of_the_same_amount_is_new():
    """A fare paid on the 5th, known from both; another on the 7th, which each brings in its turn."""
    bring(amex_text((5, -2.5, "FARE")))
    bring(feed_text(("t1", 5, -2.5, "Fare")))
    assert bring(feed_text(("t1", 5, -2.5, "Fare"), ("t2", 7, -2.5, "Fare")))["rows_new"] == 1
    result = bring(amex_text((5, -2.5, "FARE"), (7, -2.5, "FARE")))
    assert (result["rows_new"], result["rows_duplicate"]) == (0, 2)
    assert bring(amex_text((9, -2.5, "FARE")))["rows_new"] == 1
    assert len(money()) == 3


def test_random_months_add_up_whatever_the_order(monkeypatch, tmp_path):
    """Made-up months with equal amounts ten days apart, or on one day: cut in overlapping
    files, dated up to four days apart, connected again halfway, and imported in a random order."""
    for seed in range(60):
        dice = random.Random(seed)
        charges = [(when + number, -amount, copy) for number, amount in enumerate((3.0, 5.0, 8.0))
                   for when in range(1, 60, 10) for copy in range(dice.choice((1, 1, 2)))]
        charges.sort()
        shift = {(when, amount): dice.randint(0, 4) for when, amount, _ in charges}
        files = []
        for start, end in ((1, 25), (12, 45), (33, 75)):
            files.append(amex_text(*((when + shift[when, amount], amount, "SHOP 1") for when, amount, _ in charges
                                     if start <= when + shift[when, amount] <= end)))
        for start, end, ids in ((1, 20, "old"), (10, 33, "old"), (20, 50, "new"), (36, 75, "new")):
            files.append(feed_text(*((f"{ids}{when}{amount}{copy}", when, amount, "Shop") for when, amount, copy in charges
                                     if start <= when <= end), since=start))
        dice.shuffle(files)
        monkeypatch.setattr(config, "DB_PATH", tmp_path / f"seed{seed}.db")
        for text in [*files, *files]:
            bring(text)
        assert money() == sorted(amount for _, amount, _ in charges), seed


# ---------------------------------------------------------------- new ids for the same rows


def test_a_reconnect_that_changes_every_id_adds_nothing(tmp_path, monkeypatch):
    """Whether the bank's file or the feed brought the rows, equal ones too, and right at Since."""
    charges = [(3, -4.5, "Cafe"), (4, -4.5, "Cafe"), (4, -4.5, "Cafe"), (5, -4.5, "Cafe"), (9, -60.0, "Shop")]
    old = feed_text(*((f"old{number}", *charge) for number, charge in enumerate(charges)), since=3)
    again = feed_text(*((f"new{number}", *charge) for number, charge in enumerate(charges)),
                      ("new9", 11, -4.5, "Cafe"), since=3)
    bank = amex_text(*((when, amount, text.upper() + " CHICAGO IL") for when, amount, text in charges))
    every_order([old, again, bank], [-4.5] * 5 + [-60.0], tmp_path, monkeypatch)


def test_a_card_row_dated_before_since_is_known_again_after_a_reconnect():
    """A card's row is dated the day it was bought, so one that posted later comes with a date before Since."""
    bring(feed_text(("a", 4, -7.0, "Shop"), ("b", 9, -8.0, "Fuel")))
    assert bring(feed_text(("x", 4, -7.0, "Shop"), ("y", 9, -8.0, "Fuel"), since=6))["rows_new"] == 0


def test_a_row_the_feed_leaves_out_once_is_not_the_next_equal_charge():
    bring(feed_text(("a", 5, -4.5, "Cafe"), ("b", 6, -9.0, "Shop")))
    bring(feed_text(("b", 6, -9.0, "Shop"), ("c", 7, -4.5, "Cafe")))  # "a" is missing, "c" is another one
    bring(feed_text(("a", 5, -4.5, "Cafe"), ("b", 6, -9.0, "Shop"), ("c", 7, -4.5, "Cafe")))
    assert money() == [-9.0, -4.5, -4.5]


def test_one_row_with_a_new_id_on_its_own_day_is_the_same_row():
    bring(feed_text(("a", 5, -4.5, "Cafe"), ("b", 6, -9.0, "Shop")))
    assert bring(feed_text(("a2", 5, -4.5, "CAFE "), ("b", 6, -9.0, "Shop")))["rows_new"] == 0


def test_an_older_file_after_a_newer_one_is_harmless():
    """The older one ends before the newer one starts, and lacks nothing: later days weren't there yet."""
    bring(feed_text(("d", 9, -4.5, "Cafe"), ("e", 10, -4.5, "Cafe"), since=8))
    bring(feed_text(("a", 6, -4.5, "Cafe"), ("b", 7, -4.5, "Cafe"), since=1))
    assert len(money()) == 4


# ---------------------------------------------------------------- what stays as it was


def test_accounts_without_a_feed_keep_every_row_and_id():
    """Amex has a feed; checking has none, and its rows of the same amounts are stored as ever."""
    bring(feed_text(("t1", 5, -12.0, "Cafe"), ("t2", 6, -5.0, "Shop")))
    text = bofa_text((5, -12.0, "CAFE", 88.0), (6, -12.0, "CAFE", 76.0), (6, -5.0, "SHOP", 71.0))
    assert bring(text)["rows_new"] == 3 and bring(text)["rows_duplicate"] == 3
    rows = [load.transaction("bofa_checking", day(when), amount, words)
            for when, amount, words in ((5, -12.0, "CAFE"), (6, -12.0, "CAFE"), (6, -5.0, "SHOP"))]
    assert {row_id for (row_id,) in ask("SELECT id FROM transactions WHERE account = 'bofa_checking'")} == set(load.row_ids(rows))
    assert ask("SELECT COUNT(*) FROM feed_rows WHERE account = 'bofa_checking'") == [(0,)]


def test_a_row_keeps_its_id_and_takes_the_banks_category():
    """What is typed for a row (a split, a receipt) goes by its id, so a second source never changes it."""
    bring(feed_text(("t1", 5, -12.0, "Cafe")))
    before = ask("SELECT id, description FROM transactions")
    detailed = f"Date,Description,Amount,Extended Details,Category\n{date.fromisoformat(day(6)):%m/%d/%Y},CAFE,12.00,,Restaurant\n"
    bring(amex_text((6, -12.0, "CAFE")))
    bring(detailed)
    assert ask("SELECT id, description FROM transactions") == before
    assert ask("SELECT source_category FROM transactions") == [("Restaurant",)]


def test_a_crash_halfway_leaves_nothing_and_the_next_try_is_whole(monkeypatch):
    bring(amex_text((5, -12.0, "CAFE")))
    before = ask("SELECT * FROM transactions")
    text = feed_text(("t1", 5, -12.0, "Cafe"), ("t2", 6, -5.0, "Shop"), balance=(6, -17.0))

    def crash(*args):
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(load, "write_readings", crash)
        with pytest.raises(sqlite3.OperationalError):
            bring(text)
    assert ask("SELECT * FROM transactions") == before
    assert ask("SELECT * FROM feed_rows") == [] and ask("SELECT COUNT(*) FROM imports") == [(1,)]
    assert bring(text)["rows_new"] == 1
    with monkeypatch.context() as patched:  # and a bank's file, after it had noted which rows it has
        patched.setattr(load, "insert_new", crash)
        with pytest.raises(sqlite3.OperationalError):
            bring(amex_text((6, -5.0, "SHOP")))
    assert ask("SELECT COUNT(*) FROM feed_rows WHERE file_id IS NULL") == [(1,)]


# ---------------------------------------------------------------- the file and its balance


def test_the_imports_row_names_the_service():
    result = bring(feed_text(("t1", 5, -12.0, "Cafe"), account="fidelity_cash", service="snaptrade"))
    assert (result["institution"], result["rows_read"], result["rows_new"], result["feed"]) == ("snaptrade", 1, 1, "fidelity_cash")
    assert bring(",".join(HEADER) + "\n")["rows_read"] == 0  # a file with no lines


@pytest.mark.parametrize(("text", "words"), [
    (feed_text(("t1", 5, -77.31, "SECRET SHOP"), account="gone"), "'gone'"),
    (feed_text(("t1", 5, -77.31, "SECRET SHOP"), service="other"), "Feed"),
    (feed_text(("t1", 5, -77.31, "SECRET SHOP")).replace("-77.31", "-77.31x"), "amount"),
    (feed_text(("t1", 5, -77.31, "SECRET SHOP")).replace(day(5), "soon"), "date"),
    (feed_text(("t1", 5, -77.31, "SECRET SHOP"), ("t1", 5, -1.0, "SECRET SHOP")), "Row Id"),
    (feed_text(("t1", 5, -77.31, "SECRET SHOP")) + "simplefin,amex,t2,2026-10-0", "cells"),
])
def test_a_file_that_isnt_right_is_refused_without_quoting_it(text, words, tmp_path):
    path = tmp_path / "feed.csv"
    path.write_text(text, encoding="utf-8")
    [result] = load.load_files([path])
    assert words in result["error"]
    assert "77.31" not in result["error"] and "SECRET" not in result["error"]
    assert money() == []


def balances() -> list[tuple]:
    return ask("SELECT as_of, balance, source FROM balances ORDER BY as_of")


def test_the_balance_line_is_a_reading_and_a_later_fetch_replaces_it():
    first = feed_text(balance=(6, -40.0))
    bring(first, "20261006-080000_feed-amex-20261006-060000.csv")
    bring(feed_text(balance=(6, -55.0)), "20261006-121747_feed-amex-20261006-111723.csv")
    assert balances() == [(day(6), -55.0, "simplefin")]
    bring(first, "20261007-080000_feed-amex-20261006-060000.csv")  # the older one again
    assert balances() == [(day(6), -55.0, "simplefin")]
    bring(feed_text(balance=(5, -30.0)), "feed-amex-20261005-060000.csv")  # a day without a reading takes it
    assert balances() == [(day(5), -30.0, "simplefin"), (day(6), -55.0, "simplefin")]


@pytest.mark.parametrize("feed_first", [True, False])
@pytest.mark.parametrize("told", [90.0, 88.0])
def test_a_banks_own_balance_for_a_day_stands(feed_first, told):
    feed = feed_text(("t1", 5, -12.0, "Cafe"), account="bofa_checking", balance=(5, told))
    bank = bofa_text((5, -12.0, "CAFE", 88.0))
    for text in (feed, bank, feed) if feed_first else (bank, feed):
        bring(text)
    assert balances() == [(day(5), 88.0, "bofa")]


def test_a_bank_file_from_earlier_that_day_leaves_the_feeds_balance():
    bring(feed_text(("t1", 5, -12.0, "Cafe"), ("t2", 5, -8.0, "Shop"), account="bofa_checking", balance=(5, 80.0)))
    bring(bofa_text((5, -12.0, "CAFE", 88.0)))
    assert balances() == [(day(5), 80.0, "simplefin")] and len(money()) == 2


def test_a_database_from_before_the_feeds_gains_their_table():
    bring(amex_text((5, -12.0, "CAFE")))
    with closing(sqlite3.connect(config.DB_PATH)) as connection, connection:
        connection.execute("DROP TABLE feed_rows")
    assert bring(feed_text(("t1", 5, -12.0, "Cafe")))["rows_new"] == 0


# ---------------------------------------------------------------- the page


def drop(name: str, text: str) -> None:
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    path = config.INBOX_DIR / name
    path.write_text(text, encoding="utf-8")
    os.utime(path, (time.time() - 60, time.time() - 60))


def open_page(monkeypatch, lines: list[tuple[str, str]]):
    """The page, opened with these lines from feeds.status_lines."""
    from streamlit.testing.v1 import AppTest

    monkeypatch.setitem(sys.modules, "feeds", SimpleNamespace(status_lines=lambda: lines))
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", -5)
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    return page


def test_the_page_says_what_the_feeds_brought_in_one_line(monkeypatch):
    drop("feed-amex-20261005-060000.csv", feed_text(("t1", 5, -12.0, "Cafe")))
    drop("feed-amex-20261006-060000.csv", feed_text(("t1", 5, -12.0, "Cafe"), ("t2", 6, -5.0, "Shop")))
    drop("feed-bofa_checking-20261006-060000.csv", feed_text(("t1", 6, -9.0, "Fuel"), account="bofa_checking"))
    page = open_page(monkeypatch, [])
    captions = [caption.value for caption in page.sidebar.caption]
    assert captions.count("Bank feeds: 2 accounts, 3 new rows") == 1
    assert not any("feed-" in box.value for box in [*page.sidebar.success, *page.sidebar.info, *page.sidebar.caption])
    assert not page.sidebar.warning and actions.inbox_files() == []


def test_the_page_shows_the_feeds_status_as_typed(monkeypatch):
    page = open_page(monkeypatch, [("problem", "Fidelity needs a [new] sign-in."), ("ok", "Bank feeds: last fetch today.")])
    assert [box.value for box in page.sidebar.warning] == [queries.plain_markdown("Fidelity needs a [new] sign-in.")]
    assert queries.plain_markdown("Bank feeds: last fetch today.") in [caption.value for caption in page.sidebar.caption]


def test_the_words_for_one_account_and_no_news():
    assert queries.feed_words([{"feed": "amex", "rows_new": 1}]) == "Bank feeds: 1 account, 1 new row"
    assert queries.feed_words([{"feed": "amex", "rows_new": 0}] * 2) == "Bank feeds: 1 account, no new rows"


def test_the_file_the_fetcher_writes_is_the_one_read_here():
    import feeds

    reading = {"since": date(2026, 10, 1), "balance": (date(2026, 10, 6), -17.0),
               "rows": [{"id": "t,1", "date": date(2026, 10, 5), "amount": -12.0, "description": 'CAFE "ONE", CHICAGO'}]}
    path = feeds.write_transactions("simplefin", "amex", reading, datetime(2026, 10, 6, 6, 1))
    assert load.FEED_FILE.search(path.name).groups() == ("amex", "20261006-060100")
    [result] = load.load_files([path])
    assert (result["feed"], result["rows_new"]) == ("amex", 1)
    assert ask("SELECT description, amount FROM transactions") == [('CAFE "ONE", CHICAGO', -12.0)]
    assert balances() == [(day(6), -17.0, "simplefin")]
