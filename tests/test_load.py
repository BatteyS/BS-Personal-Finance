"""Tests for db.py and load.py, on synthetic exports shaped like the layouts in docs/spec.md.

Nothing here is real data.
"""

import codecs
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import config
import db
import load
import pytest


BOFA = """\
Description,,Summary Amt.
Beginning balance as of 10/01/2026,,"5,000.00"
Total credits,,"3,000.00"
Total debits,,"-1,240.00"
Ending balance as of 10/31/2026,,"6,760.00"

Date,Description,Amount,Running Bal.
10/01/2026,Beginning balance as of 10/01/2026,,"5,000.00"
10/02/2026,"AMERICAN EXPRESS DES:ACH PMT ID:W00000001 INDN:REDACTED CO ID:0000000002 WEB","-1,235.00","3,765.00"
10/03/2026,"ACME CORP DES:PAYROLL ID:000003 INDN:REDACTED CO ID:0000000004 PPD","3,000.00","6,765.00"
10/04/2026,CTA VENTRA,-2.50,"6,762.50"
10/04/2026,CTA VENTRA,-2.50,"6,760.00"
"""

AMEX = """\
Date,Description,Card Member,Account #,Amount
10/03/2026,AUTOPAY PAYMENT - THANK YOU,REDACTED,-00001,-1235.00
10/04/2026,BLUE BOTTLE COFFEE,REDACTED,-00001,5.00
10/06/2026,AMAZON MARKETPLACE REFUND,REDACTED,-00001,-20.00
"""

FIDELITY_HEADER = (
    "Run Date,Account,Account Number,Action,Symbol,Description,Type,Quantity,Price ($),"
    "Commission ($),Fees ($),Accrued Interest ($),Amount ($),Cash Balance ($),Settlement Date"
)


def fidelity(*rows: str) -> str:
    """A Fidelity export around the given data rows: a blank line, the header, then disclaimers."""
    footer = [
        "",
        "",
        '"The data and information in this spreadsheet is provided to you solely for your use."',
        '"Date downloaded 11/06/2026 10:23 am"',
        "",
    ]
    return "\r\n".join(["", FIDELITY_HEADER, *rows, *footer])


FIDELITY = fidelity(
    " 10/15/2026,ROTH IRA,X00000001,CONTRIBUTION CURRENT YEAR (Cash), ,No Description,Cash,0.000,,,,,625,0.00,",
    " 10/16/2026,ROTH IRA,X00000001,YOU BOUGHT FIDELITY 500 INDEX FUND (FXAIX) (Cash),FXAIX,"
    "FIDELITY 500 INDEX FUND,Cash,3.000,214.25,,,,-625,0.00,10/17/2026",
    ' 10/20/2026,Cash Management,Z00000003,TRANSFERRED TO VS Z00000002-1 (Cash), ,No Description,Cash,0.000,,,,,"-1,850",0.00,',
    ' 10/20/2026,Individual - TOD,Z00000002,TRANSFERRED FROM VS Z00000003-1 (Cash), ,No Description,Cash,0.000,,,,,"1,850",0.00,',
    " 10/22/2026,Health Savings Account,X00000004,CONTRIBUTION EMPLOYER (Cash), ,No Description,Cash,0.000,,,,,50,0.00,",
    " 10/25/2026,Individual - TOD,Z00000002,TRANSFER OF ASSETS ACAT RECEIVE (Shares),VTI,"
    "VANGUARD TOTAL STOCK MARKET ETF,Shares,10.000,,,,,,0.00,",
)


def write(folder: Path, name: str, text: str, bom: bool = False) -> Path:
    """Write an export file, optionally with the UTF-8 byte-order mark Fidelity files carry."""
    path = folder / name
    path.write_bytes((codecs.BOM_UTF8 if bom else b"") + text.encode())
    return path


def stored(db_path: Path) -> list[tuple]:
    """(account, date, month, amount, description) for every stored row, in a stable order."""
    with closing(sqlite3.connect(db_path)) as connection:
        return connection.execute(
            "SELECT account, date, month, amount, description FROM transactions"
            " ORDER BY account, date, amount, description"
        ).fetchall()


