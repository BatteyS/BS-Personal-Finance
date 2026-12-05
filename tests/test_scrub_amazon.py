"""Tests for scrub.py's Amazon order-history support, on made-up orders. Nothing here is real data."""

import csv
import io
import zipfile

import pytest

import scrub

HEADER = (
    "Order ID,Order Date,Ship Date,Product Name,Quantity,Unit Price,Unit Price Tax,Shipping Charge,"
    "Total Discounts,Shipment Item Subtotal,Shipment Item Subtotal Tax,Total Owed,Payment Instrument Type,"
    "Order Status,Carrier Name & Tracking Number,Shipping Address,Billing Address,Gift Message,Gift Sender Name"
)
ROWS = [
    '111-2223334-5556667,2026-10-01,2026-10-02,Acme Widget Deluxe,2,12.40,1.02,0,0,24.80,2.04,26.84,'
    'Visa - 1234,Shipped,TBA123456789,1 Test St,2 Test Ave,Happy birthday,Jane Example',
    '111-2223334-5556667,2026-10-01,2026-10-02,Gadget Cable,1,7.60,0.60,0,-1.00,7.60,0.60,7.20,'
    'Visa - 1234,Shipped,TBA123456789,1 Test St,2 Test Ave,,',
    '222-3334445-6667778,2026-10-05,2026-10-06,acme  widget deluxe,1,12.40,1.02,5.99,0,12.40,1.02,19.41,'
    'Amazon Gift Card,Shipped,TBA999,1 Test St,2 Test Ave,,',
    '333-4445556-7778889,2026-10-07,,Checking Thing,1,3.00,0.20,0,0,3.00,0.20,3.20,'
    'Pay by Bank Account - Checking,Cancelled,,1 Test St,2 Test Ave,,',
]
TEXT = HEADER + "\n" + "\n".join(ROWS) + "\n"
SECRETS = ["Widget", "Gadget", "Jane Example", "Test St", "TBA123", "1234", "111-2223334", "Happy birthday"]


def parse(text):
    return list(csv.DictReader(io.StringIO(text)))


def test_amazon_text_is_recognized_and_scrubbed():
    out, counts = scrub.scrub_text(TEXT, [], 1, {})
    rows = parse(out)
    assert len(rows) == 4 and counts["data rows"] == 4
    header = list(rows[0])
    for gone in ("Carrier Name & Tracking Number", "Shipping Address", "Billing Address", "Gift Message",
                 "Gift Sender Name"):
        assert gone not in header
    assert counts["columns dropped"] == 5
    assert "Payment Instrument Type" in header
    assert [r["Payment Instrument Type"] for r in rows] == ["CARD", "CARD", "OTHER", "BANK"]
    for secret in SECRETS:
        assert secret not in out
    assert counts["items renamed"] == 4


def test_same_product_gets_same_item_number_and_new_ones_new():
    rows = parse(scrub.scrub_text(TEXT, [], 1, {})[0])
    names = [r["Product Name"] for r in rows]
    assert names[0] == names[2] == "ITEM 1"  # case and spacing do not matter
    assert names[1] == "ITEM 2" and names[3] == "ITEM 3"


def test_order_ids_keep_shape_and_still_group():
    rows = parse(scrub.scrub_text(TEXT, [], 1, {})[0])
    ids = [r["Order ID"] for r in rows]
    assert ids[0] == ids[1] and len({ids[0], ids[2], ids[3]}) == 3
    for order_id in ids:
        assert len(order_id) == 19 and order_id[3] == "-" and order_id[11] == "-"
        assert order_id.replace("-", "").isdigit()


def test_amounts_are_rounded_and_dates_and_status_kept():
    row = parse(scrub.scrub_text(TEXT, [], 1, {})[0])[0]
    assert row["Unit Price"] == "12.00" and row["Total Owed"] == "27.00"
    assert row["Order Date"] == "2026-10-01" and row["Order Status"] == "Shipped" and row["Quantity"] == "2"
    assert row["Unit Price Tax"] == "1.00" and row["Shipping Charge"] == "0"


def test_keep_items_keeps_product_names():
    out, counts = scrub.scrub_text(TEXT, [], 1, {}, keep_items=True)
    assert "Acme Widget Deluxe" in out and counts["items renamed"] == 0


def test_missing_required_column_is_refused():
    text = "Order ID,Product Name,Total Owed\n111-2223334-5556667,X,1.00\n"
    with pytest.raises(ValueError, match="order date"):
        scrub.scrub_text(text, [], 1, {})


def test_header_with_no_rows_is_refused():
    with pytest.raises(ValueError, match="no data rows"):
        scrub.scrub_text(HEADER + "\n", [], 1, {})


def test_plain_file_gets_scrubbed_output_named_after_it(tmp_path):
    source = tmp_path / "Retail.OrderHistory.1.csv"
    source.write_text(TEXT, encoding="utf-8")
    target, counts = scrub.scrub_file(source, tmp_path / "out", [], 1, {})
    assert target.name == "Retail.OrderHistory.1.scrubbed.csv" and counts["data rows"] == 4


