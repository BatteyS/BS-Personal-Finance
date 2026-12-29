"""Tests for taught CSV layouts (formats.py) and OFX/QFX files (ofx.py), loaded through load.py.
Every file here is made up: Chase-style column names with invented rows and amounts."""

import codecs
from contextlib import closing
from pathlib import Path

import pytest

import actions
import config
import db
import formats
import load
import ofx

CARD_CSV = """Transaction Date,Post Date,Description,Category,Type,Amount,Memo
10/14/2026,10/15/2026,CORNER CAFE,Food & Drink,Sale,-12.50,
10/20/2026,10/20/2026,Payment Thank You-Mobile,,Payment,250.00,
10/21/2026,10/22/2026,CORNER CAFE,Food & Drink,Return,4.00,
"""
CARD_LAYOUT = """
[[csv]]
name = "Chase card"
headers = ["Transaction Date", "Post Date", "Description", "Category", "Type", "Amount", "Memo"]
account = "chase_card"
date = "Transaction Date"
amount = "Amount"
spending_is = "negative"
description = ["Description"]
"""
SPLIT_CSV = """Date,Description,Debit,Credit,Balance
2026-10-02,GROCERY TOWN,45.10,,1000.00
2026-10-03,ACME PAYROLL,,1500.00,2454.90
2026-10-04,PENDING HOLD,,,2454.90
"""
SPLIT_LAYOUT = """
[[csv]]
name = "Credit union checking"
headers = ["date", "description", "debit", "credit", "balance"]
account = "chase_checking"
date = "date"
debit = "debit"
credit = "credit"
description = ["description"]
"""
SGML_OFX = """OFXHEADER:100
DATA:OFXSGML
VERSION:102

<OFX>
<BANKMSGSRSV1><STMTTRNRS><STMTRS>
<CURDEF>USD
<BANKACCTFROM><BANKID>000000000<ACCTID>0000004321<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261005120000[-5:EST]<TRNAMT>-42.10<FITID>1<NAME>GROCERY TOWN<MEMO>STORE 12</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261015<TRNAMT>1500.00<FITID>2<NAME>ACME PAYROLL</STMTTRN>
</BANKTRANLIST>
</STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
"""
XML_OFX = """<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220"?>
<OFX><CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS>
<CCACCTFROM><ACCTID>XXXXXXXXXXXX9876</ACCTID></CCACCTFROM>
<BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20261011</DTPOSTED><TRNAMT>-30.00</TRNAMT><NAME>BOOK NOOK</NAME></STMTTRN>
</BANKTRANLIST>
</CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1></OFX>
"""


@pytest.fixture(autouse=True)
def chase_accounts(monkeypatch):
    """Two made-up accounts at an institution with no built-in parser."""
    accounts = {**config.ACCOUNTS,
                "chase_card": {"institution": "chase", "kind": "credit", "cap_key": None, "name": "Chase card"},
                "chase_checking": {"institution": "chase", "kind": "cash", "cap_key": None, "name": "Chase checking"}}
    monkeypatch.setattr(config, "ACCOUNTS", accounts)


def teach(text: str) -> None:
    config.FORMATS_PATH.write_text(text, encoding="utf-8")


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def stored(db_path: Path) -> list[tuple]:
    with closing(db.connect(db_path)) as connection:
        return connection.execute("SELECT account, date, amount, description FROM transactions ORDER BY date, amount").fetchall()


def test_a_taught_card_layout_loads_with_spending_negative(tmp_path):
    teach(CARD_LAYOUT)
    [result] = load.load_files([write(tmp_path, "Chase1234_Activity.csv", CARD_CSV)], tmp_path / "finance.db")
    assert (result["institution"], result["rows_new"]) == ("Chase card", 3)
    assert stored(tmp_path / "finance.db") == [
        ("chase_card", "2026-10-14", -12.5, "CORNER CAFE"),
        ("chase_card", "2026-10-20", 250.0, "Payment Thank You-Mobile"),
        ("chase_card", "2026-10-21", 4.0, "CORNER CAFE"),
    ]


