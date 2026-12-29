"""Tests for teaching the tracker a new file: reading it, guessing its columns, previewing it,
adding an account, and saving a layout, an OFX match, what a Fidelity file's accounts are or the
account a Bank of America or Amex file goes to, then the page's forms. All made up."""

import re
import shutil
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

import actions
import config
import db
import formats
import load
import queries

CARD = """Transaction Date,Post Date,Description,Category,Type,Amount,Memo
10/14/2026,10/15/2026,CORNER CAFE,Food & Drink,Sale,-12.50,
10/20/2026,10/20/2026,Payment Thank You-Mobile,,Payment,250.00,
10/21/2026,10/22/2026,BOOK NOOK,Shopping,Sale,-30.00,
"""
UNION = """Credit Union Export
Generated 11/01/2026

Date,Description,Withdrawal,Deposit,Balance
2026-10-02,GROCERY TOWN,45.10,,1000.00
2026-10-03,ACME PAYROLL,,1500.00,2454.90
"""
OFX = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><ACCTID>0000004321</BANKACCTFROM>
<BANKTRANLIST><STMTTRN><DTPOSTED>20261005<TRNAMT>-42.10<NAME>GROCERY TOWN</STMTTRN></BANKTRANLIST>
</STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""
ONE_COLUMN = {"name": "Chase card", "date": "transaction date", "mode": "amount", "amount": "amount",
              "spending_is": "negative", "description": ["description"]}


@pytest.fixture(autouse=True)
def data_folder(tmp_path, monkeypatch):
    """The test accounts copied into conftest's empty data folder as accounts.toml."""
    shutil.copyfile(Path(__file__).resolve().parent / "accounts.toml", tmp_path / "accounts.toml")
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8", newline="")  # as downloaded: Windows mustn't add \r to a \r\n
    return path


def stored() -> list[tuple]:
    with closing(db.connect()) as connection:
        return connection.execute("SELECT account, date, amount, description FROM transactions ORDER BY date").fetchall()


def test_an_unknown_csv_is_read_with_first_guesses(tmp_path):
    info = actions.read_unknown(write(tmp_path, "card.csv", CARD))
    assert info["header"][0] == "Transaction Date" and len(info["rows"]) == 3
    assert info["suggest"] == {"date": "transaction date", "mode": "amount", "amount": "amount", "debit": None,
                               "credit": None, "spending_is": "negative", "description": ["description"]}


def test_lines_above_the_header_are_passed_over_and_split_columns_guessed(tmp_path):
    info = actions.read_unknown(write(tmp_path, "union.csv", UNION))
    assert info["header"] == ["Date", "Description", "Withdrawal", "Deposit", "Balance"]
    guess = info["suggest"]
    assert (guess["mode"], guess["debit"], guess["credit"]) == ("debit and credit", "withdrawal", "deposit")


def test_spending_shown_positive_is_guessed():
    flipped = CARD.replace("-12.50", "12.50").replace("250.00", "-250.00").replace("-30.00", "30.00")
    rows = [line.split(",") for line in flipped.splitlines()]
    assert formats.suggest(rows[0], rows[1:], actions.is_date, actions.cell_amount)["spending_is"] == "positive"


@pytest.mark.parametrize(("text", "guess"), [
    # Names that mislead: a type and an account's name before the columns that hold the date and the merchant.
    ("Transaction Type,Account Name,Card,Posted,Merchant Name,Balance,Transaction Amount\n"
     "PURCHASE,MY CARD,1234,15/10/2026,CORNER CAFE,100.00,-12.50\nPURCHASE,MY CARD,1234,16/10/2026,BOOK NOOK,70.00,-30.00\n",
     {"date": "posted", "amount": "transaction amount", "description": ["merchant name"]}),
    # Names that say nothing: only the cells tell.
    ("When,Ref,Kind,Text,Left,Value\n2026-10-02,1001,CARD,GROCERY TOWN STORE 12,,-45.10\n"
     "2026-10-03,1002,CARD,ACME PAYROLL,,1500.00\n2026-10-04,1003,FEE,,,-1.00\n",
     {"date": "when", "amount": "value", "description": ["text"]}),
    # A "credit" column that holds words is no amount.
    ("Date,Credit or Debit,Payee,Memo,Sum\n2026-10-02,Debit,GROCERY TOWN,,-45.10\n2026-10-03,Credit,ACME PAYROLL,,1500.00\n",
     {"date": "date", "credit": None, "amount": "sum", "description": ["payee"]}),
    # A balance is no amount, whatever else its name says.
    ("Date,Description,Value,Balance Amount\n2026-10-02,GROCERY TOWN,-45.10,954.90\n2026-10-03,ACME PAYROLL,1500.00,2454.90\n",
     {"date": "date", "amount": "value", "description": ["description"]}),
])
def test_the_first_guesses_go_by_what_the_cells_hold(tmp_path, text, guess):
    suggested = actions.read_unknown(write(tmp_path, "new.csv", text))["suggest"]
    assert {key: suggested[key] for key in guess} == guess


def test_the_preview_shows_what_would_be_stored(tmp_path):
    path = write(tmp_path, "card.csv", CARD)
    header = actions.read_unknown(path)["header"]
    preview = actions.preview_layout(path, ONE_COLUMN, header)
    assert [(row["date"], row["amount"]) for row in preview] == [("2026-10-14", -12.5), ("2026-10-20", 250.0),
                                                                  ("2026-10-21", -30.0)]
    flipped = actions.preview_layout(path, {**ONE_COLUMN, "spending_is": "positive"}, header)
    assert flipped[0]["amount"] == 12.5


def test_a_new_card_is_added_with_the_pair_that_pays_it():
    key = actions.add_account("Chase Freedom", "credit", "Chase", paid_from="bofa_checking", payment_hint="chase credit crd")
    assert key == "chase_freedom"
    assert config.ACCOUNTS[key] == {"institution": "chase", "kind": "credit", "cap_key": None, "name": "Chase Freedom"}
    assert {"accounts": ("bofa_checking", "chase_freedom"), "hints": {"bofa_checking": "CHASE CREDIT CRD"}} in config.TRANSFER_PAIRS
    assert actions.add_account("Chase Freedom", "credit", "chase") == "chase_freedom_2"  # a name taken twice
    assert [actions.account_key(name) for name in ("New", "Total")] == ["new_2", "total_2"]  # the page's own choices


def test_a_first_account_starts_fresh_without_the_examples(tmp_path, monkeypatch):
    (tmp_path / "accounts.toml").unlink()
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", config.ACCOUNTS_EXAMPLE)
    actions.add_account("Credit Union", "cash", "union")
    assert (tmp_path / "accounts.toml").exists()
    assert list(config.ACCOUNTS) == ["credit_union"]  # none of the example's Fidelity, BofA or Amex accounts
    assert config.CONTRIBUTIONS_PER_YEAR == {"401k": 26, "hsa": 26, "roth": 12}
    assert config.ACCOUNTS_SOURCE == tmp_path / "accounts.toml"


def test_teaching_a_csv_saves_its_layout_and_imports_it(tmp_path):
    path = write(tmp_path, "card.csv", CARD)
    header = actions.read_unknown(path)["header"]
    key = actions.add_account("Chase card", "credit", "chase")
    [result] = actions.teach_csv(path, ONE_COLUMN, header, key)
    assert result["rows_new"] == 3 and result["institution"] == "Chase card"
    assert stored()[0] == ("chase_card", "2026-10-14", -12.5, "CORNER CAFE")
    again = write(tmp_path, "card2.csv", CARD.replace("CORNER CAFE", "CORNER CAFE TOO"))
    assert actions.import_files([again])[0]["institution"] == "Chase card"  # the layout is remembered


def test_teaching_debit_and_credit_columns(tmp_path):
    path = write(tmp_path, "union.csv", UNION)
    header = actions.read_unknown(path)["header"]
    fields = {"name": "Credit union", "date": "date", "mode": "debit and credit", "debit": "withdrawal",
              "credit": "deposit", "description": ["description"]}
    actions.teach_csv(path, fields, header, "bofa_checking")
    assert [row[2] for row in stored()] == [-45.1, 1500.0]


def test_teaching_an_ofx_account(tmp_path):
    [result] = actions.teach_ofx(write(tmp_path, "statement.qfx", OFX), "4321", "bofa_checking")
    assert result["rows_new"] == 1
    assert 'account_ends = "4321"' in config.FORMATS_PATH.read_text(encoding="utf-8")


def test_a_bad_layout_changes_nothing(tmp_path):
    path = write(tmp_path, "card.csv", CARD)
    header = actions.read_unknown(path)["header"]
    with pytest.raises(formats.FormatsError):
        actions.teach_csv(path, {**ONE_COLUMN, "description": []}, header, "bofa_checking")
    assert not config.FORMATS_PATH.exists() and not list(tmp_path.glob("*.new"))


def test_a_file_name_gives_its_words_without_digits():
    assert actions.plain_name("20270201-093000_Chase1234_Activity20261101.CSV") == ["Chase", "Activity"]
    assert actions.plain_name("20270201-093000_2_export.csv") == ["export"]


def test_the_page_teaches_a_file_it_does_not_know(tmp_path):
    from streamlit.testing.v1 import AppTest

    path = write(tmp_path, "20261101-090000_Chase1234_Activity.csv", CARD)
    [unknown] = actions.import_files([path])
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = [unknown]
    page.run()
    assert not page.exception
    assert page.subheader[0].value == "Teach this file"
    page.text_input(key=f"csv_{unknown['file']}_name").set_value("Chase Freedom").run()
    assert page.dataframe[1].value["amount"].tolist() == [-12.5, 250.0, -30.0]  # the preview
    page.button(key=f"csv_{unknown['file']}_save").click().run()
    assert not page.exception
    assert "chase_freedom" in config.ACCOUNTS
    assert len(stored()) == 3
    assert not [heading for heading in page.subheader if heading.value.startswith("Teach")]


def open_page(results: list[dict]):
    """The page as it is just after an import with these results."""
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = results
    page.run()
    assert not page.exception
    return page


