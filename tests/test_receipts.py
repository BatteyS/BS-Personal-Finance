"""receipts.py: pure functions, on made-up orders."""

import csv
import io
import zipfile

import pytest

import config
import receipts
from categorize import RulesError
from formats import FormatsError

HEADER = ["Order ID", "Order Date", "Ship Date", "Product Name", "Quantity", "Unit Price", "Unit Price Tax",
          "Shipping Charge", "Total Discounts", "Shipment Item Subtotal", "Shipment Item Subtotal Tax",
          "Total Owed", "Payment Instrument Type", "Order Status", "Carrier Name & Tracking Number",
          "Shipping Address", "Gift Message"]


def amazon_csv(*rows, header=HEADER) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


def line(order, ordered, shipped, name, qty, unit, owed, pay="Visa - 0000", status="Closed", track="TBA111"):
    return [order, ordered, shipped, name, qty, unit, "0.00", "0.00", "0.00", unit, "0.00", owed, pay, status,
            track, "1 Made Up Rd", ""]


def groups_of(*rows):
    items = receipts.parse_amazon(amazon_csv(*rows), "test.csv")
    return receipts.charge_groups(items, receipts.AMAZON_SOURCE)


def cand(row_id, day, cents):
    return {"id": row_id, "date": day, "cents": cents}


# ---------------------------------------------------------------- spreading

def test_spread_rounding_lands_on_the_charge_to_the_cent():
    # 3.33 + 3.33 + 3.34 = 10.00, with odd tax and shipping: 10.00 + 0.83 + 1.01 = 11.84
    result = receipts.spread([333, 333, 334], 1184)
    assert sum(result) == 1184
    assert result[2] >= result[0]


def test_spread_negative_adjustment_and_free_items():
    assert sum(receipts.spread([1000, 500], 1200)) == 1200  # a discount bigger than tax and shipping
    assert receipts.spread([0, 0, 0], 100) == [34, 33, 33]
    assert receipts.spread([], 0) == []
    with pytest.raises(ValueError):
        receipts.spread([], 5)


def test_spread_is_exact_for_many_shapes():
    for subtotals in ([1], [1, 1, 1], [999, 1, 1], [5, 7, 11, 13]):
        for total in (0, 1, 99, 1234, 99999):
            assert sum(receipts.spread(subtotals, total)) == total


def test_quantity_memo_uses_the_multiplication_sign():
    assert receipts.memo(3) == "×3"
    assert receipts.memo(1) == ""


# ---------------------------------------------------------------- Amazon

def test_read_amazon_items_in_cents_with_hashed_tracking(tmp_path):
    path = tmp_path / "orders.csv"
    path.write_text(amazon_csv(line("111-1", "2026-10-01T08:00:00Z", "2026-10-02T09:00:00Z", "Widget", "3", "3.33", "11.84")),
                    encoding="utf-8")
    (item,) = receipts.read_amazon(path)
    assert item["subtotal"] == 999 and item["quantity"] == 3 and item["total_owed"] == 1184
    assert item["order_date"] == "2026-10-01" and item["ship_date"] == "2026-10-02"
    assert item["pay"] == "card" and "TBA111" not in str(item.values()) and len(item["tracking"]) == 12


def test_scrubbed_form_without_tracking_or_with_class_payment(tmp_path):
    header = [name for name in HEADER if name not in ("Carrier Name & Tracking Number", "Shipping Address", "Gift Message")]
    rows = [["1", "2026-10-01", "2026-10-02", "ITEM 1", "1", "5.00", "0", "0", "0", "5.00", "0", "5.00", "OTHER", "Closed"],
            ["2", "2026-10-01", "2026-10-02", "ITEM 2", "1", "6.00", "0", "0", "0", "6.00", "0", "6.00", "BANK", "Closed"]]
    path = tmp_path / "scrubbed.csv"
    path.write_text(amazon_csv(*rows, header=header), encoding="utf-8")
    items = receipts.read_amazon(path)
    assert [item["pay"] for item in items] == ["other", "bank"] and items[0]["tracking"] == ""


def test_payment_classes():
    assert receipts.payment_class("Visa - 1234") == "card"
    assert receipts.payment_class("Gift Card") == "other"
    assert receipts.payment_class("Pay with Points") == "other"
    assert receipts.payment_class("Bank account") == "bank"
    assert receipts.payment_class("") == "card"


