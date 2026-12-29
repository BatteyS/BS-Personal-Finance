"""Load bank CSV exports into the database.

    uv run load.py data/exports/        # a folder, or individual files

For each file: find the header row by its text, tell the institution from the columns it names,
parse the rows into the transactions shape, and insert the ones not already stored. One line per
file says how many rows were read, new and duplicate. Fidelity, Bank of America and Amex have
built-in parsers; any other institution's CSV comes in through a layout taught on the page, and
OFX/QFX files through the account they name (formats.py, ofx.py). See docs/spec.md: Bank exports,
Row ids and Data model.

Some files also carry balances, kept as readings in the balances table (see docs/spec.md, Net
worth): Bank of America's running balance gives one reading per day in the file, and a Fidelity
positions download gives every Fidelity account's value on the day it was downloaded, and no
transactions at all. A positions download, and an OFX/QFX investment statement that lists its
positions, also say what each account holds: those holdings go in the holdings table, and the
account's reading is their sum, so the two always agree.

The files feeds.py writes from the bank feeds come in here too (see docs/spec.md, Bank feeds). A
charge that a feed and a bank's own file both bring is stored once, whichever comes first.
"""

from __future__ import annotations

import argparse
import codecs
import csv
import hashlib
import io
import math
import re
import sqlite3
import sys
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import config
import db
import formats
import ofx

DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d %b %Y",
                "%b-%d-%Y")
TIME_AFTER_DATE = re.compile(r"[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:\s*[AaPp][Mm])?(?:Z|\s?[+-]\d{2}:?\d{2})?$")
THOUSANDS = re.compile(r"[-+]?[1-9]\d{0,2}(,\d{3})+(\.\d*)?")  # a CSV's number with commas; "12,50" isn't one
POSITIONS = "fidelity positions"  # the institution of a Fidelity positions download
POSITIONS_DATE = re.compile(r"Positions_([A-Za-z]{3}-\d{2}-\d{4})")  # the day, in the download's name
DOWNLOADED = re.compile(r"Date downloaded\s+(\S+)", re.IGNORECASE)  # or in its footer
# Amex's plain download has exactly these three columns, or those and Reference; with extra details
# it also has one of the Amex-only columns. BofA's checking export always adds Running Bal., so the two can't be confused.
# Another bank's file with the plain three is told apart by its taught layout (find_header), or the
# page asks (actions.built_in_fits).
AMEX_PLAIN_COLUMNS = {"date", "description", "amount"}
AMEX_ONLY_COLUMNS = {"card member", "extended details", "appears on your statement as"}
# The account every row of a Bank of America or Amex export is filed under, as accounts.example.toml
# keys them: one checking account and one card, so their files never say which.
BUILT_IN_ACCOUNTS = {"bofa": "bofa_checking", "amex": "amex"}
BANK_NAMES = {"bofa": "Bank of America", "amex": "Amex"}  # as the page names them
FEED = "feed"  # what detect_institution calls a file written by feeds.py; its imports row names the service
FEED_COLUMNS = ["feed", "account", "row id", "date", "amount", "description", "balance", "since"]
FEED_SERVICES = ("simplefin", "snaptrade")
FED_POSITIONS = "snaptrade"  # the source of holdings and readings from a positions file feeds.py wrote
FEED_WINDOW_DAYS = 4  # how far apart a feed and a bank's own file may date the same row
FEED_FILE = re.compile(r"feed-(.+)-(\d{8}-\d{6})")  # the account and the moment of the fetch, in the file's name


class LoadError(Exception):
    """A file that can't be loaded as it is. The message says why, and nothing from it is inserted."""


class UnknownLayout(LoadError):
    """A file the tracker hasn't been taught: a CSV whose header matches no layout ("csv"), an
    OFX file whose account matches none of yours ("ofx", with the account number's last four
    digits), a Fidelity file naming accounts none of your fidelity_labels match ("fidelity",
    with those Account names and the keys of the accounts the file's other rows matched), or a
    Bank of America or Amex file whose account (BUILT_IN_ACCOUNTS) isn't among yours ("bofa" or
    "amex"). The page offers to teach it."""

    def __init__(self, message: str, kind: str, account_ends: str = "", labels: list[str] | None = None,
                 matched: list[str] | None = None):
        super().__init__(message)
        self.kind = kind
        self.account_ends = account_ends
        self.labels = labels or []
        self.matched = matched or []


def normalize(text: str) -> str:
    """Uppercase with whitespace collapsed: the form text is matched in."""
    return " ".join(text.upper().split())


