"""Scrub real bank exports into samples that are safe to share with Claude Code.

Run it yourself, in your own terminal, on files straight from the bank:

    uv run scrub.py ~/Downloads/stmt.csv ~/Downloads/activity.csv --redact "Jane Example"

Each input becomes samples/<name>.scrubbed.csv with the same layout (preamble lines, header,
data rows, footer lines), so the loader's parsers see the real shape. In <name> too, long numbers
are replaced and every --redact phrase becomes REDACTED; a date (2026-10-31, 20261031) stays. In
the data rows:

- amounts are rounded to whole dollars and keep their format; a non-zero amount never rounds
  to zero, and both legs of a transfer round to the same value, so they still match;
- balance columns become zero;
- account-number and card-number columns have every digit replaced;
- names in a column of people (Card Member, Cardholder, Member Name, Account Holder, Purchased By)
  become REDACTED;
- dates, prices, merchant text, Fidelity actions and account labels are kept;
- an amount or balance in a format the script doesn't know ("234.56 CR", "1,234.56-") becomes zero.

A Fidelity positions download (Portfolio_Positions_<date>.csv) has no dates: its header names an
account column and a Current Value column, and every one of its numbers is a holding's value, price
or size. In its data rows every number becomes zero; account numbers are masked and the account
names, symbols and descriptions are kept, so the file still shows a parser its shape.

Everywhere else too: bare numbers outside the data rows (BofA's summary block) become zero, and so
does money written inside text ("$45", "1,234.56");
the names in the INDN: and IND NAME: fields, Zelle payments (whatever the bank's wording, but
not a name in the memo after "for") and wire beneficiaries, and every --redact phrase, become REDACTED,
also with other spaces, a hyphen or an underscore between the phrase's words; and any run of five or
more digits, four digits that are not a year, or seven or more digits in groups (123-45-6789, 123 45 6789,
"(312) 555-0123") that are not a date, become a stand-in of the same length. Within one run the same
digits always get the same stand-in, so distinct accounts and references stay distinct.

An Amazon order history (Order History.csv, before December 2026 Retail.OrderHistory*.csv, alone or
inside the .zip Amazon sends, whose other members are ignored and never extracted) is scrubbed too:
the address, gift, tracking and carrier columns are dropped (header and cells); the payment type
keeps its column but each value becomes CARD, BANK, OTHER (gift card, points, rewards) or UNKNOWN;
each product name becomes "ITEM <n>" (the same name, the same n) unless --keep-items is passed;
order ids keep their shape but their digits are replaced, the same id always by the same stand-in;
amounts are rounded as above. Each order-history member becomes <member name>.scrubbed.csv, with a
number after the name when the zip holds two of one name.

A file is refused, and nothing is written for it, when no header row or no data rows can be
found. The script prints counts, never values. Read every output before you share it.
"""

from __future__ import annotations

import argparse
import codecs
import csv
import io
import re
import sys
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

REDACTED = "REDACTED"
DEFAULT_OUT = Path(__file__).resolve().parent / "samples"

# A cell holding one number and nothing else: "-1,234.56", "$12.00", "(45.10)", " 625", "+0.43%".
NUMBER = re.compile(r"^(\s*[-+($]*)(\d[\d,]*)(\.\d+)?(\)?%?\s*)$")
# One number with other symbols or a credit or debit mark around it: "- 500", "234-", "234 CR".
LONE_FIGURE = re.compile(r"\W*\d[\d,]*(?:\.\d[\d,]*)?\W*(?:CR|DR)?\W*", re.IGNORECASE)
# Money inside text: after a currency sign, with grouped thousands, or with cents. A rate ("4.25%")
# and a date written with dots aren't money.
MONEY = re.compile(r"(?<=[$\u20ac\u00a3])(\s*[-+(]?\s*)(?:\d[\d,]*(?:\.\d+)?|\.\d+)"
                   r"|(?<![\d.,])()(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d*\.\d{2})(?![\d%]|[.,]\d)")
DATE = re.compile(r"^\s*(\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2})\s*$")
DIGITS = re.compile(r"\d+")
# Digits with a hyphen, a dot or a bracket between them, as in "123-45-6789". A space joins them only
# after an area code, "(312) 555-0123": two dates or two amounts can stand beside each other. So a
# space or an en dash counts only in the shape of an SSN, a phone, an account or a card number, first here.
DIGIT_GROUPS = re.compile(r"(?<!\d)(?<!\d[/.,-])(?:\d{3}[ \u2013]\d\d[ \u2013]\d{4}|\d{3}\)?[ \u2013]\d{3}[ \u2013]\d{3,4}"
                          r"|\d{4}(?:[ \u2013]\d{4}){3}|\d{4}[ \u2013]\d{6}[ \u2013]\d{5})(?!\d|[/.,-]\d)"
                          r"|\d+(?:(?:(?<=\(\d{3})\) |[-.()]{1,2})\d+)*")
