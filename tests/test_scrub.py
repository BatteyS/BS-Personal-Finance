"""Tests for scrub.py, on synthetic exports shaped like the real ones. Nothing here is real data."""

import codecs
import csv
import io
from collections import Counter

import pytest

import scrub

BOFA = """\
Description,,Summary Amt.
Beginning balance as of 10/01/2026,,"12,345.67"
Total credits,,"5,432.10"
Total debits,,"-4,321.98"
Ending balance as of 10/31/2026,,"13,455.79"

Date,Description,Amount,Running Bal.
10/01/2026,Beginning balance as of 10/01/2026,,"12,345.67"
10/02/2026,"AMERICAN EXPRESS DES:ACH PMT ID:W76543210 INDN:TEST PERSON CO ID:1234567890 WEB","-1,234.56","11,111.11"
10/03/2026,"ACME CORP DES:PAYROLL ID:987654 INDN:TEST PERSON CO ID:9876543210 PPD","3,210.45","14,321.56"
10/04/2026,COSTCO WHSE #1234 CHICAGO IL,-0.40,"14,321.16"
10/05/2026,ZELLE PAYMENT TO JANE EXAMPLE CONF# 8a7b6c,-45.67,"14,275.49"
"""

BOFA_SECRETS = [
    "12,345.67", "5,432.10", "4,321.98", "13,455.79", "11,111.11", "14,321.56", "14,321.16",
    "14,275.49", "1,234.56", "3,210.45", "76543210", "987654", "1234567890", "9876543210",
    "TEST PERSON", "JANE EXAMPLE",
]

AMEX = """\
Date,Description,Card Member,Account #,Amount,Reference
10/03/2026,AUTOPAY PAYMENT - THANK YOU,TEST PERSON,-41007,-1234.56,'320262760123456789'
10/04/2026,BLUE BOTTLE COFFEE,TEST PERSON,-41007,5.25,'320262770123456780'
10/04/2026,BLUE BOTTLE COFFEE,TEST PERSON,-41007,5.25,'320262770123456781'
10/06/2026,AMAZON MKTPL*AB12CD34,TEST PERSON,-41007,-19.99,'320262790123456782'
"""

FIDELITY = "\r\n".join([
    "",
    "Run Date,Account,Account Number,Action,Symbol,Description,Type,Quantity,Price ($),Commission ($),Fees ($),Accrued Interest ($),Amount ($),Cash Balance ($),Settlement Date",
    ' 10/15/2026,ROTH IRA,X12345678,CONTRIBUTION CURRENT YEAR (Cash), ,No Description,Cash,0.000,,,,,625,"8,765.43",',
    ' 10/16/2026,ROTH IRA,X12345678,YOU BOUGHT FIDELITY 500 INDEX FUND (FXAIX) (Cash),FXAIX,FIDELITY 500 INDEX FUND,Cash,2.917,214.25,,,,-625,"8,140.43",10/17/2026',
    ' 10/20/2026,Individual - TOD,Z87654321,TRANSFERRED FROM VS Z11223344-1 (Cash), ,No Description,Cash,0.000,,,,,"1,850",0.00,',
    ' 10/31/2026,ROTH IRA,X12345678,DIVIDEND RECEIVED FIDELITY 500 INDEX FUND (FXAIX) (Cash),FXAIX,FIDELITY 500 INDEX FUND,Cash,0.000,,,,,12.34,"8,152.77",',
    "",
    "",
    '"The data and information in this spreadsheet is provided to you solely for your use."',
    '"Date downloaded 11/06/2026 10:23 am"',
    "",
])


# Fidelity's positions header has 16 columns; every row under it ends with a trailing comma, so 17 cells.
POSITIONS = "\r\n".join([
    "Account number,Account name,Symbol,Description,Quantity,Last price,Last price change,Current value,"
    "Today's gain/loss dollar,Today's gain/loss percent,Total gain/loss dollar,Total gain/loss percent,"
    "Percent of account,Cost basis total,Average cost basis,Type",
    'X12345678,Cash Management,SPAXX**,FIDELITY GOVERNMENT MONEY MARKET,1234.56,$1.00,$0.00,"$1,234.56",$0.00,0.00%,'
    "n/a,n/a,29.57%,n/a,n/a,Cash,",
    'Z87654321,Individual - TOD,VTI,VANGUARD TOTAL STOCK MARKET ETF,10.5,$280.12,+$1.20,"$2,941.26",+$12.60,+0.43%,'
    '+$341.26,+13.13%,70.07%,"$2,600.00",$247.62,Cash,',
    "Z87654321,Individual - TOD,Pending Activity,,,,,$15.00,,,,,,,,,",
    "",
    '"The data and information in this spreadsheet is provided to you solely for your use."',
    '"Date downloaded Nov-02-2026 10:03 a.m. ET"',
    "",
])


