"""What changes once a year, where the data lives, which accounts exist and the categories.

The other modules read these values. Everything about one person's money (their accounts, the
transfers between them, their pay schedule) is read from accounts.toml in the data folder, or from
accounts.example.toml until that exists, and their own categories from categories.toml, so this
file holds nothing personal. See docs/spec.md, Config.
"""

import os
import re
import tomllib
from datetime import date
from pathlib import Path

# Real data lives outside git: data/ in this repo on the laptop, /data in the container.
DATA_DIR = Path(os.environ.get("FINANCE_DATA_DIR") or Path(__file__).resolve().parent / "data")
DB_PATH = DATA_DIR / "finance.db"
RULES_PATH = DATA_DIR / "rules.csv"  # created from rules.example.csv when missing
EXPORTS_DIR = DATA_DIR / "exports"  # every uploaded file, kept
BUDGET_PATH = DATA_DIR / "budget.toml"  # copied from budget.example.toml and filled in by hand
ACCOUNTS_PATH = DATA_DIR / "accounts.toml"  # copied from accounts.example.toml and made your own
ACCOUNTS_EXAMPLE = Path(__file__).resolve().parent / "accounts.example.toml"
FORMATS_PATH = DATA_DIR / "formats.toml"  # layouts taught on the page, for institutions with no built-in parser
CATEGORIES_PATH = DATA_DIR / "categories.toml"  # categories of your own, added on the page
SPLITS_PATH = DATA_DIR / "splits.csv"  # rows itemized or overridden by hand, on the page
MOVES_PATH = DATA_DIR / "moves.csv"  # what you chose for rows under Between your accounts, on the page
ITEM_RULES_PATH = DATA_DIR / "item_rules.csv"  # product-name rules for receipt items; created from item_rules.example.csv
ITEM_RULES_EXAMPLE = Path(__file__).resolve().parent / "item_rules.example.csv"
RECEIPTS_PATH = DATA_DIR / "receipts.csv"  # receipts typed on the page, one line per item, tax, shipping or discount
RECEIPTS_DIR = DATA_DIR / "receipts"  # PDFs and photos attached to typed receipts: stored and opened, never read
# Sending positions to analyst-desk (desk_send.py). Off unless desk.url is there.
DESK_URL_PATH = DATA_DIR / "desk.url"  # where `desk receive` listens
DESK_TOKEN_PATH = DATA_DIR / "desk.token"  # copied from the desk's computer, never typed or shown
DESK_OUTBOX_PATH = DATA_DIR / "desk_outbox.json"  # the message that waits until it is accepted
FUND_PRICES_PATH = DATA_DIR / "fund_prices.json"  # FXAIX's daily prices, for the S&P 500 line (fund_prices.py)
# Exports saved here are imported by the page itself (see docs/spec.md, Easier updates and finer
# detail, 7a). FINANCE_INBOX_DIR puts it elsewhere; on a server it is inbox/ in the mounted data folder.
INBOX_DIR = Path(os.environ.get("FINANCE_INBOX_DIR") or DATA_DIR / "inbox")

# IRS caps by year. Add next year's row when the IRS announces it
# (401(k) and IRA in October or November, HSA in May).
CAPS = {
    2026: {"401k": 24_500, "roth": 7_500, "hsa": 4_400},
    2027: {"401k": 25_500, "roth": 7_500, "hsa": 4_500},  # 401k and roth: IRS Notice 2026-66, 12 Nov 2026; hsa official
}

# Caps that count employer money. The 401(k) deferral cap doesn't; the HSA cap does.
CAPS_INCLUDE_EMPLOYER = {"hsa"}

INSTITUTION_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
KINDS = {"cash", "brokerage", "retirement", "hsa", "credit", "loan"}
INVESTMENT_KINDS = {"brokerage", "retirement", "hsa"}  # the market moves their balances
DEBT_KINDS = {"credit", "loan"}  # what is owed: their balances are negative
CAP_KEYS = {"401k", "roth", "hsa"}


# The headers that take two brackets, a table for each, in the data folder's files.
SINGLE_BRACKETS = re.compile(r"(?m)^[ \t]*\[[ \t]*(account|transfer|csv|ofx|receipt|line|adjustment|class)[ \t]*\][ \t]*(?:#.*)?\r?$")


def two_brackets(kind: str) -> str:
    """How to write the header of one of a file's lists of tables."""
    return f"write each {kind} under its own [[{kind}]] header, with two brackets on each side"


