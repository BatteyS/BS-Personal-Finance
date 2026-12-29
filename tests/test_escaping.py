"""Names and error texts the code didn't write (file names, account and category names, budget lines, what
an error quotes) are shown as typed wherever Streamlit reads markdown, and raw where it doesn't. Every
name here is made up."""

import re
from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

import actions
import budget
import config
import load
import queries
import updates
from test_budget import LINES, budget_file
from test_holdings import positions, write
from test_receipts_ui import store_rows
from test_restart import ROOT, dashboard_functions

BAD = "a_b_[x](https://example.com)_$5$ ![p](https://example.com/p.png).csv"
SHOWN = queries.plain_markdown(BAD)


def open_page(**state) -> AppTest:
    """The page, run once with this session state."""
    page = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    for key, value in state.items():
        page.session_state[key] = value
    page.run()
    assert not page.exception
    return page


def texts(elements) -> list[str]:
    return [element.value for element in elements]


def rename(monkeypatch, key: str, name: str) -> None:
    monkeypatch.setitem(config.ACCOUNTS, key, {**config.ACCOUNTS[key], "name": name})


POSITIONS = {"institution": load.POSITIONS, "as_of": "2026-11-02", "accounts": 2, "rows_read": 3, "rows_new": 3}


@pytest.mark.parametrize(("result", "kind", "expected"), [
    ({"error": BAD}, "error", f"{SHOWN}: {SHOWN}"),
    ({"error": BAD, "held": True}, "error", f"{SHOWN}: {SHOWN} It waits in the inbox's held folder."),
    ({"receipt": True, "rows_read": 1}, "caption", f"{SHOWN}: receipts, 1 item read."),
    ({**POSITIONS, "skipped": [BAD, "B_C"]}, "caption", f"{SHOWN}: Fidelity positions, 2 accounts as of Nov 2."),
    ({**POSITIONS, "skipped": [BAD, "B_C"]}, "warning",
     f"{SHOWN}: not among your accounts yet, so skipped: {SHOWN}, B\\_C."),
    ({**POSITIONS, "skipped": [BAD], "path": "x"}, "warning",
     f"{SHOWN}: not among your accounts yet, so skipped: {SHOWN}. Click Add them: a form opens at the top of the page."),
    ({**POSITIONS, "skipped": [BAD], "unknown": "fidelity", "labels": [BAD]}, "warning",
     f"{SHOWN}: not among your accounts yet, so skipped: {SHOWN}. Say what it is in the form at the top of the page."),
    ({"unknown": "fidelity", "labels": [BAD]}, "warning",
     f"{SHOWN}: a Fidelity account not among yours yet. Say what it is in the form at the top of the page."),
    ({"unknown": "bofa"}, "warning", f"{SHOWN}: Bank of America's account isn't among yours yet. Add it in the form at the "
                                     "top of the page."),
    ({"unknown": "ofx", "account_ends": BAD, "labels": []}, "warning",
     f"{SHOWN}: a layout this tracker doesn't know yet. Teach it in the form at the top of the page."),
    ({**POSITIONS, "accounts": 1, "skipped": [BAD]}, "caption", f"{SHOWN}: Fidelity positions, 1 account as of Nov 2."),
    ({"institution": "ofx", "accounts": 1, "as_of": "2026-11-02"}, "caption", f"{SHOWN}: holdings for 1 account as of Nov 2."),
    ({"institution": "ofx", "rows_read": 1, "rows_new": 1, "unread": [BAD]}, "warning",
     f"{SHOWN}: {queries.plain_markdown(load.unread_words([BAD]))}"),
    ({"institution": "ofx", "rows_read": 1, "rows_new": 1, "unread": [BAD]}, "success", f"**Imported.** {SHOWN}: 1 row, 1 new."),
    ({"institution": "amex", "rows_read": 2, "rows_new": 2}, "success", f"**Imported.** {SHOWN}: 2 rows, 2 new."),
    ({"institution": "amex", "rows_read": 2, "rows_new": 2, "left_out": [{"row": 3, "date": BAD}]}, "warning",
     f"{SHOWN}: {queries.plain_markdown(load.left_out_words([{'row': 3, 'date': BAD}]))}"),
    ({"institution": "amex", "rows_read": 0, "rows_new": 0}, "info", f"**Nothing to import.** {SHOWN} has no rows in it."),
])
def test_an_import_result_shows_its_file_name_as_typed(result, kind, expected):
    page = open_page(import_results=[{"file": BAD, **result}])
    assert expected in texts(getattr(page.sidebar, kind))