def test_a_layout_with_spending_positive_is_flipped(tmp_path):
    teach(CARD_LAYOUT.replace('spending_is = "negative"', 'spending_is = "positive"'))
    load.load_files([write(tmp_path, "card.csv", CARD_CSV)], tmp_path / "finance.db")
    assert [row[2] for row in stored(tmp_path / "finance.db")] == [12.5, -250.0, -4.0]  # by date


def test_debit_and_credit_columns_become_one_signed_amount(tmp_path):
    teach(SPLIT_LAYOUT)
    [result] = load.load_files([write(tmp_path, "export.csv", SPLIT_CSV)], tmp_path / "finance.db")
    assert result["rows_read"] == 2  # the hold has neither a debit nor a credit
    assert [(row[1], row[2]) for row in stored(tmp_path / "finance.db")] == [("2026-10-02", -45.1), ("2026-10-03", 1500.0)]


def test_a_debit_and_credit_file_with_only_credits_and_unreadable_dates_is_refused(tmp_path):
    teach(SPLIT_LAYOUT)
    text = "Date,Description,Debit,Credit,Balance\n1.10.26,INTEREST,,5.00,1005.00\n"
    [result] = load.load_files([write(tmp_path, "savings.csv", text)], tmp_path / "finance.db")
    assert result["error"] == "row 2: the date '1.10.26' is not one this app reads"


SPLIT_FIELDS = {"name": "Credit union", "date": "date", "mode": "debit and credit", "debit": "debit", "credit": "credit",
                "description": ["description"]}


def teach_from(tmp_path: Path, *rows: str, **fields) -> dict:
    """Teach the credit union's debit and credit layout with a file of these rows; its import's result."""
    header = "Date,Description,Debit,Credit,Balance"
    path = write(tmp_path, "taught.csv", "\n".join([header, *rows]))
    [result] = actions.teach_csv(path, {**SPLIT_FIELDS, **fields}, header.split(","), "chase_checking")
    return result


def import_rows(tmp_path: Path, *rows: str) -> dict:
    """Import a later file of the same layout."""
    [result] = load.load_files([write(tmp_path, "later.csv", "\n".join(["Date,Description,Debit,Credit,Balance", *rows]))])
    return result


@pytest.mark.parametrize(("debits", "credits", "stored_amounts"), [
    (("45.10", "20.00"), ("-50.00", "-7.00"), [-45.1, -20.0, 50.0, 7.0]),  # credits are written with a minus sign
    (("-45.10", "-20.00"), ("50.00", "7.00"), [-45.1, -20.0, 50.0, 7.0]),  # or debits
    (("45.10", "20.00", "-5.00"), ("50.00", "7.00", "-3.00"), [-45.1, -20.0, 5.0, 50.0, 7.0, -3.0]),  # reversals
])
def test_a_debit_or_credit_column_is_read_the_way_it_is_usually_written(tmp_path, debits, credits, stored_amounts):
    cells = [f"{amount}," for amount in debits] + [f",{amount}" for amount in credits]
    rows = [f"2026-10-{day:02},ROW,{pair},0.00" for day, pair in enumerate(cells, start=2)]
    teach_from(tmp_path, *rows, "Totals,,,999.00,")
    assert [row[2] for row in stored(config.DB_PATH)] == stored_amounts


@pytest.mark.parametrize(("credits", "returned", "amount"), [
    (("1500.00", "20.00"), "-5.00", -5.0),
    (("-1500.00", "-20.00"), "5.00", -5.0),  # a bank that writes its credits with a minus sign
])
def test_a_short_file_with_only_a_reversal_is_read_as_the_file_the_layout_was_taught_with(tmp_path, credits, returned, amount):
    debit, reversal = "10/19/2026,GROCERY TOWN,45.10,,", f"10/20/2026,RETURNED DEPOSIT,,{returned},"
    teach_from(tmp_path, *(f"10/{day},DEPOSIT,,{credit}," for day, credit in zip(("02/2026", "16/2026"), credits)), debit, reversal)
    result = import_rows(tmp_path, debit, reversal)
    assert (result["rows_new"], result["rows_duplicate"]) == (0, 2)
    assert [row[2] for row in stored(config.DB_PATH) if row[3] == "RETURNED DEPOSIT"] == [amount]


