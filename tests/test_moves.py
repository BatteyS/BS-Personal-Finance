"""Between your accounts, on This month: the rows that are or may be one side of a move, the three choices a click
saves for one row (moves.csv), Not a match, and Undo. Every row is made up; conftest points every data file at the
test's folder."""

import csv
import time
from collections import Counter

import pytest

import actions
import categorize
import config
import db
import feeds
import queries
from test_feed_import import bofa_text, bring, feed_text
from test_receipts_ui import app

MONTH = "2026-12"
CARD = (("cost", "amex", "2026-12-03", -1500.0, "COSTCO WHSE"),
        ("pay", "bofa_checking", "2026-12-20", -1500.0, "AMERICAN EXPRESS DES:ACH PMT"),
        ("paid", "amex", "2026-12-21", 1500.0, "ONLINE PAYMENT - THANK YOU"))
WIRE = ("wire", "bofa_checking", "2026-12-15", 4000.0, "INCOMING WIRE 0001")
BARE = ("bare", "fidelity_cash", "2026-12-14", -4000.0, "WITHDRAWAL (Cash)")
EFT = ("eft", "bofa_checking", "2026-12-18", 500.0, "FID BKG SVC LLC DES:MONEYLINE")
RENT = ("rent", "fidelity_cash", "2026-12-02", -2000.0, "WIRE TRANSFER TO LANDLORD")
GIFT = ("gift", "bofa_checking", "2026-12-03", 2000.0, "WIRE TYPE:WIRE IN ORIG:AUNT")
ZELLE = ("zelle", "bofa_checking", "2026-12-09", 100.0, "ZELLE FROM A FRIEND")
OWN = "pattern,category,match\nWIRE,transfer,contains\n"
MINE, OUTSIDE = categorize.MINE, categorize.OUTSIDE


def store(*rows, rules: str = "pattern,category,match\n") -> None:
    """These rows (id, account, date, amount, description) and rules, sorted."""
    config.RULES_PATH.write_text(rules, encoding="utf-8")
    with db.connect() as connection:
        connection.executemany("INSERT INTO transactions (id, account, date, amount, description, month, imported_at)"
                               " VALUES (?, ?, ?, ?, ?, ?, 'test')", [(*row, row[2][:7]) for row in rows])
    actions.rerun_rules()


def sorted_as(*ids: str) -> list[tuple[str, str | None]]:
    """Each row's category and the row it is linked to."""
    with db.connect() as connection:
        return [connection.execute("SELECT category, transfer_id FROM transactions WHERE id = ?", (row_id,)).fetchone() for row_id in ids]


def december() -> list[float]:
    """December's income and spending."""
    return queries.income_and_spending().loc[MONTH].tolist()


def listed(month: str = MONTH) -> dict[str, list[str]]:
    """The ids in each part of the section, and in Uncategorized; no row may be in two of them."""
    found = {name: [row["id"] for row in rows] for name, rows in queries.moves(month)["open"].items()}
    found["loose"] = queries.uncategorized_rows(month)["id"].tolist()
    assert max(Counter(row_id for ids in found.values() for row_id in ids).values(), default=1) == 1
    assert queries.uncategorized(month)["count"].sum() == len(found["loose"])
    return {name: ids for name, ids in found.items() if ids}


def saved() -> list[tuple[str, str]]:
    with config.MOVES_PATH.open(encoding="utf-8", newline="") as file:
        return [(line["id"], line["choice"]) for line in csv.DictReader(file)]


def opened():
    """The page on December, whatever month today is in."""
    page = app()
    return page.selectbox[0].set_value(MONTH).run()


def pause(page) -> None:
    """Long enough after the last change that the next click is meant (dashboard.just_moved)."""
    if "moves_changed" in page.session_state:
        page.session_state["moves_changed"] = float("-inf")


def choose(page, row_id: str, choice: str | None):
    """Click one of a row's three choices; None is a click on the one that shows already."""
    pause(page)
    [pills] = [group for group in page.get("button_group") if (group.key or "").startswith(f"move_{row_id}_")]
    pills.set_value(choice).run()
    assert not page.exception
    return page