# What may be a day in a file's name: "2026-10-31", "10-31-2026", "20261031".
NAME_DAY = re.compile(r"(?<!\d)(?:\d{4}([-.])\d{1,2}\1\d{1,2}|\d{1,2}([-.])\d{1,2}\2\d{4}|\d{8})(?!\d)")
YEAR = re.compile(r"(19|20)\d\d")
# A column of dates, by its normalized header: "Run Date", "VALUEDATE", "Date Posted". Not "Updated
# Balance", nor another word that only ends in the same letters.
DATE_HEADER = re.compile(r"(?<!up)(?<!man)(?<!vali)(?<!candi)(?<!consoli)date(?!d\b)")
# Names inside bank descriptions. Each pattern's first group is kept and the name after it
# becomes REDACTED:
#   ACH:       "... INDN:JANE EXAMPLE CO ID:123 WEB", "... IND NAME:JANE EXAMPLE TRN: 123"
#   Wires:     "... BNF:1/ACME ID:123 ...", "... /ACC/Jane Example", "... ORIG:JANE EXAMPLE ID:..."
# DOTALL: a cell can hold a line break, and the name before it has to go all the same.
NAME_FIELDS = [
    # Only a known label ends the name: before any other, the label's words can't be told from a surname.
    re.compile(r"((?:INDN|IND\s+NAME):)\s*.*?(?=\s+(?:(?:CO |IND )?ID|TRN):|$)", re.IGNORECASE | re.DOTALL),
    re.compile(r"((?:BNF|ORIG):\s*).*?(?=\s+ID:|$)", re.IGNORECASE | re.DOTALL),  # the name runs up to " ID:"
    re.compile(r"(/ACC/).*?(?=\s+[A-Z]+:|$)", re.IGNORECASE | re.DOTALL),
]
# Every bank words a Zelle payment its own way ("Zelle payment to JANE EXAMPLE for rent; Conf# abc",
# "Zelle Transfer Conf# abc; EXAMPLE, JANE", "ZEL*JANE EXAMPLE", "Payment to Jane Example via Zelle"),
# so in such a line every word is taken for a name unless it is known not to be (redact_zelle).
ZELLE = re.compile(r"\bzel(?:le)?\b", re.IGNORECASE)
# Known anywhere in the line: Zelle itself, a reference (after "Conf#", or with a digit in it), a date,
# and the memo after "for", which is kept as merchant text is. "to" and "from" come before a name.
ZELLE_FIXED = re.compile(
    r"(?:(?:via|with|through|using|by|on)\s+)?zel(?:le)?\b"
    r"|conf(?:irmation)?\W*#\W*[\w-]+|(?:conf(?:irmation)?|ref(?:erence)?)\b\W*(?=[a-z-]*\d)[\w-]+"
    r"|(?:on\s+)?\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
    r"|for\b.*?(?=\W+(?:conf(?:irmation)?|ref(?:erence)?|to|from|zel(?:le)?)\b|$)", re.IGNORECASE)
WORD, GAP = re.compile(r"\w*"), re.compile(r"\W*")
ZELLE_PARTY = re.compile(r"(?:to|from)\b", re.IGNORECASE)
# Known only where no name has begun: after "to", "Money" is somebody's name.
ZELLE_WORD = re.compile(
    r"(?:payments?|pmt|pymt|transfer|xfer|money|recurring|scheduled|instant|standard|online|mobile|quickpay|sent|received"
    r"|debit|credit|deposit|withdrawal|request|returned|reversal|fee|you|via|with|through|using|by|on)\b", re.IGNORECASE)

REPORT_ORDER = ["data rows", "amounts rounded", "numbers zeroed", "numbers masked", "names redacted"]


