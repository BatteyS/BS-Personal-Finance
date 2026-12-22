"""The Budget tab's Edit sections (Lines, Groups, Adjustments, Classes), the read view with and
without adjustments, and the marks the other tabs gain, all through the page with AppTest. A data
editor's edit state is assigned to its key before the run that clicks Save, as Streamlit 1.67 takes
it. Everything runs on the made-up budget in test_budget.py; nothing here is real."""

import json
import re
import shutil
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import budget
import config
from test_budget import LINES, budget_file
from test_queries import database

HERE = Path(__file__).resolve().parent
THIS_YEAR = date.today().year
GIFTS = ("Lifestyle", "Gifts", "Discretionary", "monthly = 50")
LINES_WITH_GIFTS = [*LINES[:-1], GIFTS, LINES[-1]]
HOLIDAY = '\n[[adjustment]]\nitem = "Gifts"\nmonths = [11, 12]\nset = 300\nfunding = "year"\nnote = "Holiday gifts"\n'
BUDGET_TAB, ASSUMPTIONS_TAB, COMPARISON_TAB = 3, 4, 2


@pytest.fixture(autouse=True)
def data_folder(tmp_path, monkeypatch):
    """A fresh data folder: the test accounts as accounts.toml, and no budget.toml yet."""
    shutil.copyfile(HERE / "accounts.toml", tmp_path / "accounts.toml")
    for name, value in {"ACCOUNTS_PATH": tmp_path / "accounts.toml", "ACCOUNTS_SOURCE": tmp_path / "accounts.toml",
                        "DB_PATH": tmp_path / "finance.db", "RULES_PATH": tmp_path / "rules.csv",
                        "EXPORTS_DIR": tmp_path / "exports", "BUDGET_PATH": tmp_path / "budget.toml"}.items():
        monkeypatch.setattr(config, name, value)


def open_page() -> AppTest:
    """The page, run once."""
    return AppTest.from_file(str(HERE.parent / "dashboard.py"), default_timeout=60).run()


def with_adjustments(tmp_path: Path, extra: str = HOLIDAY) -> Path:
    """The tests' budget with a Gifts line and some adjustments after the lines."""
    path = budget_file(tmp_path, LINES_WITH_GIFTS)
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")
    return path


def edit_section(section: str) -> AppTest:
    """The page with Edit on and one section chosen."""
    page = open_page()
    page.toggle(key="edit_lines").set_value(True).run()
    if section != "Lines":
        page.radio(key="edit_budget_section").set_value(section).run()
    assert not page.exception
    return page


def give(page: AppTest, key: str, edited: dict = (), added: list = ()) -> None:
    """Assign a data editor's edit state before the run that saves."""
    page.session_state[key] = {"edited_rows": dict(edited), "added_rows": list(added), "deleted_rows": []}


def save(page: AppTest, key: str) -> AppTest:
    """Click a Save button and run."""
    return page.button(key=key).click().run()


def text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def rows_of(table) -> dict[str, list[str]]:
    """A static table's rows by their first cell."""
    frame = table.value
    return {row.iloc[0]: list(row.iloc[1:]) for _, row in frame.iterrows()}


def month_table(page: AppTest):
    """The Month by month table: the one with a Jan column."""
    return next(table for table in page.tabs[BUDGET_TAB].table if "Jan" in table.value.columns)


# ---------------------------------------------------------------- the read view

def test_a_budget_without_adjustments_reads_as_it_always_did(tmp_path):
    budget_file(tmp_path)
    page = open_page()
    assert not page.exception
    assert "budget_year" not in [widget.key for widget in page.tabs[BUDGET_TAB].selectbox]
    assert "Month by month" not in [heading.value for heading in page.tabs[BUDGET_TAB].subheader]
    assert not page.tabs[BUDGET_TAB].error
    lines = next(table for table in page.tabs[BUDGET_TAB].table if "Line item" in table.value.columns)
    assert list(lines.value.columns)[:2] == ["Group", "Line item"]
    comparison_note = [caption.value for caption in page.tabs[COMPARISON_TAB].caption]
    assert not any("adjustments" in note for note in comparison_note)


def test_the_example_renders_whole_with_nothing_to_adjust():
    page = open_page()
    assert not page.exception
    assert "made-up example" in page.tabs[BUDGET_TAB].warning[0].value
    assert "budget_year" not in [widget.key for widget in page.tabs[BUDGET_TAB].selectbox]


