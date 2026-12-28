"""Phase 7c, the page's Itemize panel: From a receipt (typed receipts with tax, shipping and a
discount), the split/receipt precedence, Stop itemizing, attachments and an imported receipt's
read-only items. Every row and name is made up; conftest points every data file at the test's folder."""

import csv
import io
import zipfile
from contextlib import closing
from pathlib import Path

import actions
import config
import db
import queries
import receipts

DASHBOARD = str(Path(__file__).resolve().parent.parent / "dashboard.py")
MONTH = "2026-10"
RULES = "pattern,category,match\nHARDWARE,shopping,contains\nAMAZON,shopping,contains\n"
ITEM_RULES = "pattern,category,match\nNAILS,groceries,contains\n"
ROW = ("r1", "amex", "2026-10-06", -50.0, "HARDWARE STORE 12", "uncategorized")


def store_rows(*entries) -> None:
    with closing(db.connect()) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'test')", [(*entry, entry[2][:7]) for entry in entries])


def start(*entries):
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    config.ITEM_RULES_PATH.write_text(ITEM_RULES, encoding="utf-8")
    store_rows(*(entries or (ROW,)))
    actions.rerun_rules()


def app():
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    return page


def select(page, row_id="r1", category="shopping"):
    """Select a row in the line items table. The table's key carries the page's own itemize round."""
    import zlib

    items = queries.line_items(MONTH, category)
    index = items["id"].tolist().index(row_id)
    rows = zlib.crc32("|".join(f"{i}:{n}" for i, n in zip(items["id"], items["line"])).encode())
    round_number = page.session_state["itemize_round"] if "itemize_round" in page.session_state else 0
    page.session_state[f"items_{MONTH}_{category}_{round_number}_{rows}"] = {
        "selection": {"rows": [index], "columns": [], "cells": []}}
    page.run()
    assert not page.exception


def buttons(page, label):
    return [button for button in page.button if button.label == label]


def lines_of(row_id="r1"):
    with closing(db.connect()) as connection:
        return connection.execute("SELECT category, amount, memo, source FROM transaction_lines WHERE id = ? ORDER BY line",
                                  (row_id,)).fetchall()


def fill_receipt(page, row_id="r1", where="items", tax=4.0, shipping=3.0, discount=2.0):
    page.checkbox(key=f"receipt_tick_{where}_{row_id}_0").check().run()
    assert not page.exception
    page.session_state[f"receipt_{where}_{row_id}_0"] = {
        "edited_rows": {0: {"name": "Nails", "price": 20.0}},
        "added_rows": [{"name": "Paint", "quantity": 2, "price": 25.0, "category": "dining"}], "deleted_rows": []}
    page.number_input(key=f"receipt_tax_{where}_{row_id}_0").set_value(tax)
    page.number_input(key=f"receipt_shipping_{where}_{row_id}_0").set_value(shipping)
    page.number_input(key=f"receipt_discount_{where}_{row_id}_0").set_value(discount)
    page.run()
    assert not page.exception


def test_a_typed_receipt_with_tax_and_a_discount_is_saved_through_the_page():
    start()
    before = queries.income_and_spending().loc[MONTH, "spending"]
    page = app()
    select(page)
    fill_receipt(page)
    assert any(caption.value == "Rest: $0.00" for caption in page.caption)
    assert not buttons(page, "Save receipt")[0].disabled and buttons(page, "Save receipt")[0].proto.type != "primary"
    # the preview: an item rule names an item's category unless one is chosen
    frames = [frame.value for frame in page.dataframe if list(frame.value.columns) == ["name", "category", "amount", "memo"]]
    assert frames[0].set_index("name")["category"].to_dict() == {"Nails": "groceries", "Paint": "dining"}
    assert round(frames[0]["amount"].sum(), 2) == 50.0
    buttons(page, "Save receipt")[0].click().run()
    assert not page.exception
    text = config.RECEIPTS_PATH.read_text(encoding="utf-8")
    assert "Nails" in text and "Paint" in text and ",tax,"  in text and ",discount," in text and ",shipping," in text
    lines = lines_of()
    assert len(lines) == 2 and round(sum(amount for _, amount, _, _ in lines), 2) == -50.0
    assert {source for *_, source in lines} == {"receipt"}
    assert "×2" in [memo for _, _, memo, _ in lines]
    assert queries.income_and_spending().loc[MONTH, "spending"] == before  # receipts never add money
    assert queries.uncategorized_rows(MONTH).empty


