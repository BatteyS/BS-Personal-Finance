"""Layouts for exports with no built-in parser: CSV files from any institution, taught once on the
page, and which of your accounts an OFX/QFX file's account number belongs to.

They live in data/formats.toml (formats.example.toml shows the shape):

    [[csv]]
    name = "Chase card"                         # shown in the import summary
    headers = ["transaction date", "post date", "description", "category", "type", "amount", "memo"]
    account = "chase_card"                      # a key in accounts.toml
    date = "transaction date"
    amount = "amount"                           # one signed column...
    spending_is = "negative"                    # ...where spending shows as negative (or "positive")
    # debit = "debit"                           # or two columns: money out, and money in
    # credit = "credit"
    # written_with_minus = ["credit"]           # which of the two the bank usually writes with a minus sign
    # sign_not_seen = ["debit"]                 # which of the two had no amounts in the file it was taught with
    day_first = false                           # true when 5 October is written 05/10/2026
    description = ["description"]               # joined with a space

    [[ofx]]
    account_ends = "1234"                       # the last four digits of the file's account number (write
                                                # more of them when two of your accounts share those four)
    account = "chase_checking"

    [[receipt]]                                 # a store's order history, which itemizes charges already imported
    name = "Example store orders"               # (its keys are explained in receipts.check_receipt_layout)
    hint = "EXAMPLE STORE"

The page finds out written_with_minus and day_first once, from the file the layout is taught with, so
a row means the same in every later file, however short. A column in sign_not_seen is read by its
heading alone: a debit is money out and a credit money in, whatever the sign. A layout without written_with_minus reads a
credit as written and a debit as money out whatever its sign.

A CSV file is recognized by its header row: the lowercased names of its columns must be exactly a
layout's headers. The page keeps only the last four digits of an account number, never the whole number.
"""

from __future__ import annotations

import re
from pathlib import Path

import config

SPENDING = {"negative", "positive"}


class FormatsError(Exception):
    """formats.toml can't be used. The message names the problem."""


def read_formats(path: Path | None = None) -> dict[str, list[dict]]:
    """The CSV layouts, OFX matches and receipt layouts ([[receipt]], receipts.check_receipt_layout) in
    formats.toml, checked against the accounts; empty lists when the file doesn't exist. Raises
    FormatsError naming the first problem."""
    import receipts  # receipts reads this module's names, so it can't be imported above

    path = path or config.FORMATS_PATH
    if not path.exists():
        return {"csv": [], "ofx": [], "receipt": []}
    raw = config.load_toml(path, FormatsError)
    layouts = [check_layout(entry, f"{path.name}, csv layout {number}")
               for number, entry in enumerate(config.table_list(raw, "csv", path.name, FormatsError), start=1)]
    matches = []
    for number, entry in enumerate(config.table_list(raw, "ofx", path.name, FormatsError), start=1):
        where = f"{path.name}, ofx account {number}"
        ends = str(entry.get("account_ends", ""))
        if not (ends.isdigit() and len(ends) >= 4):
            raise FormatsError(f"{where}: account_ends must be the last four digits of the account number, or more of them")
        if not isinstance(entry.get("account"), str) or entry["account"] not in config.ACCOUNTS:
            raise FormatsError(f"{where}: account must be a key in accounts.toml")
        if any(match["account_ends"] == ends and match["account"] != entry["account"] for match in matches):
            raise FormatsError(f"{where}: another account has account_ends {ends} too; give each more of its last digits, "
                               "enough to tell the two apart")
        matches.append({"account_ends": ends, "account": entry["account"]})
    stores = [receipts.check_receipt_layout(entry, f"{path.name}, receipt layout {number}")
              for number, entry in enumerate(config.table_list(raw, "receipt", path.name, FormatsError), start=1)]
    check_store_names(stores, path.name)
    return {"csv": layouts, "ofx": matches, "receipt": stores}


def check_store_names(stores: list[dict], file_name: str) -> None:
    """Refuse a name that two stores' receipt layouts share: receipts are matched to charges by that
    name's hint, so the first store's would find none. The same store (the same hint) may have two
    layouts under one name, as when it changes its columns."""
    hints: dict[str, str] = {}
    for number, store in enumerate(stores, start=1):
        if hints.setdefault(store["name"], store["hint"]) != store["hint"]:
            raise FormatsError(f"{file_name}, receipt layout {number}: the name {store['name']!r} is already in use for "
                               f"the charges that read {hints[store['name']]}; give this one another name")