def test_bofa_skips_the_summary_and_beginning_balance(tmp_path):
    db_path = tmp_path / "finance.db"
    [result] = load.load_files([write(tmp_path, "stmt.csv", BOFA)], db_path)
    assert result["institution"] == "bofa"
    assert stored(db_path) == [
        ("bofa_checking", "2026-10-02", "2026-10", -1235.0,
         "AMERICAN EXPRESS DES:ACH PMT ID:W00000001 INDN:REDACTED CO ID:0000000002 WEB"),
        ("bofa_checking", "2026-10-03", "2026-10", 3000.0,
         "ACME CORP DES:PAYROLL ID:000003 INDN:REDACTED CO ID:0000000004 PPD"),
        ("bofa_checking", "2026-10-04", "2026-10", -2.5, "CTA VENTRA"),
        ("bofa_checking", "2026-10-04", "2026-10", -2.5, "CTA VENTRA"),
    ]


def test_amex_signs_are_flipped(tmp_path):
    db_path = tmp_path / "finance.db"
    load.load_files([write(tmp_path, "activity.csv", AMEX)], db_path)
    assert [(row[4], row[3]) for row in stored(db_path)] == [
        ("AUTOPAY PAYMENT - THANK YOU", 1235.0),  # a payment arrives on the card
        ("BLUE BOTTLE COFFEE", -5.0),  # a charge leaves it
        ("AMAZON MARKETPLACE REFUND", 20.0),
    ]


def test_fidelity_maps_accounts_and_builds_descriptions(tmp_path):
    db_path = tmp_path / "finance.db"
    [result] = load.load_files([write(tmp_path, "Accounts_History.csv", FIDELITY, bom=True)], db_path)
    assert result["institution"] == "fidelity"
    assert result["rows_read"] == 5  # the share-only transfer has no amount
    assert stored(db_path) == [
        ("fidelity_brokerage", "2026-10-20", "2026-10", 1850.0, "TRANSFERRED FROM VS Z00000003-1 (Cash)"),
        ("fidelity_cash", "2026-10-20", "2026-10", -1850.0, "TRANSFERRED TO VS Z00000002-1 (Cash)"),
        ("fidelity_hsa", "2026-10-22", "2026-10", 50.0, "CONTRIBUTION EMPLOYER (Cash)"),
        ("fidelity_roth", "2026-10-15", "2026-10", 625.0, "CONTRIBUTION CURRENT YEAR (Cash)"),
        ("fidelity_roth", "2026-10-16", "2026-10", -625.0,
         "YOU BOUGHT FIDELITY 500 INDEX FUND (FXAIX) (Cash) FIDELITY 500 INDEX FUND"),
    ]


def test_the_longest_fidelity_label_wins(monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS", {
        "cash": {"institution": "fidelity", "kind": "cash", "cap_key": None, "fidelity_label": "CASH MANAGEMENT"},
        "brokerage": {"institution": "fidelity", "kind": "brokerage", "cap_key": None, "fidelity_label": "INDIVIDUAL"},
    })
    assert load.match_fidelity_label("Cash Management (Individual)") == "cash"
    assert load.match_fidelity_label("Individual - TOD") == "brokerage"


def test_row_ids_follow_the_spec():
    row = {"account": "bofa_checking", "date": "2026-10-04", "amount": -2.5, "description": "CTA VENTRA"}
    expected = [
        hashlib.sha256(b"bofa_checking|2026-10-04|-2.50|CTA VENTRA|1").hexdigest(),
        hashlib.sha256(b"bofa_checking|2026-10-04|-2.50|CTA VENTRA|2").hexdigest(),
    ]
    assert load.row_ids([row, dict(row)]) == expected  # two identical rows, two ids


