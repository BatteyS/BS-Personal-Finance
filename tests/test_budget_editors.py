"""Phase 8, the page's editors as pure functions (lines of one group, groups, adjustments, classes, the
starter set) and the writes behind them: with_lines, with_adjustments, with_classes, the mixed-table check
and actions.save_budget. Made-up data only; the figures are in test_budget_shaping.py."""

import shutil
import tomllib
from pathlib import Path

import pytest

import actions
import budget
import config
from test_budget_shaping import (BASE_LINES, EXAMPLE, GIFTS, SET_300, SET_300_YEAR, adjustment, class_tables, plan_of,
                                 reclassed, shaped, without)

HERE = Path(__file__).resolve().parent
SURPLUS_TABLE = '[[line]]\ngroup = "Surplus"\nitem = "Unallocated"\nclass = "Surplus"\nfrom = "surplus"\n'


@pytest.fixture(autouse=True)
def data_folder(tmp_path, monkeypatch):
    """The budget the page reads and writes is tmp_path's budget.toml, which `shaped` writes."""
    shutil.copyfile(HERE / "accounts.toml", tmp_path / "accounts.toml")
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")


def apply(monkeypatch, path: Path, edit: dict) -> dict:
    """Write an edit the way the page does (actions.save_budget) to this file, and load the result."""
    plan = budget.load(path)
    monkeypatch.setattr(config, "BUDGET_PATH", path)
    actions.save_budget(edit, plan)
    return budget.load(path)


def rows_of(plan: dict, group: str) -> list[dict]:
    return budget.line_editor_rows(plan, group)


def items_of(edit: dict, group: str) -> list[str]:
    return [line["item"] for _, line in edit["line"] if line["group"] == group]


def new_row(**changes) -> dict:
    return {"no": None, "item": "New thing", "group": "Food", "class": "Discretionary", "source": "Typed", "monthly": 5.0,
            "covers": None, "category": None, "saving": False, "note": "", "remove": False, "at": None, **changes}


# ---------------------------------------------------------------- writing tables

def test_with_lines_moves_tables_keeping_the_comment_above_each_and_the_comment_after_the_last():
    text = ("[income]\na = 1\n\n# first\n[[line]]\nitem = \"A\"\ngroup = \"G\"\n\n# second, two lines\n# of comment\n"
            "[[line]]\nitem = \"B\"\ngroup = \"G\"\n\n[[line]]\nitem = \"C\"\ngroup = \"G\"\n\n# after the last table\n")
    lines = [(2, {"item": "C", "group": "G"}), (0, {"item": "A", "group": "G"}), (1, {"item": "B", "group": "G"})]
    assert budget.with_lines(text, lines) == (
        "[income]\na = 1\n\n[[line]]\nitem = \"C\"\ngroup = \"G\"\n\n# first\n[[line]]\nitem = \"A\"\ngroup = \"G\"\n\n"
        "# second, two lines\n# of comment\n[[line]]\nitem = \"B\"\ngroup = \"G\"\n\n# after the last table\n")
    assert budget.with_lines(text, [(i, {"item": name, "group": "G"}) for i, name in enumerate("ABC")]) == text  # byte for byte


def test_with_lines_gathers_a_file_whose_groups_are_apart():
    text = ('[[line]]\ngroup = "X"\nitem = "x1"\n\n[[line]]\ngroup = "Y"\nitem = "y1"\n\n# the second X line\n'
            '[[line]]\ngroup = "X"\nitem = "x2"\n')
    same = [(0, {"group": "X", "item": "x1"}), (1, {"group": "Y", "item": "y1"}), (2, {"group": "X", "item": "x2"})]
    changed = [*same[:2], (2, {"group": "X", "item": "x2", "note": "n"})]
    for result in (budget.with_lines(text, changed), budget.with_lines(text, same)):
        assert [line["item"] for line in tomllib.loads(result)["line"]] == ["x1", "x2", "y1"]
        assert "# the second X line\n[[line]]\ngroup = \"X\"\nitem = \"x2\"" in result  # its comment went with it
    assert 'note = "n"' in budget.with_lines(text, changed)


def test_a_comment_after_a_key_stays_with_its_table_and_unknown_keys_survive_a_move():
    text = ('[[line]]\ngroup = "G"\nitem = "A"\nhint = "mine"  # keep\n# about A\n\n'
            '[[line]]\ngroup = "G"\nitem = "B"\n')
    moved = budget.with_lines(text, [(1, {"group": "G", "item": "B"}), (0, {"group": "G", "item": "A"})])
    assert moved.index('item = "B"') < moved.index('item = "A"')
    assert 'hint = "mine"  # keep\n# about A' in moved


def test_a_new_array_goes_at_the_end_and_an_empty_one_is_removed():
    added = budget.with_adjustments(EXAMPLE, [(None, {"item": "Travel", "months": [6], "year": 2027, "add": 500})])
    assert added.startswith(EXAMPLE.rstrip("\n"))
    assert added.endswith('\n\n[[adjustment]]\nitem = "Travel"\nmonths = [6]\nyear = 2027\nadd = 500\n')
    assert budget.with_adjustments(added, []).rstrip() == EXAMPLE.rstrip()
    assert budget.with_adjustments(EXAMPLE, []) == EXAMPLE
    assert budget.with_classes(EXAMPLE, [(None, {"name": name}) for name in budget.CLASSES]) == EXAMPLE  # the default writes none
    written = budget.with_classes(EXAMPLE, [(None, {"name": "Wants"}), (None, {"name": "Surplus"})])
    assert written.endswith('[[class]]\nname = "Wants"\n\n[[class]]\nname = "Surplus"\n')
    assert "\n[[class]]" not in budget.with_classes(written, [(None, {"name": name}) for name in budget.CLASSES])


CLOSED = ('[[line]]\ngroup = "G"\nitem = "A"\namount = 1\n# about A, under its last key\n\n'
          '# Closing note\n# second line\n')


def test_a_new_table_goes_before_a_comment_closing_the_file():
    adjustment = {"item": "A", "months": [6], "year": 2027, "add": 5}
    added = budget.with_adjustments(CLOSED, [(None, adjustment)])
    assert added == ('[[line]]\ngroup = "G"\nitem = "A"\namount = 1\n# about A, under its last key\n\n'
                     '[[adjustment]]\nitem = "A"\nmonths = [6]\nyear = 2027\nadd = 5\n\n'
                     '# Closing note\n# second line\n')
    assert budget.with_adjustments(added, []) == CLOSED
    classes = budget.with_classes(CLOSED, [(None, {"name": "Wants"}), (None, {"name": "Surplus"})])
    assert classes.endswith('[[class]]\nname = "Surplus"\n\n# Closing note\n# second line\n')
    assert classes.index("[[class]]") < classes.index("# Closing note")
    assert budget.with_adjustments(CLOSED.replace("\n", "\r\n"), [(None, adjustment)]).endswith(
        "# Closing note\r\n# second line\r\n")


def test_a_comment_under_the_last_table_stays_with_it_when_a_table_is_added():
    text = '[[line]]\ngroup = "G"\nitem = "A"\namount = 1\n# belongs to A\n'
    added = budget.with_adjustments(text, [(None, {"item": "A", "months": [6], "year": 2027, "add": 5})])
    assert added.startswith(text + "\n[[adjustment]]")
    assert added.count("# belongs to A") == 1


def test_a_mixed_file_is_refused_by_every_save_from_the_page_and_left_as_it_was(tmp_path, monkeypatch):
    path = shaped(tmp_path, lines=BASE_LINES[:-1])
    mixed = path.read_text(encoding="utf-8") + "\n" + SET_300 + "\n" + SURPLUS_TABLE
    path.write_text(mixed, encoding="utf-8")
    plan = budget.load(path)  # it still loads
    with pytest.raises(budget.BudgetError, match=r"mixes its \[\[line\]\], \[\[adjustment\]\] and \[\[class\]\] tables"):
        actions.save_budget_inputs({"income": {"salary": 70_000}})
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 250.0
    with pytest.raises(budget.BudgetError, match="Put each kind together, lines first, and save again"):
        actions.save_budget(budget.edited_group_lines(plan, "Food", rows), plan)
    assert path.read_text(encoding="utf-8") == mixed and not list(tmp_path.glob("*.new"))
    plain = shaped(tmp_path, subfolder="plain")  # only [[line]] tables: written as today, without the check
    monkeypatch.setattr(config, "BUDGET_PATH", plain)
    assert actions.save_budget_inputs({"income": {"salary": 70_000}})
    budget.check_tables_together(EXAMPLE)
    budget.check_tables_together(plain.read_text(encoding="utf-8") + "\n" + SET_300)