def click(page, key: str):
    pause(page)
    page.button(key=key).click().run()
    assert not page.exception
    return page


def form(page, row_id: str, category: str, always: bool = False):
    """Fill in a row's Choose a category, without Save."""
    choose(page, row_id, "category")
    if always:
        page.checkbox(key=f"move_always_{row_id}_0").check().run()
    page.selectbox(key=f"move_category_{row_id}_0").set_value(category).run()
    return page


def headings(page) -> list[str]:
    return [text.value for text in page.tabs[0].markdown if "<span>" in text.value]


def captions(page) -> list[str]:
    return [caption.value for caption in page.tabs[0].caption]


# ---------------------------------------------------------------- what is listed


def test_every_part_lists_its_rows_and_uncategorized_has_none_of_them():
    store(*CARD, WIRE, EFT, RENT, ZELLE, ("bill", "bofa_checking", "2026-12-05", -80.0, "COMED ELECTRIC"),
          ("equal", "fidelity_cash", "2026-12-16", -100.0, "CHECK 101"), ("old", "bofa_checking", "2026-11-12", 75.0, "GIFT"))
    assert listed() == {"unsorted": ["wire", "zelle"], "waiting": ["eft"], "maybe": ["equal", "rent"], "loose": ["cost", "bill"]}
    assert december() == [0.0, 1500.0 + 2000 + 80 + 100]  # money out that may be a move still counts
    page = opened()
    assert not page.exception
    assert headings(page) == ["**Unsorted deposits** <span>Not counted yet</span>", "**Waiting for the other side** <span>Counted as a move</span>",
                              "**May be a move** <span>Counted as spending until you choose</span>"]
    assert "Also open: 1 in November" in captions(page) and "**+\\$4,000** · Dec 15 · BofA checking" in [text.value for text in page.markdown]
    page.selectbox[0].set_value("2026-11").run()
    assert headings(page) == ["**Unsorted deposits** <span>Not counted yet</span>"] and "Also open: 5 in December" in captions(page)


def test_there_is_no_section_without_moves_and_a_settled_month_says_so():
    store(CARD[0])
    assert "Between your accounts" not in [heading.value for heading in opened().subheader]
    store(RENT, ("in", *GIFT[1:]))
    page = opened()
    assert "Everything in December is settled." in captions(page)
    assert "1 pair matched by amount" in [each.label for each in page.tabs[0].expander]


@pytest.mark.parametrize("row", [
    ("r", "amex", "2026-12-12", -4000.0, "AIRPORT TRANSFER TAXI"),  # a purchase on a card
    ("r", "fidelity_cash", "2026-12-12", -4000.0, "DEBIT CARD PURCHASE MONEY TRANSFER SHOP"),
    ("r", "bofa_checking", "2026-12-14", -4000.0, "CHECK 101"),  # the deposit's own account
    ("r", "fidelity_cash", "2026-12-04", -4000.0, "CHECK 101"),  # 11 days
])
def test_money_out_that_cannot_be_the_other_side_stays_in_uncategorized(row):
    store(WIRE, row)
    assert listed() == {"unsorted": ["wire"], "loose": ["r"]}


def test_a_pair_listed_in_the_accounts_file_is_not_among_those_matched_by_amount():
    store(*CARD, EFT, ("out", "fidelity_brokerage", "2026-12-17", -500.0, "Electronic Funds Transfer Paid (Cash)"), RENT, GIFT)
    assert [(pair["out"]["id"], pair["in"]["id"]) for pair in queries.moves(MONTH)["pairs"]] == [("rent", "gift")]
    assert sorted_as("eft", "pay") == [("transfer", "out"), ("transfer", "paid")]


def test_a_row_a_rule_files_as_a_transfer_waits_no_longer_than_one_with_a_hint():
    store(WIRE, rules=OWN)
    assert listed() == {"waiting": ["wire"]}
    store(("late", "bofa_checking", "2027-01-30", -5.0, "CORNER CAFE"), rules=OWN)
    assert listed() == {} and sorted_as("wire") == [("transfer", None)]


