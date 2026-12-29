"""Phase 8, the engine: [[adjustment]], [[class]] and `saving` in budget.toml, a line's amount in each
month, the annual figures of a year, Budget vs actual by month, the interview and the export check.
All on the made-up budget of tests/test_budget.py; nothing here is real. The page's editors and the
writes behind them are in test_budget_editors.py."""

import re
from contextlib import closing
from pathlib import Path

import pytest

import budget
import config
import db
import export_public
import queries
from test_budget import LINES, budget_file

EXAMPLE = budget.BUDGET_EXAMPLE.read_text(encoding="utf-8")
# The tests' lines plus Gifts, Travel and renter's insurance; Dining out is compared with dining.
BASE_LINES = [
    *[(g, i, c, a + ('\ncategory = "dining"' if i == "Dining out" else "")) for g, i, c, a in LINES[:-1]],
    ("Lifestyle", "Gifts & donations", "Discretionary", "monthly = 50"),
    ("Lifestyle", "Travel", "Discretionary", "monthly = 150"),
    LINES[-1],
]
BASE_LINES.insert([line[1] for line in BASE_LINES].index("Rent") + 1, ("Housing", "Renter's insurance", "Necessary", "monthly = 15"))
GIFTS = "Gifts & donations"
MONTHS = list(range(1, 13))


def adjustment(item: str, months: list[int], change: str, funding: str = "", year: int | None = None,
               note: str = "") -> str:
    """One [[adjustment]] table as text; `change` is like "set = 300"."""
    lines = ["[[adjustment]]", f'item = "{item}"', f"months = {months}", *([f"year = {year}"] if year else []), change]
    if funding:
        lines.append(f'funding = "{funding}"')
    if note:
        lines.append(f'note = "{note}"')
    return "\n".join(lines) + "\n"


def class_tables(*names: str) -> str:
    return "\n".join(f'[[class]]\nname = "{name}"\n' for name in names)


def shaped(tmp_path: Path, *tables: str, lines=BASE_LINES, subfolder: str = "") -> Path:
    """budget.toml with the made-up inputs and lines, then these tables (adjustments, classes) after them."""
    folder = tmp_path / subfolder if subfolder else tmp_path
    folder.mkdir(exist_ok=True)
    path = budget_file(folder, lines)
    path.write_text(path.read_text(encoding="utf-8") + "\n" + "\n".join(tables), encoding="utf-8")
    return path


def plan_of(tmp_path: Path, *tables: str, lines=BASE_LINES, subfolder: str = "") -> dict:
    return budget.load(shaped(tmp_path, *tables, lines=lines, subfolder=subfolder))


def reclassed(lines: list, mapping: dict[str, str]) -> list:
    """The lines with some classes renamed."""
    return [(g, i, mapping.get(c, c), a) for g, i, c, a in lines]


def without(*items: str) -> list:
    return [line for line in BASE_LINES if line[1] not in items]


def amounts(plan: dict, item: str, year: int = 2026) -> list[float]:
    """One line's twelve months."""
    position = [line["item"] for line in plan["line"]].index(item)
    return budget.month_amounts(plan, year).iloc[position].tolist()


def annual(plan: dict, item: str, year: int) -> float:
    return float(budget.line_items(plan, year).set_index("item").loc[item, "annual"])


SET_300 = adjustment(GIFTS, [11, 12], "set = 300")
SET_300_YEAR = adjustment(GIFTS, [11, 12], "set = 300", "year")
DEC_PERCENT = adjustment(GIFTS, [12], "percent = 200", year=2026)


# ---------------------------------------------------------------- a line's amount in each month

@pytest.mark.parametrize(
    ("tables", "year", "january_to_october", "november", "december", "total", "surplus_change"),
    [
        ((SET_300,), 2026, 50, 300, 300, 1_100, -500),
        ((SET_300_YEAR,), 2026, 0, 300, 300, 600, 0),
        ((SET_300_YEAR, DEC_PERCENT), 2026, 25, 300, 150, 700, -100),
        ((SET_300_YEAR, DEC_PERCENT), 2027, 0, 300, 300, 600, 0),
    ],
)
def test_the_worked_numbers_of_gifts_at_fifty_dollars(tmp_path, tables, year, january_to_october, november, december,
                                                      total, surplus_change):
    base = plan_of(tmp_path, subfolder="base")
    plan = plan_of(tmp_path, *tables)
    months = amounts(plan, GIFTS, year)
    assert months[:10] == [january_to_october] * 10
    assert months[10:] == [november, december]
    assert annual(plan, GIFTS, year) == total
    assert annual(plan, "Unallocated", year) - annual(base, "Unallocated", year) == pytest.approx(surplus_change)
    assert budget.line_items(plan)["monthly"].tolist() == budget.line_items(base)["monthly"].tolist()  # the usual month


