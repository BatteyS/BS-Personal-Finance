"""Tests for Phase 7b: subcategories, rule conditions and itemized (split) rows. Every figure a
measure showed before 7b stays as it was; subcategories and splits only add detail beneath it. All
made up; conftest points every data file at the test's own folder."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import actions
import budget
import categorize
import config
import db
import queries
import receipts
import statements
from test_receipts_ui import app, store_rows as rows

RULES_HEADER = "pattern,category,match\n"


def write_rules(text: str) -> None:
    config.RULES_PATH.write_text(text, encoding="utf-8")


def rerun() -> None:
    actions.rerun_rules()


def stored(column: str = "category") -> dict[str, str]:
    with closing(db.connect()) as connection:
        return dict(connection.execute(f"SELECT id, {column} FROM transactions").fetchall())


def write_splits(*lines: tuple) -> None:
    """splits.csv from (id, line, category, amount, memo) lines."""
    text = "id,line,category,amount,memo\n" + "".join(",".join(str(part) for part in line) + "\n" for line in lines)
    config.SPLITS_PATH.write_text(text, encoding="utf-8")


UTILITY_ROWS = (
    ("e1", "bofa_checking", "2026-10-05", -90.0, "CITY POWER CO", "uncategorized"),
    ("p1", "amex", "2026-10-08", -60.0, "PHONECO WIRELESS", "uncategorized"),
    ("w1", "bofa_checking", "2026-10-09", -30.0, "CITY WATER DEPT", "uncategorized"),
    ("g1", "amex", "2026-10-10", -120.0, "TRADER JOE", "uncategorized"),
)
UTILITY_RULES = (RULES_HEADER + "CITY POWER,utilities/electric,contains\nPHONECO,utilities/phone,contains\n"
                 "CITY WATER,utilities,contains\nTRADER JOE,groceries,contains\n")


@pytest.fixture
def utilities():
    """utilities with electric and phone subcategories, rules using them, and the rows above sorted."""
    actions.add_subcategory("utilities", "electric")
    actions.add_subcategory("Utilities", " Phone ")
    rows(*UTILITY_ROWS)
    write_rules(UTILITY_RULES)
    rerun()


# ---------------------------------------------------------------- subcategories


def test_a_subcategory_is_saved_under_its_parent_and_named_with_it(utilities):
    assert config.read_subcategories(config.CATEGORIES_PATH) == {"utilities": ["electric", "phone"]}
    assert config.SUBCATEGORIES == {"utilities": ["electric", "phone"]}
    names = config.spending_names()
    assert names.index("utilities/electric") == names.index("utilities") + 1
    assert "utilities/electric" not in config.SPENDING_CATEGORIES  # the measures sum top-level names


def test_a_subcategory_rule_files_the_row_under_its_parent(utilities):
    assert stored() == {"e1": "utilities", "p1": "utilities", "w1": "utilities", "g1": "groceries"}
    assert stored("subcategory") == {"e1": "utilities/electric", "p1": "utilities/phone", "w1": None, "g1": None}


def test_subcategories_roll_up_and_leave_every_total_as_it_was(utilities):
    spending = queries.spending_by_category("2026-10").set_index("category")["amount"]
    assert spending.to_dict() == {"utilities": 180.0, "groceries": 120.0}
    assert queries.income_and_spending().loc["2026-10", "spending"] == 300.0
    assert queries.spending_between("2026-10", "2026-10").to_dict() == {"groceries": 120.0, "utilities": 180.0}
    detail = queries.subcategory_spending("2026-10", "2026-10")
    assert detail.to_dict() == {"groceries": 120.0, "utilities": 30.0, "utilities/electric": 90.0, "utilities/phone": 60.0}


def test_budget_vs_actual_shows_subcategories_without_counting_them_twice(utilities):
    plan = budget.load(budget.BUDGET_EXAMPLE)
    before, _ = queries.budget_vs_actual(plan, "2026-10")
    plan["line"].append({"group": "Home", "item": "Power", "class": "Necessary", "monthly": 100.0,
                         "category": "utilities/electric"})
    frame, _ = queries.budget_vs_actual(plan, "2026-10")
    by_name = frame.set_index("category")
    assert by_name.loc["utilities/electric", "budget"] == 100.0
    assert by_name.loc["utilities/electric", "spent"] == 90.0
    assert by_name.loc["utilities/phone", "spent"] == 60.0
    assert by_name.loc["utilities", "spent"] == 180.0
    # The total is the parents': the new line adds its 100 once, and spending is counted once.
    assert by_name.loc["Total", "spent"] == before.iloc[-1]["spent"] == 300.0
    assert by_name.loc["Total", "budget"] == round(before.iloc[-1]["budget"] + 100.0, 2)
    rows_order = frame["category"].tolist()
    assert rows_order.index("utilities/electric") == rows_order.index("utilities") + 1


def test_a_budget_line_may_name_a_subcategory(utilities, tmp_path):
    text = budget.BUDGET_EXAMPLE.read_text(encoding="utf-8")
    path = tmp_path / "with_sub.toml"
    path.write_text(text + '\n[[line]]\ngroup = "Home"\nitem = "Power"\nclass = "Necessary"\nmonthly = 100\n'
                    'category = "utilities/electric"\n', encoding="utf-8")
    assert budget.budget_by_category(budget.load(path)).set_index("category").loc["utilities/electric", "monthly"] == 100


def test_the_income_statement_shows_subcategories_as_detail_without_changing_its_totals(utilities):
    figures = statements.period_figures(["2026-10"], {"2026-10"})
    assert figures["total_expenses"] == 300.0
    lines = statements.expense_lines(figures, None)
    levels = [(line["label"], line["level"], line["amount"]) for line in lines]
    assert levels == [("Utilities", "line", 180.0), ("Electric", "detail", 90.0), ("Phone", "detail", 60.0),
                      ("Groceries", "line", 120.0)]


def test_a_subcategory_in_use_stays_and_its_parent_counts_as_used(utilities):
    assert "1 rule" in actions.category_uses("utilities/electric")
    assert "1 transaction" in actions.category_uses("utilities/electric")
    with pytest.raises(config.CategoriesError, match="is used by"):
        actions.remove_category("utilities/electric")
    assert "its subcategories electric, phone" in actions.category_uses("utilities")


def test_an_unused_subcategory_can_be_renamed_then_removed():
    actions.add_subcategory("dining", "lunch")
    assert actions.rename_category("dining/lunch", "lunches") == "dining/lunches"
    assert config.SUBCATEGORIES == {"dining": ["lunches"]}
    actions.remove_category("dining/lunches")
    assert config.SUBCATEGORIES == {}
    assert "[sub]" not in config.CATEGORIES_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize("parent, name, problem", [
    ("transfer", "savings", "isn't a spending or income category"),
    ("uncategorized", "misc", "isn't a spending or income category"),
    ("dining", "lunch/late", "slash"),
    ("dining", "", "type a name"),
])
def test_a_subcategory_that_cant_be_one_changes_nothing(parent, name, problem):
    with pytest.raises(config.CategoriesError, match=problem):
        actions.add_subcategory(parent, name)
    assert config.SUBCATEGORIES == {}


def test_a_subcategory_twice_is_refused():
    actions.add_subcategory("dining", "lunch")
    with pytest.raises(config.CategoriesError, match="twice"):
        actions.add_subcategory("dining", "Lunch")
    assert config.SUBCATEGORIES == {"dining": ["lunch"]}


def test_a_parent_spelled_two_ways_is_named_and_loses_nothing(tmp_path):
    path = tmp_path / "categories.toml"
    path.write_text('[sub]\nutilities = ["electric"]\nUtilities = ["phone"]\n', encoding="utf-8")
    with pytest.raises(config.CategoriesError, match="utilities is listed twice"):
        config.read_subcategories(path)


def test_adding_a_category_keeps_the_subcategories_and_bank_mappings():
    actions.add_subcategory("dining", "lunch")
    actions.map_source_category("amex", "Restaurant-Restaurant", "dining")
    actions.add_category("pets", "spending")
    assert config.read_subcategories(config.CATEGORIES_PATH) == {"dining": ["lunch"]}
    assert config.read_source_categories(config.CATEGORIES_PATH)["amex"] == {"Restaurant-Restaurant": "dining"}


def test_a_subcategory_of_your_own_category():
    actions.add_category("pets", "spending")
    assert actions.add_subcategory("pets", "vet") == "pets/vet"
    assert "pets/vet" in config.spending_names()


SUBS_BY_HAND = """\
spending = ["pets"]