@pytest.mark.parametrize(("kind", "chosen", "cap"), [("retirement", "roth", "roth"), ("hsa", None, "hsa")])
def test_a_retirement_account_or_hsa_at_another_bank_gets_its_limit(tmp_path, kind, chosen, cap):
    deposit = CARD.replace("CORNER CAFE", "PAYROLL CONTRIBUTION").replace("-12.50", "12.50")
    [unknown] = actions.import_files([write(tmp_path, "export.csv", deposit)])
    page = open_page([unknown])
    page.text_input(key="csv_export.csv_name").set_value("My savings")
    page.text_input(key="csv_export.csv_institution").set_value("vanguard")
    page.radio(key="csv_export.csv_kind").set_value(kind).run()
    if chosen:
        page.radio(key="csv_export.csv_cap").set_value(chosen).run()
    page.button(key="csv_export.csv_save").click().run()
    assert not page.exception
    assert config.ACCOUNTS["my_savings"]["cap_key"] == cap
    assert categories(12.5) == [("my_savings", "retirement")]


def test_an_ira_added_with_its_balance_gets_its_limit():
    page = open_page([])
    page.selectbox(key="balance_account").set_value("new").run()
    page.text_input(key="balance_name").set_value("Vanguard Roth IRA")
    page.text_input(key="balance_institution").set_value("vanguard")
    page.radio(key="balance_kind").set_value("retirement").run()
    assert page.radio(key="balance_cap").value == "roth"  # guessed from the name
    page.number_input(key="balance_amount").set_value(5_000.0)
    page.button(key="balance_save").click().run()
    assert not page.exception
    assert config.ACCOUNTS["vanguard_roth_ira"]["cap_key"] == "roth"


@pytest.fixture
def two_cards(tmp_path) -> list[str]:
    """Two cards at one bank: the first with its layout taught, the second only added. The bank's
    checking account has a layout of its own."""
    cards = [actions.add_account(name, "credit", "chase") for name in ("Card one", "Card two")]
    path = write(tmp_path, "one.csv", CARD)
    actions.teach_csv(path, ONE_COLUMN, actions.read_unknown(path)["header"], cards[0])
    checking = write(tmp_path, "checking.csv", UNION)
    fields = {"name": "Chase checking", "date": "date", "mode": "debit and credit", "debit": "withdrawal",
              "credit": "deposit", "description": ["description"]}
    actions.teach_csv(checking, fields, actions.read_unknown(checking)["header"],
                      actions.add_account("Checking", "cash", "chase"))
    return cards


def test_a_file_that_fits_two_accounts_waits_until_the_page_is_told_which(two_cards, tmp_path):
    before = stored()
    [asked] = actions.import_files([write(tmp_path, "two.csv", CARD)])
    assert (asked["unknown"], asked["accounts"]) == ("account", two_cards)  # not checking, which has a layout of its own
    assert stored() == before
    page = open_page([asked])
    assert page.subheader[0].value == "Which account is this file for?"
    assert page.selectbox(key="which_two.csv_account").options == ["Card one", "Card two", "A new account…"]
    assert page.button(key="which_two.csv_save").disabled  # until one is chosen
    page.selectbox(key="which_two.csv_account").set_value("card_two").run()
    page.button(key="which_two.csv_save").click().run()
    assert not page.exception
    assert not [result for result in page.session_state["import_results"] if result.get("unknown")]
    assert categories(12.5) == [("card_one", "uncategorized"), ("card_two", "uncategorized")]  # equal purchases, both kept
    again, checking = actions.import_files([tmp_path / "two.csv", write(tmp_path, "checking2.csv", UNION)])
    assert again["unknown"] == "account"  # the file never says, so each one asks
    assert checking["rows_duplicate"] == 2  # card two has a layout now, so only checking fits this one


def test_a_file_that_could_be_amex_or_a_taught_bank_asks_and_keeps_each_ones_signs(tmp_path):
    header, text = ["Date", "Description", "Amount"], "Date,Description,Amount\n10/04/2026,COFFEE,5.00\n"
    for name in ("Amex", "Union card"):
        actions.add_account(name, "credit", name.split()[0].lower())
    fields = {**ONE_COLUMN, "name": "Union card", "date": "date"}
    actions.add_layout(actions.layout_from(fields, header, "union_card"))
    path = write(tmp_path, "export.csv", text)
    [asked] = actions.import_files([path])
    assert (asked["unknown"], asked["accounts"]) == ("account", ["amex", "union_card"])
    for account in asked["accounts"]:
        actions.import_files([path], account)
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT account, amount FROM transactions ORDER BY account").fetchall() == [
            ("amex", -5.0), ("union_card", 5.0)]
    assert len(formats.read_formats()["csv"]) == 1  # Amex needs no layout of its own


PLAIN = "Date,Description,Amount\n10/04/2026,COFFEE,5.00\n10/16/2026,BOOK NOOK,30.00\n10/20/2026,PAYMENT,-35.00\n"


@pytest.fixture
def union_with_amexs_columns(first_run, tmp_path) -> dict:
    """A card at a credit union, its layout taught, whose files have Amex's three columns with spending
    negative. Amex isn't among the accounts. The result of importing an Amex-shaped file then."""
    path = write(tmp_path, "union.csv", "Date,Description,Amount\n10/02/2026,GROCERY TOWN,-45.10\n")
    fields = {**ONE_COLUMN, "name": "Union card", "date": "date"}
    actions.teach_csv(path, fields, ["Date", "Description", "Amount"], actions.add_account("Union card", "credit", "union"))
    [asked] = actions.import_files([write(tmp_path, "export.csv", PLAIN)])
    return asked


def amounts(account: str) -> list[float]:
    return [row[2] for row in stored() if row[0] == account]


def test_an_amex_shaped_file_asks_and_can_add_amex(union_with_amexs_columns, tmp_path):
    asked = union_with_amexs_columns
    assert (asked["unknown"], asked["accounts"]) == ("account", ["union_card", "amex"]) and len(stored()) == 1
    page = open_page([asked])
    assert page.selectbox(key="which_export.csv_account").options == ["Union card", "Amex, not among your accounts yet",
                                                                     "A new account…"]
    page.selectbox(key="which_export.csv_account").set_value("amex").run()
    page.text_input(key="which_export.csv_amex_name").set_value("Blue Cash").run()
    page.button(key="which_export.csv_save").click().run()
    assert not page.exception
    assert config.ACCOUNTS["amex"]["name"] == "Blue Cash"
    assert amounts("amex") == [-5.0, -30.0, 35.0] and amounts("union_card") == [-45.1]
    assert len(formats.read_formats()["csv"]) == 1
    [again] = actions.import_files([tmp_path / "export.csv"])
    assert again["accounts"] == ["union_card", "amex"]


def test_a_new_account_in_the_question_gets_the_sign_the_form_shows(union_with_amexs_columns, tmp_path):
    page = open_page([union_with_amexs_columns])
    page.selectbox(key="which_export.csv_account").set_value("new").run()
    assert page.radio(key="which_export.csv_spending").value == "positive"  # as this file shows it, not the union's
    assert page.dataframe[1].value["amount"].tolist() == [-5.0, -30.0, 35.0]
    assert page.button(key="which_export.csv_save").disabled  # until it has a name
    page.radio(key="which_export.csv_spending").set_value("negative").run()
    assert page.dataframe[1].value["amount"].tolist() == [5.0, 30.0, -35.0]
    page.radio(key="which_export.csv_spending").set_value("positive").run()
    page.text_input(key="which_export.csv_name").set_value("Other card")
    page.text_input(key="which_export.csv_institution").set_value("other").run()
    page.button(key="which_export.csv_save").click().run()
    assert not page.exception
    assert amounts("other_card") == [-5.0, -30.0, 35.0]
    assert [(layout["name"], layout["account"], layout["spending_is"]) for layout in formats.read_formats()["csv"]] == [
        ("Union card", "union_card", "negative"), ("Other card", "other_card", "positive")]


def test_a_new_account_keeps_the_known_sign_of_a_column_its_file_leaves_empty(tmp_path):
    header = ["Date", "Description", "Debit", "Credit"]
    fields = {"name": "Union", "date": "date", "mode": "debit and credit", "debit": "debit", "credit": "credit",
              "description": ["description"]}
    text = "Date,Description,Debit,Credit\n2026-10-02,GROCERY TOWN,45.10,\n"
    first = write(tmp_path, "first.csv", text + "2026-10-03,PAYMENT,,-50.00\n")
    actions.teach_csv(first, fields, header, actions.add_account("Card one", "credit", "union"))
    second = write(tmp_path, "second.csv", text)
    taught = actions.taught_fields(second)
    assert actions.learn_layout(second, taught["fields"], taught["header"], "bofa_checking")["written_with_minus"] == ["credit"]


SPLIT = {"name": "Union", "date": "date", "mode": "debit and credit", "debit": "debit", "credit": "credit",
         "description": ["description"]}
SPLIT_HEADER = ["Date", "Description", "Debit", "Credit"]


@pytest.mark.parametrize("taught, unseen, later, stored_as", [
    ("2026-10-31,INTEREST,,1.20\n", ["debit"], "2026-11-05,WITHDRAWAL,-200.00,\n", -200.0),
    ("2026-10-31,INTEREST,0.00,1.20\n", ["debit"], "2026-11-05,WITHDRAWAL,200.00,0.00\n", -200.0),
    ("2026-10-02,GROCERY TOWN,45.10,\n", ["credit"], "2026-11-05,PAYMENT,,-45.10\n", 45.1),
    ("2026-10-02,GROCERY TOWN,45.10,\n2026-10-03,PAYMENT,,-50.00\n", [], "2026-11-05,REVERSAL,,7.00\n", -7.0)])