def test_travel_up_two_thousand_in_june_2027_only(tmp_path):
    base = plan_of(tmp_path, subfolder="base")
    plan = plan_of(tmp_path, adjustment("Travel", [6], "add = 2_000", year=2027))
    assert amounts(plan, "Travel", 2027)[5] == 2_150
    assert annual(plan, "Travel", 2027) == 3_800
    surplus = [line["item"] for line in plan["line"]].index("Unallocated")
    assert (budget.month_amounts(base, 2027)[6][surplus] - budget.month_amounts(plan, 2027)[6][surplus]
            == pytest.approx(2_000))
    # 2026 holds no adjustment: its annual is exactly what it was, and the frame says it is untouched.
    untouched = budget.line_items(plan, 2026)
    assert untouched["annual"].tolist() == budget.line_items(plan)["annual"].tolist()
    assert untouched.attrs["year_touched"] is False
    assert budget.line_items(plan, 2027).attrs["year_touched"] is True


def test_percent_and_add_apply_to_the_usual_month_and_never_compound(tmp_path):
    plan = plan_of(tmp_path, adjustment(GIFTS, [1], "percent = -50"), adjustment(GIFTS, [2], "add = -20"),
                   adjustment(GIFTS, [3], "percent = 200"))
    assert amounts(plan, GIFTS)[:4] == [25, 30, 150, 50]


def test_a_dated_adjustment_beats_a_recurring_one_whichever_comes_first(tmp_path):
    dated = adjustment(GIFTS, [11], "set = 80", year=2026)
    first, second = plan_of(tmp_path, SET_300, dated, subfolder="a"), plan_of(tmp_path, dated, SET_300, subfolder="b")
    for plan in (first, second):
        assert amounts(plan, GIFTS, 2026)[10:] == [80, 300]
        assert amounts(plan, GIFTS, 2027)[10:] == [300, 300]
    assert budget.adjusted_months(first, 2026) == {GIFTS: {11, 12}}
    other_year = plan_of(tmp_path, adjustment(GIFTS, [6], "set = 1", year=2027), subfolder="c")
    assert budget.adjusted_months(other_year, 2026) == {}


def test_several_year_funded_adjustments_each_take_their_own_share_from_the_same_months(tmp_path):
    plan = plan_of(tmp_path, adjustment(GIFTS, [11], "set = 150", "year"), adjustment(GIFTS, [12], "set = 100", "year"))
    months = amounts(plan, GIFTS)
    assert months[10:] == [150, 100]  # a month an adjustment decides never pays for another
    assert months[:10] == pytest.approx([35.0] * 10)  # 100 / 10 and 50 / 10 less than 50
    assert sum(months) == pytest.approx(600)


def test_the_commuter_benefit_follows_the_line_it_covers_month_by_month(tmp_path):
    plan = plan_of(tmp_path, adjustment("CTA 30-day pass", [6], "set = 30"))
    assert amounts(plan, "Employer commuter benefit") == [-50.0] * 5 + [-30.0] + [-50.0] * 6  # cap 50, the pass 75
    lines = budget.line_items(plan, 2026).set_index("item")
    assert lines.loc["Employer commuter benefit", "annual"] == pytest.approx(-(11 * 50 + 30))
    assert lines.loc["Employer commuter benefit", "monthly"] == -50.0
    _, pay = budget.summary_by_class(plan, budget.line_items(plan, 2026))
    assert pay.set_index("label").loc["Employer commuter benefit (tax-free, on top of gross)", "annual"] == pytest.approx(580)


def test_the_usual_month_of_month_amounts_is_line_items_to_the_last_bit(tmp_path):
    for path in (budget.BUDGET_EXAMPLE, shaped(tmp_path)):
        plan = budget.load(path)
        frame = budget.month_amounts(plan, 2026)
        assert all(frame[month].tolist() == budget.line_items(plan)["monthly"].tolist() for month in MONTHS)


# ---------------------------------------------------------------- the figures of a year

def test_a_year_no_adjustment_touches_is_computed_exactly_as_today(tmp_path):
    plan = plan_of(tmp_path, adjustment(GIFTS, [11], "set = 80", year=2027))
    plain = plan_of(tmp_path, subfolder="plain")
    lines = budget.line_items(plan, 2026)
    assert lines.equals(budget.line_items(plain))
    for left, right in zip(budget.summary_by_class(plan, lines), budget.summary_by_class(plain, budget.line_items(plain))):
        assert left.equals(right)
    assert budget.summary_by_group(lines, 5_000).equals(budget.summary_by_group(budget.line_items(plain), 5_000))


def test_in_a_year_an_adjustment_touches_summaries_sum_their_lines_annuals(tmp_path):
    plan = plan_of(tmp_path, adjustment(GIFTS, [11], "set = 80", year=2027))
    lines = budget.line_items(plan, 2027)
    split, _ = budget.summary_by_class(plan, lines)
    assert split.set_index("label").loc["Discretionary", "annual"] == pytest.approx(2_400 + 630 + 1_800)
    groups = budget.summary_by_group(lines, 5_000).set_index("label")
    assert groups.loc["Lifestyle", "annual"] == pytest.approx(630 + 1_800) and groups.loc["Lifestyle", "monthly"] == 200
    assert groups.loc["Total", "annual"] == pytest.approx(60_000)


def test_the_surplus_and_total_allocated_stay_equal_to_gross_in_an_adjusted_year(tmp_path):
    plan = plan_of(tmp_path, SET_300, adjustment("Travel", [6], "add = 2_000", year=2027))
    for year in (2026, 2027):
        split, _ = budget.summary_by_class(plan, budget.line_items(plan, year))
        total = split.set_index("label").loc["Total allocated (equals gross)"]
        assert total["annual"] == pytest.approx(60_000) and split.iloc[0]["annual"] == 60_000