def check_layout(entry: dict, where: str) -> dict:
    """One CSV layout, checked and with its header names lowercased."""
    for key in ("name", "account", "date", "amount", "debit", "credit", "spending_is"):
        if not isinstance(entry.get(key, ""), str):
            raise FormatsError(f"{where}: {key} must be text in quotes")
    if not config.is_text_list(entry.get("headers", [])):
        raise FormatsError(f"{where}: headers must be a list of names in quotes")
    headers = [header_key(name) for name in entry.get("headers", [])]
    if not entry.get("name") or not headers:
        raise FormatsError(f"{where}: a layout needs a name and its headers")
    if entry.get("account") not in config.ACCOUNTS:
        raise FormatsError(f"{where} ({entry['name']}): account must be a key in accounts.toml")
    columns = {"date": entry.get("date"), "amount": entry.get("amount"), "debit": entry.get("debit"),
               "credit": entry.get("credit")}
    descriptions = entry.get("description") or []
    if isinstance(descriptions, str):
        descriptions = [descriptions]
    if not config.is_text_list(descriptions):
        raise FormatsError(f"{where} ({entry['name']}): description must be a list of names in quotes")
    named = [value for value in [*columns.values(), *descriptions] if value]
    missing = [name for name in named if header_key(name) not in headers]
    if missing:
        raise FormatsError(f"{where} ({entry['name']}): {', '.join(missing)} isn't one of its headers")
    if not columns["date"] or not descriptions:
        raise FormatsError(f"{where} ({entry['name']}): name the date column and at least one description column")
    if columns["amount"]:
        if columns["debit"] or columns["credit"]:
            raise FormatsError(f"{where} ({entry['name']}): give one amount column, or debit and credit, not both")
        if entry.get("spending_is") not in SPENDING:
            raise FormatsError(f"{where} ({entry['name']}): spending_is must be negative or positive")
    elif not (columns["debit"] and columns["credit"]):
        raise FormatsError(f"{where} ({entry['name']}): name an amount column, or a debit and a credit column")
    minus = entry.get("written_with_minus")
    if minus is not None and not (isinstance(minus, list) and all(side in ("debit", "credit") for side in minus)):
        raise FormatsError(f'{where} ({entry["name"]}): written_with_minus must be a list of "debit", "credit", both or neither')
    unseen = entry.get("sign_not_seen", [])
    if not (isinstance(unseen, list) and all(side in ("debit", "credit") for side in unseen)):
        raise FormatsError(f'{where} ({entry["name"]}): sign_not_seen must be a list of "debit", "credit", both or neither')
    if not isinstance(entry.get("day_first", False), bool):
        raise FormatsError(f"{where} ({entry['name']}): day_first must be true or false")
    return {
        "name": entry["name"], "headers": headers, "account": entry["account"],
        "date": header_key(columns["date"]),
        "amount": header_key(columns["amount"]) if columns["amount"] else None,
        "spending_is": entry.get("spending_is"),
        "debit": header_key(columns["debit"]) if columns["debit"] else None,
        "credit": header_key(columns["credit"]) if columns["credit"] else None,
        "description": [header_key(name) for name in descriptions],
        "written_with_minus": minus, "sign_not_seen": unseen, "day_first": entry.get("day_first", False),
    }


def header_key(cell: str) -> str:
    """A header cell as layouts name it: lowercase, whitespace collapsed, no "($)" suffix."""
    return " ".join(str(cell).lower().split()).removesuffix("($)").strip()


def match_layout(names: list[str], layouts: list[dict]) -> dict | None:
    """The layout whose headers are exactly this row's column names, if any."""
    row = sorted(name for name in (header_key(cell) for cell in names) if name)
    for layout in layouts:
        if sorted(layout["headers"]) == row:
            return layout
    return None


def ofx_account(account_number: str, matches: list[dict]) -> str | None:
    """Which of your accounts an OFX account number belongs to, by its last digits: the longest
    account_ends it matches."""
    digits = "".join(character for character in account_number if character.isdigit())
    fits = [match for match in matches if digits.endswith(match["account_ends"])]
    return max(fits, key=lambda match: len(match["account_ends"]))["account"] if fits else None


# ---------------------------------------------------------------- teaching a new layout

DATE_NAME = ("date", "posted", "posting", "transaction")
DESCRIPTION_NAME = ("description", "payee", "name", "merchant", "details", "memo")
SLASHED_DAY = re.compile(r"^\s*(\d{1,2})/(\d{1,2})/")
WORD = re.compile(r"\b[A-Za-z]{2,}\b")


def day_and_month_swapped(text: str) -> str:
    """A slashed date with its first two numbers changed round: "25/10/2026" gives "10/25/2026"."""
    return SLASHED_DAY.sub(r"\2/\1/", text)


def is_date_either_way(text: str, is_date) -> bool:
    """Whether a cell is a date with the month or the day first."""
    return is_date(text) or is_date(day_and_month_swapped(text))