def test_a_layout_saved_before_the_signs_were_reads_them_as_it_always_did(tmp_path):
    teach(SPLIT_LAYOUT)
    import_rows(tmp_path, "2026-10-02,GROCERY TOWN,-45.10,,", "2026-10-03,FEE,-3.00,,", "2026-10-04,PAYMENT,,-50.00,")
    assert [row[2] for row in stored(config.DB_PATH)] == [-45.1, -3.0, -50.0]


def test_overlapping_files_with_the_day_first_store_a_purchase_once(tmp_path):
    teach_from(tmp_path, "05/10/2026,GROCERY TOWN,45.10,,", "25/10/2026,ACME PAYROLL,,1500.00,")
    result = import_rows(tmp_path, "05/10/2026,GROCERY TOWN,45.10,,", "06/10/2026,BOOK NOOK,30.00,,")  # no day above 12
    assert (result["rows_new"], result["rows_duplicate"]) == (1, 1)
    assert [row[1] for row in stored(config.DB_PATH)] == ["2026-10-05", "2026-10-06", "2026-10-25"]
    result = import_rows(tmp_path, "07/10/2026,CORNER CAFE,5.00,,", "10/25/2026,TEA ROOM,2.00,,")
    assert result["left_out"] == [{"row": 3, "date": "10/25/2026"}]  # not turned round


@pytest.mark.parametrize(("day_first", "day"), [(None, "2026-05-10"), (False, "2026-05-10"), (True, "2026-10-05")])
def test_a_file_that_cannot_tell_the_day_from_the_month_goes_by_the_forms_answer(tmp_path, day_first, day):
    teach_from(tmp_path, "05/10/2026,GROCERY TOWN,45.10,,", day_first=day_first)
    assert stored(config.DB_PATH)[0][1] == day
    assert formats.read_formats()["csv"][0]["day_first"] is bool(day_first)


def test_a_layout_saved_before_the_day_was_keeps_the_month_first_and_names_what_that_cannot_read(tmp_path):
    teach(SPLIT_LAYOUT)
    result = import_rows(tmp_path, "05/10/2026,GROCERY TOWN,45.10,,", "25/10/2026,ACME PAYROLL,,1500.00,")
    assert result["left_out"] == [{"row": 3, "date": "25/10/2026"}]
    assert [row[1] for row in stored(config.DB_PATH)] == ["2026-05-10"]


def test_a_taught_layout_with_amexs_columns_wins_over_amex(tmp_path):
    teach('[[csv]]\nname = "Credit union"\nheaders = ["Date", "Description", "Amount"]\naccount = "chase_checking"\n'
          'date = "Date"\namount = "Amount"\nspending_is = "negative"\ndescription = ["Description"]\n')
    text = "Date,Description,Amount\n10/04/2026,COFFEE,-5.00\n"
    [result] = load.load_files([write(tmp_path, "export.csv", text)], tmp_path / "finance.db")
    assert result["institution"] == "Credit union"
    assert stored(tmp_path / "finance.db") == [("chase_checking", "2026-10-04", -5.0, "COFFEE")]


def test_a_taught_file_names_the_rows_it_leaves_out_and_reads_the_day_first(tmp_path):
    result = teach_from(tmp_path, "05/10/2026,GROCERY TOWN,45.10,,", "25/10/2026,ACME PAYROLL,,1500.00,",
                        "31/11/2026,INTEREST,,5.00,")
    assert result["left_out"] == [{"row": 4, "date": "31/11/2026"}]
    assert [row[1] for row in stored(config.DB_PATH)] == ["2026-10-05", "2026-10-25"]