def read_text(path: Path) -> str:
    """The file's text, whatever its encoding. A UTF-8 byte-order mark is dropped."""
    raw = path.read_bytes()
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig")
    for encoding in ("utf-8", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def csv_rows(text: str) -> list[list[str]]:
    """A CSV's rows. Raises LoadError when it can't be read, or when a quote is opened and never
    closed: every line after it would be inside that one cell, and gone without a word."""
    try:
        rows = list(csv.reader(io.StringIO(text + "\nEND", newline="")))
    except csv.Error as error:
        raise LoadError(f"can't read it as CSV: {error}") from None
    if rows.pop() != ["END"]:  # the line added above became part of a cell
        raise LoadError(f"row {len(rows) + 1}: a quote opened there is never closed, so the rows after it can't be read. "
                        "The file may be cut off: download it again")
    return rows


def detect_institution(names: set[str]) -> str | None:
    """Which institution a header row belongs to, judged by the columns it names."""
    if names == set(FEED_COLUMNS):
        return FEED
    if {"run date", "account", "action", "amount"} <= names:
        return "fidelity"
    if {"account name", "current value"} <= names:
        return POSITIONS
    if {"date", "description", "amount", "running bal."} <= names:
        return "bofa"
    if names - {"reference"} == AMEX_PLAIN_COLUMNS or (AMEX_PLAIN_COLUMNS <= names and names & AMEX_ONLY_COLUMNS):
        return "amex"
    return None


def find_header(rows: list[list[str]], text: str, layouts: list[dict] | None = None) -> tuple[int, str, dict | None]:
    """The header row's index, its institution, and the taught layout it matches (None for a
    built-in one). Raises UnknownLayout quoting the file's first three lines."""
    for index, row in enumerate(rows):
        layout = formats.match_layout(row, layouts or [])
        if layout:  # first: a file with only Date, Description and Amount looks like Amex, whatever the bank
            return index, layout["name"], layout
        institution = detect_institution({formats.header_key(cell) for cell in row} - {""})
        if institution:
            return index, institution, None
    first_lines = "\n".join(f"    {line}" for line in text.splitlines()[:3]) or "    (the file is empty)"
    raise UnknownLayout(f"its layout isn't one this tracker knows yet; the file starts:\n{first_lines}", "csv")


def column_positions(header: list[str]) -> dict[str, int]:
    """Each column's position by header name (the first one, if a name repeats)."""
    positions: dict[str, int] = {}
    for index, cell in enumerate(header):
        positions.setdefault(formats.header_key(cell), index)
    return positions


def cell(row: list[str], index: int) -> str:
    """The cell at index, or an empty string if the row is shorter."""
    return row[index] if index < len(row) else ""


def parse_date(text: str, day_first: bool = False) -> str | None:
    """The ISO date for "10/15/2026", "10/15/26" or "2026-10-15", with or without a time after it
    ("2026-10-15 00:00:00", "10/15/2026 3:04 PM"); None if it isn't a date. `day_first` reads
    "05/10/2026" as 5 October (a taught layout's day_first)."""
    text = TIME_AFTER_DATE.sub("", text.strip())
    if day_first:
        text = formats.day_and_month_swapped(text)
    for date_format in DATE_FORMATS:
        try:
            return datetime.strptime(text, date_format).date().isoformat()
        except ValueError:
            continue
    return None


def parse_amount(text: str, row_number: int) -> float | None:
    """The amount in a cell like "-1,234.56", "$12.00" or "(45.10)"; None for an empty cell. Raises
    LoadError for one that isn't a number to parse_number, such as "-12,50" with its decimal comma."""
    if not text.replace("$", "").strip():
        return None
    value = parse_number(text)
    if value is None:
        raise LoadError(f"row {row_number}: the amount {text.strip()!r} is not a number")
    return round(value, 2)


def parse_number(text: str) -> float | None:
    """A cell like "12.345", "$1,234.5678" or "(3.00)" at full precision, for shares and prices;
    None for an empty cell or one that isn't a number ("--", "n/a"), since such a cell is a figure
    the file doesn't know rather than a mistake. A comma only separates thousands (THOUSANDS)."""
    cleaned = text.replace("$", "").strip()
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    if negative:
        cleaned = cleaned[1:-1].strip()
    if "," in cleaned and not THOUSANDS.fullmatch(cleaned):
        return None
    try:
        value = float(cleaned.replace(",", ""))
    except ValueError:
        return None
    if not math.isfinite(value):  # "nan", "inf", "1e999": no figure, and SQLite stores nan as NULL
        return None
    return -value if negative else value


def day_order(rows: list[list[str]], header_index: int, date_column: int) -> bool | None:
    """Whether a file writes 5 October as 05/10/2026, for the layout it is taught with: True when one
    of its dates can only be read that way (25/10/2026), False when one can only be read with the
    month first or none has slashes, None when the file can't tell (no such date, or both kinds)."""
    slashed = [text for row in rows[header_index + 1:] if formats.SLASHED_DAY.match(text := cell(row, date_column))
               and (parse_date(text) or parse_date(text, day_first=True))]
    day_only = any(not parse_date(text) for text in slashed)
    month_only = any(not parse_date(text, day_first=True) for text in slashed)
    if slashed and day_only == month_only:
        return None
    return day_only


def dated_rows(rows: list[list[str]], header_index: int, date_column: int, amount_columns: list[int],
               day_first: bool = False) -> Iterator[tuple[int, list[str], str]]:
    """(row number, row, ISO date) for each row below the header that has a date. Only a taught
    layout can have `day_first`: Fidelity, Bank of America and Amex always write the month first.

    Rows without one are layout, blank lines and disclaimers, or are named by left_out_rows. A file
    where every row with an amount is like that is refused, not imported as no rows."""
    found = False
    for number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        day = parse_date(cell(row, date_column), day_first)
        if day:
            found = True
            yield number, row, day
    left_out = [] if found else left_out_rows(rows, header_index, date_column, amount_columns, day_first)
    if left_out:
        raise LoadError(f"row {left_out[0]['row']}: the date {left_out[0]['date']!r} is not one this app reads")


def left_out_rows(rows: list[list[str]], header_index: int, date_column: int, amount_columns: list[int],
                  day_first: bool = False) -> list[dict]:
    """The rows left out because their date can't be read, as {"row": its number, "date": its text}.
    They have an amount (one with a decimal comma too), so money moved; a disclaimer row has none. A
    "Total" row moves none itself, so it is named only when the file has no row with a date at all."""
    below = [(number, row, cell(row, date_column).strip())
             for number, row in enumerate(rows[header_index + 1:], start=header_index + 2)]
    unread = [{"row": number, "date": text} for number, row, text in below
              if text and parse_date(text, day_first) is None
              and any(parse_number(cell(row, column).replace(",", "")) is not None for column in amount_columns)]
    moved = [entry for entry in unread if not re.match(r"(sub|grand)?[\s-]*total", entry["date"], re.IGNORECASE)]
    any_date = any(parse_date(text, day_first) for _, _, text in below)
    return moved if moved or any_date else unread


def left_out_words(left_out: list[dict]) -> str:
    """What the page and the command line say about the rows left out for their date: the first five by name."""
    one = len(left_out) == 1
    named = ", ".join(f"row {entry['row']} ({entry['date']!r})" for entry in left_out[:5])
    more = f" and {len(left_out) - 5} more" if len(left_out) > 5 else ""
    return (f"{len(left_out)} row{'' if one else 's'} {'was' if one else 'were'} left out, because this app can't read "
            f"{'its date' if one else 'their dates'}: {named}{more}.")


def data_rows(
    rows: list[list[str]], header_index: int, date_column: int, amount_column: int
) -> Iterator[tuple[int, list[str], str, float]]:
    """(row number, row, ISO date, amount) for each row below the header that has a date and an amount.
    Rows with a date but no amount aren't money moving: BofA's beginning balance, Fidelity's
    share-only transfers."""
    for number, row, day in dated_rows(rows, header_index, date_column, [amount_column]):
        amount = parse_amount(cell(row, amount_column), number)
        if amount is not None:
            yield number, row, day, amount


def date_and_amounts(header: list[str], institution: str, layout: dict | None) -> tuple[int, list[int]]:
    """The positions of a transactions file's date column and of its amount column or columns."""
    columns = column_positions(header)
    if layout:
        names = [layout["amount"]] if layout["amount"] else [layout["debit"], layout["credit"]]
        return columns[layout["date"]], [columns[name] for name in names]
    return columns["run date" if institution == "fidelity" else "date"], [columns["amount"]]


def transaction(account: str, date: str, amount: float, description: str) -> dict:
    """One row in the transactions shape; the id comes from row_ids, the category from Phase 2."""
    return {"account": account, "date": date, "month": date[:7], "amount": amount, "description": description.strip()}


def parse_bofa(rows: list[list[str]], header_index: int) -> list[dict]:
    """Bank of America checking. Amounts are already signed the app's way."""
    columns = column_positions(rows[header_index])
    return [
        transaction(BUILT_IN_ACCOUNTS["bofa"], day, amount, cell(row, columns["description"]))
        for _, row, day, amount in data_rows(rows, header_index, columns["date"], columns["amount"])
    ]


def bofa_readings(rows: list[list[str]], header_index: int) -> list[dict]:
    """Bank of America's running balance as one reading per day in the file: the balance after the
    day's last posted row. The export lists oldest first, so that is the last of the day's rows; a
    file that runs the other way is read the other way. The beginning-balance row counts too."""
    columns = column_positions(rows[header_index])
    dated = []
    for number, row, day in dated_rows(rows, header_index, columns["date"], [columns["amount"]]):
        balance = parse_amount(cell(row, columns["running bal."]), number)
        if balance is not None:
            dated.append((day, balance))
    if not dated:
        return []
    newest_first = dated[0][0] > dated[-1][0]
    by_day = dict(reversed(dated) if newest_first else dated)  # in posting order, the day's last balance wins
    return [{"account": BUILT_IN_ACCOUNTS["bofa"], "as_of": day, "balance": balance + 0.0} for day, balance in by_day.items()]


def parse_amex(rows: list[list[str]], header_index: int) -> list[dict]:
    """Amex. The file has charges positive and payments negative, so every sign is flipped. A
    download with additional details has a Category column: it is kept as the row's
    source_category, a suggestion for a rule and never a category itself."""
    columns = column_positions(rows[header_index])
    parsed = []
    for _, row, day, amount in data_rows(rows, header_index, columns["date"], columns["amount"]):
        flipped = -amount if amount else 0.0  # flipping 0.0 would store -0.0
        row_out = transaction(BUILT_IN_ACCOUNTS["amex"], day, flipped, cell(row, columns["description"]))
        if "category" in columns and cell(row, columns["category"]).strip():
            row_out["source_category"] = cell(row, columns["category"]).strip()
        parsed.append(row_out)
    return parsed


def match_length(spec: dict, text: str) -> int:
    """How much of an Account cell (normalized) an account matches: all of it when the cell is one
    of its fidelity_names (the names the page learned it by), its fidelity_label's length when that
    appears anywhere in the cell, else 0."""
    if text in (normalize(name) for name in spec.get("fidelity_names", [])):
        return len(text)
    label = normalize(spec.get("fidelity_label", ""))
    return len(label) if label and label in text else 0


def match_fidelity_label(label: str) -> str | None:
    """The ACCOUNTS key that a Fidelity Account cell belongs to, or None when no account matches it.

    When several match, the longest match wins: CASH MANAGEMENT beats INDIVIDUAL for
    "Cash Management (Individual)", and a name in fidelity_names, being the whole cell, beats any
    label. A tie raises LoadError.
    """
    text = normalize(label)
    lengths = {key: match_length(spec, text) for key, spec in config.ACCOUNTS.items()}
    matches = sorted(((length, key) for key, length in lengths.items() if length), reverse=True)
    if not matches:
        return None
    if len(matches) > 1 and matches[0][0] == matches[1][0]:
        raise LoadError(f"the Fidelity account {label.strip()!r} matches two fidelity_labels in accounts.toml equally well")
    return matches[0][1]


def parse_fidelity(rows: list[list[str]], header_index: int) -> list[dict]:
    """Fidelity. One file holds several accounts, told apart by the Account column. A row's text
    is its Action, followed by its Description when that says more than "No Description".

    Accounts that none of your fidelity_labels match stop the file with UnknownLayout, naming every
    one of them (once each, as the file first writes it), so the page can ask what they all are at
    once."""
    columns = column_positions(rows[header_index])
    parsed, unknown, matched = [], {}, set()
    for number, row, day, amount in data_rows(rows, header_index, columns["run date"], columns["amount"]):
        label = cell(row, columns["account"]).strip()
        if not label:
            raise LoadError(f"row {number}: its Account is empty")
        try:
            account = match_fidelity_label(label)
        except LoadError as error:
            raise LoadError(f"row {number}: {error}") from None
        if account is None:
            unknown.setdefault(normalize(label), label)
            continue
        matched.add(account)
        description = cell(row, columns["action"]).strip()
        extra = cell(row, columns["description"]).strip() if "description" in columns else ""
        if extra and normalize(extra) != "NO DESCRIPTION":
            description = f"{description} {extra}"
        parsed.append(transaction(account, day, amount, description))
    if unknown:
        labels = list(unknown.values())
        names = ", ".join(repr(label) for label in labels)
        raise UnknownLayout(
            f"the Fidelity account{'s' * (len(labels) > 1)} {names} {'is' if len(labels) == 1 else 'are'}n't among "
            "your accounts yet: say what each is on the page, or add it to accounts.toml with its fidelity_label",
            "fidelity", labels=labels, matched=sorted(matched))
    return parsed


PARSERS = {"fidelity": parse_fidelity, "bofa": parse_bofa, "amex": parse_amex}


def parse_positions(rows: list[list[str]], header_index: int
                    ) -> tuple[list[dict], int, list[str], dict[str, list[str]]]:
    """A Fidelity positions download: one holding per row with an Account name and a Current
    value, the core cash position and any pending activity included. Returns the holdings
    ({account, symbol, description, quantity, price, value, cost_basis}; the day is added by the
    caller), how many rows were read, the Account names that match none of your
    fidelity_labels, which are skipped rather than guessed, and by account the holdings whose
    Current value isn't a number ("--"): that account's holdings are left out whole, since the
    rest would add up to less than it holds.

    Only Account name and Current value are needed; the other columns are read where the file has
    them, and a cell that isn't a number ("--") is a figure the file doesn't know. The asterisks
    Fidelity puts after the core position's symbol (SPAXX**) are dropped."""
    columns = column_positions(rows[header_index])

    def text(row: list[str], name: str) -> str:
        return cell(row, columns[name]).strip() if name in columns else ""

    holdings: list[dict] = []
    skipped: list[str] = []
    unread: dict[str, list[str]] = {}
    read = 0
    for row in rows[header_index + 1:]:
        label, value_text = text(row, "account name"), text(row, "current value")
        if not label or not value_text:
            continue  # blank lines and the disclaimer block
        read += 1
        account = match_fidelity_label(label)
        if account is None:
            if normalize(label) not in {normalize(name) for name in skipped}:  # once each, as first written
                skipped.append(label)
            continue
        symbol, description = text(row, "symbol").rstrip("*"), text(row, "description")
        value = parse_number(value_text)
        if value is None:
            unread.setdefault(account, []).append(symbol or description or "an unnamed holding")
            continue
        cost_basis = parse_number(text(row, "cost basis total"))
        holdings.append({
            "account": account, "symbol": symbol, "description": description,
            "quantity": parse_number(text(row, "quantity")), "price": parse_number(text(row, "last price")),
            "value": round(value, 2), "cost_basis": None if cost_basis is None else round(cost_basis, 2) + 0.0,
        })
    return [holding for holding in holdings if holding["account"] not in unread], read, skipped, unread


def holding_readings(holdings: list[dict]) -> list[dict]:
    """One reading per account and day: the sum of its holdings' value, so a reading that comes
    with holdings always equals them."""
    totals: dict[tuple[str, str], float] = {}
    for holding in holdings:
        key = (holding["account"], holding["as_of"])
        totals[key] = totals.get(key, 0.0) + holding["value"]
    return [{"account": account, "as_of": as_of, "balance": round(total, 2) + 0.0}
            for (account, as_of), total in totals.items()]


def write_holdings(connection: sqlite3.Connection, holdings: list[dict], source: str, recorded_at: str) -> None:
    """Store holdings ({account, as_of, symbol, ...}) in the order given. Each account and day's
    holdings replace any stored for it: a positions download is the whole of what the account
    held that day."""
    days = list(dict.fromkeys((holding["account"], holding["as_of"]) for holding in holdings))
    for account, as_of in days:
        connection.execute("DELETE FROM holdings WHERE account = ? AND as_of = ?", (account, as_of))
        own = [holding for holding in holdings if (holding["account"], holding["as_of"]) == (account, as_of)]
        connection.executemany(
            "INSERT INTO holdings (account, as_of, line, symbol, description, quantity, price, value, cost_basis,"
            " source, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(account, as_of, line, holding["symbol"], holding["description"], holding["quantity"], holding["price"],
              holding["value"], holding["cost_basis"], source, recorded_at)
             for line, holding in enumerate(own, start=1)],
        )