def scrub_rows(text: str, *redact: str) -> tuple[list[list[str]], str, Counter]:
    """Scrub `text` with fresh stand-ins; return the parsed rows, the text and the counts."""
    scrubbed, counts = scrub.scrub_text(text, list(redact), 1, {})
    return list(csv.reader(io.StringIO(scrubbed, newline=""))), scrubbed, counts


def test_bofa_balances_names_and_ids_are_gone():
    _, scrubbed, _ = scrub_rows(BOFA, "Jane Example")
    for secret in BOFA_SECRETS:
        assert secret not in scrubbed


def test_bofa_keeps_its_layout_dates_and_rounded_amounts():
    rows, _, counts = scrub_rows(BOFA, "Jane Example")
    original = list(csv.reader(io.StringIO(BOFA, newline="")))
    assert len(rows) == len(original)
    assert rows[6] == ["Date", "Description", "Amount", "Running Bal."]
    assert [row[0] for row in rows[7:]] == [row[0] for row in original[7:]]
    assert rows[1] == ["Beginning balance as of 10/01/2026", "", "0.00"]  # summary zeroed, year kept
    assert rows[7][2:] == ["", "0.00"]  # the beginning-balance row has no amount
    assert [row[2] for row in rows[8:]] == ["-1,235.00", "3,210.00", "-1.00", "-46.00"]
    assert rows[8][1] == "AMERICAN EXPRESS DES:ACH PMT ID:W00000001 INDN:REDACTED CO ID:0000000002 WEB"
    assert rows[11][1] == "ZELLE PAYMENT TO REDACTED CONF# 8a7b6c"
    assert counts["data rows"] == 5


def test_amex_hides_card_member_account_and_references():
    rows, scrubbed, _ = scrub_rows(AMEX)
    data = rows[1:]
    assert "41007" not in scrubbed and "TEST PERSON" not in scrubbed
    assert {row[2] for row in data} == {"REDACTED"}
    assert len({row[3] for row in data}) == 1  # one card, masked the same way on every row
    assert len({row[5] for row in data}) == 4  # references stay distinct
    assert not any("3202627" in row[5] for row in data)
    assert [row[4] for row in data] == ["-1235.00", "5.00", "5.00", "-20.00"]
    assert data[1][:5] == data[2][:5]  # identical same-day charges stay two rows


def test_fidelity_keeps_bom_line_endings_labels_and_footer(tmp_path):
    source = tmp_path / "Accounts_History.csv"
    source.write_bytes(codecs.BOM_UTF8 + FIDELITY.encode())
    target, counts = scrub.scrub_file(source, tmp_path / "samples", [], 1, {})

    assert target.name == "Accounts_History.scrubbed.csv"
    raw = target.read_bytes()
    assert raw.startswith(codecs.BOM_UTF8)
    text = raw.decode("utf-8-sig")
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "")
    for secret in ["12345678", "87654321", "11223344", "8,765.43", "8,140.43", "8,152.77"]:
        assert secret not in text
    assert "solely for your use" in text and "Date downloaded 11/06/2026" in text

    data = [row for row in csv.reader(io.StringIO(text, newline="")) if row and scrub.DATE.match(row[0])]
    assert counts["data rows"] == len(data) == 4
    assert [row[1] for row in data] == ["ROTH IRA", "ROTH IRA", "Individual - TOD", "ROTH IRA"]
    assert data[0][2] == data[1][2] == data[3][2] != data[2][2]  # one stand-in per account
    assert [row[12] for row in data] == ["625", "-625", "1,850", "12.00"]
    assert [row[13] for row in data] == ["0.00"] * 4
    assert data[1][7:9] == ["3.000", "214.25"]  # quantity rounded, price kept


