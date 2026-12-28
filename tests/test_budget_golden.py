"""Golden figures for Phase 8: what main's budget code gave, before Phase 8 changed any code, on
budget.example.toml and on the tests' own made-up budget. With no adjustments, no [[class]] and no
`saving`, every figure and label must equal the recorded one exactly (==, never approximately).
budget_vs_actual is compared on CHECKED_MONTHS only.

tests/golden_budget.json was written by running compute_figures() on main (then for all 13 months). To see how, read
compute_figures; it uses only the functions main already had, so it runs on either side of the change.
"""

import json
import math
import tempfile
from contextlib import closing
from pathlib import Path

import budget
import config
import db
import queries
import test_budget
from test_budget import budget_file

GOLDEN = Path(__file__).resolve().parent / "golden_budget.json"

# The months budget_vs_actual is checked on: the first, a later one in that late-starting year, a new year,
# the one after the empty August, the last.
CHECKED_MONTHS = ("2025-11", "2025-12", "2026-01", "2026-09", "2026-12")

# Extra lines for the second plan: categories by name, by their own key, a subcategory and an opt-out.
EXTRA_LINES = [
    ("Food", "Groceries", "Necessary", "monthly = 300"),
    ("Food", "Bagel runs", "Discretionary", 'monthly = 40\ncategory = "dining"'),
    ("Housing", "Storage unit", "Necessary", 'monthly = 60\ncategory = "housing"'),
    ("Housing", "Rent buffer", "Necessary", 'monthly = 20\ncategory = ""'),
    ("Home", "Power", "Necessary", 'monthly = 100.5\ncategory = "utilities/electric"'),
    ("Lifestyle", "Gifts", "Discretionary", 'monthly = 33.33\ncategory = "shopping"'),
]


def frame_rows(frame) -> dict:
    """A frame as columns and rows of plain values, a missing value as None, floats untouched."""
    rows = [[None if isinstance(value, float) and math.isnan(value) else value for value in row]
            for row in frame.astype(object).values.tolist()]
    return {"columns": list(frame.columns), "rows": rows}


def spending_database(folder: Path) -> Path:
    """A database with two months of 2025 and every month of 2026 (except August), with spending in
    groceries, dining, transit, utilities (some as a subcategory), shopping, and a gas category no
    line budgets."""
    path = folder / "finance.db"
    rows = []
    for number, month in enumerate(["2025-11", "2025-12", *[f"2026-{m:02d}" for m in range(1, 13) if m != 8]]):
        for name, category, sub, base in [("a", "groceries", None, 310.0), ("b", "dining", None, 90.25),
                                          ("c", "transit", None, 38.0), ("d", "utilities", "utilities/electric", 61.1),
                                          ("e", "utilities", None, 20.0), ("f", "shopping", None, 45.5),
                                          ("g", "gas", None, 12.0), ("h", "housing", None, 1_500.0)]:
            rows.append((f"{name}{number}", "amex", f"{month}-10", -(base + number * 3.7), name.upper(), category, sub, month))
    with closing(db.connect(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, category, subcategory, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'test')", rows)
    return path


def plan_figures(plan: dict, database: Path) -> dict:
    """Every figure the spec names, for one loaded plan."""
    lines = budget.line_items(plan)
    split, pay = budget.summary_by_class(plan, lines)
    gross = plan["income"]["salary"] / 12
    figures = {
        "line_items": frame_rows(lines),
        "summary_by_class": frame_rows(split),
        "pay_and_saving": frame_rows(pay),
        "summary_by_group": frame_rows(budget.summary_by_group(lines, gross)),
        "tax_calculation": budget.tax_calculation(plan),
        "budget_by_category": frame_rows(budget.budget_by_category(plan)),
        "budget_vs_actual": {},
    }
    for month in CHECKED_MONTHS:
        frame, first = queries.budget_vs_actual(plan, month, database)
        figures["budget_vs_actual"][month] = {"first": first, **frame_rows(frame)}
    return figures


def compute_figures() -> dict:
    """The figures for the example and for the tests' budget with extra lines. Uses only what main
    had, so it can be run on main to record them. The caller points config at a temporary folder."""
    config.SUBCATEGORIES["utilities"] = ["electric"]
    try:
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            database = spending_database(folder)
            plain = budget_file(folder)
            lines_text = [*test_budget.LINES[:-1], *EXTRA_LINES, test_budget.LINES[-1]]
            fuller_folder = folder / "fuller"
            fuller_folder.mkdir()
            fuller = budget_file(fuller_folder, lines_text)
            return {name: plan_figures(budget.load(path), database)
                    for name, path in {"example": budget.BUDGET_EXAMPLE, "tests": plain, "tests_fuller": fuller}.items()}
    finally:
        config.SUBCATEGORIES.pop("utilities", None)


def test_the_figures_match_the_ones_recorded_from_main_exactly(monkeypatch):
    monkeypatch.setattr(config, "SUBCATEGORIES", {})
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    now = json.loads(json.dumps(compute_figures()))  # through JSON, so both sides are plain values
    assert set(now) == set(recorded)
    for name in recorded:
        for figure in recorded[name]:
            expected = recorded[name][figure]
            if figure == "budget_vs_actual":
                expected = {month: expected[month] for month in CHECKED_MONTHS}
            assert now[name][figure] == expected, (name, figure)
