"""Tests for categories of your own: adding one, where it shows up at once (rules, the Uncategorized table,
the budget, spending and income), renaming or removing one that nothing uses, hand edits, and
existing data carrying on as it was. All made up; conftest gives each test an empty data folder and
the built-in lists."""

import shutil

import pytest

import actions
import budget
import categorize
import config
import queries
from test_receipts_ui import app, store_rows as rows
from test_subcategories import stored as stored_categories

VET_LINE = '\n[[line]]\ngroup = "Lifestyle"\nitem = "Vet"\nclass = "Discretionary"\nmonthly = 40\ncategory = "pets"\n'


def budget_with_vet_line() -> None:
    """The example budget plus a Vet line compared with pets."""
    config.BUDGET_PATH.write_text(budget.BUDGET_EXAMPLE.read_text(encoding="utf-8") + VET_LINE, encoding="utf-8")


# ---------------------------------------------------------------- with none of your own


def test_rows_already_categorized_keep_their_categories_when_one_is_added():
    rows(("g1", "amex", "2026-10-03", -210.0, "COSTCO WHSE #0123", "uncategorized"),
         ("p1", "bofa_checking", "2026-10-15", 3000.0, "ACME PAYROLL", "uncategorized"),
         ("u1", "amex", "2026-10-04", -12.0, "CORNER CAFE 00042", "uncategorized"))
    actions.rerun_rules()  # rules.csv starts from the example
    before = (stored_categories(), queries.spending_by_category("2026-10"), queries.income_and_spending())
    actions.add_category("pets", "spending")
    actions.add_category("freelance", "income")
    actions.rerun_rules()
    assert stored_categories() == before[0] == {"g1": "groceries", "p1": "income", "u1": "uncategorized"}
    assert queries.spending_by_category("2026-10").equals(before[1])
    assert queries.income_and_spending().equals(before[2])


# ---------------------------------------------------------------- adding one


def test_a_new_category_is_saved_in_the_data_folder_and_offered_at_once():
    assert actions.add_category("  Pet   Care ", "spending") == "pet care"
    assert actions.add_category("Freelance", "income") == "freelance"
    assert config.read_categories(config.CATEGORIES_PATH) == {"spending": ["pet care"], "income": ["freelance"]}
    assert config.SPENDING_CATEGORIES[-2:] == ["pet care", "uncategorized"]  # uncategorized stays last
    assert config.INCOME_CATEGORIES == ["income", "freelance"]
    assert "freelance" not in config.SPENDING_CATEGORIES
    assert {"pet care", "freelance"} <= set(config.all_categories())
    assert not list(config.CATEGORIES_PATH.parent.glob("*.new"))


def test_rules_sort_rows_into_a_new_spending_category_and_spending_counts_it():
    rows(("v1", "amex", "2026-10-03", -80.0, "PAWS VET CLINIC 0042", "uncategorized"),
         ("g1", "amex", "2026-10-04", -50.0, "COSTCO WHSE #0123", "uncategorized"))
    with pytest.raises(categorize.RulesError, match="isn't a category"):
        actions.add_rule("PAWS VET", "pets")
    actions.add_category("pets", "spending")
    actions.add_rule("PAWS VET", "pets", examples=["PAWS VET CLINIC 0042"])
    actions.rerun_rules()
    assert stored_categories() == {"v1": "pets", "g1": "groceries"}
    spending = queries.spending_by_category("2026-10").set_index("category")["amount"]
    assert spending.to_dict() == {"pets": 80.0, "groceries": 50.0}
    assert queries.income_and_spending().loc["2026-10", "spending"] == 130.0


def test_a_new_income_category_counts_as_the_months_income():
    rows(("f1", "bofa_checking", "2026-10-10", 500.0, "UPWORK ESCROW 7781", "uncategorized"),
         ("p1", "bofa_checking", "2026-10-15", 3000.0, "ACME PAYROLL", "uncategorized"),
         ("g1", "amex", "2026-10-04", -50.0, "COSTCO WHSE #0123", "uncategorized"))
    actions.add_category("Freelance", "income")
    actions.add_rule("UPWORK", "freelance")
    actions.rerun_rules()
    assert stored_categories()["f1"] == "freelance"
    assert queries.income_and_spending().loc["2026-10"].to_dict() == {"income": 3500.0, "spending": 50.0}
    assert queries.verdict("2026-10")["income"] == 3500.0
    assert "freelance" not in queries.spending_by_category("2026-10")["category"].tolist()