def test_the_year_picker_offers_this_year_next_year_and_any_year_an_adjustment_names(tmp_path):
    plan = plan_of(tmp_path, adjustment("Travel", [6], "add = 20", year=2029), SET_300)
    assert budget.budget_years(plan, 2026) == [2026, 2027, 2029]
    assert budget.budget_years(plan_of(tmp_path, subfolder="none"), 2026) == [2026, 2027]


def test_months_over_budget_are_found_across_the_years_with_the_pages_words(tmp_path):
    plan = plan_of(tmp_path, adjustment("Rent", list(range(1, 11)), "set = 9_000"))
    surplus = budget.surplus_monthly(plan, budget.line_items(plan))  # the usual month, still positive
    over = budget.over_budget_months(plan, [2026, 2027])
    assert len(over) == 20 and [(year, month) for year, month, _ in over[:2]] == [(2026, 1), (2026, 2)]
    assert over[0][2] == round(7_500 - surplus, 2)
    text = budget.over_budget_text(over)
    assert text.startswith(f"Over budget in Jan 2026 by ${over[0][2]:,.2f}, Feb 2026 by")
    assert "Jun 2026 by $" in text and "Jul 2026" not in text
    assert text.endswith(" and 14 more: the lines add up to more than gross pay in those months.")
    assert budget.over_budget_text([(2026, 11, 120.0), (2026, 12, 40.0)]) == (
        "Over budget in Nov 2026 by $120.00 and Dec 2026 by $40.00: the lines add up to more than gross pay in "
        "those months.")
    assert budget.over_budget_months(plan_of(tmp_path, subfolder="none"), [2026]) == []  # the usual month's check
    mild = plan_of(tmp_path, adjustment("Rent", [3], "add = 100"), subfolder="mild")
    assert budget.over_budget_months(mild, [2026]) == []  # the lines still leave a surplus


# ---------------------------------------------------------------- what load refuses

REFUSED = [
    (class_tables("Necessary", "Discretionary"), "the classes must include Surplus"),
    (class_tables("Necessary", "Necessary", "Surplus"), r"class 2 \(Necessary\): two classes are called Necessary"),
    (class_tables("", "Surplus"), r"class 1 \(no name\): each \[\[class\]\] needs a name"),
    (class_tables("Necessary", "Surplus").replace('name = "Necessary"', 'name = "Necessary"\nnickname = "x"'),
     "has only a name, not nickname"),
    (class_tables("Surplus"), r"line item 1 \(Federal income tax\): class must be one of Surplus"),
    (adjustment("Rent2", [1], "set = 1"), r"adjustment 1 \(Rent2\): item must name a line item"),
    (adjustment("Federal income tax", [1], "set = 1"), "is calculated"),
    (adjustment("Unallocated", [1], "set = 1"), "surplus line can't be adjusted"),
    (adjustment("Rent", [], "set = 1"), "months must be a list of one or more whole numbers from 1 to 12"),
    (adjustment("Rent", [13], "set = 1"), "months must be a list"),
    (adjustment("Rent", [3, 3], "set = 1"), "months must be a list"),
    (adjustment("Rent", [1], "set = 1", year=1999), "year must be a whole number from 2000 to 2100"),
    (adjustment("Rent", [1], "set = 1", year=2101), "year must be a whole number from 2000 to 2100"),
    (adjustment("Rent", [1], "set = 1\nadd = 2"), "exactly one of set, add and percent"),
    ('[[adjustment]]\nitem = "Rent"\nmonths = [1]\n', "exactly one of set, add and percent"),
    (adjustment("Rent", [1], "set = -1"), "set is the month's amount, zero or more"),
    (adjustment("Rent", [1], "percent = -101"), "percent can't take off more than 100"),
    (adjustment("Rent", [1], "set = 1", funding="monthly"), 'funding must be "surplus" or "year"'),
    (adjustment("Rent", [1], "set = 1\npaychecks = 3"), "paychecks isn't something an adjustment can say"),
    (adjustment("Rent", [1, 2], "set = 1") + "\n" + adjustment("Rent", [2, 5], "add = 1"),
     r"adjustment 2 \(Rent\): Feb every year is also changed by adjustment 1"),
    (adjustment("Rent", [1], "set = 1", year=2027) + "\n" + adjustment("Rent", [1], "add = 1", year=2027),
     r"adjustment 2 \(Rent\): Jan 2027 is also changed by adjustment 1"),
    (adjustment(GIFTS, MONTHS, "set = 100", "year"),
     re.escape("adjustment 1 (Gifts & donations): Jan–Dec every year: no month of 2026 is left to pay for it, so its "
               "year's total can't be kept; fund it from the surplus or leave a month out")),
    (adjustment(GIFTS, [*range(1, 7)], "set = 51", "year") + "\n" + adjustment(GIFTS, [*range(7, 13)], "set = 49", year=2027),
     "Jan–Jun every year: no month of 2027 is left to pay for it"),
]


def test_a_below_zero_month_is_named_once_for_an_every_year_adjustment(tmp_path):
    with pytest.raises(budget.BudgetError) as refused:
        plan_of(tmp_path, adjustment(GIFTS, [11], "add = -60"))
    assert "(Gifts & donations): Nov 2026 would be below $0" in str(refused.value)
    assert "every year" not in str(refused.value)


