"""The monthly budget: read budget.toml and work out every line, the way a budget spreadsheet
does. See docs/spec.md, Budget.

    uv run budget.py              # check budget.toml and print the summary by class
    uv run budget.py --interview  # answer questions in the terminal; writes budget.toml

The page edits the same file (the Edit switches on the Budget and Assumptions & taxes tabs), through
with_inputs, with_lines, with_adjustments and with_classes, which keep its comments and layout, and
the interview does too where the layout allows it (interview_text). A
line's amount can change in some months ([[adjustment]], see month_amounts), and the classes and
the lines that count as saving are the file's own ([[class]], `saving`).

Every dollar of gross pay is assigned to a line. Most lines are typed amounts; taxes, payroll
savings, the HDHP premium and the commuter benefit are calculated from the inputs, and the surplus
line takes whatever is left, which goes to the taxable brokerage. Amounts are positive costs,
except the commuter benefit, which offsets the transit pass it covers.

budget.toml holds real figures, so it lives in the data folder, outside git. The repo ships
budget.example.toml with made-up amounts. On real data, run this in your own terminal.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
import tomllib
from functools import partial
from pathlib import Path

import pandas as pd
import tomlkit

import config

BUDGET_EXAMPLE = Path(__file__).resolve().parent / "budget.example.toml"
CLASSES = ["Necessary", "Discretionary", "Surplus"]  # the default classes, when budget.toml has no [[class]]
# Groups whose lines count as saving unless a line says otherwise (its `saving` key).
SAVING_GROUPS = ["Pre-tax savings", "After-tax savings"]
# What an [[adjustment]] may say; anything else is refused, so a later condition can't be misread.
ADJUSTMENT_KEYS = ["item", "months", "year", "set", "add", "percent", "funding", "note"]
CLASS_KEYS = ["name"]
FUNDINGS = ["surplus", "year"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December"]
MONTH_ABBR = [name[:3] for name in MONTH_NAMES]
MONTHS = range(1, 13)
# Year used to check a recurring adjustment: any year no dated adjustment on its line names.
REFERENCE_YEAR = 2026
MIXED_TABLES = ("budget.toml mixes its [[line]], [[adjustment]] and [[class]] tables. Put each kind together, "
                "lines first, and save again.")
TABLES_SPLIT = ("budget.toml has another section between its [[line]] tables. Put the [[line]] tables together, "
                "and save again.")
UNUSUAL_LAYOUT = ("budget.toml writes a table in a way the page can't edit safely (an indented or quoted header, say, "
                  "or a line that looks like a header inside a multi-line string), so nothing was saved. Start each "
                  "[[line]], [[adjustment]] and [[class]] header at the beginning of its own line, without quotes, "
                  "and save again.")
# Lines whose amount is calculated: their `from` names one of these.
CALCULATED = [
    "federal_income_tax", "social_security", "medicare", "illinois_income_tax",
    "retirement_401k", "hsa", "roth_ira", "hdhp_premium", "commuter_benefit", "surplus",
]
# The spending category each budget line is compared with on the Budget vs actual tab, by line item
# name. A line's own `category` overrides this ("" leaves the line out of the comparison). Lines with
# neither, like taxes and payroll savings, aren't spending and aren't compared.
DEFAULT_CATEGORIES = {
    "Out-of-pocket medical / pharmacy": "health",
    "Rent": "housing",
    "Renter's insurance": "housing",
    "Electric": "utilities",
    "Gas / heat": "utilities",
    "Internet": "utilities",
    "Phone": "utilities",
    "Groceries": "groceries",
    "Dining out, takeout & coffee": "dining",
    "CTA 30-day pass": "transit",
    "Rideshare / Divvy (non-commute)": "transit",
    "Employer commuter benefit": "transit",  # nets the pass down to what you pay
    "Household & personal care": "shopping",
    "Clothing": "shopping",
    "Gym / fitness": "health",
    "Entertainment & social": "going out",
    "Subscriptions & streaming": "subscriptions",
    "Hobbies": "hobbies",
    "Gifts & donations": "shopping",
    "Travel": "travel",
    "Miscellaneous buffer": "uncategorized",
}
INPUTS = {
    "income": ["salary", "retirement_401k", "roth_ira", "hdhp_premium_monthly", "commuter_benefit_cap_monthly"],
    "hsa": ["limit", "employer"],
    "employer_match": ["rate", "cap_share_of_salary"],
    "tax": ["federal_standard_deduction", "social_security_rate", "social_security_wage_base", "medicare_rate",
            "illinois_rate", "illinois_exemption", "federal_brackets"],
}


class BudgetError(Exception):
    """budget.toml is missing something or has a line that can't be used. The message says what."""


def budget_path() -> Path:
    """The live budget file in the data folder (it may not exist yet)."""
    return config.BUDGET_PATH


def load(path: Path) -> dict:
    """Read and check a budget file. Raises BudgetError naming the first problem."""
    budget = config.load_toml(path, BudgetError)
    check_shapes(budget, path.name)
    for section, keys in INPUTS.items():
        for key in keys:
            if key not in budget.get(section, {}):
                raise BudgetError(f"{path.name}: [{section}] needs {key}")
    for section, key, *_ in QUESTIONS:
        value = budget[section][key]
        if not is_number(value) or value < 0:
            raise BudgetError(f"{path.name}: [{section}] {key} must be a number, zero or more")
        if (section, key) in FRACTIONS and value > 1:
            raise BudgetError(f"{path.name}: [{section}] {key} is a fraction, like 0.062 for 6.2%")
    if budget["hsa"]["employer"] > budget["hsa"]["limit"]:
        raise BudgetError(f"{path.name}: [hsa] employer can't be more than the limit, which covers both")
    brackets = budget["tax"]["federal_brackets"]
    if (not isinstance(brackets, list) or not brackets
            or any(not isinstance(bracket, list) or len(bracket) != 2 or not all(map(is_number, bracket)) for bracket in brackets)
            or brackets[0][0] != 0):
        raise BudgetError(f"{path.name}: federal_brackets is a list of [over, rate] pairs starting at [0, rate]")
    if any(later[0] <= earlier[0] for earlier, later in zip(brackets, brackets[1:])):
        raise BudgetError(f"{path.name}: federal_brackets go from the lowest up, each over a larger amount than the last")
    if any(not 0 <= rate <= 1 for _, rate in brackets):
        raise BudgetError(f"{path.name}: each federal bracket's rate is a fraction, like 0.22 for 22%")
    names = check_classes(budget, path.name)
    lines = budget.get("line", [])
    items = [line.get("item", "") for line in lines]
    for number, line in enumerate(lines, start=1):
        where = f"{path.name}, line item {number} ({line.get('item') or 'no name'})"
        if not line.get("group") or not line.get("item"):
            raise BudgetError(f"{where}: each [[line]] needs a group and an item")
        for key in ("group", "item", "note"):
            if not isinstance(line.get(key, ""), str):
                raise BudgetError(f"{where}: {key} must be text, in quotes")
        if line.get("class") not in names:
            raise BudgetError(f"{where}: class must be one of {', '.join(names)}")
        if "saving" in line and not isinstance(line["saving"], bool):
            raise BudgetError(f"{where}: saving must be true or false")
        if "saving" in line and line["class"] == "Surplus":
            raise BudgetError(f"{where}: a line of the Surplus class takes no saving: it counts in your saving "
                              "through its class")
        if ("monthly" in line) == ("from" in line):
            raise BudgetError(f"{where}: give either monthly (a typed amount) or from (a calculated one), not both")
        if "monthly" in line and not is_number(line["monthly"]):
            raise BudgetError(f"{where}: monthly must be a number")
        if "from" in line and line["from"] not in CALCULATED:
            raise BudgetError(f"{where}: from must be one of {', '.join(CALCULATED)}")
        if line.get("from") == "commuter_benefit" and line.get("covers") not in items:
            raise BudgetError(f"{where}: covers must name the line item the benefit pays for")
        if line.get("category") not in (None, "", *config.spending_names()):
            raise BudgetError(f"{where}: category must be one of {', '.join(config.spending_names())}, or \"\"")
    taken: dict[str, str] = {}
    for line in lines:
        source = line.get("from")
        # two commuter benefits can each cover a line of their own, and the surplus has its own message below
        if source in taken and source not in ("surplus", "commuter_benefit"):
            raise BudgetError(f"{path.name}: {taken[source]} and {line['item']} both take {source}: a calculated source "
                              "can be taken by one line only")
        if source:
            taken[source] = line["item"]
    if [line.get("from") for line in lines].count("surplus") != 1:
        raise BudgetError(f"{path.name}: exactly one line must take the surplus (from = \"surplus\")")
    check_adjustments(budget, path.name)
    return budget


def check_shapes(budget: dict, name: str) -> None:
    """Check that each input section is one table and each kind of line a list of tables, before
    anything reads them; raises BudgetError saying how to write the header."""
    for section in INPUTS:
        if not isinstance(budget.get(section, {}), dict):
            raise BudgetError(f"{name}: write {section} as one [{section}] table, "
                              "with its values on the lines under that header")
    for kind in ("line", "adjustment", "class"):
        config.table_list(budget, kind, name, BudgetError)


def is_number(value) -> bool:
    """Whether a value read from TOML is a number (TOML's true, false, nan and inf aren't)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < math.inf


def class_names(budget: dict) -> list[str]:
    """The file's classes in order: its [[class]] tables, or Necessary, Discretionary and Surplus."""
    return [table["name"] for table in budget["class"]] if budget.get("class") else list(CLASSES)


def check_classes(budget: dict, name: str) -> list[str]:
    """Check the [[class]] tables; returns the class names. Raises BudgetError naming the table."""
    tables = budget.get("class", [])
    seen: list[str] = []
    for number, table in enumerate(tables, start=1):
        where = f"{name}, class {number} ({table.get('name') or 'no name'})"
        extra = [key for key in table if key not in CLASS_KEYS]
        if extra:
            raise BudgetError(f"{where}: a [[class]] has only a name, not {', '.join(extra)}")
        if not isinstance(table.get("name"), str) or not table["name"].strip():
            raise BudgetError(f"{where}: each [[class]] needs a name")
        if table["name"] in seen:
            raise BudgetError(f"{where}: two classes are called {table['name']}")
        seen.append(table["name"])
    if tables and "Surplus" not in seen:
        raise BudgetError(f"{name}: the classes must include Surplus, which the summary's surplus row reads")
    return class_names(budget)


def is_whole(value) -> bool:
    """Whether a value read from TOML is a whole number (TOML's true and false aren't)."""
    return isinstance(value, int) and not isinstance(value, bool)


def describe_months(months: list[int]) -> str:
    """Months as the messages and the page say them: "Mar", "Nov–Dec", "Jan, Mar–May"."""
    runs: list[list[int]] = []
    for month in sorted(months):
        if runs and month == runs[-1][-1] + 1:
            runs[-1].append(month)
        else:
            runs.append([month])
    return ", ".join(MONTH_ABBR[run[0] - 1] if len(run) == 1 else f"{MONTH_ABBR[run[0] - 1]}–{MONTH_ABBR[run[-1] - 1]}"
                     for run in runs)


def describe_adjustment(adjustment: dict) -> str:
    """"Nov–Dec every year" or "Jun 2027": when an adjustment applies."""
    when = str(adjustment["year"]) if "year" in adjustment else "every year"
    return f"{describe_months(adjustment['months'])} {when}"


def adjustments_of(budget: dict) -> list[dict]:
    """The file's [[adjustment]] tables, in file order."""
    return budget.get("adjustment", [])


def adjustments_by_item(budget: dict) -> dict[str, list[tuple[int, dict]]]:
    """Each line item's adjustments as (number, adjustment), the number being its place in the file from 1."""
    found: dict[str, list[tuple[int, dict]]] = {}
    for number, adjustment in enumerate(adjustments_of(budget), start=1):
        found.setdefault(adjustment["item"], []).append((number, adjustment))
    return found


class NoRoom(Exception):
    """A year-funded adjustment can't be paid for in some year; carries the adjustment's number."""

    def __init__(self, number: int, text: str, names_month: bool = False):
        super().__init__(text)
        self.number = number
        self.text = text
        self.names_month = names_month  # the text says which month and year, so the adjustment's own "when" would repeat it


def matches(adjustment: dict, year: int, month: int) -> bool:
    """Whether an adjustment applies in this month of this year."""
    return month in adjustment["months"] and adjustment.get("year", year) == year


def adjusted_value(adjustment: dict, base: float) -> float:
    """What an adjustment makes the line's amount in a month it decides, given the usual month."""
    if "set" in adjustment:
        return float(adjustment["set"])
    if "add" in adjustment:
        return base + adjustment["add"]
    return base * (1 + adjustment["percent"] / 100)