def test_a_column_empty_when_taught_is_read_by_its_heading(tmp_path, taught, unseen, later, stored_as):
    header = "Date,Description,Debit,Credit\n"
    account = actions.add_account("Union savings", "cash", "union")
    actions.teach_csv(write(tmp_path, "first.csv", header + taught), SPLIT, SPLIT_HEADER, account)
    [layout] = formats.read_formats()["csv"]
    assert layout["sign_not_seen"] == unseen
    actions.import_files([write(tmp_path, "later.csv", header + later)])
    assert amounts(account)[-1] == stored_as


def test_a_column_no_file_has_shown_yet_stays_unknown_for_the_next_account(tmp_path):
    text = "Date,Description,Debit,Credit\n2026-10-02,GROCERY TOWN,45.10,\n"
    actions.teach_csv(write(tmp_path, "first.csv", text), SPLIT, SPLIT_HEADER, actions.add_account("Card one", "credit", "union"))
    second = write(tmp_path, "second.csv", text)
    taught = actions.taught_fields(second)
    assert actions.learn_layout(second, taught["fields"], taught["header"], "card_two")["sign_not_seen"] == ["credit"]


def test_an_account_of_yours_without_a_layout_shows_its_sign_before_saving(tmp_path):
    """Its bank's card shows spending as positive; the checking account's own file doesn't."""
    card = write(tmp_path, "card.csv", CARD.replace("-12.50", "12.50"))
    actions.teach_csv(card, {**ONE_COLUMN, "spending_is": "positive"}, actions.read_unknown(card)["header"],
                      actions.add_account("Union card", "credit", "union"))
    actions.add_account("Union checking", "cash", "union")
    [asked] = actions.import_files([write(tmp_path, "export.csv", CARD)])
    page = open_page([asked])
    page.selectbox(key="which_export.csv_account").set_value("union_card").run()
    assert not [radio for radio in page.radio if radio.key == "which_export.csv_spending"]  # its layout is known
    page.selectbox(key="which_export.csv_account").set_value("union_checking").run()
    assert page.radio(key="which_export.csv_spending").value == "negative"
    assert -12.5 in page.dataframe[1].value["amount"].tolist()
    page.button(key="which_export.csv_save").click().run()
    assert not page.exception
    assert -12.5 in amounts("union_checking")
    assert [(layout["name"], layout["account"], layout["spending_is"]) for layout in formats.read_formats()["csv"]][1] == (
        "Union checking", "union_checking", "negative")


def test_a_second_card_is_asked_about_when_the_bank_changes_its_columns(two_cards, tmp_path):
    two = write(tmp_path, "two.csv", CARD)
    actions.teach_csv(two, ONE_COLUMN, actions.read_unknown(two)["header"], two_cards[1])
    header, *rows = CARD.splitlines()
    changed = "\n".join([header + ",Note", *(row + "," for row in rows)]) + "\n"
    new = write(tmp_path, "new.csv", changed)
    actions.teach_csv(new, ONE_COLUMN, actions.read_unknown(new)["header"], two_cards[0])
    [asked] = actions.import_files([write(tmp_path, "newer.csv", changed)])
    assert (asked["unknown"], asked["accounts"]) == ("account", two_cards)  # and not checking, whose columns differ


def test_a_sibling_account_known_by_its_ofx_files_does_not_make_the_card_ask(tmp_path):
    card = write(tmp_path, "card.csv", CARD)
    actions.teach_csv(card, ONE_COLUMN, actions.read_unknown(card)["header"], actions.add_account("Card", "credit", "chase"))
    checking = actions.add_account("Checking", "cash", "chase")
    assert actions.accounts_it_fits(card) == ["card", checking]
    actions.add_to_formats(f'[[ofx]]\naccount_ends = "1234"\naccount = "{checking}"\n')
    assert actions.accounts_it_fits(card) == ["card"]


def test_the_command_line_refuses_a_file_that_fits_two_accounts(two_cards, tmp_path, capsys):
    before = stored()
    assert load.main([str(write(tmp_path, "two.csv", CARD))]) == 1
    assert "more than one account could have this file" in capsys.readouterr().err and stored() == before


def test_the_form_asks_which_comes_first_when_the_dates_do_not_tell(tmp_path):
    text = "When,Payee,Amount\n10/10/2026,CORNER CAFE,-5.00\n05/10/2026,BOOK NOOK,-30.00\n"
    [unknown] = actions.import_files([write(tmp_path, "export.csv", text)])
    page = open_page([unknown])
    question = page.radio(key="csv_export.csv_day_first")
    assert any("doesn't show whether the month or the day comes first" in text.value and "05/10/2026" in text.value
               for text in page.markdown)
    assert question.options == ["month first: May 10", "day first: October 5"] and question.value is False
    assert page.dataframe[1].value["date"].tolist() == ["2026-10-10", "2026-05-10"]
    question.set_value(True).run()
    assert page.dataframe[1].value["date"].tolist() == ["2026-10-10", "2026-10-05"]
    page.text_input(key="csv_export.csv_name").set_value("Travel card").run()
    page.button(key="csv_export.csv_save").click().run()
    assert not page.exception
    assert [row[1] for row in stored()] == ["2026-10-05", "2026-10-10"]
    assert formats.read_formats()["csv"][0]["day_first"] is True


@pytest.mark.parametrize(("dates", "asks"), [
    (("05/10/2026", "25/10/2026"), False), (("05/10/2026", "10/25/2026"), False), (("2026-10-05", "2026-10-06"), False),
    (("25/10/2026", "10/25/2026"), True),  # one of each kind
])
def test_the_form_asks_only_when_the_dates_do_not_tell(tmp_path, dates, asks):
    text = "When,Payee,Amount\n" + "".join(f"{day},CORNER CAFE,-5.00\n" for day in dates)
    question = actions.day_question(write(tmp_path, "export.csv", text), ["When", "Payee", "Amount"], "when")
    assert (question is not None) is asks


def test_a_layout_taught_for_a_second_account_imports_the_file_there(tmp_path):
    """Both cards' first files in one upload: each is taught, and goes to the card it was taught for."""
    for name in ("Card one", "Card two"):
        key = actions.add_account(name, "credit", "chase")
        path = write(tmp_path, f"{key}.csv", CARD)
        [result] = actions.teach_csv(path, ONE_COLUMN, actions.read_unknown(path)["header"], key)
        assert result["rows_new"] == 3
    assert [account for account, _ in categories(12.5)] == ["card_one", "card_two"]


def test_an_ofx_file_that_cant_be_taught_adds_no_account(tmp_path):
    [unknown] = actions.import_files([write(tmp_path, "statement.qfx", OFX)])
    page = open_page([unknown])
    before = list(config.ACCOUNTS)
    page.text_input(key="ofx_statement.qfx_name").set_value("Savings").run()
    config.FORMATS_PATH.write_text("[[ofx]\n", encoding="utf-8")  # broken by hand since the import
    for _ in range(2):
        page.button(key="ofx_statement.qfx_save").click().run()
    assert not page.exception and page.main.error
    assert list(config.ACCOUNTS) == before


def test_an_ofx_file_whose_digits_another_account_has_adds_no_account(tmp_path):
    first = write(tmp_path, "first.qfx", OFX)
    actions.teach_ofx(first, "4321", actions.add_account("First", "cash", "union"))
    before = list(config.ACCOUNTS)
    path = write(tmp_path, "second.qfx", OFX.replace("0000004321", "0000994321"))
    page = open_page([{"file": "second.qfx", "path": str(path), "unknown": "ofx", "account_ends": "4321", "labels": []}])
    page.text_input(key="ofx_second.qfx_name").set_value("Second").run()
    for _ in range(2):
        page.button(key="ofx_second.qfx_save").click().run()
        assert not page.exception and "First has account" in page.main.error[0].value
    assert list(config.ACCOUNTS) == before


def test_an_ofx_file_without_an_account_number_offers_no_save(tmp_path):
    [unknown] = actions.import_files([write(tmp_path, "statement.qfx", OFX.replace("0000004321", "12"))])
    page = open_page([unknown])
    assert "can't be taught" in page.main.error[0].value
    assert "ofx_statement.qfx_save" not in [button.key for button in page.button]


def test_re_running_the_rules_keeps_a_file_that_waits_for_an_answer(tmp_path):
    [unknown] = actions.import_files([write(tmp_path, "card.csv", CARD)])
    page = open_page([{"file": "rules.csv", "error": "an old problem"}, unknown])
    [button] = [button for button in page.sidebar.button if button.label == "Re-run rules"]
    button.click().run()
    assert not page.exception
    assert page.session_state["import_results"] == [unknown]
    assert page.subheader[0].value == "Teach this file"


def upload(page, *files: tuple[str, str]):
    """Choose these files (name, text) in the sidebar's uploader and click Import."""
    page.sidebar.file_uploader[0].set_value([(name, text.encode(), "text/csv") for name, text in files]).run()
    [button] = [button for button in page.sidebar.button if button.label == "Import"]
    button.click().run()
    assert not page.exception
    return page


def waiting(page) -> list[str]:
    """The files with a form, as they were named when uploaded."""
    return [re.sub(r"^\d{8}-\d{6}_(\d+_)?", "", result["file"]) for result in page.session_state["import_results"]
            if result.get("unknown")]


def test_a_second_upload_keeps_the_form_of_a_file_that_still_waits():
    page = upload(open_page([]), ("card.csv", CARD))
    [first] = page.session_state["import_results"]
    page.text_input(key=f"csv_{first['file']}_name").set_value("Chase Freedom").run()
    upload(page, ("union.csv", UNION))
    assert waiting(page) == ["card.csv", "union.csv"]
    assert page.subheader[0].value == "Teach these 2 files"
    assert page.text_input(key=f"csv_{first['file']}_name").value == "Chase Freedom"  # what was typed stays
    page.button(key=f"csv_{first['file']}_save").click().run()
    assert not page.exception and len(stored()) == 3
    assert waiting(page) == ["union.csv"]


def test_a_waiting_file_uploaded_again_keeps_its_one_form():
    page = upload(open_page([]), ("card.csv", CARD))
    [first] = page.session_state["import_results"]
    page.text_input(key=f"csv_{first['file']}_name").set_value("Chase Freedom").run()
    upload(page, ("card (1).csv", CARD))
    [result] = page.session_state["import_results"]
    assert result["file"] == first["file"]
    assert page.text_input(key=f"csv_{first['file']}_name").value == "Chase Freedom"


