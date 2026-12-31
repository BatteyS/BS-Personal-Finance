"""Recompute every transaction's category and transfer_id, in five passes.

    uv run categorize.py                              # recategorize every row
    uv run categorize.py --report                     # then list uncategorized merchants
    uv run categorize.py --report --month 2026-10     # just one month's

Pass 1 sorts rows on investment accounts by their Fidelity action. Pass 2 pairs transfers between
your own accounts: the pairs in accounts.toml, then any two rows whose words say money moved. What you
chose for a row on the page (moves.csv) comes before its words and a rule that says transfer. Pass 3
applies rules.csv to whatever is left, and says what a row no rule names is. Pass 4 rebuilds the
splits table from splits.csv, and pass 5 the receipts and receipt_items tables from the receipt files
kept in EXPORTS_DIR and receipts.csv. Nothing is edited by hand, so a new rule recategorizes past
months too. See docs/spec.md: Categorization and Rules.

The report prints real merchant totals: on real data, run it in your own terminal.
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import dropwhile
from pathlib import Path

import config
import db
from load import LoadError, csv_rows, normalize

RULES_EXAMPLE = Path(__file__).resolve().parent / "rules.example.csv"
# A transfer between two of these is a rollover, never a contribution.
ROLLOVER_KINDS = {"retirement", "hsa"}


class RulesError(Exception):
    """rules.csv has a line that can't be used. The message names the line."""


# The columns rules.csv may have beyond pattern, category and match: conditions a row must meet.
CONDITIONS = ["account", "min", "max"]


def read_text(path: Path, error: type[Exception]) -> io.StringIO:
    """A CSV file of yours as text for the csv module. Raises `error` when it isn't UTF-8,
    or when a quote is never closed and would swallow the lines after it."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
        csv_rows(text)
    except UnicodeDecodeError:
        raise error(f"{path.name} isn't saved as UTF-8 (in Excel, save it as CSV UTF-8)") from None
    except LoadError as problem:
        raise error(f"{path.name}, {str(problem).split('. The file may')[0]}") from None
    return io.StringIO(text, newline="")


def condition_amount(text: str | None, where: str, name: str) -> float | None:
    """A min or max cell as dollars, None when empty. Raises RulesError for anything else."""
    text = (text or "").strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        amount = float(text)
    except ValueError:
        amount = math.nan
    if not math.isfinite(amount):  # "nan" and "inf" read as numbers, but limit nothing
        raise RulesError(f"{where}: {name} must be an amount in dollars, not {text!r}")
    if amount < 0:
        raise RulesError(f"{where}: {name} is the amount without its sign, so it can't be negative")
    return round(amount, 2)


def read_rules(path: Path) -> list[dict]:
    """The rules in file order. Raises RulesError on a file that isn't UTF-8 and on a line with an
    empty pattern, an unknown category or match type, a regex that doesn't compile, an account that
    isn't one of yours, or a min or max that isn't an amount (or a min above the max). account, min
    and max are optional columns; a rule applies only where each one it fills in holds."""
    rules = []
    with read_text(path, RulesError) as file:
        reader = csv.DictReader(file)
        if not {"pattern", "category", "match"} <= set(reader.fieldnames or []):
            raise RulesError(f"{path.name}: the first line must name the columns pattern, category, match")
        for name in reader.fieldnames or []:
            if name not in CONDITIONS and name.strip().lower() in CONDITIONS:
                raise RulesError(f"{path.name}: the first line has {name!r}; write it {name.strip().lower()}, "
                                 "or its conditions don't count")
        for row in reader:
            line = reader.line_num  # the file's own, blank lines counted
            pattern = (row["pattern"] or "").strip()
            category = (row["category"] or "").strip().lower()
            match = (row["match"] or "contains").strip().lower()
            where = f"{path.name} line {line}"
            if not pattern:
                raise RulesError(f"{where}: the pattern is empty")
            if category not in config.all_categories():
                raise RulesError(f"{where}: {category!r} isn't a category (add it under Categories in the "
                                 "sidebar, or use one listed there)")
            if match == "contains":
                regex = re.compile(re.escape(normalize(pattern)))
            elif match == "regex":
                try:
                    regex = re.compile(pattern, re.IGNORECASE)
                except re.error as error:
                    raise RulesError(f"{where}: the regex doesn't compile ({error})") from None
            else:
                raise RulesError(f"{where}: match must be contains or regex, not {match!r}")
            account = (row.get("account") or "").strip()
            if account and account not in config.ACCOUNTS:
                raise RulesError(f"{where}: {account!r} isn't one of your accounts (use its key from accounts.toml)")
            low, high = condition_amount(row.get("min"), where, "min"), condition_amount(row.get("max"), where, "max")
            if low is not None and high is not None and low > high:
                raise RulesError(f"{where}: min is above max, so the rule could never apply")
            rules.append({"line": line, "pattern": pattern, "category": category, "match": match, "regex": regex,
                          "account": account or None, "min": low, "max": high})
    return rules


def rule_matches(rule: dict, row: dict | str) -> bool:
    """Whether a rule applies to a row (account, amount, description), or to a description alone,
    where only the pattern is checked. The amount compared is the row's, without its sign."""
    if isinstance(row, str):
        return bool(rule["regex"].search(normalize(row)))
    if not rule["regex"].search(normalize(row["description"])):
        return False
    if rule.get("account") and row.get("account") != rule["account"]:
        return False
    size = round(abs(row.get("amount") or 0.0), 2)
    return not ((rule.get("min") is not None and size < rule["min"])
                or (rule.get("max") is not None and size > rule["max"]))


def ensure_rules_file(path: Path | None = None) -> Path:
    """The live rules file, created from rules.example.csv the first time."""
    path = path or config.RULES_PATH
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(RULES_EXAMPLE, path)
    return path


def merchant_key(description: str) -> str:
    """The description without digits or the punctuation around them, so one merchant's rows group
    together: "COSTCO WHSE #0123 CHICAGO IL" becomes "COSTCO WHSE CHICAGO IL"."""
    words = (re.sub(r"\d+", "", word).strip("#*-.,:;/'\"()") for word in normalize(description).split())
    return " ".join(word for word in words if word)


def only_prefixes(words: list[str]) -> bool:
    """Whether nothing in the words says more than which payment app was used: "TST*", not "SQ *76"."""
    return all(word.strip("#*-.,:;/'\"()") in PAYMENT_PREFIXES | {""} for word in words)