def test_many_open_rows_show_ten_until_every_row():
    store(*((f"d{number}", "bofa_checking", f"2026-12-{1 + number % 28:02}", 10.0 + number, f"DEPOSIT {number}") for number in range(60)))
    page = opened()
    assert len(page.tabs[0].get("button_group")) == 10
    page.toggle(key=f"moves_every_unsorted_{MONTH}").set_value(True).run()
    assert not page.exception and len(page.tabs[0].get("button_group")) == 60


def test_without_choices_nothing_is_written_and_nothing_changes():
    store(*CARD, WIRE, EFT, RENT, GIFT, ZELLE)
    before = sorted_as("wire", "eft", "rent", "gift", "zelle", "pay")
    assert before == [(config.UNSORTED, None), ("transfer", None), ("transfer", "gift"), ("transfer", "rent"),
                      (config.UNSORTED, None), ("transfer", "paid")]
    opened()
    assert not config.MOVES_PATH.exists()
    config.MOVES_PATH.write_text("id,choice\n", encoding="utf-8")
    actions.rerun_rules()
    assert sorted_as("wire", "eft", "rent", "gift", "zelle", "pay") == before


# ---------------------------------------------------------------- the three choices


def test_one_click_links_a_wire_to_its_withdrawal_and_undo_takes_it_back():
    store(*CARD, WIRE, BARE)
    assert listed() == {"unsorted": ["wire"], "maybe": ["bare"], "loose": ["cost"]} and december() == [0.0, 5500.0]
    page = choose(opened(), "wire", MINE)
    assert sorted_as("wire", "bare") == [("transfer", "bare"), ("transfer", "wire")] and december() == [0.0, 1500.0]
    assert "1 pair matched by amount, 1 sorted by you" in [each.label for each in page.tabs[0].expander]
    assert saved() == [("wire", MINE)]
    actions.rerun_rules()
    assert december() == [0.0, 1500.0]
    click(page, "move_mine_wire")
    assert saved() == [] and december() == [0.0, 5500.0] and listed()["unsorted"] == ["wire"]


def test_a_row_marked_mine_alone_no_longer_waits_and_is_in_the_cash_flow_line():
    store(EFT, ("late", "fidelity_cash", "2027-01-20", -5.0, "CORNER CAFE"))
    assert sorted_as("eft") == [(config.UNSORTED, None)]  # its wait is over
    choose(opened(), "eft", MINE)
    assert sorted_as("eft") == [("transfer", None)] and listed() == {}
    assert queries.unsettled(MONTH, MONTH) == 500.0


def test_a_click_on_the_choice_a_waiting_row_shows_makes_it_lasting():
    store(EFT)
    page = opened()
    choose(page, "eft", "category")
    choose(page, "eft", None)  # closes Choose a category, and chooses nothing
    assert not config.MOVES_PATH.exists() and page.tabs[0].get("button_group")[0].value == MINE
    choose(page, "eft", None)
    assert saved() == [("eft", MINE)] and listed() == {}


@pytest.mark.parametrize("rules", ["pattern,category,match\n", OWN])
def test_from_outside_is_income_or_spending_and_overrules_a_transfer_rule(rules):
    store(WIRE, ("out", "bofa_checking", "2026-12-05", -700.0, "OUTGOING WIRE 0002"), rules=rules)
    page = choose(opened(), "wire", OUTSIDE)
    choose(page, "out", OUTSIDE)
    assert sorted_as("wire", "out") == [("income", None), ("uncategorized", None)] and december() == [4000.0, 700.0]
    assert listed() == {"loose": ["out"]}
    store(BARE, rules=OWN)
    assert sorted_as("wire", "bare") == [("income", None), ("uncategorized", None)]  # never paired
    click(opened(), "move_outside_wire")
    assert sorted_as("wire") == [("transfer", "bare")]  # the rule counts again


def test_a_rule_that_names_a_real_category_still_sorts_a_row_from_outside():
    store(WIRE, ZELLE)
    for row_id in ("wire", "zelle"):
        actions.mark_move(row_id, OUTSIDE)
    config.RULES_PATH.write_text("pattern,category,match\nZELLE,dining,contains\n", encoding="utf-8")
    actions.rerun_rules()
    assert sorted_as("wire", "zelle") == [("income", None), ("dining", None)]