def test_loading_twice_inserts_nothing_new(tmp_path):
    db_path = tmp_path / "finance.db"
    paths = [
        write(tmp_path, "stmt.csv", BOFA),
        write(tmp_path, "activity.csv", AMEX),
        write(tmp_path, "Accounts_History.csv", FIDELITY, bom=True),
    ]
    first = load.load_files(paths, db_path)
    second = load.load_files(paths, db_path)
    assert [result["rows_new"] for result in first] == [4, 3, 5]
    assert [result["rows_new"] for result in second] == [0, 0, 0]
    assert [result["rows_duplicate"] for result in second] == [4, 3, 5]
    assert len(stored(db_path)) == 12
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT count(*) FROM imports").fetchone() == (6,)


def test_an_overlapping_export_inserts_only_its_new_rows(tmp_path):
    db_path = tmp_path / "finance.db"
    earlier = "Date,Description,Amount,Running Bal.\n10/04/2026,CTA VENTRA,-2.50,0.00\n10/04/2026,CTA VENTRA,-2.50,0.00\n"
    later = earlier + "10/04/2026,CTA VENTRA,-2.50,0.00\n10/05/2026,TRADER JOE S #0007,-40.00,0.00\n"
    load.load_files([write(tmp_path, "earlier.csv", earlier)], db_path)
    [result] = load.load_files([write(tmp_path, "later.csv", later)], db_path)
    assert (result["rows_read"], result["rows_new"], result["rows_duplicate"]) == (4, 2, 2)


def test_an_unknown_header_is_rejected_with_its_first_three_lines(tmp_path):
    db_path = tmp_path / "finance.db"
    text = "Name,Balance\nREDACTED,1.00\nREDACTED,2.00\nREDACTED,3.00\n"
    [result] = load.load_files([write(tmp_path, "mystery.csv", text)], db_path)
    assert "layout isn't one this tracker knows yet" in result["error"] and result["unknown"] == "csv"
    assert "Name,Balance" in result["error"] and "REDACTED,2.00" in result["error"]
    assert "3.00" not in result["error"]


def test_amex_plain_download_is_recognized(tmp_path):
    db_path = tmp_path / "finance.db"
    [result] = load.load_files([write(tmp_path, "activity.csv", "Date,Description,Amount\n10/04/2026,COFFEE,5.00\n")], db_path)
    assert result["institution"] == "amex"
    assert [row[3] for row in stored(db_path)] == [-5.0]


def test_other_three_column_files_are_rejected(tmp_path):
    [result] = load.load_files(
        [write(tmp_path, "other.csv", "Posted Date,Payee,Amount\n10/04/2026,COFFEE,5.00\n")], tmp_path / "finance.db"
    )
    assert "error" in result


def test_an_unknown_fidelity_account_stops_that_file_and_asks_what_it_is(tmp_path):
    db_path = tmp_path / "finance.db"
    text = fidelity(" 10/15/2026,Rollover IRA,X00000009,CONTRIBUTION (Cash), ,No Description,Cash,0.000,,,,,100,0.00,")
    path = write(tmp_path, "Accounts_History.csv", text)
    [result] = load.load_files([path], db_path)
    assert result["unknown"] == "fidelity" and result["labels"] == ["Rollover IRA"] and result["path"] == str(path)
    assert result["error"].startswith("the Fidelity account 'Rollover IRA' isn't among your accounts yet")
    assert stored(db_path) == []


def test_every_unknown_fidelity_account_is_named_once_beside_the_known_ones(tmp_path):
    db_path = tmp_path / "finance.db"
    text = fidelity(
        " 10/14/2026,Kids Savings,X00000008,DIVIDEND RECEIVED (Cash), ,No Description,Cash,0.000,,,,,1,0.00,",
        " 10/15/2026,Rollover IRA,X00000009,CONTRIBUTION (Cash), ,No Description,Cash,0.000,,,,,100,0.00,",
        " 10/16/2026,ROTH IRA,X00000001,CONTRIBUTION CURRENT YEAR (Cash), ,No Description,Cash,0.000,,,,,625,0.00,",
        " 10/17/2026,KIDS  savings,X00000008,DIVIDEND RECEIVED (Cash), ,No Description,Cash,0.000,,,,,2,0.00,",
        " 10/18/2026,Old Nickname,X00000007,TRANSFER OF ASSETS (Shares),VTI,VTI,Shares,1.000,,,,,,0.00,",  # no amount
    )
    [result] = load.load_files([write(tmp_path, "Accounts_History.csv", text)], db_path)
    assert result["labels"] == ["Kids Savings", "Rollover IRA"]  # as first written; a row without an amount needs no account
    assert result["matched"] == ["fidelity_roth"]
    assert "accounts 'Kids Savings', 'Rollover IRA' aren't among your accounts yet" in result["error"]
    assert stored(db_path) == []