def deciding(adjustments: list[tuple[int, dict]], year: int) -> dict[int, tuple[int, dict]]:
    """Which adjustment decides each month of a year: a dated one beats a recurring one. (The file
    never has two of a kind for one month, so the file's order decides nothing.)"""
    decided: dict[int, tuple[int, dict]] = {}
    for dated in (False, True):
        for number, adjustment in adjustments:
            if ("year" in adjustment) == dated:
                for month in range(1, 13):
                    if matches(adjustment, year, month):
                        decided[month] = (number, adjustment)
    return decided


def year_amounts(base: float, adjustments: list[tuple[int, dict]], year: int) -> tuple[list[float], dict[int, int]]:
    """A typed line's twelve amounts in one year, and which adjustment (its number) decides each month
    that one does. Works the spec's month rules; raises NoRoom when a year-funded adjustment can't be
    paid for, or a month would go below $0."""
    decided = deciding(adjustments, year)
    amounts = [base] * 12
    for month, (_, adjustment) in decided.items():
        amounts[month - 1] = adjusted_value(adjustment, base)
    untouched = [month for month in range(1, 13) if month not in decided]
    paying = []
    for number, adjustment in adjustments:
        if adjustment.get("funding") != "year":
            continue
        months = [month for month, (decider, _) in decided.items() if decider == number]
        owed = math.fsum(amounts[month - 1] - base for month in months)
        if not months or abs(owed) < 1e-9:
            continue
        if not untouched:
            raise NoRoom(number, f"no month of {year} is left to pay for it, so its year's total can't be kept; "
                                 "fund it from the surplus or leave a month out")
        paying.append(number)
        for month in untouched:
            amounts[month - 1] -= owed / len(untouched)
    for month in range(1, 13):
        if round(amounts[month - 1], 2) < 0:
            if month in decided:
                raise NoRoom(decided[month][0], f"{MONTH_ABBR[month - 1]} {year} would be below $0", names_month=True)
            if not adjustments:
                continue  # nothing to blame; the usual month is checked where the file loads
            if not paying:  # the usual month is already below $0 (a negative monthly), and nothing decides it
                raise NoRoom(adjustments[0][0], f"the usual month is below $0 ({MONTH_ABBR[month - 1]} {year})")
            raise NoRoom(paying[0], f"keeping the year's total takes {MONTH_ABBR[month - 1]} below $0 in {year}")
        if amounts[month - 1] < 0:
            amounts[month - 1] = 0.0  # float arithmetic left a hair under zero
    return amounts, {month: number for month, (number, _) in decided.items()}


def check_adjustments(budget: dict, name: str) -> None:
    """Check the [[adjustment]] tables; raises BudgetError naming the table."""
    lines = budget.get("line", [])
    by_item: dict[str, list[dict]] = {}
    for line in lines:
        by_item.setdefault(line["item"], []).append(line)
    tables = adjustments_of(budget)
    for number, table in enumerate(tables, start=1):
        where = f"{name}, adjustment {number} ({table.get('item') or 'no name'})"
        item = table.get("item")
        for key in table:
            if key not in ADJUSTMENT_KEYS:
                raise BudgetError(f"{where}: {key} isn't something an adjustment can say; it may use "
                                  f"{', '.join(ADJUSTMENT_KEYS)}")
        if not isinstance(item, str) or item not in by_item:
            raise BudgetError(f"{where}: item must name a line item")
        if len(by_item[item]) > 1:
            raise BudgetError(f"{where}: {item} names two lines, so it can't say which one to change")
        line = by_item[item][0]
        if line.get("from") == "surplus":
            raise BudgetError(f"{where}: the surplus line can't be adjusted: it is gross pay less every other line")
        if "from" in line:
            raise BudgetError(f"{where}: {item} is calculated, and only a typed line (one with monthly) takes adjustments")
        months = table.get("months")
        if (not isinstance(months, list) or not months or not all(is_whole(month) and 1 <= month <= 12 for month in months)
                or len(set(months)) != len(months)):
            raise BudgetError(f"{where}: months must be a list of one or more whole numbers from 1 to 12, each once")
        if "year" in table and not (is_whole(table["year"]) and 2000 <= table["year"] <= 2100):
            raise BudgetError(f"{where}: year must be a whole number from 2000 to 2100")
        changes = [key for key in ("set", "add", "percent") if key in table]
        if len(changes) != 1:
            raise BudgetError(f"{where}: give exactly one of set, add and percent")
        if not is_number(table[changes[0]]):
            raise BudgetError(f"{where}: {changes[0]} must be a number")
        if changes[0] == "set" and table["set"] < 0:
            raise BudgetError(f"{where}: set is the month's amount, zero or more")
        if changes[0] == "percent" and table["percent"] < -100:
            raise BudgetError(f"{where}: percent can't take off more than 100")
        if table.get("funding", "surplus") not in FUNDINGS:
            raise BudgetError(f"{where}: funding must be \"surplus\" or \"year\"")
        if "note" in table and not isinstance(table["note"], str):
            raise BudgetError(f"{where}: note must be text")
    for number, table in enumerate(tables, start=1):
        for earlier_number, earlier in enumerate(tables[:number - 1], start=1):
            if earlier["item"] != table["item"] or ("year" in earlier) != ("year" in table):
                continue
            if earlier.get("year") != table.get("year"):
                continue
            both = sorted(set(earlier["months"]) & set(table["months"]))
            if both:
                when = f"{MONTH_ABBR[both[0] - 1]} {table['year']}" if "year" in table else f"{MONTH_ABBR[both[0] - 1]} every year"
                raise BudgetError(f"{name}, adjustment {number} ({table['item']}): {when} is also changed by "
                                  f"adjustment {earlier_number}; one line's month takes one adjustment")
    for item, adjustments in adjustments_by_item(budget).items():
        base = float(by_item[item][0]["monthly"])
        dated = sorted({adjustment["year"] for _, adjustment in adjustments if "year" in adjustment})
        year = REFERENCE_YEAR
        while year in dated:
            year += 1
        for check in [*dated, year]:
            try:
                year_amounts(base, adjustments, check)
            except NoRoom as error:
                table = tables[error.number - 1]
                when = "" if error.names_month else f"{describe_adjustment(table)}: "
                raise BudgetError(f"{name}, adjustment {error.number} ({item}): {when}{error.text}") from None


def line_category(line: dict) -> str | None:
    """The spending category a budget line is compared with, or None when it isn't compared."""
    if "category" in line:
        return line["category"] or None
    return DEFAULT_CATEGORIES.get(line["item"])


def federal_income_tax(taxable: float, brackets: list[list[float]]) -> float:
    """Progressive federal tax: each bracket's rate applies to the income above its threshold."""
    tax, previous_rate = 0.0, 0.0
    for over, rate in brackets:
        if taxable > over:
            tax += (taxable - over) * (rate - previous_rate)
        previous_rate = rate
    return tax


def sources_taken(budget: dict) -> set[str]:
    """The calculated sources some line takes (its `from`)."""
    return {line["from"] for line in budget.get("line", []) if "from" in line}


TAX_INPUTS = {
    "federal_income_tax": ("federal_standard_deduction", "federal_brackets"),
    "social_security": ("social_security_rate", "social_security_wage_base"),
    "medicare": ("medicare_rate",),
    "illinois_income_tax": ("illinois_rate", "illinois_exemption"),
}


def unused_inputs(budget: dict) -> list[tuple[str, str]]:
    """The inputs no line uses, as (section, key): the Assumptions & taxes tab marks them. An input
    stays in the file and stays required; adding a line that takes it back brings its amount back."""
    taken = sources_taken(budget)
    unused = []
    if "retirement_401k" not in taken:
        unused.append(("income", "retirement_401k"))
    if "roth_ira" not in taken:
        unused.append(("income", "roth_ira"))
    if "hdhp_premium" not in taken:
        unused.append(("income", "hdhp_premium_monthly"))
    if "commuter_benefit" not in taken:
        unused.append(("income", "commuter_benefit_cap_monthly"))
    if "hsa" not in taken:
        unused += [("hsa", "limit"), ("hsa", "employer")]
    # A tax's parameters matter only while a line takes that tax.
    for source, keys in TAX_INPUTS.items():
        if source not in taken:
            unused += [("tax", key) for key in keys]
    return unused


def tax_calculation(budget: dict) -> dict[str, float]:
    """The Assumptions tab's annual calculation: taxable wages, each tax, take-home pay, and the
    employer's 401(k) match and HSA money. A calculated amount counts only while a line takes it, so
    take-home pay agrees with the lines; every key is always returned."""
    income, hsa, tax, match = budget["income"], budget["hsa"], budget["tax"], budget["employer_match"]
    taken = sources_taken(budget)
    salary = income["salary"]
    retirement = income["retirement_401k"] if "retirement_401k" in taken else 0
    hsa_payroll = hsa["limit"] - hsa["employer"] if "hsa" in taken else 0.0
    premium = income["hdhp_premium_monthly"] * 12 if "hdhp_premium" in taken else 0.0
    taxable_wages = salary - retirement - hsa_payroll - premium
    federal_taxable = max(0.0, taxable_wages - tax["federal_standard_deduction"])
    federal = federal_income_tax(federal_taxable, tax["federal_brackets"]) if "federal_income_tax" in taken else 0.0
    fica_wages = max(0.0, salary - hsa_payroll - premium)  # the 401(k) doesn't reduce FICA wages; payroll HSA and premium do
    social_security = (min(fica_wages, tax["social_security_wage_base"]) * tax["social_security_rate"]
                       if "social_security" in taken else 0.0)
    medicare = fica_wages * tax["medicare_rate"] if "medicare" in taken else 0.0
    illinois_taxable = max(0.0, taxable_wages - tax["illinois_exemption"])
    illinois = illinois_taxable * tax["illinois_rate"] if "illinois_income_tax" in taken else 0.0
    total = federal + social_security + medicare + illinois
    employer_match = min(retirement, salary * match["cap_share_of_salary"]) * match["rate"]
    return {
        "gross_salary": salary,
        "retirement_401k": retirement,
        "hsa_payroll": hsa_payroll,
        "hdhp_premium": premium,
        "taxable_wages": taxable_wages,
        "federal_taxable_income": federal_taxable,
        "federal_income_tax": federal,
        "fica_wages": fica_wages,
        "social_security": social_security,
        "medicare": medicare,
        "illinois_taxable_income": illinois_taxable,
        "illinois_income_tax": illinois,
        "total_taxes": total,
        "effective_tax_rate": total / salary if salary else 0.0,
        "take_home": taxable_wages - total,
        "employer_match": employer_match,
        "employer_hsa": hsa["employer"] if "hsa" in taken else 0.0,
    }


def calculated_monthly(budget: dict, calc: dict[str, float]) -> dict[str, float]:
    """The usual month of each calculated source that comes from the inputs."""
    return {
        "federal_income_tax": calc["federal_income_tax"] / 12,
        "social_security": calc["social_security"] / 12,
        "medicare": calc["medicare"] / 12,
        "illinois_income_tax": calc["illinois_income_tax"] / 12,
        "retirement_401k": calc["retirement_401k"] / 12,
        "hsa": calc["hsa_payroll"] / 12,
        "roth_ira": budget["income"]["roth_ira"] / 12,
        "hdhp_premium": budget["income"]["hdhp_premium_monthly"],
    }


def touched_lines(budget: dict, year: int, months: range | list[int] = range(1, 13)) -> list[bool]:
    """For each line, in file order, whether an adjustment on it matches one of these months of the
    year; one that keeps the year's total touches every month of its year, since it lowers the others.
    The commuter benefit is touched when the line it covers is, and the surplus line when any is."""
    by_item = adjustments_by_item(budget)
    lines = budget["line"]
    # An adjustment that keeps the year's total lowers the line's other months, so it touches the whole year.
    own = [any(matches(adjustment, year, month) for _, adjustment in by_item.get(line["item"], [])
               for month in (MONTHS if adjustment.get("funding") == "year" else months))
           if "monthly" in line else False for line in lines]
    touched_items = {line["item"] for line, touched in zip(lines, own) if touched}
    result = []
    for line, touched in zip(lines, own):
        if line.get("from") == "surplus":
            touched = any(own)
        elif line.get("from") == "commuter_benefit":
            touched = line["covers"] in touched_items
        result.append(touched)
    return result