def test_a_payment_from_outside_is_never_taken_by_a_listed_pair():
    store(*CARD[1:])
    actions.mark_move("paid", OUTSIDE)
    assert sorted_as("pay", "paid") == [("transfer", None), ("income", None)]


@pytest.mark.parametrize(("row", "rules"), [(ZELLE, ""), (EFT, ""), (WIRE, OWN), (("out", *RENT[1:]), "")])
def test_a_category_for_one_row_is_an_itemized_line_and_stop_itemizing_undoes_it(row, rules):
    store(row, rules=rules or "pattern,category,match\n")
    page = choose(opened(), row[0], "category")
    [category] = [box for box in page.selectbox if (box.key or "").startswith("move_category_")]
    [save] = [button for button in page.button if (button.key or "").startswith("move_save_")]
    assert save.disabled and "uncategorized" not in category.options and "transfer" not in category.options
    category.set_value("dining").run()
    [save] = [button for button in page.button if (button.key or "").startswith("move_save_")]
    save.click().run()
    assert not page.exception and not [error for error in page.tabs[0].error if "to brokerage" not in error.value]
    assert december() == [0.0, -row[3]] and listed() == {}
    assert "dining" in config.SPLITS_PATH.read_text(encoding="utf-8")
    assert "1 sorted by you" in [each.label for each in page.tabs[0].expander] and f"{queries.plain_markdown(row[4])} · Dining" in captions(page)
    actions.stop_itemizing(row[0])
    assert list(listed()) == ["unsorted" if row[3] > 0 else "maybe"]


@pytest.mark.parametrize(("row", "category"), [(ZELLE, "dining"), (WIRE, "income"), (EFT, "utilities"), (("out", *RENT[1:]), "travel")])
def test_undo_takes_a_category_back_to_the_state_before_it(row, category):
    store(row)
    before = listed(), sorted_as(row[0]), december()
    page = form(opened(), row[0], category)
    click(page, f"move_save_{row[0]}_0")
    click(page, f"move_category_{row[0]}")
    assert (listed(), sorted_as(row[0]), december()) == before and saved() == []


def test_a_row_itemized_in_several_lines_or_elsewhere_has_no_undo_here():
    store(ZELLE, WIRE)
    actions.save_split("zelle", [{"category": "dining", "amount": 100.0, "memo": ""}])  # as Itemize does
    actions.categorize_move("wire", "dining")
    actions.save_split("wire", [{"category": "dining", "amount": 1.0, "memo": ""}, {"category": "travel", "amount": 3999.0, "memo": ""}])
    assert queries.moves(MONTH)["marked"] == []


def test_always_for_this_text_saves_a_rule():
    store(ZELLE, ("next", "bofa_checking", "2026-12-20", 30.0, "ZELLE FROM A FRIEND"))
    page = form(opened(), "zelle", "dining", always=True)
    assert "Every row with ZELLE FROM A FRIEND in its text." in captions(page)
    click(page, "move_save_zelle_0")
    assert "ZELLE FROM A FRIEND,dining,contains" in config.RULES_PATH.read_text(encoding="utf-8")
    assert not config.SPLITS_PATH.exists() and sorted_as("zelle", "next") == [("dining", None)] * 2


def test_a_rule_that_would_change_nothing_is_refused_and_says_why():
    store(WIRE, rules=OWN)
    page = click(form(opened(), "wire", "dining", always=True), "move_save_wire_0")
    assert page.selectbox(key="move_category_wire_0").value == "dining"  # the form stays, with the reason in it
    assert any("comes first and takes these rows" in error.value for error in page.tabs[0].error)
    assert config.RULES_PATH.read_text(encoding="utf-8") == OWN and listed() == {"waiting": ["wire"]}