def load_toml(path: Path, error: type[Exception]) -> dict:
    """A TOML file of yours, read as UTF-8 with or without the byte-order mark Windows editors add.
    Raises `error`, naming the file and what is wrong with it, when it can't be read. TOML's own
    words for single brackets, such as "Cannot declare ('account',) twice", get the remedy added."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
        return tomllib.loads(text)
    except UnicodeDecodeError:
        raise error(f"{path.name} isn't saved as UTF-8 text: save it again with the encoding UTF-8") from None
    except tomllib.TOMLDecodeError as problem:
        single = SINGLE_BRACKETS.search(text)
        raise error(f"{path.name} isn't valid TOML: {problem}" + (f"; {two_brackets(single[1])}" if single else "")) from None


def table_list(raw: dict, kind: str, name: str, error: type[Exception]) -> list[dict]:
    """The [[kind]] tables of a file read by load_toml, [] when it has none. Raises `error`, saying
    how to write the header, for single brackets or a plain value."""
    tables = raw.get(kind, [])
    if not isinstance(tables, list) or not all(isinstance(table, dict) for table in tables):
        raise error(f"{name}: {two_brackets(kind)}")
    return tables


def is_text_list(value) -> bool:
    """Whether a value from one of those files is a list of texts."""
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


class AccountsError(Exception):
    """accounts.toml can't be used. The message names the problem."""


def read_accounts(path: Path) -> dict:
    """Read and check an accounts file. Returns accounts (key to institution, kind, cap_key, name,
    and, at Fidelity, fidelity_label and fidelity_names where given), transfer_pairs, planned_caps,
    contributions_per_year and net_worth_start (a date, or None), in the shapes the rest of the code reads. Raises AccountsError
    naming the first problem, such as two accounts sharing a label or name, which would tie on
    every row that matches it."""
    raw = load_toml(path, AccountsError)
    for section in ("planned", "contributions_per_year"):
        if not isinstance(raw.get(section, {}), dict):
            raise AccountsError(f"{path.name}: write {section} as one [{section}] table, "
                                "with its values on the lines under that header")
    accounts: dict[str, dict] = {}
    labels: dict[str, str] = {}  # each fidelity_label and fidelity_name, uppercased with spaces collapsed: its account
    for number, entry in enumerate(table_list(raw, "account", path.name, AccountsError), start=1):
        key = entry.get("key", "")
        where = f"{path.name}, account {number} ({key or 'no key'})"
        for field in ("key", "name", "kind", "fidelity_label"):
            if not isinstance(entry.get(field, ""), str):
                raise AccountsError(f"{where}: {field} must be text in quotes")
        if not key or key in accounts:
            raise AccountsError(f"{where}: each [[account]] needs a key of its own")
        if not INSTITUTION_NAME.match(str(entry.get("institution", ""))):
            raise AccountsError(f"{where}: institution must be a short lowercase name, like fidelity, bofa, amex or chase")
        if entry.get("kind") not in KINDS:
            raise AccountsError(f"{where}: kind must be one of {', '.join(sorted(KINDS))}")
        if entry.get("cap") not in (None, *CAP_KEYS):
            raise AccountsError(f"{where}: cap must be one of {', '.join(sorted(CAP_KEYS))}, or left out")
        names = entry.get("fidelity_names", [])
        if not isinstance(names, list) or not all(isinstance(name, str) and name.strip() for name in names):
            raise AccountsError(f"{where}: fidelity_names must be a list of names, like [\"ROTH IRA\"]")
        if entry["institution"] == "fidelity" and not (entry.get("fidelity_label") or names):
            raise AccountsError(f"{where}: a Fidelity account needs a fidelity_label (or fidelity_names)")
        for text in [entry.get("fidelity_label", ""), *names]:
            label = " ".join(str(text).upper().split())
            if label in labels:
                raise AccountsError(f"{where}: {label} is {labels[label]}'s too, and each account needs its own "
                                    "fidelity_label and fidelity_names")
            if label:
                labels[label] = key
        accounts[key] = {
            "institution": entry["institution"], "kind": entry["kind"], "cap_key": entry.get("cap"),
            "name": entry.get("name", key),
            **({"fidelity_label": entry["fidelity_label"]} if entry.get("fidelity_label") else {}),
            **({"fidelity_names": list(names)} if names else {}),
        }
    if not accounts:
        raise AccountsError(f"{path.name} lists no [[account]]")
    pairs = []
    for number, entry in enumerate(table_list(raw, "transfer", path.name, AccountsError), start=1):
        pair, hints = entry.get("accounts", []), entry.get("hints", {})
        if not is_text_list(pair) or len(pair) != 2 or pair[0] == pair[1] or any(key not in accounts for key in pair):
            raise AccountsError(f"{path.name}, transfer {number}: accounts must name two different accounts above")
        if not isinstance(hints, dict) or not is_text_list(list(hints.values())):
            raise AccountsError(f"{path.name}, transfer {number}: hints must be a table of texts in quotes, "
                                'like { amex = "PAYMENT" }')
        if any(key not in pair for key in hints):
            raise AccountsError(f"{path.name}, transfer {number}: a hint must belong to one of its two accounts")
        pairs.append({"accounts": tuple(pair), "hints": dict(hints)})
    planned = raw.get("planned", {}).get("caps", [])
    if not is_text_list(planned) or not set(planned) <= CAP_KEYS:
        raise AccountsError(f"{path.name}: [planned] caps must be among {', '.join(sorted(CAP_KEYS))}")
    per_year = raw.get("contributions_per_year", {})
    if set(per_year) != CAP_KEYS or any(not isinstance(count, int) or count < 1 for count in per_year.values()):
        raise AccountsError(f"{path.name}: [contributions_per_year] needs a whole number for each of "
                            f"{', '.join(sorted(CAP_KEYS))}")
    worth = raw.get("net_worth", {})
    start = worth.get("start") if isinstance(worth, dict) else None
    if not isinstance(worth, dict) or set(worth) - {"start"} or (start is not None and type(start) is not date):
        raise AccountsError(f"{path.name}: [net_worth] takes one line, start = a date without quotes or a time, "
                            "like start = 2026-12-22")
    return {"accounts": accounts, "transfer_pairs": pairs, "planned_caps": set(planned), "contributions_per_year": per_year,
            "net_worth_start": start}


