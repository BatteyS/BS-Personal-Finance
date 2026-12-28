"""Two browser tabs changing the same file: Streamlit serves both from one process, so a save that
reads a file, changes it and writes it back must not drop what the other tab wrote in between. The
first tests stop one save just before it writes and let the other run; the last ones open two pages.
All made up."""

import json
import shutil
import threading
from pathlib import Path

import pytest
from streamlit.proto.WidgetStates_pb2 import WidgetState

import actions
import budget
import categorize
import config
import formats
from test_budget import budget_file
from test_edit_assumptions import open_page
from test_formats import CARD_LAYOUT
from test_receipts_itemize_ui import lines_of, store_rows

ROW = ("r1", "amex", "2026-10-06", -50.0, "HARDWARE STORE 12", "uncategorized")


@pytest.fixture(autouse=True)
def data_folder(tmp_path, monkeypatch):
    shutil.copyfile(Path(__file__).resolve().parent / "accounts.toml", tmp_path / "accounts.toml")
    monkeypatch.setattr(config, "ACCOUNTS_SOURCE", tmp_path / "accounts.toml")


def meanwhile(monkeypatch, module, name: str, first, second) -> None:
    """Run `first`, and start `second` in another thread as `first` comes to module.name, where it
    has read its file and written nothing. A `second` that has to wait for `first` is given up on
    after a moment and finishes after it."""
    real, problems = getattr(module, name), []

    def other_tab() -> None:
        try:
            second()
        except Exception as error:  # noqa: BLE001: a thread's error would pass unseen
            problems.append(error)

    thread = threading.Thread(target=other_tab)

    def paused(*args, **kwargs):
        if thread.ident is None:
            thread.start()
            thread.join(0.5)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, paused)
    first()
    thread.join(30)
    assert thread.ident is not None and not thread.is_alive() and not problems


def test_two_layouts_taught_at_once_are_both_kept(monkeypatch):
    second = CARD_LAYOUT.replace("Chase card", "Other card").replace("Memo", "Note")
    for text in (CARD_LAYOUT, second):
        assert 'account = "chase_card"' in text
    first, second = (text.replace('account = "chase_card"', 'account = "amex"') for text in (CARD_LAYOUT, second))
    meanwhile(monkeypatch, actions, "replace_checked",
              lambda: actions.add_to_formats(first), lambda: actions.add_to_formats(second))
    assert [layout["name"] for layout in formats.read_formats()["csv"]] == ["Chase card", "Other card"]


def test_two_budget_inputs_saved_at_once_are_both_kept(tmp_path, monkeypatch):
    path = budget_file(tmp_path)
    meanwhile(monkeypatch, actions, "replace_checked",
              lambda: actions.save_budget_inputs({"income": {"salary": 72_000}}),
              lambda: actions.save_budget_inputs({"hsa": {"employer": 900}}))
    saved = budget.load(path)
    assert (saved["income"]["salary"], saved["hsa"]["employer"]) == (72_000, 900)


def test_an_input_saved_as_the_lines_are_is_kept(tmp_path, monkeypatch):
    path = budget_file(tmp_path)
    plan = budget.load(path)
    rows = budget.line_editor_rows(plan, "Housing")
    rows[0]["monthly"] = 1_650.0
    meanwhile(monkeypatch, actions, "replace_checked",
              lambda: actions.save_budget(budget.edited_group_lines(plan, "Housing", rows), plan),
              lambda: actions.save_budget_inputs({"income": {"salary": 72_000}}))
    saved = budget.load(path)
    assert saved["income"]["salary"] == 72_000 and 1_650 in [line.get("monthly") for line in saved["line"]]


def test_account_settings_saved_at_once_are_all_kept(monkeypatch):
    meanwhile(monkeypatch, actions, "replace_checked",
              lambda: actions.add_account("Corner bank", "cash", "corner"),
              lambda: actions.save_pay_schedule({"401k": 24, "hsa": 24, "roth": 12}, ["hsa"]))
    saved = config.read_accounts(config.ACCOUNTS_PATH)
    assert "corner_bank" in saved["accounts"] and saved["contributions_per_year"]["401k"] == 24
    assert "corner_bank" in config.ACCOUNTS and config.CONTRIBUTIONS_PER_YEAR["401k"] == 24