def test_a_section_between_the_lines_stops_an_inputs_save_and_stays_where_it_is_in_a_lines_save(tmp_path):
    path = shaped(tmp_path)
    text = path.read_text(encoding="utf-8")
    start, end = text.index("[hsa]"), text.index("[employer_match]")
    food = text.index('[[line]]\ngroup = "Food"')
    split = text[:start] + text[end:food] + text[start:end] + "# --- eating ---\n" + text[food:]
    path.write_text(split, encoding="utf-8")
    with pytest.raises(budget.BudgetError, match=r"another section between its \[\[line\]\] tables"):
        actions.save_budget_inputs({"income": {"salary": 61_000}})
    assert path.read_text(encoding="utf-8") == split
    with pytest.raises(budget.BudgetError, match="in a way the page can't edit safely"):  # not another section's fault
        budget.with_inputs(text.replace("[[line]]", '[["line"]]', 2).replace('[["line"]]', "[[line]]", 1), {"income": {"salary": 1}})
    plan = budget.load(path)
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 251.0
    assert actions.save_budget(budget.edited_group_lines(plan, "Food", rows), plan)
    old, new = split.splitlines(), path.read_text(encoding="utf-8").splitlines()
    assert len(old) == len(new) and [b for a, b in zip(old, new) if a != b] == ["monthly = 251"]


# ---------------------------------------------------------------- saving

def test_an_untouched_editor_gives_the_file_back_byte_for_byte(tmp_path):
    path = shaped(tmp_path, SET_300, class_tables("Necessary", "Discretionary", "Surplus"))
    before = path.read_text(encoding="utf-8")
    plan = budget.load(path)
    blank = {**dict.fromkeys(new_row()), "monthly": float("nan"), "saving": False, "remove": False}  # a row added and left empty
    for group in budget.group_names(plan):
        edit = budget.edited_group_lines(plan, group, [*rows_of(plan, group), blank])
        assert budget.edit_changes_nothing(edit, plan)
        text = budget.with_lines(before, edit["line"])
        assert budget.with_classes(budget.with_adjustments(text, edit["adjustment"]), edit["class"]) == before
        assert not actions.save_budget(edit, plan)
    for edit in (budget.edited_groups(plan, budget.group_rows(plan)), budget.edited_classes(plan, budget.class_rows(plan)),
                 budget.edited_adjustments(plan, budget.adjustment_rows(plan))):
        assert budget.edit_changes_nothing(edit, plan) and not actions.save_budget(edit, plan)
    assert path.read_text(encoding="utf-8") == before


def test_a_save_that_changes_nothing_writes_nothing_whatever_the_files_order(tmp_path):
    lines = [*BASE_LINES[:-1], ("Food", "Coffee", "Discretionary", "monthly = 6"), BASE_LINES[-1]]
    lines.insert(-2, ("Housing", "Parking", "Necessary", "monthly = 9"))  # Food, Lifestyle, Housing, Food
    path = shaped(tmp_path, lines=lines)
    before = path.read_text(encoding="utf-8")
    plan = budget.load(path)
    assert not actions.save_budget(budget.edited_group_lines(plan, "Food", rows_of(plan, "Food")), plan)
    assert path.read_text(encoding="utf-8") == before  # Food's lines are apart, and stay so
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 7.0
    assert actions.save_budget(budget.edited_group_lines(plan, "Food", rows), plan)
    saved = [line["item"] for line in budget.load(path)["line"] if line["group"] == "Food"]
    positions = [index for index, line in enumerate(budget.load(path)["line"]) if line["group"] == "Food"]
    assert positions == list(range(positions[0], positions[0] + len(saved)))  # gathered the first time something changed


def test_save_budget_refuses_a_file_whose_adjustments_alone_changed_since_the_page_showed_it(tmp_path):
    path = shaped(tmp_path, SET_300)
    plan = budget.load(path)
    path.write_text(path.read_text(encoding="utf-8").replace("set = 300", "set = 310"), encoding="utf-8")
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 250.0
    with pytest.raises(budget.BudgetError, match="changed after the page showed it"):
        actions.save_budget(budget.edited_group_lines(plan, "Food", rows), plan)
    assert "monthly = 250" not in path.read_text(encoding="utf-8")


def test_save_budget_refuses_a_file_whose_classes_alone_changed_since_the_page_showed_it(tmp_path, monkeypatch):
    path = shaped(tmp_path, class_tables("Necessary", "Discretionary", "Surplus"))
    plan = budget.load(path)
    path.write_text(path.read_text(encoding="utf-8") + '\n[[class]]\nname = "Other"\n', encoding="utf-8")
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 250.0
    with pytest.raises(budget.BudgetError, match="changed after the page showed it"):
        actions.save_budget(budget.edited_group_lines(plan, "Food", rows), plan)


def test_save_budget_writes_lines_adjustments_and_classes_in_one_checked_write(tmp_path, monkeypatch):
    path = shaped(tmp_path, SET_300)
    plan = budget.load(path)
    rows = budget.class_rows(plan)
    rows[1]["class"] = "Wants"
    saved = apply(monkeypatch, path, budget.edited_classes(plan, rows))
    assert budget.class_names(saved) == ["Necessary", "Wants", "Surplus"]
    assert {line["class"] for line in saved["line"]} == {"Necessary", "Wants", "Surplus"}
    assert saved["adjustment"] == plan["adjustment"] and not list(tmp_path.glob("*.new"))
    before = path.read_text(encoding="utf-8")
    plan = budget.load(path)
    new = {"line": GIFTS, "year": None, "months": ["January"], "change": "Set to $", "amount": 600.0,
           "funding": "Keep the year's total", "note": "", "remove": False, "at": None}
    refused = budget.edited_adjustments(plan, [*budget.adjustment_rows(plan), new])
    with pytest.raises(budget.BudgetError, match=r"adjustment 2 \(Gifts & donations\).*takes Feb below \$0"):
        actions.save_budget(refused, plan)
    assert path.read_text(encoding="utf-8") == before  # nothing written


def test_a_new_adjustment_row_with_no_funding_cell_is_read_as_from_surplus(tmp_path, monkeypatch):
    path = shaped(tmp_path, SET_300_YEAR)
    plan = budget.load(path)
    new = {"line": GIFTS, "year": 2027.0, "months": ["November"], "change": "Add $", "amount": 50.0,
           "funding": None, "note": "", "remove": False, "at": None}
    saved = apply(monkeypatch, path, budget.edited_adjustments(plan, [*budget.adjustment_rows(plan), new]))
    assert saved["adjustment"][-1] == {"item": GIFTS, "months": [11], "year": 2027, "add": 50}


def test_a_first_save_of_the_page_starts_from_the_example_and_keeps_its_explanation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BUDGET_PATH", tmp_path / "mine" / "budget.toml")
    plan = budget.load(budget.BUDGET_EXAMPLE)
    rows = budget.class_rows(plan)
    rows[1]["class"] = "Wants"
    assert actions.save_budget(budget.edited_classes(plan, rows), plan)
    text = config.BUDGET_PATH.read_text(encoding="utf-8")
    assert text.startswith(actions.FIRST_BUDGET) and "# [[adjustment]]" not in text.split("[income]")[0].replace("#   [[adjustment]]", "")
    assert "#   [[adjustment]]\n#   item = \"Gifts & donations\"" in text  # the commented samples came along
    assert budget.class_names(budget.load(config.BUDGET_PATH)) == ["Necessary", "Wants", "Surplus"]


def test_the_examples_commented_adjustments_are_under_a_thousand_and_sit_after_the_lone_hash():
    head, _, explanation = EXAMPLE.partition("\n#\n")
    assert "[[adjustment]]" not in head and "#   [[adjustment]]" in explanation
    assert explanation.index("#   [[adjustment]]") < explanation.index("\n[income]")
    assert [table for table in budget.load(budget.BUDGET_EXAMPLE).get("adjustment", [])] == []  # none active
    block = explanation[explanation.index("#   [[adjustment]]"):explanation.index("# Classes default")]
    uncommented = "\n".join(line[4:] for line in block.splitlines() if line.startswith("#   "))
    samples = tomllib.loads(uncommented)["adjustment"]
    assert len(samples) == 2 and all(value < 1_000 for table in samples for value in (table.get("set", 0), table.get("add", 0)))


# ---------------------------------------------------------------- the Lines editor

def test_a_row_given_a_new_number_lands_there_moved_up_and_moved_down(tmp_path):
    lines = [*BASE_LINES[:-1], ("Food", "Coffee", "Discretionary", "monthly = 20"), ("Food", "Snacks", "Discretionary", "monthly = 10"),
             BASE_LINES[-1]]
    plan = plan_of(tmp_path, lines=lines)
    rows = rows_of(plan, "Food")
    assert [(row["no"], row["item"]) for row in rows] == [(1, "Dining out"), (2, "Coffee"), (3, "Snacks")]
    up = [{**row, "no": 1 if row["item"] == "Snacks" else row["no"]} for row in rows]
    down = [{**row, "no": 3 if row["item"] == "Dining out" else row["no"]} for row in rows]
    assert items_of(budget.edited_group_lines(plan, "Food", up), "Food") == ["Snacks", "Dining out", "Coffee"]
    assert items_of(budget.edited_group_lines(plan, "Food", down), "Food") == ["Coffee", "Snacks", "Dining out"]
    assert items_of(budget.edited_group_lines(plan, "Food", [*rows, new_row()]), "Food") == [
        "Dining out", "Coffee", "Snacks", "New thing"]  # no number: last
    assert items_of(budget.edited_group_lines(plan, "Food", [*rows, new_row(no=2)]), "Food") == [
        "Dining out", "New thing", "Coffee", "Snacks"]  # a number: before the row that had it