def test_a_rule_that_could_undo_moves_with_the_same_text_is_refused():
    store(("mine", "bofa_checking", "2026-11-15", 4000.0, "WIRE TYPE:WIRE IN DATE:111526 ORIG:ME"),
          ("sent", "fidelity_cash", "2026-11-14", -4000.0, "WIRE TRANSFER TO BANK (Cash)"),
          ("aunt", "bofa_checking", "2026-12-09", 900.0, "WIRE TYPE:WIRE IN DATE:120926 ORIG:AUNT"))
    page = click(form(opened(), "aunt", "income", always=True), "move_save_aunt_0")
    assert any("1 other row with WIRE TYPE" in error.value for error in page.tabs[0].error)
    assert sorted_as("mine", "aunt") == [("transfer", "sent"), (config.UNSORTED, None)]
    assert "income" not in config.RULES_PATH.read_text(encoding="utf-8")


def test_always_offers_transfer_which_settles_the_row_and_files_later_ones():
    store(("sav", "bofa_checking", "2026-12-05", -300.0, "ONLINE TRANSFER TO SAV 1234"))
    page = choose(opened(), "sav", "category")
    assert "transfer" not in [name.lower() for name in page.selectbox(key="move_category_sav_0").options]
    click(form(opened(), "sav", "transfer", always=True), "move_save_sav_0")
    assert "ONLINE TRANSFER TO SAV,transfer,contains" in config.RULES_PATH.read_text(encoding="utf-8")
    assert sorted_as("sav") == [("transfer", None)] and listed() == {} and saved() == [("sav", MINE)]


@pytest.mark.parametrize("fidelity_first", [True, False])
def test_the_other_side_of_a_marked_deposit_keeps_its_choices(fidelity_first):
    out = ("out", "fidelity_cash", "2026-12-14", -4000.0, "BANK TRANSACTION BOFA CHECKING")
    store(*CARD, WIRE, *([out] if fidelity_first else []))
    actions.mark_move("wire", MINE)
    if not fidelity_first:
        store(out)
    assert listed() == {"maybe": ["out"], "loose": ["cost"]} and december() == [0.0, 5500.0]
    choose(opened(), "out", MINE)
    assert sorted_as("wire", "out") == [("transfer", "out"), ("transfer", "wire")] and december() == [0.0, 1500.0]


def test_a_marked_deposit_that_two_withdrawals_fit_leaves_both_listed():
    store(WIRE, BARE, ("bare2", "fidelity_cash", "2026-12-16", *BARE[3:]))
    actions.mark_move("wire", MINE)
    assert sorted(listed()["maybe"]) == ["bare", "bare2"]


@pytest.mark.parametrize(("account", "day"), [("fidelity_brokerage", "2026-12-22"), ("fidelity_cash", "2026-12-07")])
def test_a_choice_never_takes_a_settled_pair_apart(account, day):
    store(("a", "fidelity_cash", "2026-12-14", -4000.0, "WIRE TRANSFER TO BANK"), WIRE, ("c", account, day, -4000.0, "WIRE TRANSFER OUT"))
    before = sorted_as("a", "wire")
    assert before == [("transfer", "wire"), ("transfer", "a")]
    actions.mark_move("c", MINE)
    assert sorted_as("a", "wire", "c") == [*before, ("transfer", None)]


def test_a_later_choice_never_takes_the_pair_of_an_earlier_one_apart():
    store(WIRE, BARE)
    actions.mark_move("wire", MINE)
    store(("check", "fidelity_brokerage", "2026-12-16", -4000.0, "CHECK 101"))
    actions.mark_move("check", MINE)
    assert sorted_as("wire", "bare", "check") == [("transfer", "bare"), ("transfer", "wire"), ("transfer", None)]


def test_a_second_click_of_a_double_click_saves_nothing_and_shows_nothing_chosen():
    store(WIRE, ZELLE, EFT, RENT, GIFT)
    page = choose(opened(), "wire", OUTSIDE)
    page.session_state["moves_changed"] = time.monotonic() + 60  # however slow the test is
    for row_id, choice in (("zelle", OUTSIDE), ("eft", None)):
        [pills] = [group for group in page.get("button_group") if (group.key or "").startswith(f"move_{row_id}_")]
        pills.set_value(choice).run()
    page.button(key="move_outside_wire").click().run()
    assert not page.exception and saved() == [("wire", OUTSIDE)]
    assert [group.value for group in page.tabs[0].get("button_group")] == [None, MINE]