ACCOUNTS_SOURCE = ACCOUNTS_PATH if ACCOUNTS_PATH.exists() else ACCOUNTS_EXAMPLE
_settings = read_accounts(ACCOUNTS_SOURCE)
ACCOUNTS = _settings["accounts"]
# Pairs of your own accounts whose legs net out, matched top to bottom.
TRANSFER_PAIRS = _settings["transfer_pairs"]
# Caps with no export to measure yet: the bar assumes they're maxed, and they never count as behind.
PLANNED_CAPS = _settings["planned_caps"]
# Contributions per year for each cap, for the pace slack: 26 biweekly, 24 twice a month, 12 monthly.
CONTRIBUTIONS_PER_YEAR = _settings["contributions_per_year"]
# The day the net worth history starts on ([net_worth] start), or None for all of it: no balance is
# shown for a day before it (queries.net_worth). Spending never reads it.
NET_WORTH_START = _settings["net_worth_start"]


def reload_accounts() -> None:
    """Read the accounts file again, after the page added an account to it. The settings above are
    updated in place, so every module that reads them sees the change without a restart."""
    global ACCOUNTS_SOURCE, NET_WORTH_START
    ACCOUNTS_SOURCE = ACCOUNTS_PATH if ACCOUNTS_PATH.exists() else ACCOUNTS_EXAMPLE
    settings = read_accounts(ACCOUNTS_SOURCE)
    ACCOUNTS.clear()
    ACCOUNTS.update(settings["accounts"])
    TRANSFER_PAIRS[:] = settings["transfer_pairs"]
    PLANNED_CAPS.clear()
    PLANNED_CAPS.update(settings["planned_caps"])
    CONTRIBUTIONS_PER_YEAR.clear()
    CONTRIBUTIONS_PER_YEAR.update(settings["contributions_per_year"])
    NET_WORTH_START = settings["net_worth_start"]
TRANSFER_WINDOW_DAYS = 5
# The same when one side is known to be yours, by its hint or by a rule filing it as transfer; and how
# long such a side waits alone once the other account has later rows.
KNOWN_WINDOW_DAYS = 10
# And at most this long by its own account's rows: a card that is never imported must not hide its payments for good.
LONGEST_WAIT_DAYS = 45
# Receipts (docs/spec.md, 7c): a charge matches a receipt's charge group dated 0 to this many days
# after its ship (or order) date, on a row whose description holds one of the source's hints.
RECEIPT_WINDOW_DAYS = 7
AMAZON_HINTS = ("AMAZON", "AMZN", "AMZ")