def test_a_new_row_joins_its_group_before_the_surplus_line_when_that_is_there(tmp_path):
    plan = plan_of(tmp_path)
    edit = budget.edited_group_lines(plan, "Surplus", [*rows_of(plan, "Surplus"), new_row(group="Surplus")])
    assert [line["item"] for _, line in edit["line"]][-2:] == ["New thing", "Unallocated"]
    empty = new_row(item=None, monthly=float("nan"), note=None, group=None, **{"class": None, "source": None, "saving": None})
    assert budget.edit_changes_nothing(budget.edited_group_lines(plan, "Food", [*rows_of(plan, "Food"), empty]), plan)


def test_a_new_row_with_only_its_defaults_is_a_row_the_user_added_and_is_refused_for_what_it_lacks(tmp_path):
    plan = plan_of(tmp_path)
    defaults = new_row(item=None, monthly=float("nan"), note=None)  # the table's own group, class, source and tick
    with pytest.raises(budget.BudgetError, match=r"Row \d+: each line needs a line item"):
        budget.edited_group_lines(plan, "Food", [*rows_of(plan, "Food"), defaults])
    row = {"line": None, "year": float("nan"), "months": [], "change": "Set to $", "amount": float("nan"),
           "funding": "From surplus", "note": None, "remove": False, "at": None}
    with pytest.raises(budget.BudgetError, match="choose the line it changes"):
        budget.edited_adjustments(plan, [*budget.adjustment_rows(plan), row])


def test_the_lines_editor_writes_a_move_with_the_comment_above_its_table(tmp_path, monkeypatch):
    path = shaped(tmp_path)
    marker = '[[line]]\ngroup = "Transportation"\nitem = "CTA 30-day pass"'
    path.write_text(path.read_text(encoding="utf-8").replace(marker, "# the pass\n" + marker), encoding="utf-8")
    plan = budget.load(path)
    rows = rows_of(plan, "Transportation")
    rows[0]["no"] = 3  # the pass goes after the benefit
    saved = apply(monkeypatch, path, budget.edited_group_lines(plan, "Transportation", rows))
    assert [line["item"] for line in saved["line"] if line["group"] == "Transportation"] == [
        "Employer commuter benefit", "CTA 30-day pass"]
    after = path.read_text(encoding="utf-8")
    assert "# the pass\n" + marker in after and after.index("Employer commuter benefit") < after.index("# the pass")


def test_a_rename_and_a_removal_reach_adjustments_and_covers(tmp_path, monkeypatch):
    path = shaped(tmp_path, SET_300, adjustment("CTA 30-day pass", [6], "set = 30"), adjustment("Travel", [6], "add = 5"))
    plan = budget.load(path)
    rows = rows_of(plan, "Lifestyle")
    rows[0]["item"] = "Presents"
    rows[1]["remove"] = True  # Travel goes, and its adjustment with it
    edit = budget.edited_group_lines(plan, "Lifestyle", rows)
    assert edit["notes"] == ["1 adjustment went with its line."]
    saved = apply(monkeypatch, path, edit)
    assert [adj["item"] for adj in saved["adjustment"]] == ["Presents", "CTA 30-day pass"]
    transit = rows_of(saved, "Transportation")
    transit[0]["item"] = "Ventra pass"
    saved = apply(monkeypatch, path, budget.edited_group_lines(saved, "Transportation", transit))
    assert {line["item"]: line.get("covers") for line in saved["line"]}["Employer commuter benefit"] == "Ventra pass"
    assert {line["item"]: line.get("category") for line in saved["line"]}["Ventra pass"] == "transit"  # as by its old name
    assert [adj["item"] for adj in saved["adjustment"]] == ["Presents", "Ventra pass"]


def test_two_adjustments_going_with_one_line_say_so(tmp_path):
    plan = plan_of(tmp_path, adjustment("Travel", [6], "add = 5"), adjustment("Travel", [7], "add = 5"))
    rows = rows_of(plan, "Lifestyle")
    rows[1]["remove"] = True
    assert budget.edited_group_lines(plan, "Lifestyle", rows)["notes"] == ["2 adjustments went with their line."]


@pytest.mark.parametrize(("change", "message"), [
    (lambda rows: rows[0].update(item="Travel"), "Two lines are called Travel"),
    (lambda rows: rows[0].update(source="hsa"), "HSA and Gifts & donations both take hsa"),
    (lambda rows: rows[0].update(source="lottery"), "source must be Typed or one of"),
    (lambda rows: rows[0].update(source="surplus"), "only the surplus line takes the surplus"),
    (lambda rows: rows[0].update(monthly=None), "Gifts & donations: type its monthly amount"),
    (lambda rows: rows[0].update(monthly=-1.0), "zero or more"),
    (lambda rows: rows[0].update(group="Nowhere"), "Nowhere isn't a group"),
    (lambda rows: rows[0].update(**{"class": "Treats"}), "class must be one of"),
    (lambda rows: rows[0].update(item=" "), "Row 1: each line needs a line item"),
    (lambda rows: rows[0].update(at=99), "doesn't match budget.toml's lines"),
])
def test_rows_that_cannot_be_lines_are_named(tmp_path, change, message):
    plan = plan_of(tmp_path, SET_300)
    rows = rows_of(plan, "Lifestyle")
    change(rows)
    with pytest.raises(budget.BudgetError, match=message):
        budget.edited_group_lines(plan, "Lifestyle", rows)


def test_a_typed_line_made_calculated_drops_its_amount_and_is_refused_while_it_has_adjustments(tmp_path):
    lines = without("Medicare")  # a source nobody takes
    plan = plan_of(tmp_path, SET_300, lines=lines)
    rows = rows_of(plan, "Lifestyle")
    rows[0]["source"] = "medicare"
    with pytest.raises(budget.BudgetError, match=r"Gifts & donations has adjustments, which a calculated line can't take: "
                                                 "remove them first"):
        budget.edited_group_lines(plan, "Lifestyle", rows)
    plain = plan_of(tmp_path, lines=lines, subfolder="plain")
    rows = rows_of(plain, "Lifestyle")
    rows[0].update(source="medicare")  # its Monthly cell still holds 50: a calculated line takes none
    line = {line["item"]: line for _, line in budget.edited_group_lines(plain, "Lifestyle", rows)["line"]}[GIFTS]
    assert line["from"] == "medicare" and "monthly" not in line


def test_a_calculated_line_made_typed_needs_an_amount_and_stops_counting_in_the_taxes(tmp_path, monkeypatch):
    path = shaped(tmp_path)
    plan = budget.load(path)
    rows = rows_of(plan, "Pre-tax savings")
    assert rows[0]["now"] == pytest.approx(10_000 / 12) and rows[0]["monthly"] is None
    typed = rows_of(plan, "Pre-tax savings")
    typed[0]["monthly"] = 1.0  # an amount on a line that is still calculated
    with pytest.raises(budget.BudgetError, match="takes no monthly amount"):
        budget.edited_group_lines(plan, "Pre-tax savings", typed)
    rows[0]["source"] = budget.TYPED
    with pytest.raises(budget.BudgetError, match=r"401\(k\): type its monthly amount \(Now shows what it comes to\)"):
        budget.edited_group_lines(plan, "Pre-tax savings", rows)
    rows[0]["monthly"] = 800.0
    saved = apply(monkeypatch, path, budget.edited_group_lines(plan, "Pre-tax savings", rows))
    line = {line["item"]: line for line in saved["line"]}["401(k)"]
    assert line["monthly"] == 800 and "from" not in line
    assert budget.tax_calculation(saved)["retirement_401k"] == 0  # a plain line from then on


def test_a_file_with_two_commuter_benefits_can_be_edited(tmp_path):
    second = '''[[line]]\ngroup = "Food"\nitem = "Meal benefit"\nclass = "Necessary"\nfrom = "commuter_benefit"\ncovers = "Groceries"\n'''
    path = tmp_path / "budget.toml"
    path.write_text(EXAMPLE + "\n" + second, encoding="utf-8")
    plan = budget.load(path)
    rows = rows_of(plan, "Lifestyle")
    rows[0]["monthly"] = 1.0
    assert "Meal benefit" in items_of(budget.edited_group_lines(plan, "Lifestyle", rows), "Food")