def test_a_file_whose_only_amounts_are_on_unreadable_rows_is_not_called_empty():
    page = open_page(import_results=[{"file": "20261107-090000_b.csv", "institution": "amex", "rows_read": 0, "rows_new": 0,
                                      "left_out": [{"row": 3, "date": "15 Oct 26!"}]}])
    assert not any("Nothing to import" in text for text in texts(page.sidebar.info))
    [warning] = [text for text in texts(page.sidebar.warning) if "left out" in text]
    assert warning.startswith("b.csv: 1 row was left out")  # by its own name, as the green line has it


def test_a_file_of_holdings_that_cannot_be_read_is_not_called_empty():
    page = open_page(import_results=[{"file": "b.qfx", "institution": "ofx", "rows_read": 0, "rows_new": 0, "unread": ["X in Y"]}])
    assert not any("Nothing to import" in text for text in texts(page.sidebar.info))
    assert any("X in Y" in text for text in texts(page.sidebar.warning))


def test_a_positions_file_with_an_account_left_out_never_says_that_all_of_it_is_here():
    file = {"file": "p.csv", **POSITIONS, "unread": ["X in Y"], "rows_new": 0}
    page = open_page(import_results=[{**file, "accounts": 2}])
    assert any("X in Y" in text for text in texts(page.sidebar.warning))
    [line] = [text for text in texts(page.sidebar.success) if "p.csv" in text]
    assert "2 accounts" in line and "Every account" not in line
    page = open_page(import_results=[{**file, "accounts": 0}])  # nothing of it came in
    assert any("X in Y" in text for text in texts(page.sidebar.warning))
    assert not any("p.csv" in text for kind in ("success", "info", "caption") for text in texts(getattr(page.sidebar, kind)))


def test_the_fidelity_form_escapes_its_headings_and_not_what_it_fills_in():
    page = open_page(import_results=[{"file": BAD, "unknown": "fidelity", "labels": [BAD]}])
    assert SHOWN in [each.label for each in page.main.expander]
    assert f"**{SHOWN}**" in texts(page.main.markdown)
    assert BAD in texts(page.main.text_input)


def test_the_ofx_form_shows_the_accounts_ending_as_typed():
    page = open_page(import_results=[{"file": BAD, "unknown": "ofx", "account_ends": BAD, "labels": []}])
    assert any(text.startswith(f"An OFX file for an account ending **{SHOWN}**.") for text in texts(page.main.markdown))


def test_split_and_receipt_warnings_show_their_reasons_and_names_as_typed(monkeypatch):
    lost = {"date": None, "description": None, "reason": BAD}
    monkeypatch.setattr(queries, "split_problems", lambda: [{"id": BAD, **lost}])
    monkeypatch.setattr(queries, "receipt_counts", lambda: [{"source": BAD, "matched": 1, "paid_other_way": 0, "unmatched": 0}])
    monkeypatch.setattr(queries, "receipt_problems", lambda: {
        "typed": 0, "unmatched": [{"order_date": BAD, "total": 5.0}],
        "problems": [{"kind": "typed", "ref": BAD, **lost}, {"kind": "file", "ref": None, **lost}]})
    page = open_page()
    warnings, captions = texts(page.sidebar.warning), texts(page.sidebar.caption)
    assert f"Itemized {SHOWN} isn't counted: {SHOWN}. Itemize it again, or fix splits.csv and click Re-run rules." in warnings
    assert (f"The typed receipt for {SHOWN} isn't counted: {SHOWN}. Itemize it again, or fix receipts.csv and click "
            "Re-run rules.") in warnings
    assert SHOWN in warnings
    assert f"{SHOWN}: 1 charge matched" in captions
    assert f"No charge found for the order of {SHOWN}, $5.00." in captions


def test_account_names_are_escaped_in_markdown_and_raw_in_a_selectbox(tmp_path, monkeypatch):
    rename(monkeypatch, "fidelity_brokerage", BAD)
    [result] = actions.import_files([write(tmp_path, "Portfolio_Positions_Nov-02-2026.csv", positions())])
    assert "error" not in result
    page = open_page()
    worth = page.tabs[1]
    assert SHOWN in worth.table[0].value["Account"].tolist()
    assert SHOWN in worth.pills[0].options
    assert any(each.label.startswith(f"{SHOWN} · ") for each in worth.expander)
    options = page.selectbox(key="balance_account").options  # plain text: a backslash would show
    assert BAD in options and SHOWN not in options