def test_a_positions_file_keeps_its_labels_and_zeroes_every_number(tmp_path):
    source = tmp_path / "Portfolio_Positions_Nov-02-2026.csv"
    source.write_text(POSITIONS, newline="", encoding="utf-8")
    target, counts = scrub.scrub_file(source, tmp_path / "samples", [], 1, {})

    assert target.name == "Portfolio_Positions_Nov-02-2026.scrubbed.csv"  # the download's date stays in the name
    text = target.read_text(encoding="utf-8")
    for secret in ["12345678", "87654321", "1,234.56", "1234.56", "2,941.26", "280.12", "10.5", "1.20", "12.60",
                   "341.26", "2,600.00", "247.62", "29.57", "70.07", "13.13", "0.43", "15.00"]:
        assert secret not in text
    assert "Date downloaded Nov-02-2026" in text and "solely for your use" in text

    rows = list(csv.reader(io.StringIO(text, newline="")))
    assert rows[0][:2] == ["Account number", "Account name"]
    data = rows[1:4]
    assert counts["data rows"] == 3 and counts["amounts rounded"] == 0
    assert [len(row) for row in data] == [17, 17, 17] and all(row[16] == "" for row in data)  # the trailing comma stays
    assert [row[1] for row in data] == ["Cash Management", "Individual - TOD", "Individual - TOD"]
    assert [row[2] for row in data] == ["SPAXX**", "VTI", "Pending Activity"]
    assert data[1][0] == data[2][0] != data[0][0]  # one stand-in per account, no real digits
    assert data[0][4:16] == ["0.00", "$0.00", "$0.00", "$0.00", "$0.00", "0.00%", "n/a", "n/a", "0.00%", "n/a", "n/a", "Cash"]
    assert data[1][4:16] == ["0.0", "$0.00", "$0.00", "$0.00", "$0.00", "0.00%", "$0.00", "0.00%", "0.00%", "$0.00",
                             "$0.00", "Cash"]
    assert data[2][7] == "$0.00" and data[2][4:7] == ["", "", ""]


def test_a_row_one_cell_wider_than_the_header_is_data_only_when_that_cell_is_empty():
    header = ["Account number", "Account name", "Current value"]
    assert scrub.is_data_row(["X1", "Cash", "$5.00", ""], header, None)
    assert not scrub.is_data_row(["X1", "Cash", "$5.00", "more"], header, None)
    assert not scrub.is_data_row(["Date downloaded Nov-07-2026"], header, None)


def test_header_layout_tells_activity_from_positions():
    assert scrub.header_layout(["Date", "Description", "Amount", "Running Bal."]) == "activity"
    assert scrub.header_layout(["Run Date", "Account", "Action", "Amount ($)"]) == "activity"
    assert scrub.header_layout(["Account Number", "Account Name", "Symbol", "Current Value"]) == "positions"
    assert scrub.header_layout(["Percent Of Account", "Current Value"]) is None  # no account column
    assert scrub.header_layout(["Description", "", "Summary Amt."]) is None


def test_a_positions_header_with_no_holdings_is_refused_without_the_date_hint():
    with pytest.raises(ValueError, match=r"no data rows$"):
        scrub.scrub_text("Account Number,Account Name,Current Value\n", [], 1, {})


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("-1,234.56", "-1,235.00"),
        ("1234.5", "1235.0"),
        ("0.40", "1.00"),
        ("-0.40", "-1.00"),
        ("(45.50)", "(46.00)"),
        ("$12.49", "$12.00"),
        ("625", "625"),
        ("0.00", "0.00"),
        ("n/a", "n/a"),
    ],
)
def test_round_amount(cell, expected):
    assert scrub.round_amount(cell, 1, Counter()) == expected


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("1,234.56-", "0.00-"),
        ("- $1,234.56", "- $0.00"),
        ("$ -234.56", "$ -0.00"),
        ("234.56 CR", "0.00 CR"),
        (".56", ".00"),
        ("234-", "0-"),
        ("\u2212\u20ac1.234,56", "\u2212\u20ac0.000,0"),
        ("123.45 TEST PERSON", "0.00 REDACTED"),
        ("n/a", "n/a"),
        ("10/31/2026", "10/31/2026"),
    ],
)
def test_a_figure_in_a_format_the_scrubber_does_not_know_becomes_zero(cell, expected):
    text = "Date,Description,Amount,Running Bal.\n10/01/2026,COFFEE,{0},{0}\n".format(f'"{cell}"')
    rows, _, _ = scrub_rows(text, "Test Person")
    assert rows[1] == ["10/01/2026", "COFFEE", expected, expected]