def positions_date(file_name: str, rows: list[list[str]], header_index: int) -> str | None:
    """The day a positions file's balances were true: the date in its name
    (Portfolio_Positions_Nov-07-2026.csv, under any upload stamp), else the "Date downloaded" line
    in its footer; None when neither is there."""
    found = POSITIONS_DATE.search(file_name)
    if found:
        return parse_date(found.group(1))
    for row in rows[header_index + 1:]:
        found = DOWNLOADED.search(" ".join(row))
        if found:
            return parse_date(found.group(1))
    return None


def without_older(connection: sqlite3.Connection, readings: list[dict], transactions: list[dict],
                  ids: list[str]) -> list[dict]:
    """A Bank of America file's readings, less its last day's when the file was downloaded before
    that day's last rows posted, so that its balance for the day is an older one. That shows in the
    rows stored for the day, which are all the file has and others besides. A day the file runs past
    was over, so its balance counts whatever is stored. Called before the file's own rows are stored.
    A day without a reading takes the file's."""
    if not readings:
        return readings
    last = max(readings, key=lambda reading: reading["as_of"])
    day = (last["account"], last["as_of"])
    in_file = {row_id for row, row_id in zip(transactions, ids) if row["date"] == last["as_of"]}
    stored = {row_id for (row_id,) in connection.execute(
        "SELECT id FROM transactions WHERE account = ? AND date = ?", day)}
    known = connection.execute("SELECT 1 FROM balances WHERE account = ? AND as_of = ?", day).fetchone()
    older = known and in_file < stored
    return [reading for reading in readings if not (older and reading is last)]