def suggested_pattern(descriptions: list[str]) -> str:
    """A contains pattern that every one of a merchant's descriptions matches: their shared leading
    words, stopping at the first later word with a digit in it (a store or phone number).
    "COSTCO WHSE #0123 CHICAGO IL" becomes "COSTCO WHSE"; "7-ELEVEN 00036 CHICAGO IL" becomes "7-ELEVEN".
    Never a payment app's prefix alone ("TST*"), which would match everything paid that way, unless a
    description holds nothing else. With no shared words to go on, it is the first description, which
    may match that one alone. A bank's words for a debit card purchase (CARD_WORDS) are left out, since
    every such purchase has them."""
    descriptions = [CARD_WORDS.sub("", normalize(text)) or text for text in descriptions]
    shared: list[str] = []
    for words in zip(*(normalize(description).split() for description in descriptions)):
        if len(set(words)) > 1 or (not only_prefixes(shared) and re.search(r"\d", words[0])):
            break
        shared.append(words[0])
    while shared and not re.search(r"[A-Z0-9]", shared[-1]):
        shared.pop()  # a trailing "-" or "#" says nothing
    if shared and not only_prefixes(shared):
        return " ".join(shared)
    if shared:  # what follows the prefix differs, by a store number say: go on from the merchant's name
        names = [" ".join(dropwhile(lambda word: only_prefixes([merchant_key(word)]), normalize(description).split()))
                 for description in descriptions]
        return suggested_pattern(names) if all(names) else normalize(descriptions[0])
    # No leading word in common. The longest merchant-key word is a piece of every description, unless
    # digits sat inside it.
    longest = max((word for word in merchant_key(descriptions[0]).split() if word not in PAYMENT_PREFIXES),
                  key=len, default="")
    if longest and all(longest in normalize(description) for description in descriptions):
        return longest
    return normalize(descriptions[0])


# How Fidelity's rows begin for a purchase with its debit card, and for a bill taken from the account.
CARD_PURCHASE = "DEBIT CARD PURCHASE"
DIRECT_DEBIT = "DIRECT DEBIT"
# The same words, and Bank of America's, which a date may follow.
CARD_WORDS = re.compile(rf"^(?:{CARD_PURCHASE}|CHECKCARD(?: \d{{4}})?)(?: |$)")


def takes_pass_1(row: dict) -> bool:
    """Whether a row goes through pass 1: rows on investment accounts, and every Fidelity row,
    since Fidelity's cash accounts also sweep into a money market that pays dividends."""
    account = config.ACCOUNTS.get(row["account"], {})
    return account.get("kind") in config.INVESTMENT_KINDS or account.get("institution") == "fidelity"


def mentions(text: str, pattern: str) -> bool:
    """Whether normalized text carries the pattern as whole words, plural included: FEE matches
    FEES but not COFFEE or FEEDING."""
    return re.search(r"\b" + re.escape(normalize(pattern)) + r"S?\b", text) is not None


def investment_category(description: str, cap_key: str | None) -> str | None:
    """Pass 1 for one row: retirement, employer_match, investment, or None to leave it to passes 2
    and 3. Patterns match whole words, plurals included. A debit card purchase is always left: its
    text is a merchant's name, whatever words are in it. So is a direct debit, except on an account
    with a cap, where it may be a contribution."""
    text = normalize(description)
    if text.startswith(CARD_PURCHASE) or (cap_key is None and text.startswith(DIRECT_DEBIT)):
        return None
    for pattern, kind in config.INVESTMENT_ACTIONS:
        if not mentions(text, pattern):
            continue
        if kind == "internal":
            return "investment"
        if cap_key is None:
            continue  # contribution words mean nothing on an account without a cap
        if kind == "contribution" or cap_key in config.CAPS_INCLUDE_EMPLOYER:
            return "retirement"
        return "employer_match"
    return None


def days_apart(first: dict, second: dict) -> int:
    """Calendar days between two rows' dates, in either order."""
    return abs((date.fromisoformat(first["date"]) - date.fromisoformat(second["date"])).days)


def kind_of(row: dict) -> str:
    """The kind of the account a row is on: cash, brokerage, retirement, hsa, credit or loan."""
    return config.ACCOUNTS.get(row["account"], {}).get("kind", "")


def link(first: dict, second: dict, categories: dict[str, str], transfer_ids: dict[str, str]) -> None:
    """Mark two rows as the legs of one transfer. A retirement leg stays retirement when its partner
    isn't a retirement or HSA account (a contribution paid from cash); otherwise both are transfers."""
    for leg, partner in ((first, second), (second, first)):
        transfer_ids[leg["id"]] = partner["id"]
    for leg, partner in ((first, second), (second, first)):
        keep = categories.get(leg["id"]) == "retirement" and kind_of(partner) not in ROLLOVER_KINDS
        categories[leg["id"]] = "retirement" if keep else "transfer"


def fits_side(row: dict, hint: str, both_at_fidelity: bool) -> bool:
    """Whether a row's description lets it be a leg on its side of a pair: it holds the side's hint
    or, on a side without one, isn't a debit card purchase, nor a direct debit when both accounts are
    at Fidelity (money between those is never a direct debit, but a card's payment can be one)."""
    text = normalize(row["description"])
    if hint:
        return hint in text
    return not (text.startswith(CARD_PURCHASE) or (both_at_fidelity and text.startswith(DIRECT_DEBIT)))


def pair_transfers(rows: list[dict], categories: dict[str, str], transfer_ids: dict[str, str]) -> None:
    """Pass 2: pair each leg leaving one of your accounts with the leg arriving at the other.

    Same amount to the cent, at most TRANSFER_WINDOW_DAYS apart in either direction, each fitting its
    side (fits_side). One-to-one: leaving legs in date order, each taking the closest unused arriving leg.
    """
    for pair in config.TRANSFER_PAIRS:
        accounts = set(pair["accounts"])
        hints = {account: normalize(hint) for account, hint in pair["hints"].items()}
        at_fidelity = all(config.ACCOUNTS.get(account, {}).get("institution") == "fidelity" for account in accounts)
        candidates = [
            row for row in rows
            if row["account"] in accounts
            and row["id"] not in transfer_ids
            and categories.get(row["id"]) in (None, "retirement")
            and fits_side(row, hints.get(row["account"], ""), at_fidelity)
        ]
        leaving = sorted((row for row in candidates if row["amount"] < 0), key=lambda row: (row["date"], row["id"]))
        arriving = [row for row in candidates if row["amount"] > 0]
        for out in leaving:
            options = [
                row for row in arriving
                if row["id"] not in transfer_ids
                and row["id"] not in out.get("apart", ())
                and row["account"] != out["account"]
                and round(row["amount"], 2) == round(-out["amount"], 2)
                and days_apart(row, out) <= config.TRANSFER_WINDOW_DAYS
            ]
            if options:
                partner = min(options, key=lambda row: (days_apart(row, out), row["date"], row["id"]))
                link(out, partner, categories, transfer_ids)