# Pass 1 of categorization: rows on investment accounts and every Fidelity account, matched against
# the description as whole words, plurals included ("FEE" matches FEES but not COFFEE or FEEDING);
# first match wins. "contribution" and "employer" only apply on accounts with a cap.
INVESTMENT_ACTIONS = [
    ("EMPLOYER", "employer"),
    ("MATCH", "employer"),
    ("CONTRIBUTION", "contribution"),  # also "Contributions"; no payroll deferral seen in a sample yet
    ("YOU BOUGHT", "internal"),
    ("YOU SOLD", "internal"),
    ("REINVESTMENT", "internal"),
    ("DIVIDEND", "internal"),
    ("CAPITAL GAIN", "internal"),
    ("INTEREST", "internal"),
    ("FEE", "internal"),
    ("CHANGE IN MARKET VALUE", "internal"),  # 401(k) rows, seen in the sample
    ("REVENUE CREDIT", "internal"),
    ("REDEMPTION PAYOUT", "internal"),
]
# The pass-1 words that mean money received: a dividend, interest or a capital gain distribution.
# A positive `investment` row carrying one is investment income on the income statement.
INVESTMENT_INCOME = ["DIVIDEND", "CAPITAL GAIN", "INTEREST"]
PRIOR_YEAR_MARKER = "PRIOR YEAR"  # an IRA or HSA contribution for the previous tax year

# The categories every copy has. Spending ones count as spending; "income" counts as income; the
# rest come from passes 1 and 2 and count as neither.
BUILT_IN_SPENDING = [
    "housing", "groceries", "dining", "gas", "transit", "utilities",
    "subscriptions", "travel", "health", "shopping", "going out", "hobbies", "uncategorized",
]
OTHER_CATEGORIES = ["income", "retirement", "employer_match", "investment", "transfer"]
# A deposit nothing explains yet: neither spending nor income. Only categorize.py gives it, so it is in
# no list above, and its parentheses keep it apart from any category of your own (CATEGORY_NAME).
UNSORTED = "(unsorted)"
# Categories of your own, added on the page, are each spending or income.
CATEGORY_KINDS = ("spending", "income")
# A name of your own: a top-level category or one subcategory. The slash is kept for parent/child.
CATEGORY_NAME = re.compile(r"^[a-z][a-z0-9 &'-]*$")
SUB = "/"  # between a parent and its subcategory: "utilities/electric"
RESERVED_CATEGORIES = {"total"}  # Budget vs actual's last row


class CategoriesError(Exception):
    """categories.toml can't be used. The message names the problem."""


def read_categories(path: Path) -> dict[str, list[str]]:
    """Your own categories from a categories file, {"spending": [...], "income": [...]} in file
    order; both empty when there is no file. Names are lowercased with their spaces collapsed, as
    rules.csv's are. Raises CategoriesError naming the first problem."""
    if not path.exists():
        return {kind: [] for kind in CATEGORY_KINDS}
    raw = load_toml(path, CategoriesError)
    taken = set(BUILT_IN_SPENDING) | set(OTHER_CATEGORIES) | RESERVED_CATEGORIES
    yours: dict[str, list[str]] = {}
    for kind in CATEGORY_KINDS:
        names = raw.get(kind, [])
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise CategoriesError(f"{path.name}: {kind} must be a list of names, like {kind} = [\"pets\"]")
        yours[kind] = []
        for name in (" ".join(name.split()).lower() for name in names):
            if not CATEGORY_NAME.match(name) or len(name) > 30:
                raise CategoriesError(f"{path.name}: {name!r} can't be a category name: up to 30 letters, digits, "
                                      "spaces and & ' -, starting with a letter" + (
                                          " (a slash makes a subcategory: add it under [sub] instead)" if SUB in name else ""))
            if name in taken:
                raise CategoriesError(f"{path.name}: {name!r} is already a category")
            taken.add(name)
            yours[kind].append(name)
    return yours


def read_source_categories(path: Path) -> dict[str, dict[str, str]]:
    """How a bank's own categories map to yours, from categories.toml's [source_categories.<bank>]
    tables: {"amex": {"Restaurant-Restaurant": "dining"}}. Empty when there is no file or no table.
    A mapping only suggests a category for a new rule; rules still decide every row. Each target
    must be a category a rule can name. Raises CategoriesError naming the first problem."""
    if not path.exists():
        return {}
    raw = load_toml(path, CategoriesError).get("source_categories", {})
    if not isinstance(raw, dict):
        raise CategoriesError(f"{path.name}: source_categories must be tables, like [source_categories.amex]")
    yours = read_categories(path)
    subs = read_subcategories(path, yours)
    spending, income = with_yours(yours)
    allowed = {*named(spending, subs), *named(income, subs), *OTHER_CATEGORIES} - {"uncategorized"}
    mappings: dict[str, dict[str, str]] = {}
    for bank, table in raw.items():
        if not INSTITUTION_NAME.match(bank) or not isinstance(table, dict):
            raise CategoriesError(f"{path.name}: [source_categories.{bank}] must be a table of the bank's names and yours")
        mappings[bank] = {}
        for theirs, mine in table.items():
            if not isinstance(mine, str) or " ".join(mine.split()).lower() not in allowed:
                raise CategoriesError(f"{path.name}: [source_categories.{bank}] maps {theirs!r} to {mine!r}, "
                                      "which isn't a category")
            mappings[bank][theirs.strip()] = " ".join(mine.split()).lower()
    return mappings


