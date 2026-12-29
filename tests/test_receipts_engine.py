"""Phase 7c, the engine: receipts in the database (pass 5), the transaction_lines view's receipt
branch, the import path for an Amazon zip or a taught layout, typed receipts, item rules and the
queries the page reads. Every order, row and name is made up; conftest points every data file at the
test's own folder."""

import io
import os
import sqlite3
import time
import zipfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import actions
import categorize
import config
import db
import export_public
import formats
import load
import queries
import receipts
from test_receipts import HEADER, amazon_csv

MONTH = "2026-10"
AMAZON_ROW = "AMAZON.COM*AB12 AMZN.COM/BILL WA"
RULES = "pattern,category,match\nCOSTCO,groceries,contains\nAMAZON,shopping,contains\nPAYROLL,income,contains\n"
NO_ITEM_RULES = "pattern,category,match\nZZZZ NO SUCH ITEM,shopping,contains\n"


@pytest.fixture(autouse=True)
def data_folder():
    config.RULES_PATH.write_text(RULES, encoding="utf-8")
    config.ITEM_RULES_PATH.write_text(NO_ITEM_RULES, encoding="utf-8")


# ---------------------------------------------------------------- builders

def line(order, ordered, shipped, name, unit, owed, qty=1, pay="Visa - 0000", status="Closed", track="TBA111"):
    return [order, ordered, shipped, name, qty, unit, "0.00", "0.00", "0.00", unit, "0.00", owed, pay, status,
            track, "1 Made Up Rd", ""]


def zip_bytes(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return buffer.getvalue()


CLOCK = {"now": datetime(2026, 12, 1, 9, 0, 0)}


def upload(name: str, data: bytes) -> Path:
    """Keep an upload as the page does, each a minute after the last, so files sort in the order saved."""
    CLOCK["now"] += timedelta(minutes=1)
    return actions.save_upload(name, data, now=CLOCK["now"])


def import_amazon(*rows, name="history.zip") -> dict:
    """Upload an Amazon order-history zip holding these rows and import it; returns its one result."""
    members = {"Your Orders/Retail.OrderHistory.1/Retail.OrderHistory.1.csv": amazon_csv(*rows),
               "Your Orders/Retail.CartItems.1.csv": "Ignored,Columns\n1,2\n"}
    results = actions.import_files([upload(name, zip_bytes(members))])
    assert len(results) == 1, results
    return results[0]


def rows(*entries: tuple) -> None:
    """Store (id, account, date, amount, description, category) rows."""
    with closing(db.connect()) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'test')", [(*entry, entry[2][:7]) for entry in entries])
    actions.rerun_rules()


def charge(row_id, day, amount, account="amex", description=AMAZON_ROW):
    return (row_id, account, day, amount, description, "uncategorized")


def lines_of(row_id: str) -> list[tuple]:
    """(source, category, amount) of a row's lines in transaction_lines."""
    with closing(db.connect()) as connection:
        return connection.execute("SELECT source, category, amount FROM transaction_lines WHERE id = ? ORDER BY line",
                                  (row_id,)).fetchall()


def row_sum_cents(row_id: str) -> int:
    with closing(db.connect()) as connection:
        [(total,)] = connection.execute("SELECT SUM(ROUND(amount * 100)) FROM transaction_lines WHERE id = ?", (row_id,))
    return int(total)


def summary() -> dict:
    return queries.receipt_problems()


def problems_of(*kinds: str) -> list[dict]:
    return [entry for entry in summary()["problems"] if entry["kind"] in kinds]


def write_item_rules(*rules: tuple) -> None:
    config.ITEM_RULES_PATH.write_text("pattern,category,match\n" + "".join(",".join(rule) + "\n" for rule in rules),
                                      encoding="utf-8")


def write_splits(*split_lines: tuple) -> None:
    text = "id,line,category,amount,memo\n" + "".join(",".join(str(part) for part in entry) + "\n" for entry in split_lines)
    config.SPLITS_PATH.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- matching and spreading

def test_an_order_in_two_shipments_matches_two_charges():
    rows(charge("c1", "2026-10-04", -10.00), charge("c2", "2026-10-07", -20.00),
         ("pay", "bofa_checking", "2026-10-01", 500.0, "PAYROLL", "uncategorized"))
    write_item_rules(("WIDGET", "hobbies", "contains"))
    result = import_amazon(line("111-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00", track="T1"),
                           line("111-A", "2026-10-01", "2026-10-06", "GARDEN HOSE", "20.00", "20.00", track="T2"))
    assert (result["institution"], result["rows_read"], result["rows_new"], result["rows_duplicate"]) == ("amazon", 2, 2, 0)
    found = summary()
    assert found["matched"] == 2 and found["unmatched"] == [] and found["paid_other_way"] == 0
    assert lines_of("c1") == [("receipt", "hobbies", -10.0)]
    assert lines_of("c2") == [("receipt", "shopping", -20.0)]  # no item rule: the row's own category
    assert queries.spending_by_category(MONTH).set_index("category")["amount"].to_dict() == {"hobbies": 10.0, "shopping": 20.0}