def test_a_waiting_file_that_imports_when_uploaded_again_has_no_form_left(tmp_path):
    page = upload(open_page([]), ("statement.qfx", OFX))
    assert waiting(page) == ["statement.qfx"]
    actions.teach_ofx(write(tmp_path, "other.qfx", OFX), "4321", actions.add_account("Savings", "cash", "union"))
    upload(page, ("statement.qfx", OFX))
    assert waiting(page) == [] and len(page.session_state["import_results"]) == 1


def test_a_file_that_asks_for_its_account_keeps_its_one_form_when_uploaded_again(two_cards):
    page = upload(open_page([]), ("card.csv", CARD))
    [first] = page.session_state["import_results"]
    assert first["unknown"] == "account"
    upload(page, ("card.csv", CARD))
    assert page.session_state["import_results"] == [first]


def test_a_later_positions_file_takes_over_the_form_and_both_days_come_in():
    page = upload(open_page([]), ("Portfolio_Positions_Nov-02-2026.csv", POSITIONS))
    [first] = page.session_state["import_results"]
    page.button(key=f"add_{first['file']}").click().run()
    upload(page, ("Portfolio_Positions_Nov-09-2026.csv", POSITIONS.replace("300.00", "310.00")))
    old, new = page.session_state["import_results"]
    assert (old["path"], "unknown" in old) == (first["path"], False) and new["form_key"] == first["file"]
    assert page.subheader[0].value == "Add a Fidelity account"
    page.button(key=f"fidelity_{first['file']}_save").click().run()
    assert not page.exception and waiting(page) == []
    assert [row for row in balances() if row[0] == "kids_savings"] == [
        ("kids_savings", "2026-11-02", 300.0), ("kids_savings", "2026-11-09", 310.0)]


def test_the_older_positions_file_can_open_a_form_beside_the_one_taken_over():
    page = upload(open_page([]), ("Portfolio_Positions_Nov-02-2026.csv", POSITIONS))
    [first] = page.session_state["import_results"]
    page.button(key=f"add_{first['file']}").click().run()
    upload(page, ("Portfolio_Positions_Nov-09-2026.csv", POSITIONS.replace("300.00", "310.00")))
    page.button(key=f"add_{first['file']}").click().run()
    assert not page.exception and len(waiting(page)) == 2  # two forms never share a key


def test_a_positions_file_uploaded_again_keeps_one_form():
    page = upload(open_page([]), ("Portfolio_Positions_Nov-02-2026.csv", POSITIONS))
    [first] = page.session_state["import_results"]
    page.button(key=f"add_{first['file']}").click().run()
    upload(page, ("Portfolio_Positions_Nov-02-2026.csv", POSITIONS), ("Portfolio_Positions_Nov-02-2026 (1).csv", POSITIONS))
    [result] = page.session_state["import_results"]
    assert result["form_key"] == first["file"]


def test_a_waiting_file_uploaded_twice_at_once_keeps_its_one_form():
    page = upload(open_page([]), ("card.csv", CARD))
    [first] = page.session_state["import_results"]
    upload(page, ("card.csv", CARD), ("card (1).csv", CARD))
    assert page.session_state["import_results"] == [first]


def test_a_second_upload_keeps_the_offer_to_add_skipped_accounts():
    page = upload(open_page([]), ("Portfolio_Positions_Nov-02-2026.csv", POSITIONS))
    [first] = page.session_state["import_results"]
    upload(page, ("card.csv", CARD))
    assert page.session_state["import_results"][0] == first and waiting(page) == ["card.csv"]
    page.button(key=f"add_{first['file']}").click().run()
    assert not page.exception and len(waiting(page)) == 2


def test_leaving_a_file_out_closes_its_form_and_keeps_the_file():
    page = upload(open_page([]), ("card.csv", CARD), ("union.csv", UNION))
    card, union = page.session_state["import_results"]
    before = {path: path.read_bytes() for path in config.EXPORTS_DIR.iterdir()}
    page.button(key=f"leave_out_{card['file']}").click().run()
    assert not page.exception
    assert page.session_state["import_results"] == [union] and page.subheader[0].value == "Teach this file"
    page.button(key=f"leave_out_{union['file']}").click().run()
    assert not page.exception and not [each for each in page.subheader if each.value.startswith("Teach")]
    assert {path: path.read_bytes() for path in config.EXPORTS_DIR.iterdir()} == before and len(before) == 2
    assert stored() == [] and waiting(upload(page, ("card.csv", CARD))) == ["card.csv"]  # uploaded again, it asks again


CHASE_CHECKING = (
    "Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #\r\n"
    'DEBIT,10/15/2026,"CORNER CAFE      CHICAGO IL  10/14",-12.50,DEBIT_CARD,1987.50,,\r\n'
    'CREDIT,10/14/2026,"ACME PAYROLL     PPD ID: 0000000000",1500.00,ACH_CREDIT,2000.00,,\r\n'
)


def test_a_chase_style_checking_export_is_guessed_right(tmp_path):
    """Chase's checking export (as its layout is known, with made-up rows) has a Details column
    ahead of Description, and a trailing comma on every row."""
    path = write(tmp_path, "Chase1234_Activity_20261106.CSV", CHASE_CHECKING)
    info = actions.read_unknown(path)
    assert info["suggest"]["description"] == ["description"] and info["suggest"]["date"] == "posting date"
    preview = actions.preview_layout(path, {"name": "Chase checking", **info["suggest"]}, info["header"])
    assert [(row["amount"], row["description"].split()[0]) for row in preview] == [(-12.5, "CORNER"), (1500.0, "ACME")]


@pytest.fixture
def first_run(tmp_path, monkeypatch):
    """A fresh install: no accounts.toml, so the page runs on the example accounts."""
    (tmp_path / "accounts.toml").unlink()
    example = config.read_accounts(config.ACCOUNTS_EXAMPLE)
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", config.ACCOUNTS_EXAMPLE)
    monkeypatch.setattr(config, "ACCOUNTS", example["accounts"])
    monkeypatch.setattr(config, "TRANSFER_PAIRS", example["transfer_pairs"])


def test_on_a_first_run_none_of_the_example_accounts_are_yours(first_run):
    assert "bofa_checking" in config.ACCOUNTS  # the page runs on the examples...
    assert actions.your_accounts() == {}  # ...but none of them are offered as yours


def test_a_card_cannot_be_paid_from_an_account_that_is_not_yours(first_run, tmp_path):
    with pytest.raises(config.AccountsError, match="isn't one of your accounts"):
        actions.add_account("Rewards Card", "credit", "chase", paid_from="bofa_checking")
    assert not (tmp_path / "accounts.toml").exists()


def test_errors_name_the_real_file_not_the_trial(tmp_path):
    def check(path):
        raise config.AccountsError(f"{path.name}, transfer 1: something's wrong")
    with pytest.raises(config.AccountsError) as caught:
        actions.replace_checked(tmp_path / "accounts.toml", "text", check)
    assert str(caught.value) == "accounts.toml, transfer 1: something's wrong"


def test_the_page_teaches_a_first_card_with_nothing_set_up(first_run, tmp_path):
    from streamlit.testing.v1 import AppTest

    path = write(tmp_path, "20261106-145847_Chase0000_Activity20261106.CSV", CARD)
    [unknown] = actions.import_files([path])
    prefix = f"csv_{unknown['file']}"
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = [unknown]
    page.run()
    assert not page.exception
    assert page.selectbox(key=f"{prefix}_account").options == ["A new account…"]  # no example accounts
    page.text_input(key=f"{prefix}_name").set_value("Rewards Card").run()
    assert page.selectbox(key=f"{prefix}_payer").options == ["None of these"]  # nothing of yours pays it yet
    page.button(key=f"{prefix}_save").click().run()
    assert not page.exception and not page.error
    assert list(config.ACCOUNTS) == ["rewards_card"]
    assert len(stored()) == 3


def test_a_page_running_code_from_before_an_update_asks_for_a_restart(tmp_path, monkeypatch):
    """After an update, dashboard.py is read fresh but the other modules in memory are the old
    ones: here, an actions module without your_accounts, as v1.3's was."""
    from streamlit.testing.v1 import AppTest

    [unknown] = actions.import_files([write(tmp_path, "card.csv", CARD)])
    monkeypatch.delattr(actions, "your_accounts")
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = [unknown]
    page.run()
    assert not page.exception
    assert any("needs a restart" in warning.value for warning in page.warning)
    assert page.button(key="restart_stale").label == "Restart"


# ---------------------------------------------------------------- Fidelity accounts that aren't yours yet

FIDELITY_HEADER = ("Run Date,Account,Account Number,Action,Symbol,Description,Type,Quantity,Price ($),Commission ($),"
                   "Fees ($),Accrued Interest ($),Amount ($),Cash Balance ($),Settlement Date")
FIDELITY_HISTORY = "\r\n".join([
    "",
    FIDELITY_HEADER,
    " 10/15/2026,ROTH IRA,X00000001,CONTRIBUTION CURRENT YEAR (Cash), ,No Description,Cash,0.000,,,,,625,0.00,",
    " 10/15/2026,Cash Management (Individual),Z00000003,TRANSFERRED TO VS X00000001-1 (Cash), ,No Description,Cash,"
    "0.000,,,,,-625,0.00,",
    " 10/20/2026,Individual - TOD,Z00000002,DIVIDEND RECEIVED (Cash),VTI,VANGUARD TOTAL STOCK MARKET ETF,Cash,"
    "0.000,,,,,12.5,0.00,",
    " 10/22/2026,Health Savings Account,X00000004,CONTRIBUTION EMPLOYER (Cash), ,No Description,Cash,0.000,,,,,50,0.00,",
    " 10/24/2026,WIDGETCO 401(K) PLAN,00004,CONTRIBUTION (Cash), ,No Description,Cash,0.000,,,,,400,0.00,",
    "",
    '"The data and information in this spreadsheet is provided to you solely for your use."',
    "",
])
FIDELITY_LABELS = ["ROTH IRA", "Cash Management (Individual)", "Individual - TOD", "Health Savings Account",
                   "WIDGETCO 401(K) PLAN"]