def test_a_line_the_commuter_benefit_covers_cannot_be_removed_while_the_benefit_stays(tmp_path):
    plan = plan_of(tmp_path)
    rows = rows_of(plan, "Transportation")
    rows[0]["remove"] = True
    with pytest.raises(budget.BudgetError, match="CTA 30-day pass can't be removed while Employer commuter benefit covers it"):
        budget.edited_group_lines(plan, "Transportation", rows)
    rows[1]["remove"] = True
    assert "CTA 30-day pass" not in items_of(budget.edited_group_lines(plan, "Transportation", rows), "Transportation")


def test_the_surplus_line_cannot_be_removed_or_given_another_source(tmp_path):
    plan = plan_of(tmp_path)
    rows = rows_of(plan, "Surplus")
    rows[0]["source"] = "hsa"
    with pytest.raises(budget.BudgetError, match="surplus line, which can't be given another source"):
        budget.edited_group_lines(plan, "Surplus", rows)
    rows[0].update(source="surplus", remove=True)
    with pytest.raises(budget.BudgetError, match="surplus line can't be removed"):
        budget.edited_group_lines(plan, "Surplus", rows)


def test_a_commuter_benefit_needs_a_line_to_cover_that_stays(tmp_path):
    plan = plan_of(tmp_path)
    for covers in ("Metra", None):
        rows = rows_of(plan, "Transportation")
        rows[1]["covers"] = covers
        with pytest.raises(budget.BudgetError, match="Employer commuter benefit: choose the line it covers"):
            budget.edited_group_lines(plan, "Transportation", rows)
    rows = rows_of(plan, "Transportation")
    rows[1]["covers"] = "Employer commuter benefit"
    with pytest.raises(budget.BudgetError, match="can't cover itself"):
        budget.edited_group_lines(plan, "Transportation", rows)


def test_a_line_moved_to_another_group_goes_to_its_end_and_keeps_counting_as_saving(tmp_path, monkeypatch):
    path = shaped(tmp_path)
    plan = budget.load(path)
    rows = rows_of(plan, "Pre-tax savings")
    assert rows[0]["saving"] is True
    rows[0]["group"] = "Food"
    edit = budget.edited_group_lines(plan, "Pre-tax savings", rows)
    assert [(line["item"], line.get("saving")) for _, line in edit["line"] if line["group"] == "Food"] == [
        ("Dining out", None), ("401(k)", True)]  # its group no longer says it saves, so the line does
    saved = apply(monkeypatch, path, edit)
    assert budget.summary_by_class(saved, budget.line_items(saved))[1].iloc[1]["monthly"] == pytest.approx(
        budget.summary_by_class(plan, budget.line_items(plan))[1].iloc[1]["monthly"])


def test_the_saving_tick_is_written_only_when_it_differs_from_the_groups_name(tmp_path):
    plan = plan_of(tmp_path)
    rows = rows_of(plan, "Food")
    rows[0]["saving"] = True
    assert {line["item"]: line for _, line in budget.edited_group_lines(plan, "Food", rows)["line"]}["Dining out"]["saving"] is True
    rows = rows_of(plan, "Pre-tax savings")
    rows[0]["saving"] = False
    assert {line["item"]: line for _, line in budget.edited_group_lines(plan, "Pre-tax savings", rows)["line"]}["401(k)"]["saving"] is False
    surplus = rows_of(plan, "Surplus")
    assert surplus[0]["saving"] is True
    surplus[0]["saving"] = False  # ignored: the Surplus class counts through its class
    edit = budget.edited_group_lines(plan, "Surplus", surplus)
    assert "saving" not in {line["item"]: line for _, line in edit["line"]}["Unallocated"]
    plain = rows_of(plan, "Food")
    assert budget.edit_changes_nothing(budget.edited_group_lines(plan, "Food", plain), plan)  # an untouched tick writes nothing


def test_a_calculated_row_and_a_typed_row_show_what_the_table_needs(tmp_path):
    plan = plan_of(tmp_path)
    row = {row["item"]: row for row in rows_of(plan, "Transportation")}
    assert row["Employer commuter benefit"]["source"] == "commuter_benefit" and row["Employer commuter benefit"]["covers"] == "CTA 30-day pass"
    assert row["Employer commuter benefit"]["now"] == -50.0 and row["CTA 30-day pass"]["source"] == "Typed"
    assert row["CTA 30-day pass"]["monthly"] == 75 and row["CTA 30-day pass"]["covers"] is None
    assert row["CTA 30-day pass"]["category"] == "transit"
    assert row["CTA 30-day pass"]["at"] == [line["item"] for line in plan["line"]].index("CTA 30-day pass")


# ---------------------------------------------------------------- the Groups editor

def test_the_groups_editor_reorders_renames_and_removes_whole_groups(tmp_path):
    plan = plan_of(tmp_path)
    rows = budget.group_rows(plan)
    assert [row["group"] for row in rows] == ["Taxes", "Pre-tax savings", "After-tax savings", "Health", "Housing",
                                              "Transportation", "Food", "Lifestyle", "Surplus"]
    assert {row["group"]: row["lines"] for row in rows}["Housing"] == 2
    next(row for row in rows if row["group"] == "Housing")["no"] = 1
    first = budget.edited_groups(plan, rows)["line"][0][1]
    assert (first["group"], first["item"]) == ("Housing", "Rent")
    rows = budget.group_rows(plan)
    rows[1]["group"] = "Payroll savings"
    renamed = {line["item"]: line for _, line in budget.edited_groups(plan, rows)["line"]}
    assert renamed["401(k)"]["group"] == "Payroll savings" and renamed["401(k)"]["saving"] is True  # the saving row doesn't move
    assert "saving" not in renamed["Roth IRA"]
    rows = budget.group_rows(plan)
    rows[1]["group"] = "Taxes"
    with pytest.raises(budget.BudgetError, match="Two groups can't share the name Taxes"):
        budget.edited_groups(plan, rows)
    rows = budget.group_rows(plan)
    next(row for row in rows if row["group"] == "Food")["remove"] = True
    with pytest.raises(budget.BudgetError, match="Food has 1 line: tick Delete the lines of removed groups"):
        budget.edited_groups(plan, rows)
    assert "Dining out" not in [line["item"] for _, line in budget.edited_groups(plan, rows, delete_lines=True)["line"]]
    rows = budget.group_rows(plan)
    next(row for row in rows if row["group"] == "Surplus")["remove"] = True
    with pytest.raises(budget.BudgetError, match="Surplus holds the surplus line"):
        budget.edited_groups(plan, rows, delete_lines=True)


def test_a_renamed_group_into_the_saving_names_keeps_the_saving_row_where_it_was(tmp_path):
    plan = plan_of(tmp_path)
    rows = budget.group_rows(plan)
    next(row for row in rows if row["group"] == "Food")["group"] = "After-tax savings"
    rows[2]["group"] = "Post-tax stuff"
    lines = {line["item"]: line for _, line in budget.edited_groups(plan, rows)["line"]}
    assert lines["Roth IRA"]["saving"] is True and lines["Dining out"]["saving"] is False  # neither moves the saving row


def test_removing_a_group_takes_its_adjustments_with_it(tmp_path):
    plan = plan_of(tmp_path, SET_300, adjustment("Travel", [6], "add = 5"))
    rows = budget.group_rows(plan)
    next(row for row in rows if row["group"] == "Lifestyle")["remove"] = True
    edit = budget.edited_groups(plan, rows, delete_lines=True)
    assert edit["adjustment"] == []
    assert edit["notes"] == ["2 lines went with their group.", "2 adjustments went with their lines."]


def test_removing_a_group_whose_line_the_benefit_covers_is_refused(tmp_path):
    lines = []
    for group, item, kind, amount in BASE_LINES:
        if item == "CTA 30-day pass":
            item = "Pass"
        if item == "Employer commuter benefit":
            group, amount = "Elsewhere", amount.replace("CTA 30-day pass", "Pass")
        lines.append((group, item, kind, amount))
    plan = plan_of(tmp_path, lines=lines)
    rows = budget.group_rows(plan)
    next(row for row in rows if row["group"] == "Transportation")["remove"] = True
    with pytest.raises(budget.BudgetError, match="Pass can't be removed while Employer commuter benefit covers it"):
        budget.edited_groups(plan, rows, delete_lines=True)