def test_two_fidelity_labels_matching_equally_well_still_stop_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS", {
        "one": {"institution": "fidelity", "kind": "cash", "cap_key": None, "fidelity_label": "ROTH"},
        "two": {"institution": "fidelity", "kind": "brokerage", "cap_key": None, "fidelity_label": "ROTH"},
    })
    [result] = load.load_files([write(tmp_path, "Accounts_History.csv", FIDELITY)], tmp_path / "finance.db")
    assert result["error"] == "row 3: the Fidelity account 'ROTH IRA' matches two fidelity_labels in accounts.toml equally well"
    assert "unknown" not in result


def test_a_fidelity_row_without_an_account_names_its_row(tmp_path):
    text = fidelity(" 10/15/2026, ,X00000009,CONTRIBUTION (Cash), ,No Description,Cash,0.000,,,,,100,0.00,")
    [result] = load.load_files([write(tmp_path, "Accounts_History.csv", text)], tmp_path / "finance.db")
    assert result["error"] == "row 3: its Account is empty"


def test_a_learned_name_matches_only_the_whole_account(monkeypatch):
    """The page records the names it learns as fidelity_names, so an account it learned as
    "Individual" doesn't swallow a later "Cash Management (Individual)"; a label written by hand
    still matches anywhere in the cell, and a whole name beats it."""
    monkeypatch.setattr(config, "ACCOUNTS", {
        "brokerage": {"institution": "fidelity", "kind": "brokerage", "cap_key": None, "fidelity_names": ["INDIVIDUAL"]},
        "roth": {"institution": "fidelity", "kind": "retirement", "cap_key": "roth", "fidelity_label": "ROTH",
                 "fidelity_names": ["SPOUSE IRA"]},
        "spouse": {"institution": "fidelity", "kind": "retirement", "cap_key": "roth", "fidelity_names": ["ROTH IRA"]},
    })
    assert load.match_fidelity_label("  individual ") == "brokerage"
    assert load.match_fidelity_label("Cash Management (Individual)") is None
    assert load.match_fidelity_label("ROTH IRA") == "spouse"  # the whole name, over ROTH
    assert load.match_fidelity_label("Roth IRA 2") == "roth"
    assert load.match_fidelity_label("Spouse IRA") == "roth"


def test_a_date_with_a_time_after_it_still_loads(tmp_path):
    text = "Date,Description,Amount\n2026-10-15 00:00:00,COFFEE,5.00\n10/16/2026 3:04 PM,TEA,2.50\n"
    db_path = tmp_path / "finance.db"
    [result] = load.load_files([write(tmp_path, "activity.csv", text)], db_path)
    assert [row[1] for row in stored(db_path)] == ["2026-10-15", "2026-10-16"]
    assert load.parse_date("2026-10-15T08:30:00Z") == "2026-10-15"
    assert load.parse_date("10/15/2026 note") is None


def test_a_file_whose_every_amount_row_has_an_unreadable_date_is_refused_not_imported_as_nothing(tmp_path):
    text = "Date,Description,Amount\n15 Oct 26!,COFFEE,5.00\n,,\nDisclaimer text,,\n"
    db_path = tmp_path / "finance.db"
    [result] = load.load_files([write(tmp_path, "activity.csv", text)], db_path)
    assert result["error"] == "row 2: the date '15 Oct 26!' is not one this app reads"
    assert stored(db_path) == []


