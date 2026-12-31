"""Every number on the page, computed from the transactions table, and for the Net worth tab from
the balances table too. See docs/spec.md, Measures and Net worth.

Each function opens its own connection (Streamlit serves sessions on separate threads) and returns
a number, a dict or a DataFrame. Nothing else in the app computes money. Sums are rounded to cents
before they are compared or shown.
"""

from __future__ import annotations

import bisect
import calendar
import re
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

import budget
import categorize
import config
import db
import receipts
from load import POSITIONS, normalize

CAP_LABELS = {"401k": "401(k)", "roth": "Roth IRA", "hsa": "HSA"}
# A reading this many days from a month's last day stands for that month end: the monthly routine
# downloads positions on the first weekend, a few days after the month ends.
READING_WINDOW_DAYS = 7
# Payroll contributions and employer money: with transfers, and pay or bills in the account itself, the
# money into (or out of) an investment account that isn't the market's doing (see from_outside).
MONEY_IN_CATEGORIES = {"retirement", "employer_match"}
# `investment` rows that swap cash for a holding or back, whatever else the holding's name says.
HOLDING_SWAPS = ["YOU BOUGHT", "YOU SOLD", "REINVESTMENT", "REDEMPTION PAYOUT"]
# `investment` rows that are never income, also when the fund's name has DIVIDEND or INTEREST in it.
NOT_INCOME = [*HOLDING_SWAPS, "CHANGE IN MARKET VALUE", "REVENUE CREDIT"]

# Brokerage legs whose partner is a cash or credit account: new money into brokerage, or money taken
# back out. A move from one investment account to another (between the two brokerages, or from a
# brokerage into the Roth) is neutral, so it never counts.
INFLOW_SQL = """
SELECT leg.month, leg.amount
FROM transactions AS leg
JOIN accounts AS account ON account.name = leg.account
JOIN transactions AS partner ON partner.id = leg.transfer_id
JOIN accounts AS partner_account ON partner_account.name = partner.account
WHERE account.kind = 'brokerage' AND partner_account.kind IN ('cash', 'credit')
"""


class MissingCapsError(Exception):
    """config.CAPS has no row for the selected year."""


def read(sql: str, parameters: tuple = (), db_path: Path | None = None) -> pd.DataFrame:
    """Run one query on a fresh connection."""
    with closing(db.connect(db_path)) as connection:
        return pd.read_sql_query(sql, connection, params=parameters)


def cents(value: float) -> float:
    """A sum rounded to cents, never -0.0."""
    return round(float(value), 2) + 0.0


def money(value: float) -> str:
    """Whole dollars: "$1,850", "-$500", and "$0" for less than half a dollar either way."""
    dollars = f"${abs(value):,.0f}"
    return f"-{dollars}" if value < 0 and dollars != "$0" else dollars


def plain_markdown(text: str) -> str:
    """Text from a file (a bank's description, a memo) as Streamlit's markdown shows it: as typed.
    Without this, ![x](https://...) in a memo makes the browser fetch that address, and $...$,
    :emoji: and [text](link) are read as markup."""
    return re.sub(r"([\\`*_\[\]()#!|~<>$&:])", r"\\\1", str(text))


def upload_name(file_name: str) -> str:
    """An imported file's name for the page: as typed, without the time stamp it was saved under."""
    return plain_markdown(re.sub(r"^\d{8}-\d{6}_", "", file_name))


def import_words(result: dict, today: date, newest: date | None = None) -> str:
    """What a file that imported whole did, for its box: that it worked and what it held, or that all of it was
    here already. `newest` is the day of the newest positions here: a file from that day, once it is two days old,
    also says where newer values come from (a server's clock can be a day ahead of yours)."""
    name = upload_name(result["file"])
    if not result["rows_read"]:
        return f"**Nothing to import.** {name} has no rows in it."
    known = result["rows_new"] == 0
    start = "**Already imported.**" if known and not result.get("kept") else "**Imported.**"
    if result["institution"] == POSITIONS:
        day = date.fromisoformat(result["as_of"])
        words = (f"{start} {name}: Fidelity positions, {result['accounts']} account{'s' * (result['accounts'] != 1)} "
                 f"as of {day:%b} {day.day}.")
        if result.get("kept"):
            some = f" for {result['kept']} of them" if result["kept"] < result["accounts"] else ""
            return f"{words} Your own balance of that day stays{some}."
        if not known or result.get("unread"):  # an account whose value couldn't be read isn't in
            return words
        words += " Every account in it is set up, and the account totals were here already."
        if newest and newest > day:
            return f"{words} The newest positions here are from {newest:%b} {newest.day}."
        if (today - day).days > 1:
            return f"{words} For newer values, download the positions at Fidelity again and upload that file."
        return words
    rows = f"{result['rows_read']} row{'s' * (result['rows_read'] != 1)}"
    return f"{start} {name}: {rows}, {'none' if known else result['rows_new']} new."


def feed_words(results: list[dict]) -> str:
    """One line for all the bank feed files of an import: "Bank feeds: 3 accounts, 12 new rows"."""
    accounts = len({result["feed"] for result in results if result["feed"]})
    new = sum(result["rows_new"] for result in results)
    return f"Bank feeds: {accounts} account{'s' * (accounts != 1)}, {new or 'no'} new row{'s' * (new != 1)}"


def money_cents(value: float) -> str:
    """Dollars and cents, for one row where the cents matter: "$9.49", "-$0.40"."""
    return f"-${-value:,.2f}" if round(value, 2) < 0 else f"${abs(value):,.2f}"


def signed_money(value: float) -> str:
    """Whole dollars with a plus on gains: "+$1,850", "$0", "-$500"."""
    return f"+{money(value)}" if value > 0 and money(value) != "$0" else money(value)


def month_label(month: str) -> str:
    """ "2026-10" becomes "October 2026"."""
    year, number = month.split("-")
    return f"{calendar.month_name[int(number)]} {year}"


def months(db_path: Path | None = None) -> list[str]:
    """Every month with data, oldest first."""
    return read("SELECT DISTINCT month FROM transactions ORDER BY month", db_path=db_path)["month"].tolist()


def default_month(today: date | None = None, db_path: Path | None = None) -> str | None:
    """The latest month with data before the current calendar month, since overlapping exports leave
    the newest month partial; the latest month with data if there is none before; None if empty."""
    available = months(db_path)
    if not available:
        return None
    current = (today or date.today()).strftime("%Y-%m")
    earlier = [month for month in available if month < current]
    return earlier[-1] if earlier else available[-1]


def contributions(cap_key: str, month: str, db_path: Path | None = None) -> float:
    """Measured contributions toward one cap for the month's tax year, through the end of the month.

    A row's tax year is its calendar year, minus one when it is marked as a prior-year contribution.
    """
    rows = read(
        "SELECT t.date, t.amount, t.description FROM transactions AS t JOIN accounts AS a ON a.name = t.account"
        " WHERE t.category = 'retirement' AND a.cap_key = ? AND t.month <= ?",
        (cap_key, month),
        db_path,
    )
    if rows.empty:
        return 0.0
    marker = normalize(config.PRIOR_YEAR_MARKER)
    prior_year = rows["description"].map(lambda text: marker in normalize(text)).astype(int)
    tax_year = rows["date"].str[:4].astype(int) - prior_year
    return cents(rows.loc[tax_year == int(month[:4]), "amount"].sum())


def cap_status(month: str, db_path: Path | None = None) -> pd.DataFrame:
    """One row per cap: contributions so far, the cap, the pace marker, whether it is behind, whether
    it is only planned, how far short of pace it is, and how far over the cap it is. Raises
    MissingCapsError for a year without caps.

    Behind means more than one contribution short of a straight-line pace, so two-paycheck months
    and deposits that post a few days late don't count; a planned cap is never behind. Only caps
    you have an account for, or plan, are listed: someone with no HSA is never behind on one.
    """
    year, number = int(month[:4]), int(month[5:7])
    if year not in config.CAPS:
        raise MissingCapsError(f"No verdict for this month: config.py has no caps for {year}. Add a {year} row to CAPS to get one.")
    tracked = {spec["cap_key"] for spec in config.ACCOUNTS.values() if spec.get("cap_key")} | config.PLANNED_CAPS
    rows = []
    for cap_key, cap in config.CAPS[year].items():
        if cap_key not in tracked:
            continue
        pace = cents(cap * number / 12)
        planned = cap_key in config.PLANNED_CAPS
        so_far = pace if planned else contributions(cap_key, month, db_path)
        slack_line = cents(pace - cap / config.CONTRIBUTIONS_PER_YEAR[cap_key])
        behind = not planned and so_far < slack_line
        rows.append({
            "cap_key": cap_key,
            "label": CAP_LABELS.get(cap_key, cap_key),
            "contributions": so_far,
            "cap": cap,
            "pace": pace,
            "behind": behind,
            "planned": planned,
            "short": cents(pace - so_far) if behind else 0.0,
            "over": cents(so_far - cap) if so_far > cap else 0.0,  # an excess contribution to withdraw
        })
    return pd.DataFrame(rows, columns=["cap_key", "label", "contributions", "cap", "pace", "behind", "planned",
                                       "short", "over"])


