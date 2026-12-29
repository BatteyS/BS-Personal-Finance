"""Phase 7c, the page: the import panel's receipt line, Items without a rule, the receipt under a line
item and the Teach this file form's receipt option. Every order, row and name is made up; conftest
points every data file at the test's own folder."""

import io
import json
import zipfile
import zlib
from contextlib import closing
from pathlib import Path

import pytest

import actions
import categorize
import config
import db
import load
import queries
from test_receipts import HEADER, amazon_csv

DASHBOARD = str(Path(__file__).resolve().parent.parent / "dashboard.py")
AMAZON_ROW = "AMAZON.COM*AB12 AMZN.COM/BILL WA"
RULES = "pattern,category,match\nAMAZON,shopping,contains\n"
NO_ITEM_RULES = "pattern,category,match\nZZZZ NO SUCH ITEM,shopping,contains\n"
MONTH = "2026-10"


def line(order, ordered, shipped, name, unit, owed, pay="Visa - 0000", track="TBA111"):
    return [order, ordered, shipped, name, 1, unit, "0.00", "0.00", "0.00", unit, "0.00", owed, pay, "Closed", track]


def zip_of(*rows) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Retail.OrderHistory.1/Retail.OrderHistory.1.csv", amazon_csv(*rows, header=HEADER[:-2]))
    return buffer.getvalue()


def store_rows(*entries) -> None:
    with closing(db.connect()) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'test')", [(*entry, entry[2][:7]) for entry in entries])


def orders() -> None:
    """One order matched to a charge, one paid with a gift card and one with no charge."""
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    config.ITEM_RULES_PATH.write_text(NO_ITEM_RULES, encoding="utf-8")
    store_rows(("c1", "amex", "2026-10-06", -30.0, AMAZON_ROW, "uncategorized"))
    results = actions.import_files([actions.save_upload("history.zip", zip_of(
        line("111-0000001-0000001", "2026-10-02", "2026-10-04", "ZORBLAT WIDGET ALPHA", "10.00", "10.00"),
        line("111-0000001-0000001", "2026-10-02", "2026-10-04", "GLORP GADGET BETA", "20.00", "20.00"),
        line("111-0000002-0000002", "2026-10-03", "2026-10-03", "FROBNIX THING", "5.00", "5.00", pay="Gift Card",
             track="TBA222"),
        line("111-0000003-0000003", "2026-10-09", "2026-10-10", "QUIBBLE ITEM", "42.17", "42.17", track="TBA333")))])
    assert "error" not in results[0], results


def app():
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    return page


def captions(page) -> list[str]:
    return [caption.value for caption in page.sidebar.caption]


def test_the_import_panel_counts_the_receipts_and_lists_unmatched_orders_by_date_and_total():
    orders()
    shown = captions(app())
    assert "Amazon: 1 charge matched, 1 paid another way, 1 didn't match" in shown
    assert any("order of Oct 9, 2026, $42.17" in text for text in shown)
    assert not any(word in text for text in shown for word in ("QUIBBLE", "ZORBLAT", "GLORP", "FROBNIX"))


def test_orders_from_before_the_first_transaction_are_one_line_with_a_count():
    orders()  # the first transaction is Oct 6, and the order of Oct 9 has no charge
    history = [line("111-0000003-0000003", "2026-10-09", "2026-10-10", "QUIBBLE ITEM", "42.17", "42.17", track="TBA333"),
               line("111-0000006-0000006", "2026-10-06", "2026-10-06", "SAME DAY ITEM", "8.00", "8.00", track="TBA666"),
               line("111-0000004-0000004", "2024-03-05", "2024-03-06", "OLD ITEM", "11.11", "11.11", track="TBA444")]
    actions.import_files([actions.save_upload("history.zip", zip_of(*history))])
    old = "from before your first imported transaction (Oct 6, 2026)."
    assert [text for text in captions(app()) if text.startswith("No charge")] == [
        f"No charge found for 1 order {old}", "No charge found for the order of Oct 6, 2026, $8.00.",
        "No charge found for the order of Oct 9, 2026, $42.17."]
    history.append(line("111-0000005-0000005", "2026-10-05", "2026-10-05", "OLDER ITEM", "22.22", "22.22", track="TBA555"))
    actions.import_files([actions.save_upload("history.zip", zip_of(*history))])
    shown = captions(app())
    assert f"No charge found for 2 orders {old}" in shown
    assert not any("11.11" in text or "22.22" in text for text in shown)


def test_an_order_sent_after_the_first_transaction_keeps_its_own_line():
    orders()  # the first transaction is Oct 6
    actions.import_files([actions.save_upload("history.zip", zip_of(
        line("111-0000007-0000007", "2026-10-04", "2026-10-08", "SENT LATER", "7.00", "7.00", track="TBA777"),
        line("111-0000008-0000008", "2026-10-05", "2026-10-05", "SENT BEFORE", "8.00", "8.00", track="TBA888")))])
    shown = [text for text in captions(app()) if text.startswith("No charge")]
    assert shown[:2] == ["No charge found for 1 order from before your first imported transaction (Oct 6, 2026).",
                         "No charge found for the order of Oct 4, 2026, $7.00."]