def test_a_budget_line_can_be_compared_with_a_new_spending_category():
    budget_with_vet_line()
    with pytest.raises(budget.BudgetError, match="category must be one of"):
        budget.load(config.BUDGET_PATH)
    actions.add_category("pets", "spending")
    plan = budget.load(config.BUDGET_PATH)
    planned = budget.budget_by_category(plan).set_index("category")
    assert planned.loc["pets", "monthly"] == 40.0 and planned.loc["pets", "lines"] == "Vet"
    assert budget.ask_category("Vet", prompt=lambda _: "Pets", say=lambda _: None) == "pets"  # the interview offers it

    rows(("v1", "amex", "2026-10-03", -55.0, "PAWS VET", "pets"), ("k1", "amex", "2026-10-05", -20.0, "TOY BOX", "kids"))
    actions.add_category("kids", "spending")
    frame, _ = queries.budget_vs_actual(plan, "2026-10")
    compared = frame.set_index("category")
    assert compared.loc["pets", ["budget", "spent", "difference"]].tolist() == [40.0, 55.0, -15.0]
    assert compared.loc["kids", "budget"] == 0.0 and compared.loc["kids", "lines"] == "(no budget line)"


@pytest.mark.parametrize(("name", "kind", "problem"), [
    ("Groceries", "spending", "already a category"),
    ("income", "income", "already a category"),
    ("Total", "spending", "already a category"),
    ("pets", "spending", "already a category"),  # added just before
    ("PETS", "income", "already a category"),  # one name, one kind
    ("   ", "spending", "type a name"),
    ("cats, dogs", "spending", "can't be a category name"),
    ("9 lives", "spending", "can't be a category name"),
    ("x" * 31, "spending", "can't be a category name"),
    ("savings", "saving", "counts as spending or income"),
])
def test_a_name_that_is_taken_or_unusable_changes_nothing(name, kind, problem):
    actions.add_category("pets", "spending")
    before = config.CATEGORIES_PATH.read_text(encoding="utf-8")
    with pytest.raises(config.CategoriesError, match=problem):
        actions.add_category(name, kind)
    assert config.CATEGORIES_PATH.read_text(encoding="utf-8") == before
    assert config.YOUR_CATEGORIES == {"spending": ["pets"], "income": []}
    assert not list(config.CATEGORIES_PATH.parent.glob("*.new"))


# ---------------------------------------------------------------- renaming and removing


def test_one_that_nothing_uses_can_be_renamed_then_removed():
    actions.add_category("pest", "spending")
    actions.add_category("gifts", "income")
    assert actions.category_uses("pest") == ""
    assert actions.rename_category("pest", "Pets") == "pets"
    assert config.YOUR_CATEGORIES == {"spending": ["pets"], "income": ["gifts"]}
    assert "pest" not in config.all_categories() and "pets" in config.SPENDING_CATEGORIES
    actions.remove_category("gifts")
    assert config.read_categories(config.CATEGORIES_PATH) == {"spending": ["pets"], "income": []}
    assert config.INCOME_CATEGORIES == ["income"]


@pytest.mark.parametrize(("use", "said"), [
    (lambda: actions.add_rule("PAWS VET", "pets"), "1 rule"),
    (budget_with_vet_line, "the budget line Vet"),
    (lambda: rows(("v1", "amex", "2026-10-03", -80.0, "PAWS VET", "pets")), "1 transaction"),
])
def test_one_in_use_stays_as_it_is(use, said):
    actions.add_category("pets", "spending")
    use()
    assert actions.category_uses("pets") == said
    for change in (lambda: actions.rename_category("pets", "animals"), lambda: actions.remove_category("pets")):
        with pytest.raises(config.CategoriesError, match=f"pets is used by {said}"):
            change()
    assert config.YOUR_CATEGORIES["spending"] == ["pets"]


def test_every_use_is_named():
    actions.add_category("pets", "spending")
    actions.add_rule("PAWS VET", "pets")
    actions.add_rule("PETCO", "pets")
    budget_with_vet_line()
    rows(("v1", "amex", "2026-10-03", -80.0, "PAWS VET", "pets"))
    assert actions.category_uses("pets") == "2 rules, the budget line Vet and 1 transaction"


def test_the_built_in_categories_stay():
    for change in (lambda: actions.rename_category("groceries", "food"), lambda: actions.remove_category("groceries")):
        with pytest.raises(config.CategoriesError, match="isn't one of your categories"):
            change()
    assert not config.CATEGORIES_PATH.exists()


# ---------------------------------------------------------------- by hand