def brokerage_inflow_by_month(db_path: Path | None = None) -> pd.Series:
    """Net money into brokerage from your other accounts, by month (withdrawals count negative)."""
    rows = read(INFLOW_SQL, db_path=db_path)
    return rows.groupby("month")["amount"].sum().round(2)


# verdict, brokerage_year_to_date and trend take the inflow series and the income and spending
# table as keyword arguments, so the page can compute each once per render and share it.


def verdict(month: str, db_path: Path | None = None, *, inflow_by_month: pd.Series | None = None,
            totals: pd.DataFrame | None = None) -> dict:
    """The banner: green when brokerage inflow is above zero, no cap is behind pace and the month
    isn't short; red otherwise. Without a brokerage account, brokerage inflow is left out of both
    the color and the text, which says what was left after spending instead.

    "Short" is how much the month's spending beat its income, and is left off when spending didn't.
    The text also names any cap behind pace or over the cap. The cap rows come back too, under "caps".
    """
    if inflow_by_month is None:
        inflow_by_month = brokerage_inflow_by_month(db_path)
    if totals is None:
        totals = income_and_spending(db_path)
    inflow = cents(inflow_by_month.get(month, 0.0))
    caps = cap_status(month, db_path)
    income, spending = (totals.loc[month].tolist() if month in totals.index else (0.0, 0.0))
    short = max(cents(spending - income), 0.0)
    has_brokerage = any(spec["kind"] == "brokerage" for spec in config.ACCOUNTS.values())
    if has_brokerage:
        text = f"{month_label(month)}: {signed_money(inflow)} to brokerage"
        if short > 0:
            text += f", {money(short)} short"
    elif short > 0:
        text = f"{month_label(month)}: {money(short)} short"
    else:
        text = f"{month_label(month)}: {signed_money(cents(income - spending))} left after spending"
    behind = caps.loc[caps["behind"], "label"].tolist()
    if behind:
        text += f" · {' and '.join(behind)} behind pace"
    for row in caps[caps["over"] > 0].itertuples():
        text += f" · {row.label} over the cap by {money(row.over)}"
    green = bool((inflow > 0 or not has_brokerage) and not caps["behind"].any() and short == 0)
    return {"green": green, "inflow": inflow, "income": income, "spending": spending, "short": short, "text": text,
            "caps": caps}


def brokerage_year_to_date(month: str, db_path: Path | None = None, *,
                           inflow_by_month: pd.Series | None = None) -> tuple[float, pd.DataFrame]:
    """Brokerage inflow from January through the month: the total, and a row per month."""
    by_month = brokerage_inflow_by_month(db_path) if inflow_by_month is None else inflow_by_month
    year, number = month[:4], int(month[5:7])
    so_far = [f"{year}-{n:02d}" for n in range(1, number + 1)]
    frame = pd.DataFrame({"month": so_far, "inflow": [cents(by_month.get(m, 0.0)) for m in so_far]})
    return cents(frame["inflow"].sum()), frame


def spending_by_category(month: str, db_path: Path | None = None) -> pd.DataFrame:
    """Category, amount spent and share of spending for one month, largest first.

    Amounts are net, so a refund reduces the category it belongs to. Shares are of what the
    categories that spent money spent; a category that nets to a refund has no share (NaN).
    """
    placeholders = ",".join("?" for _ in config.SPENDING_CATEGORIES)
    rows = read(
        f"SELECT parent AS category, -SUM(amount) AS amount FROM transaction_lines"
        f" WHERE month = ? AND parent IN ({placeholders}) GROUP BY parent",
        (month, *config.SPENDING_CATEGORIES),
        db_path,
    )
    rows["amount"] = rows["amount"].round(2) + 0.0
    rows = rows[rows["amount"] != 0].sort_values(["amount", "category"], ascending=[False, True]).reset_index(drop=True)
    spent = rows["amount"].where(rows["amount"] > 0)
    rows["share"] = spent / spent.sum() if spent.sum() > 0 else float("nan")
    return rows


def spending_between(first: str, last: str, db_path: Path | None = None) -> pd.Series:
    """Net spending per top-level spending category over the months first through last, as positive
    amounts; a subcategory's spending counts toward its parent."""
    placeholders = ",".join("?" for _ in config.SPENDING_CATEGORIES)
    rows = read(
        f"SELECT parent AS category, -SUM(amount) AS spent FROM transaction_lines"
        f" WHERE month BETWEEN ? AND ? AND parent IN ({placeholders}) GROUP BY parent",
        (first, last, *config.SPENDING_CATEGORIES),
        db_path,
    )
    return rows.set_index("category")["spent"].round(2) + 0.0


def subcategory_spending(first: str, last: str, db_path: Path | None = None) -> pd.Series:
    """Net spending per subcategory (parent/child) over the months first through last, as positive
    amounts, and per parent for its lines no subcategory took (indexed by the parent's own name)."""
    placeholders = ",".join("?" for _ in config.SPENDING_CATEGORIES)
    rows = read(
        f"SELECT category, -SUM(amount) AS spent FROM transaction_lines"
        f" WHERE month BETWEEN ? AND ? AND parent IN ({placeholders}) GROUP BY category",
        (first, last, *config.SPENDING_CATEGORIES),
        db_path,
    )
    return rows.set_index("category")["spent"].round(2) + 0.0


def year_start(month: str, db_path: Path | None = None) -> str:
    """The first month with data in the month's year, so a year that started before the first export
    isn't counted as months of spending nothing."""
    same_year = [candidate for candidate in months(db_path) if candidate[:4] == month[:4] and candidate <= month]
    return same_year[0] if same_year else month


def budget_vs_actual(plan: dict, month: str, db_path: Path | None = None) -> tuple[pd.DataFrame, str]:
    """Budget against spending per category: for the month, and year to date from the year's first
    month with data. Differences are budget minus spent, so positive is under budget. Returns the
    table, with a total row last, and the year-to-date start month. A category's budget for a month is
    its lines' amounts in that month, adjustments included (budget.budget_for_months); one no
    adjustment touches is its monthly budget x the months counted, and rows keep the order of the
    usual month's budget."""
    first = year_start(month, db_path)
    counted = int(month[5:7]) - int(first[5:7]) + 1
    by_name = budget.budget_by_category(plan)  # a line may name a subcategory
    by_name["parent"] = by_name["category"].map(config.parent)
    planned = (by_name.groupby("parent", sort=False)
               .agg(monthly=("monthly", "sum"), lines=("lines", lambda lines: ", ".join(lines)))
               .sort_values("monthly", ascending=False, kind="stable"))
    sub_planned = by_name[by_name["category"].str.contains(config.SUB, regex=False)].set_index("category")
    year, month_number, first_number = int(month[:4]), int(month[5:7]), int(first[5:7])
    in_month = budget.budget_for_months(plan, year, month_number, month_number).set_index("category")
    to_date = budget.budget_for_months(plan, year, first_number, month_number).set_index("category")

    def parent_budget(span: pd.DataFrame, name: str, months: int) -> float:
        """A top-level category's budget over a span: its monthly budget x months when no line of it
        (or of its subcategories) is touched, otherwise the sum of its lines' months."""
        members = span[span.index.map(config.parent) == name]
        if members["touched"].any():
            return members["budget"].sum()
        return planned["monthly"].get(name, 0.0) * months

    def own_budget(span: pd.DataFrame, name: str) -> float:
        """A subcategory's budget over a span, 0 where no line is compared with it."""
        return span["budget"].get(name, 0.0)

    spent, spent_ytd = spending_between(month, month, db_path), spending_between(first, month, db_path)
    sub_spent, sub_ytd = subcategory_spending(month, month, db_path), subcategory_spending(first, month, db_path)
    extra = [name for name in config.SPENDING_CATEGORIES
             if name not in planned.index and (spent.get(name, 0) or spent_ytd.get(name, 0))]
    rows = []
    for name in [*planned.index, *extra]:
        rows.append({
            "category": name, "lines": planned["lines"].get(name, "(no budget line)"),
            "budget": parent_budget(in_month, name, 1), "spent": spent.get(name, 0.0),
            "ytd_budget": parent_budget(to_date, name, counted), "ytd_spent": spent_ytd.get(name, 0.0),
        })
        # Its subcategories under it, where one is budgeted or spent: a detail of the parent's
        # figures, never added to the total a second time.
        for sub in config.named([name], config.SUBCATEGORIES)[1:]:
            sub_monthly = sub_planned["monthly"].get(sub, 0.0)
            if sub_monthly or own_budget(to_date, sub) or sub_spent.get(sub, 0) or sub_ytd.get(sub, 0):
                rows.append({
                    "category": sub, "lines": sub_planned["lines"].get(sub, ""),
                    "budget": own_budget(in_month, sub), "spent": sub_spent.get(sub, 0.0),
                    "ytd_budget": own_budget(to_date, sub), "ytd_spent": sub_ytd.get(sub, 0.0),
                })
    frame = pd.DataFrame(rows, columns=["category", "lines", "budget", "spent", "ytd_budget", "ytd_spent"])
    top = ~frame["category"].str.contains(config.SUB, regex=False)
    totals = frame.loc[top, ["budget", "spent", "ytd_budget", "ytd_spent"]].sum()
    frame.loc[len(frame)] = {"category": "Total", "lines": "", **totals}
    for column in ("budget", "spent", "ytd_budget", "ytd_spent"):
        frame[column] = frame[column].astype(float).round(2) + 0.0
    frame["difference"] = (frame["budget"] - frame["spent"]).round(2) + 0.0
    frame["ytd_difference"] = (frame["ytd_budget"] - frame["ytd_spent"]).round(2) + 0.0
    return frame, first