AMAZON_REPORT_ORDER = [
    "data rows", "amounts rounded", "numbers zeroed", "items renamed", "columns dropped", "numbers masked", "names redacted",
]
# The columns an Amazon order history must have, by normalized header name. Kept in one place so a
# scrubbed sample can correct them.
AMAZON_ORDER_ID = "order id"
AMAZON_PRODUCT = "product name"
AMAZON_PAYMENT = {"payment method type", "payment instrument type"}  # the second before December 2026
AMAZON_REQUIRED = [AMAZON_ORDER_ID, "order date", AMAZON_PRODUCT]
# Columns dropped entirely: addresses, gift details, tracking and carrier, phone numbers, recipients,
# and anything that names the product as surely as its name does (its ASIN or ISBN, a serial number).
AMAZON_DROP = re.compile(r"address|gift|tracking|carrier|phone|recipient|\bship(ping)? to\b|billing"
                         r"|\basin\b|\bisbn\b|serial")
# Columns whose text says nothing about you or a product; any other the script doesn't know becomes x.
AMAZON_PLAIN = {"website", "currency", "product condition"}
AMAZON_MONEY = re.compile(r"price|tax|charge|discount|subtotal|total|amount|refund")
# A positions file's columns of names and dates; every other one, account numbers aside, holds figures.
POSITIONS_LABEL = re.compile(r"\b(name|symbol|description|type|date|cusip)\b|^account$")
AMAZON_FILE = re.compile(r"^(?:Retail\.OrderHistory.*|Order History)\.csv$", re.IGNORECASE)
MAX_ZIP_MEMBER = 1 << 30  # bytes; a larger member is refused rather than read into memory


@dataclass
class AmazonMaps:
    """Stand-ins shared across a run so the same product or order id is always replaced the same way."""

    items: dict[str, str] = field(default_factory=dict)
    orders: dict[str, str] = field(default_factory=dict)


def normalize_header(name: str) -> str:
    """Lowercase a header cell, one space between its words: "Posted_Date" and "PostedDate" are "posted date"."""
    return " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", name).lower().split())


def header_layout(row: list[str]) -> str | None:
    """What a row would be the header of: "activity" when it names a date column and a different
    money column (an amount, or a debit or credit); "positions" when it names an account column and
    a Current Value column, as Fidelity's positions download does; None when neither."""
    names = [normalize_header(cell) for cell in row]
    dates = [i for i, name in enumerate(names) if DATE_HEADER.search(name)]
    amounts = [i for i, name in enumerate(names) if re.match(r"(amount|debit|credit|withdrawal|deposit)", name)]
    if any(d != a for d in dates for a in amounts):
        return "activity"
    if any(name.startswith("account") for name in names) and any(name.startswith("current value") for name in names):
        return "positions"
    return None


def find_header(rows: list[list[str]]) -> tuple[int, str] | None:
    """Index of the first header row and its layout (see header_layout), or None."""
    for index, row in enumerate(rows):
        layout = header_layout(row)
        if layout:
            return index, layout
    return None


def column_role(header: str) -> str:
    """How a data column is scrubbed, decided from its header text."""
    name = normalize_header(header)
    if re.search(r"\b(price|rate)\b", name):
        return "keep"
    if DATE_HEADER.search(name):
        return "date"
    if re.search(r"\bbal|balance|\brunning total\b", name):
        return "zero"
    if re.search(r"\b(account|card) (number|no\b|#)|\bacct\b", name):
        return "account number"
    if re.search(r"card ?member|card ?holder|account ?holder|member name|purchased by", name):
        return "person"
    if re.search(r"\b(amount|quantity|commission|fees?|interest|debits?|credits?|withdrawals?|deposits?)\b", name):
        return "round"
    return "text"


def rebuild_number(match: re.Match[str], value: Decimal, keep_sign: bool) -> str:
    """Write `value` in the matched cell's format: its symbols, sign, separators and decimals."""
    prefix, whole, fraction, suffix = match.group(1), match.group(2), match.group(3) or "", match.group(4)
    if not keep_sign:
        prefix = prefix.replace("-", "").replace("+", "").replace("(", "")
        suffix = suffix.replace(")", "")
    places = len(fraction) - 1 if fraction else 0
    spec = f",.{places}f" if "," in whole else f".{places}f"
    return prefix + format(value, spec) + suffix