def test_a_gift_certificate_card_is_a_gift_card_not_a_card():
    assert receipts.payment_class("Gift Certificate/Card") == "other"
    assert receipts.payment_class("Visa - 1234 and Gift Certificate/Card") == "card"


def test_missing_column_is_refused_without_product_names(tmp_path):
    header = [name for name in HEADER if name != "Total Owed"]
    path = tmp_path / "bad.csv"
    path.write_text(amazon_csv(["1", "2026-10-01", "", "SECRET MEDICINE", "1", "5.00"], header=header), encoding="utf-8")
    assert not receipts.is_amazon_header(header)
    with pytest.raises(receipts.ReceiptError) as error:
        receipts.read_amazon(path)
    assert "Total Owed" in str(error.value) and "SECRET" not in str(error.value)


def test_bad_row_is_refused_without_the_product_name(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text(amazon_csv(line("1", "2026-10-01", "", "SECRET MEDICINE", "1", "abc", "5.00")), encoding="utf-8")
    with pytest.raises(receipts.ReceiptError) as error:
        receipts.read_amazon(path)
    assert "SECRET" not in str(error.value) and "row 2" in str(error.value)


def test_zip_reads_only_order_history_members_in_memory(tmp_path):
    path = tmp_path / "data.zip"
    good = amazon_csv(line("1", "2026-10-01", "2026-10-02", "Widget", "1", "5.00", "5.00"))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Your Orders/Retail.OrderHistory.1/Retail.OrderHistory.1.CSV", good)
        archive.writestr("Your Orders/Retail.OrdersReturned.1/Retail.OrdersReturned.1.csv", "Order ID,Reason\n9,Broke\n")
        archive.writestr("Your Orders/notes.txt", "hello")
    before = sorted(p.name for p in tmp_path.iterdir())
    items = receipts.read_amazon(path)
    assert [item["order_id"] for item in items] == ["1"]
    assert sorted(p.name for p in tmp_path.iterdir()) == before  # nothing extracted


def test_zip_without_order_history_is_refused(tmp_path):
    path = tmp_path / "data.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("other.csv", "a,b\n1,2\n")
    with pytest.raises(receipts.ReceiptError):
        receipts.read_amazon(path)


# ---------------------------------------------------------------- charge groups and matching

TWO_SHIPMENTS = [
    line("111-1", "2026-10-01", "2026-10-02", "Alpha", "1", "10.00", "10.80", track="TBA1"),
    line("111-1", "2026-10-01", "2026-10-04", "Beta", "1", "20.00", "21.60", track="TBA2"),
]


def test_one_order_in_two_shipments_matches_two_charges():
    groups = groups_of(*TWO_SHIPMENTS)
    assert len(groups) == 2 and {g["total"] for g in groups} == {1080, 2160}
    result = receipts.match_groups(groups, [cand("a", "2026-10-03", 1080), cand("b", "2026-10-05", 2160)])
    assert sorted(result.matched.values()) == ["a", "b"] and not result.unmatched and not result.paid_other_way


def test_order_that_only_matches_as_a_whole():
    groups = groups_of(*TWO_SHIPMENTS)
    result = receipts.match_groups(groups, [cand("one", "2026-10-06", 3240)])
    assert result.matched == {"amazon:111-1": "one"} and not result.unmatched
    lines = receipts.group_lines(result.groups["amazon:111-1"])
    assert sum(entry["cents"] for entry in lines) == 3240 and len(lines) == 2


def test_unmatched_group_is_reported():
    result = receipts.match_groups(groups_of(*TWO_SHIPMENTS), [cand("a", "2026-10-03", 1080)])
    assert len(result.matched) == 1 and len(result.unmatched) == 1


def test_gift_card_order_is_paid_another_way():
    groups = groups_of(line("222-2", "2026-10-01", "2026-10-02", "Gift thing", "1", "9.00", "9.00", pay="Gift Card"))
    result = receipts.match_groups(groups, [cand("x", "2026-10-03", 900)])
    assert result.paid_other_way == [groups[0]["key"]] and not result.matched and not result.unmatched


def test_cancelled_orders_are_skipped():
    assert groups_of(line("3", "2026-10-01", "", "Nope", "1", "9.00", "9.00", status="Cancelled")) == []


def test_window_edges_and_order_date_fallback():
    groups = groups_of(line("4", "2026-10-01", "", "Unshipped", "1", "9.00", "9.00", track=""))
    assert groups[0]["ref_dates"] == ("2026-10-01",)
    inside = receipts.match_groups(groups, [cand("late", "2026-10-08", 900)])
    assert inside.matched
    outside = receipts.match_groups(groups, [cand("late", "2026-10-09", 900), cand("early", "2026-09-30", 900)])
    assert not outside.matched and outside.unmatched


def test_tie_breaking_is_deterministic_and_one_to_one():
    groups = groups_of(line("5", "2026-10-01", "2026-10-02", "One", "1", "9.00", "9.00", track="A"),
                       line("6", "2026-10-01", "2026-10-02", "Two", "1", "9.00", "9.00", track="B"))
    # Same cents for both groups: order id breaks the tie among groups, gap then date then id among rows.
    rows = [cand("z", "2026-10-03", 900), cand("y", "2026-10-03", 900), cand("w", "2026-10-06", 900)]
    first = receipts.match_groups(groups, rows)
    again = receipts.match_groups(list(reversed(groups)), list(reversed(rows)))
    assert first.matched == again.matched == {"amazon:5:2026-10-02:" + groups[0]["items"][0]["tracking"]: "y",
                                              "amazon:6:2026-10-02:" + groups[1]["items"][0]["tracking"]: "z"}


def test_discount_is_spread_and_lands_on_the_charge():
    groups = groups_of(
        line("7", "2026-10-01", "2026-10-02", "A", "1", "10.00", "8.00"),
        line("7", "2026-10-01", "2026-10-02", "B", "2", "5.00", "9.00"))
    (group,) = groups
    assert group["total"] == 1700 and group["subtotal"] == 2000
    lines = receipts.group_lines(group)
    assert sum(entry["cents"] for entry in lines) == 1700
    assert [entry["memo"] for entry in lines] == ["", "×2"]


def test_three_items_with_odd_tax_land_to_the_cent():
    (group,) = groups_of(
        line("8", "2026-10-01", "2026-10-02", "A", "1", "3.33", "4.12"),
        line("8", "2026-10-01", "2026-10-02", "B", "1", "3.33", "4.12"),
        line("8", "2026-10-01", "2026-10-02", "C", "1", "3.34", "4.13"))
    assert sum(entry["cents"] for entry in receipts.group_lines(group)) == group["total"] == 1237


def test_dedupe_across_files_later_wins_and_same_zip_twice_is_stable():
    old = groups_of(line("9", "2026-10-01", "", "Item", "1", "9.00", "9.00", track=""))  # not yet shipped
    new = groups_of(line("9", "2026-10-01", "2026-10-02", "Item", "1", "9.00", "9.00", track="T"),
                    line("10", "2026-10-03", "2026-10-04", "Other", "1", "4.00", "4.00", track="U"))
    merged = receipts.dedupe_groups([old, new])
    assert sorted(g["order_id"] for g in merged) == ["10", "9"] and len(merged) == 2
    assert [g["ship_date"] for g in merged if g["order_id"] == "9"] == ["2026-10-02"]
    assert len(receipts.dedupe_groups([new, new])) == 2
    rows = [cand("r", "2026-10-03", 900)]
    assert receipts.match_groups(receipts.dedupe_groups([new, new]), rows).matched == \
        receipts.match_groups(receipts.dedupe_groups([new]), rows).matched


def test_whole_orders_merges_by_order():
    (order,) = receipts.whole_orders(groups_of(*TWO_SHIPMENTS))
    assert order["key"] == "amazon:111-1" and order["total"] == 3240 and len(order["items"]) == 2


def test_candidate_rows_filters(monkeypatch):
    rows = [
        {"id": 1, "kind": "credit", "category": "shopping", "amount": -10.8, "date": "2026-10-03", "description": "AMAZON MKTPL*AB12"},
        {"id": 2, "kind": "brokerage", "category": "shopping", "amount": -10.8, "date": "2026-10-03", "description": "AMAZON"},
        {"id": 3, "kind": "cash", "category": "transfer", "amount": -10.8, "date": "2026-10-03", "description": "AMAZON"},
        {"id": 4, "kind": "cash", "category": "shopping", "amount": 10.8, "date": "2026-10-03", "description": "AMAZON REFUND"},
        {"id": 5, "kind": "cash", "category": "shopping", "amount": -10.8, "date": "2026-10-03", "description": "GROCERY TOWN"},
        {"id": 6, "account": "bofa_checking", "category": "uncategorized", "amount": -0.29, "date": "2026-10-03", "description": "amzn digital"},
    ]
    found = receipts.candidate_rows(rows, receipts.AMAZON_HINTS)
    assert [(c["id"], c["cents"]) for c in found] == [(1, 1080), (6, 29)]
    assert receipts.candidate_rows(rows, []) == []


# ---------------------------------------------------------------- taught layouts

LAYOUT_ENTRY = {"name": "Example store", "headers": ["Order No", "Order Date", "Item", "Qty", "Price", "Tax", "Order Total"],
                "hint": "example store", "order_id": "Order No", "date": "Order Date", "item": "Item",
                "amount": "Price", "spending_is": "positive", "quantity": "Qty", "tax": "Tax", "total": "Order Total"}


def test_check_receipt_layout():
    layout = receipts.check_receipt_layout(LAYOUT_ENTRY, "formats.toml, receipt layout 1")
    assert layout["hint"] == "EXAMPLE STORE" and layout["order_id"] == "order no" and layout["shipping"] is None
    for broken, text in ({**LAYOUT_ENTRY, "hint": ""}, "hint"), ({**LAYOUT_ENTRY, "item": "Nope"}, "Nope"), \
            ({**LAYOUT_ENTRY, "spending_is": "x"}, "spending_is"), ({**LAYOUT_ENTRY, "name": ""}, "name"):
        with pytest.raises(FormatsError, match=text):
            receipts.check_receipt_layout(broken, "where")


def test_read_receipt_layouts_from_formats_toml(tmp_path):
    path = tmp_path / "formats.toml"
    path.write_text('[[receipt]]\nname = "S"\nheaders = ["o", "d", "i", "a"]\nhint = "s"\norder_id = "o"\n'
                    'date = "d"\nitem = "i"\namount = "a"\nspending_is = "positive"\n', encoding="utf-8")
    assert [layout["name"] for layout in receipts.read_receipt_layouts(path)] == ["S"]
    assert receipts.read_receipt_layouts(tmp_path / "none.toml") == []


def test_read_layout_receipts_groups_the_order():
    layout = receipts.check_receipt_layout(LAYOUT_ENTRY, "x")
    rows = [["junk"], ["Order No", "Order Date", "Item", "Qty", "Price", "Tax", "Order Total"],
            ["A1", "10/5/2026", "Pen", "2", "4.00", "0.50", "9.00"],
            ["A1", "10/5/2026", "Pad", "1", "4.00", "", ""],
            ["", "", "", "", "", "", ""]]
    items = receipts.read_layout_receipts(rows, 1, layout)
    assert [item["subtotal"] for item in items] == [400, 400] and items[1]["tax"] == 50 and items[1]["total"] == 900
    (group,) = receipts.charge_groups(items, layout["name"])
    assert group["total"] == 900 and group["key"] == "Example store:A1" and group["order_date"] == "2026-10-05"
    assert sum(entry["cents"] for entry in receipts.group_lines(group)) == 900
    assert receipts.match_groups([group], [cand("c", "2026-10-06", 900)]).matched == {group["key"]: "c"}


def test_layout_total_defaults_to_items_tax_shipping_and_negative_spending():
    entry = {**LAYOUT_ENTRY, "spending_is": "negative", "total": None}
    layout = receipts.check_receipt_layout(entry, "x")
    rows = [["Order No", "Order Date", "Item", "Qty", "Price", "Tax", "Order Total"],
            ["B", "2026-10-05", "Pen", "", "-4.00", "-0.25", ""]]
    (group,) = receipts.charge_groups(receipts.read_layout_receipts(rows, 0, layout), layout["name"])
    assert group["subtotal"] == 400 and group["total"] == 425


def test_layout_bad_amount_names_the_row_not_the_item():
    layout = receipts.check_receipt_layout(LAYOUT_ENTRY, "x")
    rows = [["Order No", "Order Date", "Item", "Qty", "Price", "Tax", "Order Total"],
            ["A1", "10/5/2026", "SECRET", "1", "abc", "", ""]]
    with pytest.raises(receipts.ReceiptError) as error:
        receipts.read_layout_receipts(rows, 0, layout)
    assert "SECRET" not in str(error.value)


# ---------------------------------------------------------------- typed receipts

def test_typed_lines_sum_exactly_with_discount():
    items = [{"name": "A", "quantity": 1, "cents": 333}, {"name": "B", "quantity": 3, "cents": 333},
             {"name": "C", "quantity": 1, "cents": 334}]
    lines = receipts.typed_lines(items, tax=83, shipping=101, discount=50)
    assert sum(line["cents"] for line in lines) == 1000 + 83 + 101 - 50
    assert lines[1]["memo"] == "×3"


def test_typed_file_round_trip_keeps_unreadable_amounts(tmp_path):
    path = tmp_path / "receipts.csv"
    receipts.write_typed({"r1": [
        {"kind": "item", "name": "Pen", "quantity": 2, "cents": 450, "category": "shopping", "attachment": "r1.pdf"},
        {"kind": "tax", "name": "", "quantity": 1, "cents": 36},
        {"kind": "discount", "name": "", "cents": None, "raw_amount": "ten bucks"}]}, path)
    back = receipts.read_typed(path)["r1"]
    assert [line["kind"] for line in back] == ["item", "tax", "discount"]
    assert back[0]["cents"] == 450 and back[0]["attachment"] == "r1.pdf" and back[0]["quantity"] == 2
    assert back[2]["cents"] is None and back[2]["raw_amount"] == "ten bucks"
    receipts.write_typed(receipts.read_typed(path), path)  # rewriting keeps the odd line as typed
    assert receipts.read_typed(path)["r1"][2]["raw_amount"] == "ten bucks"
    with pytest.raises(receipts.ReceiptError):
        receipts.typed_receipt(back)


def test_typed_receipt_from_saved_lines_and_set_typed(tmp_path):
    path = tmp_path / "receipts.csv"
    receipts.set_typed("a", [{"kind": "item", "name": "X", "cents": 1000}, {"kind": "shipping", "cents": 299},
                             {"kind": "discount", "cents": 100}], path)
    receipts.set_typed("b", [{"kind": "item", "name": "Y", "cents": 500}], path)
    lines, total = receipts.typed_receipt(receipts.read_typed(path)["a"])
    assert total == 1199 and lines[0]["cents"] == 1199
    receipts.set_typed("a", [], path)
    assert list(receipts.read_typed(path)) == ["b"]
    receipts.set_typed("b", [], path)
    assert not path.exists()
    assert receipts.read_typed(path) == {}


def test_attachment_names_must_be_plain(monkeypatch, tmp_path):
    assert receipts.safe_attachment_name("scan 1.pdf")
    for bad in ("", "..", "a/b.pdf", "a\\b.pdf", "C:x.pdf"):
        assert not receipts.safe_attachment_name(bad)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert receipts.attachments_dir() == tmp_path / "receipts" and receipts.typed_path() == tmp_path / "receipts.csv"


# ---------------------------------------------------------------- item rules

def test_example_item_rules_are_valid_spending_categories():
    rules = receipts.read_item_rules(receipts.ITEM_RULES_EXAMPLE)
    assert rules and all(rule["category"] in config.spending_names() for rule in rules)


def test_item_rules_refuse_non_spending_categories(tmp_path):
    path = tmp_path / "item_rules.csv"
    path.write_text("pattern,category,match\nPAPER,income,contains\n", encoding="utf-8")
    with pytest.raises(RulesError, match="spending"):
        receipts.read_item_rules(path)


def test_ensure_item_rules_file_copies_the_example(tmp_path):
    path = receipts.ensure_item_rules_file(tmp_path / "data" / "item_rules.csv")
    assert path.read_text(encoding="utf-8") == receipts.ITEM_RULES_EXAMPLE.read_text(encoding="utf-8")


def test_item_category_first_match_wins_with_conditions_and_fallback(tmp_path):
    path = tmp_path / "item_rules.csv"
    path.write_text("pattern,category,match,account,min,max\n"
                    "PAPER TOWEL,groceries,contains,,,5\n"
                    "PAPER,shopping,contains,,,\n"
                    "^DOG,hobbies,regex,amex,,\n", encoding="utf-8")
    rules = receipts.read_item_rules(path)
    assert receipts.item_category({"name": "Paper  towels 6pk", "cents": 450}, rules, "shopping") == ("groceries", True)
    assert receipts.item_category({"name": "Paper towels 24pk", "cents": 1500}, rules, "x") == ("shopping", True)
    assert receipts.item_category({"name": "dog toy", "cents": 500, "account": "amex"}, rules, "x") == ("hobbies", True)
    assert receipts.item_category({"name": "dog toy", "cents": 500, "account": "bofa_checking"}, rules, "fb") == ("fb", False)


def test_item_key_is_four_words_without_digits():
    assert receipts.item_key("Acme  Paper Towels 12 Pack 2-Ply").split() == ["ACME", "PAPER", "TOWELS", "PACK"]
    assert receipts.item_key("  Widget 3000 ") == "WIDGET"