# Words that say a row moved money, whatever the bank.
MOVE_WORDS = re.compile(r"\b(?:WIRED?|TRANSFER(?:S|RED)?|XFER|TRNSFR|TFR|EFT|MONEYLINE|ELECTRONIC FUNDS|ROLLOVER)\b")
# Words that say it isn't a move between your accounts, whatever else the row says.
NOT_A_MOVE = re.compile(rf"{CARD_WORDS.pattern}|\b(?:{DIRECT_DEBIT}|ZELLE|VENMO|PAYPAL|CASH ?APP|APPLE CASH|FEES?|"
                        r"REFUND(?:ED)?|RETURN(?:ED)?|REVERSAL|REVERSED)\b")
# Words that say only that money went in or out. "(Cash)" is Fidelity's own ending.
PLAIN_WORDS = {"WITHDRAWAL", "WITHDRAWALS", "DEPOSIT", "DEPOSITS", "DEBIT", "CREDIT", "CASH", "ONLINE", "ELECTRONIC", "ACCOUNT"}


def hinted_partners(row: dict) -> list[str]:
    """The accounts a row's own words name as its other side: those of the transfer pairs whose hint for
    this side it holds. Empty for a debit card purchase, and for money leaving a card or coming from one,
    since a card's pair is for its payments."""
    text = normalize(row["description"])
    if CARD_WORDS.search(text) or (kind_of(row) == "credit" and row["amount"] < 0):
        return []
    partners = []
    for pair in config.TRANSFER_PAIRS:
        hint = normalize(pair["hints"].get(row["account"], ""))
        if hint and hint in text:
            partners += [key for key in pair["accounts"] if key != row["account"]
                         and not (config.ACCOUNTS[key]["kind"] == "credit" and row["amount"] > 0)]
    return partners


def says_moved(row: dict) -> bool:
    """Whether a row's words say it moved money, and nothing in them says it wasn't between accounts."""
    text = normalize(row["description"])
    return bool(MOVE_WORDS.search(text)) and not NOT_A_MOVE.search(text)


def move_sign(row: dict, ruled: str) -> str:
    """What makes a row pass 2 left a possible leg of a transfer, given its rule category: "rule" (a rule
    files it as transfer), "hint" (it holds its side's hint), "words" (they say money moved), "plain"
    (all its words are PLAIN_WORDS, so only a "rule" row may take it), or "" when it can't be one. On a
    card or a loan nothing but a rule or a hint makes one: any other row there is a purchase or a refund."""
    if ruled == "transfer":
        return "rule"
    if ruled != "uncategorized":
        return ""
    if hinted_partners(row):
        return "hint"
    if kind_of(row) in config.DEBT_KINDS:
        return ""
    if says_moved(row):
        return "words"
    words = set(merchant_key(row["description"]).split())
    return "plain" if words and words <= PLAIN_WORDS else ""


def hint_allows(row: dict, other: dict, signs: dict[str, str]) -> bool:
    """Whether a row's hint lets another row be its other side. A row with only a hint to go on, such as a
    card payment, fits no other account than those the hint is for; but a payment on the card's own side
    also fits a row a rule files as transfer, since a card may be paid from an account without a pair."""
    if signs[row["id"]] != "hint" or other["account"] in hinted_partners(row) or says_moved(row):
        return True
    return kind_of(row) in config.DEBT_KINDS and signs[other["id"]] == "rule"


def may_be_legs(first: dict, second: dict, signs: dict[str, str]) -> bool:
    """Whether two rows of one size could be the two sides of a transfer: opposite, on two accounts, and
    near enough in time for what their signs say (move_sign, hint_allows)."""
    found = {signs[first["id"]], signs[second["id"]]}
    if first["account"] == second["account"] or (first["amount"] < 0) == (second["amount"] < 0):
        return False
    if second["id"] in first.get("apart", ()):
        return False
    if "plain" in found and "rule" not in found:
        return False
    if not (hint_allows(first, second, signs) and hint_allows(second, first, signs)):
        return False
    return days_apart(first, second) <= (config.KNOWN_WINDOW_DAYS if found & {"rule", "hint"} else config.TRANSFER_WINDOW_DAYS)


def nearest_legs(leaving: list[dict], arriving: list[dict], signs: dict[str, str]) -> list[tuple[dict, dict]]:
    """The leaving rows, in date order, each with the nearest arriving row still free that may be its other
    side (may_be_legs), as pair_transfers does. A row left over is in no pair."""
    free, legs = list(arriving), []
    for out in leaving:
        options = [row for row in free if may_be_legs(out, row, signs)]
        if options:
            partner = min(options, key=lambda row: (days_apart(row, out), row["date"], row["id"]))
            free.remove(partner)
            legs.append((out, partner))
    return legs


def only_matching(leaving: list[dict], arriving: list[dict], signs: dict[str, str]) -> list[tuple[dict, dict]]:
    """The pairs when there is exactly one way to give every row its other side, else none. While there is
    one way only, some leaving row always has a single partner left, so those are taken one by one."""
    if len(leaving) != len(arriving):
        return []
    open_rows = [(out, [row for row in arriving if may_be_legs(out, row, signs)]) for out in leaving]
    legs = []
    while open_rows:
        forced = next((entry for entry in open_rows if len(entry[1]) == 1), None)
        if forced is None:
            return []
        out, [partner] = forced
        legs.append((out, partner))
        open_rows = [(other, [row for row in options if row is not partner]) for other, options in open_rows if other is not out]
    return legs