def test_a_description_with_markdown_in_it_is_shown_as_typed():
    start(("r1", "amex", "2026-10-06", -50.0, "HARDWARE ![x](https://example.com/p.png)", "uncategorized"))
    page = app()
    select(page)
    [heading] = [text.value for text in page.markdown if text.value.startswith("**Itemize**")]
    assert "HARDWARE \\!\\[x\\]\\(https" in heading and "![" not in heading


def test_a_description_in_an_uncounted_split_or_receipt_warning_is_shown_as_typed():
    markup = "HARDWARE ![x](https://example.com/p.png)"
    start(("r1", "amex", "2026-10-06", -50.0, markup, "uncategorized"),
          ("r2", "amex", "2026-10-07", -20.0, markup, "uncategorized"))
    config.SPLITS_PATH.write_text("id,line,category,amount,memo\nr1,1,shopping,10.00,\n", encoding="utf-8")
    config.RECEIPTS_PATH.write_text("id,line,kind,name,quantity,amount,category,attachment\n"
                                    "r2,1,item,Nails,1,5.00,shopping,\n", encoding="utf-8")
    actions.rerun_rules()
    page = app()
    [split] = [w.value for w in page.warning if w.value.startswith("Itemized")]
    [typed] = [w.value for w in page.warning if w.value.startswith("The typed receipt")]
    for shown in (split, typed):
        assert "HARDWARE \\!\\[x\\]\\(https" in shown and "![" not in shown


def test_the_save_is_refused_until_rest_is_zero():
    start()
    page = app()
    select(page)
    fill_receipt(page, discount=0.0)  # 20 + 25 + 4 + 3 = 52, not 50
    assert any(caption.value.startswith("Rest: -$2.00") for caption in page.caption)
    assert buttons(page, "Save receipt")[0].disabled
    assert not config.RECEIPTS_PATH.exists()


def test_ticking_from_a_receipt_on_a_split_row_and_saving_removes_the_split():
    start()
    actions.save_split("r1", [{"category": "groceries", "amount": -30.0, "memo": ""},
                              {"category": "shopping", "amount": -20.0, "memo": ""}])
    assert actions.split_lines_spent("r1")
    page = app()
    select(page, "r1", "groceries")
    fill_receipt(page)
    buttons(page, "Save receipt")[0].click().run()
    assert not page.exception
    assert actions.split_lines_spent("r1") == []
    assert {source for *_, source in lines_of()} == {"receipt"}


def test_saving_a_split_on_a_receipt_row_removes_the_receipt():
    start()
    actions.save_typed_receipt("r1", [{"name": "Nails", "amount": 50.0}])
    page = app()
    select(page, "r1", "groceries")
    # A saved receipt opens ticked, with its item prefilled.
    assert page.checkbox(key="receipt_tick_items_r1_0").value
    page.checkbox(key="receipt_tick_items_r1_0").uncheck().run()
    page.session_state["itemize_items_r1_0"] = {
        "edited_rows": {0: {"category": "groceries", "amount": 30.0}},
        "added_rows": [{"category": "shopping", "amount": 20.0, "memo": ""}], "deleted_rows": []}
    page.run()
    buttons(page, "Save itemized")[0].click().run()
    assert not page.exception
    assert "r1" not in receipts.read_typed()
    assert {source for *_, source in lines_of()} == {"splits"}


def test_a_split_says_why_it_is_not_saved_when_receipts_csv_cannot_be_read():
    start()
    actions.save_split("r1", [{"category": "groceries", "amount": -50.0, "memo": ""}])
    split = config.SPLITS_PATH.read_text(encoding="utf-8")
    config.RECEIPTS_PATH.write_text("wrong,first,line\n", encoding="utf-8")
    page = app()
    select(page, "r1", "groceries")
    page.session_state["itemize_items_r1_0"] = {
        "edited_rows": {0: {"category": "shopping"}}, "added_rows": [], "deleted_rows": []}
    page.run()
    buttons(page, "Save itemized")[0].click().run()
    assert not page.exception
    assert any("the first line must name the columns" in error.value for error in page.error)
    assert config.SPLITS_PATH.read_text(encoding="utf-8") == split


def test_stop_itemizing_removes_the_split_and_the_receipt_and_keeps_the_attachment_file():
    start()
    name = actions.save_attachment("r1", "till.pdf", b"%PDF made up")
    actions.save_typed_receipt("r1", [{"name": "Nails", "amount": 50.0}], attachment=name)
    page = app()
    select(page, "r1", "groceries")
    buttons(page, "Stop itemizing")[0].click().run()
    assert not page.exception
    assert receipts.read_typed() == {}
    assert actions.split_lines_spent("r1") == []
    assert [line[3] for line in lines_of()] == ["rules"]
    assert (config.RECEIPTS_DIR / name).is_file()  # the user's file is never deleted
    assert not page.get("download_button")  # but it is no longer offered