def test_rows_with_an_unreadable_date_are_left_out_and_named(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "finance.db")
    text = "Date,Description,Amount\n10/04/2026,COFFEE,5.00\n15 Oct 26!,TEA,2.50\n,,\nDisclaimer text,,\n"
    path = write(tmp_path, "activity.csv", text)
    [result] = load.load_files([path])
    assert (result["rows_read"], result["left_out"]) == (1, [{"row": 3, "date": "15 Oct 26!"}])
    assert load.main([str(path)]) == 0
    assert capsys.readouterr().err == ("activity.csv: 1 row was left out, because this app can't read its date: "
                                       "row 3 ('15 Oct 26!').\n")
    [whole] = load.load_files([write(tmp_path, "whole.csv", AMEX)])
    assert "left_out" not in whole


def test_only_the_first_left_out_rows_are_named():
    words = load.left_out_words([{"row": number, "date": "?"} for number in range(2, 9)])
    assert words == ("7 rows were left out, because this app can't read their dates: row 2 ('?'), row 3 ('?'), "
                     "row 4 ('?'), row 5 ('?'), row 6 ('?') and 2 more.")


def test_a_total_row_is_not_named_unless_every_row_is_without_a_date(tmp_path):
    db_path = tmp_path / "finance.db"
    text = "Date,Description,Amount\n10/04/2026,COFFEE,5.00\nTotal,,5.00\n"
    [result] = load.load_files([write(tmp_path, "activity.csv", text)], db_path)
    assert result["rows_read"] == 1 and "left_out" not in result
    [result] = load.load_files([write(tmp_path, "later.csv", text.replace("Total", "Pending"))], db_path)
    assert result["left_out"] == [{"row": 3, "date": "Pending"}]  # money that moves, on a day not known yet
    [result] = load.load_files([write(tmp_path, "pending.csv", "Date,Description,Amount\nPending,COFFEE,5.00\n")], db_path)
    assert result["error"] == "row 2: the date 'Pending' is not one this app reads"


def test_bank_of_america_amex_and_fidelity_always_have_the_month_first(tmp_path):
    """A day above 12 in first place is a mistake there: that row is left out, the others aren't turned round."""
    texts = {"stmt.csv": "Date,Description,Amount,Running Bal.\n05/10/2026,COFFEE,-5.00,100.00\n25/10/2026,TEA,-2.00,98.00\n",
             "amex.csv": "Date,Description,Amount\n05/10/2026,COFFEE,5.00\n25/10/2026,TEA,2.00\n",
             "history.csv": "Run Date,Account,Action,Amount\n05/10/2026,Joint WROS,COFFEE,-5.00\n25/10/2026,Joint WROS,TEA,-2.00\n"}
    db_path = tmp_path / "finance.db"
    for result in load.load_files([write(tmp_path, name, text) for name, text in texts.items()], db_path):
        assert result["left_out"] == [{"row": 3, "date": "25/10/2026"}], result
    assert [row[1] for row in stored(db_path)] == ["2026-05-10"] * 3
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT as_of FROM balances").fetchall() == [("2026-05-10",)]


def test_an_amount_that_is_not_finite_is_refused_with_its_row(tmp_path):
    for bad in ("nan", "inf", "-Infinity", "1e999"):
        text = f"Date,Description,Amount\n10/04/2026,COFFEE,{bad}\n"
        [result] = load.load_files([write(tmp_path, "activity.csv", text)], tmp_path / "finance.db")
        assert result["error"] == f"row 2: the amount {bad!r} is not a number", bad
    assert load.parse_number("nan") is None and load.parse_number("inf") is None


def without_bofa_and_amex(monkeypatch) -> None:
    """Accounts with neither bofa_checking nor amex, as an accounts.toml the page started has."""
    monkeypatch.setattr(config, "ACCOUNTS", {key: spec for key, spec in config.ACCOUNTS.items()
                                             if key not in load.BUILT_IN_ACCOUNTS.values()})