def line_items(month: str, category: str, limit: int = 10, db_path: Path | None = None) -> pd.DataFrame:
    """The month's biggest lines in one top-level category, largest spend first: date, description,
    account and amount spent (a refund shows as negative), with the row's id, its line, the line's
    own category (a subcategory where it has one), its memo, whether it comes from a split, and its
    source (splits, receipt or rules). An itemized row shows as its lines in this category."""
    rows = read(
        "SELECT id, line, date, description, account, category, memo, source = 'splits' AS itemized, source,"
        " -amount AS spent FROM transaction_lines"
        " WHERE month = ? AND parent = ? ORDER BY spent DESC, date, id, line LIMIT ?",
        (month, category, limit),
        db_path,
    )
    rows["date"] = pd.to_datetime(rows["date"]).dt.date
    rows["account"] = rows["account"].map(lambda key: config.ACCOUNTS.get(key, {}).get("name", key))
    rows["amount"] = rows.pop("spent").round(2) + 0.0
    return rows


def open_moves(db_path: Path | None = None) -> dict[str, list[dict]]:
    """The rows of every month that Between your accounts asks about, the newest first, none itemized: "unsorted"
    deposits; "waiting", counted as a transfer while the other side isn't here (a hint or a rule files it so),
    until its own account has rows more than LONGEST_WAIT_DAYS after it; and "maybe", uncategorized money out
    that may be a move (categorize.may_be_move, by any deposit without its other side, marked or not) or was matched
    wrongly. A row you marked is not among them."""
    marks, _ = categorize.move_choices()
    rows = read("SELECT id, account, date, month, amount, description, category FROM transactions WHERE transfer_id IS NULL"
                " AND category IN ('uncategorized', 'transfer', ?) AND id NOT IN (SELECT id FROM splits)"
                f" AND id NOT IN ({db.TAKEN_BY_RECEIPT}) ORDER BY date DESC, id", (config.UNSORTED,), db_path).to_dict("records")
    last_days = read("SELECT account, MAX(date) AS day FROM transactions GROUP BY account", (), db_path).set_index("account")["day"]
    alone = [row for row in rows if row["category"] != "uncategorized" and row["amount"] > 0]
    return {
        "unsorted": [row for row in rows if row["category"] == config.UNSORTED],
        "waiting": [row for row in rows if row["category"] == "transfer" and row["id"] not in marks
                    and categorize.days_apart(row, {"date": last_days[row["account"]]}) <= config.LONGEST_WAIT_DAYS],
        "maybe": [row for row in rows if row["category"] == "uncategorized" and row["amount"] < 0
                  and marks.get(row["id"]) != categorize.OUTSIDE
                  and (row["id"] in marks or categorize.may_be_move(row, alone))],
    }


def moves(month: str, db_path: Path | None = None) -> dict:
    """What Between your accounts shows for a month: its rows of open_moves, how many are open in each other
    month ("elsewhere", the newest first), and what is settled, the newest first: "pairs" matched by amount, not
    by a pair in accounts.toml, and the "apart" ones you said are no match, each {"out", "in"} with a side in the
    month; and the "marked" rows, each with your choice: MINE, OUTSIDE, or the category you gave it there. A row
    itemized otherwise since is left out of those."""
    found = open_moves(db_path)
    marks, apart = categorize.move_choices()
    kept = sorted({*marks, *apart})
    rows = {row["id"]: row for row in read(
        "SELECT id, account, date, month, amount, description, transfer_id, id IN (SELECT id FROM splits)"
        f" OR id IN ({db.TAKEN_BY_RECEIPT}) AS itemized, COALESCE((SELECT MAX(category) FROM splits WHERE splits.id = transactions.id"
        " GROUP BY splits.id HAVING COUNT(*) = 1), '') AS given FROM transactions WHERE transfer_id IS NOT NULL"
        f" OR id IN ({','.join('?' * len(kept))}) ORDER BY date DESC, id", tuple(kept), db_path).to_dict("records")}

    def in_month(out: dict, into: dict) -> bool:
        return month in (out["month"], into["month"])

    linked = [(row, rows[row["transfer_id"]]) for row in rows.values() if row["amount"] < 0 and row["transfer_id"] in rows]
    separate = [(row, rows[other]) for row in rows.values() if row["amount"] < 0
                for other in sorted(apart.get(row["id"], ())) if other in rows]
    elsewhere = Counter(row["month"] for part in found.values() for row in part if row["month"] != month)
    return {
        "open": {name: [row for row in part if row["month"] == month] for name, part in found.items()},
        "elsewhere": dict(sorted(elsewhere.items(), reverse=True)),
        "pairs": [{"out": out, "in": into} for out, into in linked if in_month(out, into) and not categorize.is_listed_pair(out, into)],
        "apart": [{"out": out, "in": into} for out, into in separate if in_month(out, into)],
        "marked": [{**row, "choice": row["given"] or marks[row["id"]]} for row in rows.values() if row["month"] == month and (
            row["given"] if marks.get(row["id"]) == categorize.UNDECIDED else row["id"] in marks and not row["itemized"])],
    }


def move_problems(db_path: Path | None = None) -> list[dict]:
    """Each line of moves.csv that isn't used, with why (categorize.move_problems)."""
    with closing(db.connect(db_path)) as connection:
        return categorize.move_problems(connection)


def listed_as_moves(db_path: Path | None = None) -> set[str]:
    """The ids of the rows Between your accounts lists, which Uncategorized therefore doesn't."""
    return {row["id"] for part in open_moves(db_path).values() for row in part}


UNCATEGORIZED_COLUMNS = ["merchant", "count", "total", "pattern", "descriptions", "rows", "source_category",
                         "suggested", "suggested_from"]


def uncategorized(month: str, db_path: Path | None = None) -> pd.DataFrame:
    """The month's uncategorized rows by merchant key, largest total first, without those Between your
    accounts lists: merchant, count, total, a suggested rule pattern, the descriptions in the group, the
    bank's own category, and a suggested category with where it came from (both "" when there's no fair
    guess, or when rules.csv or categories.toml can't be read, which the sidebar reports)."""
    with closing(db.connect(db_path)) as connection:
        groups = categorize.uncategorized_report(connection, month, listed_as_moves(db_path))
    try:
        rules = categorize.read_rules(config.RULES_PATH if config.RULES_PATH.exists() else categorize.RULES_EXAMPLE)
        mapping = config.read_source_categories(config.CATEGORIES_PATH).get("amex", {})
    except (categorize.RulesError, config.CategoriesError, OSError):
        rules, mapping = [], {}
    allowed = set(config.all_categories()) - {"uncategorized"}
    for group in groups:
        group["suggested"], group["suggested_from"] = categorize.suggest_category(group, rules, mapping, allowed)
    return pd.DataFrame(groups, columns=UNCATEGORIZED_COLUMNS)


def uncategorized_rows(month: str, db_path: Path | None = None) -> pd.DataFrame:
    """The month's uncategorized rows one by one, not yet itemized (by a split or a receipt) and without those
    Between your accounts lists, largest spend first: id, date, description, account (its name) and amount (signed)."""
    rows = read("SELECT id, date, description, account, amount FROM transactions WHERE month = ?"
                f" AND category = 'uncategorized' AND id NOT IN (SELECT id FROM splits) AND id NOT IN ({db.TAKEN_BY_RECEIPT})"
                " ORDER BY amount, date, id", (month,), db_path)
    rows = rows[~rows["id"].isin(listed_as_moves(db_path))].reset_index(drop=True)
    rows["date"] = pd.to_datetime(rows["date"]).dt.date
    rows["account"] = rows["account"].map(lambda key: config.ACCOUNTS.get(key, {}).get("name", key))
    return rows


def transaction(row_id: str, db_path: Path | None = None) -> dict | None:
    """One row's date, description, amount (signed), category, subcategory and account, or None."""
    rows = read("SELECT date, description, amount, category, subcategory, account FROM transactions WHERE id = ?",
                (row_id,), db_path)
    return None if rows.empty else rows.iloc[0].to_dict()


def split_problems(db_path: Path | None = None) -> list[dict]:
    """Each split in splits.csv that isn't counted, with why (categorize.split_problems)."""
    with closing(db.connect(db_path)) as connection:
        return categorize.split_problems(connection)