def clear_matches(rows: list[dict], signs: dict[str, str]) -> list[tuple[dict, dict]]:
    """The (leaving, arriving) pairs among rows of one size, in date order, that can only be each other's
    legs. Rows that may be legs of each other are taken together. When all of them leave one account and
    arrive at one other, which is whose changes no total, so they pair by date, and a side that isn't in
    yet leaves only its own row alone (nearest_legs). Otherwise they pair only when they can in one way
    (only_matching), such as money passed on through a third account."""
    left, matches = list(rows), []
    while left:
        group = [left.pop(0)]
        for row in group:  # grows while it is read
            near = [other for other in left if may_be_legs(row, other, signs)]
            group += near
            left = [other for other in left if other not in near]
        group.sort(key=lambda row: (row["date"], row["id"]))
        leaving, arriving = [row for row in group if row["amount"] < 0], [row for row in group if row["amount"] > 0]
        one_way = len({row["account"] for row in leaving}) == len({row["account"] for row in arriving}) == 1
        matches += (nearest_legs if one_way else only_matching)(leaving, arriving, signs)
    return matches


def only_candidate(row: dict, rows: list[dict], signs: dict[str, str]) -> dict | None:
    """The one row that may be a row's other side (may_be_legs), or None when there is none or a choice."""
    found = [other for other in rows if may_be_legs(row, other, signs)]
    return found[0] if len(found) == 1 else None


def pair_by_words(rows: list[dict], ruled: dict[str, str], categories: dict[str, str], transfer_ids: dict[str, str]) -> None:
    """Pass 2, second step: pair the rows pair_transfers left, on any two of your accounts, when both say
    they moved money (move_sign) and the match is clear (clear_matches). Then a row a rule files as
    transfer takes a plainly worded partner ("Withdrawal"), when each is the other's only candidate.
    `ruled` is the rule category of each row pass 1 left; a rule that names a real category keeps its row out."""
    by_size: dict[float, list[dict]] = defaultdict(list)
    for row in rows:
        if row["id"] not in transfer_ids and categories.get(row["id"]) in (None, "retirement"):
            by_size[round(abs(row["amount"]), 2)].append(row)
    for same in by_size.values():
        if len({row["account"] for row in same}) < 2 or len({row["amount"] < 0 for row in same}) < 2:
            continue
        signs = {row["id"]: move_sign(row, ruled.get(row["id"], "uncategorized")) for row in same}
        for leaving, arriving in clear_matches([row for row in same if signs[row["id"]] in ("rule", "hint", "words")], signs):
            link(leaving, arriving, categories, transfer_ids)
        left = [row for row in same if signs[row["id"]] and row["id"] not in transfer_ids]
        partners = [(row, only_candidate(row, left, signs)) for row in left if signs[row["id"]] == "rule"]
        for row, partner in partners:
            if partner and only_candidate(partner, left, signs) is row:
                link(row, partner, categories, transfer_ids)


def waits_for_other_side(row: dict, last_days: dict[str, str]) -> bool:
    """Whether a row alone still counts as a transfer: it holds its side's hint, and no account it names
    has rows more than KNOWN_WINDOW_DAYS after it, by when its other side would be here, nor its own account
    more than LONGEST_WAIT_DAYS after it. Never on a card or a loan, where a payment's words alone may be a
    refund's. `last_days` is each account's newest row's day."""
    partners = hinted_partners(row)
    if not partners or kind_of(row) in config.DEBT_KINDS:
        return False
    there = max((last_days[key] for key in partners if key in last_days), default=row["date"])

    def later(day: str) -> int:
        return (date.fromisoformat(day) - date.fromisoformat(row["date"])).days

    return later(there) <= config.KNOWN_WINDOW_DAYS and later(last_days[row["account"]]) <= config.LONGEST_WAIT_DAYS


def unexplained_deposit(row: dict) -> bool:
    """Whether a row with no partner and no rule is money in that nothing explains. On a cash or investment
    account that is any but a debit card's refund; on a card or a loan only a payment, by its hint, since
    every other one there is a refund, which lowers spending."""
    if row["amount"] <= 0:
        return False
    if kind_of(row) == "cash" or kind_of(row) in config.INVESTMENT_KINDS:
        return not CARD_WORDS.search(normalize(row["description"]))
    return bool(hinted_partners(row))


def lone_category(row: dict, last_days: dict[str, str], by_hand: bool) -> str:
    """Pass 3 for a row with no partner and no rule: transfer while it waits for its other side,
    config.UNSORTED for a deposit nothing explains, or uncategorized, which is spending. A row itemized
    by hand never waits, since a transfer can't be itemized."""
    if not by_hand and waits_for_other_side(row, last_days):
        return "transfer"
    return config.UNSORTED if unexplained_deposit(row) else "uncategorized"


def marked_category(row: dict, ruled: str, mark: str) -> str:
    """Pass 3 for a row marked OUTSIDE or UNDECIDED: a rule still names a real category, but not transfer.
    Otherwise money out is ordinary spending, and money in is income from outside, or unsorted while undecided."""
    if ruled not in ("transfer", "uncategorized"):
        return ruled
    if row["amount"] < 0:
        return "uncategorized"
    return "income" if mark == OUTSIDE else config.UNSORTED


def may_be_move(row: dict, deposits: list[dict]) -> bool:
    """Whether uncategorized money out may be a move between your accounts: its words say it moved, or one of
    the `deposits` is its amount, on another account and at most KNOWN_WINDOW_DAYS away. Never a
    purchase on a card or a loan, nor one with a debit card."""
    if kind_of(row) in config.DEBT_KINDS or CARD_WORDS.search(normalize(row["description"])):
        return False
    return says_moved(row) or any(
        round(deposit["amount"], 2) == round(-row["amount"], 2) and deposit["account"] != row["account"]
        and days_apart(row, deposit) <= config.KNOWN_WINDOW_DAYS for deposit in deposits)


def is_listed_pair(out: dict, into: dict) -> bool:
    """Whether two linked rows are a match of pass 2's first step, a pair in accounts.toml, and not of its second."""
    if days_apart(out, into) > config.TRANSFER_WINDOW_DAYS:
        return False
    for pair in config.TRANSFER_PAIRS:
        if {out["account"], into["account"]} == set(pair["accounts"]):
            at_fidelity = all(config.ACCOUNTS[key]["institution"] == "fidelity" for key in pair["accounts"])
            if all(fits_side(row, normalize(pair["hints"].get(row["account"], "")), at_fidelity) for row in (out, into)):
                return True
    return False


def rule_category(row: dict | str, rules: list[dict]) -> str:
    """Pass 3: the category of the first rule that applies to the row, subcategory and all
    ("utilities/electric"), or uncategorized. Given a description alone, only patterns are checked."""
    for rule in rules:
        if rule_matches(rule, row):
            return rule["category"]
    return "uncategorized"


class SplitsError(Exception):
    """splits.csv can't be read at all. The message names the problem."""