def test_an_attachment_is_saved_with_the_receipt_and_offered_from_the_row():
    start()
    page = app()
    select(page)
    fill_receipt(page)
    [uploader] = [box for box in page.main.get("file_uploader")]
    assert set(uploader.proto.type) >= {".pdf", ".png", ".jpg", ".jpeg", ".heic"}
    assert ".exe" not in list(uploader.proto.type)
    uploader.set_value(("till.pdf", b"%PDF made up", "application/pdf"))
    page.run()
    buttons(page, "Save receipt")[0].click().run()
    assert not page.exception
    [kept] = list(config.RECEIPTS_DIR.iterdir())
    assert kept.read_bytes() == b"%PDF made up" and kept.name.endswith("till.pdf")
    assert any(line["attachment"] == kept.name for line in receipts.read_typed()["r1"])
    select(page, "r1", "dining")  # reopen the row
    [offer] = page.get("download_button")
    assert offer.label == "Open the attached receipt"


def amazon_zip() -> bytes:
    header = ["Order ID", "Order Date", "Ship Date", "Product Name", "Quantity", "Unit Price", "Unit Price Tax",
              "Shipping Charge", "Total Discounts", "Shipment Item Subtotal", "Shipment Item Subtotal Tax",
              "Total Owed", "Payment Instrument Type", "Order Status", "Carrier Name & Tracking Number"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    for name, price in (("ZORBLAT WIDGET ALPHA", "10.00"), ("GLORP GADGET BETA", "20.00")):
        writer.writerow(["111-0000001-0000001", "2026-10-02", "2026-10-04", name, 1, price, "0.00", "0.00", "0.00", price,
                         "0.00", price, "Visa - 0000", "Closed", "TBA111"])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Retail.OrderHistory.1/Retail.OrderHistory.1.csv", out.getvalue())
    return buffer.getvalue()


def amazon_row():
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    store_rows(("c1", "amex", "2026-10-06", -30.0, "AMAZON.COM*AB12 AMZN.COM/BILL WA", "uncategorized"))
    results = actions.import_files([actions.save_upload("history.zip", amazon_zip())])
    assert "error" not in results[0], results


def test_an_amazon_matched_row_shows_its_items_read_only_and_a_split_overrides_them():
    amazon_row()
    assert queries.line_items(MONTH, "shopping")["source"].tolist() == ["receipt", "receipt"]
    page = app()
    select(page, "c1")
    assert any(text.value.startswith("**Receipt**: Amazon order of 2026-10-02, $30.00") for text in page.markdown)
    assert any("overrides this receipt" in caption.value for caption in page.caption)
    frames = [frame.value for frame in page.dataframe if "memo" in frame.value.columns and "name" in frame.value.columns]
    assert sorted(frames[0]["name"]) == ["GLORP GADGET BETA", "ZORBLAT WIDGET ALPHA"]
    assert round(frames[0]["amount"].sum(), 2) == 30.0
    assert not page.checkbox  # no From a receipt: an imported receipt isn't edited by hand
    assert not buttons(page, "Stop itemizing")
    page.session_state["itemize_items_c1_0"] = {
        "edited_rows": {0: {"category": "groceries", "amount": 12.0}},
        "added_rows": [{"category": "shopping", "amount": 18.0, "memo": ""}], "deleted_rows": []}
    page.run()
    buttons(page, "Save itemized")[0].click().run()
    assert not page.exception
    assert {source for *_, source in lines_of("c1")} == {"splits"}


def test_the_page_renders_with_receipts_in_both_modes():
    start()
    actions.save_typed_receipt("r1", [{"name": "Nails", "amount": 50.0}])
    amazon_row()
    page = app()
    select(page, "r1", "groceries")
    assert not page.exception
    page.run()
    assert not page.exception
    page.session_state["mode"] = "Finance"
    page.run()
    assert not page.exception


def test_the_panel_opens_with_a_receipts_csv_in_windows_encoding():
    start()
    broken = "id,line,kind,name,quantity,amount\nr1,1,item,CAFÉ,1,50.00\n".encode("cp1252")
    config.RECEIPTS_PATH.write_bytes(broken)
    page = app()
    select(page)
    page.session_state["itemize_items_r1_0"] = {
        "edited_rows": {0: {"amount": 20.0}}, "added_rows": [{"category": "dining", "amount": 30.0}], "deleted_rows": []}
    page.run()
    buttons(page, "Save itemized")[0].click().run()
    assert not page.exception
    assert any("receipts.csv isn't saved as UTF-8" in error.value for error in page.error)
    assert config.RECEIPTS_PATH.read_bytes() == broken and not config.SPLITS_PATH.exists()