def receipt(row_id: str, db_path: Path | None = None) -> dict | None:
    """The receipt that itemizes a row, or None when none does: {"kind" ("typed" or "imported"),
    "source" (amazon, a layout's name, or typed), "order_id", "order_date", "ship_date", "total" (dollars,
    positive), "file" (the export it came from; a typed receipt's attachment name, "" for none) and
    "lines"} where lines is receipt_lines(row_id)."""
    found = read("SELECT r.receipt_id, r.source, r.order_id, r.order_date, r.ship_date, r.total, r.file"
                 " FROM receipts AS r WHERE r.matched_id = ? AND r.receipt_id IN (SELECT receipt_id FROM receipt_items)",
                 (row_id,), db_path)
    if found.empty:
        return None
    entry = found.iloc[0]
    return {"kind": "typed" if entry["source"] == "typed" else "imported", "source": entry["source"],
            "order_id": entry["order_id"] or "", "order_date": entry["order_date"], "ship_date": entry["ship_date"],
            "total": cents(entry["total"]), "file": entry["file"] or "", "lines": receipt_lines(row_id, db_path)}


def receipt_lines(row_id: str, db_path: Path | None = None) -> pd.DataFrame:
    """A row's receipt items, in line order: name, quantity, subtotal (the item's own price), amount (its
    share of the charge, spent as a positive number, a refund negative), category, memo and ruled
    (an item rule or a typed category chose the category). Empty when no receipt itemizes the row."""
    lines = read("SELECT i.name, i.quantity, i.subtotal, -i.amount AS amount, i.category, i.memo, i.ruled"
                 " FROM receipt_items AS i JOIN receipts AS r ON r.receipt_id = i.receipt_id"
                 " WHERE r.matched_id = ? ORDER BY i.line", (row_id,), db_path)
    lines["amount"] = lines["amount"].round(2) + 0.0
    lines["ruled"] = lines["ruled"].astype(bool)
    return lines


ITEM_COLUMNS = ["merchant", "count", "total", "pattern", "descriptions", "rows", "category"]


def items_without_rule(month: str, db_path: Path | None = None) -> pd.DataFrame:
    """The month's receipt items no item rule or typed category named, grouped by their key (the first
    four words of the name, digits removed), largest total first. Columns: merchant (the key), count,
    total (spent, dollars), pattern (a suggested contains pattern every name in the group matches),
    descriptions (the names, for the page only), rows ({"description", "account", "amount"} of each
    item, the amount signed as its charge is, for add_item_rules' examples) and category (the one the items
    fell back to, the row's own, the commonest when they differ)."""
    items = read("SELECT i.name, i.amount, i.category, t.account FROM receipt_items AS i"
                 " JOIN receipts AS r ON r.receipt_id = i.receipt_id JOIN transactions AS t ON t.id = r.matched_id"
                 " WHERE i.ruled = 0 AND t.month = ? AND r.matched_id NOT IN (SELECT id FROM splits)"
                 " ORDER BY t.date, r.receipt_id, i.line", (month,), db_path)
    groups: dict[str, dict] = {}
    for name, amount, category, account in items.itertuples(index=False):
        key = receipts.item_key(name) or normalize(name)
        group = groups.setdefault(key, {"merchant": key, "count": 0, "cents": 0, "descriptions": [], "rows": [],
                                        "categories": {}})
        group["count"] += 1
        group["cents"] += round(float(amount) * 100)
        group["descriptions"].append(name)
        group["rows"].append({"description": name, "account": account, "amount": float(amount)})
        group["categories"][category] = group["categories"].get(category, 0) + 1
    for group in groups.values():
        group["total"] = cents(-group.pop("cents") / 100)
        group["pattern"] = categorize.suggested_pattern(group["descriptions"])
        counts = group.pop("categories")
        group["category"] = min(counts, key=lambda name: (-counts[name], name))
    ordered = sorted(groups.values(), key=lambda group: (-abs(group["total"]), group["merchant"]))
    return pd.DataFrame(ordered, columns=ITEM_COLUMNS)


def receipt_problems(db_path: Path | None = None) -> dict:
    """What the last rebuild of the receipts found (categorize.receipt_summary): counts of matched,
    typed and paid-another-way receipts, the unmatched ones by their dates and total only, and the
    problems, with no product names. For the import panel."""
    with closing(db.connect(db_path)) as connection:
        return categorize.receipt_summary(connection)


def first_transaction_day(db_path: Path | None = None) -> str | None:
    """The ISO date of the earliest imported transaction, or None before the first import."""
    return read("SELECT MIN(date) AS day FROM transactions", (), db_path)["day"].iloc[0]


def receipt_counts(db_path: Path | None = None) -> list[dict]:
    """Imported receipts by source, for the import panel: {"source", "matched", "paid_other_way",
    "unmatched"} counts of charge groups, in source order. Typed receipts are not counted here."""
    found = read("SELECT source, SUM(matched_id IS NOT NULL) AS matched, SUM(paid_other_way = 1) AS paid,"
                 " SUM(matched_id IS NULL AND paid_other_way = 0) AS unmatched FROM receipts"
                 " WHERE source != 'typed' GROUP BY source ORDER BY source", (), db_path)
    return [{"source": row.source, "matched": int(row.matched), "paid_other_way": int(row.paid),
             "unmatched": int(row.unmatched)} for row in found.itertuples()]


def income_and_spending(db_path: Path | None = None) -> pd.DataFrame:
    """Income (every income category, yours included) and total spending (net, all spending
    categories) for every month, indexed by month."""
    income = ",".join("?" for _ in config.INCOME_CATEGORIES)
    spending = ",".join("?" for _ in config.SPENDING_CATEGORIES)
    frame = read(
        f"SELECT month, SUM(CASE WHEN parent IN ({income}) THEN amount ELSE 0 END) AS income,"
        f" -SUM(CASE WHEN parent IN ({spending}) THEN amount ELSE 0 END) AS spending"
        " FROM transaction_lines GROUP BY month",
        (*config.INCOME_CATEGORIES, *config.SPENDING_CATEGORIES),
        db_path,
    )
    return frame.set_index("month").round(2) + 0.0


def trend(end_month: str, count: int = 12, db_path: Path | None = None, *,
          inflow_by_month: pd.Series | None = None, totals: pd.DataFrame | None = None) -> pd.DataFrame:
    """Income, spending and brokerage inflow for each of the `count` months ending at end_month."""
    end = pd.Period(end_month, freq="M")
    frame = pd.DataFrame({"month": [str(end - offset) for offset in range(count - 1, -1, -1)]})
    frame = frame.join(income_and_spending(db_path) if totals is None else totals, on="month")
    frame["brokerage"] = frame["month"].map(brokerage_inflow_by_month(db_path) if inflow_by_month is None else inflow_by_month)
    return frame.fillna(0.0).round(2)


# ---------------------------------------------------------------- net worth


def month_end(month: str) -> date:
    """The last day of "2026-10"."""
    year, number = int(month[:4]), int(month[5:7])
    return date(year, number, calendar.monthrange(year, number)[1])


def served_month(as_of: date) -> str:
    """The month whose end a reading stands for: the nearest month end within the window, else the
    reading's own month. A reading on 2 November stands for October."""
    own = as_of.strftime("%Y-%m")
    previous = (as_of.replace(day=1) - pd.Timedelta(days=1)).strftime("%Y-%m")
    for month in (previous, own):
        if abs((as_of - month_end(month)).days) <= READING_WINDOW_DAYS:
            return month
    return own


def readings(db_path: Path | None = None) -> pd.DataFrame:
    """Every reading: account, as_of (a date), balance and source, oldest first within each account."""
    frame = read("SELECT account, as_of, balance, source FROM balances ORDER BY account, as_of", db_path=db_path)
    frame["as_of"] = pd.to_datetime(frame["as_of"]).dt.date
    return frame


def balance_rows(db_path: Path | None = None) -> pd.DataFrame:
    """What the balances need from every transaction: account, date, month, amount, category and
    whether it is a transfer leg. An itemized one gives a row for each of its lines, by the line's
    category, as the cash flow counts it (in_investment_accounts)."""
    frame = read("SELECT l.account, l.date, l.month, l.amount, l.parent AS category, l.description,"
                 " t.transfer_id IS NOT NULL AS transfer FROM transaction_lines AS l JOIN transactions AS t ON t.id = l.id",
                 db_path=db_path)
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    return frame