@pytest.mark.parametrize(("tables", "message"), REFUSED)
def test_every_refusal_names_its_table(tmp_path, tables, message):
    with pytest.raises(budget.BudgetError, match=message):
        plan_of(tmp_path, tables)


def test_two_lines_sharing_an_item_name_cannot_take_an_adjustment(tmp_path):
    lines = [*BASE_LINES[:-1], ("Housing", "Rent", "Necessary", "monthly = 5"), BASE_LINES[-1]]
    with pytest.raises(budget.BudgetError, match="Rent names two lines"):
        plan_of(tmp_path, adjustment("Rent", [1], "set = 1"), lines=lines)


def test_a_year_funded_adjustment_with_nothing_to_move_is_not_refused(tmp_path):
    assert amounts(plan_of(tmp_path, adjustment(GIFTS, MONTHS, "set = 50", "year")), GIFTS) == [50.0] * 12


def test_a_month_that_float_arithmetic_leaves_a_hair_under_zero_is_zero():
    # Eleven months at 12/11 of the usual month take exactly what the twelfth has, give or take a rounding.
    base = 0.1
    months, _ = budget.year_amounts(base, [(1, {"months": list(range(1, 12)), "set": base * 12 / 11, "funding": "year"})], 2026)
    assert months[11] == 0.0 or abs(months[11]) < 1e-9
    assert min(months) >= 0.0


@pytest.mark.parametrize(("change", "message"), [
    ('saving = "yes"', "saving must be true or false"),
    ("saving = true", "takes no saving"),
])
def test_saving_must_be_true_or_false_and_never_sits_on_a_surplus_line(tmp_path, change, message):
    lines = [*BASE_LINES[:-1], (*BASE_LINES[-1][:3], BASE_LINES[-1][3] + "\n" + change)]
    with pytest.raises(budget.BudgetError, match=message):
        plan_of(tmp_path, lines=lines)


# ---------------------------------------------------------------- the summaries

def test_class_rows_follow_the_files_classes_with_todays_labels_for_the_defaults(tmp_path):
    lines = [*reclassed(BASE_LINES, {"Discretionary": "Wants"})[:-1], ("Lifestyle", "Fun", "Wants", "monthly = 10"), BASE_LINES[-1]]
    plan = plan_of(tmp_path, class_tables("Wants", "Necessary", "Surplus"), lines=lines)
    split, _ = budget.summary_by_class(plan, budget.line_items(plan))
    assert split["label"].tolist() == ["Gross income", "Wants", "Necessary (taxes, savings, essentials)",
                                       "Surplus → taxable brokerage", "Total allocated (equals gross)"]
    assert split.set_index("label").loc["Wants", "monthly"] == 410
    default, _ = budget.summary_by_class(plan_of(tmp_path, subfolder="d"), budget.line_items(plan_of(tmp_path, subfolder="d")))
    assert default["label"].tolist()[1:4] == ["Necessary (taxes, savings, essentials)", "Discretionary",
                                              "Surplus → taxable brokerage"]


def test_the_surplus_is_the_surplus_lines_whatever_its_class_and_what_shares_it(tmp_path):
    lines = reclassed(BASE_LINES, {"Discretionary": "Surplusish"})
    plan = plan_of(tmp_path, class_tables("Necessary", "Surplusish", "Surplus"), lines=lines)
    frame = budget.line_items(plan)
    assert budget.surplus_monthly(plan, frame) == frame.set_index("item").loc["Unallocated", "monthly"]
    for number, classes in enumerate(({"Unallocated": "Discretionary"}, {"Roth IRA": "Surplus"})):
        lines = [(g, i, classes.get(i, c), a) for g, i, c, a in BASE_LINES]
        plan = plan_of(tmp_path, lines=lines, subfolder=f"moved{number}")
        assert budget.surplus_monthly(plan, budget.line_items(plan)) == pytest.approx(
            frame.set_index("item").loc["Unallocated", "monthly"])


def test_your_saving_follows_the_saving_key_and_its_label_changes_with_it(tmp_path):
    plain = plan_of(tmp_path, subfolder="plain")
    lines = budget.line_items(plain)
    surplus = budget.surplus_monthly(plain, lines)
    default_label = "Your saving (401(k), HSA, Roth IRA and surplus)"
    counted_label = "Your saving (lines counted as saving, and surplus)"
    saving = budget.summary_by_class(plain, lines)[1].set_index("label")
    assert saving.loc[default_label, "monthly"] == pytest.approx(10_000 / 12 + 250 + 500 + surplus)
    # Renaming Pre-tax savings writes saving = true on its lines, and the row doesn't move.
    renamed = [("Payroll savings" if g == "Pre-tax savings" else g, i, c, a + ("\nsaving = true" if g == "Pre-tax savings" else ""))
               for g, i, c, a in BASE_LINES]
    plan = plan_of(tmp_path, lines=renamed)
    after = budget.summary_by_class(plan, budget.line_items(plan))[1].set_index("label")
    assert counted_label in after.index and default_label not in after.index
    assert after.loc[counted_label, "monthly"] == pytest.approx(saving.loc[default_label, "monthly"])
    off = [(g, i, c, a + ("\nsaving = false" if i == "Roth IRA" else "")) for g, i, c, a in BASE_LINES]
    plan = plan_of(tmp_path, lines=off, subfolder="off")
    fewer = budget.summary_by_class(plan, budget.line_items(plan))[1].set_index("label")
    assert fewer.loc[counted_label, "monthly"] == pytest.approx(10_000 / 12 + 250 + budget.surplus_monthly(plan, budget.line_items(plan)))
    assert budget.counts_as_saving({"group": "Food"}) is False
    assert budget.counts_as_saving({"group": "Food", "saving": True}) and budget.counts_as_saving({"group": "After-tax savings"})