def test_a_form_half_filled_in_stays_when_another_row_is_sorted():
    store(WIRE, ZELLE)
    page = choose(form(opened(), "zelle", "dining"), "wire", OUTSIDE)
    assert page.selectbox(key="move_category_zelle_0").value == "dining"
    click(page, "move_outside_wire")
    assert page.selectbox(key="move_category_zelle_0").value == "dining"


def test_a_category_that_cannot_be_saved_leaves_a_waiting_row_waiting():
    store(EFT)
    config.SPLITS_PATH.write_text("nothing\n", encoding="utf-8")
    with pytest.raises(categorize.SplitsError):
        actions.categorize_move("eft", "dining")
    assert saved() == [] and sorted_as("eft") == [("transfer", None)]


def test_itemized_lines_win_over_a_choice():
    store(WIRE, BARE)
    actions.save_split("wire", [{"category": "income", "amount": 3000.0, "memo": ""}, {"category": "dining", "amount": 1000.0, "memo": ""}])
    actions.mark_move("wire", MINE)
    assert sorted_as("wire", "bare") == [(config.UNSORTED, None), ("uncategorized", None)] and december() == [3000.0, 3000.0]
    assert not queries.split_problems() and not queries.moves(MONTH)["marked"]


# ---------------------------------------------------------------- not a match


def test_not_a_match_puts_rent_back_in_spending_and_makes_no_income_of_a_gift():
    store(RENT, GIFT)
    assert december() == [0.0, 0.0]
    page = click(opened(), "move_pairs_rent_gift")
    assert saved() == [("rent", "not:gift")]
    assert listed() == {"unsorted": ["gift"], "maybe": ["rent"]} and december() == [0.0, 2000.0]
    assert "1 sorted by you" in [each.label for each in page.tabs[0].expander]
    click(page, "move_apart_rent_gift")
    assert saved() == [] and sorted_as("rent") == [("transfer", "gift")]


@pytest.mark.parametrize("rules", ["pattern,category,match\n", OWN])
def test_two_rows_that_are_no_match_pair_with_nothing_until_sorted_and_never_with_each_other(rules):
    store(RENT, GIFT, rules=rules)
    actions.separate_pair("rent", "gift")
    store(("other", "fidelity_brokerage", "2026-12-04", -2000.0, "WIRE TRANSFER TO BANK (Cash)"), rules=rules)
    assert [partner for _, partner in sorted_as("rent", "gift", "other")] == [None] * 3 and listed()["unsorted"] == ["gift"]
    actions.mark_move("gift", MINE)
    assert sorted_as("rent", "gift")[1] == ("transfer", "other") and sorted_as("rent") == [("uncategorized", None)]
    actions.mark_move("rent", MINE)
    assert sorted_as("rent", "gift") == [("transfer", None), ("transfer", "other")]


def test_undo_of_not_a_match_brings_back_the_choice_that_made_the_pair():
    store(WIRE, BARE)
    page = choose(opened(), "wire", MINE)
    click(page, "move_pairs_bare_wire")
    assert listed() == {"unsorted": ["wire"], "maybe": ["bare"]}
    click(page, "move_apart_bare_wire")
    assert saved() == [("wire", MINE)] and sorted_as("wire") == [("transfer", "bare")]


def test_a_retirement_contribution_wrongly_matched_still_finds_its_other_side():
    roth = ("roth", "fidelity_roth", "2026-12-03", 500.0, "EFT CONTRIBUTION CURRENT YEAR (Cash)")
    store(("rent", "bofa_checking", "2026-12-02", -500.0, "WIRE OUT RENT"), roth)
    assert sorted_as("rent") == [("transfer", "roth")]
    actions.separate_pair("rent", "roth")
    assert sorted_as("rent", "roth") == [("uncategorized", None), ("retirement", None)]
    store(("real", "fidelity_cash", "2026-12-03", -500.0, "WIRE TRANSFER TO ROTH"))
    assert sorted_as("rent", "roth", "real") == [("uncategorized", None), ("retirement", "real"), ("transfer", "roth")]