def test_a_hand_edited_categories_file_counts_from_re_run_rules():
    config.CATEGORIES_PATH.write_text('spending = ["Garden"]\n', encoding="utf-8")
    config.RULES_PATH.write_text("pattern,category,match\nHOME DEPOT,garden,contains\n", encoding="utf-8")
    rows(("h1", "amex", "2026-10-03", -45.0, "THE HOME DEPOT #1950", "uncategorized"))
    actions.rerun_rules()
    assert config.SPENDING_CATEGORIES[-2:] == ["garden", "uncategorized"]
    assert stored_categories() == {"h1": "garden"}


def test_a_broken_categories_file_is_named_and_changes_nothing(tmp_path):
    config.CATEGORIES_PATH.write_text('spending = ["groceries"]\n', encoding="utf-8")
    with pytest.raises(config.CategoriesError, match="categories.toml: 'groceries' is already a category"):
        actions.rerun_rules()
    assert config.SPENDING_CATEGORIES == config.BUILT_IN_SPENDING
    export = tmp_path / "activity.csv"
    export.write_text("Date,Description,Amount\n10/03/2026,COSTCO WHSE #0123,210.00\n", encoding="utf-8")
    results = actions.import_files([export])
    assert results[0]["rows_new"] == 1  # the file is loaded all the same
    assert results[-1]["file"] == "categories.toml" and "files were loaded" in results[-1]["error"]


HAND_EDITED = """\
# My categories, by hand

spending = [
    "Pets",  # the dog
    # outdoors
    "garden",
]  # that's all
income = ["side work"]  # weekends

# What Amex calls them
[source_categories.amex]
'Shops-Pets' = "Pets"  # most of it
# none for travel
"""


def saved_text() -> str:
    return config.CATEGORIES_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize(("change", "old", "new"), [
    (lambda: actions.add_category("Boat", "spending"), '    "garden",\n', '    "garden",\n    "boat",\n'),
    (lambda: actions.add_category("gifts", "income"), '["side work"]', '["side work", "gifts"]'),
    (lambda: actions.rename_category("garden", "Yard"), '"garden"', '"yard"'),
    (lambda: actions.remove_category("garden"), '    "garden",\n', ""),
    (lambda: actions.map_source_category("amex", "Shops-Pets", "garden"), '= "Pets"  #', '= "garden" #'),  # its comment stays in its column
    (lambda: actions.map_source_category("amex", "Food-Bar", "dining"), "# most of it\n", '# most of it\n"Food-Bar" = "dining"\n'),
    (lambda: actions.map_source_category("amex", "Shops-Pets", "pets"), "", ""),  # as it was: "Pets" stays as typed
    (lambda: actions.map_source_category("chase", "Food", "dining"), "# none for travel\n",
     f'# none for travel\n\n[source_categories.chase]  {actions.SOURCE_NOTE}\n"Food" = "dining"\n'),
])
def test_a_save_changes_only_its_own_entry_in_a_hand_edited_file(change, old, new):
    config.CATEGORIES_PATH.write_text(HAND_EDITED, encoding="utf-8")
    change()
    assert saved_text() == HAND_EDITED.replace(old, new)


def test_a_list_the_file_does_not_have_yet_goes_above_the_tables():
    config.CATEGORIES_PATH.write_text('# Mine\n\n# Bills\n[sub]\nutilities = ["power"]\n', encoding="utf-8")
    actions.add_category("gifts", "income")
    assert saved_text() == '# Mine\nincome = ["gifts"]\n\n# Bills\n[sub]\nutilities = ["power"]\n'
    actions.add_category("pets", "spending")
    assert saved_text().startswith('# Mine\nincome = ["gifts"]\nspending = ["pets"]\n\n# Bills\n')


def test_a_first_categories_file_is_written_as_ever():
    actions.add_category("pets", "spending")
    actions.map_source_category("amex", "Shops-Pets", "pets")
    assert saved_text() == (actions.CATEGORIES_HEADER + 'spending = ["pets"]\nincome = []\n\n[source_categories.amex]  '
                            "# the bank's own category = the one a new rule is offered\n\"Shops-Pets\" = \"pets\"\n")


@pytest.mark.parametrize("mapped", ['source_categories = { amex = { "Shops-Pets" = "pets" } }  # mine\n',
                                    'source_categories.amex."Shops-Pets" = "pets"  # mine\n',
                                    '[source_categories]\namex = { "Shops-Pets" = "pets" }  # mine\n'])