def month_end_balance(kind: str, account_readings: pd.DataFrame, account_rows: pd.DataFrame, month: str,
                      reach_from: date | None = None, end: date | None = None) -> dict | None:
    """One account's balance at a month end, from its readings (oldest first) and its transactions:
    {"balance", "as_of" (the reading's date), "exact", "estimated", "adjusted" (an investment reading
    brought to the month end by the money put in or taken out in between)}, or None when it can't be known.

    For a cash, credit or loan account: the reading nearest the month end, adjusted by the
    transactions between the two dates (added when the reading comes first, taken off when it
    comes after), which is exact since the exports carry every transaction. A Fidelity cash
    account's reading is the sum of all it holds, so what only swaps cash for a holding there
    (swaps_holdings) is left out. For an investment account: the reading within READING_WINDOW_DAYS of the month end (exact), else the latest
    earlier one, carried forward (not exact), since the market has moved since. A reading from after
    the month end leaves out the money put in since: it was still in the account it came from then,
    or not paid in yet, and it is the next month's money in. A reading from before it gets the money
    put in since, which has left the account it came from.

    A month end more than READING_WINDOW_DAYS before the first reading is reached only on or after
    reach_from, the earliest transaction from the account's institution: before it, the exports
    don't cover the gap. There an investment account's balance is an estimate: the first reading
    less the money put in between, as if the market stood still. Money taken off never makes it less than zero.

    end is the day the balance is for: the month's last day unless given (today, for the month
    under way: see today_balances).
    """
    if account_readings.empty:
        return None
    end = end or month_end(month)
    first = account_readings.iloc[0]
    if (first["as_of"] - end).days > READING_WINDOW_DAYS:
        if reach_from is None or end < reach_from:
            return None
        if kind in config.INVESTMENT_KINDS:
            put_in = money_in_after(kind, account_rows, end, first["as_of"])
            return {"balance": with_money(first["balance"], -put_in), "as_of": first["as_of"], "exact": False,
                    "estimated": True, "adjusted": False}
    distance = account_readings["as_of"].map(lambda day: abs((day - end).days))
    nearest = account_readings.loc[distance.idxmin()]
    if kind in config.INVESTMENT_KINDS:
        if distance.min() <= READING_WINDOW_DAYS:
            if nearest["as_of"] <= end:
                return brought_forward(kind, nearest, account_rows, end, exact=True)
            put_in = money_in_after(kind, account_rows, end, nearest["as_of"])
            return {"balance": with_money(nearest["balance"], -put_in), "as_of": nearest["as_of"], "exact": True,
                    "estimated": False, "adjusted": put_in != 0}
        earlier = account_readings[account_readings["as_of"] <= end]
        if earlier.empty:
            return None
        return brought_forward(kind, earlier.iloc[-1], account_rows, end, exact=False)
    as_of = nearest["as_of"]
    since = account_rows[(account_rows["date"] > min(as_of, end)) & (account_rows["date"] <= max(as_of, end))]
    if kind == "cash" and config.ACCOUNTS[nearest["account"]]["institution"] == "fidelity":
        since = since[~swaps_holdings(since)]
    between = since["amount"].sum() * (1 if as_of <= end else -1)
    return {"balance": cents(nearest["balance"] + between), "as_of": as_of, "exact": True, "estimated": False,
            "adjusted": False}


def with_money(reading: float, put_in: float) -> float:
    """An investment reading and the money put in since (negative: taken off, for a day before it), never below zero:
    an account emptied since had grown first, one funded just before its reading had already lost a little, or
    its 0 was typed before the transfer's row posted."""
    balance = cents(reading + put_in)
    return 0.0 if balance < 0 <= reading else balance


def brought_forward(kind: str, reading: pd.Series, account_rows: pd.DataFrame, end: date, exact: bool) -> dict:
    """An investment account's balance on `end` from an earlier reading: the reading and the money
    put in since, as month_end_balance gives it."""
    put_in = money_in_after(kind, account_rows, reading["as_of"], end)
    return {"balance": with_money(reading["balance"], put_in), "as_of": reading["as_of"], "exact": exact,
            "estimated": False, "adjusted": put_in != 0}


def swaps_holdings(rows: pd.DataFrame) -> pd.Series:
    """Which of a cash account's rows only change what it holds, not how much: its `investment` rows
    that buy, sell, reinvest or redeem a holding. Any other `investment` row moves money: income, a
    fee, or a payment to an outside broker that a rule of the user's own files there."""
    def swaps(description: str) -> bool:
        text = normalize(description)
        return any(categorize.mentions(text, word) for word in HOLDING_SWAPS)

    return (rows["category"] == "investment") & rows["description"].map(swaps).astype(bool)


def is_money_in(rows: pd.DataFrame) -> pd.Series:
    """Which rows are transfer legs or contributions (retirement and employer_match). An investment
    account's money in also counts pay and bills in the account itself: see from_outside."""
    return (rows["transfer"] == 1) | rows["category"].isin(MONEY_IN_CATEGORIES)


def money_in(kind: str, account_rows: pd.DataFrame, month: str) -> float:
    """What went into (or out of) an investment account in a month that wasn't the market: its rows
    that are from_outside."""
    return cents(account_rows.loc[(account_rows["month"] == month) & from_outside(kind, account_rows), "amount"].sum())


def money_in_after(kind: str, account_rows: pd.DataFrame, day: date, until: date) -> float:
    """money_in for the days after one day, up to and including another: a month end and a later
    reading, or a reading and a later month end."""
    between = (account_rows["date"] > day) & (account_rows["date"] <= until)
    return cents(account_rows.loc[between & from_outside(kind, account_rows), "amount"].sum())


def as_of_label(kind: str, as_of: date, exact: bool, month: str, estimated: bool = False,
                end: date | None = None, adjusted: bool = False) -> str:
    """How a month-end balance was known: the reading's day; "carried" after it for an older
    investment reading, with or without money put in since; "est. from" it for an investment balance
    estimated back from a later reading; "from transactions" when a cash, card or loan reading was brought to the month end (or
    to end, the day the balance is for) by the transactions in between, or when an investment
    reading near it was brought there by the money put in or taken out in between (adjusted)."""
    day = f"{as_of:%b} {as_of.day}"
    if estimated:
        return f"est. from {day}"
    if kind in config.INVESTMENT_KINDS:
        if not exact:
            return f"{day}, carried"
        return f"{day}, from transactions" if adjusted else day
    return day if as_of == (end or month_end(month)) else f"{day}, from transactions"


def reach_dates(rows: pd.DataFrame) -> dict[str, date]:
    """How far back each account's transactions reach: the earliest transaction from its
    institution, since one export covers all of an institution's accounts (a Fidelity history file
    holds every Fidelity account, even one with no activity). Accounts with none are left out."""
    institutions = {key: spec["institution"] for key, spec in config.ACCOUNTS.items()}
    earliest = rows.assign(institution=rows["account"].map(institutions)).groupby("institution")["date"].min()
    return {key: earliest[institution] for key, institution in institutions.items() if institution in earliest}


def balance_at(kind: str, account_readings: pd.DataFrame, account_rows: pd.DataFrame, month: str,
               reach_from: date | None = None, end: date | None = None) -> dict | None:
    """month_end_balance, from the day the history starts on (config.NET_WORTH_START), when there is
    one. An investment account's readings before that day aren't used, unless it has none from then
    up to the day asked for (or READING_WINDOW_DAYS past it): it then still counts, its last reading
    carried with its date and the money put in since, never estimated back. Cash, cards and loans
    are brought to the day by their transactions from their nearest reading, also one before the start."""
    start = config.NET_WORTH_START
    if start and kind in config.INVESTMENT_KINDS and not account_readings.empty:
        last_day = (end or month_end(month)) + timedelta(days=READING_WINDOW_DAYS)
        before = account_readings[account_readings["as_of"] < start]
        since = account_readings[account_readings["as_of"] >= start].reset_index(drop=True)
        if not before.empty and not (since["as_of"] <= last_day).any():
            return brought_forward(kind, before.iloc[-1], account_rows, end or month_end(month), exact=False)
        account_readings = since
    return month_end_balance(kind, account_readings, account_rows, month, reach_from, end)


def newest_positions_day(db_path: Path | None = None) -> date | None:
    """The day of the newest Fidelity positions, downloaded or from a bank feed, or None without any."""
    day = read("SELECT MAX(as_of) AS day FROM balances WHERE source IN ('fidelity_positions', 'snaptrade')", db_path=db_path)["day"].iloc[0]
    return date.fromisoformat(day) if day else None


def month_end_balances(today: date | None = None, db_path: Path | None = None) -> tuple[list[str], dict[str, dict[str, dict]]]:
    """Every account's balance at every month end before today, from the first month end any
    account has a balance for (a reading's, or earlier where transactions reach back from one) and,
    with config.NET_WORTH_START set, none before that day:
    the months, and {account: {month: month_end_balance}} with only the months the account has a
    balance for. Both empty with no readings."""
    today = today or date.today()
    all_readings, all_rows = readings(db_path), balance_rows(db_path)
    if all_readings.empty:
        return [], {}
    reach = reach_dates(all_rows)
    starts = [min(served_month(day), day.strftime("%Y-%m")) for day in all_readings["as_of"]]
    starts += [reach[key].strftime("%Y-%m") for key in set(all_readings["account"]) if key in reach]
    first = min(starts)
    last = (today.replace(day=1) - pd.Timedelta(days=1)).strftime("%Y-%m")
    if first > last:
        return [], {}
    months = [str(period) for period in pd.period_range(first, last, freq="M")]
    if config.NET_WORTH_START:
        months = [month for month in months if month_end(month) >= config.NET_WORTH_START]
    balances: dict[str, dict[str, dict]] = {}
    for key, spec in config.ACCOUNTS.items():
        own_readings = all_readings[all_readings["account"] == key].reset_index(drop=True)
        own_rows = all_rows[all_rows["account"] == key]
        found = {month: balance_at(spec["kind"], own_readings, own_rows, month, reach.get(key)) for month in months}
        balances[key] = {month: found for month, found in found.items() if found}
    shown = [month for month in months if any(month in by_month for by_month in balances.values())]
    return (months[months.index(shown[0]):] if shown else []), balances