def write_readings(connection: sqlite3.Connection, readings: list[dict], source: str, recorded_at: str) -> tuple[int, int]:
    """Store readings ({account, as_of, balance}), each replacing an earlier reading for the same
    account and day. Returns how many were written (new or changed) and how many were already
    there unchanged."""
    written = unchanged = 0
    for reading in readings:
        stored = connection.execute("SELECT balance, source FROM balances WHERE account = ? AND as_of = ?",
                                    (reading["account"], reading["as_of"])).fetchone()
        if stored and round(stored[0], 2) == round(reading["balance"], 2):
            if stored[1] in FEED_SERVICES and source not in FEED_SERVICES:  # the bank's own file says so now
                connection.execute("UPDATE balances SET source = ? WHERE account = ? AND as_of = ?",
                                   (source, reading["account"], reading["as_of"]))
            unchanged += 1
            continue
        connection.execute(
            "INSERT OR REPLACE INTO balances (account, as_of, balance, source, recorded_at) VALUES (?, ?, ?, ?, ?)",
            (reading["account"], reading["as_of"], reading["balance"], source, recorded_at),
        )
        written += 1
    return written, unchanged


def written_with_minus(rows: list[list[str]], column: int) -> bool | None:
    """Whether a debit or credit column is usually written with a minus sign, for the layout its file
    is taught with: most of its amounts are below zero. None when it has none, or as many each way."""
    amounts = [parse_number(cell(row, column)) or 0 for row in rows]
    below, above = sum(amount < 0 for amount in amounts), sum(amount > 0 for amount in amounts)
    return None if below == above else below > above


def debit_and_credit(debit: float, credit: float, minus: list[str] | None, unseen: list[str] = ()) -> float:
    """What one row moved: credit minus debit, each turned round first when its bank writes it with a
    minus sign (`minus`, a layout's written_with_minus), so an amount the other way is a reversal.
    A layout from before that was saved has None: every debit is money out, whatever its sign. So is
    each side in `unseen` (sign_not_seen): the taught file had no amounts there, so only the column's
    heading says which way its money moves."""
    if "debit" in unseen:
        debit = abs(debit)
    if "credit" in unseen:
        credit = abs(credit)
    if minus is None:
        return round(credit - abs(debit), 2)
    return round((-credit if "credit" in minus else credit) - (-debit if "debit" in minus else debit), 2)


def parse_layout(rows: list[list[str]], header_index: int, layout: dict) -> list[dict]:
    """A CSV in a taught layout. One amount column is flipped when spending shows as positive; debit
    and credit columns become one amount (debit_and_credit)."""
    columns = column_positions(rows[header_index])
    date_column, amount_columns = date_and_amounts(rows[header_index], layout["name"], layout)
    parsed = []
    for number, row, day in dated_rows(rows, header_index, date_column, amount_columns, layout["day_first"]):
        amounts = [parse_amount(cell(row, column), number) for column in amount_columns]
        if all(amount is None for amount in amounts):
            continue
        if layout["amount"]:
            amount = -amounts[0] if layout["spending_is"] == "positive" else amounts[0]
        else:
            amount = debit_and_credit(amounts[0] or 0, amounts[1] or 0, layout["written_with_minus"],
                                      layout["sign_not_seen"])
        description = " ".join(cell(row, columns[name]).strip() for name in layout["description"])
        parsed.append(transaction(layout["account"], day, amount + 0.0, description))
    return parsed