@pytest.mark.parametrize("name", [load.POSITIONS, "amex", "bofa"])
def test_a_layout_may_be_called_what_a_built_in_reader_is(tmp_path, name):
    teach(SPLIT_LAYOUT.replace("Credit union checking", name))
    [result] = load.load_files([write(tmp_path, "cu.csv", SPLIT_CSV)])
    assert result["rows_new"] == 2 and result["institution"] == f"{name} (taught)"
    assert not actions.amex_imported()


def test_a_blank_line_under_the_header_does_not_make_the_first_row_the_header(tmp_path):
    path = write(tmp_path, "new.csv", "My bank\n\nDate,Payee,Value\n\n10/04/2026,A,-5\n10/05/2026,B,-6\n")
    assert actions.read_unknown(path)["header"] == ["Date", "Payee", "Value"]


def test_an_untaught_csv_says_so_for_the_page_to_offer_teaching(tmp_path):
    path = write(tmp_path, "card.csv", CARD_CSV)
    [result] = load.load_files([path], tmp_path / "finance.db")
    assert result["unknown"] == "csv" and result["path"] == str(path)


def test_the_header_match_ignores_case_and_order():
    assert formats.read_formats() == {"csv": [], "ofx": [], "receipt": []}  # no file yet
    teach(CARD_LAYOUT)
    layouts = formats.read_formats()["csv"]
    assert formats.match_layout(["memo", "AMOUNT", "type", "category", "description", "post date", "transaction date"], layouts)
    assert formats.match_layout(["transaction date", "description", "amount"], layouts) is None


def test_an_sgml_ofx_statement_loads_on_the_account_its_number_ends_like(tmp_path):
    teach('[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n')
    [result] = load.load_files([write(tmp_path, "statement.qfx", SGML_OFX)], tmp_path / "finance.db")
    assert (result["institution"], result["rows_new"]) == ("ofx", 2)
    assert stored(tmp_path / "finance.db") == [
        ("chase_checking", "2026-10-05", -42.1, "GROCERY TOWN STORE 12"),
        ("chase_checking", "2026-10-15", 1500.0, "ACME PAYROLL"),
    ]


def test_an_xml_ofx_card_statement_loads(tmp_path):
    teach('[[ofx]]\naccount_ends = "9876"\naccount = "chase_card"\n')
    load.load_files([write(tmp_path, "card.ofx", XML_OFX)], tmp_path / "finance.db")
    assert stored(tmp_path / "finance.db") == [("chase_card", "2026-10-11", -30.0, "BOOK NOOK")]


def test_ofx_names_and_memos_are_unescaped():
    text = ("<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><ACCTID>0004321</BANKACCTFROM><BANKTRANLIST>"
            "<STMTTRN><DTPOSTED>20261005<TRNAMT>-9.99<NAME>PHONE &amp; CABLE CO<MEMO>MONTHLY &lt;AUTO&gt;</STMTTRN>"
            "</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>")
    [statement] = ofx.statements(text)
    assert statement["transactions"][0]["description"] == "PHONE & CABLE CO MONTHLY <AUTO>"


def test_ofx_security_names_and_tickers_are_unescaped():
    text = "<SECINFO><SECID><UNIQUEID>000000001</SECID><SECNAME>S&amp;P 500 ETF<TICKER>EX&amp;B</SECINFO>"
    assert ofx.securities(text) == {"000000001": {"ticker": "EX&B", "name": "S&P 500 ETF"}}


def test_an_ofx_account_not_yet_matched_names_its_last_four_digits(tmp_path):
    [result] = load.load_files([write(tmp_path, "statement.qfx", SGML_OFX)], tmp_path / "finance.db")
    assert (result["unknown"], result["account_ends"]) == ("ofx", "4321")
    assert "0000004321" not in result["error"]  # never the whole account number


def test_loading_the_same_ofx_or_csv_twice_adds_nothing(tmp_path):
    teach(CARD_LAYOUT + '\n[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n')
    files = [write(tmp_path, "card.csv", CARD_CSV), write(tmp_path, "statement.qfx", SGML_OFX)]
    load.load_files(files, tmp_path / "finance.db")
    assert [result["rows_new"] for result in load.load_files(files, tmp_path / "finance.db")] == [0, 0]