def guess_header(rows: list[list[str]], is_date) -> int | None:
    """The header row of a CSV no layout matches: the first row with two or more named cells whose
    next row that isn't blank has a date in it. `is_date` tells a date cell (load.parse_date, passed in)."""
    filled = [(index, row) for index, row in enumerate(rows) if any(value.strip() for value in row)]
    for (index, row), (_, below) in zip(filled, filled[1:]):
        if sum(1 for value in row if value.strip()) >= 2 and any(is_date_either_way(value, is_date) for value in below):
            return index
    return None


def filled_cells(header: list[str], rows: list[list[str]]) -> dict[str, list[str]]:
    """Each named column's cells that aren't empty (the first column, if a name repeats)."""
    filled: dict[str, list[str]] = {}
    for index, name in enumerate(header_key(cell) for cell in header):
        if name and name not in filled:
            filled[name] = [row[index].strip() for row in rows if index < len(row) and row[index].strip()]
    return filled


def mostly(cells: list[str], test) -> bool:
    """Whether more than half of a column's filled cells pass a test; a footer may break a few."""
    return sum(1 for value in cells if test(value)) * 2 > len(cells)


def guess_amount(filled: dict[str, list[str]], numbers: list[str]) -> str | None:
    """The amount column: one named so that holds numbers, else the first column of numbers, best
    with cents, which a card number or a reference doesn't have. A balance ("balance amount" too) is
    neither. A column named amount without readable numbers comes next, so the form shows what is
    wrong with it."""
    moved = [name for name in numbers if "balance" not in name]
    named = [name for name in moved if name.startswith("amount")] or [name for name in moved if "amount" in name]
    others = sorted(moved, key=lambda name: not any("." in value for value in filled[name]))
    unreadable = [name for name in filled if name.startswith("amount")]
    return next(iter(named or others or unreadable or numbers), None)


def guess_description(filled: dict[str, list[str]]) -> list[str]:
    """The wordy column among those left: the first of DESCRIPTION_NAME's words that names one
    whose text varies (an account's name or a type repeats), else the one with the most different
    texts, the longer ones on a tie. Chase's checking export has both "Details" (DEBIT or CREDIT)
    and "Description" (the merchant)."""
    texts = {name: [value for value in cells if WORD.search(value)] for name, cells in filled.items()}
    texts = {name: cells for name, cells in texts.items() if cells}
    different = {name: len(set(cells)) for name, cells in texts.items()}

    def varies(name: str) -> bool:
        return len(texts[name]) == 1 or (different[name] > 1 and different[name] * 5 > len(texts[name]))

    for word in DESCRIPTION_NAME:
        for name in texts:
            if word in name and "category" not in name and "type" not in name and varies(name):
                return [name]
    if not texts:
        return list(filled)[:1]
    return [max(texts, key=lambda name: (different[name], sum(map(len, texts[name])) / len(texts[name])))]


def usual_sign(cells: list[str], as_amount) -> str:
    """Which way spending shows in an amount column. Most rows are spending: if most amounts are
    negative, spending shows as negative."""
    signs = [value for value in map(as_amount, cells) if value]
    return "negative" if sum(1 for value in signs if value < 0) * 2 >= len(signs) else "positive"


def suggest(header: list[str], rows: list[list[str]], is_date, as_amount) -> dict:
    """First guesses for the teaching form, from what the cells under the header hold and then from
    the columns' names: the date column, the amount column or debit and credit columns, which way
    spending shows, and the description column. `as_amount` reads a cell as a number or None."""
    filled = filled_cells(header, rows)
    dates = [name for name, cells in filled.items() if mostly(cells, lambda value: is_date_either_way(value, is_date))]
    numbers = [name for name, cells in filled.items() if mostly(cells, lambda value: as_amount(value) is not None)]
    # A month without a deposit leaves that column empty, so an empty one can still be debit or credit.
    money = [name for name, cells in filled.items() if name in numbers or not cells]

    date = next((name for name in dates if any(word in name for word in DATE_NAME)), None) or next(iter(dates), None)
    debit = next((name for name in money if name.startswith(("debit", "withdrawal"))), None)
    credit = next((name for name in money if name.startswith(("credit", "deposit"))), None)
    amount = guess_amount(filled, numbers)
    if debit and credit and not (amount or "").startswith("amount"):
        amount = None
    known = {date, amount, debit, credit, *dates, *numbers}
    return {
        "date": date,
        "mode": "amount" if amount else "debit and credit",
        "amount": amount, "debit": debit, "credit": credit,
        "spending_is": usual_sign(filled.get(amount, []), as_amount),
        "description": guess_description({name: cells for name, cells in filled.items() if name not in known}),
    }