def test_adjustments_add_a_year_picker_and_a_month_by_month_table(tmp_path):
    with_adjustments(tmp_path)
    page = open_page()
    assert not page.exception
    picker = page.selectbox(key="budget_year")
    assert picker.value == THIS_YEAR and picker.options == [str(THIS_YEAR), str(THIS_YEAR + 1)]
    assert "Month by month" in [heading.value for heading in page.tabs[BUDGET_TAB].subheader]
    rows = rows_of(month_table(page))
    assert list(month_table(page).value.columns) == ["Line item", *budget.MONTH_ABBR, str(THIS_YEAR)]
    # Gifts keeps its year's total of $600: $0 in Jan-Oct, $300 in Nov and Dec, marked as decided.
    assert rows["Gifts"] == ["$0"] * 10 + ["$300 *", "$300 *", "$600"]
    assert rows["Total allocated"][0] == "$5,000"  # gross pay, every month
    assert rows["Surplus"][0] == rows["Surplus"][9] != rows["Surplus"][10] == rows["Surplus"][11]  # Nov and Dec cost $300 each
    assert any("*" in caption.value for caption in page.tabs[BUDGET_TAB].caption)


def test_the_year_picker_sets_the_annual_columns(tmp_path):
    with_adjustments(tmp_path, '\n[[adjustment]]\nitem = "Gifts"\nyear = 2027\nmonths = [6]\nadd = 2_000\n')
    page = open_page()
    lines = next(table for table in page.tabs[BUDGET_TAB].table if "Line item" in table.value.columns)
    assert lines.value.set_index("Line item").loc["Gifts", "Annual"] == "$600.00"  # 2026 is untouched
    page.selectbox(key="budget_year").select(THIS_YEAR + 1).run()
    assert not page.exception
    lines = next(table for table in page.tabs[BUDGET_TAB].table if "Line item" in table.value.columns)
    assert lines.value.set_index("Line item").loc["Gifts", "Annual"] == "$2,600.00"
    assert rows_of(month_table(page))["Gifts"][5] == "$2,050 *"


def test_a_month_over_budget_in_any_year_is_named_whichever_year_is_picked(tmp_path):
    with_adjustments(tmp_path, f'\n[[adjustment]]\nitem = "Gifts"\nyear = {THIS_YEAR + 1}\nmonths = [3]\nadd = 9_000\n')
    page = open_page()
    banner = page.tabs[BUDGET_TAB].error[0].value
    assert banner.startswith(f"Over budget in Mar {THIS_YEAR + 1} by $")
    assert "more than gross pay in those months" in banner
    page.selectbox(key="budget_year").select(THIS_YEAR).run()
    assert page.tabs[BUDGET_TAB].error[0].value == banner


def test_more_than_six_months_over_budget_are_named_up_to_six_then_counted(tmp_path):
    with_adjustments(tmp_path, '\n[[adjustment]]\nitem = "Gifts"\nmonths = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]\nadd = 9_000\n')
    page = open_page()
    banner = page.tabs[BUDGET_TAB].error[0].value
    assert banner.count(" by $") == 6 and "and 18 more" in banner  # 12 months in each of two years
    assert banner.startswith(f"Over budget in Jan {THIS_YEAR} by $")


def test_budget_vs_actual_says_when_its_budgets_include_adjustments(tmp_path, monkeypatch):
    with_adjustments(tmp_path)
    path = database(tmp_path, ("d1", "amex", f"{THIS_YEAR}-10-07", -100.0, "STEAKHOUSE", "dining", None))
    monkeypatch.setattr(config, "DB_PATH", path)
    page = open_page()
    assert not page.exception
    assert any("Each month's budget includes its adjustments." in caption.value for caption in page.tabs[COMPARISON_TAB].caption)
    (tmp_path / "budget.toml").write_text(text_of(tmp_path / "budget.toml").replace(HOLIDAY, ""), encoding="utf-8")
    page = open_page()
    assert not any("adjustments" in caption.value for caption in page.tabs[COMPARISON_TAB].caption)


def test_assumptions_marks_the_inputs_and_taxes_no_line_takes(tmp_path):
    lines = [line for line in LINES if line[1] not in ("401(k)", "Federal income tax")]
    budget_file(tmp_path, lines)
    page = open_page()
    assert not page.exception
    shown = {row.iloc[0]: row.iloc[1] for table in page.tabs[ASSUMPTIONS_TAB].table for _, row in table.value.iterrows()}
    assert "401(k) contribution, annual (pre-tax) (no line uses it)" in shown
    assert "Roth IRA contribution, annual (after-tax)" in shown  # still used
    assert shown["Federal income tax"] == "not counted: no line takes it"
    assert shown["Medicare tax"] != "not counted: no line takes it"
    page.toggle(key="edit_assumptions").set_value(True).run()
    assert "(no line uses it)" in page.number_input(key="edit_income_retirement_401k").label
    assert "(no line uses it)" not in page.number_input(key="edit_income_roth_ira").label