def parse_ofx(text: str, matches: list[dict], today: str) -> tuple[list[dict], list[dict], list[str]]:
    """An OFX/QFX file: each statement's transactions, on the account its number ends like, and
    the holdings of each investment statement that lists its positions, as of its DTASOF (or
    `today`, an ISO date, without one). Last, each holding whose value can't be read, with its
    account's name: that account's holdings are left out whole, from every statement of it, since
    the rest would add up to less than it holds."""
    try:
        found = ofx.statements(text)
    except ofx.OfxError as problem:
        raise LoadError(str(problem)) from None
    if not found:
        raise LoadError("it looks like OFX but holds no statement")
    parsed, holdings, unread, unknown_value = [], [], [], set()
    for statement in found:
        account = formats.ofx_account(statement["account_number"], matches)
        if account is None:
            ends = "".join(c for c in statement["account_number"] if c.isdigit())[-4:]
            raise UnknownLayout(f"its {statement['kind']} account ending {ends or '(no number)'} isn't one of yours yet",
                                "ofx", ends)
        parsed += [{"account": account, "date": row["date"], "month": row["date"][:7], "amount": row["amount"],
                    "description": row["description"]} for row in statement["transactions"]]
        holdings += [{**holding, "account": account, "as_of": statement["as_of"] or today}
                     for holding in statement["positions"] or []]
        if statement["unread"]:
            unknown_value.add(account)
            unread += [f"{name} in {config.ACCOUNTS[account]['name']}" for name in statement["unread"]]
    return parsed, [holding for holding in holdings if holding["account"] not in unknown_value], unread


def unread_words(unread: list[str]) -> str:
    """What the page and the command line say about holdings whose value can't be read."""
    return (f"no value this app can read for {', '.join(unread)}. So no holdings or balance were stored for an account "
            "named here from this file: type its balance with Record a balance on the Net worth tab.")


def row_ids(transactions: list[dict]) -> list[str]:
    """Each row's id: the SHA-256 of account|date|amount|description|occurrence, where occurrence
    counts identical rows within the file, so two identical charges on one day are both kept."""
    seen: Counter[tuple[str, str, str, str]] = Counter()
    ids = []
    for row in transactions:
        key = (row["account"], row["date"], f"{row['amount']:.2f}", row["description"])
        seen[key] += 1
        ids.append(hashlib.sha256("|".join([*key, str(seen[key])]).encode()).hexdigest())
    return ids


def insert_new(connection: sqlite3.Connection, transactions: list[dict], ids: list[str], imported_at: str) -> int:
    """Insert the rows whose ids aren't stored yet; return how many were new. A row already stored
    without the bank's own category takes it from this file when this file has one, so a detailed
    Amex download after a plain one of the same month still brings its categories."""
    before = connection.total_changes
    connection.executemany(
        "INSERT OR IGNORE INTO transactions (id, account, date, amount, description, category, month, imported_at,"
        " source_category) VALUES (?, ?, ?, ?, ?, 'uncategorized', ?, ?, ?)",  # categorize.py sorts it out
        [
            (row_id, row["account"], row["date"], row["amount"], row["description"], row["month"], imported_at,
             row.get("source_category"))
            for row_id, row in zip(ids, transactions)
        ],
    )
    new = connection.total_changes - before
    connection.executemany(
        "UPDATE transactions SET source_category = ? WHERE id = ? AND source_category IS NULL",
        [(row["source_category"], row_id) for row_id, row in zip(ids, transactions) if row.get("source_category")],
    )
    return new


# ---------------------------------------------------------------- bank feeds


def parse_feed(rows: list[list[str]], header_index: int) -> dict:
    """A file feeds.py wrote, one account's rows from one fetch: {"service", "account", "since",
    "rows" (transactions with their "feed_id"), "reading" (None without a balance line)}. The
    service is None for a file with no lines. Its LoadErrors never quote an amount or a merchant,
    since nobody reads these files."""
    columns = column_positions(rows[header_index])
    found: dict = {"service": None, "account": None, "since": None, "rows": [], "reading": None}
    seen: dict[str, dict] = {}
    for number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        if not any(text.strip() for text in row):
            continue
        if len(row) != len(rows[header_index]):
            raise LoadError(f"row {number}: it doesn't have as many cells as the header")
        line = {name: row[position].strip() for name, position in columns.items()}
        source = (line["feed"], line["account"], parse_date(line["since"]))
        if found["service"] is None:
            if source[0] not in FEED_SERVICES:
                raise LoadError(f"row {number}: its Feed isn't one this app knows")
            if source[1] not in config.ACCOUNTS:
                raise LoadError(f"the account {source[1]!r} isn't among your accounts: add it to accounts.toml, "
                                "or match the feed again (uv run feeds.py match)")
            if source[2] is None:
                raise LoadError(f"row {number}: its Since isn't a date")
            found |= dict(zip(("service", "account", "since"), source))
        elif source != (found["service"], found["account"], found["since"]):
            raise LoadError(f"row {number}: it has another Feed, Account or Since than the first row")
        day = parse_date(line["date"])
        value = parse_number(line["amount"] if line["row id"] else line["balance"])
        if day is None or value is None:
            raise LoadError(f"row {number}: its {'date' if day is None else 'amount'} can't be read")
        value = round(value, 2) + 0.0  # no -0.0
        if line["row id"]:
            entry = {**transaction(line["account"], day, value, line["description"]), "feed_id": line["row id"]}
            if seen.setdefault(line["row id"], entry) is entry:
                found["rows"].append(entry)
            elif seen[line["row id"]] != entry:
                raise LoadError(f"row {number}: its Row Id is another row's too")
        elif found["reading"]:
            raise LoadError(f"row {number}: a second balance")
        else:
            found["reading"] = {"account": line["account"], "as_of": day, "balance": value}
    return found