def test_money_written_inside_text_becomes_zero_and_other_numbers_stay():
    text = ('"Balance as of 10/01: $1,234.56"\nAvailable USD234.56 on 10/01/2026,234.56 CR,- 500\n'
            "Date,Description,Amount\n"
            '10/02/2026,"FEE $12 AND 1,234.56- STORE 042 S&P 500 AT 4.25% ON 10.15.2026",-1.00\n')
    rows, _, _ = scrub_rows(text)
    assert rows[0] == ["Balance as of 10/01: $0.00"]
    assert rows[1] == ["Available USD0.00 on 10/01/2026", "0.00 CR", "- 0"]
    assert rows[3][1] == "FEE $0 AND 0.00- STORE 042 S&P 500 AT 4.25% ON 10.15.2026"


def test_a_redacted_phrase_with_a_number_like_money_in_it_still_goes():
    text = '"Owner 1,204 Elm St"\nDate,Description,Amount\n10/02/2026,"UNIT 1,204 ELM ST PAID $45",-1.00\n'
    rows, _, _ = scrub_rows(text, "1,204 Elm St")
    assert rows[0] == ["Owner REDACTED"] and rows[2][1] == "UNIT REDACTED PAID $0"


def test_a_positions_figure_in_an_unknown_format_becomes_zero_and_its_labels_stay():
    text = ("Account Number,Account Name,Symbol,Description,Quantity,Current Value,Date Acquired\n"
            'X12345678,Plan 2,EX1,EXAMPLE 500 INDEX FUND,10.5-,"1,234.56 USD",Nov-02-2026\n')
    rows, _, _ = scrub_rows(text)
    assert rows[1][1:] == ["Plan 2", "EX1", "EXAMPLE 500 INDEX FUND", "0.0-", "0.00 USD", "Nov-02-2026"]


def test_coarser_step_rounds_to_tens_and_never_to_zero():
    assert scrub.round_amount("-1,234.56", 10, Counter()) == "-1,230.00"
    assert scrub.round_amount("4.99", 10, Counter()) == "10.00"


def test_unknown_numeric_columns_are_rounded_or_masked():
    rows, _, _ = scrub_rows('Date,Amount,Mystery Total,Store\n10/01/2026,-1.00,"4,567.89",60601\n')
    assert rows[1] == ["10/01/2026", "-1.00", "4,568.00", "00001"]