def test_a_pair_across_a_month_end_is_in_both_months():
    store(("out", "fidelity_cash", "2026-11-30", *RENT[3:]), GIFT)
    for month in ("2026-11", MONTH):
        assert len(queries.moves(month)["pairs"]) == 1
    actions.separate_pair("out", "gift")
    assert listed("2026-11") == {"maybe": ["out"]} and listed() == {"unsorted": ["gift"]}


# ---------------------------------------------------------------- the file


def test_a_choice_stays_when_the_banks_file_later_brings_the_same_row():
    config.RULES_PATH.write_text("pattern,category,match\n", encoding="utf-8")
    bring(feed_text(("t1", 5, 900.0, "Incoming wire"), account="bofa_checking"))
    actions.rerun_rules()
    [row] = queries.open_moves()["unsorted"]
    actions.mark_move(row["id"], OUTSIDE)
    bring(bofa_text((6, 900.0, "WIRE TYPE:WIRE IN", 1000.0)))
    actions.rerun_rules()
    assert queries.income_and_spending().loc["2026-10"].tolist() == [900.0, 0.0] and not queries.move_problems()


@pytest.mark.parametrize("broken", [b"id,choice\n\"wire,mine\n", b"nothing\n", "id,choice\nwire,caf\u00e9\n".encode("cp1252")])
def test_a_broken_file_is_named_and_stops_nothing_and_is_not_written_over(broken):
    store(WIRE, BARE)
    config.MOVES_PATH.write_bytes(broken)
    actions.rerun_rules()
    page = opened()
    [warning] = [each.value for each in page.sidebar.warning if "Between your accounts" in each.value]
    assert "moves.csv" in warning and listed() == {"unsorted": ["wire"], "maybe": ["bare"]}
    assert warning in [each.value for each in page.tabs[0].warning]
    choose(page, "wire", MINE)
    assert any("moves.csv" in error.value for error in page.tabs[0].error) and config.MOVES_PATH.read_bytes() == broken


def test_a_line_that_is_not_used_is_reported_and_does_no_harm():
    store(WIRE)
    config.MOVES_PATH.write_text("id,choice\ngone,mine\nwire,perhaps\nwire,not:gone\n", encoding="utf-8")
    actions.rerun_rules()
    assert listed() == {"unsorted": ["wire"]}
    assert [(problem["id"], "isn't among" in problem["reason"]) for problem in queries.move_problems()] == [
        ("gone", True), ("wire", False), ("wire", True)]
    assert not opened().exception
    actions.mark_move("wire", OUTSIDE)
    assert saved() == [("gone", "mine"), ("wire", "not:gone"), ("wire", "outside")]


def test_a_description_with_markup_is_shown_as_typed():
    text = "WIRE ![x](https://example.com/p.png) $5$"
    store(("in", *GIFT[1:4], text))
    page = opened()
    shown = queries.plain_markdown(text)
    assert shown in captions(page) and page.tabs[0].get("button_group")[0].label.startswith(shown)
    choose(page, "in", OUTSIDE)
    assert f"{shown} · From outside" in captions(page)


def test_a_click_in_a_tab_left_behind_changes_no_row():
    store(RENT, GIFT, WIRE, EFT)
    behind, other = opened(), opened()
    click(other, "move_pairs_rent_gift")
    choose(other, "wire", OUTSIDE)
    before = saved()
    choose(behind, "wire", MINE)  # settled there meanwhile
    assert saved() == before
    stale = opened()
    click(other, "move_apart_rent_gift")
    before = saved()
    click(stale, "move_apart_rent_gift")
    assert saved() == before


def test_the_comparison_with_a_bank_feed_takes_a_choice_as_it_is():
    store(WIRE)
    actions.mark_move("wire", OUTSIDE)
    [stored] = feeds.stored_rows("bofa_checking")
    assert feeds.same_category("bofa_checking", {"description": "Wire"}, stored, [])