def test_ofx_dates_and_amounts():
    assert ofx.ofx_date("20261015120000.000[-5:EST]") == "2026-10-15"
    assert [ofx.ofx_date(text) for text in ("garbage", "20260231", "00000000")] == [None, None, None]
    assert (ofx.ofx_amount("-42.10"), ofx.ofx_amount("-42,10"), ofx.ofx_amount("1,500.00")) == (-42.1, -42.1, 1500.0)
    assert (ofx.ofx_amount("-1,234"), ofx.ofx_amount("0,123")) == (-1234.0, 0.12)
    assert ofx.ofx_number("1,234") == 1.234  # units and prices can have three decimals
    assert (ofx.ofx_amount("-1.234,56"), ofx.ofx_amount("-1,234.56")) == (-1234.56, -1234.56)  # the last sign is the point
    assert (ofx.ofx_number("1.234.567,891"), ofx.ofx_number("1,234,567.891")) == (1234567.891, 1234567.891)
    assert (ofx.ofx_number("1.234,567,8"), ofx.ofx_number("1,234,567")) == (None, 1234567.0)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (CARD_LAYOUT.replace('account = "chase_card"', 'account = "nowhere"'), "account must be a key"),
        (CARD_LAYOUT.replace('date = "Transaction Date"', 'date = "When"'), "When isn't one of its headers"),
        (CARD_LAYOUT.replace('spending_is = "negative"', 'spending_is = "sideways"'), "spending_is must be"),
        (CARD_LAYOUT.replace('amount = "Amount"', ''), "name an amount column"),
        (CARD_LAYOUT.replace('amount = "Amount"', 'amount = "Amount"\ndebit = "Type"\ncredit = "Memo"'), "not both"),
        (CARD_LAYOUT.replace('description = ["Description"]', ''), "at least one description"),
        (SPLIT_LAYOUT + 'written_with_minus = "credit"\n', "written_with_minus must be a list"),
        (SPLIT_LAYOUT + 'written_with_minus = ["balance"]\n', "written_with_minus must be a list"),
        (SPLIT_LAYOUT + 'sign_not_seen = "credit"\n', "sign_not_seen must be a list"),
        (SPLIT_LAYOUT + 'sign_not_seen = ["balance"]\n', "sign_not_seen must be a list"),
        (CARD_LAYOUT + 'day_first = "yes"\n', "day_first must be true or false"),
        ('[[ofx]]\naccount_ends = "12"\naccount = "chase_card"\n', "last four digits"),
        ('[[ofx]]\naccount_ends = "1234"\naccount = "chase_card"\n[[ofx]]\naccount_ends = "1234"\naccount = "chase_checking"\n',
         "ofx account 2: another account has account_ends 1234 too"),
        ('[[ofx]]\naccount_ends = "1234"\naccount = ["chase_card"]\n', "account must be a key"),
        (CARD_LAYOUT.replace('account = "chase_card"', 'account = ["chase_card"]'), "account must be text in quotes"),
        (CARD_LAYOUT.replace('name = "Chase card"', 'name = 5'), "name must be text in quotes"),
        (CARD_LAYOUT.replace('date = "Transaction Date"', 'date = 5'), "date must be text in quotes"),
        (CARD_LAYOUT.replace('spending_is = "negative"', 'spending_is = ["negative"]'), "spending_is must be text"),
        (CARD_LAYOUT.replace('description = ["Description"]', 'description = 5'), "description must be a list"),
        (CARD_LAYOUT.replace('description = ["Description"]', 'description = [5]'), "description must be a list"),
        ('[[csv]]\nname = "Card"\nheaders = 5\naccount = "chase_card"\n', "headers must be a list"),
        ('[[csv]]\nname = "Card"\nheaders = [5]\naccount = "chase_card"\n', "headers must be a list"),
        (CARD_LAYOUT.replace("[[csv]]", "[csv]"), r"^formats.toml: write each csv under its own \[\[csv\]\] header"),
        ('[ofx]\naccount_ends = "1234"\naccount = "chase_card"\n', r"write each ofx under its own \[\[ofx\]\] header"),
        ('[receipt]\nname = "Store"\n', r"write each receipt under its own \[\[receipt\]\] header"),
        ('[[receipt]]\nname = "Store"\nheaders = 5\n', "headers must be a list"),
        ('[[receipt]]\nname = "Store"\norder_id = 5\n', "order_id must be text in quotes"),
        ('[[receipt]]\nname = "Store"\nspending_is = ["positive"]\n', "spending_is must be text in quotes"),
        ("[[csv\n", "isn't valid TOML"),
    ],
)
def test_problems_in_formats_toml_are_named(text, message):
    teach(text)
    with pytest.raises(formats.FormatsError, match=message):
        formats.read_formats()