def today_balances(today: date, db_path: Path | None = None) -> dict[str, dict]:
    """Every account's balance today, for the Net worth tab's last point, when some reading on or
    before today belongs to the month under way (served_month): a positions download from the 28th,
    or the 15th, which no month end before today can use. {account: month_end_balance with end set
    to today}, by the month-end rules: an investment reading within READING_WINDOW_DAYS of today is
    exact, an older one is carried; a cash, card or loan reading is brought to today by the
    transactions since. Empty when no reading is that new, so a download from the 2nd, which stands
    for the month just ended, adds no point of its own.

    With config.NET_WORTH_START set and no month end from that day on before today, today's point is
    the history's only one, so it shows whatever the readings' age; before that day it is nothing."""
    all_readings = readings(db_path)
    this_month = today.strftime("%Y-%m")
    start = config.NET_WORTH_START
    if start and today < start:
        return {}
    first_point = bool(start) and month_end(shift(this_month, -1)) < start
    if not first_point and not any(day <= today and served_month(day) == this_month for day in all_readings["as_of"]):
        return {}
    all_rows = balance_rows(db_path)
    reach = reach_dates(all_rows)
    found = {}
    for key, spec in config.ACCOUNTS.items():
        own_readings = all_readings[(all_readings["account"] == key) & (all_readings["as_of"] <= today)].reset_index(drop=True)
        balance = balance_at(spec["kind"], own_readings, all_rows[all_rows["account"] == key], this_month,
                             reach.get(key), end=today)
        if balance:
            found[key] = balance
    return found


def net_worth(today: date | None = None, db_path: Path | None = None) -> dict:
    """Everything the Net worth tab shows, for the month ends before today from the first one any
    account has a balance for, then today, when a reading belongs to the month under way
    (today_balances; "today" is then that date, and the month under way, the last of "months",
    stands for today rather than its end; else "today" is None). With config.NET_WORTH_START set,
    nothing is from before that day: with no month end before the latest one, the change and money
    in are None, and "before_start" lists the investment accounts whose latest balance is a reading
    from before it:

    "months": those months; "by_kind": a table of each kind's total per month (debts negative);
    "by_account": each account's month-end balance per month, a column per account key that has
    one in some month, empty (NaN) where it has none; "total": net worth per month; "accounts": one row per account with a balance at the latest
    month end (key, name, kind, balance, as_of, exact, estimated, adjusted, change, money_in, growth;
    the last three None when they can't be known); "estimated": the months whose net worth includes an
    estimate; "latest" and "previous": those months; "change": net worth's change since the
    previous month end; "start_point": the history's first day when it isn't the first of "months" ({"day",
    "by_account", "total"}), the chart's first point; "market": the investment accounts' growth, summed, when every one with a
    balance has it (else None); "you": the rest of the change; "first_counted": how much of the
    change is accounts with a balance at the latest month end and none at the previous one, their
    balances summed (None without a previous month end or such an account); "without_balance": the keys
    of the accounts that have transactions but no balance at the latest month end, so aren't counted.
    """
    today = today or date.today()
    empty = {"months": [], "by_kind": pd.DataFrame(), "by_account": pd.DataFrame(), "total": pd.Series(dtype=float),
             "accounts": pd.DataFrame(), "estimated": [], "latest": None, "previous": None, "change": None, "market": None,
             "you": None, "today": None, "before_start": [], "start_point": None, "first_counted": None,
             "without_balance": []}
    months, balances = month_end_balances(today, db_path)
    current = today_balances(today, db_path)
    if current:
        months = [*months, today.strftime("%Y-%m")]
        for key, found in current.items():
            balances.setdefault(key, {})[months[-1]] = found
    all_rows = balance_rows(db_path)
    active = set(all_rows["account"])
    if not months:
        return empty | {"without_balance": [key for key in config.ACCOUNTS if key in active]}

    by_kind = pd.DataFrame(0.0, index=months, columns=sorted({spec["kind"] for spec in config.ACCOUNTS.values()}))
    for key, by_month in balances.items():
        for month, found in by_month.items():
            by_kind.loc[month, config.ACCOUNTS[key]["kind"]] += found["balance"]
    by_kind = by_kind.loc[:, (by_kind != 0).any()].round(2) + 0.0
    total = (by_kind.sum(axis=1).round(2) + 0.0) if not by_kind.empty else pd.Series(0.0, index=months)
    by_account = pd.DataFrame({key: pd.Series({month: found["balance"] for month, found in by_month.items()},
                                              dtype=float).reindex(months)
                               for key, by_month in balances.items() if by_month}, index=months)
    estimated = [month for month in months
                 if any(by_month.get(month, {}).get("estimated") for by_month in balances.values())]

    latest, previous = months[-1], (months[-2] if len(months) > 1 else None)
    rows = []
    for key, spec in config.ACCOUNTS.items():
        now = balances.get(key, {}).get(latest)
        if now is None:
            continue
        before = balances[key].get(previous) if previous else None
        investment = spec["kind"] in config.INVESTMENT_KINDS
        counted = investment and (previous or not config.NET_WORTH_START)  # else the month's money is from before
        put_in = money_in(spec["kind"], all_rows[all_rows["account"] == key], latest) if counted else None
        growth = None
        # One reading can stand for both a month end and today: it says nothing of the market in between.
        if investment and before and now["exact"] and before["exact"] and now["as_of"] != before["as_of"]:
            growth = cents(now["balance"] - before["balance"] - put_in)
        rows.append({"key": key, "name": spec["name"], "kind": spec["kind"], "balance": now["balance"],
                     "as_of": now["as_of"], "exact": now["exact"], "estimated": now["estimated"], "adjusted": now["adjusted"],
                     "change": cents(now["balance"] - before["balance"]) if before else None,
                     "money_in": put_in, "growth": growth})
    accounts = pd.DataFrame(rows, columns=["key", "name", "kind", "balance", "as_of", "exact", "estimated", "adjusted",
                                           "change", "money_in", "growth"])
    for column in ("change", "money_in", "growth"):  # None where a figure can't be known, never NaN
        accounts[column] = accounts[column].astype(object).where(accounts[column].notna(), None)
    change = cents(total[latest] - total[previous]) if previous else None
    start, start_point = config.NET_WORTH_START, None
    if start and start < (today if current and len(months) == 1 else month_end(months[0])):  # else it is the first point
        first = {key: found["balance"] for key, found in today_balances(start, db_path).items()}
        start_point = {"day": start, "by_account": first, "total": cents(sum(first.values()))} if first else None
    new = [row["balance"] for row in rows if row["change"] is None] if previous else []
    growths = accounts.loc[accounts["kind"].isin(config.INVESTMENT_KINDS), "growth"]
    market = cents(growths.sum()) if change is not None and len(growths) and growths.notna().all() else None
    return {"months": months, "by_kind": by_kind, "by_account": by_account, "total": total, "accounts": accounts,
            "estimated": estimated,
            "latest": latest,
            "previous": previous, "change": change, "market": market,
            "you": cents(change - market) if market is not None else None, "today": today if current else None,
            "before_start": [row["key"] for row in rows if config.NET_WORTH_START
                             and row["kind"] in config.INVESTMENT_KINDS and row["as_of"] < config.NET_WORTH_START],
            "start_point": start_point, "first_counted": cents(sum(new)) if new else None,
            "without_balance": [key for key in config.ACCOUNTS if key in active and latest not in balances.get(key, {})]}


def named_categories() -> list[str]:
    """The income and spending categories, yours included, without uncategorized: a row in one of them is
    known to be pay or a bill, also on an investment account."""
    return [name for name in (*config.INCOME_CATEGORIES, *config.SPENDING_CATEGORIES) if name != "uncategorized"]


def from_outside(kind: str, rows: pd.DataFrame) -> pd.Series:
    """Which of an account's rows are money that came or went, not the account's own activity. For an investment
    account: transfer legs, contributions, and pay received or bills paid in the account itself, such as a clinic
    paid with the HSA card. An uncategorized row or an unsorted deposit there isn't known to be either, so it isn't
    one."""
    if kind not in config.INVESTMENT_KINDS:
        return rows["category"] != "investment"
    return is_money_in(rows) | rows["category"].isin(named_categories())