def test_a_row_itemized_while_the_rules_re_run_stays_itemized(monkeypatch):
    store_rows(ROW)
    actions.rerun_rules()
    lines = [{"category": "shopping", "amount": -30.0, "memo": ""}, {"category": "dining", "amount": -20.0, "memo": ""}]
    meanwhile(monkeypatch, categorize, "check_splits",
              actions.rerun_rules, lambda: actions.save_split("r1", lines))
    assert [(category, amount) for category, amount, *_ in lines_of()] == [("shopping", -30.0), ("dining", -20.0)]


# ---------------------------------------------------------------- two pages

def test_an_open_form_does_not_undo_what_the_other_tab_saved(tmp_path):
    path = budget_file(tmp_path)
    first, second = open_page(), open_page()
    for page in (first, second):
        page.toggle(key="edit_assumptions").set_value(True).run()
    first.number_input(key="edit_hsa_employer").set_value(900.0)
    first.number_input(key="edit_per_year_401k").set_value(24)
    first.button(key="save_assumptions").click().run()
    second.number_input(key="edit_income_salary").set_value(72_000.0)
    second.number_input(key="edit_per_year_hsa").set_value(12)
    second.button(key="save_assumptions").click().run()
    for page in (first, second):
        assert not page.exception and not page.error
        assert [toast.value for toast in page.toast] == ["Saved to budget.toml and accounts.toml."]
    saved = budget.load(path)
    assert (saved["income"]["salary"], saved["hsa"]["employer"]) == (72_000, 900)
    assert (config.CONTRIBUTIONS_PER_YEAR["401k"], config.CONTRIBUTIONS_PER_YEAR["hsa"]) == (24, 12)
    second.toggle(key="edit_assumptions").set_value(True).run()  # opened again, it shows both
    assert second.number_input(key="edit_hsa_employer").value == 900


def test_both_tabs_mark_a_cap_as_maxed_and_a_hand_edit_stays():
    first, second = open_page(), open_page()
    config.ACCOUNTS_PATH.write_text(config.ACCOUNTS_PATH.read_text(encoding="utf-8").replace("401k = 26", "401k = 24"), encoding="utf-8")
    for page in (first, second):
        page.toggle(key="edit_assumptions").set_value(True).run()
    for page, cap in ((first, "hsa"), (second, "roth")):
        page.multiselect(key="edit_planned").set_value([cap])
        page.number_input(key="edit_per_year_hsa").set_value(12)
        page.button(key="save_assumptions").click().run()
        assert not page.exception and not page.error
    saved = config.read_accounts(config.ACCOUNTS_PATH)
    assert saved["planned_caps"] == {"hsa", "roth"}
    assert (saved["contributions_per_year"]["401k"], saved["contributions_per_year"]["hsa"]) == (24, 12)


def test_an_input_put_back_after_half_a_save_is_written(tmp_path):
    path = budget_file(tmp_path)
    good = config.ACCOUNTS_PATH.read_text(encoding="utf-8")
    page = open_page()
    page.toggle(key="edit_assumptions").set_value(True).run()
    config.ACCOUNTS_PATH.write_text(good + "\n[[account\n", encoding="utf-8")
    page.number_input(key="edit_income_salary").set_value(72_000.0)
    page.number_input(key="edit_per_year_401k").set_value(24)
    page.button(key="save_assumptions").click().run()
    assert "accounts.toml isn't valid TOML" in page.error[0].value and "(budget.toml saved.)" in page.error[0].value
    config.ACCOUNTS_PATH.write_text(good, encoding="utf-8")
    page.number_input(key="edit_income_salary").set_value(60_000.0)
    page.button(key="save_assumptions").click().run()
    assert not page.exception and not page.error
    assert budget.load(path)["income"]["salary"] == 60_000 and config.CONTRIBUTIONS_PER_YEAR["401k"] == 24


def save_typed(page, table: str, typed: dict, button: str) -> None:
    """Click Save with edits typed in a table, {row: {column: value}}. They are sent under the id the
    table was drawn with, as the browser sends them, so a table drawn anew by that run loses them."""
    [drawn] = {node.proto.id for node in page._tree if table in getattr(getattr(node, "proto", None), "id", "")}
    page.button(key=button).click()
    states = page._tree.get_widget_states()
    states.widgets.append(WidgetState(id=drawn, string_value=json.dumps(
        {"edited_rows": typed, "added_rows": [], "deleted_rows": []})))
    page._run(states)
    assert not page.exception