def as_guessed(labels: list[str]) -> dict[str, dict]:
    """A new account for each label, named as the file names it and of the kind the form first shows."""
    return {label: {"name": label, **actions.fidelity_guess(label)} for label in labels}


@pytest.mark.parametrize(("label", "kind", "cap"), [
    ("ROTH IRA", "retirement", "roth"),
    ("ROTH 401(K)", "retirement", "401k"),  # Roth deferrals count toward the 401(k) limit
    ("Hospital 403(b)", "retirement", "401k"),
    ("Rollover IRA", "retirement", None),
    ("Health Savings Account", "hsa", "hsa"),
    ("Cash Management (Individual)", "cash", None),
    ("Individual - TOD", "brokerage", None),
])
def test_the_form_first_guesses_what_a_fidelity_account_is_from_its_name(label, kind, cap):
    assert actions.fidelity_guess(label) == {"kind": kind, "cap": cap}


@pytest.fixture
def started_by_the_page(first_run):
    """A setup after teaching the page a card first: an accounts.toml the page started, holding that
    card and none of the example's Fidelity accounts."""
    actions.add_account("Rewards Card", "credit", "chase")


def test_a_page_started_setup_learns_its_fidelity_accounts(started_by_the_page, tmp_path):
    path = write(tmp_path, "Accounts_History.csv", FIDELITY_HISTORY)
    [unknown] = actions.import_files([path])
    assert unknown["unknown"] == "fidelity" and unknown["labels"] == FIDELITY_LABELS and unknown["matched"] == []
    assert stored() == []
    [result] = actions.teach_fidelity(path, as_guessed(FIDELITY_LABELS))
    assert result["rows_new"] == 5
    assert {key: (spec["kind"], spec["cap_key"], spec.get("fidelity_names")) for key, spec in config.ACCOUNTS.items()} == {
        "rewards_card": ("credit", None, None),
        "roth_ira": ("retirement", "roth", ["ROTH IRA"]),
        "cash_management_individual": ("cash", None, ["CASH MANAGEMENT (INDIVIDUAL)"]),
        "individual_tod": ("brokerage", None, ["INDIVIDUAL - TOD"]),
        "health_savings_account": ("hsa", "hsa", ["HEALTH SAVINGS ACCOUNT"]),
        "widgetco_401_k_plan": ("retirement", "401k", ["WIDGETCO 401(K) PLAN"]),
    }
    # Paired as the example pairs them: cash, brokerage and the Roth, not the 401(k) or the HSA.
    assert sorted(sorted(pair["accounts"]) for pair in config.TRANSFER_PAIRS) == [
        ["cash_management_individual", "individual_tod"], ["cash_management_individual", "roth_ira"],
        ["individual_tod", "roth_ira"]]
    with closing(db.connect()) as connection:
        categories = dict(connection.execute("SELECT account, category FROM transactions WHERE date = '2026-10-15'"))
    assert categories == {"roth_ira": "retirement", "cash_management_individual": "transfer"}  # not spending
    again = write(tmp_path, "Accounts_History (1).csv", FIDELITY_HISTORY)
    assert actions.import_files([again])[0]["rows_duplicate"] == 5  # the next download just imports
    text = (tmp_path / "accounts.toml").read_text(encoding="utf-8")
    assert '\n\n[[account]]\nkey = "individual_tod"\nname = "Individual - TOD"\ninstitution = "fidelity"\n' in text
    assert "Z00000002" not in text  # never an account number


BOFA = ("Date,Description,Amount,Running Bal.\n"
        "10/16/2026,FID BKG SVC LLC MONEYLINE,-500.00,1500.00\n"
        "10/17/2026,CORNER CAFE,-12.50,1487.50\n")
ROLLOVER = " 10/16/2026,Rollover IRA,X00000009,DIVIDEND RECEIVED (Cash), ,No Description,Cash,0.000,,,,,3,0.00,"
TO_BROKERAGE = (" 10/16/2026,Individual - TOD,Z00000002,TRANSFERRED FROM BANK (Cash), ,No Description,Cash,0.000,,,,,"
                "500,0.00,")


def with_rows(*rows: str) -> str:
    """FIDELITY_HISTORY with more data rows after its own."""
    lines = FIDELITY_HISTORY.split("\r\n")
    return "\r\n".join([*lines[:7], *rows, *lines[7:]])


def test_a_fresh_install_imports_fidelity_on_the_example_accounts_as_before(first_run, tmp_path):
    [result] = actions.import_files([write(tmp_path, "Accounts_History.csv", FIDELITY_HISTORY)])
    assert result["rows_new"] == 5 and not (tmp_path / "accounts.toml").exists()
    assert {row[0] for row in stored()} == {"fidelity_roth", "fidelity_cash", "fidelity_brokerage", "fidelity_hsa",
                                            "fidelity_401k"}


def test_starting_accounts_toml_keeps_the_example_accounts_rows_were_filed_under(first_run, tmp_path):
    """A fresh install imports Bank of America (always filed under bofa_checking), then a Fidelity
    file with an account the example doesn't know. Teaching it starts accounts.toml, which keeps
    bofa_checking and the Fidelity accounts the file's other rows matched, with the example's pairs
    between them, so the move from the bank to the brokerage is still a transfer."""
    actions.import_files([write(tmp_path, "stmt.csv", BOFA)])
    path = write(tmp_path, "Accounts_History.csv", with_rows(ROLLOVER, TO_BROKERAGE))
    [unknown] = actions.import_files([path])
    assert unknown["labels"] == ["Rollover IRA"]
    assert unknown["matched"] == ["fidelity_401k", "fidelity_brokerage", "fidelity_cash", "fidelity_hsa", "fidelity_roth"]
    [result] = actions.teach_fidelity(path, as_guessed(["Rollover IRA"]), unknown["matched"])
    assert result["rows_new"] == 7
    assert list(config.ACCOUNTS) == ["fidelity_cash", "fidelity_brokerage", "fidelity_401k", "fidelity_roth",
                                     "fidelity_hsa", "bofa_checking", "rollover_ira"]  # not amex: nothing filed there
    assert config.ACCOUNTS["rollover_ira"] == {"institution": "fidelity", "kind": "retirement", "cap_key": None,
                                               "name": "Rollover IRA", "fidelity_names": ["ROLLOVER IRA"]}
    pairs = [sorted(pair["accounts"]) for pair in config.TRANSFER_PAIRS]
    assert ["bofa_checking", "fidelity_brokerage"] in pairs and ["fidelity_cash", "rollover_ira"] in pairs
    assert ["bofa_checking", "amex"] not in pairs
    with closing(db.connect()) as connection:
        moved = connection.execute("SELECT account, category FROM transactions WHERE date = '2026-10-16'"
                                   " AND abs(amount) = 500 ORDER BY account").fetchall()
    assert moved == [("bofa_checking", "transfer"), ("fidelity_brokerage", "transfer")]


def test_a_first_account_keeps_the_example_accounts_rows_were_filed_under(first_run, tmp_path):
    actions.import_files([write(tmp_path, "stmt.csv", BOFA)])
    actions.add_account("Rewards Card", "credit", "chase")
    assert list(config.ACCOUNTS) == ["bofa_checking", "rewards_card"]


def test_rows_filed_under_an_example_account_before_are_found_again(first_run, tmp_path, monkeypatch):
    """A setup from before the page kept them: Fidelity was imported on the example accounts, then
    teaching a card started an accounts.toml without them. The form offers each example account
    whose rows those were, and choosing it brings them back under its key, with nothing counted twice."""
    actions.import_files([write(tmp_path, "Accounts_History.csv", FIDELITY_HISTORY)])
    (tmp_path / "accounts.toml").write_text(actions.FIRST_ACCOUNTS + actions.account_block(
        {"key": "rewards_card", "name": "Rewards Card", "institution": "chase", "kind": "credit"}), encoding="utf-8")
    config.reload_accounts()
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")
    path = write(tmp_path, "Accounts_History (1).csv", FIDELITY_HISTORY)
    [unknown] = actions.import_files([path])
    assert unknown["labels"] == FIDELITY_LABELS
    earlier = {label: actions.unclaimed_match(label) for label in FIDELITY_LABELS}
    assert earlier == {"ROTH IRA": "fidelity_roth", "Cash Management (Individual)": "fidelity_cash",
                       "Individual - TOD": "fidelity_brokerage", "Health Savings Account": "fidelity_hsa",
                       "WIDGETCO 401(K) PLAN": "fidelity_401k"}
    [result] = actions.teach_fidelity(path, {label: {"key": key} for label, key in earlier.items()})
    assert (result["rows_new"], result["rows_duplicate"]) == (0, 5)
    brokerage = config.ACCOUNTS["fidelity_brokerage"]  # found by its whole name now, not the example's INDIVIDUAL
    assert brokerage["fidelity_names"] == ["INDIVIDUAL - TOD"] and "fidelity_label" not in brokerage
    assert config.ACCOUNTS["fidelity_401k"]["cap_key"] == "401k"
    assert actions.unclaimed_accounts() == {}