def test_a_years_saving_annual_is_the_sum_of_its_lines_annuals(tmp_path):
    plan = plan_of(tmp_path, adjustment("Travel", [6], "add = 2_000", year=2027))
    lines = budget.line_items(plan, 2027)
    pay = budget.summary_by_class(plan, lines)[1].set_index("label")
    expected = 10_000 + 3_000 + 6_000 + float(lines.set_index("item").loc["Unallocated", "annual"])
    assert pay.loc["Your saving (401(k), HSA, Roth IRA and surplus)", "annual"] == pytest.approx(expected)
    assert pay.loc["Total saving, with employer contributions", "annual"] == pytest.approx(expected + 2_800)


# ---------------------------------------------------------------- a calculated line removed

def test_a_calculated_amount_counts_only_while_a_line_takes_it(tmp_path):
    full = budget.tax_calculation(plan_of(tmp_path, subfolder="full"))
    calc = budget.tax_calculation(plan_of(tmp_path, lines=without("Social Security", "Medicare")))
    assert set(calc) == set(full)  # every key, always
    assert calc["social_security"] == 0 and calc["medicare"] == 0
    assert calc["total_taxes"] == pytest.approx(5_000 + 2_128.50)
    assert calc["take_home"] == pytest.approx(45_800 - 5_000 - 2_128.50) and calc["take_home"] > full["take_home"]


def test_without_a_401k_line_the_401k_counts_as_zero_in_wages_and_in_the_match(tmp_path):
    plan = plan_of(tmp_path, lines=without("401(k)"))
    calc = budget.tax_calculation(plan)
    assert calc["retirement_401k"] == 0 and calc["employer_match"] == 0
    assert calc["taxable_wages"] == 60_000 - 3_000 - 1_200
    assert ("income", "retirement_401k") in budget.unused_inputs(plan)


def test_without_an_hsa_line_payroll_and_employer_hsa_money_are_zero(tmp_path):
    plan = plan_of(tmp_path, lines=without("HSA"))
    calc = budget.tax_calculation(plan)
    assert calc["hsa_payroll"] == 0 and calc["employer_hsa"] == 0
    assert calc["taxable_wages"] == 60_000 - 10_000 - 1_200
    assert {("hsa", "limit"), ("hsa", "employer")} <= set(budget.unused_inputs(plan))


def test_without_a_premium_line_the_premium_is_zero_and_the_inputs_stay_required(tmp_path):
    plan = plan_of(tmp_path, lines=without("HDHP premium"))
    calc = budget.tax_calculation(plan)
    assert calc["hdhp_premium"] == 0 and calc["fica_wages"] == 60_000 - 3_000
    assert plan["income"]["hdhp_premium_monthly"] == 100  # still in the file
    assert budget.unused_inputs(plan_of(tmp_path, subfolder="all")) == []


def test_a_line_switched_to_typed_is_a_plain_line_the_tax_calculation_no_longer_sees(tmp_path):
    typed = [(g, i, c, "monthly = 400" if i == "Federal income tax" else a) for g, i, c, a in BASE_LINES]
    plan = plan_of(tmp_path, lines=typed)
    calc = budget.tax_calculation(plan)
    assert calc["federal_income_tax"] == 0 and calc["take_home"] == pytest.approx(45_800 - 3_459.60 - 809.10 - 2_128.50)
    assert budget.line_items(plan).set_index("item").loc["Federal income tax", "monthly"] == 400


# ---------------------------------------------------------------- Budget vs actual by month

def rows_database(tmp_path: Path) -> Path:
    path = tmp_path / "finance.db"
    rows = [("a", "amex", "2026-01-05", -100.0, "X", "shopping"), ("b", "amex", "2026-10-05", -60.0, "X", "shopping"),
            ("c", "amex", "2026-11-05", -310.0, "X", "shopping"), ("d", "amex", "2026-12-05", -20.0, "X", "shopping")]
    with closing(db.connect(path)) as connection, connection:
        connection.executemany("INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at)"
                               " VALUES (?, ?, ?, ?, ?, ?, ?, 'test')", [(*row, row[2][:7]) for row in rows])
    return path


def shopping(plan: dict, month: str, database: Path):
    return queries.budget_vs_actual(plan, month, database)[0].set_index("category").loc["shopping"]