def test_two_stores_cannot_be_taught_under_one_name(tmp_path):
    header = ["Order", "Date", "Item", "Price"]
    fields = {"name": "Store orders", "hint": "first store", "order_id": "order", "date": "date", "item": "item",
              "amount": "price", "spending_is": "positive"}
    path = write(tmp_path, "orders.csv", "Order,Date,Item,Price\nA-1,10/02/2026,STAPLER,7.00\n")
    actions.teach_receipt(path, fields, header)
    before = config.FORMATS_PATH.read_text(encoding="utf-8")
    with pytest.raises(formats.FormatsError, match="the name 'Store orders' is already in use for the charges that read FIRST STORE"):
        actions.teach_receipt(path, {**fields, "hint": "second store"}, [*header, "Tax"])
    assert config.FORMATS_PATH.read_text(encoding="utf-8") == before
    actions.teach_receipt(path, fields, [*header, "Tax"])  # the same store, with a new column
    assert len(formats.read_formats()["receipt"]) == 2


def test_a_formats_toml_not_saved_as_utf_8_is_named():
    config.FORMATS_PATH.write_bytes(CARD_LAYOUT.replace("Chase card", "Caf\u00e9 card").encode("cp1252"))
    with pytest.raises(formats.FormatsError, match="^formats.toml isn't saved as UTF-8"):
        formats.read_formats()


def test_a_broken_formats_toml_stops_every_file_with_its_message(tmp_path):
    teach("[[csv\n")
    results = load.load_files([write(tmp_path, "a.csv", CARD_CSV), write(tmp_path, "b.csv", CARD_CSV)], tmp_path / "f.db")
    assert all(result["error"].startswith("formats.toml isn't valid TOML") for result in results)


def test_the_example_formats_file_reads(monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS", {**config.ACCOUNTS,
                        "example_card": {"institution": "x", "kind": "credit", "cap_key": None, "name": "card"},
                        "example_checking": {"institution": "x", "kind": "cash", "cap_key": None, "name": "checking"}})
    known = formats.read_formats(Path(__file__).resolve().parent.parent / "formats.example.toml")
    assert [layout["name"] for layout in known["csv"]] == ["Example card", "Example checking"]
    assert known["ofx"] == [{"account_ends": "1234", "account": "example_checking"}]
    assert [store["name"] for store in known["receipt"]] == ["Example store orders"]


@pytest.mark.parametrize("amount", ["NaN", "1e999"])
def test_an_ofx_amount_that_is_not_finite_refuses_the_file_naming_the_transaction(tmp_path, amount):
    teach('[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n')
    bad = SGML_OFX.replace("<TRNAMT>-42.10", f"<TRNAMT>{amount}")
    [result] = load.load_files([write(tmp_path, "statement.qfx", bad)], tmp_path / "finance.db")
    assert "GROCERY TOWN" in result["error"] and "not a number" in result["error"]
    assert "rows_new" not in result