def test_misnamed_order_history_is_refused_with_reason(tmp_path):
    source = tmp_path / "Retail.OrderHistory.2.csv"
    source.write_text("Foo,Bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Amazon order history"):
        scrub.scrub_file(source, tmp_path / "out", [], 1, {})


def make_zip(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Your Orders/Retail.OrderHistory.1/Retail.OrderHistory.1.csv", TEXT)
        archive.writestr("Retail.OrderHistory.2.csv", TEXT.replace("Acme Widget Deluxe", "Other Thing"))
        archive.writestr("Retail.CustomerReturns.1/Retail.CustomerReturns.1.csv", "Order ID,Amount\n1,2\n")
        archive.writestr("Address Book/addresses.csv", "Name,Address\nJane Example,1 Test St\n")


def test_zip_members_are_scrubbed_in_memory_and_others_ignored(tmp_path):
    archive = tmp_path / "Your Orders.zip"
    make_zip(archive)
    out_dir = tmp_path / "out"
    results = scrub.scrub_zip(archive, out_dir, [], 1, {})
    assert sorted(p.name for p, _ in results) == [
        "Retail.OrderHistory.1.scrubbed.csv", "Retail.OrderHistory.2.scrubbed.csv",
    ]
    assert sorted(p.name for p in out_dir.iterdir()) == sorted(p.name for p, _ in results)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Your Orders.zip", "out"]  # nothing extracted
    assert all(counts["data rows"] == 4 for _, counts in results)


def test_zip_shares_item_and_order_stand_ins_across_members(tmp_path):
    archive = tmp_path / "o.zip"
    make_zip(archive)
    results = scrub.scrub_zip(archive, tmp_path / "out", [], 1, {})
    first, second = (parse(p.read_text(encoding="utf-8")) for p, _ in results)
    assert first[0]["Order ID"] == second[0]["Order ID"]
    assert first[1]["Product Name"] == second[1]["Product Name"]
    assert first[0]["Product Name"] != second[0]["Product Name"]


def test_zip_without_order_history_or_not_a_zip_is_refused(tmp_path):
    empty = tmp_path / "e.zip"
    with zipfile.ZipFile(empty, "w") as archive:
        archive.writestr("notes.txt", "hi")
    with pytest.raises(ValueError, match="no Retail.OrderHistory"):
        scrub.scrub_zip(empty, tmp_path / "out", [], 1, {})
    bad = tmp_path / "b.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="not a readable zip"):
        scrub.scrub_zip(bad, tmp_path / "out", [], 1, {})


def test_zip_will_not_overwrite_without_force(tmp_path):
    archive = tmp_path / "o.zip"
    make_zip(archive)
    scrub.scrub_zip(archive, tmp_path / "out", [], 1, {})
    with pytest.raises(ValueError, match="already exists"):
        scrub.scrub_zip(archive, tmp_path / "out", [], 1, {})
    scrub.scrub_zip(archive, tmp_path / "out", [], 1, {}, force=True)


def test_cli_prints_amazon_counts_never_values(tmp_path, capsys):
    archive = tmp_path / "o.zip"
    make_zip(archive)
    assert scrub.main([str(archive), "--out", str(tmp_path / "out")]) == 0
    printed = capsys.readouterr().out
    assert "items renamed" in printed and "columns dropped" in printed
    for secret in SECRETS:
        assert secret not in printed


def test_cli_keep_items_flag(tmp_path):
    source = tmp_path / "Retail.OrderHistory.1.csv"
    source.write_text(TEXT, encoding="utf-8")
    assert scrub.main([str(source), "--out", str(tmp_path / "out"), "--keep-items"]) == 0
    assert "Acme Widget Deluxe" in (tmp_path / "out" / "Retail.OrderHistory.1.scrubbed.csv").read_text(encoding="utf-8")


def test_a_gift_certificate_card_is_other_not_a_card():
    assert scrub.payment_class("Gift Certificate/Card") == "OTHER"
    assert scrub.payment_class("Visa - 1234 and Gift Certificate/Card") == "CARD"


def test_columns_that_name_the_product_another_way_are_dropped():
    text = ("Order ID,Order Date,ASIN,Product Name,Quantity,Unit Price,Total Owed,Item Serial Number\n"
            "111-2223334-5556667,2026-10-01,B000MADEUP,Acme Widget Deluxe,1,12.40,13.42,SN-MADEUP-77\n")
    out, counts = scrub.scrub_text(text, [], 1, {})
    assert list(parse(out)[0]) == ["Order ID", "Order Date", "Product Name", "Quantity", "Unit Price", "Total Owed"]
    assert counts["columns dropped"] == 2 and "MADEUP" not in out and "Widget" not in out