def hand_edit(path) -> None:
    path.write_text(path.read_text(encoding="utf-8").replace("monthly = 200", "monthly = 250"), encoding="utf-8")


@pytest.mark.parametrize("meanwhile_saved", [
    hand_edit,
    lambda path: actions.save_budget_inputs({"income": {"commuter_benefit_cap_monthly": 60}}),  # the table's Now column
    lambda path: actions.add_category("pets", "spending"),                                     # its Compared with choices
])
def test_an_amount_typed_in_a_table_the_other_tab_changed_is_refused_not_dropped(tmp_path, meanwhile_saved):
    path = budget_file(tmp_path)
    page = open_page()
    page.toggle(key="edit_lines").set_value(True).run()
    page.selectbox(key="edit_lines_group").set_value("Housing").run()
    meanwhile_saved(path)
    between = path.read_text(encoding="utf-8")
    save_typed(page, "edit_lines_table_Housing", {"0": {"monthly": 1650}}, "save_lines")
    assert "make the change again" in page.error[0].value and page.toggle(key="edit_lines").value
    assert path.read_text(encoding="utf-8") == between
    save_typed(page, "edit_lines_table_Housing", {"0": {"monthly": 1650}}, "save_lines")  # typed again
    assert not page.error and 1650 in [line.get("monthly") for line in budget.load(path)["line"]]


def test_a_group_s_new_name_never_lands_on_another_group(tmp_path):
    path = budget_file(tmp_path)
    page = open_page()
    page.toggle(key="edit_lines").set_value(True).run()
    page.radio(key="edit_budget_section").set_value("Groups").run()
    plan = budget.load(path)
    rows = budget.group_rows(plan)
    rows[0]["no"] = 3
    actions.save_budget(budget.edited_groups(plan, rows, False, None, []), plan)  # the other tab moves the first group
    moved = budget.group_names(budget.load(path))
    assert moved != budget.group_names(plan)
    save_typed(page, "edit_groups_table", {"1": {"group": "Savings"}}, "save_groups")
    assert "make the change again" in page.error[0].value
    page.button(key="save_groups").click().run()
    assert not page.exception and not page.error
    assert budget.group_names(budget.load(path)) == moved


def test_brackets_changed_in_both_tabs_are_refused_and_in_one_are_saved(tmp_path):
    path = budget_file(tmp_path)
    page = open_page()
    page.toggle(key="edit_assumptions").set_value(True).run()
    brackets = budget.load(path)["tax"]["federal_brackets"]
    other = [brackets[0], [brackets[1][0] + 1_000, brackets[1][1]], *brackets[2:]]
    actions.save_budget_inputs({"tax": {"federal_brackets": other}})
    page.number_input(key="edit_income_salary").set_value(72_000.0)
    save_typed(page, "edit_brackets", {"1": {"rate": 25.0}}, "save_assumptions")
    assert "federal brackets changed after the page showed them" in page.error[0].value
    assert budget.load(path)["income"]["salary"] == 60_000 and budget.load(path)["tax"]["federal_brackets"] == other
    page.toggle(key="edit_assumptions").set_value(False).run()
    page.toggle(key="edit_assumptions").set_value(True).run()
    save_typed(page, "edit_brackets", {"1": {"rate": 25.0}}, "save_assumptions")
    assert not page.error and budget.load(path)["tax"]["federal_brackets"][1] == [other[1][0], 0.25]


def test_the_other_tab_s_brackets_stay_when_this_one_changes_the_salary(tmp_path):
    path = budget_file(tmp_path)
    page = open_page()
    page.toggle(key="edit_assumptions").set_value(True).run()
    other = [[0, 0.1], [12_000, 0.2]]
    actions.save_budget_inputs({"tax": {"federal_brackets": other}})
    page.number_input(key="edit_income_salary").set_value(72_000.0)
    page.button(key="save_assumptions").click().run()
    assert not page.exception and not page.error
    saved = budget.load(path)
    assert (saved["income"]["salary"], saved["tax"]["federal_brackets"]) == (72_000, other)