def test_a_category_and_an_account_are_shown_as_typed_in_the_budget_comparison_and_the_statements(tmp_path, monkeypatch):
    config.CATEGORIES_PATH.write_text('spending = ["cats & dogs"]\n', encoding="utf-8")
    config.reload_categories()
    rename(monkeypatch, "fidelity_brokerage", BAD)
    actions.record_balance("fidelity_brokerage", date(2026, 10, 31), 100.0)
    store_rows(("r1", "amex", "2026-10-06", -50.0, "PET SHOP", "cats & dogs"))
    budget_file(tmp_path, [*LINES[:-1], ("Food", f"Item {BAD}", "Discretionary", 'monthly = 50\ncategory = "cats & dogs"'), LINES[-1]])
    page = open_page()
    assert "Cats \\& dogs $50" in page.tabs[0].pills[0].options
    compared = page.tabs[2].table[0].value.set_index("Category")
    assert compared.loc["Cats \\& dogs", "Budget lines"] == f"Item {SHOWN}"
    page.segmented_control[0].set_value("Finance").run()
    assert not page.exception
    names = [name for table in page.tabs[0].table if "Account" in table.value for name in table.value["Account"]]
    assert SHOWN in names
    assert any(line.endswith("Cats \\& dogs") for line in page.tabs[1].table[0].value["Line"])


def test_budget_names_are_shown_as_typed_in_the_tables_and_the_note(tmp_path):
    note = f'monthly = 50\nnote = "{BAD}"'
    path = budget_file(tmp_path, [*LINES[:-1], (f"Group {BAD}", f"Item {BAD}", "Discretionary", note), LINES[-1]])
    with path.open("a", encoding="utf-8") as file:
        file.write(f'\n[[adjustment]]\nitem = "Item {BAD}"\nmonths = [11]\nset = 60\n')
    page = open_page()
    tables = [table.value for table in page.tabs[3].table]
    months = next(table for table in tables if "Jan" in table)
    assert f"Item {SHOWN}" in months["Line item"].tolist()
    lines = next(table for table in tables if "Line item" in table)
    row = lines[lines["Line item"] == f"Item {SHOWN}"].iloc[0]
    assert (row["Group"], row["Notes"]) == (f"Group {SHOWN}", SHOWN)
    groups = next(table for table in tables if "Group" in table and "Line item" not in table)
    assert f"Group {SHOWN}" in groups["Group"].tolist()
    page.toggle(key="edit_lines").set_value(True).run()
    assert f"Group {BAD}" in page.selectbox(key="edit_lines_group").options


def test_a_save_that_names_budget_lines_shows_them_as_typed():
    page = open_page(edit_lines_done=f"Saved to budget.toml. Added back at $0: {BAD}.")
    assert texts(page.toast) == [queries.plain_markdown(f"Saved to budget.toml. Added back at $0: {BAD}.")]


def test_a_budget_error_is_shown_as_typed(monkeypatch):
    def refuse(path):
        raise budget.BudgetError(BAD)

    monkeypatch.setattr(budget, "load", refuse)
    assert SHOWN in texts(open_page().error)


def test_a_month_without_a_verdict_shows_the_reason_as_typed(monkeypatch):
    def refuse(*_, **__):
        raise queries.MissingCapsError(BAD)

    actions.record_balance("fidelity_brokerage", date(2026, 10, 31), 100.0)
    store_rows(("r1", "amex", "2026-10-06", -50.0, "PET SHOP", "shopping"))
    monkeypatch.setattr(queries, "verdict", refuse)
    assert SHOWN in texts(open_page().tabs[0].error)


def test_what_uses_a_category_is_shown_as_typed(monkeypatch):
    config.CATEGORIES_PATH.write_text('spending = ["pets"]\n', encoding="utf-8")
    config.reload_categories()
    monkeypatch.setattr(actions, "category_uses", lambda name: f"the budget line {BAD}")
    page = open_page(category_done=f"Removed {BAD}.")
    assert any(text.startswith(f"Used by the budget line {SHOWN}, so") for text in texts(page.sidebar.caption))
    assert f"Removed {SHOWN}." in texts(page.sidebar.success)


def test_the_update_box_shows_versions_and_gits_words_as_typed(monkeypatch):
    monkeypatch.setattr(updates, "check", lambda: {"behind": 1, "latest": BAD})
    monkeypatch.setattr(updates, "describe", lambda: {"version": "#42", "commit": "", "date": "", "edited": False})
    monkeypatch.setattr(updates, "update", lambda: (False, f"The update didn't go through: {BAD}"))
    import streamlit as st

    st.cache_data.clear()
    try:
        page = open_page()
        assert f"{SHOWN} is out; this copy is \\#42." in texts(page.sidebar.info)
        next(button for button in page.sidebar.button if button.label == "Update").click().run()
        assert queries.plain_markdown(f"The update didn't go through: {BAD}") in texts(page.sidebar.warning)
    finally:
        st.cache_data.clear()  # the made-up versions, before another test opens the page


def test_what_is_shown_before_queries_can_be_imported_is_escaped_the_same_way():
    early = dashboard_functions("early_markdown", re=re)["early_markdown"]
    every = "".join(map(chr, range(32, 127)))
    assert early(BAD) == SHOWN and early(every) == queries.plain_markdown(every)
    assert early(ValueError(BAD)) == SHOWN