def round_amount(cell: str, step: int, counts: Counter[str]) -> str:
    """Round a money cell to the nearest `step` dollars. A non-zero amount never becomes zero."""
    match = NUMBER.match(cell)
    if not match:
        return cell
    value = Decimal(match.group(2).replace(",", "") + (match.group(3) or ""))
    rounded = (value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step
    if rounded == 0 and value != 0:
        rounded = Decimal(step)
    counts["amounts rounded"] += 1
    return rebuild_number(match, rounded, keep_sign=True)


def zero_number(cell: str, counts: Counter[str]) -> str:
    """Replace a numeric cell with zero in the same format; leave any other cell alone."""
    match = NUMBER.match(cell)
    if not match:
        return cell
    counts["numbers zeroed"] += 1
    return rebuild_number(match, Decimal(0), keep_sign=False)


def zero_figures(text: str, counts: Counter[str]) -> str:
    """Zero every number in a cell whose format NUMBER doesn't know, keeping its symbols and decimals."""
    counts["numbers zeroed"] += 1
    return re.sub(r"\.\d+|\d[\d,]*", lambda match: re.sub(r"\d", "0", match[0]) if match[0][0] == "." else "0", text)


def zero_money(text: str, counts: Counter[str]) -> str:
    """Zero the money written inside a text cell; its other numbers are left alone."""
    def replace(match: re.Match[str]) -> str:
        counts["numbers zeroed"] += 1
        return (match[1] or "") + ("0.00" if "." in match[0] else "0")

    return MONEY.sub(replace, text)


def stand_in(digits: str, stand_ins: dict[str, str]) -> str:
    """A same-length replacement for a run of digits, the same for the whole run of the script."""
    if digits not in stand_ins:
        stand_ins[digits] = str(len(stand_ins) + 1).zfill(len(digits))
    return stand_ins[digits]


def redact_zelle(text: str) -> str:
    """Replace whoever a Zelle payment went to or came from with REDACTED, whatever the bank's wording.
    Any word not known to be the bank's own goes too: a line may lose more than the name, not less."""
    if not ZELLE.search(text):
        return text
    kept: list[str] = []  # the line's pieces, each run of unknown words as one REDACTED
    gap, in_name, position = "", False, 0
    while position < len(text):
        fixed = ZELLE_FIXED.match(text, position)
        party = None if fixed else ZELLE_PARTY.match(text, position)
        word = fixed or party or (None if in_name else ZELLE_WORD.match(text, position))
        if word:
            kept += [gap, word[0]]
            in_name = bool(party)
        else:
            word = WORD.match(text, position)
            if word[0] and kept[-1:] != [REDACTED]:
                kept += [gap, REDACTED]
            in_name = in_name or bool(word[0])
        after = GAP.match(text, word.end())
        gap, position = after[0], after.end()
    return "".join(kept) + gap


def redact_phrases(text: str, redact: list[str]) -> str:
    """Replace every phrase in `redact` with REDACTED, whatever spaces, hyphens, dots or underscores join its words."""
    for phrase in redact:
        text = re.sub(r"[\s_.-]+".join(map(re.escape, phrase.split())), REDACTED, text, flags=re.IGNORECASE)
    return text


def redact_names(text: str, redact: list[str], counts: Counter[str]) -> str:
    """Replace the names in a bank description, and every phrase in `redact`, with REDACTED."""
    redacted = redact_zelle(text)
    for pattern in NAME_FIELDS:
        redacted = pattern.sub(r"\g<1>" + REDACTED, redacted)
    redacted = redact_phrases(redacted, redact)
    if redacted != text:
        counts["names redacted"] += 1
    return redacted


def mask_digits(text: str, stand_ins: dict[str, str], counts: Counter[str]) -> str:
    """Replace digit runs, and longer numbers written in groups, that could identify someone. Years and
    dates are kept. A number gets the same stand-in with and without its hyphens."""
    def replace_run(match: re.Match[str]) -> str:
        digits = match[0]
        if len(digits) < 4 or (len(digits) == 4 and YEAR.fullmatch(digits)):
            return digits
        counts["numbers masked"] += 1
        return stand_in(digits, stand_ins)

    def replace_groups(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match[0])
        if match[0] == digits or len(digits) < 7:
            return DIGITS.sub(replace_run, match[0])
        if is_written_date(match[0]):
            return match[0]
        counts["numbers masked"] += 1
        replacement = iter(stand_in(digits, stand_ins))
        return re.sub(r"\d", lambda _: next(replacement), match[0])

    return DIGIT_GROUPS.sub(replace_groups, text)


def mask_text(text: str, redact: list[str], stand_ins: dict[str, str], counts: Counter[str]) -> str:
    """Redact names, then replace the numbers that could identify someone."""
    return mask_digits(redact_names(text, redact, counts), stand_ins, counts)


def is_day(text: str, layouts: tuple[str, ...]) -> bool:
    """Whether `text` is a day of 1900 to 2099 in one of the strptime layouts."""
    for layout in layouts:
        try:
            return 1900 <= datetime.strptime(text, layout).year <= 2099
        except ValueError:
            continue
    return False


def is_compact_date(digits: str) -> bool:
    """Whether eight digits are a day of 1900 to 2099, written 20261031 or 10312026."""
    return len(digits) == 8 and (is_day(digits, ("%Y%m%d",)) or is_day(digits, ("%m%d%Y",)))


def is_written_date(text: str) -> bool:
    """Whether the text is one day and nothing else: 2026-10-31, 10-31-2026, 31-10-2026, or with dots."""
    return any(is_day(text, tuple(layout.replace("-", mark) for layout in ("%Y-%m-%d", "%m-%d-%Y", "%d-%m-%Y")))
               for mark in "-.")


def scrubbed_name(stem: str, redact: list[str], stand_ins: dict[str, str]) -> str:
    """The output's file name. Banks put the account number in a download's name, so its long numbers
    get the same stand-ins as in the text, and the phrases in `redact` go, also when the name has an
    underscore or a hyphen for their spaces. Dates stay: the loader reads a positions file's from its
    name. Eight digits after a single letter are an account number (X12312026), never a date."""
    for phrase in sorted((phrase.split() for phrase in redact if phrase.strip()), key=lambda words: -len(" ".join(words))):
        stem = re.sub(r"[\s_.-]*".join(map(re.escape, phrase)), REDACTED, stem, flags=re.IGNORECASE)

    name, position = "", 0
    for day in NAME_DAY.finditer(stem):
        after_one_letter = re.search(r"(?:(?<![A-Za-z])[A-Za-z]|(?<=[a-z])[A-Z])$", stem[:day.start()])
        if is_written_date(day[0]) or (is_compact_date(day[0]) and not after_one_letter):
            name += mask_digits(stem[position:day.start()], stand_ins, Counter()) + day[0]
            position = day.end()
    return f"{name}{mask_digits(stem[position:], stand_ins, Counter())}.scrubbed.csv"


def mask_account_number(cell: str, stand_ins: dict[str, str], counts: Counter[str]) -> str:
    """Replace every digit in an account-number cell, consistently across rows and files."""
    if not DIGITS.search(cell):
        return cell
    counts["numbers masked"] += 1
    return DIGITS.sub(lambda match: stand_in(match.group(0), stand_ins), cell)


def scrub_words(text: str, redact: list[str], stand_ins: dict[str, str], counts: Counter[str]) -> str:
    """Scrub free text: names and phrases are redacted, money becomes zero, long numbers get a stand-in."""
    return mask_digits(zero_money(redact_names(text, redact, counts), counts), stand_ins, counts)


def scrub_header(header: list[str], redact: list[str], stand_ins: dict[str, str], counts: Counter[str]) -> list[str]:
    """The header row without the phrases in `redact`, money or long numbers; its other words name the columns."""
    return [mask_digits(zero_money(redact_phrases(cell, redact), counts), stand_ins, counts) for cell in header]


def scrub_data_cell(
    cell: str, role: str, redact: list[str], step: int, stand_ins: dict[str, str], counts: Counter[str]
) -> str:
    """Scrub one cell of a data row according to its column's role."""
    if not cell.strip():
        return cell
    if role == "keep":
        return cell if NUMBER.match(cell) else mask_text(cell, redact, stand_ins, counts)
    if role == "date":  # money all the same in a column such as "Interest year to date"
        day = re.match(r"\s*(\d{8})(?!\d)", cell)
        if day and is_compact_date(day[1]):
            return day[0] + scrub_words(cell[day.end():], redact, stand_ins, counts)
        return zero_figures(cell, counts) if LONE_FIGURE.fullmatch(cell) else scrub_words(cell, redact, stand_ins, counts)
    if role == "person":
        counts["names redacted"] += 1
        return REDACTED
    if role == "account number":
        return mask_account_number(redact_names(cell, redact, counts), stand_ins, counts)
    if NUMBER.match(cell):
        if role in ("zero", "label"):
            return zero_number(cell, counts)
        if role == "round" or "." in cell:  # a decimal in an unknown column is treated as money
            return round_amount(cell, step, counts)
    elif role in ("zero", "round") and DIGITS.search(cell) and not DATE.match(cell):
        return zero_figures(redact_names(cell, redact, counts), counts)
    return scrub_words(cell, redact, stand_ins, counts)


def scrub_loose_cell(cell: str, redact: list[str], stand_ins: dict[str, str], counts: Counter[str]) -> str:
    """Scrub a cell outside the data rows: a bare number becomes zero, text is masked."""
    if NUMBER.match(cell):
        return zero_number(cell, counts)
    if LONE_FIGURE.fullmatch(cell):
        return zero_figures(cell, counts)
    return scrub_words(cell, redact, stand_ins, counts)


def is_data_row(row: list[str], header: list[str], date_column: int | None) -> bool:
    """A row below the header is data when it is as wide as the header (a trailing comma, as
    Fidelity's positions rows end, allowed) or its date cell parses. A positions file has no date
    column, so there only the width counts."""
    if len(row) == len(header) or (len(row) == len(header) + 1 and not row[-1].strip()):
        return True
    return date_column is not None and len(row) > date_column and bool(DATE.match(row[date_column]))


def is_amazon_header(row: list[str]) -> bool:
    """True when a row names an order id column and a product name column."""
    names = {normalize_header(cell) for cell in row}
    return AMAZON_ORDER_ID in names and AMAZON_PRODUCT in names


def payment_class(cell: str) -> str:
    """CARD, BANK, OTHER (gift card, points, rewards) or UNKNOWN (anything else); empty stays empty."""
    # "Gift Certificate/Card" is a gift card: its "/card" must not read as a card.
    text = re.sub(r"gift\s*(?:certificates?\s*/\s*cards?|cards?\s*/\s*certificates?|cards?|certificates?)", " ", cell.lower())
    if not cell.strip():
        return cell
    if re.search(r"visa|master|amex|american express|discover|credit|debit|\bcard\b", text):
        return "CARD"
    if re.search(r"bank|checking|savings|\bach\b|\beft\b", text):
        return "BANK"
    return "OTHER" if re.search(r"gift|points|rewards|promo", cell.lower()) else "UNKNOWN"


def mask_order_id(order_id: str, orders: dict[str, str]) -> str:
    """Keep the id's shape (digits and separators), replace its digits; one id, one stand-in."""
    key = order_id.strip()
    if key not in orders:
        total = sum(len(run) for run in DIGITS.findall(key))
        digits = iter(str(len(orders) + 1).zfill(total)[-total:] if total else "")
        orders[key] = re.sub(r"\d", lambda _: next(digits), key)
    return orders[key]


def scrub_amazon_text(
    text: str, redact: list[str], step: int, stand_ins: dict[str, str],
    keep_items: bool = False, maps: AmazonMaps | None = None,
) -> tuple[str, Counter[str]]:
    """Scrub an Amazon order history. Returns the scrubbed text and counts of what changed."""
    maps = maps if maps is not None else AmazonMaps()
    rows = [row for row in csv.reader(io.StringIO(text, newline="")) if any(cell.strip() for cell in row)]
    if not rows or not is_amazon_header(rows[0]):
        raise ValueError("not an Amazon order history (no header row naming Order ID and Product Name)")
    header = rows[0]
    names = [normalize_header(cell) for cell in header]
    missing = [name for name in AMAZON_REQUIRED if name not in names]
    if missing:
        raise ValueError(f"order history is missing required column(s): {', '.join(missing)}")
    keep = [i for i, name in enumerate(names) if name in AMAZON_PAYMENT or not AMAZON_DROP.search(name)]
    phrases = sorted({phrase.strip() for phrase in redact if phrase.strip()}, key=len, reverse=True)
    counts: Counter[str] = Counter()
    counts["columns dropped"] = len(header) - len(keep)

    def scrub_cell(i: int, cell: str) -> str:
        name = names[i]
        if not cell.strip():
            return cell
        if name == AMAZON_ORDER_ID:
            counts["numbers masked"] += 1
            return mask_order_id(cell, maps.orders)
        if name in AMAZON_PAYMENT:
            return payment_class(cell)
        if name == AMAZON_PRODUCT:
            if keep_items:
                return mask_text(cell, phrases, stand_ins, counts)
            key = " ".join(cell.split()).casefold()
            if key not in maps.items:
                maps.items[key] = f"ITEM {len(maps.items) + 1}"
            counts["items renamed"] += 1
            return maps.items[key]
        if DATE_HEADER.search(name):
            return scrub_data_cell(cell, "date", phrases, step, stand_ins, counts)
        if re.search(r"\b(quantity|qty|status)\b", name):
            return cell
        if not AMAZON_MONEY.search(name):
            return mask_text(cell, phrases, stand_ins, counts) if name in AMAZON_PLAIN else "x"
        return scrub_data_cell(cell, "round", phrases, step, stand_ins, counts)

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n" if "\r\n" in text else "\n")
    writer.writerow(scrub_header([header[i] for i in keep], phrases, stand_ins, counts))
    for row in rows[1:]:
        counts["data rows"] += 1
        writer.writerow([scrub_cell(i, row[i]) if i < len(row) else "" for i in keep])
    if counts["data rows"] == 0:
        raise ValueError("found a header but no data rows")
    return out.getvalue(), counts


def scrub_text(
    text: str, redact: list[str], step: int, stand_ins: dict[str, str],
    keep_items: bool = False, maps: AmazonMaps | None = None,
) -> tuple[str, Counter[str]]:
    """Scrub one export's text. Returns the scrubbed text and counts of what changed."""
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if is_amazon_text(text):
        return scrub_amazon_text(text, redact, step, stand_ins, keep_items, maps)
    found = find_header(rows)
    if found is None:
        raise ValueError("no header row found (looked for a row naming a date column and an amount column, "
                         "or an account column and a Current Value column)")
    header_index, layout = found
    header = rows[header_index]
    if layout == "positions":  # every number is a holding's value, price or size: all of them go
        roles = [column_role(name) if column_role(name) in ("account number", "person") else
                 "label" if POSITIONS_LABEL.search(normalize_header(name)) else "zero" for name in header]
        date_column, beyond = None, "zero"
    else:
        roles = [column_role(name) for name in header]
        date_column = next(i for i, name in enumerate(header) if DATE_HEADER.search(normalize_header(name)))  # the first
        beyond = "text"  # the role of a cell past the header's last column
    phrases = sorted({phrase.strip() for phrase in redact if phrase.strip()}, key=len, reverse=True)
    counts: Counter[str] = Counter()

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n" if "\r\n" in text else "\n")
    for index, row in enumerate(rows):
        if index == header_index:
            writer.writerow(scrub_header(row, phrases, stand_ins, counts))
        elif index > header_index and is_data_row(row, header, date_column):
            counts["data rows"] += 1
            writer.writerow([
                scrub_data_cell(cell, roles[i] if i < len(roles) else beyond, phrases, step, stand_ins, counts)
                for i, cell in enumerate(row)
            ])
        else:
            people = {i for i, role in enumerate(roles) if role == "person"} if index > header_index and len(row) > 1 else set()
            writer.writerow([
                scrub_data_cell(cell, "person", phrases, step, stand_ins, counts) if i in people
                else scrub_loose_cell(cell, phrases, stand_ins, counts) for i, cell in enumerate(row)
            ])
    if counts["data rows"] == 0:
        hint = " (are the dates in an unusual format?)" if layout == "activity" else ""
        raise ValueError(f"found a header but no data rows{hint}")
    return out.getvalue(), counts


def decode_bytes(raw: bytes) -> tuple[str, str]:
    """Decode a download's bytes and name the encoding to write it back in (a UTF-8 byte-order mark is kept)."""
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    for encoding in ("utf-8", "cp1252"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def exists_message(target: Path) -> str:
    """Stand-ins start again in every run, so files of two accounts can end up with one name."""
    return (f"{target.name} already exists in {target.parent}, perhaps from another account's file; "
            "pass --force to replace it, or scrub both files in one run")


def free_target(first: Path, taken: set[str]) -> Path:
    """`first`, or its name with a number when this run has used it, and the name noted in `taken`, in lowercase:
    some disks don't tell "A.csv" from "a.csv"."""
    target, number = first, 1
    while target.name.lower() in taken:
        number += 1
        target = first.with_name(f"{first.name.removesuffix('.scrubbed.csv')}-{number}.scrubbed.csv")
    taken.add(target.name.lower())
    return target


def scrub_file(
    source: Path, out_dir: Path, redact: list[str], step: int, stand_ins: dict[str, str], force: bool = False,
    keep_items: bool = False, maps: AmazonMaps | None = None, taken: set[str] | None = None,
) -> tuple[Path, Counter[str]]:
    """Scrub `source` into out_dir, under its scrubbed_name, numbered when `taken` has it. Never overwrites the input."""
    target = free_target(out_dir / scrubbed_name(source.stem, redact, stand_ins), taken if taken is not None else set())
    if target.resolve() == source.resolve():
        raise ValueError("the output would overwrite the input")
    if target.exists() and not force:
        raise ValueError(exists_message(target))
    text, encoding = decode_bytes(source.read_bytes())
    try:
        scrubbed, counts = scrub_text(text, redact, step, stand_ins, keep_items, maps)
    except ValueError:
        if AMAZON_FILE.match(source.name) and not is_amazon_text(text):
            raise ValueError("looks like an Amazon order history but has no Order ID and Product Name columns") from None
        raise
    out_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(scrubbed, encoding=encoding, newline="")
    return target, counts


def is_amazon_text(text: str) -> bool:
    """True when the text's first non-blank row is an Amazon order-history header."""
    rows = csv.reader(io.StringIO(text, newline=""))
    first = next((row for row in rows if any(cell.strip() for cell in row)), None)
    return first is not None and is_amazon_header(first)


def scrub_zip(
    source: Path, out_dir: Path, redact: list[str], step: int, stand_ins: dict[str, str], force: bool = False,
    keep_items: bool = False, maps: AmazonMaps | None = None, taken: set[str] | None = None,
) -> list[tuple[Path, Counter[str]]]:
    """Scrub every order-history member of an Amazon .zip, read in memory (nothing is
    extracted), into out_dir, each under its scrubbed_name, numbered when two have the same. Other
    members are ignored. Nothing is written unless every one of them can be scrubbed."""
    maps = maps if maps is not None else AmazonMaps()
    results: list[tuple[Path, Counter[str]]] = []
    try:
        archive = zipfile.ZipFile(source)
    except zipfile.BadZipFile:
        raise ValueError("not a readable zip file") from None
    with archive:
        members = [info for info in archive.infolist()
                   if not info.is_dir() and AMAZON_FILE.match(Path(info.filename.replace("\\", "/")).name)]
        if not members:
            raise ValueError("no Order History.csv or Retail.OrderHistory*.csv member found in the zip")
        targets: list[tuple[bytes, Path]] = []
        taken = taken if taken is not None else set()
        for info in members:
            name = Path(info.filename.replace("\\", "/")).name
            target = free_target(out_dir / scrubbed_name(Path(name).stem, redact, stand_ins), taken)
            if target.exists() and not force:
                raise ValueError(exists_message(target))
            if info.file_size > MAX_ZIP_MEMBER:
                raise ValueError("an order-history member is too large to read")
            try:
                targets.append((archive.read(info), target))
            except (RuntimeError, EOFError, zlib.error, zipfile.BadZipFile) as error:
                locked = info.flag_bits & 0x1
                raise ValueError("the zip has a password: unpack it, then scrub the CSV files in it" if locked
                                 else f"can't read a file in the zip ({type(error).__name__})") from None
        outputs = []
        for raw, target in targets:
            text, encoding = decode_bytes(raw)
            outputs.append((target, encoding, *scrub_amazon_text(text, redact, step, stand_ins, keep_items, maps)))
    out_dir.mkdir(parents=True, exist_ok=True)
    for target, encoding, scrubbed, counts in outputs:  # written only now that every member is scrubbed
        target.write_text(scrubbed, encoding=encoding, newline="")
        results.append((target, counts))
    return results


def main(argv: list[str] | None = None) -> int:
    """Scrub each file named on the command line; return 1 if any was refused."""
    parser = argparse.ArgumentParser(description="Scrub real bank exports into samples that are safe to share.")
    parser.add_argument("files", nargs="+", type=Path, help="CSV exports straight from the bank")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output folder (default: samples/ in this repo)")
    parser.add_argument(
        "--redact", action="append", default=[], metavar="TEXT",
        help="text to replace with REDACTED wherever it appears, such as your name; repeatable",
    )
    parser.add_argument("--step", type=int, default=1, help="round amounts to this many dollars (default: 1)")
    parser.add_argument("--keep-items", action="store_true",
                        help="keep Amazon product names instead of replacing them with ITEM <n>")
    parser.add_argument("--force", action="store_true", help="replace outputs that already exist")
    args = parser.parse_args(argv)
    if args.step < 1:
        parser.error("--step must be at least 1")

    stand_ins: dict[str, str] = {}
    maps = AmazonMaps()
    taken: set[str] = set()
    failed = False
    for source in args.files:
        try:
            if source.suffix.lower() == ".zip":
                results = scrub_zip(source, args.out, args.redact, args.step, stand_ins, args.force,
                                    args.keep_items, maps, taken)
            else:
                results = [scrub_file(source, args.out, args.redact, args.step, stand_ins, args.force,
                                      args.keep_items, maps, taken)]
        except (OSError, ValueError, csv.Error) as error:
            print(f"{source.name}: not scrubbed: {error}", file=sys.stderr)
            failed = True
            continue
        for target, counts in results:
            order = AMAZON_REPORT_ORDER if "items renamed" in counts or "columns dropped" in counts else REPORT_ORDER
            summary = ", ".join(f"{counts[key]} {key}" for key in order)
            print(f"{source.name} -> {target}: {summary}")
    if not failed:
        print("Read each output before sharing it: names, account numbers and balances should be gone.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