def test_a_bofa_or_amex_file_whose_account_is_not_yours_is_a_file_to_teach(tmp_path, monkeypatch):
    """Their rows always go to bofa_checking and amex. With those not among your accounts, each file
    stops as one for the page to teach, with nothing stored under an account no one has."""
    without_bofa_and_amex(monkeypatch)
    db_path = tmp_path / "finance.db"
    paths = [write(tmp_path, "stmt.csv", BOFA), write(tmp_path, "activity.csv", AMEX)]
    results = load.load_files(paths, db_path)
    assert [(result["unknown"], result["path"]) for result in results] == [("bofa", str(paths[0])), ("amex", str(paths[1]))]
    assert results[0]["error"] == ("its rows go to the account bofa_checking, which isn't among your accounts yet: add it "
                                   "on the page, or copy its [[account]] from accounts.example.toml into accounts.toml")
    assert stored(db_path) == []
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT count(*) FROM balances").fetchone() == (0,)


def test_a_broken_bofa_file_says_what_is_wrong_before_asking_for_its_account(tmp_path, monkeypatch):
    without_bofa_and_amex(monkeypatch)
    text = "Date,Description,Amount,Running Bal.\n10/04/2026,COFFEE,abc,0.00\n"
    [result] = load.load_files([write(tmp_path, "stmt.csv", text)], tmp_path / "finance.db")
    assert result["error"] == "row 2: the amount 'abc' is not a number" and "unknown" not in result


def test_the_accounts_table_follows_config(tmp_path, monkeypatch):
    db_path = tmp_path / "finance.db"
    db.connect(db_path).close()
    without_bofa_and_amex(monkeypatch)
    with closing(db.connect(db_path)) as connection:  # the accounts differ now, so this connect writes them again
        rows = connection.execute("SELECT name, institution, kind, cap_key FROM accounts ORDER BY name").fetchall()
    assert rows == sorted(
        (name, spec["institution"], spec["kind"], spec["cap_key"]) for name, spec in config.ACCOUNTS.items()
    )