def test_an_order_that_only_matches_as_a_whole_is_tried_as_one_charge():
    rows(charge("c1", "2026-10-06", -32.40))
    import_amazon(line("222-B", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.80", track="T1"),
                  line("222-B", "2026-10-01", "2026-10-05", "GARDEN HOSE", "20.00", "21.60", track="T2"))
    found = summary()
    assert found["matched"] == 1 and found["unmatched"] == []
    assert [entry[2] for entry in lines_of("c1")] == [-10.8, -21.6]
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT group_key, matched_id FROM receipts").fetchall() == [("amazon:222-B", "c1")]


def test_a_gift_card_order_is_paid_another_way_and_not_a_problem():
    rows(charge("c1", "2026-10-04", -12.00))
    import_amazon(line("333-C", "2026-10-01", "2026-10-03", "BLUE WIDGET", "12.00", "12.00", pay="Gift Card"),
                  line("444-D", "2026-10-01", "2026-10-03", "GARDEN HOSE", "9.99", "9.99"))
    found = summary()
    assert found["paid_other_way"] == 1 and found["matched"] == 0
    # The card-paid order with no charge is listed by its dates and total, and nothing else.
    assert found["unmatched"] == [{"order_date": "2026-10-01", "ship_date": "2026-10-03", "total": 9.99}]
    assert lines_of("c1") == [("rules", "shopping", -12.0)]  # a gift card order never matched the 12.00 charge


def test_rounding_lands_on_the_charge_to_the_cent_through_the_view():
    rows(charge("c1", "2026-10-04", -11.84))
    # 3.33 + 3.33 + 3.34 = 10.00 of items, 1.84 of tax and shipping, owed 4.00 + 4.00 + 3.84.
    import_amazon(line("555-E", "2026-10-01", "2026-10-03", "ITEM ONE", "3.33", "4.00"),
                  line("555-E", "2026-10-01", "2026-10-03", "ITEM TWO", "3.33", "4.00"),
                  line("555-E", "2026-10-01", "2026-10-03", "ITEM THREE", "3.34", "3.84"))
    assert row_sum_cents("c1") == -1184
    amounts = [entry[2] for entry in lines_of("c1")]
    assert len(amounts) == 3 and all(round(amount * 100) == amount * 100 for amount in amounts)
    assert queries.spending_by_category(MONTH)["amount"].sum() == 11.84


def test_quantity_goes_on_the_memo_with_the_multiplication_sign():
    rows(charge("c1", "2026-10-04", -15.00))
    import_amazon(line("666-F", "2026-10-01", "2026-10-03", "AA BATTERIES", "5.00", "15.00", qty=3))
    assert queries.receipt_lines("c1")["memo"].tolist() == ["×3"]


# ---------------------------------------------------------------- precedence

def test_splits_csv_beats_a_receipt_which_beats_the_rules():
    rows(charge("c1", "2026-10-04", -30.00), charge("plain", "2026-10-05", -8.00, description="AMAZON PRIME"))
    write_item_rules(("WIDGET", "hobbies", "contains"))
    import_amazon(line("777-G", "2026-10-01", "2026-10-03", "BLUE WIDGET", "30.00", "30.00"))
    assert [entry[0] for entry in lines_of("c1")] == ["receipt"]
    assert [entry[0] for entry in lines_of("plain")] == ["rules"]
    write_splits(("c1", 1, "groceries", -10.00, ""), ("c1", 2, "dining", -20.00, ""))
    actions.rerun_rules()
    assert lines_of("c1") == [("splits", "groceries", -10.0), ("splits", "dining", -20.0)]
    assert row_sum_cents("c1") == -3000
    # The receipt is still matched, but its items aren't written for a row a split has.
    assert summary()["matched"] == 1 and queries.receipt("c1") is None
    actions.stop_itemizing("c1")  # the split goes: the receipt is the row's again
    assert [entry[0] for entry in lines_of("c1")] == ["receipt"] and queries.receipt("c1")["kind"] == "imported"


def test_a_typed_receipt_replaces_a_split_and_a_split_replaces_a_typed_receipt():
    rows(charge("t1", "2026-10-04", -25.00, description="CORNER STORE"))
    actions.save_split("t1", [{"category": "groceries", "amount": -10.0, "memo": ""},
                              {"category": "dining", "amount": -15.0, "memo": ""}])
    assert [entry[0] for entry in lines_of("t1")] == ["splits", "splits"]
    actions.save_typed_receipt("t1", [{"name": "MILK", "amount": "10.00", "category": "groceries"},
                                      {"name": "SNACKS", "amount": "12.00"}], tax="3.00")
    assert categorize.read_splits() == {}  # the split went
    assert [entry[0] for entry in lines_of("t1")] == ["receipt", "receipt"]
    assert row_sum_cents("t1") == -2500
    assert queries.receipt("t1")["kind"] == "typed"
    actions.save_split("t1", [{"category": "dining", "amount": -25.0, "memo": ""}])
    assert receipts.read_typed() == {}  # the typed receipt went
    assert lines_of("t1") == [("splits", "dining", -25.0)]


def test_stop_itemizing_removes_both_and_keeps_the_attachment_file():
    rows(charge("t1", "2026-10-04", -25.00, description="CORNER STORE"))
    name = actions.save_attachment("t1", "scan 1.pdf", b"%PDF made up")
    actions.save_typed_receipt("t1", [{"name": "MILK", "amount": "25.00"}], attachment=name)
    assert queries.receipt("t1")["file"] == name
    actions.stop_itemizing("t1")
    assert receipts.read_typed() == {} and categorize.read_splits() == {}
    assert lines_of("t1") == [("rules", "uncategorized", -25.0)]
    assert (config.RECEIPTS_DIR / name).read_bytes() == b"%PDF made up"


def test_an_attachment_is_saved_under_a_safe_name_and_never_overwrites():
    first = actions.save_attachment("abc123", "../../evil name.PDF", b"one")
    second = actions.save_attachment("abc123", "../../evil name.PDF", b"two")
    assert first != second and receipts.safe_attachment_name(first) and receipts.safe_attachment_name(second)
    assert (config.RECEIPTS_DIR / first).read_bytes() == b"one" and (config.RECEIPTS_DIR / second).read_bytes() == b"two"
    assert sorted(path.name for path in config.RECEIPTS_DIR.iterdir()) == sorted([first, second])
    with pytest.raises(ValueError):
        actions.save_attachment("abc123", "run.exe", b"x")


def test_a_typed_receipt_that_doesnt_add_up_is_refused_and_changes_nothing():
    rows(charge("t1", "2026-10-04", -25.00, description="CORNER STORE"))
    with pytest.raises(receipts.ReceiptError, match="add up"):
        actions.save_typed_receipt("t1", [{"name": "MILK", "amount": "24.99"}])
    with pytest.raises(receipts.ReceiptError, match="spending category"):
        actions.save_typed_receipt("t1", [{"name": "MILK", "amount": "25.00", "category": "income"}])
    assert receipts.read_typed() == {}


def test_a_typed_receipt_on_a_transfer_or_a_split_row_is_listed_not_used():
    rows(("tr", "bofa_checking", "2026-10-02", -50.0, "AMERICAN EXPRESS PAYMENT", "uncategorized"),
         ("pay", "amex", "2026-10-03", 50.0, "PAYMENT THANK YOU", "uncategorized"),
         charge("s1", "2026-10-04", -20.00, description="CORNER STORE"))
    write_splits(("s1", 1, "dining", -20.0, ""))
    receipts.write_typed({
        "tr": [{"kind": "item", "name": "X", "cents": 5000, "quantity": 1}],
        "s1": [{"kind": "item", "name": "Y", "cents": 2000, "quantity": 1}],
        "gone": [{"kind": "item", "name": "Z", "cents": 100, "quantity": 1}],
        "bad": [{"kind": "item", "name": "Z", "cents": 100, "quantity": 1}]})
    actions.rerun_rules()
    problems = {entry["ref"]: entry["reason"] for entry in problems_of("typed", "category")}
    assert set(problems) == {"tr", "s1", "gone", "bad"}
    assert "transfer" in problems["tr"] and "splits.csv" in problems["s1"] and "isn't among" in problems["gone"]
    assert summary()["typed"] == 0
    assert [entry[0] for entry in lines_of("s1")] == ["splits"]


def test_a_typed_line_naming_a_category_that_is_gone_falls_back_and_is_listed():
    rows(charge("t1", "2026-10-04", -9.00, description="CORNER STORE"))
    receipts.write_typed({"t1": [{"kind": "item", "name": "TOY", "cents": 900, "quantity": 1, "category": "pets"}]})
    actions.rerun_rules()
    assert lines_of("t1") == [("receipt", "uncategorized", -9.0)]
    [problem] = problems_of("typed", "category")
    assert problem["kind"] == "category" and "'pets'" in problem["reason"] and "TOY" not in problem["reason"]


def test_the_problem_for_a_category_that_is_gone_holds_when_an_item_rule_decides():
    rows(charge("t1", "2026-10-04", -9.00, description="CORNER STORE"))
    write_item_rules(("TOY", "hobbies", "contains"))
    receipts.write_typed({"t1": [{"kind": "item", "name": "TOY", "cents": 900, "quantity": 1, "category": "pets"}]})
    actions.rerun_rules()
    assert lines_of("t1") == [("receipt", "hobbies", -9.0)]
    [problem] = problems_of("typed", "category")
    assert problem["reason"].endswith("so an item rule or the row's own category decides it")


# ---------------------------------------------------------------- no money is added

def snapshot() -> dict:
    return {"spending": queries.spending_by_category(MONTH).to_dict("list"),
            "totals": queries.income_and_spending().to_dict("list"),
            "between": queries.spending_between(MONTH, MONTH).to_dict(),
            "categories": queries.category_totals(MONTH, MONTH).to_dict(),
            "verdict": queries.verdict(MONTH)["text"],
            "cash_legs": queries.cash_legs(MONTH, MONTH).to_dict("list")}


ORDERS = (line("901-A", "2026-10-01", "2026-10-03", "ITEM ONE", "10.00", "10.80", track="T1"),
          line("901-A", "2026-10-01", "2026-10-03", "ITEM TWO", "5.00", "5.40", track="T1"),
          line("902-B", "2026-10-02", "2026-10-04", "ITEM THREE", "7.77", "8.40", track="T2"))
BANK_ROWS = (charge("c1", "2026-10-05", -16.20), charge("c2", "2026-10-06", -8.40),
             charge("other", "2026-10-07", -33.33, description="CORNER STORE"),
             ("pay", "bofa_checking", "2026-10-01", 900.0, "PAYROLL", "uncategorized"))


def test_importing_receipts_changes_no_measure_when_no_item_rule_names_a_category():
    rows(*BANK_ROWS)
    before = snapshot()
    import_amazon(*ORDERS)
    assert summary()["matched"] == 2
    assert [entry[0] for entry in lines_of("c1")] == ["receipt", "receipt"]
    assert snapshot() == before


def test_item_rules_move_money_between_categories_but_never_change_the_total_the_verdict_or_income():
    rows(*BANK_ROWS)
    before = snapshot()
    write_item_rules(("ITEM ONE", "hobbies", "contains"), ("ITEM TWO", "health", "contains"))
    import_amazon(*ORDERS)
    after = snapshot()
    assert after["spending"] != before["spending"]
    assert after["totals"] == before["totals"] and after["verdict"] == before["verdict"]
    assert after["cash_legs"] == before["cash_legs"]
    assert queries.spending_by_category(MONTH)["amount"].sum() == pytest.approx(sum(before["spending"]["amount"]))
    with closing(db.connect()) as connection:
        [(lines_total,)] = connection.execute("SELECT ROUND(SUM(amount), 2) FROM transaction_lines")
        [(rows_total,)] = connection.execute("SELECT ROUND(SUM(amount), 2) FROM transactions")
    assert lines_total == rows_total


def test_importing_the_same_zip_twice_gives_the_same_counts():
    rows(*BANK_ROWS)
    first = import_amazon(*ORDERS)
    found = summary()
    with closing(db.connect()) as connection:
        stored = [connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("receipts", "receipt_items")]
    second = import_amazon(*ORDERS)
    assert (first["rows_read"], first["rows_new"], first["rows_duplicate"]) == (3, 2, 1)
    assert (second["rows_read"], second["rows_new"], second["rows_duplicate"]) == (3, 0, 3)
    assert summary() == found
    with closing(db.connect()) as connection:
        assert [connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("receipts", "receipt_items")] == stored
        assert connection.execute("SELECT COUNT(*) FROM imports WHERE institution = 'amazon'").fetchone()[0] == 2
    assert len(list(config.EXPORTS_DIR.iterdir())) == 2  # every upload is kept, none extracted
    assert row_sum_cents("c1") == -1620


def test_a_later_file_wins_an_order_that_changed_between_exports():
    rows(charge("c1", "2026-10-06", -10.00))
    import_amazon(line("905-E", "2026-10-01", "2026-10-03", "ITEM ONE", "10.00", "10.00", track="T1"))
    assert summary()["matched"] == 1
    # The next export has the same order shipped a day later: one order, not two groups, still matched.
    result = import_amazon(line("905-E", "2026-10-01", "2026-10-04", "ITEM ONE", "10.00", "10.00", track="T1"))
    assert result["rows_new"] == 1  # a shipment key this order never had in an earlier file
    found = summary()
    assert found["matched"] == 1 and found["unmatched"] == []
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1


def test_files_saved_in_one_second_sort_in_the_order_they_were_saved():
    first = Path("20261204-101010_history.zip")
    second = Path("20261204-101010_2_history.zip")
    third = Path("20261204-101011_history.zip")
    assert sorted([third, second, first], key=receipts.upload_order) == [first, second, third]


# ---------------------------------------------------------------- the database

OLD_VIEW = """CREATE VIEW transaction_lines AS
SELECT s.id, s.line, t.account, t.date, t.month, t.description, s.category, s.parent, s.amount, s.memo,
       'splits' AS source
FROM splits AS s JOIN transactions AS t ON t.id = s.id
UNION ALL
SELECT t.id, 1, t.account, t.date, t.month, t.description, COALESCE(t.subcategory, t.category), t.category,
       t.amount, '', 'rules'
FROM transactions AS t WHERE t.id NOT IN (SELECT id FROM splits)
"""


def schema_without_receipts() -> str:
    start = db.SCHEMA.index("-- Receipts (docs/spec.md")
    return db.SCHEMA[:start] + db.SCHEMA[db.SCHEMA.index("CREATE TABLE IF NOT EXISTS holdings"):]


def test_a_7b_era_database_gains_the_receipt_tables_and_the_receipt_branch():
    with closing(sqlite3.connect(config.DB_PATH)) as connection, connection:
        connection.executescript(schema_without_receipts())
        connection.execute(OLD_VIEW)
        connection.execute("INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
                           " VALUES ('c1', 'amex', '2026-10-04', -10.0, 'AMAZON.COM', 'shopping', '2026-10', 't')")
    with closing(db.connect()) as connection:
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"receipts", "receipt_items", "receipt_problems"} <= tables
        assert "receipt" in connection.execute("SELECT sql FROM sqlite_master WHERE name = 'transaction_lines'").fetchone()[0]
        assert connection.execute("SELECT source, category, amount FROM transaction_lines").fetchall() == [
            ("rules", "shopping", -10.0)]
    # And a receipt now itemizes the old file's row.
    import_amazon(line("808-H", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    assert [entry[0] for entry in lines_of("c1")] == ["receipt"]


def test_a_current_view_is_left_alone_and_a_stale_one_is_replaced_once():
    with closing(db.connect()) as connection:
        assert db.view_text(db.stored_view(connection)) == db.view_text(db.LINES_VIEW)
    with closing(db.connect()) as connection:
        assert connection.total_changes == 0  # opening a current database writes nothing
        connection.execute("DROP VIEW transaction_lines")
        connection.execute(OLD_VIEW)
    with closing(db.connect()) as first, closing(db.connect()) as second:  # two connections racing to fix it
        db.refresh_lines_view(first)
        db.refresh_lines_view(second)
        assert db.view_text(db.stored_view(second)) == db.view_text(db.LINES_VIEW)


def test_a_database_from_before_phase_7_gains_everything():
    old = db.SCHEMA.replace(",\n    source_category TEXT,\n    subcategory TEXT\n", "\n")
    old = old[:old.index("-- The lines of the rows splits.csv")] + old[old.index("CREATE TABLE IF NOT EXISTS holdings"):]
    assert "splits (" not in old and "receipts (" not in old
    with closing(sqlite3.connect(config.DB_PATH)) as connection, connection:
        connection.executescript(old)
        connection.execute("INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
                           " VALUES ('x', 'amex', '2026-10-03', -5.0, 'CAFE', 'dining', '2026-10', 't')")
    with closing(db.connect()) as connection:
        assert db.TABLES <= {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert connection.execute("SELECT source, category FROM transaction_lines").fetchall() == [("rules", "dining")]
    actions.rerun_rules()  # pass 5 on a database that never had receipts


# ---------------------------------------------------------------- the import path

def test_a_zip_without_order_history_is_held_with_a_reason_and_no_names(tmp_path):
    path = upload("data.zip", zip_bytes({"readme.txt": "SECRET WIDGET\n", "other.csv": "a,b\nSECRET WIDGET,1\n"}))
    [result] = load.load_files([path])
    assert "Retail.OrderHistory" in result["error"] and "SECRET" not in result["error"]
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


def test_the_inbox_takes_a_zip_and_holds_one_that_cant_be_used(monkeypatch):
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", -5)  # settled at once, even if the clock is a moment behind
    rows(charge("c1", "2026-10-04", -10.00))
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    good = config.INBOX_DIR / "good.zip"
    good.write_bytes(zip_bytes({"Retail.OrderHistory.1.csv": amazon_csv(
        line("303-A", "2026-10-01", "2026-10-03", "SECRET WIDGET", "10.00", "10.00"))}))
    missing = HEADER[:11] + HEADER[12:]  # no Total Owed
    bad = config.INBOX_DIR / "bad.zip"
    bad.write_bytes(zip_bytes({"Retail.OrderHistory.1.csv": amazon_csv(
        [value for index, value in enumerate(line("304-B", "2026-10-01", "2026-10-03", "SECRET WIDGET", "9.00", "9.00"))
         if index != 11], header=missing)}))
    for path in (good, bad):
        os.utime(path, (time.time() - 60, time.time() - 60))
    outcome = actions.import_inbox()
    by_name = {result["inbox"]: result for result in outcome["results"]}
    assert by_name["good.zip"]["institution"] == "amazon" and not by_name["good.zip"].get("held")
    assert by_name["bad.zip"]["held"] and "Total Owed" in by_name["bad.zip"]["error"]
    why = (config.INBOX_DIR / "held" / "bad.zip.why.txt").read_text(encoding="utf-8")
    assert "Total Owed" in why and "SECRET" not in why and "SECRET" not in by_name["bad.zip"]["error"]
    assert lines_of("c1")[0][0] == "receipt"


def test_a_bare_amazon_csv_loads_as_receipts_too():
    rows(charge("c1", "2026-10-04", -10.00))
    [result] = actions.import_files([upload("orders.csv", amazon_csv(
        line("606-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00")).encode())])
    assert result["institution"] == "amazon" and result["rows_new"] == 1
    assert lines_of("c1")[0][0] == "receipt"


def test_a_csv_with_some_amazon_columns_is_held_without_quoting_its_rows():
    text = "Order ID,Product Name,Quantity\n1,SECRET WIDGET,1\n"
    [result] = load.load_files([upload("partial.csv", text.encode())])
    assert "Order Date" in result["error"] and "SECRET" not in result["error"] and "unknown" not in result


def test_a_receipt_file_that_cant_be_read_is_listed_without_names_and_categorize_goes_on():
    rows(charge("c1", "2026-10-04", -10.00))
    bad = amazon_csv(line("707-A", "2026-10-01", "2026-10-03", "SECRET WIDGET", "abc", "10.00"))
    [result] = actions.import_files([upload("bad.csv", bad.encode())])
    assert "error" in result and "SECRET" not in result["error"]
    [problem] = problems_of("file")
    assert problem["ref"].endswith("_bad.csv") and "SECRET" not in problem["reason"]
    assert lines_of("c1")[0][0] == "rules"


TAUGHT = ("Order Number,Order Date,Item,Qty,Price,Tax,Shipping,Order Total\n"
          "A-1,10/02/2026,PAPER CLIPS,1,5.00,1.00,0.00,13.00\n"
          "A-1,10/02/2026,STAPLER,1,7.00,,,\n")
FIELDS = {"name": "Example store orders", "hint": "example store", "order_id": "order number", "date": "order date",
          "item": "item", "amount": "price", "spending_is": "positive", "quantity": "qty", "tax": "tax",
          "shipping": "shipping", "total": "order total"}


def test_a_taught_receipt_layout_itemizes_a_charge_with_its_own_hint():
    rows(charge("c1", "2026-10-03", -13.00, account="bofa_checking", description="EXAMPLE STORE #12 CHICAGO IL"),
         charge("c2", "2026-10-03", -13.00, description=AMAZON_ROW))  # an Amazon row isn't this store's
    path = upload("orders.csv", TAUGHT.encode())
    [unknown] = load.load_files([path])
    assert unknown["unknown"] == "csv"
    header = TAUGHT.splitlines()[0].split(",")
    [result] = actions.teach_receipt(path, FIELDS, header)
    assert (result["institution"], result["rows_read"], result["rows_new"]) == ("Example store orders", 2, 1)
    assert [layout["name"] for layout in formats.read_formats()["receipt"]] == ["Example store orders"]
    assert [entry[0] for entry in lines_of("c1")] == ["receipt", "receipt"] and row_sum_cents("c1") == -1300
    assert [entry[0] for entry in lines_of("c2")] == ["rules"]
    assert summary()["matched"] == 1


def test_a_file_refused_as_cut_off_never_replaces_the_good_one():
    rows(charge("c1", "2026-10-03", -13.00, account="bofa_checking", description="EXAMPLE STORE #12 CHICAGO IL"))
    actions.teach_receipt(upload("orders.csv", TAUGHT.encode()), FIELDS, TAUGHT.splitlines()[0].split(","))
    good = lines_of("c1")
    [result] = actions.import_files([upload("cut.csv", (TAUGHT.splitlines()[0] + '\nA-1,10/02/2026,"PAPER CL').encode())])
    assert "never closed" in result["error"]
    assert lines_of("c1") == good and good[0][0] == "receipt"
    [problem] = problems_of("file")
    assert problem["ref"].endswith("_cut.csv") and "download it again" in problem["reason"]


def test_a_refused_amazon_file_is_forgotten_once_a_later_one_reads():
    upload("cut.csv", (amazon_csv() + '112-A,"2026-10').encode())
    actions.rerun_rules()
    assert len(problems_of("file")) == 1
    import_amazon(line("112-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    assert problems_of("file") == []


def test_an_order_history_with_old_mac_line_ends_itemizes_its_charge():
    rows(charge("c1", "2026-10-03", -13.00, account="bofa_checking", description="EXAMPLE STORE #12 CHICAGO IL"))
    actions.teach_receipt(upload("orders.csv", TAUGHT.replace("\n", "\r").encode()), FIELDS, TAUGHT.splitlines()[0].split(","))
    assert [entry[0] for entry in lines_of("c1")] == ["receipt", "receipt"]


def test_a_coupon_line_in_a_taught_order_leaves_every_item_its_price():
    rows(charge("c1", "2026-10-03", -100.00, account="bofa_checking", description="EXAMPLE STORE #12 CHICAGO IL"))
    header = TAUGHT.splitlines()[0]
    path = upload("orders.csv", (f"{header}\nA-1,10/02/2026,DESK LAMP,1,100.00,0.00,0.00,100.00\n"
                                 "A-1,10/02/2026,STAPLER,1,10.00,,,\nA-1,10/02/2026,COUPON,1,-10.00,,,\n").encode())
    actions.teach_receipt(path, FIELDS, header.split(","))
    assert [(source, amount) for source, _, amount in lines_of("c1")] == [
        ("receipt", -100.0), ("receipt", -10.0), ("receipt", 10.0)]


def test_a_bad_receipt_layout_is_refused_before_it_is_written():
    path = upload("orders.csv", TAUGHT.encode())
    with pytest.raises(formats.FormatsError):
        actions.teach_receipt(path, {**FIELDS, "hint": ""}, TAUGHT.splitlines()[0].split(","))
    assert not config.FORMATS_PATH.exists()
    for name in "amazon", "typed":
        with pytest.raises(formats.FormatsError, match="another name"):
            actions.teach_receipt(path, {**FIELDS, "name": name}, TAUGHT.splitlines()[0].split(","))
        assert not config.FORMATS_PATH.exists()


def test_a_formats_toml_not_saved_as_utf_8_never_stops_the_rules():
    config.FORMATS_PATH.write_bytes('[[receipt]]\nname = "Caf\u00e9"\n'.encode("cp1252"))
    actions.rerun_rules()
    with closing(db.connect()) as connection:
        found = connection.execute("SELECT ref, reason FROM receipt_problems WHERE kind = 'file'").fetchall()
    assert [ref for ref, _ in found] == ["formats.toml"] and "isn't saved as UTF-8" in found[0][1]


# ---------------------------------------------------------------- item rules

def test_item_rules_take_spending_categories_only():
    rows(charge("c1", "2026-10-04", -10.00))
    import_amazon(line("101-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    before = config.ITEM_RULES_PATH.read_text(encoding="utf-8")
    group = {"merchant": "BLUE WIDGET", "pattern": "WIDGET", "descriptions": ["BLUE WIDGET"]}
    refused = actions.add_item_rules([{**group, "category": "income"}])
    assert "spending" in refused["BLUE WIDGET"] and config.ITEM_RULES_PATH.read_text(encoding="utf-8") == before
    assert actions.add_item_rules([{**group, "category": "transfer"}])["BLUE WIDGET"]
    config.ITEM_RULES_PATH.write_text("pattern,category,match\nWIDGET,income,contains\n", encoding="utf-8")
    with pytest.raises(categorize.RulesError, match="spending"):
        receipts.read_item_rules()
    config.ITEM_RULES_PATH.write_text(before, encoding="utf-8")
    assert actions.add_item_rules([{**group, "category": "hobbies"}]) == {}
    assert lines_of("c1") == [("receipt", "hobbies", -10.0)]


def test_an_item_rule_that_an_earlier_one_beats_on_every_example_is_refused():
    rows(charge("c1", "2026-10-04", -10.00))
    import_amazon(line("102-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    write_item_rules(("BLUE", "hobbies", "contains"))
    refused = actions.add_item_rules([{"merchant": "BLUE WIDGET", "pattern": "WIDGET", "category": "health",
                                       "descriptions": ["BLUE WIDGET"], "rows": [
                                           {"description": "BLUE WIDGET", "account": "amex", "amount": -10.0}]}])
    assert "comes first" in refused["BLUE WIDGET"] and "item_rules.csv" in refused["BLUE WIDGET"]


def test_item_rule_conditions_apply_to_the_items_amount_and_the_charges_account():
    rows(charge("c1", "2026-10-04", -30.00))
    config.ITEM_RULES_PATH.write_text(
        "pattern,category,match,account,min,max\nWIDGET,hobbies,contains,bofa_checking,,\n"
        "WIDGET,health,contains,amex,20,\nHOSE,groceries,contains,amex,,5\n", encoding="utf-8")
    import_amazon(line("103-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "25.00", "25.00", track="T1"),
                  line("103-A", "2026-10-01", "2026-10-03", "GARDEN HOSE", "5.00", "5.00", track="T1"))
    assert [(entry[1], entry[2]) for entry in lines_of("c1")] == [("health", -25.0), ("groceries", -5.0)]


def test_item_rules_file_is_made_from_the_example_when_missing():
    config.ITEM_RULES_PATH.unlink()
    actions.rerun_rules()
    assert config.ITEM_RULES_PATH.read_text(encoding="utf-8") == config.ITEM_RULES_EXAMPLE.read_text(encoding="utf-8")


def test_a_bad_item_rules_file_is_listed_and_items_fall_back():
    rows(charge("c1", "2026-10-04", -10.00))
    import_amazon(line("104-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    config.ITEM_RULES_PATH.write_text("pattern,category,match\nWIDGET,nonsense,contains\n", encoding="utf-8")
    actions.rerun_rules()
    assert lines_of("c1") == [("receipt", "shopping", -10.0)]
    [problem] = problems_of("rules")
    assert "item_rules.csv" in problem["reason"]


# ---------------------------------------------------------------- Uncategorized and Items without a rule

def test_a_matched_row_leaves_uncategorized_and_its_items_are_listed_without_a_rule():
    config.RULES_PATH.write_text("pattern,category,match\nCOSTCO,groceries,contains\n", encoding="utf-8")
    rows(charge("c1", "2026-10-04", -30.00), charge("c2", "2026-10-05", -4.00, description="CORNER STORE"))
    assert queries.uncategorized_rows(MONTH)["id"].tolist() == ["c1", "c2"]
    assert len(queries.uncategorized(MONTH)) == 2
    import_amazon(line("201-A", "2026-10-01", "2026-10-03", "BLUE WIDGET 12 PACK", "10.00", "12.00", track="T1"),
                  line("201-A", "2026-10-01", "2026-10-03", "BLUE WIDGET 24 PACK", "15.00", "18.00", track="T1"))
    assert queries.uncategorized_rows(MONTH)["id"].tolist() == ["c2"]
    assert [group["count"] for group in queries.uncategorized(MONTH).to_dict("records")] == [1]
    with closing(db.connect()) as connection:
        assert [group["merchant"] for group in categorize.uncategorized_report(connection, MONTH)] == ["CORNER STORE"]
    items = queries.items_without_rule(MONTH)
    [group] = items.to_dict("records")
    assert group["merchant"] == "BLUE WIDGET PACK" and group["count"] == 2 and group["total"] == 30.0
    assert group["category"] == "uncategorized" and group["pattern"] == "BLUE WIDGET"
    assert sorted(group["descriptions"]) == ["BLUE WIDGET 12 PACK", "BLUE WIDGET 24 PACK"]
    assert {entry["account"] for entry in group["rows"]} == {"amex"} and group["rows"][0]["amount"] < 0
    # A rule for the group saves it, and the items leave the table.
    assert actions.add_item_rules([{**group, "category": "hobbies"}]) == {}
    assert queries.items_without_rule(MONTH).empty
    assert [entry[1] for entry in lines_of("c1")] == ["hobbies", "hobbies"]


def test_items_take_the_rows_subcategory_when_it_has_one():
    actions.add_subcategory("shopping", "online")
    config.RULES_PATH.write_text("pattern,category,match\nAMAZON,shopping/online,contains\n", encoding="utf-8")
    rows(charge("c1", "2026-10-04", -10.00))
    import_amazon(line("202-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    assert lines_of("c1") == [("receipt", "shopping/online", -10.0)]
    assert queries.items_without_rule(MONTH)["category"].tolist() == ["shopping/online"]
    assert queries.spending_by_category(MONTH).set_index("category")["amount"].to_dict() == {"shopping": 10.0}


def test_receipt_lines_and_the_receipt_of_a_row():
    rows(charge("c1", "2026-10-04", -15.00), charge("c2", "2026-10-09", -3.00, description="CORNER STORE"))
    write_item_rules(("WIDGET", "hobbies", "contains"))
    import_amazon(line("203-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "12.00", track="T1"),
                  line("203-A", "2026-10-01", "2026-10-03", "GARDEN HOSE", "2.50", "3.00", track="T1"))
    found = queries.receipt("c1")
    assert found["kind"] == "imported" and found["source"] == "amazon" and found["order_id"] == "203-A"
    assert found["total"] == 15.0 and found["file"].endswith("_history.zip")
    lines = found["lines"]
    assert lines["name"].tolist() == ["BLUE WIDGET", "GARDEN HOSE"] and lines["amount"].sum() == 15.0
    assert lines["ruled"].tolist() == [True, False] and lines["subtotal"].tolist() == [10.0, 2.5]
    assert queries.receipt("c2") is None and queries.receipt_lines("c2").empty


def test_unmatched_orders_are_listed_by_dates_and_total_only():
    rows(charge("c1", "2026-10-04", -10.00))
    import_amazon(line("204-A", "2026-10-01", "2026-10-03", "SECRET WIDGET", "10.00", "10.00"),
                  line("205-B", "2026-09-20", "2026-09-22", "SECRET GADGET", "77.00", "77.00"))
    found = summary()
    assert found["unmatched"] == [{"order_date": "2026-09-20", "ship_date": "2026-09-22", "total": 77.0}]
    assert "SECRET" not in repr(found)


def test_an_order_cancelled_in_a_later_file_no_longer_counts_from_the_earlier_one():
    rows(charge("c1", "2026-10-04", -10.00))
    import_amazon(line("207-A", "2026-10-01", "", "BLUE WIDGET", "10.00", "10.00", status="Open", track=""),
                  line("208-B", "2026-10-01", "", "GARDEN HOSE", "77.00", "77.00", status="Open", track=""))
    assert summary()["matched"] == 1 and len(summary()["unmatched"]) == 1
    import_amazon(line("207-A", "2026-10-01", "", "BLUE WIDGET", "10.00", "10.00", status="Cancelled", track=""),
                  line("208-B", "2026-10-01", "", "GARDEN HOSE", "77.00", "77.00", status="Cancelled", track=""))
    found = summary()
    assert found["matched"] == 0 and found["unmatched"] == [] and lines_of("c1")[0][0] == "rules"


def test_an_order_cancelled_in_part_keeps_the_rest_from_the_later_file():
    rows(charge("c1", "2026-10-04", -20.00))
    import_amazon(line("209-A", "2026-10-01", "", "BLUE WIDGET", "10.00", "10.00", status="Open", track=""),
                  line("209-A", "2026-10-01", "", "GARDEN HOSE", "20.00", "20.00", status="Open", track=""))
    assert summary()["unmatched"] == [{"order_date": "2026-10-01", "ship_date": None, "total": 30.0}]
    import_amazon(line("209-A", "2026-10-01", "", "BLUE WIDGET", "10.00", "10.00", status="Cancelled", track=""),
                  line("209-A", "2026-10-01", "2026-10-03", "GARDEN HOSE", "20.00", "20.00"))
    found = summary()
    assert found["matched"] == 1 and found["unmatched"] == [] and lines_of("c1") == [("receipt", "shopping", -20.0)]


# ---------------------------------------------------------------- categories in use

def test_a_category_in_use_by_item_rules_or_receipts_csv_cant_be_removed_or_renamed():
    actions.add_category("pets", "spending")
    write_item_rules(("KIBBLE", "pets", "contains"), ("TREATS", "pets", "contains"))
    assert "2 item rules" in actions.category_uses("pets")
    with pytest.raises(config.CategoriesError, match="item rule"):
        actions.remove_category("pets")
    with pytest.raises(config.CategoriesError, match="item rule"):
        actions.rename_category("pets", "animals")
    write_item_rules(("KIBBLE", "shopping", "contains"))
    receipts.write_typed({"x": [{"kind": "item", "name": "TOY", "cents": 100, "quantity": 1, "category": "pets"}]})
    assert actions.category_uses("pets") == "1 line of receipts.csv"
    with pytest.raises(config.CategoriesError, match="receipts.csv"):
        actions.remove_category("pets")
    receipts.write_typed({})
    actions.remove_category("pets")


def test_the_inbox_takes_zip_files_and_the_public_copy_ships_the_receipt_files():
    assert ".zip" in actions.INBOX_SUFFIXES
    assert "receipts.py" in export_public.ENGINE and "item_rules.example.csv" in export_public.ENGINE


def test_a_typed_receipt_never_itemizes_a_deposit_or_an_income_row():
    rows(("pay", "bofa_checking", "2026-10-03", 500.0, "PAYROLL", "income"))
    with pytest.raises(receipts.ReceiptError):
        actions.save_typed_receipt("pay", [{"name": "x", "amount": "500.00"}])
    receipts.write_typed({"pay": [{"kind": "item", "name": "X", "cents": 50000, "quantity": 1}]})
    actions.rerun_rules()
    assert [entry[0] for entry in lines_of("pay")] == ["rules"]
    assert any(entry["ref"] == "pay" for entry in problems_of("typed", "category"))


@pytest.mark.parametrize("cell", ["1E999999999", "9" * 40])
def test_absurd_numbers_are_a_receipt_error_not_a_hang_or_crash(cell):
    with pytest.raises(receipts.ReceiptError):
        receipts.to_quantity(cell, "x")
    with pytest.raises(receipts.ReceiptError):
        receipts.to_cents(cell, "x", "the amount")


def test_a_damaged_or_encrypted_zip_is_a_reason_not_a_crash(tmp_path):
    good = tmp_path / "good.zip"
    good.write_bytes(zip_bytes({"Retail.OrderHistory.1.csv": amazon_csv(
        line("111-0000001-0000001", "2026-10-01", "2026-10-02", "WIDGET", "5.00", "5.00"))}))
    data = bytearray(good.read_bytes())
    data[data.index(b"PK\x01\x02") + 8] |= 1  # the encrypted flag in the central directory
    encrypted = tmp_path / "enc.zip"
    encrypted.write_bytes(bytes(data))
    with pytest.raises(receipts.ReceiptError):
        receipts.read_amazon(encrypted)


@pytest.mark.parametrize("damage", ["version", "name"])
def test_a_damaged_zip_kept_in_the_exports_folder_never_stops_the_rules(damage):
    rows(charge("c1", "2026-10-04", -10.00))
    data = bytearray(zip_bytes({"Retail.OrderHistory.1.csv": amazon_csv(
        line("210-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))}))
    entry = data.index(b"PK\x01\x02")  # the member's entry in the central directory
    if damage == "version":
        data[entry + 6] = 99  # the zip version needed to read it
    else:
        data[entry + 9] |= 0x08  # its name is said to be UTF-8...
        data[entry + 46] = 0xFF  # ...and isn't
    [result] = actions.import_files([upload("damaged.zip", bytes(data))])
    assert "error" in result
    actions.rerun_rules()
    assert lines_of("c1") == [("rules", "shopping", -10.0)]


# ---------------------------------------------------------------- found by the final check

def test_a_receipt_never_takes_a_row_out_of_an_income_category_of_your_own():
    config.CATEGORIES_PATH.write_text('spending = []\nincome = ["side gig"]\n', encoding="utf-8")
    config.RULES_PATH.write_text("pattern,category,match\nAMAZON,side gig,contains\nPAYROLL,income,contains\n",
                                 encoding="utf-8")
    rows(charge("s1", "2026-10-04", -10.00, account="bofa_checking"),
         ("pay", "bofa_checking", "2026-10-01", 500.0, "PAYROLL", "uncategorized"))
    before = snapshot()
    import_amazon(line("111-A", "2026-10-01", "2026-10-03", "BLUE WIDGET", "10.00", "10.00"))
    assert [entry[0] for entry in lines_of("s1")] == ["rules"] and snapshot() == before
    assert len(summary()["unmatched"]) == 1  # the order found no charge it may take
    with pytest.raises(receipts.ReceiptError, match="side gig"):
        actions.save_typed_receipt("s1", [{"name": "x", "amount": "10.00"}])
    receipts.write_typed({"s1": [{"kind": "item", "name": "X", "cents": 1000, "quantity": 1}]})
    actions.rerun_rules()
    assert [entry[0] for entry in lines_of("s1")] == ["rules"] and snapshot() == before
    assert any(entry["ref"] == "s1" for entry in problems_of("typed", "category"))


def test_a_zip_name_on_a_file_that_isnt_one_is_a_reason_not_a_crash():
    data = b"PK\x03\x04" + bytes(range(256)) * 8  # a download cut short: no zip directory, and not CSV either
    [result] = actions.import_files([upload("Your Orders.zip", data)])
    assert "error" in result and "unknown" not in result
    with pytest.raises(receipts.ReceiptError):
        receipts.parse_amazon("a\rb,c\n", "x.csv")


def test_single_brackets_in_formats_toml_are_named_for_receipts():
    config.FORMATS_PATH.write_text('[receipt]\nname = "Store"\n', encoding="utf-8")
    with pytest.raises(receipts.FormatsError, match=r"write each receipt under its own \[\[receipt\]\] header"):
        receipts.read_receipt_layouts()


def test_a_receipts_csv_in_windows_encoding_is_refused_by_name():
    config.RECEIPTS_PATH.write_bytes("id,line,kind,name,quantity,amount\nr1,1,item,CAFÉ,1,5.00\n".encode("cp1252"))
    with pytest.raises(receipts.ReceiptError, match="receipts.csv isn't saved as UTF-8"):
        receipts.read_typed()