@pytest.mark.parametrize(("bofa", "there"), [(True, False), (False, False), (True, True)])
def test_a_fidelity_account_added_back_brings_the_examples_bank_of_america_pairs(first_run, tmp_path, monkeypatch, bofa, there):
    """With their hints and in the example's order, whatever the file's; only while Bank of America is
    yours, never a second time, and not for a brand-new account."""
    actions.import_files([write(tmp_path, "Accounts_History.csv", FIDELITY_HISTORY)])
    examples, _ = actions.example_setup()
    text = actions.FIRST_ACCOUNTS + actions.account_block(examples["bofa_checking" if bofa else "amex"])
    if there:
        text += actions.account_block(examples["fidelity_roth"]) + actions.account_block(examples["fidelity_cash"])
        text += actions.transfer_block(["fidelity_cash", "bofa_checking"], {"bofa_checking": "MY OWN HINT"})
    (tmp_path / "accounts.toml").write_text(text, encoding="utf-8")
    config.reload_accounts()
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")
    choices = {"Individual - TOD": {"key": "fidelity_brokerage"}, "Joint": {"name": "Joint", "kind": "brokerage", "cap": None}}
    if not there:
        choices = {"Cash Management (Individual)": {"key": "fidelity_cash"}, **choices}
    actions.write_fidelity(choices, [])
    pairs = [(set(pair["accounts"]), pair["hints"]) for pair in config.TRANSFER_PAIRS]
    cash, brokerage, roth, checking = "fidelity_cash", "fidelity_brokerage", "fidelity_roth", "bofa_checking"
    hint = {checking: "FID BKG SVC"}
    if there:
        assert pairs == [({checking, cash}, {checking: "MY OWN HINT"}), ({checking, brokerage}, hint), ({cash, brokerage}, {}),
                         ({brokerage, roth}, {}), ({brokerage, "joint"}, {}), ({roth, "joint"}, {}), ({cash, "joint"}, {})]
    else:
        expected = [({checking, cash}, hint), ({checking, brokerage}, hint), ({cash, brokerage}, {}),
                    ({cash, "joint"}, {}), ({brokerage, "joint"}, {})]
        assert pairs == [pair for pair in expected if bofa or checking not in pair[0]]


def test_an_account_fidelity_renamed_keeps_its_key_and_its_old_name(tmp_path):
    text = FIDELITY_HISTORY.replace("Individual - TOD", "Joint Account").replace("Cash Management (Individual)",
                                                                                  "Cash Management")
    path = write(tmp_path, "Accounts_History.csv", text)
    [unknown] = actions.import_files([path])
    assert unknown["labels"] == ["Joint Account", "WIDGETCO 401(K) PLAN"]
    assert unknown["matched"] == ["fidelity_cash", "fidelity_hsa", "fidelity_roth"]
    before = (tmp_path / "accounts.toml").read_text(encoding="utf-8")
    actions.teach_fidelity(path, {"Joint Account": {"key": "fidelity_household"},
                                  "WIDGETCO 401(K) PLAN": {"name": "New job 401(k)", "kind": "retirement", "cap": "401k"}})
    after = (tmp_path / "accounts.toml").read_text(encoding="utf-8")
    assert after.startswith(before.replace('fidelity_label = "JOINT WROS"',
                                           'fidelity_label = "JOINT WROS"\nfidelity_names = ["JOINT ACCOUNT"]').rstrip("\n"))
    assert "# rollovers between the plans" in after  # comments and layout kept
    household = config.ACCOUNTS["fidelity_household"]
    assert (household["fidelity_label"], household["fidelity_names"]) == ("JOINT WROS", ["JOINT ACCOUNT"])
    assert config.ACCOUNTS["new_job_401_k"]["cap_key"] == "401k"
    assert not [pair for pair in config.TRANSFER_PAIRS if "new_job_401_k" in pair["accounts"]]  # payroll pays a 401(k)
    assert ("fidelity_household", "2026-10-20", 12.5) in [row[:3] for row in stored()]
    # An older download, under the old name, still goes to the same account and adds nothing twice.
    older = write(tmp_path, "older.csv", FIDELITY_HISTORY.replace("Individual - TOD", "Joint WROS"))
    assert load.match_fidelity_label("Joint WROS") == "fidelity_household"
    assert actions.import_files([older])[0]["rows_new"] == 0
    assert [row[0] for row in stored() if row[2] == 12.5] == ["fidelity_household"]  # once, on the same account


@pytest.mark.parametrize(("choices", "message"), [
    ({"Joint Account": {"key": "fidelity_roth"}, "Other": {"key": "fidelity_roth"}}, "can't both be the same one"),
    ({"Joint Account": {"key": "bofa_checking"}}, "isn't one of your Fidelity accounts"),
    ({"Joint Account": {"name": "  ", "kind": "brokerage", "cap": None}}, "needs a name"),
    ({"Joint Account": {"name": "Joint", "kind": "credit", "cap": None}}, "A Fidelity account is one of"),
    ({"Joint Account": {"name": "Joint", "kind": "retirement", "cap": "hsa"}}, "cap is 401k, roth or none"),
])
def test_a_bad_answer_changes_nothing(tmp_path, choices, message):
    path = write(tmp_path, "Accounts_History.csv", FIDELITY_HISTORY.replace("Individual - TOD", "Joint Account"))
    before = (tmp_path / "accounts.toml").read_text(encoding="utf-8")
    with pytest.raises(config.AccountsError, match=message):
        actions.teach_fidelity(path, choices)
    assert (tmp_path / "accounts.toml").read_text(encoding="utf-8") == before and stored() == []


def test_two_names_for_one_fidelity_account_are_refused(tmp_path):
    path = write(tmp_path, "Accounts_History.csv", FIDELITY_HISTORY.replace("Individual - TOD", "Joint Account"))
    with pytest.raises(config.AccountsError, match="the same name at Fidelity"):
        actions.teach_fidelity(path, {"Joint Account": {"name": "A", "kind": "cash", "cap": None},
                                      "JOINT  account": {"name": "B", "kind": "cash", "cap": None}})


def test_an_answer_another_form_already_gave_adds_nothing(started_by_the_page, tmp_path):
    """Two downloads naming the same accounts, taught one after the other: the second form's answers
    are for accounts the first just added, so they're passed over rather than added twice."""
    first, second = (write(tmp_path, name, FIDELITY_HISTORY) for name in ("Oct.csv", "Sep.csv"))
    actions.teach_fidelity(first, as_guessed(FIDELITY_LABELS))
    accounts = dict(config.ACCOUNTS)
    [result] = actions.teach_fidelity(second, as_guessed(FIDELITY_LABELS))
    assert config.ACCOUNTS == accounts and result["rows_duplicate"] == 5


DIVIDEND = " 10/20/2026,{},Z00000002,DIVIDEND RECEIVED (Cash), ,No Description,Cash,0.000,,,,,1,0.00,"


def history(*rows: str) -> str:
    """A Fidelity history download holding just these rows."""
    return "\r\n".join(["", FIDELITY_HEADER, *rows, "", FIDELITY_HISTORY.split("\r\n")[-2], ""])


def test_an_account_learned_by_its_whole_name_does_not_swallow_a_later_one(started_by_the_page, tmp_path):
    actions.teach_fidelity(write(tmp_path, "first.csv", history(DIVIDEND.format("Individual"))), as_guessed(["Individual"]))
    later = history(DIVIDEND.format("Individual"), DIVIDEND.format("Cash Management (Individual)"))
    [unknown] = actions.import_files([write(tmp_path, "later.csv", later)])
    assert unknown["labels"] == ["Cash Management (Individual)"] and unknown["matched"] == ["individual"]


def test_the_page_asks_what_each_fidelity_account_is(started_by_the_page, tmp_path):
    from streamlit.testing.v1 import AppTest

    [unknown] = actions.import_files([write(tmp_path, "20261127-090000_Accounts_History.csv", FIDELITY_HISTORY)])
    prefix = f"fidelity_{unknown['file']}"
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = [unknown]
    page.run()
    assert not page.exception
    assert page.subheader[0].value == "Add 5 Fidelity accounts"
    assert any("Fidelity accounts not among yours yet" in warning.value for warning in page.warning)
    row = {label: f"{prefix}_{load.normalize(label)}" for label in FIDELITY_LABELS}
    assert page.selectbox(key=f"{row['Individual - TOD']}_account").options == ["A new account…"]  # none at Fidelity
    assert [page.radio(key=f"{row[label]}_kind").value for label in FIDELITY_LABELS] == [
        "retirement", "cash", "brokerage", "hsa", "retirement"]
    assert page.radio(key=f"{row['ROTH IRA']}_cap").value == "roth"
    assert page.radio(key=f"{row['WIDGETCO 401(K) PLAN']}_cap").value == "401k"
    page.text_input(key=f"{row['Individual - TOD']}_name").set_value("Brokerage").run()
    page.button(key=f"{prefix}_save").click().run()
    assert not page.exception
    assert [error.value for error in page.error if "pace" not in error.value] == []  # the month's verdict may be red
    assert config.ACCOUNTS["brokerage"]["fidelity_names"] == ["INDIVIDUAL - TOD"]
    assert len(stored()) == 5
    assert not [heading for heading in page.subheader if heading.value.startswith("Teach")]


def test_saving_one_fidelity_form_imports_the_other_files_waiting_on_the_same_accounts(started_by_the_page, tmp_path):
    """Two downloads and a positions file in one upload, all naming accounts that aren't yours yet.
    Answering the first form imports the others too, so no stale form is left to add them twice."""
    from streamlit.testing.v1 import AppTest

    files = [write(tmp_path, "Oct.csv", FIDELITY_HISTORY), write(tmp_path, "Sep.csv", FIDELITY_HISTORY),
             write(tmp_path, "Portfolio_Positions_Nov-02-2026.csv", POSITIONS)]
    results = actions.import_files(files)
    assert [result.get("unknown") for result in results] == ["fidelity", "fidelity", None]
    assert results[2]["skipped"] == ["Individual - TOD", "Kids Savings"]
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = results
    page.run()
    assert page.subheader[0].value == "Add 5 Fidelity accounts"
    page.button(key="fidelity_Oct.csv_save").click().run()
    assert not page.exception
    assert not [heading for heading in page.subheader if heading.value.startswith("Teach")]
    after = page.session_state["import_results"]
    assert [(result["file"], result.get("rows_new"), result.get("skipped")) for result in after] == [
        ("Oct.csv", 5, None), ("Sep.csv", 0, None), ("Portfolio_Positions_Nov-02-2026.csv", 1, ["Kids Savings"])]
    assert [key for key, spec in config.ACCOUNTS.items() if "INDIVIDUAL - TOD" in spec.get("fidelity_names", [])] == [
        "individual_tod"]