def read_subcategories(path: Path, yours: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """Subcategories from categories.toml's [sub] table, {"utilities": ["electric", "phone"]}, each
    list in file order; empty when there is none. A parent is a spending or income category, built
    in or yours (never uncategorized, transfer or the others passes 1 and 2 give). Raises
    CategoriesError naming the first problem."""
    if not path.exists():
        return {}
    raw = load_toml(path, CategoriesError).get("sub", {})
    if not isinstance(raw, dict):
        raise CategoriesError(f"{path.name}: sub must be a table, like [sub] then utilities = [\"electric\"]")
    spending, income = with_yours(yours if yours is not None else read_categories(path))
    parents = [name for name in (*spending, *income) if name != "uncategorized"]
    subs: dict[str, list[str]] = {}
    for parent, children in raw.items():
        parent = " ".join(parent.split()).lower()
        if children == [] and parent not in parents:
            continue  # the page keeps an emptied list for its comments, and its category may be gone since
        if parent not in parents:
            raise CategoriesError(f"{path.name}: [sub] {parent!r} isn't a spending or income category, so it can't "
                                  "have subcategories")
        if not isinstance(children, list) or not all(isinstance(child, str) for child in children):
            raise CategoriesError(f"{path.name}: [sub] {parent} must be a list of names, like {parent} = [\"other\"]")
        if parent in subs:
            raise CategoriesError(f"{path.name}: [sub] {parent} is listed twice")
        subs[parent] = []
        for child in (" ".join(child.split()).lower() for child in children):
            if not CATEGORY_NAME.match(child) or len(child) > 30:
                raise CategoriesError(f"{path.name}: {parent}/{child} can't be a subcategory: up to 30 letters, "
                                      "digits, spaces and & ' -, starting with a letter")
            if child in subs[parent]:
                raise CategoriesError(f"{path.name}: {parent}/{child} is listed twice")
            subs[parent].append(child)
    return {parent: children for parent, children in subs.items() if children}


def parent(name: str) -> str:
    """A category's top level: "utilities/electric" counts as "utilities"; a top-level name is its own."""
    return name.split(SUB, 1)[0]


def named(parents: list[str], subs: dict[str, list[str]]) -> list[str]:
    """Each parent followed by its subcategories as parent/child, in order."""
    return [name for top in parents for name in (top, *(f"{top}{SUB}{child}" for child in subs.get(top, [])))]


def with_yours(yours: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """The spending and income categories with your own added: yours before uncategorized, which
    stays last, and after income."""
    return [*BUILT_IN_SPENDING[:-1], *yours["spending"], "uncategorized"], ["income", *yours["income"]]


YOUR_CATEGORIES = read_categories(CATEGORIES_PATH)
# What counts as spending (the ring, Budget vs actual, expenses) and what counts as income: top-level
# names only, since every measure sums by a row's parent.
SPENDING_CATEGORIES, INCOME_CATEGORIES = with_yours(YOUR_CATEGORIES)
SUBCATEGORIES = read_subcategories(CATEGORIES_PATH, YOUR_CATEGORIES)


def spending_names() -> list[str]:
    """Every name that counts as spending, subcategories included, each after its parent: what a
    budget line, a rule or a split line may name."""
    return named(SPENDING_CATEGORIES, SUBCATEGORIES)


def income_names() -> list[str]:
    """Every name that counts as income, subcategories included."""
    return named(INCOME_CATEGORIES, SUBCATEGORIES)


def all_categories() -> list[str]:
    """Every category a rule can name: spending, then income (each with its subcategories), then the rest."""
    return list(dict.fromkeys([*spending_names(), *income_names(), *OTHER_CATEGORIES]))


def reload_categories() -> None:
    """Read categories.toml again, after the page (or a hand edit) changed it. The lists above are
    updated in place, so every module and picker that reads them sees the change without a restart."""
    yours = read_categories(CATEGORIES_PATH)
    subs = read_subcategories(CATEGORIES_PATH, yours)
    spending, income = with_yours(yours)
    YOUR_CATEGORIES.clear()
    YOUR_CATEGORIES.update(yours)
    SPENDING_CATEGORIES[:] = spending
    INCOME_CATEGORIES[:] = income
    SUBCATEGORIES.clear()
    SUBCATEGORIES.update(subs)