class MovesError(Exception):
    """moves.csv can't be read at all. The message names the problem."""


MOVE_COLUMNS = ["id", "choice"]
# What moves.csv says of a row: it is between your accounts; it is from outside, so it is never paired and never
# waits; or it is neither yet, and stays unpaired until you choose. A pair you said is no match is one line,
# "not:" and the other row's id: the two are never paired with each other, and undecided until a later line says more.
MINE, OUTSIDE, UNDECIDED = "mine", "outside", "undecided"
NOT_WITH = "not:"


def read_moves(path: Path | None = None) -> list[dict]:
    """moves.csv's lines, each with id, choice (as written) and its line in the file (file_line); empty when
    there is no file. Raises MovesError when the file can't be read as one."""
    path = path or config.MOVES_PATH
    if not path.exists():
        return []
    with read_text(path, MovesError) as file:
        reader = csv.DictReader(file)
        if not set(MOVE_COLUMNS) <= set(reader.fieldnames or []):
            raise MovesError(f"{path.name}: the first line must name the columns {', '.join(MOVE_COLUMNS)}")
        return [{"id": (row["id"] or "").strip(), "choice": (row["choice"] or "").strip(), "file_line": reader.line_num}
                for row in reader]


def move_choices() -> tuple[dict[str, str], dict[str, set[str]]]:
    """What moves.csv says: each marked row's MINE, OUTSIDE or UNDECIDED, and for each row the ones it is never
    paired with. A row's last line counts. Both empty when the file can't be read, which move_problems reports."""
    try:
        lines = read_moves()
    except (MovesError, OSError):
        lines = []
    marks: dict[str, str] = {}
    apart: dict[str, set[str]] = defaultdict(set)
    for line in lines:
        if line["choice"] in (MINE, OUTSIDE, UNDECIDED):
            marks[line["id"]] = line["choice"]
        elif line["choice"].startswith(NOT_WITH):
            other = line["choice"].removeprefix(NOT_WITH)
            apart[line["id"]].add(other)
            apart[other].add(line["id"])
            marks[line["id"]] = marks[other] = UNDECIDED
    return marks, dict(apart)


def move_problems(connection: sqlite3.Connection) -> list[dict]:
    """What is wrong with moves.csv: one problem, {"id", "reason"}, per line that isn't used, or one for the
    whole file when it can't be read. For the import panel."""
    try:
        lines = read_moves()
    except (MovesError, OSError) as error:
        reason = str(error) if isinstance(error, MovesError) else f"it can't be read ({type(error).__name__})"
        return [{"id": "", "reason": reason}]
    known = {row_id for (row_id,) in connection.execute("SELECT id FROM transactions")} if lines else set()
    problems = []
    for line in lines:
        pair = line["choice"].startswith(NOT_WITH)
        if not pair and line["choice"] not in (MINE, OUTSIDE, UNDECIDED):
            problems.append({"id": line["id"], "reason": f"moves.csv line {line['file_line']}: {line['choice']!r} isn't a choice"})
        elif not {line["id"], *([line["choice"].removeprefix(NOT_WITH)] if pair else [])} <= known:
            problems.append({"id": line["id"], "reason": "its row isn't among the transactions (an export not imported here?)"})
    return problems


SPLIT_COLUMNS = ["id", "line", "category", "amount", "memo"]


def read_splits(path: Path | None = None) -> dict[str, list[dict]]:
    """splits.csv's lines by row id, each list in line order; empty when there is no file. Each line
    has category (as written, lowercased), amount (signed as its row's is) and memo. Raises
    SplitsError when the file can't be read as one; a line that can't be used is check_splits' to report."""
    path = path or config.SPLITS_PATH
    if not path.exists():
        return {}
    splits: dict[str, list[dict]] = {}
    with read_text(path, SplitsError) as file:
        reader = csv.DictReader(file)
        if not set(SPLIT_COLUMNS[:4]) <= set(reader.fieldnames or []):
            raise SplitsError(f"{path.name}: the first line must name the columns {', '.join(SPLIT_COLUMNS)}")
        for row in reader:
            number = reader.line_num  # the file's own, blank lines counted
            try:
                amount = round(float((row["amount"] or "").strip()), 2)
                line = int((row["line"] or "").strip())
            except ValueError:
                amount, line = None, number  # check_splits reports the row
            splits.setdefault((row["id"] or "").strip(), []).append(
                {"line": line, "category": " ".join((row["category"] or "").split()).lower(), "amount": amount,
                 "memo": (row.get("memo") or "").strip(), "file_line": number,
                 "raw_amount": (row["amount"] or "").strip()})  # kept as typed, for a rewrite of the file
    for lines in splits.values():
        lines.sort(key=lambda entry: entry["line"])
    return splits


def check_splits(splits: dict[str, list[dict]], rows: dict[str, dict]) -> tuple[dict[str, list[dict]], list[dict]]:
    """The splits that can be used, and a problem for each that can't (its row id, the row's date and
    description when it exists, and why). A split is used only whole: its row exists and isn't a
    transfer, contribution or investment row; every line names a spending or income category or
    subcategory and has an amount; and the lines add up to the row's amount to the cent. rows is
    each row's id: {"amount", "category" (after passes 1 to 3), "date", "description"}."""
    allowed = set(config.spending_names()) | set(config.income_names())
    usable, problems = {}, []
    for row_id, lines in splits.items():
        row = rows.get(row_id)

        def problem(reason: str) -> None:
            problems.append({"id": row_id, "date": row and row["date"], "description": row and row["description"],
                             "reason": reason})

        if row is None:
            problem("its row isn't among the transactions (an export not imported here?)")
        elif row["category"] in config.OTHER_CATEGORIES and row["category"] not in config.INCOME_CATEGORIES:
            problem(f"it is a {row['category']} row, which can't be split")
        elif bad := next((entry for entry in lines if entry["category"] not in allowed), None):
            problem(f"splits.csv line {bad['file_line']}: {bad['category']!r} isn't a spending or income category")
        elif bad := next((entry for entry in lines if entry["amount"] is None), None):
            problem(f"splits.csv line {bad['file_line']}: the line or amount isn't a number")
        elif round(sum(entry["amount"] for entry in lines), 2) != round(row["amount"], 2):
            problem(f"its lines add up to {sum(entry['amount'] for entry in lines):.2f}, not the row's {row['amount']:.2f}")
        else:
            usable[row_id] = lines
    return usable, problems