def closest_pairs(rows: list[dict], candidates: list[dict]) -> dict[int, dict]:
    """Which stored row each of these rows is: {index in rows: its candidate}. A candidate ({id, date,
    amount}) fits a row with the same amount to the cent and a date at most FEED_WINDOW_DAYS away, or its
    own "within" days; one with a "description" needs the same one. The closest dates pair
    first, each row and each stored row once, so equal charges on neighbouring days find their own.

    A row left over then takes the stored row of a pair whose dates differ, when that pair's row fits
    a stored row that is still free: charges on the 1st and 2nd that the bank dates the 5th and 6th
    are two, though the 5th is closest to the 2nd."""
    by_amount: dict[int, list[dict]] = {}
    for candidate in candidates:
        by_amount.setdefault(round(candidate["amount"] * 100), []).append(candidate)
    fits = []  # (what sorts it, index, candidate)
    for index, row in enumerate(rows):
        for candidate in by_amount.get(round(row["amount"] * 100), []):
            days = abs((date.fromisoformat(row["date"]) - date.fromisoformat(candidate["date"])).days)
            described = candidate.get("description")
            if days <= candidate.get("within", FEED_WINDOW_DAYS) and (
                    described is None or normalize(described) == normalize(row["description"])):
                order = (days, described is None, row["date"], candidate["date"], index, candidate["id"])
                fits.append((order, index, candidate))
    fits.sort(key=lambda fit: fit[0])
    pairs: dict[int, dict] = {}
    taken: dict[str, int] = {}  # a stored row's id -> the row paired with it
    for _, index, candidate in fits:
        if index not in pairs and candidate["id"] not in taken:
            pairs[index] = candidate
            taken[candidate["id"]] = index
    fitting: dict[int, list[dict]] = {}
    for _, index, candidate in fits:
        fitting.setdefault(index, []).append(candidate)
    for index in [index for index in fitting if index not in pairs]:
        for wanted in fitting[index]:
            other = taken[wanted["id"]]  # every stored row that fits a row left over is taken
            free = next((candidate for candidate in fitting[other] if candidate["id"] not in taken), None)
            if free and rows[other]["date"] != wanted["date"]:
                pairs[index], pairs[other] = wanted, free
                taken[wanted["id"]], taken[free["id"]] = index, other
                break
    return pairs


def feed_candidates(connection: sqlite3.Connection, feed: dict) -> list[dict]:
    """The stored rows a feed file's new rows could be, for closest_pairs: those a bank's own file
    brought and no feed row is yet, and those whose feed rows are gone from the service.

    Gone means that none of a row's feed ids is in this file, though the file covers its day: from
    Since to the file's newest row, as an older file says nothing about later days. When the
    file has none of the ids it should have, the account was connected again and every id is new: then a
    date a few days off still fits, and so do the days before Since that the file has rows for (a card's
    row is dated before it posted). Otherwise only one on the same day does, so a row the service
    left out for once is never taken for the next equal charge."""
    account, in_file = feed["account"], {row["feed_id"] for row in feed["rows"]}
    first, last = min(row["date"] for row in feed["rows"]), max(row["date"] for row in feed["rows"])
    known = connection.execute(
        "SELECT f.feed_id, f.id, f.date, f.description, t.amount FROM feed_rows AS f JOIN transactions AS t ON t.id = f.id"
        " WHERE f.account = ?", (account,)).fetchall()
    present = {row_id for feed_id, row_id, *_ in known if feed_id in in_file}
    expected = any(feed["since"] <= day <= last for _, _, day, _, _ in known)
    connected_again = expected and not present
    start = min(first, feed["since"]) if connected_again else feed["since"]
    gone = [{"id": row_id, "date": day, "description": description, "amount": amount,
             "within": FEED_WINDOW_DAYS if connected_again else 0}
            for _, row_id, day, description, amount in known if row_id not in present and start <= day <= last]
    from_files = connection.execute(
        "SELECT id, date, amount FROM transactions WHERE account = ? AND date BETWEEN date(?, ?) AND date(?, ?)"
        " AND id NOT IN (SELECT id FROM feed_rows WHERE account = ?)",
        (account, first, f"-{FEED_WINDOW_DAYS} days", last, f"+{FEED_WINDOW_DAYS} days", account)).fetchall()
    return gone + [{"id": row_id, "date": day, "amount": amount} for row_id, day, amount in from_files]


def insert_feed_rows(connection: sqlite3.Connection, feed: dict, imported_at: str) -> int:
    """Store a feed file's rows that aren't stored yet and note which stored row each one is;
    return how many were new. A row that is already here keeps its date, text and id."""
    known = {feed_id for (feed_id,) in connection.execute(
        "SELECT feed_id FROM feed_rows WHERE account = ?", (feed["account"],))}
    rows = [row for row in feed["rows"] if row["feed_id"] not in known]
    if not rows:
        return 0
    pairs = closest_pairs(rows, feed_candidates(connection, feed))
    links = []
    for index, row in enumerate(rows):
        if index in pairs:
            row_id = pairs[index]["id"]
            earlier = connection.execute("SELECT file_id FROM feed_rows WHERE account = ? AND id = ?",
                                         (row["account"], row_id)).fetchone()
            file_id = earlier[0] if earlier else row_id  # without one, a bank's own file brought the row
        else:
            row_id = hashlib.sha256(f"feed|{row['account']}|{row['feed_id']}".encode()).hexdigest()
            file_id = None
        links.append((row["account"], row["feed_id"], row_id, file_id, row["date"], row["description"]))
    connection.executemany(
        "INSERT INTO feed_rows (account, feed_id, id, file_id, date, description) VALUES (?, ?, ?, ?, ?, ?)", links)
    return insert_new(connection, rows, [link[2] for link in links], imported_at)


def stored_ids(connection: sqlite3.Connection, transactions: list[dict], ids: list[str]) -> list[str]:
    """The ids a bank file's rows are stored under: their own (row_ids), but for a row a feed
    brought first, which keeps the id it got then. Such a row found here for the first time is noted
    in feed_rows, so the next file knows it. Accounts without feed rows keep every id."""
    ids = list(ids)
    for account in {row["account"] for row in transactions}:
        feed_brought = connection.execute(
            "SELECT DISTINCT f.id, f.file_id, t.date, t.amount FROM feed_rows AS f JOIN transactions AS t ON t.id = f.id"
            " WHERE f.account = ?", (account,)).fetchall()
        if not feed_brought:
            continue
        by_file_id = {file_id: row_id for row_id, file_id, _, _ in feed_brought if file_id}
        stored = {row_id for (row_id,) in connection.execute("SELECT id FROM transactions WHERE account = ?", (account,))}
        own = [index for index, row in enumerate(transactions) if row["account"] == account]
        new = [index for index in own if ids[index] not in by_file_id and ids[index] not in stored]
        pairs = closest_pairs([transactions[index] for index in new],
                              [{"id": row_id, "date": day, "amount": amount}
                               for row_id, file_id, day, amount in feed_brought if file_id is None])
        for position, candidate in pairs.items():
            file_id = ids[new[position]]
            connection.execute("UPDATE feed_rows SET file_id = ? WHERE account = ? AND id = ?",
                               (file_id, account, candidate["id"]))
            by_file_id[file_id] = candidate["id"]
        for index in own:
            ids[index] = by_file_id.get(ids[index], ids[index])
    return ids