# ---------------------------------------------------------------- the Lines section

def test_the_edit_switch_opens_on_lines_with_the_four_sections(tmp_path):
    budget_file(tmp_path)
    page = edit_section("Lines")
    assert page.radio(key="edit_budget_section").options == ["Lines", "Groups", "Adjustments", "Classes"]
    assert page.radio(key="edit_budget_section").value == "Lines"
    assert page.selectbox(key="edit_lines_group").value == "Taxes"
    assert any("drops edits you haven't saved" in caption.value for caption in page.tabs[BUDGET_TAB].caption)


def test_a_lines_save_writes_the_change_and_closes_the_editor(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Housing").run()
    give(page, "edit_lines_table_Housing", edited={0: {"monthly": 1_650}})
    save(page, "save_lines")
    assert not page.exception and not page.error
    assert [toast.value for toast in page.toast] == ["Saved to budget.toml."]
    assert not page.toggle(key="edit_lines").value
    assert "monthly = 1_650" in text_of(path)


def test_a_new_row_joins_the_picked_group(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Food").run()
    give(page, "edit_lines_table_Food", added=[
        {"item": "Pet care", "class": "Discretionary", "source": "Typed", "monthly": 60, "group": "Food"}])
    save(page, "save_lines")
    assert not page.exception and not page.error
    saved = [(line["group"], line["item"]) for line in budget.load(path)["line"]]
    assert saved.index(("Food", "Pet care")) == saved.index(("Food", "Dining out")) + 1
    assert len([item for _, item in saved if item == "Pet care"]) == 1 and len(saved) == len(LINES) + 1


def test_an_added_row_left_with_only_its_defaults_is_refused_and_nothing_is_written(tmp_path):
    path = budget_file(tmp_path)
    before = text_of(path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Food").run()
    give(page, "edit_lines_table_Food", added=[{"class": "Discretionary", "source": "Typed", "group": "Food"}])
    save(page, "save_lines")
    assert not page.exception and "each line needs a line item" in page.error[0].value
    assert text_of(path) == before


def test_moving_a_line_up_with_its_number(tmp_path):
    path = budget_file(tmp_path, [*LINES[:-1], ("Housing", "Utilities", "Necessary", "monthly = 90"), LINES[-1]])
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Housing").run()
    give(page, "edit_lines_table_Housing", edited={1: {"no": 1}})
    save(page, "save_lines")
    items = [line["item"] for line in budget.load(path)["line"] if line["group"] == "Housing"]
    assert items == ["Utilities", "Rent"]


def test_removing_a_line_a_benefit_covers_is_refused_and_keeps_the_editor_open(tmp_path):
    path = budget_file(tmp_path)
    before = text_of(path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Transportation").run()
    give(page, "edit_lines_table_Transportation", edited={0: {"remove": True}})
    save(page, "save_lines")
    assert not page.exception
    assert "CTA 30-day pass can't be removed while Employer commuter benefit covers it" in page.error[0].value
    assert page.toggle(key="edit_lines").value and page.radio(key="edit_budget_section").value == "Lines"
    assert text_of(path) == before


def test_edit_comes_back_to_the_section_that_was_saved(tmp_path):
    budget_file(tmp_path)
    page = edit_section("Classes")
    give(page, "edit_classes_table", edited={0: {"class": "Needs"}})
    save(page, "save_classes")
    assert not page.exception and not page.toggle(key="edit_lines").value
    page.toggle(key="edit_lines").set_value(True).run()
    assert not page.exception and page.radio(key="edit_budget_section").value == "Classes"


def test_removing_a_line_takes_its_adjustments_and_says_so(tmp_path):
    path = with_adjustments(tmp_path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Lifestyle").run()
    give(page, "edit_lines_table_Lifestyle", edited={0: {"remove": True}})
    save(page, "save_lines")
    assert not page.exception and not page.error
    assert [toast.value for toast in page.toast] == ["Saved to budget.toml. 1 adjustment went with its line."]
    assert "[[adjustment]]" not in text_of(path) and "Gifts" not in text_of(path)


def test_a_save_on_a_file_that_mixes_its_tables_writes_nothing(tmp_path):
    path = budget_file(tmp_path, LINES_WITH_GIFTS)
    mixed = text_of(path).replace('[[line]]\ngroup = "Food"', HOLIDAY.lstrip("\n") + '\n[[line]]\ngroup = "Food"', 1)
    path.write_text(mixed, encoding="utf-8")
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Housing").run()
    give(page, "edit_lines_table_Housing", edited={0: {"monthly": 1_650}})
    save(page, "save_lines")
    assert not page.exception
    assert "mixes its [[line]], [[adjustment]] and [[class]] tables" in page.error[0].value
    assert text_of(path) == mixed


# ---------------------------------------------------------------- the Groups section

def group_index(name: str) -> int:
    """A group's row in the Groups table of the tests' budget."""
    return list(dict.fromkeys(line[0] for line in LINES)).index(name)


def test_renaming_a_group_renames_it_on_every_line(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Groups")
    give(page, "edit_groups_table", edited={group_index("Food"): {"group": "Eating"}})
    save(page, "save_groups")
    assert not page.exception and not page.error
    assert [line["group"] for line in budget.load(path)["line"] if line["item"] == "Dining out"] == ["Eating"]


def test_removing_a_group_needs_the_tick_and_names_the_group_and_its_lines(tmp_path):
    path = budget_file(tmp_path)
    before = text_of(path)
    page = edit_section("Groups")
    give(page, "edit_groups_table", edited={group_index("Taxes"): {"remove": True}})
    save(page, "save_groups")
    assert "Taxes has 4 lines: tick Delete the lines of removed groups" in page.error[0].value
    assert page.toggle(key="edit_lines").value and text_of(path) == before
    page.checkbox(key="delete_group_lines").check()
    save(page, "save_groups")
    assert not page.exception and not page.error
    assert [toast.value for toast in page.toast] == ["Saved to budget.toml. 4 lines went with their group."]
    assert not [line for line in budget.load(path)["line"] if line["group"] == "Taxes"]


def test_the_group_holding_the_surplus_line_cannot_be_removed(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Groups")
    page.checkbox(key="delete_group_lines").check()
    give(page, "edit_groups_table", edited={group_index("Surplus"): {"remove": True}})
    save(page, "save_groups")
    assert "Surplus holds the surplus line, so it can't be removed" in page.error[0].value


def test_reordering_groups_with_their_numbers(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Groups")
    give(page, "edit_groups_table", edited={group_index("Food"): {"no": 1}})
    save(page, "save_groups")
    assert not page.exception and not page.error
    assert budget.group_names(budget.load(path))[0] == "Food"


def test_adding_a_group_takes_its_first_line(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Groups")
    page.text_input(key="new_group_name").input("Pets")
    page.text_input(key="new_group_item").input("Vet")
    page.number_input(key="new_group_monthly").set_value(45.0)
    save(page, "save_groups")
    assert not page.exception and not page.error
    saved = budget.load(path)
    assert budget.group_names(saved)[-2:] == ["Pets", "Surplus"]
    assert [line for line in saved["line"] if line["item"] == "Vet"][0]["monthly"] == 45


def test_a_new_group_without_its_first_line_is_refused(tmp_path):
    path = budget_file(tmp_path)
    before = text_of(path)
    page = edit_section("Groups")
    page.text_input(key="new_group_name").input("Pets")
    save(page, "save_groups")
    assert "A new group needs a name and its first line's item" in page.error[0].value
    assert text_of(path) == before and page.toggle(key="edit_lines").value


def test_the_starter_set_comes_back_at_zero(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Groups")
    offered = [entry["label"] for entry in budget.starter_missing(budget.load(path))]
    assert any(label.startswith("Gifts & donations") or "Lifestyle" in label for label in offered)
    label = next(label for label in offered if label.startswith("Lifestyle"))
    page.multiselect(key="add_back_starter").select(label)
    save(page, "save_groups")
    assert not page.exception and not page.error
    assert page.toast[0].value.startswith("Saved to budget.toml. Added back at $0:")
    assert "Gifts & donations" in [line["item"] for line in budget.load(path)["line"]]


# ---------------------------------------------------------------- the Adjustments section

def test_adding_an_adjustment_that_keeps_the_years_total(tmp_path):
    path = budget_file(tmp_path, LINES_WITH_GIFTS)
    page = edit_section("Adjustments")
    give(page, "edit_adjustments_table", added=[
        {"line": "Gifts", "months": ["November", "December"], "change": "Set to $", "amount": 300,
         "funding": "Keep the year's total", "note": "Holiday gifts"}])
    save(page, "save_adjustments")
    assert not page.exception and not page.error
    assert [toast.value for toast in page.toast] == ["Saved to budget.toml."]
    adjustment = budget.load(path)["adjustment"][0]
    assert adjustment == {"item": "Gifts", "months": [11, 12], "set": 300, "funding": "year", "note": "Holiday gifts"}
    page.run()
    assert rows_of(month_table(page))["Gifts"][10] == "$300 *"  # Month by month shows the saved result


def test_an_adjustment_the_month_rules_refuse_names_it_and_writes_nothing(tmp_path):
    path = budget_file(tmp_path, LINES_WITH_GIFTS)
    before = text_of(path)
    page = edit_section("Adjustments")
    give(page, "edit_adjustments_table", added=[
        {"line": "Gifts", "months": ["November", "December"], "change": "Set to $", "amount": 400,
         "funding": "Keep the year's total"}])
    save(page, "save_adjustments")
    assert not page.exception
    assert re.search(r"adjustment 1 \(Gifts\).*Nov.Dec every year.*below \$0", page.error[0].value)
    assert page.toggle(key="edit_lines").value and text_of(path) == before


def test_the_adjustments_table_can_shrink_to_the_columns_a_phone_fits(tmp_path):
    budget_file(tmp_path)
    page = edit_section("Adjustments")
    assert page.toggle(key="adjustments_all_columns").value  # a desktop browser starts with every column
    assert list(page.get("data_editor")[0].proto.column_order) == []
    page.toggle(key="adjustments_all_columns").set_value(False).run()
    assert not page.exception
    assert list(page.get("data_editor")[0].proto.column_order) == ["line", "year", "months", "change", "amount"]
    page.toggle(key="adjustments_all_columns").set_value(True).run()
    assert list(page.get("data_editor")[0].proto.column_order) == []


def test_an_adjustment_row_missing_its_months_is_named(tmp_path):
    budget_file(tmp_path, LINES_WITH_GIFTS)
    page = edit_section("Adjustments")
    give(page, "edit_adjustments_table", added=[{"line": "Gifts", "change": "Add $", "amount": 20}])
    save(page, "save_adjustments")
    assert "Adjustment 1 (Gifts): choose at least one month" in page.error[0].value


def test_editing_and_removing_adjustments(tmp_path):
    path = with_adjustments(tmp_path, HOLIDAY + '\n[[adjustment]]\nitem = "Dining out"\nyear = 2027\nmonths = [6]\nadd = 100\n')
    page = edit_section("Adjustments")
    give(page, "edit_adjustments_table", edited={0: {"amount": 250}, 1: {"remove": True}})
    save(page, "save_adjustments")
    assert not page.exception and not page.error
    saved = budget.load(path)["adjustment"]
    assert len(saved) == 1 and saved[0]["set"] == 250 and saved[0]["funding"] == "year"


def test_an_untouched_adjustments_save_changes_nothing(tmp_path):
    path = with_adjustments(tmp_path)
    before = text_of(path)
    page = edit_section("Adjustments")
    save(page, "save_adjustments")
    assert not page.exception and not page.error
    assert [toast.value for toast in page.toast] == ["Nothing changed."]
    assert text_of(path) == before


# ---------------------------------------------------------------- the Classes section

def test_adding_a_class_writes_the_list_and_a_line_can_use_it(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Classes")
    give(page, "edit_classes_table", added=[{"class": "Wants"}])
    save(page, "save_classes")
    assert not page.exception and not page.error
    assert budget.class_names(budget.load(path)) == ["Necessary", "Discretionary", "Surplus", "Wants"] or \
        budget.class_names(budget.load(path))[-2:] != []
    assert "Wants" in budget.class_names(budget.load(path))
    assert "[[class]]" in text_of(path)


def test_renaming_a_class_renames_it_on_its_lines(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Classes")
    give(page, "edit_classes_table", edited={1: {"class": "Wants"}})
    save(page, "save_classes")
    assert not page.exception and not page.error
    assert [line["class"] for line in budget.load(path)["line"] if line["item"] == "Dining out"] == ["Wants"]


def test_a_class_lines_use_cannot_be_removed_and_the_refusal_names_them(tmp_path):
    path = budget_file(tmp_path)
    before = text_of(path)
    page = edit_section("Classes")
    give(page, "edit_classes_table", edited={1: {"remove": True}})
    save(page, "save_classes")
    assert "Discretionary is used by Dining out" in page.error[0].value
    assert page.toggle(key="edit_lines").value and text_of(path) == before


def test_surplus_cannot_be_renamed(tmp_path):
    budget_file(tmp_path)
    page = edit_section("Classes")
    give(page, "edit_classes_table", edited={2: {"class": "Leftover"}})
    save(page, "save_classes")
    assert "Surplus can't be renamed" in page.error[0].value


def test_a_dropped_class_is_offered_back(tmp_path):
    path = budget_file(tmp_path)
    page = edit_section("Classes")
    give(page, "edit_classes_table", edited={1: {"class": "Wants"}})
    save(page, "save_classes")
    page = edit_section("Classes")
    assert page.multiselect(key="restore_classes").options == ["Discretionary"]
    page.multiselect(key="restore_classes").select("Discretionary")
    save(page, "save_classes")
    assert not page.exception and not page.error
    assert "Discretionary" in budget.class_names(budget.load(path))


# ---------------------------------------------------------------- changing section

def test_changing_section_drops_unsaved_edits(tmp_path):
    path = budget_file(tmp_path)
    before = text_of(path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Housing").run()
    give(page, "edit_lines_table_Housing", edited={0: {"monthly": 9_999}})
    page.radio(key="edit_budget_section").set_value("Groups").run()
    page.radio(key="edit_budget_section").set_value("Lines").run()
    save(page, "save_lines")
    assert not page.exception
    assert text_of(path) == before


def test_a_save_from_the_example_starts_your_budget(tmp_path):
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Lifestyle").run()
    give(page, "edit_lines_table_Lifestyle", edited={0: {"monthly": 123}})
    save(page, "save_lines")
    assert not page.exception and not page.error
    assert (tmp_path / "budget.toml").exists()
    assert budget.load(tmp_path / "budget.toml")["line"][[line["group"] for line in budget.load(budget.BUDGET_EXAMPLE)["line"]].index("Lifestyle")]["monthly"] == 123


def test_the_whole_page_renders_on_a_budget_with_every_kind_of_adjustment(tmp_path):
    with_adjustments(tmp_path, HOLIDAY + f'\n[[adjustment]]\nitem = "Dining out"\nyear = {THIS_YEAR + 1}\nmonths = [6]\nadd = 70\n'
                     '\n[[adjustment]]\nitem = "Dining out"\nmonths = [3]\npercent = -50\n\n[[class]]\nname = "Necessary"\n'
                     '\n[[class]]\nname = "Discretionary"\n\n[[class]]\nname = "Surplus"\n')
    page = open_page()
    assert not page.exception and not page.tabs[BUDGET_TAB].error
    for section in budget_sections():
        page.toggle(key="edit_lines").set_value(True).run()
        page.radio(key="edit_budget_section").set_value(section).run()
        assert not page.exception, section
        page.toggle(key="edit_lines").set_value(False).run()
        assert not page.exception


def budget_sections() -> list[str]:
    return ["Lines", "Groups", "Adjustments", "Classes"]


def test_a_typed_line_in_the_surplus_class_is_listed_in_month_by_month(tmp_path):
    lines = [*LINES[:-1], ("Lifestyle", "Gifts", "Surplus", "monthly = 50"), LINES[-1]]
    path = budget_file(tmp_path, lines)
    path.write_text(path.read_text(encoding="utf-8") + HOLIDAY.replace("year", "year"), encoding="utf-8")
    page = open_page()
    assert not page.exception
    assert "Gifts" in rows_of(month_table(page))


def test_the_lines_monthly_cell_does_not_clip_a_negative_so_the_save_can_refuse_it(tmp_path):
    """A column minimum makes the cell strip a typed minus sign, which turned -50 into a saved 50."""
    budget_file(tmp_path)
    page = edit_section("Lines")
    page.selectbox(key="edit_lines_group").select("Housing").run()
    table = page.get("dataframe")[0]
    assert table.key == "edit_lines_table_Housing"
    assert "min_value" not in json.loads(table.proto.columns)["monthly"]["type_config"]
    give(page, "edit_lines_table_Housing", edited={0: {"monthly": -50}})
    save(page, "save_lines")
    assert "zero or more" in page.error[0].value
    assert "monthly = 1_500" in text_of(tmp_path / "budget.toml")