def month_amounts(budget: dict, year: int) -> pd.DataFrame:
    """Every line's amount in each month of one calendar year (columns 1 to 12), in the order
    line_items lists them. Calculated lines are the same every month; the commuter benefit follows the
    line it covers; the surplus line is gross minus the others, month by month. Full precision."""
    calc = tax_calculation(budget)
    gross = budget["income"]["salary"] / 12
    monthly_from = calculated_monthly(budget, calc)
    by_item = adjustments_by_item(budget)
    # Per line position, so two typed lines that share a name keep their own amounts; `covers` looks
    # a name up in the last line that has it, as line_items does (and as the budget always has).
    own = [year_amounts(float(line["monthly"]), by_item.get(line["item"], []), year)[0] if "monthly" in line else None
           for line in budget["line"]]
    typed: dict[str, list[float]] = {}
    for line, amounts in zip(budget["line"], own):
        if amounts is not None:
            typed[line["item"]] = amounts
    rows: list[list[float] | None] = []
    for line, amounts in zip(budget["line"], own):
        source = line.get("from")
        if source == "commuter_benefit":
            covered = typed.get(line["covers"], [0.0] * 12)
            rows.append([-min(amount, budget["income"]["commuter_benefit_cap_monthly"]) for amount in covered])
        elif source == "surplus":
            rows.append(None)
        elif source:
            rows.append([monthly_from[source]] * 12)
        else:
            rows.append(amounts)
    frame = pd.DataFrame([row if row is not None else [float("nan")] * 12 for row in rows], columns=range(1, 13))
    surplus = pd.Series([row is None for row in rows])
    for month in range(1, 13):
        frame.loc[surplus, month] = gross - frame.loc[~surplus, month].sum()
    return frame.astype(float)


def adjusted_months(budget: dict, year: int) -> dict[str, set[int]]:
    """The months of the year an adjustment decides, by line item (only lines with some)."""
    found: dict[str, set[int]] = {}
    for item, adjustments in adjustments_by_item(budget).items():
        months = set(deciding(adjustments, year))
        if months:
            found[item] = months
    return found


def budget_years(budget: dict, this_year: int) -> list[int]:
    """The years the Budget tab's picker offers: this year, next year, and any year an adjustment names."""
    named = {adjustment["year"] for adjustment in adjustments_of(budget) if "year" in adjustment}
    return sorted({this_year, this_year + 1, *named})


def over_budget_months(budget: dict, years: list[int]) -> list[tuple[int, int, float]]:
    """The months, as (year, month, dollars over), whose lines add up to more than gross pay, after
    rounding to cents, earliest first. Without adjustments every month is the usual one, so it is
    left to the usual-month check and nothing is returned."""
    if not adjustments_of(budget):
        return []
    over = []
    for year in sorted(set(years)):
        surplus = month_amounts(budget, year).loc[[line.get("from") == "surplus" for line in budget["line"]]].iloc[0]
        over += [(year, month, -round(amount, 2)) for month, amount in surplus.items() if round(amount, 2) < 0]
    return over


def over_budget_text(months: list[tuple[int, int, float]]) -> str:
    """The banner for months over budget: up to six named, earliest first, then "and 4 more"."""
    named = [f"{MONTH_ABBR[month - 1]} {year} by ${over:,.2f}" for year, month, over in months[:6]]
    if len(months) > 6:
        named.append(f"{len(months) - 6} more")
    listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1]
    return f"Over budget in {listed}: the lines add up to more than gross pay in those months."


def line_items(budget: dict, year: int | None = None) -> pd.DataFrame:
    """Every budget line with its monthly (the usual month) and annual amount and share of gross
    pay, in file order. With a year, `annual` is that year's: 12 x monthly for a line no adjustment
    touches in it, otherwise the sum of its twelve months. The frame's attrs say whether any line was."""
    calc = tax_calculation(budget)
    gross = budget["income"]["salary"] / 12
    monthly_from = calculated_monthly(budget, calc)
    # The amount `covers` reads, by item name: the last typed line with the name, as before Phase 8.
    typed = {line["item"]: float(line["monthly"]) for line in budget["line"] if "monthly" in line}
    rows = []
    for line in budget["line"]:
        source = line.get("from")
        if source == "commuter_benefit":
            monthly = -min(typed.get(line["covers"], 0.0), budget["income"]["commuter_benefit_cap_monthly"])
        elif source == "surplus":
            monthly = None  # filled in below, once every other line is known
        elif source:
            monthly = monthly_from[source]
        else:
            monthly = float(line["monthly"])
        rows.append({"group": line["group"], "item": line["item"], "class": line["class"], "monthly": monthly,
                     "calculated": bool(source), "category": line_category(line), "note": line.get("note", "")})
    frame = pd.DataFrame(rows)
    surplus = frame["monthly"].isna()
    frame.loc[surplus, "monthly"] = gross - frame.loc[~surplus, "monthly"].sum()
    # Kept to full precision, as the spreadsheet does, so annual figures are exactly 12 x monthly and
    # the lines add up to gross; the page rounds to cents only when it shows them.
    frame["monthly"] = frame["monthly"].astype(float)
    frame["annual"] = frame["monthly"] * 12
    frame["share"] = frame["monthly"] / gross if gross else 0.0
    frame.attrs["year_touched"] = False
    if year is not None:
        touched = touched_lines(budget, year)
        if any(touched):
            months = month_amounts(budget, year)
            for position, line_touched in enumerate(touched):
                if line_touched:
                    frame.loc[position, "annual"] = math.fsum(months.iloc[position])
            frame.attrs["year_touched"] = True
    return frame


def with_totals(rows: list[tuple], gross: float) -> pd.DataFrame:
    """Label, monthly, annual and share of gross for summary rows. A row is (label, monthly), whose
    annual is 12 x monthly, or (label, monthly, annual) when the year's annual is known."""
    return pd.DataFrame(
        [{"label": row[0], "monthly": row[1], "annual": row[2] if len(row) > 2 else row[1] * 12,
          "share": row[1] / gross if gross else 0.0} for row in rows]
    )


# The first and last classes' labels in the summary by class; any other class is labeled by its name.
CLASS_LABELS = {"Necessary": "Necessary (taxes, savings, essentials)", "Surplus": "Surplus → taxable brokerage"}
SAVING_LABEL = "Your saving (401(k), HSA, Roth IRA and surplus)"
SAVING_LABEL_COUNTED = "Your saving (lines counted as saving, and surplus)"


def counts_as_saving(line: dict) -> bool:
    """Whether a line counts in "Your saving": its `saving` key, or else its group's name."""
    return line["saving"] if "saving" in line else line["group"] in SAVING_GROUPS


def surplus_monthly(budget: dict, lines: pd.DataFrame) -> float:
    """What the surplus line gets in the usual month, whatever class it is in and whatever shares that
    class; below zero, the other lines add up to more than gross pay."""
    return float(lines.loc[[line.get("from") == "surplus" for line in budget["line"]], "monthly"].iloc[0])