def feed_reading_counts(connection: sqlite3.Connection, feed: dict, file_name: str) -> bool:
    """Whether a feed's balance is stored: not over one for the day from a bank's own file or typed
    on the page, and not over a feed's own when a later fetch of the account is in already."""
    reading = feed["reading"]
    stored = connection.execute("SELECT source FROM balances WHERE account = ? AND as_of = ?",
                                (reading["account"], reading["as_of"])).fetchone()
    if stored is None:
        return True
    if stored[0] not in FEED_SERVICES:
        return False
    this = FEED_FILE.search(file_name)
    fetches = [FEED_FILE.search(name) for (name,) in connection.execute(
        "SELECT file FROM imports WHERE institution = ?", (feed["service"],))]
    return not this or all(other[2] <= this[2] for other in fetches if other and other[1] == this[1])


def yours_of_the_day(connection: sqlite3.Connection, readings: list[dict]) -> dict[str, str]:
    """The accounts among a feed's positions whose balance of that day is from a download of yours or typed on
    the page, with that balance's source: those keep it, with their holdings."""
    return {reading["account"]: source for reading in readings
            for (source,) in connection.execute("SELECT source FROM balances WHERE account = ? AND as_of = ?",
                                                (reading["account"], reading["as_of"])) if source not in FEED_SERVICES}


def load_feed(path: Path, connection: sqlite3.Connection, imported_at: str, rows: list[list[str]],
              header_index: int) -> dict:
    """Load a file feeds.py wrote; return its imports row, with "feed" (the account's key, or an
    empty text for a file with no lines). Raises LoadError, and then stores nothing."""
    feed = parse_feed(rows, header_index)
    with connection:  # one database transaction per file, begun before the first look at what is stored
        connection.execute("BEGIN IMMEDIATE")
        new = insert_feed_rows(connection, feed, imported_at)
        if feed["reading"] and feed_reading_counts(connection, feed, path.name):
            write_readings(connection, [feed["reading"]], feed["service"], imported_at)
        record = {"file": path.name, "institution": feed["service"] or FEED, "rows_read": len(feed["rows"]),
                  "rows_new": new, "rows_duplicate": len(feed["rows"]) - new, "imported_at": imported_at}
        connection.execute(
            "INSERT INTO imports (file, institution, rows_read, rows_new, rows_duplicate, imported_at)"
            " VALUES (:file, :institution, :rows_read, :rows_new, :rows_duplicate, :imported_at)", record)
    return {**record, "feed": feed["account"] or ""}


# ---------------------------------------------------------------- files


def load_file(path: Path, connection: sqlite3.Connection, imported_at: str, known: dict | None = None) -> dict:
    """Load one export and record it in imports; return that imports row. `known` is what
    formats.read_formats returns; it's read here when not given. When rows were left out for a date
    that can't be read, the result also names them as "left_out" (left_out_rows).

    Raises LoadError, in which case nothing from the file is inserted.
    """
    known = known if known is not None else formats.read_formats()
    if path.suffix.lower() == ".zip":  # an Amazon order history: receipts, not transactions
        return load_receipts(path, connection, imported_at, known)
    try:
        text = read_text(path)
    except OSError as error:
        raise LoadError(f"can't read it: {error}") from None
    readings: list[dict] = []
    holdings: list[dict] = []
    fed = False  # Fidelity's positions from a bank feed
    extra: dict = {}  # what the page says about a file's holdings and the rows left out, beyond its imports row
    if ofx.is_ofx(text):
        institution = "ofx"
        transactions, holdings, unread = parse_ofx(text, known["ofx"], imported_at[:10])
        readings = holding_readings(holdings)
        if readings:
            extra = {"as_of": max(reading["as_of"] for reading in readings), "accounts": len(readings)}
        if unread:
            extra["unread"] = unread
    else:
        rows = csv_rows(text)
        if rows and receipts_module().amazon_intent(rows[0]):
            return load_receipts(path, connection, imported_at, known, rows=rows)
        try:
            header_index, institution, layout = find_header(rows, text, known["csv"])
        except UnknownLayout:
            taught = next(((index, stored) for index, row in enumerate(rows[:30])
                           if (stored := formats.match_layout(row, known.get("receipt", [])))), None)
            if taught is None:
                raise
            return load_receipts(path, connection, imported_at, known, rows=rows, taught=taught)
        if institution == FEED and not layout:
            return load_feed(path, connection, imported_at, rows, header_index)
        if layout and institution in {*PARSERS, POSITIONS}:  # a layout may be called what a built-in reader is
            institution += " (taught)"
        if layout:
            transactions = parse_layout(rows, header_index, layout)
        elif institution == POSITIONS:
            transactions = []
            fed = "feed" in column_positions(rows[header_index])  # written by feeds.py, not downloaded
            holdings, read, skipped, unread = parse_positions(rows, header_index)
            as_of = positions_date(path.name, rows, header_index) or imported_at[:10]
            for holding in holdings:
                holding["as_of"] = as_of
            readings = holding_readings(holdings)
            extra = {"as_of": as_of, "accounts": len(readings), "skipped": skipped}
            if skipped:  # so the page can add them and import the file again
                extra |= {"path": str(path), "matched": sorted({*unread, *(holding["account"] for holding in holdings)})}
            if fed:
                extra["fed"] = True
            if unread:
                extra["unread"] = [f"{name} in {config.ACCOUNTS[account]['name']}"
                                   for account, names in unread.items() for name in names]
        else:
            transactions = PARSERS[institution](rows, header_index)
            account = BUILT_IN_ACCOUNTS.get(institution)
            if account and account not in config.ACCOUNTS:  # read first, so a broken file says so instead
                raise UnknownLayout(
                    f"its rows go to the account {account}, which isn't among your accounts yet: add it on the "
                    "page, or copy its [[account]] from accounts.example.toml into accounts.toml", institution)
            if institution == "bofa":
                readings = bofa_readings(rows, header_index)
        if institution != POSITIONS:
            left_out = left_out_rows(rows, header_index, *date_and_amounts(rows[header_index], institution, layout),
                                     day_first=bool(layout and layout["day_first"]))
            if left_out:
                extra["left_out"] = left_out
    ids = row_ids(transactions)
    with connection:  # one database transaction per file: all of it or none of it
        connection.execute("BEGIN IMMEDIATE")  # another import can't store a row between the look and the insert
        ids = stored_ids(connection, transactions, ids)
        if institution == "bofa":
            readings = without_older(connection, readings, transactions, ids)
        new = insert_new(connection, transactions, ids, imported_at)
        source = FED_POSITIONS if fed else institution.replace(" ", "_")
        kept = yours_of_the_day(connection, readings) if fed else {}
        if kept:
            readings = [reading for reading in readings if reading["account"] not in kept]
            holdings = [holding for holding in holdings if holding["account"] not in kept]
            extra["kept"] = len(kept)
            extra["downloaded"] = "fidelity_positions" in kept.values()  # that day went to analyst-desk already
        written, unchanged = write_readings(connection, readings, source, imported_at)
        write_holdings(connection, holdings, source, imported_at)
        record = {
            "file": path.name,
            "institution": institution,
            "rows_read": read if institution == POSITIONS else len(transactions),
            "rows_new": written if institution == POSITIONS else new,
            "rows_duplicate": unchanged + len(kept) if institution == POSITIONS else len(transactions) - new,
            "imported_at": imported_at,
        }
        connection.execute(
            "INSERT INTO imports (file, institution, rows_read, rows_new, rows_duplicate, imported_at)"
            " VALUES (:file, :institution, :rows_read, :rows_new, :rows_duplicate, :imported_at)",
            record,
        )
    return {**record, **extra}