def categorize(connection: sqlite3.Connection, rules: list[dict], splits: dict[str, list[dict]] | None = None,
               item_rules: list[dict] | None = None) -> Counter[str]:
    """Recompute category, subcategory and transfer_id for every row, then the splits table from
    splits.csv (or `splits`, as read_splits gives them), then the receipts tables (rebuild_receipts;
    `item_rules` is item_rules.csv as read, or read here); return how many rows got each top-level
    category. A split that doesn't check out leaves its row to the rules. What moves.csv says of a row comes
    before a rule that says transfer; a row itemized by hand is never marked as between your accounts."""
    rows = [
        dict(zip(("id", "account", "date", "amount", "description"), values))
        for values in connection.execute("SELECT id, account, date, amount, description FROM transactions ORDER BY date, id")
    ]
    categories: dict[str, str] = {}
    transfer_ids: dict[str, str] = {}
    for row in rows:
        if takes_pass_1(row):
            category = investment_category(row["description"], config.ACCOUNTS[row["account"]]["cap_key"])
            if category:
                categories[row["id"]] = category
    marks, apart = move_choices()
    marks = {row_id: mark for row_id, mark in marks.items() if row_id not in categories}  # a row pass 1 sorts is never asked about
    for row in rows:
        if row["id"] in apart:
            row["apart"] = apart[row["id"]]
    free = [row for row in rows if marks.get(row["id"]) not in (OUTSIDE, UNDECIDED)]
    pair_transfers(free, categories, transfer_ids)
    ruled = {row["id"]: rule_category(row, rules) for row in rows if row["id"] not in categories}
    try:
        splits = read_splits() if splits is None else splits
    except SplitsError:
        splits = {}  # the import panel says why (split_problems)
    by_hand = set(splits) | typed_receipt_rows()  # what these rows were for is known, so they are no new transfer
    free = [row for row in free if row["id"] not in by_hand]
    pair_by_words(free, ruled, categories, transfer_ids)
    sizes = {row["id"]: round(abs(row["amount"]), 2) for row in free}
    for row_id, mark in marks.items():
        if mark == MINE and row_id in sizes:  # after the rest and one by one, so that a choice never takes a pair apart
            ruled[row_id] = "transfer"
            pair_by_words([row for row in free if sizes[row["id"]] == sizes[row_id]], ruled, categories, transfer_ids)
    last_days = {row["account"]: row["date"] for row in rows}  # rows are in date order
    subcategories: dict[str, str] = {}
    for row in rows:
        if row["id"] not in categories:
            full = ruled[row["id"]]
            if marks.get(row["id"]) in (OUTSIDE, UNDECIDED):
                full = marked_category(row, full, marks[row["id"]])
            elif full == "uncategorized":
                full = lone_category(row, last_days, row["id"] in by_hand)
            categories[row["id"]] = config.parent(full)
            if full != categories[row["id"]]:
                subcategories[row["id"]] = full
    by_id = {row["id"]: {**row, "category": categories[row["id"]]} for row in rows}
    usable, _ = check_splits(splits, by_id)
    with connection:
        connection.executemany(
            "UPDATE transactions SET category = ?, subcategory = ?, transfer_id = ? WHERE id = ?",
            [(categories[row["id"]], subcategories.get(row["id"]), transfer_ids.get(row["id"]), row["id"]) for row in rows],
        )
        connection.execute("DELETE FROM splits")  # pass 4: only the splits that check out
        connection.executemany(
            "INSERT INTO splits (id, line, category, parent, amount, memo) VALUES (?, ?, ?, ?, ?, ?)",
            [(row_id, number, entry["category"], config.parent(entry["category"]), entry["amount"], entry["memo"])
             for row_id, lines in usable.items() for number, entry in enumerate(lines, start=1)],
        )
    rebuild_receipts(connection, by_id, subcategories, usable, item_rules)
    return Counter(categories.values())


def typed_receipt_rows() -> set[str]:
    """The ids of the rows receipts.csv itemizes; none when it can't be read, which pass 5 reports."""
    import receipts  # receipts reads categorize's rules, so it can't be imported above

    try:
        return set(receipts.read_typed())
    except (receipts.ReceiptError, OSError, UnicodeDecodeError):
        return set()