def test_an_answer_stays_with_its_account_when_another_form_shortens_the_list(started_by_the_page, tmp_path):
    """Oct names Rollover IRA and Kids Savings, Sep only Rollover IRA. Saving Sep's form adds Rollover
    IRA, so Oct's form then asks only about Kids Savings, and shows what it shows for Kids Savings,
    not what was on the row above it."""
    from streamlit.testing.v1 import AppTest

    oct_file = write(tmp_path, "Oct.csv", history(DIVIDEND.format("Rollover IRA"), DIVIDEND.format("Kids Savings")))
    sep_file = write(tmp_path, "Sep.csv", history(DIVIDEND.format("Rollover IRA")))
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = actions.import_files([oct_file, sep_file])
    page.run()
    page.text_input(key="fidelity_Oct.csv_KIDS SAVINGS_name").set_value("College fund").run()
    page.button(key="fidelity_Sep.csv_save").click().run()
    assert not page.exception
    assert [result.get("labels") for result in page.session_state["import_results"]] == [None, ["Kids Savings"]]
    assert page.text_input(key="fidelity_Oct.csv_KIDS SAVINGS_name").value == "College fund"
    assert page.radio(key="fidelity_Oct.csv_KIDS SAVINGS_kind").value == "brokerage"
    page.button(key="fidelity_Oct.csv_save").click().run()
    assert config.ACCOUNTS["college_fund"]["fidelity_names"] == ["KIDS SAVINGS"]
    assert config.ACCOUNTS["rollover_ira"]["cap_key"] is None


def test_a_fresh_install_keeps_what_every_waiting_file_matched(first_run, tmp_path):
    """Two downloads on a fresh install, each with one account the example doesn't know and one it
    does. Starting accounts.toml from the first form keeps the example accounts both matched, so
    the second imports without asking again."""
    from streamlit.testing.v1 import AppTest

    oct_file = write(tmp_path, "Oct.csv", history(DIVIDEND.format("Rollover IRA"), DIVIDEND.format("Individual - TOD")))
    sep_file = write(tmp_path, "Sep.csv", history(DIVIDEND.format("Rollover IRA"), DIVIDEND.format("ROTH IRA")))
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = actions.import_files([oct_file, sep_file])
    page.run()
    page.button(key="fidelity_Oct.csv_save").click().run()
    assert not page.exception
    assert not [result for result in page.session_state["import_results"] if result.get("unknown")]
    assert list(config.ACCOUNTS) == ["fidelity_brokerage", "fidelity_roth", "rollover_ira"]


POSITIONS = "\r\n".join([
    "Account Number,Account Name,Symbol,Description,Quantity,Last Price,Current Value,Cost Basis Total",
    'Z00000002,Individual - TOD,FXAIX,FIDELITY 500 INDEX FUND,10,$250.00,"$2,500.00","$2,000.00",',
    "Z00000009,Kids Savings,SPAXX**,HELD IN MONEY MARKET,,,$300.00,,",
    "",
    '"Date downloaded Nov-07-2026 at 1:42 a.m ET"',
    "",
])


def test_a_skipped_account_written_two_ways_is_named_once(tmp_path):
    doubled = POSITIONS.replace(
        "Z00000009,Kids Savings,SPAXX**,HELD IN MONEY MARKET,,,$300.00,,",
        "Z00000009,Kids Savings,SPAXX**,HELD IN MONEY MARKET,,,$300.00,,\r\n"
        "Z00000009,KIDS  savings,FXAIX,FIDELITY 500 INDEX FUND,1,$250.00,$250.00,$200.00,")
    [result] = actions.import_files([write(tmp_path, "Portfolio_Positions_Nov-02-2026.csv", doubled)])
    assert result["skipped"] == ["Kids Savings"]


def test_accounts_a_positions_file_skipped_can_be_added_from_the_sidebar(tmp_path):
    from streamlit.testing.v1 import AppTest

    [result] = actions.import_files([write(tmp_path, "Portfolio_Positions_Nov-02-2026.csv", POSITIONS)])
    assert (result["skipped"], result["matched"]) == (["Kids Savings"], ["fidelity_brokerage"])
    prefix = f"fidelity_{result['file']}"
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = [result]
    page.run()
    assert not page.exception
    assert not [heading for heading in page.subheader if heading.value.startswith("Teach")]  # only when asked
    page.button(key=f"add_{result['file']}").click().run()
    assert page.subheader[0].value == "Add a Fidelity account"
    options = page.selectbox(key=f"{prefix}_KIDS SAVINGS_account").options
    assert "Joint, which Fidelity now calls this" in options
    assert "Individual, which Fidelity now calls this" not in options  # the file has it under its own name
    page.radio(key=f"{prefix}_KIDS SAVINGS_kind").set_value("cash").run()
    page.button(key=f"{prefix}_save").click().run()
    assert not page.exception and not page.error
    assert config.ACCOUNTS["kids_savings"]["kind"] == "cash"
    with closing(db.connect()) as connection:
        readings = connection.execute("SELECT account, as_of, balance FROM balances ORDER BY account").fetchall()
    assert readings == [("fidelity_brokerage", "2026-11-02", 2500.0), ("kids_savings", "2026-11-02", 300.0)]


# ---------------------------------------------------------------- Bank of America and Amex accounts that aren't yours yet

BOFA_STATEMENT = ("Date,Description,Amount,Running Bal.\n"
                  "10/02/2026,AMERICAN EXPRESS DES:ACH PMT,-250.00,1750.00\n"
                  "10/17/2026,CORNER CAFE,-12.50,1737.50\n")
AMEX_ACTIVITY = ("Date,Description,Amount\n"
                 "10/03/2026,AUTOPAY PAYMENT - THANK YOU,-250.00\n"
                 "10/04/2026,BLUE BOTTLE COFFEE,5.00\n")


def balances() -> list[tuple]:
    with closing(db.connect()) as connection:
        return connection.execute("SELECT account, as_of, balance FROM balances ORDER BY account, as_of").fetchall()


def categories(amount: float) -> list[tuple]:
    """(account, category) of every row moving this much money, either way."""
    with closing(db.connect()) as connection:
        return connection.execute("SELECT account, category FROM transactions WHERE abs(amount) = ? ORDER BY account",
                                  (amount,)).fetchall()


def test_a_page_started_setup_adds_bank_of_america_then_amex(started_by_the_page, tmp_path):
    """After teaching a card first, accounts.toml has neither bofa_checking nor amex. A Bank of
    America file then asks for its account instead of filing rows under one that isn't yours, and
    adding it keeps the key the rows always have; adding Amex after it brings the example's
    card-payment pair, so the payment is a transfer on both sides."""
    bofa = write(tmp_path, "stmt.csv", BOFA_STATEMENT)
    [unknown] = actions.import_files([bofa])
    assert (unknown["unknown"], unknown["path"]) == ("bofa", str(bofa))
    assert "bofa_checking, which isn't among your accounts yet" in unknown["error"]
    assert stored() == [] and balances() == []  # nothing filed under an account that isn't yours
    [result] = actions.teach_built_in(bofa, "bofa")
    assert result["rows_new"] == 2
    assert config.ACCOUNTS["bofa_checking"] == {"institution": "bofa", "kind": "cash", "cap_key": None,
                                                "name": "BofA checking"}
    assert config.TRANSFER_PAIRS == []  # none of the example's pairs has a side that's yours yet
    assert balances() == [("bofa_checking", "2026-10-02", 1750.0), ("bofa_checking", "2026-10-17", 1737.5)]

    amex = write(tmp_path, "activity.csv", AMEX_ACTIVITY)
    [unknown] = actions.import_files([amex])
    assert unknown["unknown"] == "amex" and len(stored()) == 2
    [result] = actions.teach_built_in(amex, "amex", name="Blue Cash")
    assert result["rows_new"] == 2
    assert list(config.ACCOUNTS) == ["rewards_card", "bofa_checking", "amex"]
    assert config.ACCOUNTS["amex"] == {"institution": "amex", "kind": "credit", "cap_key": None, "name": "Blue Cash"}
    assert config.TRANSFER_PAIRS == [{"accounts": ("bofa_checking", "amex"),
                                      "hints": {"bofa_checking": "AMERICAN EXPRESS", "amex": "PAYMENT"}}]
    assert categories(250) == [("amex", "transfer"), ("bofa_checking", "transfer")]  # neither spending nor income
    assert actions.import_files([write(tmp_path, "stmt (1).csv", BOFA_STATEMENT)])[0]["rows_duplicate"] == 2
    text = (tmp_path / "accounts.toml").read_text(encoding="utf-8")
    assert '\n\n[[account]]\nkey = "bofa_checking"\nname = "BofA checking"\ninstitution = "bofa"\nkind = "cash"\n' in text


def test_a_fresh_install_imports_bank_of_america_and_amex_on_the_example_accounts_as_before(first_run, tmp_path):
    results = actions.import_files([write(tmp_path, "stmt.csv", BOFA_STATEMENT),
                                    write(tmp_path, "activity.csv", AMEX_ACTIVITY)])
    assert [result["rows_new"] for result in results] == [2, 2] and not (tmp_path / "accounts.toml").exists()
    assert categories(250) == [("amex", "transfer"), ("bofa_checking", "transfer")]


def test_amex_without_bank_of_america_is_paid_from_the_account_you_choose(started_by_the_page, tmp_path):
    actions.add_account("Chase checking", "cash", "chase")
    amex = write(tmp_path, "activity.csv", AMEX_ACTIVITY)
    actions.import_files([amex])
    before = (tmp_path / "accounts.toml").read_text(encoding="utf-8")
    with pytest.raises(config.AccountsError, match="bofa_checking isn't one of your accounts"):
        actions.teach_built_in(amex, "amex", paid_from="bofa_checking")
    assert (tmp_path / "accounts.toml").read_text(encoding="utf-8") == before and stored() == []
    actions.teach_built_in(amex, "amex", paid_from="chase_checking", payment_hint="amex epayment")
    assert config.TRANSFER_PAIRS == [{"accounts": ("chase_checking", "amex"), "hints": {"chase_checking": "AMEX EPAYMENT"}}]
    assert len(stored()) == 2