def test_mappings_written_another_way_are_changed_right(mapped):
    config.CATEGORIES_PATH.write_text('# Top\nspending = ["pets"]\n' + mapped, encoding="utf-8")
    actions.map_source_category("amex", "Food-Bar", "dining")
    actions.map_source_category("chase", "Food", "dining")
    actions.map_source_category("amex", "Shops-Pets", "shopping")
    assert config.read_source_categories(config.CATEGORIES_PATH) == {
        "amex": {"Shops-Pets": "shopping", "Food-Bar": "dining"}, "chase": {"Food": "dining"}}
    assert "# Top\n" in saved_text() and "# mine\n" in saved_text()


def test_a_list_that_cannot_be_changed_in_place_is_written_right_all_the_same():
    config.CATEGORIES_PATH.write_text('# Top\nspending = ["pets" # the dog\n, "garden" # outdoors\n]  # end\n', encoding="utf-8")
    actions.add_category("boat", "spending")
    assert saved_text() == '# Top\nspending = ["pets", "garden", "boat"]  # end\n'


@pytest.mark.parametrize("under", ["", " # garden, too", '\n    # none after "garden"', "\n\n    # none after"])
def test_a_new_name_after_a_last_one_without_a_comma_keeps_the_comments(under):
    config.CATEGORIES_PATH.write_text(f'spending = [\n    "pets",  # cats\n    # last one\n    "garden"{under}\n]  # mine\n',
                                      encoding="utf-8")
    actions.add_category("boat", "spending")
    text = config.CATEGORIES_PATH.read_text(encoding="utf-8")
    assert config.read_categories(config.CATEGORIES_PATH)["spending"] == ["pets", "garden", "boat"]
    assert all(comment in text for comment in ("# cats", "# last one", under.strip(), "]  # mine\n"))


def test_adding_and_removing_a_subcategory_leaves_no_blank_lines_behind():
    config.CATEGORIES_PATH.write_text('spending = ["pets"]\n', encoding="utf-8")
    sizes = set()
    for _ in range(3):
        actions.add_subcategory("pets", "vet")
        actions.remove_category("pets/vet")
        sizes.add(config.CATEGORIES_PATH.stat().st_size)
    assert len(sizes) == 1


def test_a_file_that_reads_back_as_something_else_is_not_written(monkeypatch):
    config.CATEGORIES_PATH.write_text(HAND_EDITED, encoding="utf-8")
    monkeypatch.setattr(actions, "with_categories", lambda text, *_: text)
    with pytest.raises(config.CategoriesError, match="didn't read back"):
        actions.add_category("boat", "spending")
    assert saved_text() == HAND_EDITED and "boat" not in config.SPENDING_CATEGORIES


def test_a_categories_file_keeps_windows_line_ends():
    config.CATEGORIES_PATH.write_bytes(HAND_EDITED.replace("\n", "\r\n").encode())
    actions.add_category("boat", "spending")
    assert config.CATEGORIES_PATH.read_bytes() == HAND_EDITED.replace(
        '"garden",\n', '"garden",\n    "boat",\n').replace("\n", "\r\n").encode()


# ---------------------------------------------------------------- on the page


def rule_table_categories(page) -> list[str]:
    """The categories the Uncategorized table's Category column offers."""
    import json

    [table] = [frame for frame in page.dataframe if frame.proto.editing_mode]
    return json.loads(table.proto.columns)["category"]["type_config"]["options"]


WINDOWS_FILES = {
    "BUDGET_PATH": '[[line]]\nitem = "Café"\ncategory = "pets"\n', "RULES_PATH": "pattern,category,match\nCAFÉ,dining,contains\n",
    "ITEM_RULES_PATH": "pattern,category,match\nCAFÉ,dining,contains\n",
    "SPLITS_PATH": "id,line,category,amount,memo\nr0,1,dining,-5.00,CAFÉ\n",
    "RECEIPTS_PATH": "id,line,kind,name,quantity,amount\nr0,1,item,CAFÉ,1,5.00\n",
}


def test_the_page_opens_with_a_category_of_yours_and_files_in_windows_encoding():
    rows(("v1", "amex", "2026-10-03", -80.0, "PAWS VET CLINIC 0042", "uncategorized"))
    actions.add_category("pets", "spending")
    for name, text in WINDOWS_FILES.items():
        getattr(config, name).write_bytes(text.encode("cp1252"))
        assert f"{getattr(config, name).name}, which can't be read right now" in actions.category_uses("pets")
    with pytest.raises(config.CategoriesError, match="can't be removed"):
        actions.remove_category("pets")
    page = app()
    assert any("rules.csv, which can't be read right now" in caption.value for caption in page.sidebar.caption)