def cents_of(amount: float) -> int:
    """A row's amount in whole cents."""
    return int((Decimal(str(amount)).copy_abs() * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rebuild_receipts(connection: sqlite3.Connection, by_id: dict[str, dict], subcategories: dict[str, str],
                     usable_splits: dict[str, list[dict]], item_rules: list[dict] | None = None) -> None:
    """Pass 5: rebuild receipts, receipt_items and receipt_problems from every receipt file kept in
    EXPORTS_DIR and from receipts.csv, and never stop for a file that can't be used (it is listed).

    `by_id` is each row as {"id", "account", "date", "amount", "description", "category"} (after
    passes 1 to 3), `subcategories` the rows' full rule categories, `usable_splits` the splits pass 4
    kept. A receipt only ever says what a row already there was for: its items take the row's sign and
    sum to its amount to the cent, or they aren't written. Precedence is splits.csv, then a typed
    receipt, then an imported one: a row any of them above has keeps its place, and the imported
    group that matched it is still recorded as matched, without items.

    Imported files give charge groups, deduped across files (a later file wins an order), matched
    one-to-one to the rows whose description holds the source's hint (receipts.match_groups). Items
    take the first item rule that matches their name, else the row's own rule category (subcategory
    where it has one), and are then listed as without a rule."""
    import receipts  # receipts reads categorize's rules, so it can't be imported above

    spending = set(config.spending_names())
    problems: list[dict] = []

    def problem(kind: str, ref: str | None, reason: str, row: dict | None = None) -> None:
        problems.append({"kind": kind, "ref": ref, "date": row and row["date"], "description": row and row["description"],
                         "reason": reason})

    if item_rules is None:
        path = config.ITEM_RULES_PATH if config.ITEM_RULES_PATH.exists() else config.ITEM_RULES_EXAMPLE
        try:
            item_rules = receipts.read_item_rules(path)
        except (RulesError, OSError, UnicodeDecodeError) as error:
            item_rules = []
            problem("rules", path.name, str(error))

    def fallback(row_id: str) -> str:
        """The category an item takes when no item rule names one: its row's, if that is spending."""
        row = by_id[row_id]
        for name in (subcategories.get(row_id), row["category"]):
            if name in spending:
                return name
        return "uncategorized"

    receipt_rows: list[tuple] = []
    item_rows: list[tuple] = []

    def item_row(receipt_id: str, number: int, line: dict, subtotal: int, category: str, ruled: bool) -> tuple:
        return (receipt_id, number, line["name"], line["quantity"] or 1, round(subtotal / 100, 2),
                round(-line["cents"] / 100, 2), category, config.parent(category), line["memo"], int(ruled))

    # Typed receipts first: they take a row before an imported one can.
    taken = set(usable_splits)
    try:
        typed = receipts.read_typed()
    except (receipts.ReceiptError, OSError, UnicodeDecodeError) as error:
        typed = {}
        problem("typed", "receipts.csv", str(error) if isinstance(error, receipts.ReceiptError)
                else f"it can't be read ({type(error).__name__})")
    for row_id, saved in typed.items():
        row = by_id.get(row_id)
        if row is None:
            problem("typed", row_id, "its row isn't among the transactions (an export not imported here?)")
            continue
        if row["category"] in config.OTHER_CATEGORIES or row["category"] in config.INCOME_CATEGORIES:  # your own income too
            problem("typed", row_id, f"it is a {row['category']} row, which can't be itemized", row)
            continue
        if row["amount"] >= 0:
            problem("typed", row_id, "a receipt itemizes a charge, not a deposit", row)
            continue
        if row_id in usable_splits:
            problem("typed", row_id, "it is also itemized in splits.csv, which comes first", row)
            continue
        try:
            lines, total = receipts.typed_receipt(saved)
        except receipts.ReceiptError as error:
            problem("typed", row_id, str(error), row)
            continue
        if total != cents_of(row["amount"]):
            problem("typed", row_id, f"its lines add up to {receipts.format_cents(total)}, not the row's "
                    f"{receipts.format_cents(cents_of(row['amount']))}", row)
            continue
        taken.add(row_id)
        typed_items = [entry for entry in saved if entry["kind"] == "item"]
        attachment = next((entry["attachment"] for entry in saved if entry["attachment"]
                           and receipts.safe_attachment_name(entry["attachment"])), "")
        receipt_id = f"typed:{row_id}"
        receipt_rows.append((receipt_id, "typed", "", row["date"], None, receipt_id, round(total / 100, 2), 0, row_id,
                             attachment))
        for number, (line, entry) in enumerate(zip(lines, typed_items), start=1):
            if line["category"] and line["category"] in spending:
                category, ruled = line["category"], True
            else:
                if line["category"]:
                    problem("category", row_id, f"a line names {line['category']!r}, which isn't a spending category "
                            "any more, so an item rule or the row's own category decides it", row)
                category, ruled = receipts.item_category({"name": line["name"], "cents": line["cents"],
                                                          "account": row["account"]}, item_rules, fallback(row_id))
            item_rows.append(item_row(receipt_id, number, line, entry["cents"], category, ruled))

    # Imported receipt files.
    try:
        layouts = receipts.read_receipt_layouts()
    except receipts.FormatsError as error:
        layouts = []
        problem("file", config.FORMATS_PATH.name, str(error))
    per_file: list[list[dict]] = []
    unread: set[str] = set()  # the Amazon files that couldn't be used
    orders: list[set[tuple[str, str]]] = []  # each file's orders, cancelled ones included
    for path, source, layout in receipts.receipt_files(config.EXPORTS_DIR, layouts):
        try:
            items = receipts.read_receipt_file(path, layout)
            groups = receipts.charge_groups(items, source)
        except receipts.ReceiptError as error:
            problem("file", path.name, str(error))
            unread |= {path.name} if source == receipts.AMAZON_SOURCE else set()
            continue
        except Exception as error:  # noqa: BLE001: whatever a file holds, categorize goes on; its text can hold product names
            problem("file", path.name, f"it couldn't be read ({type(error).__name__})")
            continue
        for group in groups:
            group["file"] = path.name
        if source == receipts.AMAZON_SOURCE:  # its file is the whole history, so an earlier one's trouble is over
            problems = [entry for entry in problems if entry["ref"] not in unread]
        per_file.append(groups)
        orders.append({(source, item["order_id"]) for item in items})
    groups = receipts.dedupe_groups(per_file, orders)
    hints = {receipts.AMAZON_SOURCE: receipts.AMAZON_HINTS, **{layout["name"]: (layout["hint"],) for layout in layouts}}
    used: set[str] = set()
    for source in sorted({group["source"] for group in groups}, key=lambda name: (name != receipts.AMAZON_SOURCE, name)):
        mine = [group for group in groups if group["source"] == source]
        candidates = [row for row in receipts.candidate_rows(list(by_id.values()), hints[source]) if row["id"] not in used]
        found = receipts.match_groups(mine, candidates, config.RECEIPT_WINDOW_DAYS)
        files = {group["key"]: group["file"] for group in mine}

        def record(key: str, row_id: str | None, other: bool) -> None:
            group = found.groups[key]
            file = files.get(key) or files.get((group.get("parts") or [""])[0], "")
            receipt_rows.append((key, source, group["order_id"], group["order_date"], group["ship_date"], key,
                                 round(group["total"] / 100, 2), int(other), row_id, file))

        for key in found.paid_other_way:
            record(key, None, True)
        unmatched = list(found.unmatched)
        for key, row_id in found.matched.items():
            group, row = found.groups[key], by_id[row_id]
            lines = receipts.group_lines(group)
            if sum(line["cents"] for line in lines) != cents_of(row["amount"]):
                unmatched.append(key)  # can't happen with a match on the cent, but never write lines that don't add up
                continue
            used.add(row_id)
            record(key, row_id, False)
            if row_id in taken:
                continue  # splits.csv or a typed receipt has it
            for number, line in enumerate(lines, start=1):
                category, ruled = receipts.item_category(
                    {"name": line["name"], "cents": line["cents"], "account": row["account"]}, item_rules, fallback(row_id))
                item_rows.append(item_row(key, number, line, line["item"]["subtotal"], category, ruled))
        for key in unmatched:
            if key in found.groups:
                record(key, None, False)
    with connection:
        for table in ("receipts", "receipt_items", "receipt_problems"):
            connection.execute(f"DELETE FROM {table}")
        connection.executemany("INSERT INTO receipts (receipt_id, source, order_id, order_date, ship_date, group_key,"
                               " total, paid_other_way, matched_id, file) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", receipt_rows)
        connection.executemany("INSERT INTO receipt_items (receipt_id, line, name, quantity, subtotal, amount, category,"
                               " parent, memo, ruled) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", item_rows)
        connection.executemany("INSERT INTO receipt_problems (kind, ref, date, description, reason) VALUES (?, ?, ?, ?, ?)",
                               [(entry["kind"], entry["ref"], entry["date"], entry["description"], entry["reason"])
                                for entry in problems])


def receipt_summary(connection: sqlite3.Connection) -> dict:
    """What the last rebuild of the receipts found, as counts and details that hold no product names:
    "matched" (imported groups with a row), "typed" (typed receipts in use), "paid_other_way",
    "unmatched" (a list of {"order_date", "ship_date", "total"} in dollars), and "problems", each
    {"kind", "ref", "date", "description", "reason"}."""
    def count(where: str) -> int:
        return connection.execute(f"SELECT COUNT(*) FROM receipts WHERE {where}").fetchone()[0]

    unmatched = [{"order_date": day, "ship_date": sent, "total": total} for day, sent, total in connection.execute(
        "SELECT order_date, ship_date, total FROM receipts WHERE matched_id IS NULL AND paid_other_way = 0"
        " ORDER BY order_date, receipt_id")]
    problems = [dict(zip(("kind", "ref", "date", "description", "reason"), values)) for values in connection.execute(
        "SELECT kind, ref, date, description, reason FROM receipt_problems ORDER BY rowid")]
    return {
        "matched": count("source != 'typed' AND matched_id IS NOT NULL"), "typed": count("source = 'typed'"),
        "paid_other_way": count("paid_other_way = 1"), "unmatched": unmatched, "problems": problems,
    }


def split_problems(connection: sqlite3.Connection, path: Path | None = None) -> list[dict]:
    """What is wrong with splits.csv against the rows as they stand: one problem per split that isn't
    used, or one for the whole file when it can't be read. For the import panel."""
    try:
        splits = read_splits(path)
    except SplitsError as error:
        return [{"id": "", "date": None, "description": None, "reason": str(error)}]
    if not splits:
        return []
    rows = {row_id: {"amount": amount, "category": category, "date": day, "description": description}
            for row_id, amount, category, day, description in connection.execute(
                "SELECT id, amount, category, date, description FROM transactions")}
    return check_splits(splits, rows)[1]


def uncategorized_report(connection: sqlite3.Connection, month: str | None = None, leave_out: set[str] = frozenset()) -> list[dict]:
    """Uncategorized rows and unsorted deposits grouped by merchant key, largest absolute total first,
    without the rows whose ids are in `leave_out`.
    Each group has its merchant key, count, total, how many of its rows are unsorted deposits
    (unsorted), a suggested rule pattern, the descriptions it covers, and the bank's own category its
    rows carry most often (source_category, "" when none do)."""
    query = ("SELECT id, description, amount, source_category, account, category FROM transactions WHERE category IN ('uncategorized', ?)"
             f" AND id NOT IN (SELECT id FROM splits) AND id NOT IN ({db.TAKEN_BY_RECEIPT})")  # an itemized row is sorted by hand
    parameters: tuple = (config.UNSORTED,)
    if month:
        query += " AND month = ?"
        parameters += (month,)
    groups: dict[str, dict] = {}
    for row_id, description, amount, source, account, category in connection.execute(query, parameters):
        if row_id in leave_out:
            continue
        key = merchant_key(description)
        group = groups.setdefault(key, {"merchant": key, "count": 0, "total": 0.0, "unsorted": 0, "descriptions": [],
                                        "rows": [], "sources": Counter()})
        group["count"] += 1
        group["total"] += amount
        group["unsorted"] += category == config.UNSORTED
        group["descriptions"].append(description)
        group["rows"].append({"description": description, "account": account, "amount": amount})
        if source:
            group["sources"][source] += 1
    for group in groups.values():
        group["total"] = round(group["total"], 2) + 0.0
        group["pattern"] = suggested_pattern(group["descriptions"])
        sources = group.pop("sources")
        group["source_category"] = min(sources, key=lambda name: (-sources[name], name)) if sources else ""
    return sorted(groups.values(), key=lambda group: (-abs(group["total"]), group["merchant"]))


# Words a card network or payment app puts ahead of the merchant's name. They say nothing about
# what was bought, so a suggestion looks past them.
PAYMENT_PREFIXES = {"APLPAY", "APPLE", "PAY", "SQ", "TST", "PAYPAL", "PP", "SP", "PY", "GPAY", "IN", "DD", "CHECKCARD"}


def first_word(text: str) -> str:
    """The first word of a merchant key or a contains pattern that names the merchant: digits and
    punctuation dropped, payment-app prefixes skipped. "" when nothing is left."""
    for word in merchant_key(text).split():
        if word not in PAYMENT_PREFIXES and len(word) > 1:
            return word
    return ""


def suggest_category(group: dict, rules: list[dict], mapping: dict[str, str], allowed: set[str]) -> tuple[str, str]:
    """A guess at an uncategorized merchant's category, and where it came from, or ("", ""). First
    a contains rule naming the same merchant ("COSTCO GAS" beside a "COSTCO" rule), then the bank's
    own category through its mapping. Only ever prefilled: the user saves it or changes it."""
    word = first_word(group["merchant"])
    if word:
        for rule in rules:
            if rule.get("match") == "contains" and rule["category"] in allowed and first_word(rule["pattern"]) == word:
                return rule["category"], f"rule {rule['pattern']}"
    source = group.get("source_category") or ""
    if source and mapping.get(source) in allowed:
        return mapping[source], f"Amex: {source}"
    return "", ""


def main(argv: list[str] | None = None) -> int:
    """Recategorize everything; with --report, list the uncategorized merchants."""
    parser = argparse.ArgumentParser(description="Recompute every transaction's category.")
    parser.add_argument("--report", action="store_true", help="list uncategorized merchants with counts and totals")
    parser.add_argument("--month", help="limit the report to one month, as YYYY-MM")
    args = parser.parse_args(argv)
    try:
        rules = read_rules(ensure_rules_file())
    except RulesError as error:
        print(error, file=sys.stderr)
        return 1
    connection = db.connect()
    try:
        counts = categorize(connection, rules)
        summary = ", ".join(f"{count} {name}" for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        print(f"{sum(counts.values())} rows: {summary or 'none'}")
        if args.report:
            for group in uncategorized_report(connection, args.month):
                print(f"{group['total']:>12,.2f}  {group['count']:>4}  {group['merchant']}  (rule: {group['pattern']})")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