def summary_by_class(budget: dict, lines: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The spreadsheet's top summary: gross split by class, then take-home pay and saving. Annual
    figures are the frame's year's, summed from its lines' annuals when an adjustment touches the year."""
    calc = tax_calculation(budget)
    gross = budget["income"]["salary"] / 12
    year_touched = lines.attrs.get("year_touched", False)

    def annual(mask) -> list:
        """The year's annual for a set of lines, or nothing when it is 12 x monthly."""
        return [math.fsum(lines.loc[mask, "annual"])] if year_touched else []

    by_class = lines.groupby("class")["monthly"].sum()
    split = with_totals([
        ("Gross income", gross),
        *[(CLASS_LABELS.get(name, name), by_class.get(name, 0.0), *annual(lines["class"] == name))
          for name in class_names(budget)],
        ("Total allocated (equals gross)", lines["monthly"].sum(), *annual(lines["monthly"].notna())),
    ], gross)
    counted = pd.Series([counts_as_saving(line) for line in budget["line"]], index=lines.index)
    saving_mask = counted | (lines["class"] == "Surplus")  # a surplus line in a savings group counts once
    saving = lines.loc[saving_mask, "monthly"].sum()
    saving_annual = annual(saving_mask)
    employer = (calc["employer_match"] + calc["employer_hsa"]) / 12
    commuter_mask = lines["item"].isin(commuter_items(budget))
    commuter = -lines.loc[commuter_mask, "monthly"].sum()
    commuter_annual = [-total for total in annual(commuter_mask)]
    saving_label = SAVING_LABEL_COUNTED if any("saving" in line for line in budget["line"]) else SAVING_LABEL
    pay = with_totals([
        ("Paycheck take-home (after taxes and pre-tax deductions)", calc["take_home"] / 12),
        (saving_label, saving, *saving_annual),
        ("Employer contributions (401(k) match and HSA)", employer),
        ("Total saving, with employer contributions", saving + employer,
         *([saving_annual[0] + employer * 12] if year_touched else [])),
        ("Employer commuter benefit (tax-free, on top of gross)", commuter, *commuter_annual),
    ], gross)
    return split, pay


def commuter_items(budget: dict) -> list[str]:
    """The line items that are the employer commuter benefit."""
    return [line["item"] for line in budget["line"] if line.get("from") == "commuter_benefit"]


def budget_by_category(budget: dict) -> pd.DataFrame:
    """Monthly budget per spending category, with the budget lines that make it up, largest first."""
    lines = line_items(budget)
    compared = lines[lines["category"].notna()]
    frame = (compared.groupby("category", sort=False)
             .agg(monthly=("monthly", "sum"), lines=("item", lambda items: ", ".join(items)))
             .reset_index())
    return frame.sort_values("monthly", ascending=False, kind="stable").reset_index(drop=True)


def budget_for_months(budget: dict, year: int, first: int, last: int) -> pd.DataFrame:
    """Each category's budget over months first through last of a year, in budget_by_category's order,
    with `touched` saying whether an adjustment reaches any of its lines in those months. A category
    none of whose lines is touched is its monthly budget x the months counted, as without adjustments;
    any other is the sum of its lines' months."""
    frame = budget_by_category(budget)
    count = last - first + 1
    months = range(first, last + 1)
    touched = touched_lines(budget, year, months)
    amounts = month_amounts(budget, year) if any(touched) else None
    lines = line_items(budget)
    budgets, flags = [], []
    for category, monthly in zip(frame["category"], frame["monthly"]):
        members = [position for position, line in enumerate(budget["line"])
                   if lines.loc[position, "category"] == category]
        hit = [position for position in members if touched[position]]
        flags.append(bool(hit))
        if hit:
            budgets.append(math.fsum(amounts.loc[position, month] for position in members for month in months))
        else:
            budgets.append(monthly * count)
    return frame.assign(budget=budgets, touched=flags)[["category", "monthly", "budget", "touched", "lines"]]


def uncompared_lines(budget: dict) -> list[str]:
    """Typed lines (the ones you spend on) that no category is compared with."""
    return [line["item"] for line in budget["line"] if "monthly" in line and not line_category(line)]


def summary_by_group(lines: pd.DataFrame, gross: float) -> pd.DataFrame:
    """Monthly, annual and share of gross for each group, in the order the groups first appear."""
    groups = lines.groupby("group", sort=False)["monthly"].sum()
    rows = list(groups.items()) + [("Total", lines["monthly"].sum())]
    if lines.attrs.get("year_touched", False):  # a year an adjustment touches: each annual is its lines' sum
        years = lines.groupby("group", sort=False)["annual"].apply(math.fsum)
        rows = [(label, monthly, years[label]) for label, monthly in groups.items()]
        rows.append(("Total", lines["monthly"].sum(), math.fsum(lines["annual"])))
    return with_totals(rows, gross)


# The interview's questions about inputs: (section, key, question, kind). Percent answers are typed
# as percents ("6.2") and stored as fractions (0.062).
QUESTIONS = [
    ("income", "salary", "Annual salary, gross", "dollars"),
    ("income", "retirement_401k", "401(k) contribution, annual (pre-tax)", "dollars"),
    ("income", "roth_ira", "Roth IRA contribution, annual", "dollars"),
    ("income", "hdhp_premium_monthly", "HDHP premium, monthly (pre-tax)", "dollars"),
    ("income", "commuter_benefit_cap_monthly", "Employer commuter benefit cap, monthly", "dollars"),
    ("hsa", "limit", "HSA annual limit (self-only)", "dollars"),
    ("hsa", "employer", "Employer HSA contribution, annual", "dollars"),
    ("employer_match", "rate", "401(k) match: employer adds this % of what you put in", "percent"),
    ("employer_match", "cap_share_of_salary", "401(k) match applies to contributions up to this % of salary", "percent"),
    ("tax", "federal_standard_deduction", "Federal standard deduction (single)", "dollars"),
    ("tax", "social_security_rate", "Social Security rate", "percent"),
    ("tax", "social_security_wage_base", "Social Security wage base", "dollars"),
    ("tax", "medicare_rate", "Medicare rate, without the extra 0.9% above $200,000", "percent"),
    ("tax", "illinois_rate", "Illinois income tax rate", "percent"),
    ("tax", "illinois_exemption", "Illinois personal exemption", "dollars"),
]
# The inputs that can't be more than the whole: a tax rate, or a share of salary. (The match rate
# can: some employers add more than a dollar for each dollar.)
FRACTIONS = {("employer_match", "cap_share_of_salary"), ("tax", "social_security_rate"), ("tax", "medicare_rate"),
             ("tax", "illinois_rate")}
MOST = 1_000_000_000  # the largest number the interview takes
OVER_100 = "That is more than 100%. Type a percent, like 6.2."
LINE_KEYS = ["group", "item", "class", "monthly", "from", "covers", "saving", "category", "note"]


def shown(value: float, kind: str) -> str:
    """A default as the interview offers it: "24,500" or "6.2"."""
    if kind == "percent":
        return f"{value * 100:g}"
    return f"{value:,.2f}".removesuffix(".00")


def parse(answer: str, kind: str) -> float:
    """A typed amount: "$24,500", "24500", "6.2%" or "6.2". Raises ValueError if it isn't
    a number from zero to MOST ("nan" and "inf" aren't)."""
    number = float(answer.replace("$", "").replace(",", "").replace("%", "").replace("_", "").strip())
    if not 0 <= number <= MOST:
        raise ValueError("out of range")
    value = from_percent(number) if kind == "percent" else number
    return int(value) if kind == "dollars" and value == int(value) else value


def ask(question: str, default: float, kind: str, prompt=input, say=print, refusal=lambda value: None) -> float:
    """Ask for one amount until the answer is a number the budget can use; Enter keeps the default.
    `refusal` says what is wrong with a value, or gives None. The default is checked too: an answer
    before it may have ruled it out."""
    unit = " %" if kind == "percent" else " $"
    while True:
        answer = prompt(f"{question}{unit} [{shown(default, kind)}]: ").strip()
        try:
            value = parse(answer, kind) if answer else default
        except ValueError:
            say("  Type a number, like 1,850 or 6.2 and a billion at most, or press Enter to keep the value in brackets.")
            continue
        wrong = refusal(value)
        if wrong is None:
            return value
        say(f"  {wrong}")


def input_refusal(plan: dict, section: str, key: str, value: float) -> str | None:
    """Why `load` would refuse this answer for an input, or None."""
    if (section, key) in FRACTIONS and value > 1:
        return OVER_100
    if (section, key) == ("hsa", "employer") and value > plan["hsa"]["limit"]:
        return f"It can't be more than the HSA limit, ${shown(plan['hsa']['limit'], 'dollars')}, which covers both."
    return None


def monthly_refusal(plan: dict, line: dict, monthly: float) -> str | None:
    """Why `load` would refuse this amount for a line: its adjustments can't be paid for with it. Or None."""
    lines = [{**other, "monthly": monthly} if other is line else other for other in plan["line"]]
    try:
        check_adjustments({**plan, "line": lines}, "budget.toml")
    except BudgetError as error:
        return str(error)
    return None


def ask_brackets(brackets: list[list[float]], prompt=input, say=print) -> list[list[float]]:
    """Keep the federal brackets, or type new ones from the lowest up."""
    say("Federal brackets (single):")
    for over, rate in brackets:
        say(f"  over ${over:,.0f}: {shown(rate, 'percent')}%")
    if prompt("Keep these brackets? [Y/n]: ").strip().lower() not in ("n", "no"):
        return brackets
    typed: list[list[float]] = []
    say("Type each bracket from the lowest up; the first starts at $0. Press Enter on 'over' when done.")
    while True:
        over = 0 if not typed else None
        if over is None:
            answer = prompt("  Taxable income over $: ").strip()
            if not answer:
                return typed
            try:
                over = parse(answer, "dollars")
            except ValueError:
                say("  Type a number, a billion at most.")
                continue
            if over <= typed[-1][0]:
                say(f"  Each bracket starts above the one before it, ${typed[-1][0]:,.0f}.")
                continue
        rate = ask(f"  Rate for income over ${over:,.0f}", typed[-1][1] if typed else 0.10, "percent", prompt, say,
                   lambda rate: OVER_100 if rate > 1 else None)
        typed.append([over, rate])


def ask_category(item: str, prompt=input, say=print) -> str:
    """Which spending category a line is compared with on Budget vs actual; Enter leaves it out."""
    names = ", ".join(config.spending_names())
    while True:
        answer = prompt(f"  Spending category for {item} ({names}; Enter to leave it out): ").strip().lower()
        if answer in ("", *config.spending_names()):
            return answer
        say("  That isn't one of the categories listed.")


def ask_class(names: list[str], prompt=input, say=print) -> str:
    """Which of the file's classes a new line is in. With the default classes it asks as it always has,
    Necessary or Discretionary with Enter for Necessary; with others, it lists them and Enter takes the first."""
    if names == CLASSES:
        return "Discretionary" if prompt("  Necessary or Discretionary? [N/d]: ").strip().lower().startswith("d") else "Necessary"
    while True:
        answer = prompt(f"  Class ({', '.join(names)}) [{names[0]}]: ").strip().lower()
        for name in names:
            if answer in (name.lower(), "" if name == names[0] else None):
                return name
        say("  That isn't one of the classes listed.")


def interview(start: dict, prompt=input, say=print) -> dict:
    """Walk through every input and every typed line of a budget, defaulting to its current values,
    and return the updated budget. Calculated lines are left as they are; new lines can be added. Each
    answer is checked as it is typed, so the save at the end has nothing left to refuse."""
    plan = copy.deepcopy(start)
    say("Press Enter to keep the value in brackets. Amounts can include $ and commas.\n")
    section_titles = {"income": "Income and savings", "hsa": "HSA", "employer_match": "Employer 401(k) match",
                      "tax": "Tax parameters (check them against the year's own figures)"}
    current = None
    for section, key, question, kind in QUESTIONS:
        if section != current:
            say(f"\n== {section_titles[section]}")
            current = section
        plan[section][key] = ask(question, plan[section][key], kind, prompt, say, partial(input_refusal, plan, section, key))
    plan["tax"]["federal_brackets"] = ask_brackets(plan["tax"]["federal_brackets"], prompt, say)

    say("\n== Monthly line items (taxes, payroll savings, the premium and the commuter benefit are calculated)")
    group = None
    for line in plan["line"]:
        if "monthly" not in line:
            continue
        if line["group"] != group:
            say(f"-- {line['group']}")
            group = line["group"]
        # "Placeholder in the spreadsheet" is what the example's note said until December 2026.
        example = " (an example amount)" if line.get("note") in ("Example amount", "Placeholder in the spreadsheet") else ""
        line["monthly"] = ask(f"{line['item']}, monthly{example}", line["monthly"], "dollars", prompt, say,
                              partial(monthly_refusal, plan, line))
        if not line_category(line) and "category" not in line:
            line["category"] = ask_category(line["item"], prompt, say)

    say("\n== Anything else? Add lines the list above doesn't have; press Enter on the name when done.")
    surplus_at = next(index for index, line in enumerate(plan["line"]) if line.get("from") == "surplus")
    while True:
        item = prompt("New line item name: ").strip()
        if not item:
            break
        if any(line["item"] == item for line in plan["line"]):
            say(f"  There is already a line called {item}. Give this one another name.")
            continue
        group = prompt("  Group (for example Lifestyle): ").strip() or "Lifestyle"
        if not (item + group).isprintable():  # a stray Backspace, say, which the file couldn't hold
            say("  The name or the group has a character that can't be saved. Type the line again.")
            continue
        kind = ask_class(class_names(plan), prompt, say)
        monthly = ask("  Monthly", 0, "dollars", prompt, say)
        plan["line"].insert(surplus_at, {"group": group, "item": item, "class": kind,
                                         "monthly": monthly, "category": ask_category(item, prompt, say)})
        surplus_at += 1
    return plan


def toml_value(value) -> str:
    """One value in TOML: a number, a string or a list of them."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:_}" if isinstance(value, int) else repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)  # JSON string escapes are valid TOML


def toml_key_value(key: str, value) -> str:
    """A value as budget.toml writes it for this key: a year is plain (2027), not 2_027."""
    return str(value) if key == "year" else toml_value(value)


def dumps(plan: dict) -> str:
    """A budget as budget.toml text, in the example's layout."""
    out = ["# The budget, written by `uv run budget.py --interview`. Edit by hand or run the interview again.", ""]
    for section in INPUTS:
        out.append(f"[{section}]")
        for key, value in plan[section].items():
            if key == "federal_brackets":
                out.append("federal_brackets = [")
                out += [f"    {toml_value(bracket)}," for bracket in value]
                out.append("]")
            else:
                out.append(f"{key} = {toml_value(value)}")
        out.append("")
    for table in plan.get("class", []):
        out += ["[[class]]", f"name = {toml_value(table['name'])}", ""]
    for line in plan["line"]:
        out.append("[[line]]")
        out += [f"{key} = {toml_value(line[key])}" for key in LINE_KEYS if key in line]
        out.append("")
    for adjustment in adjustments_of(plan):
        out.append("[[adjustment]]")
        out += [f"{key} = {toml_key_value(key, adjustment[key])}" for key in ADJUSTMENT_KEYS if key in adjustment]
        out.append("")
    return "\n".join(out)


def interview_text(text: str, start: dict, plan: dict) -> str | None:
    """The file's text with the interview's answers written into it, as the page's Save writes an edit,
    so its comments, its layout and keys this code doesn't know stay. `start` is the budget read from
    `text`, and `plan` what `interview` made of it. None when that can't be done: the file is laid out
    in a way the page can't edit either, or the result doesn't read back as the plan."""
    if plan == start:
        return text
    # The interview changes lines in place and adds new ones just above the surplus line.
    surplus_at = next(index for index, line in enumerate(start["line"]) if line.get("from") == "surplus")
    added = len(plan["line"]) - len(start["line"])
    origins = [*range(surplus_at), *[None] * added, *range(surplus_at, len(start["line"]))]
    lines = list(zip(origins, plan["line"]))
    meant = plan
    result = text.replace("\r\n", "\n")
    try:
        check_tables_together(result)
        result = with_inputs(result, changed_inputs(start, {section: plan[section] for section in INPUTS}))
        if plan["line"] != start["line"]:
            result = with_lines(result, lines)
            meant = {**plan, "line": [line for _, line in gathered(lines)]}
        if tomllib.loads(result) != meant:
            return None
    except (BudgetError, tomlkit.exceptions.TOMLKitError, tomllib.TOMLDecodeError):
        return None
    return line_ends_of(text, result)


def save(plan: dict, path: Path, text: str | None = None) -> None:
    """Write the budget to path, checking it first; a budget that doesn't load isn't written. `text` is
    the file's own text with the plan in it (interview_text); without it the file is written anew."""
    path.parent.mkdir(parents=True, exist_ok=True)
    trial = path.with_name(path.name + ".new")
    if text is None:
        trial.write_text(dumps(plan), encoding="utf-8")
    else:
        trial.write_text(text, encoding="utf-8", newline="")  # with the line ends it has
    try:
        load(trial)
    except BudgetError as error:
        trial.unlink()
        raise BudgetError(str(error).replace(trial.name, path.name)) from None
    trial.replace(path)


# ---------------------------------------------------------------- editing on the page

def missing(value) -> bool:
    """Whether a cell of the page's editors was left empty."""
    return value is None or bool(pd.isna(value))


def cell_text(value) -> str:
    """A text cell from the page's editors, trimmed; an empty one is ""."""
    return "" if missing(value) else str(value).strip()


def row_untouched(row: dict, own: tuple[str, ...]) -> bool:
    """Whether a new row of the page's editors has nothing in it at all: no text, number, month or tick,
    and none of the defaults a new row starts with (`own` are the hidden cells the page fills in). A new
    row that has only its defaults is a row the user added, so it is read, and refused for what it lacks."""
    for key, value in row.items():
        if key in own:
            continue
        if isinstance(value, (list, tuple)) or hasattr(value, "tolist"):
            if len(value):
                return False
        elif not missing(value) and value is not False and cell_text(value):
            return False
    return True


def stored_text(value, stored: list[str]) -> str:
    """A text cell as cell_text gives it, except that when it is a stored name or note with its stray
    leading and trailing spaces left off, the stored text exactly: a name kept with spaces still matches
    its cell and is written as it was while the cell is unchanged; a changed one is written trimmed."""
    text = cell_text(value)
    if isinstance(value, str) and value in stored:
        return value  # the exact stored text, when two names differ only by their spaces
    return next((name for name in stored if name.strip() == text), text)


def from_percent(value: float) -> float:
    """A percent as the page takes it (6.2) as the fraction the file keeps (0.062), without the
    float noise that dividing leaves (0.062000000000000006)."""
    return round(value / 100, 10)


def plain_number(value: float) -> int | float:
    """A whole amount as an int, so the file says 1_800 rather than 1800.0."""
    return int(value) if float(value).is_integer() else float(value)


def typed_inputs(answers: dict[tuple[str, str], float], brackets: list[tuple]) -> dict[str, dict]:
    """The Assumptions editor's answers, in its units (dollars, and percents typed as percents), as
    the inputs the file keeps: each section's values, and the brackets as [over, rate] pairs from the
    lowest up. Bracket rows left empty are dropped; one with a single number raises BudgetError."""
    kinds = {(section, key): kind for section, key, _, kind in QUESTIONS}
    inputs: dict[str, dict] = {section: {} for section in INPUTS}
    for (section, key), value in answers.items():
        inputs[section][key] = from_percent(value) if kinds[section, key] == "percent" else plain_number(value)
    rows = [(over, rate) for over, rate in brackets if not (missing(over) and missing(rate))]
    if any(missing(over) or missing(rate) for over, rate in rows):
        raise BudgetError("Each federal bracket needs both numbers: the taxable income it starts over, and its rate")
    inputs["tax"]["federal_brackets"] = sorted([plain_number(over), from_percent(rate)] for over, rate in rows)
    return inputs


def changed_inputs(plan: dict, inputs: dict[str, dict]) -> dict[str, dict]:
    """The inputs whose values differ from the plan's, by section, leaving out sections with none."""
    return {section: changed for section, values in inputs.items()
            if (changed := {key: value for key, value in values.items() if plan[section].get(key) != value})}


def set_toml_value(table, key: str, value, render=toml_value) -> None:
    """Set key in a tomlkit table to value, written as `render` writes it (toml_value), unless it
    already holds that value, so what didn't change stays exactly as it was written. A comment after
    the old value stays after the new one, at the same column."""
    old = table.get(key)
    if old is not None and old == value:
        return
    new = tomlkit.value(render(value))
    if isinstance(old, tomlkit.items.Item) and old.trivia.comment:
        new.trivia.comment = old.trivia.comment
        width = len(old.as_string()) + len(old.trivia.comment_ws) - len(new.as_string())
        new.trivia.comment_ws = " " * max(1, width)
    table[key] = new


def bracket_origins(old: list, brackets: list[list[float]]) -> list[int | None]:
    """For each bracket, the place in `old` of the pair it was edited from, or None when it's new: the
    pair with its threshold, else with its rate, else one left over between the same neighbours. Both
    lists go from the lowest up, so a match never crosses another."""
    origins: list[int | None] = [None] * len(brackets)
    for same in (lambda pair, bracket: pair[0] == bracket[0], lambda pair, bracket: pair[1] == bracket[1],
                 lambda pair, bracket: True):
        for at, bracket in enumerate(brackets):
            if origins[at] is None:
                after = max((origin for origin in origins[:at] if origin is not None), default=-1)
                before = min((origin for origin in origins[at + 1:] if origin is not None), default=len(old))
                origins[at] = next((index for index in range(after + 1, before) if same(old[index], bracket)), None)
    return origins


def set_brackets(table, brackets: list[list[float]]) -> None:
    """The federal brackets, changed pair by pair in the list already there, so it keeps its layout,
    one pair to a line, and a comment on a bracket's own line beside it (one on the line above stays
    where it is)."""
    old = table.get("federal_brackets")
    if old == brackets:
        return
    if not isinstance(old, tomlkit.items.Array):
        old = tomlkit.array()
        old.multiline(True)
        table["federal_brackets"] = old
        old = table["federal_brackets"]
    origins = bracket_origins(old, brackets)
    for index in reversed(range(len(old))):
        if index not in origins:
            del old[index]
    for index, (origin, bracket) in enumerate(zip(origins, brackets)):
        if origin is None:
            old.insert(index, tomlkit.value(toml_value(bracket)))
        elif old[index] != bracket:
            old[index] = tomlkit.value(toml_value(bracket))


def line_ends_of(text: str, result: str) -> str:
    """`result` with CRLF line ends when `text`, the file it was made from, has them."""
    return result.replace("\r\n", "\n").replace("\n", "\r\n") if "\r\n" in text else result


def with_inputs(text: str, inputs: dict[str, dict]) -> str:
    """budget.toml's text with new values for some of its inputs ({section: {key: value}}), keeping
    its comments, its order and the way it writes everything else. A CRLF file stays CRLF. Raises
    BudgetError where tomlkit would move a section that stands between two [[line]] tables."""
    document = tomlkit.parse(text)
    before, after = ([block["name"] or "" for block in split_blocks(written)] for written in (text, tomlkit.dumps(document)))
    if before != after:  # the same headers in another order, or one written in a way split_blocks doesn't read
        raise BudgetError(TABLES_SPLIT if sorted(before) == sorted(after) else UNUSUAL_LAYOUT)
    for section, values in inputs.items():
        if section not in document:
            document[section] = tomlkit.table()
        for key, value in values.items():
            if key == "federal_brackets":
                set_brackets(document[section], value)
            else:
                set_toml_value(document[section], key, value)
    return line_ends_of(text, tomlkit.dumps(document))


HEADER = re.compile(r"^\[(\[?)\s*([A-Za-z0-9_.\-]+)\s*\]\]?\s*(#.*)?$")


def split_blocks(text: str) -> list[dict]:
    """A budget.toml's text cut at its table headers: a block per header (and one for what comes
    before the first), each with its `lines`, and its `lead`, the comment lines directly above its
    header (no blank line between), which belong to it and travel with it."""
    blocks: list[dict] = [{"name": None, "array": False, "lines": [], "lead": []}]
    for line in text.splitlines(keepends=True):
        found = HEADER.match(line.rstrip("\r\n"))
        if found:
            blocks.append({"name": found.group(2), "array": bool(found.group(1)), "lines": [line], "lead": []})
        else:
            blocks[-1]["lines"].append(line)
    for earlier, later in zip(blocks, blocks[1:]):
        while earlier["lines"] and earlier["lines"][-1].lstrip().startswith("#"):
            later["lead"].insert(0, earlier["lines"].pop())
    return blocks


def split_core(block: dict) -> tuple[str, str]:
    """A table block's text as (core, gap): the table itself, and what follows it up to the next
    header: the blank lines and any stand-alone comments set off by a blank line, which place_tables
    reads as a heading for the table after them. A comment directly under the table's last key stays
    with the table."""
    lines = block["lines"]
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    start = len(lines)
    while start and (not lines[start - 1].strip() or lines[start - 1].lstrip().startswith("#")):
        start -= 1
    blank = next((offset for offset, line in enumerate(lines[start:]) if not line.strip()), None)
    cut = start + blank if blank is not None else end
    core = "".join(lines[:cut])
    return (core if core.endswith("\n") or not core else core + "\n"), "".join(lines[cut:])


def insert_key(table, key: str, value, before: str, render=toml_value) -> None:
    """Add key to a tomlkit table just above the key `before` (and above the comment lines directly
    over it), so a key the file lacked lands where the documented order puts it, not after the rest.
    tomlkit has no public call for this. The table's `body` list is public, but its lookups by key don't
    follow a change made there: write the document out and parse it again before reading the table."""
    body = table.value.body
    at = next(index for index, (name, _) in enumerate(body) if name is not None and name.key == before)
    while at and body[at - 1][0] is None and body[at - 1][1].as_string().lstrip().startswith("#"):
        at -= 1
    body.insert(at, (tomlkit.key(key), tomlkit.value(render(value))))


def render_table(kind: str, keys: list[str], values: dict, render=toml_key_value) -> str:
    """A new [[kind]] table as text, its keys in a fixed order."""
    return f"[[{kind}]]\n" + "".join(f"{key} = {render(key, values[key])}\n" for key in keys if key in values)


def edit_table(core: str, kind: str, keys: list[str], values: dict) -> str:
    """One table's text with `values` set for each of its keys that has one and the other keys of
    `keys` removed, through tomlkit so comments, spacing and keys this code doesn't know stay as they were."""
    document = tomlkit.parse(core)
    table = document[kind][0]
    held = [key for key in keys if key in table]
    for at, key in enumerate(keys):
        insert_before = next((later for later in keys[at + 1:] if later in held), None)
        if key in values and key not in held and insert_before is not None:
            insert_key(table, key, values[key], insert_before, partial(toml_key_value, key))
    document = tomlkit.parse(tomlkit.dumps(document))  # insert_key's keys can be looked up only now
    table = document[kind][0]
    for key in keys:
        if key in values:
            set_toml_value(table, key, values[key], partial(toml_key_value, key))
        elif key in table:
            del table[key]
    return tomlkit.dumps(document)


def replace_tables(text: str, kind: str, keys: list[str], entries: list[tuple[int | None, dict]]) -> str:
    """Place the entries (see place_tables); a CRLF file stays CRLF, the new tables included."""
    return line_ends_of(text, place_tables(text, kind, keys, entries))


def has_comment(gap: str) -> bool:
    """Whether the text between two tables holds a comment, not only blank lines."""
    return bool(gap.strip())


def joined_gaps(first: str, second: str) -> str:
    """Two stretches of the text between tables as one, a blank line between their comments."""
    if not has_comment(first):
        return second
    if not has_comment(second):
        return first.rstrip("\r\n") + "\n" + second
    return first.rstrip("\r\n") + "\n\n" + second.lstrip("\r\n")


def fitted(written: str, gap: str) -> str:
    """A gap's comments to follow `written`, without its leading blank lines when `written` already
    ends in one (or is empty), and nothing when the gap is only blank lines."""
    if not has_comment(gap):
        return ""
    ends_blank = not written or written.replace("\r\n", "\n").endswith("\n\n")
    return gap.lstrip("\r\n") if ends_blank else gap


def without_blank_line(written: str, tail: str) -> str:
    """`written` less its last line when that is blank and `tail` (the text that follows) starts with a
    blank line or holds no comment: the blank line that set a removed array off from the text before
    it. The tail's own blank lines stay, so adding the array and removing it again gives the text back."""
    lines = written.splitlines(keepends=True)
    if len(lines) > 1 and not lines[-1].strip() and (not has_comment(tail) or tail.startswith(("\n", "\r"))):
        return "".join(lines[:-1])
    return written


def edited_core(core: str, kind: str, keys: list[str], values: dict) -> str:
    """edit_table, with a table the page couldn't cut cleanly from the file as a BudgetError."""
    try:
        return edit_table(core, kind, keys, values)
    except (tomlkit.exceptions.TOMLKitError, KeyError, IndexError):
        raise BudgetError(UNUSUAL_LAYOUT) from None


def place_tables(text: str, kind: str, keys: list[str], entries: list[tuple[int | None, dict]]) -> str:
    """budget.toml's text with `entries` in place of its [[kind]] tables. Each entry is (the
    position of the table it was edited from, or None when new; its values). Tables go in the entries'
    order, into the places the file's tables had, and a table no entry came from is removed.

    Comments: one directly above a table (no blank line between) moves with it, and goes when it is
    removed. One set off by blank lines between two tables is a heading for the table after it: it
    moves with that table, and when that table is removed it passes to the next one that stays, or
    after the last. Comments after the last table stay last.
    A plain section between two tables stays where it is, and tables move past it. A new array goes after
    the last table in the file, before any comment closing it.
    Nothing changes when the entries are the file's own, in its order.

    A file whose [[kind]] headers the page can't find as tomllib reads them (indented, quoted, or a
    header-like line inside a multi-line string), or a result that would change anything but these
    tables, raises BudgetError (UNUSUAL_LAYOUT), and nothing is written."""
    try:
        read = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise BudgetError(f"budget.toml isn't valid TOML: {error}") from None
    blocks = split_blocks(text)
    slots = [index for index, block in enumerate(blocks) if block["name"] == kind and block["array"]]
    tables = read.get(kind, [])
    if not isinstance(tables, list) or len(tables) != len(slots):
        raise BudgetError(UNUSUAL_LAYOUT)
    origins = [origin for origin, _ in entries if origin is not None]
    if len(set(origins)) != len(origins) or any(origin >= len(slots) for origin in origins):
        raise ValueError(f"each {kind} comes from a different table in the file")
    if not slots:
        if not entries:
            return text
        closing = ""
        if len(blocks) > 1:  # stand-alone comments closing the file stay last, after the new tables
            gap = split_core(blocks[-1])[1]
            if has_comment(gap):
                text, closing = text[:len(text) - len(gap)], gap
        # the blank lines at the end of the file stay at the end, after the new tables, so that
        # removing the array again gives the text back exactly
        lines = text.splitlines(keepends=True)
        blanks = []
        while lines and not lines[-1].strip():
            blanks.insert(0, lines.pop())
        head = "".join(lines)
        head += "" if not head or head.endswith("\n") else "\n"
        head += "" if not head else "\n"
        result = head + "\n".join(render_table(kind, keys, values) for _, values in entries) + "".join(blanks) + closing
        if closing and not closing.endswith("\n"):
            result += "\n"
    else:
        result = arranged_tables(blocks, slots, kind, keys, entries)
    try:
        written = tomllib.loads(result)
    except tomllib.TOMLDecodeError:
        raise BudgetError(UNUSUAL_LAYOUT) from None
    others = {key: value for key, value in read.items() if key != kind}
    if {key: value for key, value in written.items() if key != kind} != others or len(written.get(kind, [])) != len(entries):
        raise BudgetError(UNUSUAL_LAYOUT)
    if any(sub_tables(table) != (sub_tables(tables[origin]) if origin is not None else {})
           for table, (origin, _) in zip(written.get(kind, []), entries)):
        raise BudgetError(UNUSUAL_LAYOUT)  # a [kind.name] table now sits under another table
    return result


def sub_tables(table: dict) -> dict:
    """The tables nested in a [[kind]] table ([kind.extra], say), which the page doesn't edit."""
    return {key: value for key, value in table.items()
            if isinstance(value, dict) or (isinstance(value, list) and value and isinstance(value[0], dict))}


def arranged_tables(blocks: list[dict], slots: list[int], kind: str, keys: list[str],
                    entries: list[tuple[int | None, dict]]) -> str:
    """place_tables' work on a file that has [[kind]] tables (see there for where comments go)."""
    parts = [(blocks[slot]["lead"], *split_core(blocks[slot])) for slot in slots]
    # Tables with another block between them (a plain section, say) are not neighbours: that block
    # stays where it is, with the blank lines and comments around it, and tables move past it.
    joined = [slots[index] + 1 == slots[index + 1] for index in range(len(slots) - 1)]
    # gaps[i] is the text between table i - 1 and table i; its comments are table i's heading.
    gaps = [""] + [gap if next_to else "" for (_, _, gap), next_to in zip(parts[:-1], joined)]
    kept = {origin for origin, _ in entries if origin is not None}
    inherited, waiting = [""] * len(parts), ""
    for index in range(len(parts)):
        if index in kept:
            inherited[index], waiting = waiting, ""
        else:  # a removed table's heading waits for the next table that stays
            waiting = joined_gaps(waiting, gaps[index] if has_comment(gaps[index]) else "")
    tail = joined_gaps(waiting, parts[-1][2])
    placed = []
    for origin, values in entries:
        if origin is None:
            placed.append(("\n", render_table(kind, keys, values)))
        else:
            lead, core, _ = parts[origin]
            before = gaps[origin] if origin and joined[origin - 1] else "\n"
            placed.append((joined_gaps(inherited[origin], before), "".join(lead) + edited_core(core, kind, keys, values)))
    # The closing text follows the last table written; with a section between that table's slot and
    # the last slot, it waits in the last slot, where the file's own closing text was.
    tail_slot = min(len(placed) - 1, len(slots) - 1) if placed else len(slots) - 1
    if not all(joined[tail_slot:]):
        tail_slot = len(slots) - 1
    out: list[str] = []

    def append(piece: str) -> None:
        """Add text, set off by a blank line when what is written ends in a comment line, so a comment
        left above a moved table never becomes the heading of what follows it now."""
        written = "".join(out)
        last = written.splitlines()[-1:] if written.endswith("\n") else []
        if piece.strip() and not piece.startswith(("\n", "\r")) and last and last[0].lstrip().startswith("#"):
            out.append("\r\n" if written.endswith("\r\n") else "\n")
        out.append(piece)

    for index, block in enumerate(blocks):
        if index not in slots:
            append("".join(block["lead"]) + "".join(block["lines"]))
            continue
        position = slots.index(index)
        mine = placed[position:] if position == len(slots) - 1 else placed[position:position + 1]
        for placed_at, (gap, table) in enumerate(mine, position):
            neighbour = placed_at > position or (position and joined[position - 1])
            append(gap if placed_at and neighbour else fitted("".join(out), gap))
            append(table)
        if position < len(slots) - 1 and not joined[position]:
            kept_gap = parts[position][2]  # what stood after this table, before the section
            append(kept_gap if mine else fitted("".join(out), kept_gap))
        if position == tail_slot:
            if mine:
                append(tail)
            elif placed:
                append(fitted("".join(out), tail))
            else:
                out[:] = [without_blank_line("".join(out), tail), tail]
    return "".join(out)


KINDS = ("line", "adjustment", "class")


def check_tables_together(text: str) -> None:
    """Refuse a budget.toml whose [[line]], [[adjustment]] and [[class]] tables are mixed: tomlkit
    would write each kind gathered, with comments left above the wrong tables. A file with one kind of
    these tables passes: with_lines keeps a section between them, and with_inputs refuses it itself."""
    try:
        document = tomlkit.parse(text)
    except tomlkit.exceptions.TOMLKitError as error:
        raise BudgetError(f"budget.toml isn't valid TOML: {error}") from None
    if sum(kind in document for kind in ("line", "adjustment", "class")) > 1 and tomlkit.dumps(document) != text:
        # Each header in order: a kind's own table by its kind, a [kind.sub] sub-table not at all (it
        # stays with its kind), any other header (a plain section) as None, which breaks a run.
        order = []
        for block in split_blocks(text)[1:]:
            name = block["name"]
            if block["array"] and name in KINDS:
                order.append(name)
            elif name.split(".")[0] not in KINDS or "." not in name:
                order.append(None)
        runs = [kind for at, kind in enumerate(order) if kind and (at == 0 or kind != order[at - 1])]
        raise BudgetError(MIXED_TABLES if len(runs) > len(set(runs)) else UNUSUAL_LAYOUT)


def gathered(lines: list[tuple[int | None, dict]]) -> list[tuple[int | None, dict]]:
    """Lines in the order of their groups' first appearances, each group's lines together."""
    groups = list(dict.fromkeys(line["group"] for _, line in lines))
    return [entry for group in groups for entry in lines if entry[1]["group"] == group]


def with_lines(text: str, lines: list[tuple[int | None, dict]]) -> str:
    """budget.toml's text with these lines in place of its [[line]] tables, in the order given. Each
    line comes with the position of the table it was edited from, or None when it's new. Lines are
    written group by group, in the groups' order of first appearance, so a file whose groups aren't
    together is gathered; when that is the file's order already, tables stay where they are, and lines
    that are the file's own, untouched, give the text back byte for byte. A comment directly above a
    table moves with it."""
    result = replace_tables(text, "line", LINE_KEYS, gathered(lines))
    return result if result.endswith("\n") else line_ends_of(text, result + "\n")


def with_adjustments(text: str, adjustments: list[tuple[int | None, dict]]) -> str:
    """budget.toml's text with these adjustments in place of its [[adjustment]] tables, in the order
    given; a new array goes after the last table, before any comment closing the file, and one left empty
    is removed."""
    return replace_tables(text, "adjustment", ADJUSTMENT_KEYS, adjustments)


def with_classes(text: str, classes: list[tuple[int | None, dict]]) -> str:
    """budget.toml's text with these classes: [[class]] tables only when the list differs from the
    default (Necessary, Discretionary, Surplus), and none when it is the default again."""
    tables = tomllib.loads(text).get("class", [])
    names = [values["name"] for _, values in classes]
    if names == ([table["name"] for table in tables] or CLASSES):
        return text
    return replace_tables(text, "class", CLASS_KEYS, [] if names == CLASSES else classes)


# ---------------------------------------------------------------- the page's four editors
#
# Each editor takes the plan the page showed and the rows the table came back with, and returns an
# edit: {"line": [...], "adjustment": [...], "class": [...], "notes": [...]}, the lines, adjustments
# and classes (each as (position it came from or None, values), in the order to write) that
# actions.save_budget writes in one go, and what to say about it. A rename or a removal reaches every
# place that names it. BudgetError names the line, group, class or adjustment that can't be used.

TYPED = "Typed"
CHANGES = {"Set to $": "set", "Add $": "add", "Change by %": "percent"}
FUNDING_LABELS = {"From surplus": "surplus", "Keep the year's total": "year"}


def group_names(plan: dict) -> list[str]:
    """The groups, in the order they first appear."""
    return list(dict.fromkeys(line["group"] for line in plan["line"]))


def base_edit(plan: dict) -> dict:
    """An edit that changes nothing: every line, adjustment and class as the file has it."""
    classes = [(index if plan.get("class") else None, dict(plan["class"][index]) if plan.get("class") else {"name": name})
               for index, name in enumerate(class_names(plan))]
    return {"line": list(enumerate(plan["line"])), "adjustment": list(enumerate(adjustments_of(plan))),
            "class": classes, "notes": []}


def edit_changes_nothing(edit: dict, plan: dict) -> bool:
    """Whether an edit is the plan's own lines, adjustments and classes, in its order."""
    return (edit["line"] == list(enumerate(plan["line"])) and edit["adjustment"] == list(enumerate(adjustments_of(plan)))
            and [values["name"] for _, values in edit["class"]] == class_names(plan))


def ticked(value) -> bool:
    """Whether a tick cell of the page's editors is on."""
    return not missing(value) and bool(value)


def number_or_none(value) -> float | None:
    """A number cell of the page's editors, None when it was left empty."""
    return None if missing(value) else float(value)


def ordered(entries: list[tuple[float | None, int | None, object]]) -> tuple[list, list]:
    """Rows sorted by their No. column: (number typed or None, the number it had or None if new,
    payload). A row given a new number lands at that place: before the row that had the number when it
    moved up (or is new), after it when it moved down. Returns the numbered payloads in order, and the
    new rows left without a number, in the order given, which go last."""
    numbered, loose = [], []
    for position, (number, was, payload) in enumerate(entries):
        if number is None and was is None:
            loose.append(payload)
            continue
        number = was if number is None else number
        shift = -0.5 if was is None or number < was else 0.5 if number > was else 0.0
        numbered.append((number + shift, position, payload))
    return [payload for _, _, payload in sorted(numbered, key=lambda item: item[:2])], loose


def surplus_entry(entry: tuple) -> bool:
    """Whether a (position, line) entry is the surplus line."""
    return entry[1].get("from") == "surplus"


def with_loose_last(sequence: list, loose: list) -> list:
    """New rows left without a number go last, before the surplus line when that is last."""
    if loose and sequence and surplus_entry(sequence[-1]):
        return [*sequence[:-1], *loose, sequence[-1]]
    return [*sequence, *loose]


def add_to_group(result: list, group: str, entry: tuple) -> list:
    """The entries with this one added at the end of its group, before the surplus line when that is
    the group's last."""
    positions = [index for index, (_, line) in enumerate(result) if line["group"] == group]
    at = positions[-1] + 1 if positions else len(result)
    if positions and surplus_entry(result[positions[-1]]):
        at -= 1
    return [*result[:at], entry, *result[at:]]


def add_group_before_surplus(result: list, entries: list) -> list:
    """The entries with new lines (in new groups) put just before the surplus line's group."""
    surplus_group = next(line["group"] for _, line in result if line.get("from") == "surplus")
    at = next(index for index, (_, line) in enumerate(result) if line["group"] == surplus_group)
    return [*result[:at], *entries, *result[at:]]


def apply_saving(line: dict, counts: bool) -> None:
    """Write `saving` on a line only when it differs from what its group's name gives; a Surplus
    class line takes none."""
    if line["class"] == "Surplus" or counts == (line["group"] in SAVING_GROUPS):
        line.pop("saving", None)
    else:
        line["saving"] = counts


def adjustments_word(count: int, lines: int) -> str:
    """"2 adjustments went with their line.": what a removal says about the adjustments it took."""
    return (f"{count} adjustment{'s' * (count != 1)} went with {'their' if count != 1 else 'its'} "
            f"line{'s' * (lines != 1)}.")


def build_edit(plan: dict, lines: list[tuple[int | None, dict]], classes: list[tuple[int | None, dict]] | None = None,
               notes: list[str] | None = None, numbers: list[int | None] | None = None) -> dict:
    """An edit made of these lines (position it came from or None, line), in file order, checked as a
    whole, with the adjustments and `covers` carried through every rename and removal. `numbers`, one
    to a line, are the No. the page's table shows for it, for the refusal to name a repeated item by; a
    line without one is counted from the top of its group as edited. Raises BudgetError."""
    originals = plan["line"]
    edit = base_edit(plan)
    if classes is not None:
        edit["class"] = classes
    edit["notes"] = list(notes or [])
    edit["line"] = lines = list(lines)
    # When a hand edit gave two lines one name, the name means the last typed one, as line_items reads
    # `covers`: only that line's rename or removal reaches what names it.
    named = {line["item"]: at for typed in (False, True) for at, line in enumerate(originals) if ("monthly" in line) == typed}
    renamed = {originals[origin]["item"]: line["item"] for origin, line in lines
               if origin is not None and named[originals[origin]["item"]] == origin and originals[origin]["item"] != line["item"]}
    kept_items = {originals[origin]["item"] for origin, _ in lines if origin is not None}
    items = [line["item"] for _, line in lines]

    def number_of(index: int) -> int:
        """The No. the page shows for a line, else its place in its group as edited."""
        if numbers and numbers[index] is not None:
            return numbers[index]
        return sum(1 for _, other in lines[:index + 1] if other["group"] == lines[index][1]["group"])

    for item in dict.fromkeys(items):
        if items.count(item) > 1:
            at = [f"{line['group']}, line {number_of(index)}" for index, (_, line) in enumerate(lines) if line["item"] == item]
            count = {2: "Two", 3: "Three"}.get(len(at), str(len(at)))
            where = f"in {at[0]} and in {at[1]}" if len(at) == 2 else f"in {', in '.join(at[:-1])} and in {at[-1]}"
            raise BudgetError(f"{count} lines are called {item} ({where}): a line item can't share its name with "
                              "another line")
    taking: dict[str, str] = {}
    for _, line in lines:
        source = line.get("from")
        if source in taking and source != "commuter_benefit":  # as load: each of those covers a line of its own
            raise BudgetError(f"{taking[source]} and {line['item']} both take {source}: a calculated source can be "
                              "taken by one line only")
        if source:
            taking[source] = line["item"]
    if "surplus" not in taking:
        raise BudgetError("The surplus line can't be removed: it takes whatever gross pay the other lines leave")
    for index, (origin, line) in enumerate(lines):
        if line.get("from") == "commuter_benefit":
            covers = stored_text(line["covers"], [original["item"] for original in originals])
            covers = renamed.get(covers, covers)
            if covers not in items:
                was_there = any(original["item"] == covers for original in originals)
                raise BudgetError(f"{covers} can't be removed while {line['item']} covers it: remove or change "
                                  f"{line['item']} first" if was_there else f"{line['item']}: choose the line it covers")
            if covers == line["item"]:
                raise BudgetError(f"{line['item']} can't cover itself")
            if any(other["item"] == covers and "monthly" not in other for _, other in lines):
                raise BudgetError(f"{line['item']} can't cover {covers}, which is a calculated line: choose a typed line")
            lines[index] = (origin, {**line, "covers": covers})
    typed = {line["item"] for _, line in lines if "monthly" in line}
    adjustments, gone = [], []
    for origin, adjustment in enumerate(adjustments_of(plan)):
        item = adjustment["item"]
        if item not in kept_items:
            gone.append(item)
            continue
        item = renamed.get(item, item)
        if item not in typed:
            raise BudgetError(f"{item} has adjustments, which a calculated line can't take: remove them first")
        adjustments.append((origin, {**adjustment, "item": item}))
    if gone:
        edit["notes"].append(adjustments_word(len(gone), len(set(gone))))
    edit["adjustment"] = adjustments
    return edit


# ---- Lines

def line_editor_rows(plan: dict, group: str) -> list[dict]:
    """The Lines editor's rows for one group: No., line item, group, class, source, Now (the usual
    month as the Budget tab shows it), Monthly (a typed line's), Covers (the commuter benefit's),
    Compared with, Saving, notes, Remove, and `at`, the line's place in the file, which the table keeps hidden."""
    now = line_items(plan)["monthly"]
    rows = []
    for at in [index for index, line in enumerate(plan["line"]) if line["group"] == group]:
        line = plan["line"][at]
        rows.append({"no": len(rows) + 1, "item": line["item"], "group": group, "class": line["class"],
                     "source": line.get("from", TYPED), "now": float(now[at]), "monthly": line.get("monthly"),
                     "covers": line.get("covers"), "category": line_category(line),
                     "saving": line["class"] == "Surplus" or counts_as_saving(line), "note": line.get("note", ""),
                     "remove": False, "at": at})
    return rows


def row_line(row: dict, original: dict, group: str, names: list[str], label: str) -> dict:
    """One Lines row as a line: its class, source, amount, covers, category, saving and note. Raises BudgetError."""
    item = stored_text(row.get("item"), [original["item"]] if original else [])
    if not item:
        raise BudgetError(f"{label}: each line needs a line item")
    if row.get("class") not in names:
        raise BudgetError(f"{item}: class must be one of {', '.join(names)}")
    line = {**original, "group": group, "item": item, "class": row["class"]}
    was = original.get("from")
    source = cell_text(row.get("source")) or was or TYPED
    monthly = row.get("monthly")
    if source == TYPED:
        if missing(monthly):
            raise BudgetError(f"{item}: type its monthly amount" + (" (Now shows what it comes to)" if was else ""))
        if monthly < 0:
            raise BudgetError(f"{item}: the monthly amount is zero or more")
        line["monthly"] = plain_number(monthly)
        line.pop("from", None)
        line.pop("covers", None)
    elif source in CALCULATED:
        if source == "surplus" and was != "surplus":
            raise BudgetError(f"{item}: only the surplus line takes the surplus")
        if was == "surplus" and source != "surplus":
            raise BudgetError(f"{item} is the surplus line, which can't be given another source")
        if was and not missing(monthly):
            raise BudgetError(f"{item} is calculated, so it takes no monthly amount: its inputs are on Assumptions & taxes")
        line.pop("monthly", None)
        line["from"] = source
        if source == "commuter_benefit":
            covers = cell_text(row.get("covers"))
            if not covers:
                raise BudgetError(f"{item}: choose the line it covers")
            line["covers"] = covers
        else:
            line.pop("covers", None)
    else:
        raise BudgetError(f"{item}: source must be {TYPED} or one of {', '.join(CALCULATED)}")
    note = stored_text(row.get("note"), [original.get("note", "")])
    if note:
        line["note"] = note
    else:
        line.pop("note", None)
    category = cell_text(row.get("category")) or None
    if "category" in original or category != DEFAULT_CATEGORIES.get(item):
        line["category"] = category or ""
    tick = row.get("saving")
    if row["class"] == "Surplus":
        line.pop("saving", None)
    elif original and original["class"] != "Surplus":
        before = counts_as_saving(original)
        counts = before if missing(tick) else ticked(tick)
        if group != original["group"] or counts != before:
            apply_saving(line, counts)
    else:  # a new line, or one that was in the Surplus class, whose saving tick meant nothing
        apply_saving(line, ticked(tick) if not original and not missing(tick) else group in SAVING_GROUPS)
    return line


def edited_group_lines(plan: dict, group: str, rows: list[dict]) -> dict:
    """The Lines editor's rows for one group as an edit. Rows are sorted by their No.; a line's Group
    cell moves it to the end of another existing group; a new row joins the group at its end (before
    the surplus line when it is there); a ticked Remove removes a line and its adjustments."""
    lines, names, groups = plan["line"], class_names(plan), group_names(plan)
    if group not in groups:
        raise BudgetError(f"{group} isn't a group in budget.toml")
    positions = [index for index, line in enumerate(lines) if line["group"] == group]
    was = {at: number for number, at in enumerate(positions, start=1)}
    sortable, loose, moved, seen = [], [], [], set()
    place: dict[str, int] = {}
    shown = {}  # id of a line -> the No. its table shows: the file's place in its group, or the row's No. cell
    for line in lines:
        place[line["group"]] = place.get(line["group"], 0) + 1
        shown[id(line)] = place[line["group"]]
    for number, row in enumerate(rows, start=1):
        at = None if missing(row.get("at")) else int(row["at"])
        if at is not None and at not in was:
            raise BudgetError("This table doesn't match budget.toml's lines any more: look them over and try again.")
        if at is not None:
            seen.add(at)
        original = lines[at] if at is not None else {}
        if ticked(row.get("remove")):
            continue
        if at is None and row_untouched(row, ("at",)):
            continue  # a row with nothing in it, not even its defaults
        label = cell_text(row.get("item")) or f"Row {number}"
        target = stored_text(row.get("group"), groups) or group
        if target not in groups:
            raise BudgetError(f"{label}: {target} isn't a group; add it in Groups first")
        entry = (at, row_line(row, original, target, names, label))
        shown[id(entry[1])] = number if missing(row.get("no")) else int(row["no"])
        if target != group:
            moved.append((target, entry))
        elif at is None and missing(row.get("no")):
            loose.append(entry)
        else:
            sortable.append((number_or_none(row.get("no")), was.get(at), entry))
    sortable += [(float(was[at]), was[at], (at, lines[at])) for at in positions if at not in seen]
    in_order, loose_new = ordered(sortable)
    sequence = with_loose_last(in_order, [*loose_new, *loose])
    result = list(enumerate(lines))
    for slot, entry in zip(positions, [*sequence, *[None] * (len(positions) - len(sequence))]):
        result[slot] = entry
    result = [entry for entry in result if entry is not None]
    extra = sequence[len(positions):]
    for entry in extra:
        result = add_to_group(result, group, entry)
    for target, entry in moved:
        result = add_to_group(result, target, entry)
    return build_edit(plan, result, numbers=[shown.get(id(line)) for _, line in result])


# ---- Groups and the starter set

def group_rows(plan: dict) -> list[dict]:
    """The Groups editor's rows: No., Group, Lines (a count), Remove, and `was`, the name it started with."""
    counts = {group: sum(line["group"] == group for line in plan["line"]) for group in group_names(plan)}
    return [{"no": number, "group": group, "lines": count, "remove": False, "was": group}
            for number, (group, count) in enumerate(counts.items(), start=1)]


def starter_missing(plan: dict) -> list[dict]:
    """What budget.example.toml has that the file doesn't, to offer back: each a dict with its
    `label`, `group` and the starter `items` it brings. A line is missing when its item name is free
    and, if it is calculated, no line already has its `from`. A line is listed as "Gifts & donations
    (Lifestyle)"; a starter group whose name the file no longer has is offered whole, "Lifestyle (6 lines)"."""
    example = load(BUDGET_EXAMPLE)
    sources = sources_taken(plan)
    items = {line["item"] for line in plan["line"]}
    absent = [line for line in example["line"]
              if line["item"] not in items and ("from" not in line or line["from"] not in sources)]
    have = set(group_names(plan))
    offered = []
    for group in dict.fromkeys(line["group"] for line in example["line"]):
        here = [line["item"] for line in absent if line["group"] == group]
        if group in have:
            offered += [{"label": f"{item} ({group})", "group": group, "items": [item]} for item in here]
        elif here:
            offered.append({"label": f"{group} ({len(here)} line{'s' * (len(here) != 1)})", "group": group, "items": here})
    return offered


def add_back_lines(plan: dict, result: list, classes: list, labels: list[str]) -> tuple[list, list, list[str]]:
    """The entries and classes with starter lines added back. A line takes the example's group, class,
    source, `covers` and note, and comes back at $0 if typed; a missing class is added back too, before
    Surplus; the commuter benefit brings the line it covers when that is missing. A line goes at the end
    of its group, or with a group of its own just before the surplus line's group."""
    offered = {entry["label"]: entry for entry in starter_missing(plan)}
    unknown = [label for label in labels if label not in offered]
    if unknown:
        raise BudgetError(f"{', '.join(unknown)} isn't in the starter set, or is already in your budget")
    example = load(BUDGET_EXAMPLE)
    by_item = {line["item"]: line for line in example["line"]}
    order = [line["item"] for line in example["line"]]
    wanted = [item for label in labels for item in offered[label]["items"]]
    have = {line["item"] for _, line in result}
    for item in list(wanted):
        covers = by_item[item].get("covers")
        if covers and covers not in have and covers not in wanted:
            wanted.append(covers)
    new_groups, typed = [], []
    for item in sorted(dict.fromkeys(wanted), key=order.index):
        starter = by_item[item]
        line = {key: starter[key] for key in ("group", "item", "class", "from", "covers", "note") if key in starter}
        if "from" not in starter:
            line["monthly"] = 0
            typed.append(item)
        if starter["class"] not in [values["name"] for _, values in classes]:
            surplus_at = next(index for index, (_, values) in enumerate(classes) if values["name"] == "Surplus")
            classes = [*classes[:surplus_at], (None, {"name": starter["class"]}), *classes[surplus_at:]]
        if line["group"] in {existing["group"] for _, existing in result}:
            result = add_to_group(result, line["group"], (None, line))
        else:
            new_groups.append((None, line))
    if new_groups:
        result = add_group_before_surplus(result, new_groups)
    notes = [f"Added back at $0: {', '.join(typed)}."] if typed else []
    return result, classes, notes


def edited_groups(plan: dict, rows: list[dict], delete_lines: bool = False, new_group: dict | None = None,
                  starter: list[str] = ()) -> dict:
    """The Groups editor as an edit: rows sorted by No., a renamed group's lines taking its name, a
    removed group's lines (and their adjustments) going, which needs `delete_lines`; and optionally a
    new group (group, item, class, monthly) and starter lines added back. A group is never empty, and
    the one holding the surplus line stays."""
    lines, names, groups = plan["line"], class_names(plan), group_names(plan)
    surplus_group = next(line["group"] for line in lines if line.get("from") == "surplus")
    count = {group: sum(line["group"] == group for line in lines) for group in groups}
    renames, sortable, gone, seen = {}, [], set(), set()
    for row in rows:
        was = stored_text(row.get("was"), groups)
        if not was or was not in groups:
            if any(cell_text(row.get(key)) for key in ("group", "was")):
                raise BudgetError("A new group is added under the table: it needs a name and its first line")
            continue
        seen.add(was)
        name = stored_text(row.get("group"), [was])
        if not name:
            raise BudgetError(f"{was}: a group needs a name")
        if ticked(row.get("remove")):
            if was == surplus_group:
                raise BudgetError(f"{was} holds the surplus line, so it can't be removed: that line takes whatever "
                                  "gross pay the others leave")
            if not delete_lines:
                raise BudgetError(f"{was} has {count[was]} line{'s' * (count[was] != 1)}: tick Delete the lines of "
                                  "removed groups to remove it")
            gone.add(was)
            continue
        renames[was] = name
        sortable.append((number_or_none(row.get("no")), groups.index(was) + 1, was))
    sortable += [(float(groups.index(group) + 1), groups.index(group) + 1, group) for group in groups if group not in seen]
    for name in dict.fromkeys(renames.values()):
        if list(renames.values()).count(name) > 1:
            raise BudgetError(f"Two groups can't share the name {name}")
    in_order, _ = ordered(sortable)
    if in_order == [group for group in groups if group not in gone]:
        result = [(index, line) for index, line in enumerate(lines) if line["group"] not in gone]
    else:
        result = [(index, line) for group in in_order for index, line in enumerate(lines) if line["group"] == group]
    moved = []
    for origin, line in result:
        new = renames.get(line["group"], line["group"])
        if new != line["group"]:
            line = {**line, "group": new}
            if line["class"] != "Surplus":
                apply_saving(line, counts_as_saving(lines[origin]))
        moved.append((origin, line))
    result, classes, notes = moved, base_edit(plan)["class"], []
    if new_group is not None:
        group, item = cell_text(new_group.get("group")), cell_text(new_group.get("item"))
        if not group or not item:
            raise BudgetError("A new group needs a name and its first line's item")
        if group in {line["group"].strip() for _, line in result}:
            raise BudgetError(f"There is already a group called {group}")
        if new_group.get("class") not in names:
            raise BudgetError(f"{item}: class must be one of {', '.join(names)}")
        if missing(new_group.get("monthly")) or new_group["monthly"] < 0:
            raise BudgetError(f"{item}: type its monthly amount, zero or more")
        line = {"group": group, "item": item, "class": new_group["class"], "monthly": plain_number(new_group["monthly"])}
        result = add_group_before_surplus(result, [(None, line)])
    if starter:
        result, classes, notes = add_back_lines(plan, result, classes, list(starter))
    removed = [line["item"] for line in lines if line["group"] in gone]
    if removed:
        notes.append(f"{len(removed)} line{'s' * (len(removed) != 1)} went with {'their group' if len(gone) == 1 else 'their groups'}.")
    return build_edit(plan, result, classes, notes)


# ---- Adjustments

def month_numbers(value) -> list[int]:
    """Months as the editor's multiselect gives them (names, or numbers) as numbers from 1 to 12."""
    if missing(value) if not isinstance(value, (list, tuple)) else False:
        return []
    found = []
    for month in value:
        if isinstance(month, (int, float)) and not isinstance(month, bool) and float(month).is_integer():
            month = int(month)
        text = str(month).strip().lower()
        names = [name.lower() for name in MONTH_NAMES]
        if text in names:
            found.append(names.index(text) + 1)
        elif text[:3] in [name[:3] for name in names] and len(text) <= 3:
            found.append([name[:3] for name in names].index(text[:3]) + 1)
        elif text.isdigit() and 1 <= int(text) <= 12:
            found.append(int(text))
        else:
            raise BudgetError(f"{month} isn't a month")
    return sorted(set(found))


def adjustment_rows(plan: dict) -> list[dict]:
    """The Adjustments editor's rows, in file order: Line, Year (None for every year), Months (names),
    Change, Amount, Funding, Note, Remove, and `at`, the table's place in the file."""
    rows = []
    for at, adjustment in enumerate(adjustments_of(plan)):
        key = next(key for key in ("set", "add", "percent") if key in adjustment)
        rows.append({"line": adjustment["item"], "year": adjustment.get("year"),
                     "months": [MONTH_NAMES[month - 1] for month in adjustment["months"]],
                     "change": next(label for label, kind in CHANGES.items() if kind == key), "amount": adjustment[key],
                     "funding": next(label for label, kind in FUNDING_LABELS.items() if kind == adjustment.get("funding", "surplus")),
                     "note": adjustment.get("note", ""), "remove": False, "at": at})
    return rows


def edited_adjustments(plan: dict, rows: list[dict]) -> dict:
    """The Adjustments editor's rows as an edit: each row a [[adjustment]] (Set to $, Add $ or Change by
    %; funding written only when it is "year"), a new row left blank ignored, a ticked Remove removing one.
    The month rules are checked when the file is saved, naming the adjustment."""
    adjustments = adjustments_of(plan)
    typed = {line["item"] for line in plan["line"] if "monthly" in line}
    kept = []
    for number, row in enumerate(rows, start=1):
        at = None if missing(row.get("at")) else int(row["at"])
        if at is not None and at >= len(adjustments):
            raise BudgetError("This table doesn't match budget.toml's adjustments any more: look them over and try again.")
        original = adjustments[at] if at is not None else {}
        if ticked(row.get("remove")):
            continue
        item = stored_text(row.get("line"), sorted(typed))
        months = month_numbers(row.get("months"))
        if at is None and row_untouched(row, ("at",)):
            continue  # a row with nothing in it, not even its defaults
        label = f"Adjustment {number} ({item or 'no line'})"
        if not item:
            raise BudgetError(f"{label}: choose the line it changes")
        if item not in typed:
            raise BudgetError(f"{label}: {item} isn't a typed line; only a line with a monthly amount takes adjustments")
        if not months:
            raise BudgetError(f"{label}: choose at least one month")
        change = CHANGES.get(cell_text(row.get("change")))
        if change is None:
            raise BudgetError(f"{label}: choose Set to $, Add $ or Change by %")
        if missing(row.get("amount")):
            raise BudgetError(f"{label}: type the amount")
        funding = FUNDING_LABELS.get(cell_text(row.get("funding")) or "From surplus")
        if funding is None:
            raise BudgetError(f"{label}: choose From surplus or Keep the year's total")
        adjustment = {"item": item, "months": months, change: plain_number(row["amount"])}
        if not missing(row.get("year")):
            if float(row["year"]) != int(row["year"]):
                raise BudgetError(f"{label}: the year is a whole number, or empty for every year")
            adjustment["year"] = int(row["year"])
        if funding == "year" or original.get("funding") == "surplus" and funding == "surplus":
            adjustment["funding"] = funding
        note = stored_text(row.get("note"), [original.get("note", "")])
        if note:
            adjustment["note"] = note
        if original and sorted(original["months"]) == months:
            adjustment["months"] = original["months"]
        kept.append((at, adjustment))
    edit = base_edit(plan)
    edit["adjustment"] = kept
    return edit


# ---- Classes

def class_rows(plan: dict) -> list[dict]:
    """The Classes editor's rows: No., Class, Lines (a count), Remove, and `was`, the name it started with."""
    return [{"no": number, "class": name, "lines": sum(line["class"] == name for line in plan["line"]),
             "remove": False, "was": name} for number, name in enumerate(class_names(plan), start=1)]


def missing_classes(plan: dict) -> list[str]:
    """Necessary and Discretionary, when the file has dropped them: offered back under the table."""
    return [name for name in CLASSES[:2] if name not in class_names(plan)]


def edited_classes(plan: dict, rows: list[dict], restore: list[str] = ()) -> dict:
    """The Classes editor's rows as an edit: sorted by No., a renamed class renaming its lines'
    class, new rows added, Necessary or Discretionary restored. A class lines use can't be removed, and
    Surplus can't be renamed or removed."""
    names, lines = class_names(plan), plan["line"]
    kept, seen = [], set()
    for row in rows:
        was = stored_text(row.get("was"), names)
        name = stored_text(row.get("class"), [was])
        if was and was not in names:
            raise BudgetError("This table doesn't match budget.toml's classes any more: look them over and try again.")
        if not was and row_untouched(row, ("was",)):
            continue  # a row with nothing in it
        if was:
            seen.add(was)
        if ticked(row.get("remove")):
            if not was:
                continue
            if was == "Surplus":
                raise BudgetError("Surplus can't be removed: the summary's surplus row and your saving read it")
            using = [line["item"] for line in lines if line["class"] == was]
            if using:
                raise BudgetError(f"{was} is used by {', '.join(using)}: move those lines to another class first")
            continue
        if not name:
            raise BudgetError("Each class needs a name")
        if was == "Surplus" and name != "Surplus":
            raise BudgetError("Surplus can't be renamed: the summary's surplus row and your saving read it")
        kept.append((number_or_none(row.get("no")), names.index(was) + 1 if was else None, (was, name)))
    for was in names:
        if was not in seen:
            kept.append((float(names.index(was) + 1), names.index(was) + 1, (was, was)))
    in_order, loose = ordered(kept)
    final = [*in_order, *loose]
    for name in restore:
        if name not in missing_classes(plan):
            raise BudgetError(f"{name} isn't missing from your classes")
        at = next(index for index, (_, new) in enumerate(final) if new == "Surplus")
        final.insert(at, (None, name))
    new_names = [new.strip() for _, new in final]
    for name in dict.fromkeys(new_names):
        if new_names.count(name) > 1:
            raise BudgetError(f"Two classes can't share the name {name}")
    renamed = {was: new for was, new in final if was and was != new}
    classes = [(names.index(was) if was and plan.get("class") else None, {"name": new}) for was, new in final]
    result = [(index, {**line, "class": renamed.get(line["class"], line["class"])}) for index, line in enumerate(lines)]
    edit = build_edit(plan, result, classes)
    return edit


def print_summary(plan: dict) -> None:
    """The summary by class, as the top of the spreadsheet's Budget tab shows it."""
    split, _ = summary_by_class(plan, line_items(plan))
    for row in split.itertuples():
        label = row.label.replace("→", "->")  # not in the encoding Windows writes a file or a pipe in
        print(f"{label:<45} {row.monthly:>z12,.2f} a month  {row.share:>z6.1%}")


def main(argv: list[str] | None = None) -> int:
    """Check the live budget file and print the summary by class, or run the interview."""
    parser = argparse.ArgumentParser(description="Check the budget, or fill it in by answering questions.")
    parser.add_argument("--interview", action="store_true", help="ask for every amount and write budget.toml")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")  # nor may a name of yours be: it shows a "?" there
    path = budget_path()
    try:
        if args.interview:
            yours = path.exists()
            start = load(path if yours else BUDGET_EXAMPLE)
            before = path.read_bytes().decode("utf-8-sig") if yours else ""
            print(f"Defaults come from {'your ' + path.name if yours else 'the made-up example'}.")
            plan = interview(start)
            print()
            print_summary(plan)
            text = interview_text(before, start, plan) if yours else None
            if yours and text is None:
                print(f"\nYour {path.name} is laid out in a way the interview can't edit in place. Saving writes the "
                      "file anew:\nits comments and any fields of your own in it go. Answer n to leave it as it is.")
            if input(f"\nSave to {path}? [Y/n]: ").strip().lower() in ("n", "no"):
                print("Not saved.")
                return 1
            if yours and plan == start:
                print(f"Nothing changed, so {path} stays as it was.")
                return 0
            save(plan, path, text)
            print(f"Saved {path}. A page already open shows it on its next click or refresh.")
            return 0
        if not path.exists():
            print(f"No budget yet: run `uv run budget.py --interview`, or copy budget.example.toml to {path}.",
                  file=sys.stderr)
            return 1
        print_summary(load(path))
        return 0
    except BudgetError as error:
        print(error, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped; nothing saved.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