def test_a_new_group_comes_with_its_first_line_just_before_the_surplus_group(tmp_path):
    plan = plan_of(tmp_path)
    edit = budget.edited_groups(plan, budget.group_rows(plan), new_group={
        "group": "Pets", "item": "Vet", "class": "Necessary", "monthly": 45.0})
    assert [line["group"] for _, line in edit["line"]][-2:] == ["Pets", "Surplus"]
    assert edit["line"][-2][1] == {"group": "Pets", "item": "Vet", "class": "Necessary", "monthly": 45}
    for bad, message in (({"group": "Food", "item": "x", "class": "Necessary", "monthly": 1.0}, "already a group called Food"),
                         ({"group": "", "item": "x", "class": "Necessary", "monthly": 1.0}, "needs a name"),
                         ({"group": "P", "item": "Vet", "class": "Necessary", "monthly": None}, "type its monthly amount"),
                         ({"group": "P", "item": "Vet", "class": "Treat", "monthly": 4.0}, "class must be one of"),
                         ({"group": "P", "item": "Rent", "class": "Necessary", "monthly": 4.0}, "Two lines are called Rent")):
        with pytest.raises(budget.BudgetError, match=message):
            budget.edited_groups(plan, budget.group_rows(plan), new_group=bad)
    with pytest.raises(budget.BudgetError, match="A new group is added under the table"):
        budget.edited_groups(plan, [*budget.group_rows(plan), {"no": None, "group": "Stray", "lines": 0, "remove": False, "was": None}])


# ---------------------------------------------------------------- the Adjustments editor

def test_the_adjustments_editor_turns_rows_into_adjustments_and_every_refusal_shows_at_save(tmp_path, monkeypatch):
    path = shaped(tmp_path, SET_300_YEAR, adjustment("Travel", [6], "add = 2_000", year=2027, note="Trip"))
    plan = budget.load(path)
    rows = budget.adjustment_rows(plan)
    assert rows[0]["months"] == ["November", "December"] and rows[0]["change"] == "Set to $" and rows[0]["year"] is None
    assert rows[0]["funding"] == "Keep the year's total" and rows[1]["year"] == 2027 and rows[1]["change"] == "Add $"
    assert rows[1]["funding"] == "From surplus" and rows[1]["note"] == "Trip"
    assert budget.edit_changes_nothing(budget.edited_adjustments(plan, rows), plan)
    rows[1]["remove"] = True
    new = {"line": "Renter's insurance", "year": float("nan"), "months": ["March"], "change": "Set to $", "amount": 180.0,
           "funding": "Keep the year's total", "note": "", "remove": False, "at": None}
    blank = {"line": None, "year": float("nan"), "months": [], "change": None, "amount": float("nan"), "funding": None,
             "note": None, "remove": False, "at": None}
    saved = apply(monkeypatch, path, budget.edited_adjustments(plan, [*rows, new, blank]))
    assert [(adj["item"], adj["months"]) for adj in saved["adjustment"]] == [(GIFTS, [11, 12]), ("Renter's insurance", [3])]
    assert saved["adjustment"][1] == {"item": "Renter's insurance", "months": [3], "set": 180, "funding": "year"}
    for change, message in (({"line": None}, "choose the line it changes"), ({"line": "Rent2"}, "isn't a typed line"),
                            ({"line": "Federal income tax"}, "isn't a typed line"), ({"months": []}, "choose at least one month"),
                            ({"change": "Multiply"}, "choose Set to"), ({"amount": float("nan")}, "type the amount"),
                            ({"year": 2026.5}, "year is a whole number"), ({"months": ["Smarch"]}, "isn't a month"),
                            ({"funding": "Never"}, "choose From surplus")):
        with pytest.raises(budget.BudgetError, match=message):
            budget.edited_adjustments(plan, [{**new, **change}])
    with pytest.raises(budget.BudgetError, match="doesn't match budget.toml's adjustments"):
        budget.edited_adjustments(plan, [{**new, "at": 9}])


def test_a_change_by_percent_for_one_year_is_written_as_the_file_wants(tmp_path, monkeypatch):
    path = shaped(tmp_path)
    plan = budget.load(path)
    row = {"line": GIFTS, "year": 2026.0, "months": ["Dec", 12.0], "change": "Change by %", "amount": 200.0,
           "funding": "From surplus", "note": "Holiday", "remove": False, "at": None}
    saved = apply(monkeypatch, path, budget.edited_adjustments(plan, [row]))
    assert saved["adjustment"] == [{"item": GIFTS, "year": 2026, "months": [12], "percent": 200, "note": "Holiday"}]
    assert "year = 2026\n" in path.read_text(encoding="utf-8")  # a year is plain, never 2_026
    assert budget.month_numbers(["March", "jun", 4, "11"]) == [3, 4, 6, 11]


# ---------------------------------------------------------------- the Classes editor

def test_the_classes_editor_renames_reorders_and_protects_surplus_and_classes_in_use(tmp_path):
    plan = plan_of(tmp_path)
    rows = budget.class_rows(plan)
    assert [(row["class"], row["lines"]) for row in rows] == [("Necessary", 12), ("Discretionary", 3), ("Surplus", 1)]
    rows[2]["class"] = "Left"
    with pytest.raises(budget.BudgetError, match="Surplus can't be renamed"):
        budget.edited_classes(plan, rows)
    rows = budget.class_rows(plan)
    rows[2]["remove"] = True
    with pytest.raises(budget.BudgetError, match="Surplus can't be removed"):
        budget.edited_classes(plan, rows)
    rows = budget.class_rows(plan)
    rows[1]["remove"] = True
    with pytest.raises(budget.BudgetError, match="Discretionary is used by Dining out, Gifts & donations, Travel"):
        budget.edited_classes(plan, rows)
    rows = budget.class_rows(plan)
    rows[1]["class"] = "Wants"
    rows[0]["no"], rows[1]["no"] = 2, 1
    extra = {"no": None, "class": "Extras", "lines": 0, "remove": False, "was": None}
    edit = budget.edited_classes(plan, [*rows, extra])
    assert [values["name"] for _, values in edit["class"]] == ["Wants", "Necessary", "Surplus", "Extras"]
    assert {line["item"]: line["class"] for _, line in edit["line"]}["Travel"] == "Wants"
    unused = budget.class_rows(plan)
    unused.append({**extra, "remove": True})  # a new row ticked for removal is nothing
    assert budget.edit_changes_nothing(budget.edited_classes(plan, unused), plan)
    dup = budget.class_rows(plan)
    dup[0]["class"] = "Discretionary"
    with pytest.raises(budget.BudgetError, match="Two classes can't share the name Discretionary"):
        budget.edited_classes(plan, dup)
    nameless = budget.class_rows(plan)
    nameless[0]["class"] = ""
    with pytest.raises(budget.BudgetError, match="Each class needs a name"):
        budget.edited_classes(plan, nameless)


def test_a_dropped_necessary_or_discretionary_is_offered_back(tmp_path, monkeypatch):
    lines = reclassed(BASE_LINES, {"Discretionary": "Wants"})
    path = shaped(tmp_path, class_tables("Wants", "Necessary", "Surplus"), lines=lines)
    plan = budget.load(path)
    assert budget.missing_classes(plan) == ["Discretionary"]
    saved = apply(monkeypatch, path, budget.edited_classes(plan, budget.class_rows(plan), restore=["Discretionary"]))
    assert budget.class_names(saved) == ["Wants", "Necessary", "Discretionary", "Surplus"]
    with pytest.raises(budget.BudgetError, match="isn't missing"):
        budget.edited_classes(saved, budget.class_rows(saved), restore=["Necessary"])
    assert budget.missing_classes(plan_of(tmp_path, subfolder="d")) == []


def test_classes_back_to_the_default_remove_the_tables(tmp_path, monkeypatch):
    path = shaped(tmp_path, class_tables("Necessary", "Discretionary", "Surplus"))
    plan = budget.load(path)
    assert budget.edit_changes_nothing(budget.edited_classes(plan, budget.class_rows(plan)), plan)
    rows = budget.class_rows(plan)
    rows[0]["class"] = "Needs"
    renamed = apply(monkeypatch, path, budget.edited_classes(plan, rows))
    assert budget.class_names(renamed) == ["Needs", "Discretionary", "Surplus"]
    rows = budget.class_rows(renamed)
    rows[0]["class"] = "Necessary"
    again = apply(monkeypatch, path, budget.edited_classes(renamed, rows))
    assert "[[class]]" not in path.read_text(encoding="utf-8") and "class" not in again


# ---------------------------------------------------------------- the starter set

def test_the_starter_set_lists_what_the_file_lacks(tmp_path):
    labels = {entry["label"] for entry in budget.starter_missing(plan_of(tmp_path))}
    assert {"Groceries (Food)", "Utilities & phone (4 lines)", "Personal & household (3 lines)",
            "Entertainment & social (Lifestyle)", "Rideshare / Divvy (non-commute) (Transportation)"} <= labels
    assert not any(label.startswith(("Federal income tax", "Rent")) for label in labels)  # not missing
    assert "Lifestyle (4 lines)" not in labels and "Lifestyle (6 lines)" not in labels  # the file has a Lifestyle group
    two = {entry["label"] for entry in budget.starter_missing(plan_of(tmp_path, lines=without("Federal income tax", "Rent"), subfolder="b"))}
    assert {"Federal income tax (Taxes)", "Rent (Housing)"} <= two
    renamed = [(g, "Lease" if i == "Rent" else i, c, a) for g, i, c, a in BASE_LINES]
    assert "Rent (Housing)" in {entry["label"] for entry in budget.starter_missing(plan_of(tmp_path, lines=renamed, subfolder="c"))}
    assert budget.starter_missing(budget.load(budget.BUDGET_EXAMPLE)) == []