def test_the_command_line_prints_one_line_per_file(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "finance.db")
    folder = tmp_path / "exports"
    folder.mkdir()
    write(folder, "stmt.csv", BOFA)
    write(folder, "activity.csv", AMEX)
    write(folder, "notes.txt", "not an export")
    assert load.main([str(folder)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "activity.csv: amex, 3 read, 3 new, 0 duplicate",
        "stmt.csv: bofa, 4 read, 4 new, 0 duplicate",
    ]


def test_a_folder_loads_its_ofx_and_qfx_files_too(tmp_path, capsys):
    for name in ("a.ofx", "b.QFX", "c.csv", "d.zip", "notes.txt"):
        write(tmp_path, name, "")
    assert [path.name for path in load.csv_files([tmp_path])] == ["a.ofx", "b.QFX", "c.csv", "d.zip"]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert load.main([str(empty)]) == 1
    assert capsys.readouterr().err == "no export files found\n"


def test_an_order_history_from_outside_the_exports_folder_is_refused_not_called_new(tmp_path, capsys):
    text = ("Order ID,Order Date,Ship Date,Product Name,Quantity,Unit Price,Total Owed,Order Status\n"
            "111-A,2026-10-01,2026-10-03,BLUE WIDGET,1,10.00,10.00,Closed\n")
    assert load.main([str(write(tmp_path, "orders.csv", text))]) == 1
    assert "copy it there first" in capsys.readouterr().err
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM imports").fetchone() == (0,)
    config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    assert load.main([str(write(config.EXPORTS_DIR, "orders.csv", text))]) == 0


# ---------------------------------------------------------------- how a bank writes its file


def test_a_file_not_saved_as_utf_8_keeps_its_accents(tmp_path):
    path = tmp_path / "activity.csv"
    path.write_bytes("Date,Description,Amount\n10/04/2026,JOE\u2019S CAF\u00c9,5.00\n".encode("cp1252"))
    load.load_files([path], tmp_path / "finance.db")
    assert [row[4] for row in stored(tmp_path / "finance.db")] == ["JOE\u2019S CAF\u00c9"]


def test_an_amount_in_brackets_is_negative():
    assert load.parse_amount("(45.10)", 2) == -45.1 and load.parse_amount("$(1,045.10)", 2) == -1045.1


def test_the_plain_three_columns_beside_one_amex_never_has_are_not_amex():
    plain = {"date", "description", "amount"}
    assert load.detect_institution(plain) == load.detect_institution({*plain, "card member"}) == "amex"
    assert load.detect_institution({*plain, "reference"}) == "amex"
    for others in {"balance"}, {"reference", "balance"}, {"account #", "balance"}:
        assert load.detect_institution(plain | others) is None


@pytest.mark.parametrize("text", ["-12,50", "-1.234,56", "1,2345.00", "12,34,567.00", "1,234.567,8", "0,123"])
def test_a_comma_that_does_not_separate_thousands_is_refused_never_read_past(tmp_path, text):
    [result] = load.load_files([write(tmp_path, "stmt.csv", "Date,Description,Amount,Running Bal.\n"
                                      f'10/04/2026,COFFEE,"{text}",0.00\n')], tmp_path / "finance.db")
    assert result["error"] == f"row 2: the amount {text!r} is not a number"
    assert load.parse_number(text) is None  # shares and prices too


@pytest.mark.parametrize(("text", "number"), [("-1,234.56", -1234.56), ("$1,234,567", 1234567.0), ("($1,234.50)", -1234.5),
                                              ("-$12.00", -12.0), ("1,234.", 1234.0), (" 7 ", 7.0), ("$", None), ("", None)])
def test_an_amount_with_thousands_or_without_reads_as_it_did(text, number):
    assert load.parse_amount(text, 2) == number


def test_a_row_with_an_unreadable_date_is_named_with_a_decimal_comma_too(tmp_path):
    [result] = load.load_files([write(tmp_path, "stmt.csv", "Date,Description,Amount,Running Bal.\n"
                                      '31.10.2026,COFFEE,"-12,50","0,00"\n')], tmp_path / "finance.db")
    assert result["error"] == "row 2: the date '31.10.2026' is not one this app reads"


@pytest.mark.parametrize("opened", ['10/05/2026,"BOOK NOOK,3.00', '10/05/2026,"BOOK NOOK,3.00\n10/06/2026,"A" B,1.00'])
def test_a_quote_never_closed_refuses_the_file_instead_of_swallowing_its_rows(tmp_path, opened):
    text = f"Date,Description,Card Member,Amount\n10/04/2026,COFFEE,X,5.00\n{opened}\n10/07/2026,TEA,X,2.50\n"
    if '"A"' in opened:  # that quote closes the first one, and the text goes on
        text = text.replace("TEA", '"TEA')
    [result] = load.load_files([write(tmp_path, "activity.csv", text)], tmp_path / "finance.db")
    assert "a quote opened there is never closed" in result["error"]
    assert stored(tmp_path / "finance.db") == []


@pytest.mark.parametrize("cell", ['"A" B', 'A "B', '"A ""B"""', '"TWO\nLINES"'])
@pytest.mark.parametrize("end", ["\n", "", "\r\n"])
def test_quotes_that_are_closed_or_inside_a_cell_still_load(tmp_path, cell, end):
    text = f"Date,Description,Card Member,Amount\n10/04/2026,{cell},X,5.00\n10/07/2026,TEA,X,2.50{end}"
    [result] = load.load_files([write(tmp_path, "activity.csv", text)], tmp_path / "finance.db")
    assert result["rows_new"] == 2


def test_the_command_line_leaves_a_file_that_may_not_be_amex_to_the_page(tmp_path, capsys):
    config.ACCOUNTS_PATH.write_text("", encoding="utf-8")
    path = write(tmp_path, "export.csv", "Date,Description,Amount\n10/04/2026,GROCERY,-50.00\n10/05/2026,TEA,-2.00\n")
    assert load.main([str(path)]) == 1
    assert "import it on the page, which asks" in capsys.readouterr().err