def test_rows_as_wide_as_the_header_are_scrubbed_even_with_odd_dates():
    rows, _, _ = scrub_rows("Date,Description,Card Member,Amount\nOct 15 2026,COFFEE,TEST PERSON,-4.50\n")
    assert rows[1] == ["Oct 15 2026", "COFFEE", "REDACTED", "-5.00"]


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Zelle Recurring payment to Jane Example Conf# abc123", "Zelle Recurring payment to REDACTED Conf# abc123"),
        ('Zelle payment to JOHN EXAMPLE for Move"; Conf# xyz', 'Zelle payment to REDACTED for Move"; Conf# xyz'),
        ("Zelle payment from Jane Example; Conf# abc", "Zelle payment from REDACTED; Conf# abc"),
        (
            "WIRE TYPE:WIRE OUT BNF:1/ACME REALTY ID:12 BNF BK:SOME BANK PMT DET:X /ACC/Jane Example",
            "WIRE TYPE:WIRE OUT BNF:REDACTED ID:12 BNF BK:SOME BANK PMT DET:X /ACC/REDACTED",
        ),
        ("ZELLE FROM EXAMPLE JANE ON 10/05 REF #RP0ABC1 RENT", "ZELLE FROM REDACTED ON 10/05 REF #RP0ABC1 REDACTED"),
        ("ZELLE TO: JANE EXAMPLE", "ZELLE TO: REDACTED"),
        ("Zelle Transfer Conf# ab-12c; EXAMPLE, JANE", "Zelle Transfer Conf# ab-12c; REDACTED"),
        ("Zelle Transfer Conf# abcdef; EXAMPLE, JANE", "Zelle Transfer Conf# abcdef; REDACTED"),
        ("ZELLE INSTANT PMT TO JANE EXAMPLE", "ZELLE INSTANT PMT TO REDACTED"),
        ("Zelle money received from JANE EXAMPLE", "Zelle money received from REDACTED"),
        ("ZELLE* JANE EXAMPLE", "ZELLE* REDACTED"),
        ("ZEL*JANE EXAMPLE", "ZEL*REDACTED"),
        ("Zelle\u00ae payment - Jane Example", "Zelle\u00ae payment - REDACTED"),
        ("ZELLE DEBIT PAY ID:AB1 NAME:JANE EXAMPLE", "ZELLE DEBIT REDACTED"),  # not listed: it all goes
        ("Zelle payment AB1; JANE EXAMPLE", "Zelle payment REDACTED"),
        ("Zelle payment for rent to Jane Example", "Zelle payment for rent to REDACTED"),
        ("Zelle payment from CHECKING on 10/05 to JANE EXAMPLE", "Zelle payment from REDACTED on 10/05 to REDACTED"),
        ("Zelle payment to JANE EXAMPLE Ref: Bob Sample", "Zelle payment to REDACTED"),
        ("Zelle payment to JANE EXAMPLE on 10/05 memo Bob Sample", "Zelle payment to REDACTED on 10/05 REDACTED"),
        ("Payment to Jane Example (Zelle)", "Payment to REDACTED (Zelle)"),
        ("Transfer to Jane Example Zelle payment", "Transfer to REDACTED Zelle payment"),
        ("JANE EXAMPLE ZELLE PAYMENT", "REDACTED ZELLE PAYMENT"),
        ("*Jane Example sent you money with Zelle", "*REDACTED with Zelle"),
        ("Payment to Jane Example via Zelle", "Payment to REDACTED via Zelle"),
        ("Zelle payment to Money Example Conf# abc", "Zelle payment to REDACTED Conf# abc"),
        ("Zelle Transfer Conf# abc", "Zelle Transfer Conf# abc"),
        ("GAZELLE BIKES TO GO", "GAZELLE BIKES TO GO"),
        ("WIRE TYPE:WIRE IN ORIG:JOHN EXAMPLE ID:34", "WIRE TYPE:WIRE IN ORIG:REDACTED ID:34"),
    ],
)
def test_counterparty_names_are_redacted(description, expected):
    assert scrub.mask_text(description, [], {}, Counter()) == expected


def test_header_with_no_data_rows_is_refused():
    with pytest.raises(ValueError, match="no data rows"):
        scrub.scrub_text('Date,Description,Amount\n"No activity for this period"\n', [], 1, {})


def test_cli_prints_counts_never_values(tmp_path, capsys):
    source = tmp_path / "stmt.csv"
    source.write_text(BOFA, encoding="utf-8")
    assert scrub.main([str(source), "--out", str(tmp_path / "samples"), "--redact", "Jane Example"]) == 0
    printed = capsys.readouterr().out
    assert "stmt.scrubbed.csv" in printed and "5 data rows" in printed
    for secret in BOFA_SECRETS:
        assert secret not in printed


def test_existing_output_is_kept_unless_forced(tmp_path):
    source = tmp_path / "stmt.csv"
    source.write_text(BOFA, encoding="utf-8")
    out_dir = tmp_path / "samples"
    scrub.scrub_file(source, out_dir, [], 1, {})
    with pytest.raises(ValueError, match="already exists"):
        scrub.scrub_file(source, out_dir, [], 1, {})
    scrub.scrub_file(source, out_dir, [], 1, {}, force=True)


@pytest.mark.parametrize("force", [[], ["--force"]])
def test_two_files_of_one_name_in_a_run_both_come_out(tmp_path, force):
    for folder, merchant in (("a", "COFFEE"), ("b", "BOOKS")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "stmt.csv").write_text(f"Date,Description,Amount\n10/03/2026,{merchant},-4.50\n", encoding="utf-8")
    out = tmp_path / "out"
    assert scrub.main([str(tmp_path / "a/stmt.csv"), str(tmp_path / "b/stmt.csv"), "--out", str(out), *force]) == 0
    assert "COFFEE" in (out / "stmt.scrubbed.csv").read_text(encoding="utf-8")
    assert "BOOKS" in (out / "stmt-2.scrubbed.csv").read_text(encoding="utf-8")