def test_adding_back_a_group_whole_and_a_line_to_its_group_at_zero(tmp_path, monkeypatch):
    path = shaped(tmp_path)
    plan = budget.load(path)
    edit = budget.edited_groups(plan, budget.group_rows(plan), starter=[
        "Utilities & phone (4 lines)", "Entertainment & social (Lifestyle)", "Groceries (Food)"])
    items = [(line["group"], line["item"]) for _, line in edit["line"]]
    assert items.index(("Lifestyle", "Entertainment & social")) == items.index(("Lifestyle", "Travel")) + 1
    assert items.index(("Food", "Groceries")) == items.index(("Food", "Dining out")) + 1
    assert items[-5:] == [("Utilities & phone", name) for name in ("Electric", "Gas / heat", "Internet", "Phone")] + [
        ("Surplus", "Unallocated")]
    assert edit["notes"] == ["Added back at $0: Electric, Gas / heat, Internet, Phone, Groceries, Entertainment & social."]
    saved = apply(monkeypatch, path, edit)
    groceries = {line["item"]: line for line in saved["line"]}["Groceries"]
    assert groceries["monthly"] == 0 and groceries["class"] == "Necessary" and "category" not in groceries
    assert {line["item"]: line for line in saved["line"]}["Entertainment & social"]["note"] == "Example amount"
    assert "Groceries (Food)" not in {entry["label"] for entry in budget.starter_missing(saved)}
    assert budget.budget_by_category(saved).set_index("category").loc["groceries", "monthly"] == 0  # compared by its name


def test_the_commuter_benefit_brings_the_line_it_covers_and_a_removed_class_comes_back(tmp_path, monkeypatch):
    kept = [line for line in BASE_LINES if line[1] not in ("Employer commuter benefit", "CTA 30-day pass")]
    kept.insert(-1, ("Transportation", "Rideshare / Divvy (non-commute)", "Discretionary", "monthly = 40"))
    path = shaped(tmp_path, class_tables("Wants", "Discretionary", "Surplus"), lines=reclassed(kept, {"Necessary": "Wants"}))
    plan = budget.load(path)
    saved = apply(monkeypatch, path, budget.edited_groups(plan, budget.group_rows(plan),
                                                          starter=["Employer commuter benefit (Transportation)"]))
    by_item = {line["item"]: line for line in saved["line"]}
    assert by_item["Employer commuter benefit"]["covers"] == "CTA 30-day pass" and by_item["CTA 30-day pass"]["monthly"] == 0
    assert budget.class_names(saved) == ["Wants", "Discretionary", "Necessary", "Surplus"]  # added back too, before Surplus
    with pytest.raises(budget.BudgetError, match="isn't in the starter set"):
        budget.edited_groups(plan, budget.group_rows(plan), starter=["Nonsense (Nowhere)"])


def test_a_groups_save_can_add_back_and_add_a_group_in_one_edit(tmp_path):
    plan = plan_of(tmp_path)
    edit = budget.edited_groups(plan, budget.group_rows(plan), starter=["Groceries (Food)"],
                                new_group={"group": "Pets", "item": "Vet", "class": "Necessary", "monthly": 45.0})
    items = [line["item"] for _, line in edit["line"]]
    assert items.index("Groceries") == items.index("Dining out") + 1 and items.index("Vet") < items.index("Unallocated")
    assert edit["notes"] == ["Added back at $0: Groceries."]


# ---------------------------------------------------------------- the final check's fixes

HEADED = ('[[line]]\ngroup = "G"\nitem = "A"\n\n[[line]]\ngroup = "G"\nitem = "B"\n\n# --- Fun ---\n\n'
          '[[line]]\ngroup = "G"\nitem = "C"\n\n[[line]]\ngroup = "G"\nitem = "D"\n\n# after the last table\n')
HEADING = '# --- Fun ---\n\n[[line]]\ngroup = "G"\nitem = "{}"'


def headed_lines(*names: str, new: str | None = None) -> list:
    """Entries for HEADED's lines, by name, in this order; `new` adds a new line first."""
    entries = [("ABCD".index(name), {"group": "G", "item": name}) for name in names]
    return ([(None, {"group": "G", "item": new})] if new else []) + entries


def test_a_heading_set_off_by_blank_lines_moves_with_the_table_after_it():
    assert HEADING.format("C") in budget.with_lines(HEADED, headed_lines("A", "B", "C", "D", new="N"))  # a line added above
    assert HEADING.format("C") in budget.with_lines(HEADED, headed_lines("C", "D"))  # the lines above it removed
    moved = budget.with_lines(HEADED, headed_lines("A", "B", "D", "C"))
    assert HEADING.format("C") in moved and moved.endswith("\n\n# after the last table\n")
    assert HEADING.format("D") in budget.with_lines(HEADED, headed_lines("A", "B", "D"))  # its table removed: the next takes it
    alone = budget.with_lines(HEADED, headed_lines("A", "B"))  # no table after it left: it goes after the last
    assert alone.endswith('item = "B"\n\n# --- Fun ---\n\n# after the last table\n')
    assert budget.with_lines(HEADED, headed_lines("A", "B", "C", "D")) == HEADED  # nothing moved: byte for byte


def test_a_heading_above_a_group_stays_above_it_when_lines_elsewhere_come_and_go():
    marker = '[[line]]\ngroup = "Lifestyle"\nitem = "Entertainment & social"'
    text = EXAMPLE.replace(marker, "# --- Fun money ---\n\n" + marker)
    entries = list(enumerate(tomllib.loads(text)["line"]))
    after = [entry[1]["item"] for entry in entries].index("Renter's insurance") + 1
    parking = (None, {"group": "Housing", "item": "Parking", "class": "Necessary", "monthly": 30})
    added = [*entries[:after], parking, *entries[after:]]
    taxes_out = [entry for entry in entries if entry[1]["item"] not in ("Social Security", "Medicare")]
    for result in (budget.with_lines(text, added), budget.with_lines(text, taxes_out)):
        assert "# --- Fun money ---\n\n" + marker in result


@pytest.mark.parametrize("change", [
    lambda text: text.replace('[[line]]\ngroup = "Food"', '  [[line]]\ngroup = "Food"', 1),  # an indented header
    lambda text: text.replace('[[line]]\ngroup = "Food"', '[["line"]]\ngroup = "Food"', 1),  # a quoted one
    lambda text: text.replace('item = "Dining out"', 'item = "Dining out"\nnote = """\n[[line]]\n"""', 1),  # one in a string
    lambda text: text.replace('item = "Dining out"', 'item = "Dining out"\nnote = """\n[elsewhere]\n"""', 1),
], ids=["indented", "quoted", "line-in-string", "table-in-string"])
def test_a_file_laid_out_in_a_way_the_page_cant_follow_is_refused_plainly_and_left_as_it_was(tmp_path, change):
    path = shaped(tmp_path)
    odd = change(path.read_text(encoding="utf-8"))
    assert odd != path.read_text(encoding="utf-8")
    path.write_text(odd, encoding="utf-8")
    plan = budget.load(path)  # it still loads, and the other tabs work
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 250.0
    with pytest.raises(budget.BudgetError, match="can't edit safely"):
        actions.save_budget(budget.edited_group_lines(plan, "Food", rows), plan)
    assert path.read_text(encoding="utf-8") == odd and not list(tmp_path.glob("*.new"))


def test_a_sub_table_of_a_line_is_never_re_parented_by_a_reorder(tmp_path, monkeypatch):
    """A [line.extra] table belongs to the [[line]] above it in the file; moving lines around it would hand
    it to another line, so the save is refused and the file left as it was."""
    lines = [("Housing", "Rent", "Necessary", 'monthly = 1_800\n\n[line.extra]\nflag = "belongs to Rent"'),
             ("Housing", "Insurance", "Necessary", "monthly = 10"), ("Housing", "Utilities", "Necessary", "monthly = 20"),
             BASE_LINES[-1]]
    path = shaped(tmp_path, lines=lines)
    before = path.read_text(encoding="utf-8")
    plan = budget.load(path)
    rows = rows_of(plan, "Housing")
    for row in rows:
        row["no"] = {"Rent": 3, "Insurance": 1, "Utilities": 2}[row["item"]]
    with pytest.raises(budget.BudgetError, match="can't edit safely"):
        actions.save_budget(budget.edited_group_lines(plan, "Housing", rows), plan)
    assert path.read_text(encoding="utf-8") == before
    untouched = [{**row, "monthly": 1_700 if row["item"] == "Rent" else row["monthly"]} for row in rows_of(plan, "Housing")]
    assert apply(monkeypatch, path, budget.edited_group_lines(plan, "Housing", untouched))["line"][0]["extra"] == {
        "flag": "belongs to Rent"}  # an edit that moves nothing still goes through