def assets_since(worth: dict, points: dict[str, date], start: date,
                 db_path: Path | None = None) -> tuple[float, list[tuple[date, float]]]:
    """What the cash and investment accounts held on `start`, and each amount that came in from outside after it (or
    went out, negative), by day, up to the last of `points` (each of net_worth's months, and the day it is for).

    A row counts when it is from_outside; a transfer between two of these accounts cancels, and a card's or a loan's
    payment goes out. A cash account also counts what its balance holds beyond its rows, on the first day net worth
    counts it, so at a flat price the line never misses cash that net worth has; interest on cash is left out, since
    the same dollars grow with the fund here. An investment account without a balance on `start` arrives when net
    worth first counts it, less the money in up to its first reading. What else moves one is the market. When one of
    `points` is for `start` itself (a month end), the accounts hold what net worth counts there, a balance known only
    from a reading after it included: the money in since is off that balance, so it counts here, once."""
    end = max(points.values())
    first_month = next((month for month, day in points.items() if day == start != worth["today"]), None)
    if first_month:
        _, month_ends = month_end_balances(start + timedelta(days=1), db_path)
        opening = {key: found[first_month] for key, found in month_ends.items() if first_month in found}
    else:
        opening = today_balances(start, db_path)
    all_readings, all_rows = readings(db_path), balance_rows(db_path)
    held, flows = 0.0, []
    for key, spec in config.ACCOUNTS.items():
        if spec["kind"] in config.DEBT_KINDS or key not in worth["by_account"]:
            continue
        rows = all_rows[(all_rows["account"] == key) & (all_rows["date"] > start)]
        outside = from_outside(spec["kind"], rows)
        own = rows[outside]
        later = all_readings[(all_readings["account"] == key) & (all_readings["as_of"] > start)]
        counted = {points[month]: value for month, value in worth["by_account"][key].dropna().items() if points[month] > start}
        balance = opening[key]["balance"] if key in opening else 0.0
        held += balance
        flows += list(zip(own["date"], own["amount"]))
        if spec["kind"] in config.INVESTMENT_KINDS:
            if key not in opening and counted and not later.empty:
                first = later.iloc[0]
                before = own.loc[own["date"] <= first["as_of"], "amount"].sum()
                flows.append((min(first["as_of"], *counted), with_money(first["balance"], -before)))
            continue
        earned = rows[~outside & (rows["amount"] > 0) & rows["description"].map(is_investment_income).astype(bool)]
        explained, since = pd.concat([own, earned]), start
        known = {**dict(zip(later["as_of"], later["balance"])), **counted}
        for day in sorted(day for day in known if day <= end):
            between = explained.loc[(explained["date"] > since) & (explained["date"] <= day), "amount"].sum()
            flows.append((day, cents(known[day] - balance - between)))
            balance, since = known[day], day
    return cents(held), [(day, float(amount)) for day, amount in flows if amount and day <= end]


def in_the_index(held: float, flows: list[tuple[date, float]], prices: dict[date, float], start: date, end: date) -> float:
    """What `held` on `start` and every flow after it would be on `end`, all of it in the fund from the day it came:
    bought at the first price from its day on (a fund has none on a weekend), and worth its own amount until then."""
    days = sorted(prices)
    at_end = bisect.bisect_right(days, end) - 1
    worth = held * prices[days[at_end]] / prices[days[bisect.bisect_right(days, start) - 1]]
    for day, amount in flows:
        if day > end:
            continue
        bought = bisect.bisect_left(days, day)
        worth += amount * prices[days[at_end]] / prices[days[bought]] if bought <= at_end else amount
    return cents(worth)


def index_line(worth: dict, prices: dict[date, float], db_path: Path | None = None) -> pd.Series:
    """Net worth had every dollar been in the fund since the history's first day: at each point of the tab
    (net_worth's "start_point" and months), what the accounts would hold (in_the_index) and what the cards and loans
    really owed. Empty without a start day or without prices."""
    start = config.NET_WORTH_START
    if not start or not prices or not worth["months"] or min(prices) > start:
        return pd.Series(dtype=float)
    points = {month: month_end(month) for month in worth["months"]}
    if worth["today"]:
        points[worth["latest"]] = worth["today"]
    held, flows = assets_since(worth, points, start, db_path)
    debts = worth["by_account"][[key for key in worth["by_account"] if config.ACCOUNTS[key]["kind"] in config.DEBT_KINDS]]
    owed = debts.sum(axis=1)
    line = {month: cents(in_the_index(held, flows, prices, start, day) + owed[month]) for month, day in points.items()}
    if worth["start_point"]:
        line = {start.isoformat(): worth["start_point"]["total"], **line}
    return pd.Series(line, dtype=float)


HOLDING_COLUMNS = ["key", "as_of", "symbol", "description", "quantity", "price", "value", "cost_basis", "gain"]


def holdings(accounts: pd.DataFrame, db_path: Path | None = None) -> pd.DataFrame:
    """What each investment account in net_worth's accounts table held: the holdings recorded with
    the reading its balance is (a real one or a carried one), so an account's holdings add up to
    its balance, or an adjusted balance differs from them by the money put in or taken out between
    the reading and the month end. An estimated balance has none, since it comes from a later reading less the money
    put in since; nor does a typed balance. Cash accounts are left out: their balance is brought to
    the month end by transactions, so a positions download's money-market line wouldn't match it.

    One row per holding (key, as_of, symbol, description, quantity, price, value, cost_basis and
    gain, which is value less cost basis), accounts in the table's order and each one's largest
    holding first. Quantity, price, cost basis and gain are None where the file had no figure.
    """
    if accounts.empty:
        return pd.DataFrame(columns=HOLDING_COLUMNS)
    shown = accounts[accounts["kind"].isin(config.INVESTMENT_KINDS) & ~accounts["estimated"].astype(bool)]
    if shown.empty:
        return pd.DataFrame(columns=HOLDING_COLUMNS)
    keys = shown["key"].tolist()
    stored = read(f"SELECT account AS key, as_of, line, symbol, description, quantity, price, value, cost_basis"
                  f" FROM holdings WHERE account IN ({', '.join('?' for _ in keys)})", tuple(keys), db_path)
    stored["as_of"] = pd.to_datetime(stored["as_of"]).dt.date
    held = stored.merge(shown[["key", "as_of"]], on=["key", "as_of"])
    if held.empty:
        return pd.DataFrame(columns=HOLDING_COLUMNS)
    for column in ("quantity", "price", "cost_basis"):  # a column of nothing but NULLs reads as None, not NaN
        held[column] = pd.to_numeric(held[column]).astype(float)
    held["gain"] = (held["value"] - held["cost_basis"]).round(2) + 0.0
    held["order"] = held["key"].map({key: index for index, key in enumerate(keys)})
    held = held.sort_values(["order", "value", "line"], ascending=[True, False, True]).reset_index(drop=True)
    for column in ("quantity", "price", "cost_basis", "gain"):  # None where the file had no figure, never NaN
        held[column] = held[column].astype(object).where(held[column].notna(), None)
    return held[HOLDING_COLUMNS]


# ---------------------------------------------------------------- periods, for Finance mode

PERIOD_KINDS = ["Month", "Quarter", "Year to date", "Year"]


def complete_months(today: date | None = None, db_path: Path | None = None) -> list[str]:
    """The months with data whose last day is before today, oldest first."""
    today = today or date.today()
    return [month for month in months(db_path) if month_end(month) < today]


def span(first: str, last: str) -> list[str]:
    """The months from first through last, as "YYYY-MM"."""
    return [str(period) for period in pd.period_range(first, last, freq="M")]


def shift(month: str, by: int) -> str:
    """The month `by` months after (or before, negative) a month."""
    return str(pd.Period(month, freq="M") + by)


def short(month: str) -> str:
    """ "2026-10" becomes "Oct"."""
    return month_label(month)[:3]


def period_of(kind: str, month: str) -> dict:
    """The period of a kind that holds `month`: its key, label, months and end (its last month).
    For a month and for year to date, that is the period ending with the month itself."""
    year = month[:4]
    if kind == "Month":
        period = {"key": month, "label": month_label(month), "months": [month], "end": month}
    elif kind == "Quarter":
        number = (int(month[5:7]) - 1) // 3 + 1
        first, last = f"{year}-{3 * number - 2:02d}", f"{year}-{3 * number:02d}"
        period = {"key": f"{year}-Q{number}", "label": f"Q{number} {year}", "months": span(first, last), "end": last}
    elif kind == "Year to date":
        label = f"{short(f'{year}-01')}–{short(month)} {year}" if month[5:7] != "01" else f"{short(month)} {year}"
        period = {"key": f"{year}-ytd-{month[5:7]}", "label": label, "months": span(f"{year}-01", month), "end": month}
    else:
        period = {"key": year, "label": year, "months": span(f"{year}-01", f"{year}-12"), "end": f"{year}-12"}
    return {"kind": kind, **period}


def previous_period(kind: str, period: dict) -> dict:
    """The period before one: the previous month, quarter or year; for year to date, the same
    months of the year before."""
    if kind == "Year to date":
        return period_of(kind, shift(period["end"], -12))
    return period_of(kind, shift(period["end"], -len(period["months"])))