def test_a_categorys_budget_is_its_lines_months_and_year_to_date_is_their_sum(tmp_path):
    plan, plain = plan_of(tmp_path, SET_300_YEAR), plan_of(tmp_path, subfolder="plain")
    database = rows_database(tmp_path)
    november = shopping(plan, "2026-11", database)
    assert november["budget"] == 300 and november["ytd_budget"] == 300  # ten months of 0 before it
    assert shopping(plan, "2026-12", database)[["budget", "ytd_budget"]].tolist() == [300, 600]
    october = shopping(plan, "2026-10", database)
    assert october["budget"] == 0 and october["ytd_budget"] == 0
    assert shopping(plain, "2026-11", database)[["budget", "ytd_budget"]].tolist() == [50, 550]  # 50 x 11, as today
    assert (queries.budget_vs_actual(plan, "2026-11", database)[0]["category"].tolist()
            == queries.budget_vs_actual(plain, "2026-11", database)[0]["category"].tolist())  # today's row order


def test_an_untouched_category_keeps_todays_arithmetic_beside_a_touched_one(tmp_path):
    plan, plain = plan_of(tmp_path, SET_300), plan_of(tmp_path, subfolder="plain")
    database = rows_database(tmp_path)
    changed = queries.budget_vs_actual(plan, "2026-12", database)[0].set_index("category")
    today = queries.budget_vs_actual(plain, "2026-12", database)[0].set_index("category")
    assert changed.loc["housing", ["budget", "ytd_budget"]].tolist() == today.loc["housing", ["budget", "ytd_budget"]].tolist()
    assert changed.loc["shopping", "ytd_budget"] == 50 * 10 + 300 * 2


def test_budget_for_months_says_which_categories_an_adjustment_touches(tmp_path):
    plan = plan_of(tmp_path, SET_300)
    span = budget.budget_for_months(plan, 2026, 9, 10).set_index("category")
    assert not span["touched"].any() and span.loc["shopping", "budget"] == 100
    span = budget.budget_for_months(plan, 2026, 10, 12).set_index("category")
    assert span.loc["shopping", "touched"] and span.loc["shopping", "budget"] == 650 and not span.loc["housing", "touched"]
    assert budget.budget_by_category(plan).set_index("category").loc["shopping", "monthly"] == 50  # the usual month