@pytest.mark.parametrize(("old", "new", "message"), [
    ("<TRNAMT>-42.10", "<TRNAMT>12.3.4", "the amount '12.3.4' of the transaction 2026-10-05 'GROCERY TOWN' is not a number"),
    ("<TRNAMT>-42.10", "", "the amount '' of the transaction 2026-10-05 'GROCERY TOWN' is not a number"),
    ("20261005120000[-5:EST]", "20260231", "the date '20260231' of the transaction 'GROCERY TOWN' is not one this app reads"),
    ("<DTPOSTED>20261005120000[-5:EST]", "", "the date '' of the transaction 'GROCERY TOWN' is not one this app reads"),
])
def test_an_ofx_transaction_that_cannot_be_read_refuses_the_file_naming_it(tmp_path, old, new, message):
    teach('[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n')
    assert old in SGML_OFX
    [result] = load.load_files([write(tmp_path, "statement.qfx", SGML_OFX.replace(old, new))], tmp_path / "finance.db")
    assert result["error"] == message
    assert stored(tmp_path / "finance.db") == []  # the readable one isn't kept without it


def test_single_brackets_in_formats_toml_reject_the_file_and_never_crash(tmp_path):
    teach(CARD_LAYOUT.replace("[[csv]]", "[csv]"))
    export = tmp_path / "card.csv"
    export.write_text("a,b\n1,2\n", encoding="utf-8")
    [result] = load.load_files([export])
    assert result["error"].startswith("formats.toml: write each csv under its own [[csv]] header, with two brackets")
    with pytest.raises(formats.FormatsError, match="two brackets"):
        actions.add_to_formats('[[ofx]]\naccount_ends = "1234"\naccount = "chase_card"\n')
    assert "[[ofx]]" not in config.FORMATS_PATH.read_text(encoding="utf-8")


def test_a_layout_is_added_to_a_formats_toml_with_a_byte_order_mark():
    config.FORMATS_PATH.write_bytes(codecs.BOM_UTF8 + CARD_LAYOUT.encode())
    actions.add_to_formats('[[ofx]]\naccount_ends = "1234"\naccount = "chase_card"\n')
    known = formats.read_formats()
    assert (len(known["csv"]), len(known["ofx"])) == (1, 1)


def test_two_ofx_accounts_that_end_alike_are_told_apart_by_more_digits(tmp_path):
    first, second = SGML_OFX, SGML_OFX.replace("0000004321", "0000994321")
    teach('[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n\n[[ofx]]\naccount_ends = "994321"\naccount = "chase_card"\n')
    load.load_files([write(tmp_path, "one.qfx", first), write(tmp_path, "two.qfx", second)], tmp_path / "finance.db")
    assert sorted(row[0] for row in stored(tmp_path / "finance.db")) == ["chase_card"] * 2 + ["chase_checking"] * 2


def test_an_ofx_account_matched_twice_the_same_way_still_reads():
    """Two files for one new account, taught in two forms, write the same entry twice."""
    teach('[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n' * 2)
    assert formats.ofx_account("0000004321", formats.read_formats()["ofx"]) == "chase_checking"


def test_a_statement_twice_in_one_ofx_file_counts_once(tmp_path):
    teach('[[ofx]]\naccount_ends = "4321"\naccount = "chase_checking"\n')
    start, end = SGML_OFX.index("<STMTRS>"), SGML_OFX.index("</STMTRS>") + len("</STMTRS>")
    statement = SGML_OFX[start:end]
    twice = SGML_OFX[:end] + statement + SGML_OFX[end:]
    [result] = load.load_files([write(tmp_path, "statement.qfx", twice)], tmp_path / "finance.db")
    assert (result["rows_read"], result["rows_new"]) == (2, 2)
    # another statement with an equal purchase in it, under another id, is a second purchase
    other = SGML_OFX[:end] + statement.replace("<FITID>1", "<FITID>9") + SGML_OFX[end:]
    [result] = load.load_files([write(tmp_path, "other.qfx", other)], tmp_path / "finance.db")
    assert result["rows_read"] == 4


def test_an_ofx_name_in_a_cdata_block_is_read():
    text = XML_OFX.replace("<NAME>BOOK NOOK</NAME>", "<NAME><![CDATA[SHOP & <CO>]]></NAME>")
    assert text != XML_OFX
    [statement] = ofx.statements(text)
    assert statement["transactions"][0]["description"] == "SHOP & <CO>"