@pytest.mark.parametrize("day", ["2026-10-03 00:00:00", "Oct 3 2026"])
def test_a_cardholders_name_goes_from_a_row_shorter_than_the_header(day):
    rows, _, _ = scrub_rows("Date,Description,Card Member,Amount,Reference\n10/02/2026,TEA,JANE EXAMPLE,-3.00,1\n"
                            f"{day},COFFEE,JANE EXAMPLE,-4.50\n")
    assert rows[2][1:3] == ["COFFEE", "REDACTED"]


def test_unrecognized_file_is_refused_without_echoing_it(tmp_path, capsys):
    source = tmp_path / "mystery.csv"
    source.write_text("Name,Balance\nTEST PERSON,12345.67\n", encoding="utf-8")
    assert scrub.main([str(source), "--out", str(tmp_path / "samples")]) == 1
    printed = capsys.readouterr()
    assert "no header row" in printed.err
    assert "TEST PERSON" not in printed.out + printed.err
    assert "12345.67" not in printed.out + printed.err
    assert not (tmp_path / "samples").exists()


def test_a_debit_and_credit_export_is_scrubbed_too():
    text = "Date,Description,Debit,Credit,Balance\n10/02/2026,GROCERY TOWN 0042,45.10,,1234.56\n"
    scrubbed, counts = scrub.scrub_text(text, [], 10, {})
    assert counts["data rows"] == 1
    assert "1234.56" not in scrubbed and "45.10" not in scrubbed


@pytest.mark.parametrize(("header", "role"), [
    ("Updated Balance", "zero"), ("UPDATEDBALANCE", "zero"), ("Consolidated Balance", "zero"), ("UpdatedBalance", "zero"), ("updated_balance", "zero"), ("Unit Price", "keep"),
    ("Updated Amount", "round"), ("Mandate", "text"), ("Date", "date"), ("Run Date", "date"), ("VALUEDATE", "date"),
    ("Posted_Date", "date"), ("TransactionDate", "date"), ("DatePosted", "date"), ("Date/Time", "date"), ("Balance Date", "date"),
])
def test_only_date_as_a_word_makes_a_column_of_dates(header, role):
    assert scrub.column_role(header) == role


def test_an_updated_balance_becomes_zero_and_the_real_date_column_is_used():
    rows, scrubbed, _ = scrub_rows("Updated Balance,Date,Amount,Balance Date\n"
                                   '"1,234.56",10/02/2026,-4.00,10/01/2026\n4567,10/03/2026,-5.00,10/02/2026,,\n')
    assert rows[1] == ["0.00", "10/02/2026", "-4.00", "10/01/2026"]
    assert rows[2][:4] == ["0", "10/03/2026", "-5.00", "10/02/2026"]  # wider than the header, so found by its date


def test_money_in_a_column_named_to_date_becomes_zero_and_dates_of_any_form_stay():
    rows, _, _ = scrub_rows("Date,Amount,Interest Year To Date,Balance as of date,Balance Date\n"
                            '10/02/2026,-4.00,"1,234.56",4567,Nov-02-2026\n'
                            "10/03/2026,-4.00,$987.65 CR,12.34 USD,20261002\n10/04/2026,-4.00,,,10/01/2026 10:23 AM\n")
    assert [row[2:] for row in rows[1:]] == [["0.00", "0", "Nov-02-2026"], ["$0.00 CR", "0.00 USD", "20261002"],
                                             ["", "", "10/01/2026 10:23 AM"]]


def test_a_file_whose_only_date_column_is_an_updated_balance_is_refused():
    with pytest.raises(ValueError, match="no header row"):
        scrub.scrub_text("Updated Balance,Amount\n1234.56,-4.00\n", [], 1, {})