# ---------------------------------------------------------------- found by the overnight fuzz and browser checks

def test_a_starter_line_whose_name_a_typed_line_already_has_is_not_offered_back(tmp_path):
    typed = [(g, i, c, "monthly = 500" if i == "Roth IRA" else a) for g, i, c, a in BASE_LINES]  # a typed Roth IRA
    plan = plan_of(tmp_path, lines=typed)
    assert not any(entry["label"].startswith("Roth IRA") for entry in budget.starter_missing(plan))  # a calculated starter
    for entry in budget.starter_missing(plan):  # and whatever is offered can be added back
        budget.edited_groups(plan, budget.group_rows(plan), starter=[entry["label"]])


@pytest.mark.parametrize("header", ["[[ line ]]", '[["line"]]'])
def test_a_valid_but_unusual_line_header_beside_adjustments_is_not_called_mixed(tmp_path, header):
    text = shaped(tmp_path, SET_300).read_text(encoding="utf-8").replace("[[line]]", header, 1)
    with pytest.raises(budget.BudgetError) as refusal:
        budget.check_tables_together(text)
    assert str(refusal.value) == budget.UNUSUAL_LAYOUT
    mixed = text.replace("[[ line ]]", "[[line]]").replace('[["line"]]', "[[line]]") + "\n" + SURPLUS_TABLE
    with pytest.raises(budget.BudgetError, match="mixes its"):
        budget.check_tables_together(mixed)  # a real mix is still named


LINE_TABLE = '[[line]]\ngroup = "Home"\nitem = "%s"\nclass = "Necessary"\nmonthly = 10\n'
ADJUSTMENT_TABLE = '[[adjustment]]\nitem = "Rent"\nmonths = [12]\nset = 1900\n'
PLAIN_SECTION = "\n[hsa]\nx = 1\n\n"


@pytest.mark.parametrize("text", [
    LINE_TABLE % "Rent" + PLAIN_SECTION + LINE_TABLE % "Ins" + "\n" + ADJUSTMENT_TABLE,
    LINE_TABLE % "Rent" + "\n" + ADJUSTMENT_TABLE + PLAIN_SECTION + ADJUSTMENT_TABLE,
    LINE_TABLE % "Rent" + '\n[[class]]\nname = "Necessary"\n' + PLAIN_SECTION + '[[class]]\nname = "Surplus"\n',
])
def test_a_kind_split_by_a_plain_section_beside_another_kind_is_called_mixed(text):
    with pytest.raises(budget.BudgetError) as refusal:
        budget.check_tables_together(text)
    assert str(refusal.value) == budget.MIXED_TABLES


def test_removing_the_only_adjustment_again_leaves_the_file_as_it_was(tmp_path):
    for text in (EXAMPLE, EXAMPLE.replace("\n", "\r\n")):
        added = budget.replace_tables(text, "adjustment", budget.ADJUSTMENT_KEYS,
                                      [(None, {"item": "Travel", "months": [6], "add": 500})])
        assert budget.replace_tables(added, "adjustment", budget.ADJUSTMENT_KEYS, []) == text


def twin_passes(tmp_path) -> dict:
    """A budget with two lines called CTA 30-day pass; the benefit reads the last, $20."""
    lines = [(g, i, c, "monthly = 20" if i == "CTA 30-day pass" else a) for g, i, c, a in BASE_LINES]
    return plan_of(tmp_path, lines=[("Lifestyle", "CTA 30-day pass", "Necessary", "monthly = 75"), *lines])


@pytest.mark.parametrize(("group", "covers"), [("Lifestyle", "CTA 30-day pass"), ("Transportation", "Old pass")])
def test_renaming_one_of_two_lines_that_share_a_name_keeps_the_benefit_on_the_line_it_read(tmp_path, group, covers):
    plan = twin_passes(tmp_path)
    rows = rows_of(plan, group)
    next(row for row in rows if row["item"] == "CTA 30-day pass")["item"] = "Old pass"
    lines = [line for _, line in budget.edited_group_lines(plan, group, rows)["line"]]
    benefit = next(line for line in lines if line.get("from") == "commuter_benefit")
    assert benefit["covers"] == covers
    assert next(line for line in lines if line["item"] == covers)["monthly"] == 20


def test_removing_the_covered_one_of_two_lines_that_share_a_name_does_not_move_the_benefit_to_a_renamed_one(tmp_path):
    plan = twin_passes(tmp_path)
    lines = [(at, {**line, "item": "Old pass"} if at == 0 else line) for at, line in enumerate(plan["line"])
             if at == 0 or line["item"] != "CTA 30-day pass"]
    with pytest.raises(budget.BudgetError, match="CTA 30-day pass can't be removed while Employer commuter benefit covers it"):
        budget.build_edit(plan, lines)


def test_covers_refuses_a_calculated_line(tmp_path):
    plan = plan_of(tmp_path)
    rows = rows_of(plan, "Transportation")
    rows[1]["covers"] = "Medicare"
    with pytest.raises(budget.BudgetError, match="Employer commuter benefit can't cover Medicare, which is a calculated line"):
        budget.edited_group_lines(plan, "Transportation", rows)


# ---------------------------------------------------------------- where an edited key lands

def test_a_key_the_table_lacked_is_written_in_the_documented_order_not_after_note():
    text = '[[adjustment]]\nitem = "A"\nmonths = [6]\n# about the note\nnote = "Trip"  # kept\nextra = 1\n'
    out = budget.with_adjustments(text, [(0, {"item": "A", "months": [6], "year": 2027, "add": 5, "note": "Trip"})])
    assert out == ('[[adjustment]]\nitem = "A"\nmonths = [6]\nyear = 2027\nadd = 5\n# about the note\n'
                   'note = "Trip"  # kept\nextra = 1\n')
    assert tomllib.loads(out)["adjustment"][0]["year"] == 2027
    # a changed key keeps its place, and with nothing after it a new key goes last
    again = budget.with_adjustments(out, [(0, {"item": "A", "months": [6], "year": 2028, "add": 5, "note": "Trip"})])
    assert again == out.replace("2027", "2028")
    plain = '[[adjustment]]\nitem = "A"\nmonths = [6]\n'
    assert budget.with_adjustments(plain, [(0, {"item": "A", "months": [6], "year": 2027})]).endswith(
        'months = [6]\nyear = 2027\n')


# ---------------------------------------------------------------- who a comment under a table belongs to

def _table(name: str) -> str:
    return f'[[adjustment]]\nitem = "{name}"\nmonths = [1]\n'


def _with(text: str, order: list[int]) -> str:
    tables = tomllib.loads(text)["adjustment"]
    return budget.with_adjustments(text, [(index, tables[index]) for index in order])


def test_a_comment_with_no_blank_line_before_the_next_header_belongs_to_that_next_table():
    text = _table("A") + "# first\n" + _table("B") + "# second\n" + _table("C")
    assert _with(text, [2, 1, 0]) == ("# second\n" + _table("C") + "# first\n" + _table("B") + "\n" + _table("A"))
    assert _with(text, [0, 2]) == _table("A") + "# second\n" + _table("C")  # B went, and its comment with it
    assert _with(text, [1, 2]) == "# first\n" + _table("B") + "# second\n" + _table("C")
    # read back, the comment still sits above the table it moved with
    assert [block["lead"] for block in budget.split_blocks(_with(text, [2, 1, 0]))[1:]] == [
        ["# second\n"], ["# first\n"], []]


def test_a_comment_set_off_by_a_blank_line_stays_with_the_table_above_it():
    text = _table("A") + "# about A\n\n" + _table("B") + "# about B\n\n" + _table("C")
    assert _with(text, [2, 1, 0]) == _table("C") + "\n" + _table("B") + "# about B\n\n" + _table("A") + "# about A\n"
    assert _with(text, [1, 2]) == _table("B") + "# about B\n\n" + _table("C")


# ---------------------------------------------------------------- a section between tables stays put

SECTION = "[extra]\nx = 1\n\n"


def test_a_plain_section_between_tables_stays_where_it_is_when_tables_move():
    text = _table("A") + "\n" + SECTION + _table("B") + "\n" + _table("C") + "\n# closing\n"
    assert _with(text, [0, 1, 2]) == text
    moved = _with(text, [2, 1, 0])
    assert moved == _table("C") + "\n" + SECTION + _table("B") + "\n" + _table("A") + "\n# closing\n"
    assert [table["item"] for table in tomllib.loads(moved)["adjustment"]] == ["C", "B", "A"]
    assert _with(text, [0]) == _table("A") + "\n" + SECTION + "# closing\n"
    assert _with(text, [2]) == _table("C") + "\n" + SECTION + "# closing\n"
    new = {"item": "N", "months": [1]}
    added = budget.with_adjustments(text, [(None, new), (0, tomllib.loads(text)["adjustment"][0])])
    assert added == _table("N") + "\n" + SECTION + _table("A") + "\n# closing\n"