def test_bofa_checking_comes_with_the_example_pairs_to_accounts_you_have(started_by_the_page, tmp_path):
    """Only pairs whose other side is yours: here Amex and Fidelity's Cash Management, both added
    back from the example first, but not the example's brokerage, which isn't yours."""
    actions.teach_built_in(write(tmp_path, "activity.csv", AMEX_ACTIVITY), "amex")
    examples, _ = actions.example_setup()
    (tmp_path / "accounts.toml").write_text((tmp_path / "accounts.toml").read_text(encoding="utf-8")
                                            + actions.account_block(examples["fidelity_cash"]), encoding="utf-8")
    config.reload_accounts()
    actions.teach_built_in(write(tmp_path, "stmt.csv", BOFA_STATEMENT), "bofa")
    assert sorted(sorted(pair["accounts"]) for pair in config.TRANSFER_PAIRS) == [
        ["amex", "bofa_checking"], ["bofa_checking", "fidelity_cash"]]


def test_rows_filed_under_bofa_checking_before_are_found_again(first_run, tmp_path, monkeypatch):
    """A setup from before the page kept them: Bank of America was imported on the example
    accounts, then teaching a card started an accounts.toml without bofa_checking, leaving its rows
    and balances under an account that isn't yours, out of Net worth. The next Bank of America file
    asks for the account on the page; adding it, under the same key, finds them again, with
    nothing counted twice."""
    from streamlit.testing.v1 import AppTest

    actions.import_files([write(tmp_path, "stmt.csv", BOFA_STATEMENT)])
    (tmp_path / "accounts.toml").write_text(actions.FIRST_ACCOUNTS + actions.account_block(
        {"key": "rewards_card", "name": "Rewards Card", "institution": "chase", "kind": "credit"}), encoding="utf-8")
    config.reload_accounts()
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")
    assert list(actions.unclaimed_accounts()) == ["bofa_checking"]
    assert queries.net_worth(date(2026, 11, 15))["accounts"].empty  # the orphaned balances count nowhere
    [unknown] = actions.import_files([write(tmp_path, "stmt (1).csv", BOFA_STATEMENT)])
    assert unknown["unknown"] == "bofa"
    prefix = f"bofa_{unknown['file']}"
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = [unknown]
    page.run()
    assert not page.exception
    assert any("imported before are already filed under it" in caption.value for caption in page.caption)
    assert page.text_input(key=f"{prefix}_name").value == "BofA checking"
    page.button(key=f"{prefix}_save").click().run()
    assert not page.exception
    [result] = page.session_state["import_results"]
    assert (result["rows_new"], result["rows_duplicate"]) == (0, 2)
    assert actions.unclaimed_accounts() == {}
    accounts = queries.net_worth(date(2026, 11, 15))["accounts"]
    assert accounts[["key", "balance"]].values.tolist() == [["bofa_checking", 1737.5]]


def test_the_page_adds_bank_of_america_and_amex_from_one_import(started_by_the_page, tmp_path):
    """Two Bank of America files and an Amex one in one upload. Amex asks which account pays it,
    since nothing of yours does yet. Saving the first Bank of America form imports the other file
    too; then Amex is paid by it, as in the example, and no longer asks."""
    from streamlit.testing.v1 import AppTest

    files = [write(tmp_path, "stmt.csv", BOFA_STATEMENT), write(tmp_path, "Sep.csv", BOFA_STATEMENT),
             write(tmp_path, "activity.csv", AMEX_ACTIVITY)]
    results = actions.import_files(files)
    assert [result["unknown"] for result in results] == ["bofa", "bofa", "amex"]
    page = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = results
    page.run()
    assert not page.exception
    assert page.subheader[0].value == "Teach these 3 files"
    assert sum("Bank of America's account isn't among yours yet" in warning.value for warning in page.warning) == 2
    assert page.selectbox(key="amex_activity.csv_payer").options == ["None of these"]  # the card pays nothing
    page.button(key="bofa_stmt.csv_save").click().run()
    assert not page.exception
    assert page.subheader[0].value == "Teach this file"
    assert [(result["file"], result.get("rows_new")) for result in page.session_state["import_results"]] == [
        ("activity.csv", None), ("stmt.csv", 2), ("Sep.csv", 0)]
    assert "amex_activity.csv_payer" not in [box.key for box in page.selectbox]
    assert any("between it and BofA checking is matched up as transfers" in caption.value for caption in page.caption)
    page.button(key="amex_activity.csv_save").click().run()
    assert not page.exception
    assert not [heading for heading in page.subheader if heading.value.startswith("Teach")]
    assert list(config.ACCOUNTS) == ["rewards_card", "bofa_checking", "amex"]
    assert categories(250) == [("amex", "transfer"), ("bofa_checking", "transfer")]


# ---------------------------------------------------------------- a file with a built-in reader's columns that may be another account's

UNION_PLAIN = "Date,Description,Amount\n10/04/2026,GROCERY TOWN,-50.00\n10/05/2026,TEA,-2.00\n10/06/2026,PAYROLL,1500.00\n"


@pytest.mark.parametrize("columns", ["Date,Description,Amount", "Date,Description,Amount,Reference"])
def test_another_banks_plain_file_is_asked_about_and_keeps_its_signs(tmp_path, columns):
    union = actions.add_account("Union checking", "cash", "union")
    lines = UNION_PLAIN.splitlines()[1:]
    text = "\n".join([columns, *(line + ",7" * columns.endswith("Reference") for line in lines)]) + "\n"
    [asked] = actions.import_files([write(tmp_path, "export.csv", text)])
    assert (asked["unknown"], asked["accounts"]) == ("account", [union, "amex"]) and stored() == []
    page = open_page([asked])
    page.selectbox(key="which_export.csv_account").set_value(union).run()
    assert page.radio(key="which_export.csv_spending").value == "negative"
    page.button(key="which_export.csv_save").click().run()
    assert not page.exception
    assert amounts(union) == [-50.0, -2.0, 1500.0] and amounts("amex") == []


def test_another_banks_plain_file_is_asked_about_with_no_account_set_up(first_run, tmp_path):
    [asked] = actions.import_files([write(tmp_path, "export.csv", UNION_PLAIN)])
    assert (asked["unknown"], asked["accounts"]) == ("account", ["amex"]) and stored() == []
    page = open_page([asked])
    assert page.selectbox(key="which_export.csv_account").options == ["Amex, not among your accounts yet", "A new account…"]
    page.selectbox(key="which_export.csv_account").set_value("new").run()
    page.text_input(key="which_export.csv_name").set_value("Union checking")
    page.text_input(key="which_export.csv_institution").set_value("union").run()
    page.button(key="which_export.csv_save").click().run()
    assert not page.exception
    assert list(config.ACCOUNTS) == ["union_checking"] and amounts("union_checking") == [-50.0, -2.0, 1500.0]


def test_a_first_plain_file_is_asked_about_while_another_card_has_had_no_file(tmp_path):
    """Its charges are positive, as Amex's are, but nothing says that it is Amex's."""
    path = write(tmp_path, "export.csv", PLAIN)
    assert actions.accounts_to_ask(path) == []  # Amex is the only account it could be for
    card = actions.add_account("Union card", "credit", "union")
    assert actions.accounts_to_ask(path) == [card, "amex"]
    actions.import_files([path], "amex")
    assert actions.accounts_to_ask(path) == []  # an Amex file came before


def test_mostly_negative_amounts_are_asked_about_after_an_amex_import_too(tmp_path):
    [first] = actions.import_files([write(tmp_path, "amex.csv", PLAIN)], "amex")
    assert first["rows_new"] == 3
    assert "unknown" not in actions.import_files([tmp_path / "amex.csv"])[0]  # known by now, and mostly charges
    payment = write(tmp_path, "payment.csv", "Date,Description,Amount\n11/20/2026,PAYMENT,-35.00\n")
    [asked] = actions.import_files([payment])
    assert asked["unknown"] == "account"  # asked, never refused
    page = open_page([asked])
    page.selectbox(key="which_payment.csv_account").set_value("amex").run()
    page.button(key="which_payment.csv_save").click().run()
    assert not page.exception and amounts("amex")[-1] == 35.0


@pytest.mark.parametrize(("institution", "kind", "own", "text"), [
    ("bofa", "cash", "bofa_checking", "Date,Description,Amount,Running Bal.\n10/04/2026,TEA,-2.00,98.00\n"),
    ("amex", "credit", "amex", "Date,Description,Card Member,Amount\n10/04/2026,TEA,X,2.00\n")])
def test_a_second_account_at_bank_of_america_or_amex_makes_its_file_ask(tmp_path, institution, kind, own, text):
    path = write(tmp_path, "export.csv", text)
    assert "unknown" not in actions.import_files([path])[0]  # one account there: nothing to ask
    actions.add_account("Of another kind", "loan", institution)
    assert actions.accounts_to_ask(path) == []
    second = actions.add_account("The second", kind, institution)
    [asked] = actions.import_files([path])
    assert (asked["unknown"], asked["accounts"]) == ("account", [own, second])
    assert actions.import_files([path], own)[0]["rows_duplicate"] == 1  # still the rows stored before
    page = open_page([asked])
    page.selectbox(key="which_export.csv_account").set_value(second).run()
    page.button(key="which_export.csv_save").click().run()
    assert not page.exception
    assert amounts(own) == amounts(second) == [-2.0]
    assert sorted(actions.import_files([path])[0]["accounts"]) == sorted([own, second])  # the file never says, so each one asks


def test_a_second_account_with_files_of_its_own_does_not_make_bank_of_america_ask(tmp_path):
    savings = actions.add_account("Savings", "cash", "bofa")
    actions.add_to_formats(f'[[ofx]]\naccount_ends = "1234"\naccount = "{savings}"\n')
    assert actions.accounts_to_ask(write(tmp_path, "stmt.csv", BOFA_STATEMENT)) == []