def receipts_module():
    """The receipts module, imported late: it reads this one's helpers, so this can't import it above."""
    import receipts
    return receipts


def load_receipts(path: Path, connection: sqlite3.Connection, imported_at: str, known: dict,
                  rows: list[list[str]] | None = None, taught: tuple[int, dict] | None = None) -> dict:
    """Load a receipt file: an Amazon order-history zip or CSV, or a CSV in a taught [[receipt]]
    layout (`taught`, its header row's index and the layout, with `rows` the file's). It is already
    saved in EXPORTS_DIR like any export, and adds no transactions: categorize's pass 5 reads it
    from there. Records an imports row whose institution is amazon or the layout's name, rows_read
    its items, rows_new the charge groups no earlier receipt file had, rows_duplicate the rest of
    rows_read. Raises LoadError, with no product name in it, for a file that can't be used."""
    if path.resolve().parent != config.EXPORTS_DIR.resolve():
        raise LoadError("an order history counts only from the exports folder: import it on the page, "
                        "or copy it there first")
    receipts = receipts_module()
    try:
        if taught:
            source, items = taught[1]["name"], receipts.read_layout_receipts(rows, taught[0], taught[1])
        else:
            source, items = receipts.AMAZON_SOURCE, receipts.read_amazon(path)
    except receipts.ReceiptError as error:
        raise LoadError(str(error)) from None
    except (zipfile.BadZipFile, OSError, UnicodeError, zlib.error, RuntimeError, EOFError,
            NotImplementedError, ValueError, csv.Error) as error:
        raise LoadError(f"can't read it ({type(error).__name__})") from None
    keys ={group["key"] for group in receipts.charge_groups(items, source)}
    seen: set[str] = set()
    for earlier, earlier_source, layout in receipts.receipt_files(config.EXPORTS_DIR, known.get("receipt", [])):
        if earlier.resolve() == path.resolve() or (earlier.parent == path.parent and receipts.upload_order(earlier) > receipts.upload_order(path)):
            continue  # this file itself, or one saved after it
        try:
            seen |= {group["key"] for group in receipts.charge_groups(receipts.read_receipt_file(earlier, layout),
                                                                       earlier_source)}
        except Exception:  # noqa: BLE001: an earlier file that can't be read has no groups to compare with
            continue
    new = len(keys - seen)
    record = {"file": path.name, "institution": source, "rows_read": len(items), "rows_new": new,
              "rows_duplicate": len(items) - new, "imported_at": imported_at}
    with connection:
        connection.execute(
            "INSERT INTO imports (file, institution, rows_read, rows_new, rows_duplicate, imported_at)"
            " VALUES (:file, :institution, :rows_read, :rows_new, :rows_duplicate, :imported_at)", record)
    return {**record, "receipt": True}


def load_files(paths: list[Path], db_path: Path | None = None, imported_at: str | None = None) -> list[dict]:
    """Load each export as one import run, into config.DB_PATH unless db_path is given. A caller
    loading files one call at a time (the inbox) passes one imported_at, so they show as one run.

    Returns one result per file: its imports row, or {"file": name, "error": reason} for a file
    that was rejected.
    """
    imported_at = imported_at or datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        known = formats.read_formats()
    except formats.FormatsError as error:
        return [{"file": path.name, "error": str(error)} for path in paths]
    connection = db.connect(db_path)
    results: list[dict] = []
    try:
        for path in paths:
            try:
                results.append(load_file(path, connection, imported_at, known))
            except UnknownLayout as error:
                results.append({"file": path.name, "error": str(error), "unknown": error.kind,
                                "account_ends": error.account_ends, "labels": error.labels,
                                "matched": error.matched, "path": str(path)})
            except LoadError as error:
                results.append({"file": path.name, "error": str(error)})
    finally:
        connection.close()
    return results


def csv_files(paths: list[Path]) -> list[Path]:
    """The files named, plus the CSV, OFX, QFX and ZIP files inside any folders named, in a stable order."""
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(child for child in path.iterdir() if child.suffix.lower() in (".csv", ".ofx", ".qfx", ".zip")))
        else:
            files.append(path)
    return files


def main(argv: list[str] | None = None) -> int:
    """Load the exports named on the command line; return 1 if any file was rejected."""
    parser = argparse.ArgumentParser(description="Load bank CSV exports into finance.db.")
    parser.add_argument("paths", nargs="+", type=Path, help="export files, or folders of them")
    args = parser.parse_args(argv)
    files = csv_files(args.paths)
    if not files:
        print("no export files found", file=sys.stderr)
        return 1
    import actions  # it reads this module's names, so it can't be imported above

    results, imported_at = [], datetime.now().astimezone().isoformat(timespec="seconds")  # one run
    for path in files:  # only the page can ask, and a guess could store a file a second time, on another account
        if actions.accounts_to_ask(path):
            results.append({"file": path.name, "error": "more than one account could have this file; import it on the page, which asks"})
        else:
            results += load_files([path], imported_at=imported_at)
    for result in results:
        if "error" in result:
            print(f"{result['file']}: rejected: {result['error']}", file=sys.stderr)
        else:
            print(
                f"{result['file']}: {result['institution']}, {result['rows_read']} read, "
                f"{result['rows_new']} new, {result['rows_duplicate']} duplicate"
            )
            if result.get("unread"):
                print(f"{result['file']}: {unread_words(result['unread'])}", file=sys.stderr)
            if result.get("left_out"):
                print(f"{result['file']}: {left_out_words(result['left_out'])}", file=sys.stderr)
    return 1 if any("error" in result for result in results) else 0


if __name__ == "__main__":
    sys.exit(main())