def period_before(kind: str, period: dict) -> dict:
    """The period that ends the day before one starts, whose closing balances the cash flow opens
    with: the previous one, but for year to date the whole year before."""
    if kind == "Year to date":
        return period_of("Year", shift(period["months"][0], -1))
    return previous_period(kind, period)


def periods(kind: str, today: date | None = None, db_path: Path | None = None) -> list[dict]:
    """The complete periods of a kind that hold data, newest first, each with the period before it
    under "previous". A period is complete when its last month ended before today, so a quarter or
    year in progress isn't offered; year to date is how the current year reads."""
    today = today or date.today()
    found: dict[str, dict] = {}
    for month in complete_months(today, db_path):
        period = period_of(kind, month)
        if month_end(period["end"]) >= today:
            continue  # still in progress
        found.setdefault(period["key"], {**period, "previous": previous_period(kind, period)})
    return sorted(found.values(), key=lambda period: period["end"], reverse=True)


# ---------------------------------------------------------------- statements

# The cash-account legs of transfers whose partner is an investment or loan account: money out
# negative, money back positive, dated by the cash leg. Brokerage inflow seen from the cash side,
# for every investment kind, plus loan payments and proceeds.
CASH_LEGS_SQL = """
SELECT leg.month, leg.amount, partner_account.kind AS partner_kind
FROM transactions AS leg
JOIN accounts AS account ON account.name = leg.account
JOIN transactions AS partner ON partner.id = leg.transfer_id
JOIN accounts AS partner_account ON partner_account.name = partner.account
WHERE account.kind = 'cash' AND partner_account.kind IN ('brokerage', 'retirement', 'hsa', 'loan')
  AND leg.month BETWEEN ? AND ?
"""


def category_totals(first: str, last: str, db_path: Path | None = None) -> pd.Series:
    """The sum of amounts in each category over the months first through last, signed, to cents."""
    rows = read("SELECT parent AS category, SUM(amount) AS amount FROM transaction_lines"
                " WHERE month BETWEEN ? AND ? GROUP BY parent",
                (first, last), db_path)
    return rows.set_index("category")["amount"].round(2) + 0.0


def is_investment_income(description: str) -> bool:
    """Whether a description says money was received: a dividend, interest or a capital gain
    distribution (config.INVESTMENT_INCOME), by pass 1's own word matching. A sale, a change in market
    value or another of NOT_INCOME never is, whatever the fund's name says."""
    text = normalize(description)
    if any(categorize.mentions(text, word) for word in NOT_INCOME):
        return False
    return any(categorize.mentions(text, word) for word in config.INVESTMENT_INCOME)


def investment_income(first: str, last: str, db_path: Path | None = None) -> pd.DataFrame:
    """Dividends, interest and capital gain distributions received in the months first through last:
    the positive `investment` rows whose description says so, as account, kind (the account's) and
    amount. Reinvestments, buys, sells, fees and a 401(k)'s change in market value are never income."""
    rows = read(
        "SELECT t.account, a.kind, t.amount, t.description FROM transactions AS t JOIN accounts AS a ON a.name = t.account"
        " WHERE t.category = 'investment' AND t.amount > 0 AND t.month BETWEEN ? AND ?",
        (first, last),
        db_path,
    )
    received = rows["description"].map(is_investment_income).astype(bool)
    return rows.loc[received, ["account", "kind", "amount"]].reset_index(drop=True)


def cash_legs(first: str, last: str, db_path: Path | None = None) -> pd.DataFrame:
    """The cash-account legs of transfers to or from investment and loan accounts in the months first
    through last: month, amount (money out negative) and the partner account's kind."""
    return read(CASH_LEGS_SQL, (first, last), db_path)


def contributions_between(first: str, last: str, db_path: Path | None = None) -> pd.Series:
    """Contributions in the months first through last (`retirement` rows on accounts with a cap),
    summed by cap, to cents."""
    rows = read(
        "SELECT a.cap_key, SUM(t.amount) AS amount FROM transactions AS t JOIN accounts AS a ON a.name = t.account"
        " WHERE t.category = 'retirement' AND a.cap_key IS NOT NULL AND t.month BETWEEN ? AND ? GROUP BY a.cap_key",
        (first, last),
        db_path,
    )
    return rows.set_index("cap_key")["amount"].round(2) + 0.0


def non_cash_investing(first: str, last: str, db_path: Path | None = None) -> float:
    """Payroll deferrals and employer money in the months first through last: `retirement` and
    `employer_match` rows with no transfer partner, which reached the accounts without passing
    through cash."""
    rows = read(
        "SELECT COALESCE(SUM(amount), 0) AS amount FROM transactions"
        " WHERE category IN ('retirement', 'employer_match') AND transfer_id IS NULL AND month BETWEEN ? AND ?",
        (first, last),
        db_path,
    )
    return cents(rows["amount"].iloc[0])


def in_investment_accounts(first: str, last: str, db_path: Path | None = None) -> float:
    """Pay received in investment accounts less the bills paid from them, in the months first through
    last: their lines in an income or spending category, signed, which are in net income but never
    passed through cash. Uncategorized lines are left out, so the cash flow still shows them as not
    explained; of an itemized row, only its categorized lines count."""
    names = named_categories()
    rows = read(
        "SELECT COALESCE(SUM(l.amount), 0) AS amount FROM transaction_lines AS l JOIN accounts AS a ON a.name = l.account"
        " WHERE a.kind IN ('brokerage', 'retirement', 'hsa') AND l.month BETWEEN ? AND ?"
        f" AND l.parent IN ({','.join('?' for _ in names)})",
        (first, last, *names),
        db_path,
    )
    return cents(rows["amount"].iloc[0])


def cards_paid_from_investments(first: str, last: str, db_path: Path | None = None) -> float:
    """What investment accounts paid to credit cards in the months first through last, by the card's side of
    each transfer, since that is what moves the card's balance: the card owes less, and no cash was spent."""
    rows = read(
        "SELECT COALESCE(SUM(leg.amount), 0) AS amount FROM transactions AS leg"
        " JOIN accounts AS account ON account.name = leg.account"
        " JOIN transactions AS partner ON partner.id = leg.transfer_id"
        " JOIN accounts AS partner_account ON partner_account.name = partner.account"
        " WHERE account.kind = 'credit' AND partner_account.kind IN ('brokerage', 'retirement', 'hsa')"
        " AND leg.month BETWEEN ? AND ?",
        (first, last),
        db_path,
    )
    return cents(rows["amount"].iloc[0])


def cash_fees(first: str, last: str, db_path: Path | None = None) -> float:
    """Fees and rebates in cash accounts in the months first through last, signed: their `investment` rows that
    are not income. At Fidelity, one that only swaps cash for a holding is left out, as in month_end_balance. A
    payment to an outside broker that a rule of the user's own files as investment counts here too."""
    rows = read(
        "SELECT l.account, l.amount, l.description, l.parent AS category FROM transaction_lines AS l"
        " JOIN accounts AS a ON a.name = l.account"
        " WHERE a.kind = 'cash' AND l.parent = 'investment' AND l.month BETWEEN ? AND ?",
        (first, last),
        db_path,
    )
    income = (rows["amount"] > 0) & rows["description"].map(is_investment_income).astype(bool)
    fidelity = rows["account"].map(lambda key: config.ACCOUNTS.get(key, {}).get("institution") == "fidelity").astype(bool)
    return cents(rows.loc[~income & ~(fidelity & swaps_holdings(rows)), "amount"].sum())


def unsettled(first: str, last: str, db_path: Path | None = None) -> float:
    """Transfers without their other side and unsorted deposits in cash and card accounts in the months first
    through last, signed. They are in no income or spending, yet a cash account's moved cash, and a card's
    changed what it owes, which the cash flow counts by the card's balance: so a card's payment is added back."""
    rows = read(
        "SELECT COALESCE(SUM(l.amount), 0) AS amount FROM transaction_lines AS l JOIN transactions AS t ON t.id = l.id"
        " JOIN accounts AS a ON a.name = l.account WHERE a.kind IN ('cash', 'credit') AND l.month BETWEEN ? AND ?"
        " AND (l.parent = ? OR (l.parent = 'transfer' AND t.transfer_id IS NULL))",
        (first, last, config.UNSORTED),
        db_path,
    )
    return cents(rows["amount"].iloc[0])


def last_import(db_path: Path | None = None) -> pd.DataFrame:
    """The imports rows of the most recent import run."""
    return read(
        "SELECT file, institution, rows_read, rows_new, rows_duplicate, imported_at FROM imports"
        " WHERE imported_at = (SELECT MAX(imported_at) FROM imports) ORDER BY file",
        db_path=db_path,
    )


def import_summary(imports: pd.DataFrame) -> str:
    """ "3 files, 212 rows, 0 new" for a set of imports rows."""
    files = len(imports)
    return f"{files} file{'s' * (files != 1)}, {int(imports['rows_read'].sum())} rows, {int(imports['rows_new'].sum())} new"