# Bills
[sub]  # mine
Utilities = [
    "Electric",  # the big one
    # both on one bill
    "phone",
]
dining = ["lunch"]  # weekdays
# more to come

# What Amex calls them
[source_categories.amex]
"Shops-Pets" = "pets"
"""


@pytest.mark.parametrize(("change", "old", "new"), [
    (lambda: actions.add_subcategory("utilities", "water"), '    "phone",\n', '    "phone",\n    "water",\n'),
    (lambda: actions.add_subcategory("pets", "vet"), "# weekdays\n", '# weekdays\n"pets" = ["vet"]\n'),
    (lambda: actions.rename_category("utilities/electric", "power"), '"Electric"', '"power"'),
    (lambda: actions.remove_category("utilities/phone"), '    "phone",\n', ""),
    (lambda: actions.remove_category("dining/lunch"), 'dining = ["lunch"]  # weekdays\n', ""),
    (lambda: actions.add_category("boat", "spending"), '["pets"]', '["pets", "boat"]'),
])
def test_a_save_keeps_the_comments_around_subcategories(change, old, new):
    config.CATEGORIES_PATH.write_text(SUBS_BY_HAND, encoding="utf-8")
    config.reload_categories()
    change()
    assert config.CATEGORIES_PATH.read_text(encoding="utf-8") == SUBS_BY_HAND.replace(old, new)


def test_an_emptied_sub_table_goes_unless_a_comment_would_go_with_it():
    path = config.CATEGORIES_PATH
    for text, left in (('spending = []\n\n[sub]\ndining = ["lunch"]\n', "spending = []\n\n"),
                       ('[sub]\ndining = ["lunch"]\n\n# Amex\n[source_categories.amex]\n', "[sub]\n\n# Amex\n[source_categories.amex]\n"),
                       ('[sub]\ndining = [\n    # none yet\n    "lunch",\n]\n', "[sub]\ndining = [\n    # none yet\n]\n")):
        path.write_text(text, encoding="utf-8")
        config.reload_categories()
        actions.remove_category("dining/lunch")
        assert path.read_text(encoding="utf-8") == left
        actions.add_subcategory("dining", "dinner")
        assert config.read_subcategories(path) == {"dining": ["dinner"]}


@pytest.mark.parametrize("change", [lambda: actions.remove_category("pets"), lambda: actions.rename_category("pets", "animals")])
@pytest.mark.parametrize("vets", ['[\n    # the dog\n    "vet",\n]', "[]"])
def test_a_category_whose_subcategories_are_gone_can_be_removed_and_renamed(vets, change):
    path = config.CATEGORIES_PATH
    path.write_text(f'spending = ["pets"]\n\n[sub]\npets = {vets}\n', encoding="utf-8")
    config.reload_categories()
    if "vet" in vets:
        actions.remove_category("pets/vet")
    change()
    assert "pets" not in config.read_categories(path)["spending"] and config.read_subcategories(path) == {}
    assert ("# the dog" in path.read_text(encoding="utf-8")) == ("# the dog" in vets)
    path.write_text('[sub]\npets = ["vet"]\n', encoding="utf-8")  # one with names in it still needs its category
    with pytest.raises(config.CategoriesError, match="isn't a spending or income category"):
        config.read_subcategories(path)


@pytest.mark.parametrize("subs", ['sub = { utilities = ["phone"], dining = ["lunch"] }  # mine\n',
                                  'sub.utilities = ["phone"]  # mine\nsub.dining = ["lunch"]\n'])
def test_subcategories_written_another_way_are_changed_right(subs):
    config.CATEGORIES_PATH.write_text('# Top\nspending = ["pets"]\n' + subs, encoding="utf-8")
    config.reload_categories()
    actions.add_subcategory("pets", "vet")
    actions.add_subcategory("utilities", "water")
    actions.rename_category("utilities/phone", "mobile")
    actions.remove_category("dining/lunch")
    assert config.read_subcategories(config.CATEGORIES_PATH) == {"utilities": ["mobile", "water"], "pets": ["vet"]}
    text = config.CATEGORIES_PATH.read_text(encoding="utf-8")
    assert text.startswith("# Top\n") and "# mine\n" in text


# ---------------------------------------------------------------- an older database


def test_an_older_database_reads_the_same_before_any_rule_runs():
    """A database from before 7b, opened with no categorize run since: the lines view stands in
    for its rows one for one, so every measure is unchanged."""
    old = db.SCHEMA.replace(",\n    source_category TEXT,\n    subcategory TEXT\n", "\n")
    old = old[:old.index("-- The lines of the rows splits.csv")] + old[old.index("CREATE TABLE IF NOT EXISTS holdings"):]
    with closing(sqlite3.connect(config.DB_PATH)) as connection, connection:
        connection.executescript(old)
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 't')",
            [("a", "amex", "2026-10-03", -40.0, "CAFE", "dining", "2026-10"),
             ("b", "amex", "2026-10-04", -60.0, "STORE", "groceries", "2026-10"),
             ("c", "amex", "2026-10-05", 10.0, "STORE REFUND", "groceries", "2026-10")])
    spending = queries.spending_by_category("2026-10")
    assert spending[["category", "amount"]].values.tolist() == [["groceries", 50.0], ["dining", 40.0]]
    assert queries.category_totals("2026-10", "2026-10").to_dict() == {"dining": -40.0, "groceries": -50.0}


# ---------------------------------------------------------------- rule conditions


def test_a_rules_file_with_condition_columns_reads_and_applies_them():
    write_rules("pattern,category,match,account,min,max\n"
                "COSTCO,shopping,contains,,100,\n"
                "COSTCO,groceries,contains,,,\n"
                "TRANSFER,housing,contains,bofa_checking,1500,2500\n")
    rows(("c1", "amex", "2026-10-03", -250.0, "COSTCO WHSE", "uncategorized"),
         ("c2", "amex", "2026-10-04", -60.0, "COSTCO WHSE", "uncategorized"),
         ("t1", "bofa_checking", "2026-10-01", -2000.0, "ONLINE TRANSFER LANDLORD", "uncategorized"),
         ("t2", "amex", "2026-10-02", -2000.0, "ONLINE TRANSFER LANDLORD", "uncategorized"))
    rerun()
    assert stored() == {"c1": "shopping", "c2": "groceries", "t1": "housing", "t2": "uncategorized"}


def test_the_amount_condition_ignores_the_sign_so_a_refund_matches_too():
    write_rules("pattern,category,match,min,max\nSTORE,shopping,contains,10,20\n")
    rows(("r1", "amex", "2026-10-03", 15.0, "STORE REFUND", "uncategorized"),
         ("r2", "amex", "2026-10-03", -25.0, "STORE", "uncategorized"))
    rerun()
    assert stored() == {"r1": "shopping", "r2": "uncategorized"}


@pytest.mark.parametrize("line, message", [
    ("X,dining,contains,nobody,,\n", "account"),
    ("X,dining,contains,,abc,\n", "min"),
    ("X,dining,contains,,50,10\n", "min"),
])
def test_bad_conditions_are_refused_with_their_line(line, message):
    write_rules("pattern,category,match,account,min,max\n" + line)
    with pytest.raises(categorize.RulesError, match=message):
        categorize.read_rules(config.RULES_PATH)


def test_a_rule_with_conditions_is_added_under_the_files_own_header():
    write_rules("category,pattern,match\ngroceries,TRADER JOE,contains\n")  # columns in another order
    actions.add_rule("COSTCO", "shopping", account="amex", low=100)
    lines = config.RULES_PATH.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "category,pattern,match,account,min"
    assert lines[1] == "groceries,TRADER JOE,contains"  # older lines stay as written; the new columns are empty there
    assert lines[2] == "shopping,COSTCO,contains,amex,100.00"
    rules = categorize.read_rules(config.RULES_PATH)
    assert [(rule["pattern"], rule["category"]) for rule in rules] == [("TRADER JOE", "groceries"), ("COSTCO", "shopping")]


def test_a_new_rule_is_checked_against_the_merchants_rows_with_its_conditions():
    write_rules(RULES_HEADER)
    examples = [{"description": "COSTCO WHSE", "account": "amex", "amount": -60.0}]
    with pytest.raises(categorize.RulesError, match="doesn't match"):
        actions.add_rule("COSTCO", "shopping", examples=examples, low=100)
    assert config.RULES_PATH.read_text(encoding="utf-8") == RULES_HEADER
    actions.add_rule("COSTCO", "shopping", examples=examples, low=50)
    actions.add_rule("COSTCO", "groceries", examples=["COSTCO WHSE"])  # descriptions alone still work


# ---------------------------------------------------------------- itemized rows


ORDER = ("o1", "amex", "2026-10-12", -100.0, "AMAZON MKTPLACE", "uncategorized")


def test_an_itemized_row_counts_in_each_lines_category():
    rows(ORDER, ("g1", "amex", "2026-10-10", -50.0, "TRADER JOE", "groceries"))
    write_rules(RULES_HEADER + "TRADER JOE,groceries,contains\n")
    before = queries.income_and_spending().loc["2026-10", "spending"]
    actions.save_split("o1", actions.lines_signed([
        {"category": "groceries", "amount": 30.0, "memo": "coffee beans"},
        {"category": "shopping", "amount": 70.0, "memo": "towels"}]))
    spending = queries.spending_by_category("2026-10").set_index("category")["amount"].to_dict()
    assert spending == {"groceries": 80.0, "shopping": 70.0}
    assert queries.income_and_spending().loc["2026-10", "spending"] == before == 150.0
    assert queries.uncategorized("2026-10").empty  # an itemized row is sorted
    items = queries.line_items("2026-10", "groceries")
    assert items[["id", "amount", "memo", "itemized"]].values.tolist() == [
        ["g1", 50.0, "", 0], ["o1", 30.0, "coffee beans", 1]]


def test_itemizing_a_refund_keeps_its_sign():
    rows(("r1", "amex", "2026-10-15", 40.0, "AMAZON REFUND", "uncategorized"),
         ("s1", "amex", "2026-10-14", -100.0, "STORE", "shopping"))
    write_rules(RULES_HEADER + "STORE,shopping,contains\n")
    # Typed as spent: a refund's lines are negative.
    actions.save_split("r1", actions.lines_signed([{"category": "shopping", "amount": -25.0, "memo": ""},
                                                   {"category": "groceries", "amount": -15.0, "memo": ""}]))
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT amount FROM splits ORDER BY line").fetchall() == [(25.0,), (15.0,)]
    assert queries.spending_by_category("2026-10").set_index("category")["amount"].to_dict() == {
        "shopping": 75.0, "groceries": -15.0}
    assert actions.split_lines_spent("r1") == [{"category": "shopping", "amount": -25.0, "memo": ""},
                                               {"category": "groceries", "amount": -15.0, "memo": ""}]


def test_lines_that_dont_add_up_are_refused_and_nothing_is_written():
    rows(ORDER)
    with pytest.raises(categorize.SplitsError, match="add up"):
        actions.save_split("o1", actions.lines_signed([{"category": "groceries", "amount": 30.0, "memo": ""},
                                                       {"category": "shopping", "amount": 60.0, "memo": ""}]))
    assert not config.SPLITS_PATH.exists()


def test_a_transfer_cant_be_itemized():
    rows(("t1", "bofa_checking", "2026-10-01", -500.0, "ONLINE TRANSFER", "uncategorized"))
    write_splits(("t1", 1, "groceries", -200, ""), ("t1", 2, "shopping", -300, ""))
    problems = categorize.check_splits(categorize.read_splits(), {"t1": {
        "amount": -500.0, "category": "transfer", "date": "2026-10-01", "description": "ONLINE TRANSFER"}})[1]
    assert "it is a transfer row, which can't be split" in problems[0]["reason"]


def test_a_split_on_a_category_that_isnt_spending_or_income_is_reported():
    rows(ORDER)
    write_splits(("o1", 1, "groceries", -40, ""), ("o1", 2, "nonsense", -60, ""))
    rerun()
    [problem] = queries.split_problems()
    assert "'nonsense' isn't a spending or income category" in problem["reason"]
    assert queries.spending_by_category("2026-10").set_index("category")["amount"].to_dict() == {"uncategorized": 100.0}


def test_a_split_whose_row_is_missing_is_reported():
    rows(ORDER)
    write_splits(("gone", 1, "groceries", -10, ""))
    rerun()
    [problem] = queries.split_problems()
    assert problem["id"] == "gone" and "isn't among the transactions" in problem["reason"]


def test_stop_itemizing_puts_the_row_back():
    rows(ORDER)
    actions.save_split("o1", actions.lines_signed([{"category": "groceries", "amount": 100.0, "memo": ""}]))
    assert queries.spending_by_category("2026-10")["category"].tolist() == ["groceries"]
    actions.save_split("o1", [])
    assert queries.spending_by_category("2026-10")["category"].tolist() == ["uncategorized"]
    assert config.SPLITS_PATH.read_text(encoding="utf-8") == "id,line,category,amount,memo\n"


def test_a_receipts_file_that_cant_be_read_refuses_a_split_and_its_removal_and_nothing_is_written():
    rows(ORDER)
    actions.save_split("o1", actions.lines_signed([{"category": "groceries", "amount": 100.0, "memo": ""}]))
    before = config.SPLITS_PATH.read_text(encoding="utf-8")
    config.RECEIPTS_PATH.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(receipts.ReceiptError, match="must name the columns"):
        actions.save_split("o1", actions.lines_signed([{"category": "shopping", "amount": 100.0, "memo": ""}]))
    with pytest.raises(receipts.ReceiptError, match="must name the columns"):
        actions.stop_itemizing("o1")
    assert config.SPLITS_PATH.read_text(encoding="utf-8") == before
    assert config.RECEIPTS_PATH.read_text(encoding="utf-8") == "a,b\n1,2\n"


def test_a_split_line_may_name_a_subcategory():
    actions.add_subcategory("shopping", "linens")
    rows(ORDER)
    actions.save_split("o1", actions.lines_signed([{"category": "shopping/linens", "amount": 100.0, "memo": ""}]))
    assert queries.subcategory_spending("2026-10", "2026-10").to_dict() == {"shopping/linens": 100.0}
    assert "1 line of splits.csv" in actions.category_uses("shopping/linens")


# ---------------------------------------------------------------- the page


def test_the_page_shows_a_categorys_subcategories_and_adds_one(utilities):
    page = app()
    frames = [frame.value for frame in page.dataframe if "name" in frame.value.columns]
    assert frames and frames[0].values.tolist() == [["Electric", 90.0], ["Phone", 60.0], ["(rest of utilities)", 30.0]]
    assert any("Select a row to itemize it" in caption.value for caption in page.caption)

    [under] = [box for box in page.sidebar.selectbox if box.label == "Subcategory of"]
    under.set_value("dining")
    [name] = [box for box in page.sidebar.text_input if box.label == "New subcategory"]
    name.input("Lunch")
    [add] = [button for button in page.sidebar.button if button.label == "Add subcategory"]
    add.click().run()
    assert not page.exception
    assert any("Added dining/lunch" in box.value for box in page.sidebar.success)
    assert config.SUBCATEGORIES["dining"] == ["lunch"]


def test_the_example_categories_file_reads():
    example = Path(__file__).resolve().parent.parent / "categories.example.toml"
    yours = config.read_categories(example)
    assert config.read_subcategories(example, yours)["utilities"] == ["electric", "internet", "phone"]


def test_itemize_lines_take_complete_rows_and_say_whats_left():
    import pandas as pd

    import dashboard

    edited = pd.DataFrame({"category": ["groceries", "shopping", None, "dining"],
                           "amount": [30.0, 45.5, 10.0, float("nan")], "memo": ["beans", None, "", " "]})
    lines, rest = dashboard.itemize_lines(edited, 100.0)
    assert lines == [{"category": "groceries", "amount": 30.0, "memo": "beans"},
                     {"category": "shopping", "amount": 45.5, "memo": ""}]
    assert rest == 24.5
    refund = pd.DataFrame({"category": ["shopping", "groceries"], "amount": [-25.0, -15.0], "memo": ["", ""]})
    assert dashboard.itemize_lines(refund, -40.0)[1] == 0.0


def test_the_page_itemizes_a_selected_row():
    rows(ORDER)
    write_rules(RULES_HEADER + "AMAZON,shopping,contains\n")
    rerun()
    page = app()
    import dashboard

    key = dashboard.items_key("2026-10", "shopping", queries.line_items("2026-10", "shopping"))
    page.session_state[key] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    page.run()
    assert not page.exception
    assert any("Itemize" in text.value for text in page.markdown)
    [save] = [button for button in page.button if button.label == "Save itemized"]
    assert save.disabled  # one line for the whole row, as it stands: nothing to save yet
    page.session_state["itemize_items_o1_0"] = {
        "edited_rows": {0: {"category": "groceries", "amount": 30.0}},
        "added_rows": [{"category": "shopping", "amount": 70.0, "memo": "towels"}], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label == "Save itemized"]
    save.click().run()
    assert not page.exception
    assert queries.spending_by_category("2026-10").set_index("category")["amount"].to_dict() == {
        "shopping": 70.0, "groceries": 30.0}
    assert actions.split_lines_spent("o1") == [{"category": "groceries", "amount": 30.0, "memo": ""},
                                               {"category": "shopping", "amount": 70.0, "memo": "towels"}]


def test_the_income_statement_on_the_page_indents_subcategories_under_their_category(utilities):
    page = app()
    page.segmented_control[0].set_value("Finance").run()
    assert not page.exception
    labels = page.tabs[1].table[0].value["Line"].tolist()
    utilities_at = next(index for index, label in enumerate(labels) if label.strip() == "Utilities")
    electric, phone = labels[utilities_at + 1], labels[utilities_at + 2]
    assert electric.strip() == "Electric" and phone.strip() == "Phone"
    assert len(electric) - len(electric.lstrip()) > len(labels[utilities_at]) - len(labels[utilities_at].lstrip())


def test_a_conditioned_rule_below_one_that_takes_its_rows_is_refused():
    write_rules(RULES_HEADER + "COSTCO,groceries,contains\n")
    examples = [{"description": "COSTCO GAS 0042", "account": "amex", "amount": -50.0}]
    with pytest.raises(categorize.RulesError, match="line 2 .* comes first"):
        actions.add_rule("COSTCO", "gas", examples=examples, high=80)
    assert config.RULES_PATH.read_text(encoding="utf-8") == RULES_HEADER + "COSTCO,groceries,contains\n"


def test_a_rule_added_to_an_empty_rules_file_gets_the_header():
    config.RULES_PATH.write_text("", encoding="utf-8")
    actions.add_rule("COSTCO", "groceries")
    assert config.RULES_PATH.read_text(encoding="utf-8") == RULES_HEADER + "COSTCO,groceries,contains\n"


def test_itemizing_one_row_keeps_another_rows_line_as_typed():
    rows(ORDER, ("o2", "amex", "2026-10-13", -20.0, "AMAZON MKTPLACE", "uncategorized"))
    write_splits(("o2", 1, "groceries", "$20", ""))
    actions.save_split("o1", actions.lines_signed([{"category": "shopping", "amount": 100.0, "memo": ""}]))
    assert "o2,1,groceries,$20," in config.SPLITS_PATH.read_text(encoding="utf-8")


def rules_editor_key(month: str) -> str:
    import zlib

    loose = queries.uncategorized(month)
    return f"rules_{month}_0_{zlib.crc32('|'.join(loose['merchant']).encode())}"


def test_more_adds_conditions_to_a_rule_saved_from_the_table():
    write_rules(RULES_HEADER + "COSTCO,groceries,contains\n")
    rows(("c1", "amex", "2026-10-03", -250.0, "COSTCO WHSE", "groceries"),
         ("c2", "amex", "2026-10-04", -40.0, "COSTCO GAS 0042", "uncategorized"),
         ("s1", "bofa_checking", "2026-10-05", -9.0, "SNACK BAR", "uncategorized"))
    rerun()  # COSTCO GAS is groceries now; SNACK BAR is the table's one merchant
    page = app()
    columns = lambda: [frame for frame in page.dataframe if frame.proto.editing_mode][0].proto.column_order
    assert "account" not in columns()
    page.toggle(key="rules_more").set_value(True).run()
    assert not page.exception
    assert {"account", "min", "max"} <= set(columns())
    page.session_state[rules_editor_key("2026-10")] = {
        "edited_rows": {0: {"save": True, "category": "dining", "account": "bofa_checking", "max": 20.0}},
        "added_rows": [], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label.startswith("Save ")]
    save.click().run()
    assert not page.exception
    lines = config.RULES_PATH.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "pattern,category,match,account,max"  # only the columns a rule uses
    assert lines[-1] == "SNACK BAR,dining,contains,bofa_checking,20.00"
    assert stored()["s1"] == "dining"


def test_a_condition_that_excludes_the_merchants_rows_is_refused_by_name():
    write_rules(RULES_HEADER)
    rows(("s1", "bofa_checking", "2026-10-05", -9.0, "SNACK BAR", "uncategorized"))
    page = app()
    page.toggle(key="rules_more").set_value(True).run()
    page.session_state[rules_editor_key("2026-10")] = {
        "edited_rows": {0: {"save": True, "category": "dining", "min": 50.0}}, "added_rows": [], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label.startswith("Save ")]
    save.click().run()
    assert not page.exception
    assert any("doesn't match any of this merchant's rows" in warning.value for warning in page.warning)
    assert config.RULES_PATH.read_text(encoding="utf-8") == RULES_HEADER


def test_switching_more_on_and_off_keeps_what_was_ticked():
    write_rules(RULES_HEADER)
    rows(("s1", "bofa_checking", "2026-10-05", -9.0, "SNACK BAR", "uncategorized"))
    page = app()
    page.session_state[rules_editor_key("2026-10")] = {
        "edited_rows": {0: {"save": True, "category": "dining"}}, "added_rows": [], "deleted_rows": []}
    page.run()
    saves = lambda: [button.label for button in page.button if button.label.startswith("Save ")]
    assert saves() == ["Save 1 rule and re-run"]
    page.toggle(key="rules_more").set_value(True).run()
    assert not page.exception and saves() == ["Save 1 rule and re-run"]
    page.toggle(key="rules_more").set_value(False).run()
    assert not page.exception and saves() == ["Save 1 rule and re-run"]


def test_the_uncategorized_table_itemizes_a_row_it_lists():
    write_rules(RULES_HEADER)
    rows(ORDER, ("o2", "amex", "2026-10-14", -20.0, "AMAZON MKTPLACE", "uncategorized"))
    assert queries.uncategorized_rows("2026-10")["id"].tolist() == ["o1", "o2"]  # largest spend first
    page = app()
    page.selectbox(key="itemize_pick_2026-10_0").set_value("o1").run()
    assert not page.exception
    assert any("Itemize" in text.value and "AMAZON MKTPLACE" in text.value for text in page.markdown)
    page.session_state["itemize_loose_o1_0"] = {
        "edited_rows": {0: {"category": "groceries", "amount": 30.0}},
        "added_rows": [{"category": "shopping", "amount": 70.0, "memo": ""}], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label == "Save itemized"]
    save.click().run()
    assert not page.exception
    assert queries.uncategorized_rows("2026-10")["id"].tolist() == ["o2"]  # itemized: off the table
    assert queries.uncategorized("2026-10")["count"].tolist() == [1]
    assert queries.spending_by_category("2026-10").set_index("category")["amount"].to_dict() == {
        "shopping": 70.0, "groceries": 30.0, "uncategorized": 20.0}
    assert page.selectbox(key="itemize_pick_2026-10_1").value is None  # the picker starts afresh


def test_an_uncategorized_row_opens_with_no_category_so_an_untouched_save_cant_hide_it():
    import dashboard

    write_rules(RULES_HEADER)
    rows(("o9", "amex", "2026-10-12", -49.49, "AMAZON MKTPLACE", "uncategorized"))
    page = app()
    page.selectbox(key="itemize_pick_2026-10_0").set_value("o9").run()
    assert not page.exception
    assert any("$49.49" in text.value for text in page.markdown)  # the cents the lines must match
    [save] = [button for button in page.button if button.label == "Save itemized"]
    assert save.disabled
    assert any("Give each line a category" in caption.value for caption in page.caption)
    assert queries.uncategorized("2026-10")["count"].tolist() == [1]
    # the same row itemized in both places at once doesn't clash
    key = dashboard.items_key("2026-10", "uncategorized", queries.line_items("2026-10", "uncategorized"))
    page.session_state[key] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    page.run()
    assert not page.exception
    assert len([button for button in page.button if button.label == "Save itemized"]) == 2


def test_a_rule_saved_for_the_picked_row_leaves_the_picker_empty():
    write_rules(RULES_HEADER)
    rows(("s1", "bofa_checking", "2026-10-05", -9.0, "SNACK BAR", "uncategorized"),
         ("s2", "amex", "2026-10-06", -15.0, "PIZZA PLACE", "uncategorized"))
    page = app()
    page.selectbox(key="itemize_pick_2026-10_0").set_value("s1").run()
    loose = queries.uncategorized("2026-10")
    row = int(loose.index[loose["merchant"] == "SNACK BAR"][0])
    page.session_state[rules_editor_key("2026-10")] = {
        "edited_rows": {row: {"save": True, "category": "dining"}}, "added_rows": [], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label.startswith("Save 1 rule")]
    save.click().run()
    assert not page.exception
    assert page.selectbox(key="itemize_pick_2026-10_0").value is None


def test_money_cents_keeps_the_cents():
    assert queries.money_cents(9.49) == "$9.49"
    assert queries.money_cents(-0.4) == "-$0.40"
    assert queries.money_cents(-0.001) == "$0.00"