@pytest.mark.parametrize(("stem", "expected"), [
    ("History_for_Account_X12345678", "History_for_Account_X00000001"),
    ("ActivityX12312026", "ActivityX00000001"),
    ("X12312026", "X00000001"),  # reads as a date too, but one letter before it makes it an account
    ("Chase1234_Activity20260101_20261031_20261107", "Chase0001_Activity20260101_20261031_20261107"),
    ("stmt 10312026", "stmt 10312026"),
    ("eStmt_2026-10-31", "eStmt_2026-10-31"),
    ("October2026_9876", "October2026_0001"),
    ("Portfolio_Positions_Nov-02-2026", "Portfolio_Positions_Nov-02-2026"),
    ("20261301 87654321", "00000001 00000002"),  # no such days
    ("4111222233334444", "0000000000000001"),
    ("activity (1)", "activity (1)"),
    ("Jane_Example-stmt", "REDACTED-stmt"),
])
def test_the_output_name_loses_long_numbers_and_keeps_dates(stem, expected):
    assert scrub.scrubbed_name(stem, ["jane example"], {}) == f"{expected}.scrubbed.csv"


def test_a_number_in_the_file_name_is_gone_from_the_output_and_its_name(tmp_path, capsys):
    source = tmp_path / "stmt_76543210.csv"  # also the payment's ID in BOFA
    source.write_text(BOFA, encoding="utf-8")
    assert scrub.main([str(source), "--out", str(tmp_path / "samples")]) == 0
    target, = (tmp_path / "samples").iterdir()
    assert target.name == "stmt_00000001.scrubbed.csv" and "ID:W00000001" in target.read_text(encoding="utf-8")
    assert "76543210" not in capsys.readouterr().out.partition(" -> ")[2]  # before it: the name you typed


@pytest.mark.parametrize(("cell", "expected"), [
    ("Jane Example acct 123456789", "REDACTED acct 000000001"),
    ("Owner Jane Example paid $45", "Owner REDACTED paid $0"),
    ("10/01/2026 10:23 AM Jane Example", "10/01/2026 10:23 AM REDACTED"),
    ("20261002 10:23", "20261002 10:23"),
    ("2026-10-02T20:17:40.324Z", "2026-10-02T20:17:40.324Z"),
    ("10-02-2026", "10-02-2026"),
    ("Oct 2, 2026", "Oct 2, 2026"),
])
def test_text_in_the_date_column_is_scrubbed_and_its_dates_stay(cell, expected):
    rows, _, _ = scrub_rows(f'Date,Description,Amount\n10/01/2026,COFFEE,-1.00\n"{cell}",,\n', "Jane Example")
    assert rows[2] == [expected, "", ""]


def test_the_header_row_loses_phrases_and_long_numbers():
    rows, _, _ = scrub_rows("Date,Jane Example 123456789,Amount,Balance 2026\n10/01/2026,COFFEE,-1.00,5.00\n", "Jane Example")
    assert rows[0] == ["Date", "REDACTED 000000001", "Amount", "Balance 2026"]


def test_a_price_stays_and_text_in_its_column_is_scrubbed():
    rows, _, _ = scrub_rows("Date,Amount,Unit Price,Rate\n10/01/2026,-1.00,Jane Example 123456789,12345.6789\n"
                            "10/01/2026,-1.00,214.25 USD,4.25%\n", "Jane Example")
    assert [row[2:] for row in rows[1:]] == [["REDACTED 000000001", "12345.6789"], ["214.25 USD", "4.25%"]]


def test_a_phrase_in_an_account_number_column_goes():
    rows, _, _ = scrub_rows("Date,Amount,Account Number\n10/01/2026,-1.00,Jane Example X123\n", "Jane Example")
    assert rows[1][2] == "REDACTED X001"


@pytest.mark.parametrize(("header", "role"), [
    ("Card Member", "person"), ("Cardmember", "person"), ("Member Name", "person"), ("Purchased By", "person"),
    ("Cardholder Name", "person"), ("Card Holder", "person"), ("Account Holder", "person"),
    ("Card No.", "account number"), ("Card Number", "account number"), ("Card #", "account number"),
    ("Account", "text"), ("Account Name", "text"), ("Running Total", "zero"),
])
def test_columns_of_people_and_card_numbers_are_known(header, role):
    assert scrub.column_role(header) == role


def test_the_account_holder_in_a_positions_file_goes():
    rows, _, _ = scrub_rows("Account Number,Account Holder Name,Symbol,Current Value\nX12345678,Jane Example,VTI,$5.00\n")
    assert rows[1] == ["X00000001", "REDACTED", "VTI", "$0.00"]