def test_orders_are_listed_one_by_one_while_no_transaction_is_imported():
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    actions.import_files([actions.save_upload("history.zip", zip_of(
        line("111-0000004-0000004", "2024-03-05", "2024-03-06", "OLD ITEM", "11.11", "11.11")))])
    assert "No charge found for the order of Mar 5, 2024, $11.11." in captions(app())


def test_the_import_panel_says_nothing_of_receipts_when_there_are_none():
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    page = app()
    assert not any("charge" in text and "matched" in text for text in captions(page))
    assert ".zip" in list(page.sidebar.get("file_uploader")[0].proto.type)


def items_editor_key(month: str = MONTH, round_number: int = 0) -> str:
    loose = queries.items_without_rule(month)
    return f"item_rules_{month}_{round_number}_{zlib.crc32('|'.join(loose['merchant']).encode())}"


def test_items_without_a_rule_saves_a_rule_and_files_the_items_under_it():
    orders()
    before = queries.income_and_spending().loc[MONTH, "spending"]
    page = app()
    assert any(header.value == "Items without a rule" for header in page.subheader)
    [save] = [button for button in page.button if button.label.endswith("item rules and re-run")]
    assert save.disabled and save.proto.type != "primary"
    page.session_state[items_editor_key()] = {"edited_rows": {0: {"save": True, "pattern": "GLORP", "category": "groceries"}},
                                              "added_rows": [], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label == "Save 1 item rule and re-run"]
    assert not save.disabled and save.proto.type != "primary"
    save.click().run()
    assert not page.exception
    assert "GLORP,groceries,contains" in config.ITEM_RULES_PATH.read_text(encoding="utf-8")
    assert queries.spending_by_category(MONTH).set_index("category")["amount"].to_dict() == {
        "groceries": 20.0, "shopping": 10.0}
    assert queries.items_without_rule(MONTH)["merchant"].tolist() == ["ZORBLAT WIDGET ALPHA"]
    assert queries.income_and_spending().loc[MONTH, "spending"] == before == 30.0


def test_the_items_table_offers_spending_categories_only_and_its_more_switch_adds_conditions():
    orders()
    page = app()
    editor = [frame for frame in page.dataframe if frame.proto.editing_mode][-1]
    assert "account" not in editor.proto.column_order
    page.toggle(key="item_rules_more").set_value(True).run()
    editor = [frame for frame in page.dataframe if frame.proto.editing_mode][-1]
    assert list(editor.proto.column_order)[-4:-1] == ["account", "min", "max"]
    offered = json.loads(editor.proto.columns)["category"]["type_config"]["options"]
    assert "groceries" in offered and not set(config.OTHER_CATEGORIES) & set(offered)


def test_a_refused_item_rule_is_said_and_saves_nothing_else():
    orders()
    page = app()
    page.session_state[items_editor_key()] = {
        "edited_rows": {0: {"save": True, "pattern": "GLORP", "category": None},
                        1: {"save": True, "pattern": "ZORBLAT", "category": "dining"}}, "added_rows": [], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label == "Save 2 item rules and re-run"]
    save.click().run()
    assert any("GLORP GADGET BETA: not saved" in warning.value for warning in page.warning)
    assert "ZORBLAT,dining,contains" in config.ITEM_RULES_PATH.read_text(encoding="utf-8")


def test_a_receipt_row_leaves_uncategorized_and_the_itemize_picker():
    orders()
    config.RULES_PATH.write_text("pattern,category,match\nNOTHING AT ALL,shopping,contains\n", encoding="utf-8")
    actions.rerun_rules()
    page = app()
    # The charge is uncategorized yet matched to a receipt: no merchant table, no picker, but its items.
    assert not [box for box in page.selectbox if box.label == "Itemize a row"]
    assert any(header.value == "Items without a rule" for header in page.subheader)
    assert any("Nothing uncategorized this month" in caption.value for caption in page.caption)


def test_a_splits_file_that_cant_be_read_refuses_a_typed_receipt_and_nothing_is_written():
    store_rows(("o1", "amex", "2026-10-06", -10.0, "CORNER CAFE", "uncategorized"))
    config.SPLITS_PATH.write_bytes("id,category,amount,memo\no2,dining,-5.00,café\n".encode("latin-1"))
    with pytest.raises(categorize.SplitsError, match="UTF-8"):
        actions.save_typed_receipt("o1", [{"name": "Tea", "amount": "10", "category": "dining"}])
    assert not config.RECEIPTS_PATH.exists()