def test_a_subcategory_row_follows_its_lines_months_too(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SUBCATEGORIES", {"shopping": ["gifts"]})
    lines = [(g, i, c, a + ('\ncategory = "shopping/gifts"' if i == GIFTS else "")) for g, i, c, a in BASE_LINES]
    plan = plan_of(tmp_path, SET_300, lines=lines)
    frame = queries.budget_vs_actual(plan, "2026-12", rows_database(tmp_path))[0].set_index("category")
    assert frame.loc["shopping/gifts", ["budget", "ytd_budget"]].tolist() == [300, 1_100]
    assert frame.loc["shopping", "ytd_budget"] == 1_100


# ---------------------------------------------------------------- the interview, the file it writes

def test_dumps_keeps_classes_saving_and_adjustments_and_loads_back_the_same(tmp_path):
    lines = [(g, i, "Wants" if i == "Travel" else c, a + ("\nsaving = true" if i == "Rent" else "")) for g, i, c, a in BASE_LINES]
    path = shaped(tmp_path, SET_300_YEAR, adjustment("Travel", [6], "add = 2_000", year=2027, note="Trip"),
                  class_tables("Necessary", "Discretionary", "Wants", "Surplus"), lines=lines)
    plan = budget.load(path)
    budget.save(plan, tmp_path / "again.toml")
    written = (tmp_path / "again.toml").read_text(encoding="utf-8")
    assert budget.load(tmp_path / "again.toml") == plan
    assert written.index("[[class]]") < written.index("[[line]]") < written.index("[[adjustment]]")
    assert "year = 2027\n" in written and "saving = true\n" in written
    assert budget.interview(plan, lambda question: "", say=lambda *_: None) == plan  # Enter everywhere drops nothing


def test_the_interviews_new_line_asks_for_one_of_the_files_classes(tmp_path):
    lines = reclassed(BASE_LINES, {"Necessary": "Needs", "Discretionary": "Wants"})
    plan = plan_of(tmp_path, class_tables("Needs", "Wants", "Surplus"), lines=lines)
    answers = {"New line item name": ["Pet care", ""], "  Group": ["Home"], "  Class": ["wants"], "  Monthly": ["30"]}
    asked: list[str] = []

    def prompt(question: str) -> str:
        asked.append(question)
        for start, queue in answers.items():
            if question.startswith(start) and queue:
                return queue.pop(0)
        return ""

    result = budget.interview(plan, prompt, say=lambda *_: None)
    assert any("Class (Needs, Wants, Surplus) [Needs]" in question for question in asked)
    assert not any("Necessary or Discretionary" in question for question in asked)
    assert {line["item"]: line["class"] for line in result["line"]}["Pet care"] == "Wants"
    assert budget.ask_class(budget.CLASSES, prompt=lambda _: "d") == "Discretionary"  # the default classes keep today's words
    assert budget.ask_class(budget.CLASSES, prompt=lambda _: "") == "Necessary"
    said: list[str] = []
    replies = iter(["bogus", "Wants"])
    assert budget.ask_class(["Needs", "Wants", "Surplus"], prompt=lambda _: next(replies), say=said.append) == "Wants"
    assert said == ["  That isn't one of the classes listed."]
    assert budget.ask_class(["Needs", "Wants", "Surplus"], prompt=lambda _: "") == "Needs"


# ---------------------------------------------------------------- the public copy and the verdict

def test_the_export_check_reads_each_adjustments_set_and_add(tmp_path, monkeypatch):
    path = tmp_path / "budget.toml"
    path.write_text("[income]\nsalary = 90\n\n" + adjustment(GIFTS, [11], "set = 2_345") + "\n"
                    + adjustment("Travel", [6], "add = 1_999.5", year=2027) + "\n" + adjustment("Rent", [1], "percent = 1_500")
                    + "\n" + adjustment("Rent", [2], "add = 800"), encoding="utf-8")
    monkeypatch.setattr(export_public, "PHONE", tmp_path / "phone.json")
    monkeypatch.setattr(export_public, "SAMPLE_ACCOUNTS", tmp_path / "none.toml")
    found = export_public.scan({"t.py": "x = 2_345\ny = 1,999.50\nz = 1_500\nw = 800\n"}, export_public.personal_terms())
    assert found == ["t.py:1: an amount in your budget", "t.py:2: an amount in your budget"]  # not a percent, not under $1,000
    assert export_public.scan({"t.py": "x = 2_345\n"}, []) == []  # nothing to find without a budget
    path.unlink()
    assert export_public.scan({"t.py": "x = 2_345\n"}, export_public.personal_terms()) == []


def test_no_adjustment_changes_the_verdict(tmp_path):
    database = rows_database(tmp_path)
    def shown(verdict: dict) -> dict:
        return {key: value.to_dict() if hasattr(value, "to_dict") else value for key, value in verdict.items()}

    before = shown(queries.verdict("2026-11", database))
    config.BUDGET_PATH.write_text(shaped(tmp_path, SET_300_YEAR).read_text(encoding="utf-8"), encoding="utf-8")
    assert shown(queries.verdict("2026-11", database)) == before


def test_months_are_described_as_runs():
    assert budget.describe_months([1, 3, 4, 5]) == "Jan, Mar–May" and budget.describe_months([3]) == "Mar"


# Review fixes: duplicate names, negative monthly, stand-alone comments, CRLF, tax inputs.
def test_two_typed_lines_sharing_a_name_keep_their_own_month_amounts(tmp_path):
    twin = [*BASE_LINES, ("Lifestyle", GIFTS, "Discretionary", "monthly = 500")]
    # An adjustment on another line makes month_amounts work; the twins' amounts must stay 50 and 500.
    plan = plan_of(tmp_path, adjustment("Rent", [12], "set = 1900"), lines=twin)
    frame = budget.month_amounts(plan, 2026)
    positions = [i for i, line in enumerate(plan["line"]) if line["item"] == GIFTS]
    assert frame.iloc[positions[0]].tolist() == [50.0] * 12
    assert frame.iloc[positions[1]].tolist() == [500.0] * 12


def test_a_negative_usual_month_with_an_adjustment_is_refused_as_a_budget_error(tmp_path):
    credit = [*without(GIFTS), ("Lifestyle", GIFTS, "Discretionary", "monthly = -10")]
    with pytest.raises(budget.BudgetError, match="below [$]0"):
        plan_of(tmp_path, adjustment(GIFTS, [11], "set = 0"), lines=credit)


def test_a_crlf_file_stays_crlf_when_a_table_is_added():
    text = "[income]\r\nsalary = 1\r\n"
    out = budget.with_adjustments(text, [(None, {"item": "A", "months": [1], "set": 1})])
    assert "\n" not in out.replace("\r\n", "") and "[[adjustment]]" in out


@pytest.mark.parametrize("text", ["[tax]\nrate = 1  # kept\n\n[income]\nsalary = 1\n", "[tax]\nrate = 1"])
def test_a_crlf_file_stays_crlf_when_inputs_or_lines_are_written(text):
    line = {"group": "G", "item": "A", "class": "Necessary", "monthly": 5}
    for write in (lambda text: budget.with_inputs(text, {"tax": {"new": 2, "federal_brackets": [[0, 0.1], [9, 0.2]]},
                                                         "other": {"x": 1}}),
                  lambda text: budget.with_lines(text, [(None, line)]),
                  lambda text: budget.with_lines(text, [])):
        assert write(text.replace("\n", "\r\n") + "\r\n# end") == write(text + "\n# end").replace("\n", "\r\n")


HEAD = "[[adjustment]]\n"


@pytest.mark.parametrize("before, values, after", [
    # the first key, and a comment under the header that belongs to the key below it
    (HEAD + "# m\nmonths = [6]\nadd = 5\n", {"item": "A", "months": [6], "add": 5},
     HEAD + 'item = "A"\n# m\nmonths = [6]\nadd = 5\n'),
    # blank lines stay above the new key; a comment cut off by one is not the key's
    (HEAD + 'item = "A"\n# far\n\n# near\nadd = 5\n', {"item": "A", "months": [6], "add": 5},
     HEAD + 'item = "A"\n# far\n\nmonths = [6]\n# near\nadd = 5\n'),
    # after a list over several lines, and before a text whose lines look like keys and comments
    (HEAD + 'item = "A"\nmonths = [\n  1, # jan\n  2,\n]\nnote = """x\n# y\nadd = 1\n"""\n',
     {"item": "A", "months": [1, 2], "add": 5, "note": "x\n# y\nadd = 1\n"},
     HEAD + 'item = "A"\nmonths = [\n  1, # jan\n  2,\n]\nadd = 5\nnote = """x\n# y\nadd = 1\n"""\n'),
    # unknown keys and a sub-table, whose own keys are not the table's
    (HEAD + 'item="A" # i\nown.x = 1\nadd = 5\n\n[adjustment.extra]\nmonths = 1\n', {"item": "A", "months": [6], "add": 5},
     HEAD + 'item="A" # i\nown.x = 1\nmonths = [6]\nadd = 5\n\n[adjustment.extra]\nmonths = 1\n'),
    # two new keys, one removed and a later one changed, in one save
    (HEAD + 'item = "A"\nmonths = [1]\n# why\nset = 5\nnote = "n"  # kept\n',
     {"item": "A", "months": [1], "year": 2027, "add": 6, "note": "z"},
     HEAD + 'item = "A"\nmonths = [1]\nyear = 2027\n# why\nadd = 6\nnote = "z"  # kept\n'),
    # no line end after the last key
    (HEAD + 'item = "A"\nadd = 5', {"item": "A", "months": [6], "add": 5}, HEAD + 'item = "A"\nmonths = [6]\nadd = 5'),
])
def test_a_new_key_changes_nothing_else_in_its_table(before, values, after):
    assert budget.edit_table(before, "adjustment", budget.ADJUSTMENT_KEYS, values) == after
    if after.endswith("\n"):
        # a text over several lines reads back with the file's own line ends
        values = {key: value.replace("\n", "\r\n") if isinstance(value, str) else value for key, value in values.items()}
        crlf = budget.with_adjustments(before.replace("\n", "\r\n"), [(0, values)])
        assert crlf == after.replace("\n", "\r\n")


def test_removing_the_last_adjustment_above_a_trailing_comment_leaves_one_blank_line():
    text = "[income]\nsalary = 1\n\n# Holiday bump\n[[adjustment]]\nitem = \"A\"\nmonths = [1]\nset = 1\n\n# end note\n"
    out = budget.with_adjustments(text, [])
    assert "\n\n\n" not in out and "# end note" in out


def test_tax_parameters_are_marked_unused_while_no_line_takes_that_tax(tmp_path):
    plan = plan_of(tmp_path, lines=[line for line in BASE_LINES if line[1] != "Federal income tax"])
    assert {("tax", "federal_standard_deduction"), ("tax", "federal_brackets")} <= set(budget.unused_inputs(plan))
    assert ("tax", "medicare_rate") not in budget.unused_inputs(plan)


# The final check's fixes.
def test_the_commuter_benefit_reads_the_last_typed_line_with_the_name_it_covers_as_it_always_has(tmp_path):
    twin = [*BASE_LINES[:-1], ("Transportation", "CTA 30-day pass", "Necessary", "monthly = 20"), BASE_LINES[-1]]
    plan = plan_of(tmp_path, lines=twin)
    benefit = [line["item"] for line in plan["line"]].index("Employer commuter benefit")
    assert budget.line_items(plan)["monthly"].iloc[benefit] == -20.0  # the later pass, under the $50 cap
    assert budget.month_amounts(plan, 2026).iloc[benefit].tolist() == [-20.0] * 12


def surplus_roth(tmp_path: Path, *tables: str, subfolder: str):
    """The base lines with Roth IRA (in a savings group) put in the Surplus class."""
    lines = [(g, i, "Surplus" if i == "Roth IRA" else c, a) for g, i, c, a in BASE_LINES]
    return plan_of(tmp_path, *tables, lines=lines, subfolder=subfolder)


def test_a_surplus_line_in_a_savings_group_counts_once_in_your_saving(tmp_path):
    label = "Your saving (401(k), HSA, Roth IRA and surplus)"
    plain = surplus_roth(tmp_path, subfolder="plain")
    frame = budget.line_items(plain)
    items = frame.set_index("item")
    pay = budget.summary_by_class(plain, frame)[1].set_index("label")
    assert items.loc["Roth IRA", "monthly"] > 0
    expected = 10_000 / 12 + 250 + budget.surplus_monthly(plain, frame) + items.loc["Roth IRA", "monthly"]  # once
    assert pay.loc[label, "monthly"] == pytest.approx(expected)
    assert pay.loc[label, "annual"] == pytest.approx(expected * 12)


def test_a_surplus_line_in_a_savings_group_counts_once_in_a_year_with_adjustments(tmp_path):
    label = "Your saving (401(k), HSA, Roth IRA and surplus)"
    plan = surplus_roth(tmp_path, adjustment("Travel", [6], "add = 2_000", year=2027), subfolder="adjusted")
    frame = budget.line_items(plan, 2027)
    assert frame.attrs["year_touched"] is True
    items = frame.set_index("item")
    pay = budget.summary_by_class(plan, frame)[1].set_index("label")
    expected_annual = 10_000 + 3_000 + float(items.loc["Unallocated", "annual"]) + float(items.loc["Roth IRA", "annual"])
    assert pay.loc[label, "annual"] == pytest.approx(expected_annual)
    expected_monthly = 10_000 / 12 + 250 + budget.surplus_monthly(plan, frame) + items.loc["Roth IRA", "monthly"]
    assert pay.loc[label, "monthly"] == pytest.approx(expected_monthly)