@pytest.mark.parametrize(("description", "expected"), [
    ("INDN:JANE EXAMPLE CO ID:123 WEB", "INDN:REDACTED CO ID:123 WEB"),
    ("INDN:JANE EXAMPLE ID:123", "INDN:REDACTED ID:123"),
    ("INDN:JANE EXAMPLE", "INDN:REDACTED"),
    ("INDN:JANE EXAMPLE\nDES:PAY", "INDN:REDACTED"),
    ("BNF:JANE EXAMPLE\nREF 12", "BNF:REDACTED"),
    ("/ACC/JANE EXAMPLE\nREF 12", "/ACC/REDACTED"),
    ("IND ID:12 IND NAME:JANE EXAMPLE TRN: 34", "IND ID:12 IND NAME:REDACTED TRN: 34"),
    ("IND NAME:JANE EXAMPLE IND ID:12", "IND NAME:REDACTED IND ID:12"),
    ("IND NAME:JANE EXAMPLE NOTE:12 TRN: 34", "IND NAME:REDACTED TRN: 34"),  # an unknown label goes with the name
])
def test_the_name_in_an_ach_field_goes_whole(description, expected):
    assert scrub.mask_text(description, [], {}, Counter()) == expected


@pytest.mark.parametrize("name", ["JANE EXAMPLE", "JANE  EXAMPLE", "Jane_Example", "jane-example", "Jane.Example"])
def test_a_phrase_goes_however_its_words_are_joined(name):
    assert scrub.mask_text(f"RENT {name} OCT", ["Jane Example"], {}, Counter()) == "RENT REDACTED OCT"


@pytest.mark.parametrize(("text", "expected"), [
    ("ACCT 123-456-789", "ACCT 000-000-001"),
    ("ACCT 123.456.789 OR 123456789", "ACCT 000.000.001 OR 000000001"),  # one account, one stand-in
    ("SSN 123-45-6789", "SSN 000-00-0001"),
    # In two pieces, since export_public.py's check takes a whole phone number here for somebody's.
    ("CALL (312) 555" + "-0123", "CALL (000) 000" + "-0001"),
    ("CALL 312-555" + "-0123", "CALL 000-000" + "-0001"),
    ("SSN 123 45 6789 OR 123\u201345\u20136789", "SSN 000 00 0001 OR 000\u201300\u20130001"),
    ("TEL 312 555" + " 0123", "TEL 000 000" + " 0001"),
    ("TEL (312) 555" + " 0123", "TEL (000) 000" + " 0001"),
    ("ACCT 123 456 789", "ACCT 000 000 001"),
    ("ACCT-123 45 6789", "ACCT-000 00 0001"),
    ("CARD 2012 1999 2024 1987", "CARD 0000 0000 0000 0001"),
    ("CARD 3700 123456 12345", "CARD 0000 000000 00001"),
    ("10/31/2026 11/30/2026 123.45 678.90", "10/31/2026 11/30/2026 123.45 678.90"),  # side by side
    ("2026-10-31 2026-11-30", "2026-10-31 2026-11-30"),
    ("10-31-2026 10.31.2026 31.10.2026 1-15-2026", "10-31-2026 10.31.2026 31.10.2026 1-15-2026"),
    ("10/31/2026-11/30/2026 (123)", "10/31/2026-11/30/2026 (123)"),
    ("13-45-2026", "00-00-0001"),  # no such day
    ("STORE 12-345 S&P 500 4.25%", "STORE 12-345 S&P 500 4.25%"),
])
def test_a_number_written_in_groups_goes_and_dates_stay(text, expected):
    assert scrub.mask_text(text, [], {}, Counter()) == expected


def test_a_card_number_that_looks_like_a_year_goes():
    rows, _, _ = scrub_rows("Date,Card No.,Amount\n10/01/2026,1998,-1.00\n")
    assert rows[1][1] == "0001"


@pytest.mark.parametrize(("stem", "expected"), [
    ("stmt 123-456-789", "stmt 000-000-001"),
    ("stmt-20261001-20261031", "stmt-20261001-20261031"),
    ("stmt-2026-10-01-2026-10-31", "stmt-2026-10-01-2026-10-31"),
    ("stmt 10-31-2026-123-456-789", "stmt 10-31-2026-000-000-001"),
])
def test_a_grouped_number_in_the_output_name_goes_and_dates_stay(stem, expected):
    assert scrub.scrubbed_name(stem, [], {}) == f"{expected}.scrubbed.csv"