def test_line_detail_marks_a_receipt_line():
    import dashboard

    assert dashboard.line_detail("shopping", "×3", "receipt") == "×3 · receipt"
    assert dashboard.line_detail("utilities/electric", "", "rules") == "Electric"


# ---------------------------------------------------------------- Teach this file


UNKNOWN_RECEIPT = ("Order Number,Order Date,Item,Price\n5001,2026-10-02,BIGSTORE ITEM ONE,12.50\n"
                   "5001,2026-10-02,BIGSTORE ITEM TWO,7.50\n")


def test_teaching_a_file_as_a_receipt_saves_a_layout_and_imports_it():
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    store_rows(("b1", "amex", "2026-10-04", -20.0, "BIGSTORE ONLINE 800", "uncategorized"))
    page = teach_page("bigstore.csv", UNKNOWN_RECEIPT)
    assert not page.exception
    [what] = [radio for radio in page.radio if radio.label == "This file is"]
    assert what.options == ["an account's activity", "a receipt (an order history)"]
    what.set_value("receipt").run()
    assert not page.exception
    page.text_input(key=next(box.key for box in page.text_input if box.label == "What to call this layout")).set_value("Big store")
    [hint] = [box for box in page.text_input if box.label == "What its charges read"]
    hint.set_value("BIGSTORE")
    for label, value in (("Order id column", "order number"), ("Date column", "order date"), ("Item column", "item"),
                         ("Amount column", "price")):
        [box] = [box for box in page.selectbox if box.label == label]
        box.set_value(value)
    page.run()
    [save] = [button for button in page.button if button.label == "Save and import"]
    assert not save.disabled
    save.click().run()
    assert not page.exception, page.exception
    assert "[[receipt]]" in config.FORMATS_PATH.read_text(encoding="utf-8")
    assert queries.receipt_counts() == [{"source": "Big store", "matched": 1, "paid_other_way": 0, "unmatched": 0}]
    assert queries.receipt("b1")["kind"] == "imported"


def test_a_receipt_form_without_a_hint_cannot_be_saved():
    page = teach_page("bigstore.csv", UNKNOWN_RECEIPT)
    [what] = [radio for radio in page.radio if radio.label == "This file is"]
    what.set_value("receipt").run()
    [save] = [button for button in page.button if button.label == "Save and import"]
    assert save.disabled
    assert not config.FORMATS_PATH.exists()


def teach_page(name: str, text: str):
    """The page with a file no layout matches waiting in the Teach this file form."""
    from streamlit.testing.v1 import AppTest

    results = actions.import_files([actions.save_upload(name, text.encode())])
    assert results[0]["unknown"] == "csv"
    page = AppTest.from_file(DASHBOARD, default_timeout=60)
    page.session_state["import_results"] = results
    return page.run()


@pytest.mark.parametrize("header, row", [("Posted,Payee,Value,,", "2026-10-02,CORNER CAFE,-12.50,,"),
                                         ("Posted,Value,Payee,Value", "2026-10-02,-12.50,CORNER CAFE,-12.50")])
def test_a_file_with_blank_or_doubled_column_names_can_be_taught(header, row):
    page = teach_page("corner.csv", f"{header}\n{row}\n")
    assert not page.exception
    [sample] = [frame.value for frame in page.dataframe if "Posted" in frame.value.columns]
    assert [name.strip() for name in sample.columns] == [name.strip() for name in header.split(",")]
    assert sample.iloc[0].tolist() == row.split(",")
    [account] = [box for box in page.selectbox if box.label == "Which account is this file for?"]
    account.set_value("amex").run()
    [save] = [button for button in page.button if button.label == "Save and import"]
    assert not save.disabled
    save.click().run()
    assert not page.exception
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT date, amount, description FROM transactions").fetchall() == [
            ("2026-10-02", -12.5, "CORNER CAFE")]


def test_an_amount_with_markdown_in_it_is_shown_as_typed_in_the_teaching_forms_error():
    page = teach_page("corner.csv", "Posted,Payee,Amount\n2026-10-02,CORNER CAFE,![x](https://example.com/p.png)\n")
    [error] = [error.value for error in page.error if error.value.startswith("This can't be read")]
    assert "\\!\\[x\\]\\(https" in error and "![" not in error


def test_a_refused_teaching_shows_the_cell_it_quotes_as_typed(monkeypatch):
    def refuse(*args):
        raise load.LoadError("row 12: the amount '![x](https://example.com/p.png)' is not a number")

    monkeypatch.setattr(actions, "teach_csv", refuse)
    page = teach_page("corner.csv", "Posted,Payee,Amount\n2026-10-02,CORNER CAFE,-12.50\n")
    [account] = [box for box in page.selectbox if box.label == "Which account is this file for?"]
    account.set_value("amex").run()
    [save] = [button for button in page.button if button.label == "Save and import"]
    save.click().run()
    [error] = [error.value for error in page.error if error.value.startswith("row 12")]
    assert "\\!\\[x\\]\\(https" in error and "![" not in error