def test_a_budget_with_single_brackets_keeps_the_category_and_the_page():
    actions.add_category("pets", "spending")
    config.BUDGET_PATH.write_text('[line]\nitem = "Vet"\ncategory = "pets"\n', encoding="utf-8")
    assert actions.category_uses("pets") == "the budget line in budget.toml, which can't be read right now"


def test_the_page_adds_a_category_that_the_rule_table_offers_at_once():
    rows(("v1", "amex", "2026-10-03", -80.0, "PAWS VET CLINIC 0042", "uncategorized"))
    page = app()
    assert "pets" not in rule_table_categories(page)
    [name] = [box for box in page.sidebar.text_input if box.label == "New category"]
    name.input("Pets")
    [add] = [button for button in page.sidebar.button if button.label == "Add category"]
    add.click().run()
    assert not page.exception
    assert "Added pets" in page.sidebar.success[0].value
    assert config.read_categories(config.CATEGORIES_PATH)["spending"] == ["pets"]
    assert "pets" in rule_table_categories(page)

    assert page.selectbox(key="category_pick").value == "pets"
    [rename_to] = [box for box in page.sidebar.text_input if box.label == "Rename to"]
    rename_to.input("Animals")
    [rename] = [button for button in page.sidebar.button if button.label == "Rename"]
    rename.click().run()
    assert not page.exception
    assert "Renamed pets to animals." in page.sidebar.success[0].value
    options = rule_table_categories(page)
    assert "animals" in options and "pets" not in options


def test_the_page_says_what_keeps_a_category_in_use(tmp_path):
    shutil.copyfile(categorize.RULES_EXAMPLE, config.RULES_PATH)
    actions.add_category("pets", "spending")
    rows(("v1", "amex", "2026-10-03", -80.0, "PAWS VET CLINIC 0042", "pets"))
    page = app()
    assert any("Used by 1 transaction" in caption.value for caption in page.sidebar.caption)
    assert not [button for button in page.sidebar.button if button.label in ("Rename", "Remove")]


# ---------------------------------------------------------------- unsorted deposits, which are in no category

WIRE = ("wire", "bofa_checking", "2026-10-15", 4000.0, "WIRE TYPE:WIRE IN", "uncategorized")


def test_unsorted_is_offered_nowhere_and_a_category_of_yours_may_be_called_that():
    config.CATEGORIES_PATH.write_text('income = ["unsorted"]\n', encoding="utf-8")
    config.RULES_PATH.write_text("pattern,category,match\nGIFT,unsorted,contains\n", encoding="utf-8")
    config.reload_categories()
    rows(WIRE, ("gift", "bofa_checking", "2026-10-16", 50.0, "GIFT FROM AUNT", "uncategorized"),
         ("shop", "amex", "2026-10-17", 0.0, "CORNER SHOP", "uncategorized"))
    actions.rerun_rules()
    assert [queries.transaction(key)["category"] for key in ("wire", "gift")] == [config.UNSORTED, "unsorted"]
    assert queries.income_and_spending().loc["2026-10"].tolist() == [50.0, 0.0]
    assert config.UNSORTED not in config.all_categories()
    page = app()
    offered = rule_table_categories(page)
    assert "unsorted" in offered and config.UNSORTED not in offered
    with pytest.raises(config.CategoriesError):
        actions.add_category(config.UNSORTED, "income")
    with pytest.raises(config.CategoriesError, match="isn't a category"):
        actions.map_source_category("amex", "Transfers", config.UNSORTED)


def test_an_unsorted_deposit_is_under_between_your_accounts_and_can_be_itemized():
    rows(WIRE)
    actions.rerun_rules()
    assert queries.uncategorized("2026-10").empty and queries.uncategorized_rows("2026-10").empty
    assert [row["id"] for row in queries.moves("2026-10")["open"]["unsorted"]] == ["wire"]
    actions.save_split("wire", [{"category": "income", "amount": 3000.0, "memo": ""}, {"category": "dining", "amount": 1000.0, "memo": ""}])
    assert not queries.moves("2026-10")["open"]["unsorted"]
    assert queries.income_and_spending().loc["2026-10"].tolist() == [3000.0, -1000.0]


@pytest.mark.parametrize(("group", "words"), [
    ({"suggested_from": "rule ACME", "source_category": "Travel"}, "suggested: rule ACME"),
    ({"source_category": "Travel"}, "Amex: Travel"),
    ({}, ""),
])
def test_what_the_why_column_says(group, words):
    import dashboard

    assert dashboard.why_words({"suggested_from": "", "source_category": "", **group}) == words