def test_a_heading_before_a_table_that_follows_a_section_moves_with_that_table():
    text = _table("A") + "\n" + SECTION + "# about B\n" + _table("B") + "\n# heading C\n\n" + _table("C")
    moved = _with(text, [0, 2, 1])
    assert moved == (_table("A") + "\n" + SECTION + "# heading C\n\n" + _table("C") + "\n# about B\n" + _table("B"))


# ---------------------------------------------------------------- add then remove gives the text back

LINE_ONLY = '[[line]]\ngroup = "G"\nitem = "A"\n'


@pytest.mark.parametrize("text", [
    LINE_ONLY,
    LINE_ONLY + "\n\n",
    LINE_ONLY + "\n# closing\n",
    LINE_ONLY + "\n\n\n\n# closing\n# second\n",
    LINE_ONLY + "# under A\n\n\n# closing\n",
    "[income]\nx = 1\n\n\n",
])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_adding_the_first_table_and_removing_it_again_gives_the_text_back_byte_for_byte(text, newline):
    text = text.replace("\n", newline)
    keys = budget.ADJUSTMENT_KEYS
    added = budget.replace_tables(text, "adjustment", keys, [(None, {"item": "A", "months": [6], "add": 5})])
    assert tomllib.loads(added)["adjustment"] and added.replace("\r\n", "\n").count("[[adjustment]]") == 1
    assert budget.replace_tables(added, "adjustment", keys, []) == text


def test_two_blank_lines_before_a_closing_comment_are_still_two_with_the_first_table_added():
    text = LINE_ONLY + "\n\n# closing\n"
    added = budget.with_adjustments(text, [(None, {"item": "A", "months": [6], "add": 5})])
    assert added == LINE_ONLY + "\n[[adjustment]]\nitem = \"A\"\nmonths = [6]\nadd = 5\n\n\n# closing\n"


# ---------------------------------------------------------------- names kept with stray spaces

def spaced_plan(tmp_path):
    """A budget whose Rent line, Housing group, Necessary class and a note carry stray spaces in the file."""
    path = shaped(tmp_path, adjustment(" Rent ", [6], "add = 5", note=" mine "))
    text = (path.read_text(encoding="utf-8").replace('item = "Rent"', 'item = " Rent "')
            .replace('group = "Housing"', 'group = " Housing "'))
    path.write_text(text, encoding="utf-8")
    return path, budget.load(path)


def test_a_name_kept_with_stray_spaces_can_be_edited_and_stays_as_written_while_unchanged(tmp_path, monkeypatch):
    path, plan = spaced_plan(tmp_path)
    rows = rows_of(plan, " Housing ")
    assert rows[0]["item"] == " Rent "
    assert budget.edit_changes_nothing(budget.edited_group_lines(plan, " Housing ", rows), plan)  # untouched: nothing to save
    rows[0]["monthly"] = 1700.0
    saved = apply(monkeypatch, path, budget.edited_group_lines(plan, " Housing ", rows))
    rent = next(line for line in saved["line"] if line["item"].strip() == "Rent")
    assert rent["item"] == " Rent " and rent["monthly"] == 1700
    assert saved["adjustment"][0]["item"] == " Rent " and saved["adjustment"][0]["note"] == " mine "
    plan = saved
    rows = [{**row, "group": row["group"].strip()} for row in rows_of(plan, " Housing ")]
    assert budget.edit_changes_nothing(budget.edited_group_lines(plan, " Housing ", rows), plan)  # same group by its trimmed text


def test_changing_a_name_kept_with_stray_spaces_writes_it_trimmed_and_the_adjustments_follow(tmp_path, monkeypatch):
    path, plan = spaced_plan(tmp_path)
    rows = rows_of(plan, " Housing ")
    rows[0]["item"] = "  Home rent "
    saved = apply(monkeypatch, path, budget.edited_group_lines(plan, " Housing ", rows))
    assert "Home rent" in [line["item"] for line in saved["line"]] and saved["adjustment"][0]["item"] == "Home rent"


def test_the_adjustments_groups_and_classes_editors_match_stored_names_by_their_trimmed_text(tmp_path, monkeypatch):
    path, plan = spaced_plan(tmp_path)
    rows = budget.adjustment_rows(plan)
    rows[0]["line"] = "Rent"  # as a trimmed cell gives it back
    rows[0]["note"] = "mine"
    assert budget.edit_changes_nothing(budget.edited_adjustments(plan, rows), plan)
    groups = budget.group_rows(plan)
    housing = next(row for row in groups if row["was"] == " Housing ")
    housing["was"] = housing["group"] = "Housing"
    assert budget.edit_changes_nothing(budget.edited_groups(plan, groups), plan)
    housing["group"] = "Home"
    saved = apply(monkeypatch, path, budget.edited_groups(plan, groups))
    assert {line["group"] for line in saved["line"]} >= {"Home"} and " Housing " not in {line["group"] for line in saved["line"]}


def test_a_class_kept_with_stray_spaces_matches_its_trimmed_cell(tmp_path):
    plan = plan_of(tmp_path, class_tables(" Necessary ", "Discretionary", "Surplus"), lines=reclassed(BASE_LINES, {"Necessary": " Necessary "}))
    rows = budget.class_rows(plan)
    rows[0]["was"] = rows[0]["class"] = "Necessary"
    assert budget.edit_changes_nothing(budget.edited_classes(plan, rows), plan)


def test_save_budget_refuses_a_write_that_reads_back_with_other_values_and_leaves_the_file(tmp_path, monkeypatch):
    path = shaped(tmp_path)
    plan = budget.load(path)
    rows = rows_of(plan, "Food")
    rows[0]["monthly"] = 321.0
    edit = budget.edited_group_lines(plan, "Food", rows)
    before = path.read_text(encoding="utf-8")
    real = budget.with_lines
    monkeypatch.setattr(budget, "with_lines", lambda *args, **kwargs: real(*args, **kwargs).replace("321", "123"))
    with pytest.raises(budget.BudgetError, match="didn't read back the way the page meant"):
        actions.save_budget(edit, plan)
    assert path.read_text(encoding="utf-8") == before and not list(tmp_path.glob("*.new"))
    monkeypatch.setattr(budget, "with_lines", real)
    assert actions.save_budget(edit, plan) and budget.load(path)["line"] != plan["line"]


def test_a_repeated_line_name_numbers_each_copy_by_the_tables_no_column_and_names_every_copy(tmp_path):
    plan = plan_of(tmp_path)
    rows = rows_of(plan, "Taxes")
    assert len(rows) == 4
    rows[0]["remove"] = True  # the copy is shown as No. 3, though it is the second row left after the edit
    rows[2]["item"] = "Rent"
    with pytest.raises(budget.BudgetError, match=r"Two lines are called Rent \(in Taxes, line 3 and in Housing, line 1\)"):
        budget.edited_group_lines(plan, "Taxes", rows)
    rows[0]["remove"] = False
    rows[0]["item"], rows[1]["item"], rows[1]["no"] = "Rent", "Rent", 7  # renumbered: the table shows 7
    with pytest.raises(budget.BudgetError) as error:
        budget.edited_group_lines(plan, "Taxes", rows)
    assert str(error.value).startswith("4 lines are called Rent (in Taxes, line 1, in Taxes, line 3, in Taxes, line 7 and in Housing, line 1)")
    with pytest.raises(budget.BudgetError, match=r"in Taxes, line 5 and in Housing, line 1\)"):  # a new row: its row in the table
        budget.edited_group_lines(plan, "Taxes", [*rows_of(plan, "Taxes"), new_row(item="Rent", group="Taxes")])


def test_a_comment_left_above_a_moved_table_is_set_off_so_it_stays_with_the_table_it_followed():
    text = _table("A") + "# about A\n\n" + _table("B") + _table("C")
    moved = _with(text, [0, 2, 1])
    assert "# about A\n\n" in moved  # not directly above C's header
    owners = [(block["lead"], block["lines"][1]) for block in budget.split_blocks(moved)[1:]]
    assert [lead for lead, _ in owners] == [[], [], []]
    without_c = _with(text, [0, 1])
    assert "# about A" in without_c


def test_stored_text_prefers_the_exact_name_when_two_differ_only_by_their_spaces():
    stored = ["X", " X "]
    assert budget.stored_text("X", stored) == "X"
    assert budget.stored_text(" X ", stored) == " X "
    assert budget.stored_text("  X", stored) == "X"  # not exact: the first trimmed match
    assert budget.stored_text("X", [" X "]) == " X "
