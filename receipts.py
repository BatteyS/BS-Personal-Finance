"""Receipts: what a card or bank row was for, from an order history or a typed receipt.

Pure functions, no Streamlit and no database writes (some read files). A receipt never adds money:
it only splits a row already in `transactions` into its items. See docs/spec.md, 7c.

Everything money-like here is integer cents (Decimal only to read a cell), never a float sum.

    items   -> charge_groups -> dedupe_groups -> match_groups (against candidate_rows) -> group_lines

An *item* is a dict (see read_amazon). A *charge group* is the unit one charge on a card pays: for
Amazon the items of one order that shipped together, for a taught layout the order.

Product names are private. No message raised here, and nothing returned for display, holds one.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import zipfile
import zlib
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import config
import formats
from categorize import RulesError, merchant_key, read_rules, read_text, rule_matches
from formats import FormatsError, header_key
from load import THOUSANDS, LoadError, csv_rows, normalize, parse_date

RECEIPT_WINDOW_DAYS = config.RECEIPT_WINDOW_DAYS
AMAZON_SOURCE = "amazon"
AMAZON_HINTS = config.AMAZON_HINTS
MAX_MEMBER_BYTES = 200 * 1024 * 1024
ITEM_RULES_EXAMPLE = config.ITEM_RULES_EXAMPLE
TIMES = "×"  # the multiplication sign on a quantity memo: "x3"

# Pass 2 leaves these alone; a receipt never matches a row it took.
NOT_CANDIDATE_CATEGORIES = {"transfer", "retirement", "employer_match", "investment", "income"}
CANDIDATE_KINDS = {"credit", "cash"}
MAX_DIGITS = 12  # a cell with a bigger exponent than this is not an amount or a quantity

# Amazon's order history: key -> (the header's names, required). The first name is what the file of
# December 2026 says (a scrubbed sample confirms it); a second one is what files before it said.
# Correct the names HERE and nowhere else. Matching ignores case, spacing and a "($)" suffix.
AMAZON_COLUMNS: dict[str, tuple[tuple[str, ...], bool]] = {
    "order_id": (("Order ID",), True),
    "order_date": (("Order Date",), True),
    "ship_date": (("Ship Date",), False),
    "name": (("Product Name",), True),
    "quantity": (("Original Quantity", "Quantity"), True),
    "unit_price": (("Unit Price",), True),
    "total_owed": (("Total Amount", "Total Owed"), True),
    "payment": (("Payment Method Type", "Payment Instrument Type"), False),  # scrubbed: CARD, BANK or OTHER
    "status": (("Order Status",), False),
    "tracking": (("Carrier Name & Tracking Number",), False),  # gone since December 2026, and when scrubbed
}
AMAZON_FILE = re.compile(r"^(?:retail\.orderhistory\..*|order history)\.csv$", re.IGNORECASE)


class ReceiptError(Exception):
    """A receipt file can't be used. The message names columns or rows, never a product."""


# ---------------------------------------------------------------- reading cells

def to_cents(text: str | None, where: str, what: str) -> int | None:
    """A cell like "12.34", "$1,234.5" or "(3.00)" as integer cents; None when empty or "Not Available".
    Raises ReceiptError (naming where, never the cell) for anything else."""
    cleaned = (text or "").replace("$", "").strip()
    if not cleaned or cleaned.lower() in {"not available", "not applicable", "n/a", "--"}:
        return None
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    if negative:
        cleaned = cleaned[1:-1].strip()
    if "," in cleaned and not THOUSANDS.fullmatch(cleaned):  # "12,50" is no 1250
        raise ReceiptError(f"{where}: {what} isn't an amount")
    try:
        value = Decimal(cleaned.replace(",", ""))
        if not value.is_finite() or value.adjusted() > MAX_DIGITS:
            raise ReceiptError(f"{where}: {what} isn't an amount")
        cents = int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except (InvalidOperation, OverflowError, ValueError):
        raise ReceiptError(f"{where}: {what} isn't an amount") from None
    return -cents if negative else cents


def to_date(text: str | None) -> str | None:
    """An ISO date from "2026-10-03", "2026-10-03T12:00:00Z" or "10/3/2026"; None when it isn't one."""
    text = (text or "").strip()
    return parse_date(text) or parse_date(text[:10]) if text else None


def days_here(text: str | None) -> tuple[str, ...]:
    """The days a date cell may mean on a card's statement: its own, and the day before for a moment in
    UTC ("2026-12-05T03:55:15.866Z") that was still the evening before somewhere in the mainland US."""
    text = (text or "").strip()
    day = to_date(text)
    if not day:
        return ()
    if not re.match(r"\d{4}-\d{2}-\d{2}T0[0-7]:.*Z$", text):
        return (day,)
    return ((date.fromisoformat(day) - timedelta(days=1)).isoformat(), day)


def to_quantity(text: str | None, where: str, least: int = 1) -> int:
    """A quantity cell as a whole number, 1 when empty. Raises ReceiptError for one below `least`."""
    text = (text or "").strip()
    if not text:
        return 1
    try:
        value = Decimal(text)
        if not value.is_finite() or value.adjusted() > MAX_DIGITS:
            raise ReceiptError(f"{where}: the quantity isn't a whole number of one or more")
        if value != value.to_integral_value() or value < least:
            raise ReceiptError(f"{where}: the quantity isn't a whole number of {'one' if least else 'zero'} or more")
        return int(value)
    except (InvalidOperation, OverflowError, ValueError):
        raise ReceiptError(f"{where}: the quantity isn't a number") from None


def format_cents(cents: int) -> str:
    """Integer cents as "12.34", for files."""
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def track_key(tracking: str | None) -> str:
    """A tracking number as a short hash: shipments are told apart by it, the number is never kept."""
    text = (tracking or "").strip().upper()
    if not text or text in {"NOT AVAILABLE", "NOT APPLICABLE"}:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


# Longest first: "Gift Certificate/Card" is a gift card, and its "/CARD" must not read as a card.
_PHRASES = ("GIFT CERTIFICATE/CARD", "GIFT CERTIFICATE / CARD", "GIFT CARD/CERTIFICATE", "GIFT CARD / CERTIFICATE",
            "GIFT CARD", "GIFT CERTIFICATE", "GIFT", "POINTS", "REWARDS", "PROMO", "CREDIT BALANCE")
_CARD_WORDS = ("VISA", "MASTERCARD", "AMEX", "AMERICAN EXPRESS", "DISCOVER", "CARD", "CREDIT", "DEBIT")
_BANK_WORDS = ("BANK", "CHECKING", "SAVINGS", "ACH", "ECHECK")


def payment_class(text: str | None) -> str:
    """"card", "bank" or "other" for what an order was paid with. Gift cards, points and rewards are
    "other" (paid another way), as is a scrubbed OTHER. Anything not known, an empty cell too, is "card":
    worth a try, and an order that finds no charge is listed, where "other" would hide it."""
    upper = normalize(text or "")
    rest = upper
    for phrase in _PHRASES:
        rest = rest.replace(phrase, " ")
    if any(word in rest for word in _BANK_WORDS):
        return "bank"
    if any(word in rest for word in _CARD_WORDS):
        return "card"
    return "other" if rest != upper or upper == "OTHER" else "card"


# ---------------------------------------------------------------- Amazon

def amazon_positions(names: list[str]) -> tuple[dict[str, int], list[str]]:
    """Where each AMAZON_COLUMNS key sits in a header row, and the required columns it lacks (as
    Amazon names them)."""
    keys = [header_key(name) for name in names]
    found, missing = {}, []
    for key, (headers, required) in AMAZON_COLUMNS.items():
        spots = [keys.index(header_key(header)) for header in headers if header_key(header) in keys]
        if spots:
            found[key] = spots[0]
        elif required:
            missing.append(" or ".join(headers))
    return found, missing


def amazon_intent(names: list[str]) -> bool:
    """Whether a header row looks like an Amazon order history (an Order ID and a Product Name), even
    if it lacks a required column: such a file is held with the columns named, not quoted."""
    keys = {header_key(name) for name in names}
    return all(header_key(AMAZON_COLUMNS[key][0][0]) in keys for key in ("order_id", "name"))


def is_amazon_header(names: list[str]) -> bool:
    """Whether a header row has every required Amazon order-history column."""
    return not amazon_positions(names)[1]


def amazon_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The order-history members of a zip (AMAZON_FILE), in name order; every other member is ignored."""
    members = [info for info in archive.infolist()
               if not info.is_dir() and AMAZON_FILE.match(PurePosixPath(info.filename.replace("\\", "/")).name)]
    return sorted(members, key=lambda info: info.filename.lower())


def decode(raw: bytes) -> str:
    """A file's text: UTF-8 (a byte-order mark dropped), else Windows-1252."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def read_amazon(path: Path) -> list[dict]:
    """The items in an Amazon order-history .zip (every order history inside, read in memory, nothing
    extracted) or in a bare CSV. An item, from any source, is a dict of source,
    order_id, order_date, ship_date, tracking (hashed), name, quantity, subtotal, total_owed, pay (card,
    bank or other), status, tax, shipping and total, its amounts in cents; an Amazon one also has
    ref_dates (days_here of its ship date, else its order date). Raises ReceiptError, naming
    the missing columns or the row, when a file can't be used."""
    path = Path(path)
    if zipfile.is_zipfile(path):
        items = []
        with zipfile.ZipFile(path) as archive:
            members = amazon_members(archive)
            if not members:
                raise ReceiptError(f"{path.name} has no Order History.csv or Retail.OrderHistory.*.csv inside")
            for info in members:
                if info.file_size > MAX_MEMBER_BYTES:
                    raise ReceiptError(f"{path.name}: a file inside is too large to read")
                try:
                    data = archive.read(info)
                except (zlib.error, RuntimeError, EOFError, NotImplementedError, ValueError, zipfile.BadZipFile) as error:
                    raise ReceiptError(f"{path.name}: a file inside can't be read ({type(error).__name__})") from None
                items += parse_amazon(decode(data), path.name)
        return items
    return parse_amazon(decode(path.read_bytes()), path.name)


def rows_of(text: str, label: str) -> list[list[str]]:
    """A receipt file's rows, refused as load.csv_rows refuses a bank's: one cut off inside a quote too."""
    try:
        return csv_rows(text)
    except LoadError as error:
        raise ReceiptError(f"{label}: {error}") from None


def parse_amazon(text: str, label: str) -> list[dict]:
    rows = rows_of(text, label)
    if not any(rows):
        raise ReceiptError(f"{label}: the file is empty")
    found, missing = amazon_positions(rows[0])
    if missing:
        raise ReceiptError(f"{label}: missing the column{'s' if len(missing) > 1 else ''} {', '.join(missing)}")

    def cell(row: list[str], key: str) -> str:
        position = found.get(key)
        return row[position] if position is not None and position < len(row) else ""

    items = []
    for number, row in enumerate(rows[1:], start=2):
        if not any(value.strip() for value in row):
            continue
        where = f"{label}, row {number}"
        order_id, order_date = cell(row, "order_id").strip(), to_date(cell(row, "order_date"))
        if not order_id or not order_date:
            raise ReceiptError(f"{where}: no order id or order date")
        shipped, status = cell(row, "ship_date").strip(), cell(row, "status").strip()
        if cancelled(status):  # kept, so that it replaces the order of an earlier file; its figures don't count
            quantity = unit = owed = 0
        else:
            quantity = to_quantity(cell(row, "quantity"), where, least=0)  # 0: never sent
            unit = to_cents(cell(row, "unit_price"), where, "the unit price")
            owed = to_cents(cell(row, "total_owed"), where, "the total owed")
            if quantity == 0:
                unit, owed = unit or 0, owed or 0
        if unit is None or owed is None:
            raise ReceiptError(f"{where}: the unit price or total owed is empty")
        items.append({
            "source": AMAZON_SOURCE, "order_id": order_id, "order_date": order_date,
            "ship_date": to_date(shipped),
            # Without a tracking column, the moment it was sent tells one shipment of a day from another.
            "tracking": track_key(cell(row, "tracking") if "tracking" in found else shipped[10:] and shipped),
            "name": cell(row, "name").strip(), "quantity": quantity,
            "subtotal": unit * quantity, "total_owed": owed, "pay": payment_class(cell(row, "payment")),
            "status": status, "tax": None, "shipping": None, "total": None,
            "ref_dates": days_here(shipped) or days_here(cell(row, "order_date"))})
    return items


def cancelled(status: str | None) -> bool:
    """Whether an Order Status says the order was cancelled."""
    return "cancel" in (status or "").lower()


# ---------------------------------------------------------------- taught layouts

def check_receipt_layout(entry: dict, where: str) -> dict:
    """One [[receipt]] layout from formats.toml, checked, with its header names lowercased:

        [[receipt]]
        name = "Example store orders"
        headers = ["order number", "order date", "item", "qty", "price", "tax", "shipping", "order total"]
        hint = "EXAMPLE STORE"        # what the charge's description contains
        order_id = "order number"
        date = "order date"
        item = "item"
        amount = "price"             # the line's amount...
        spending_is = "positive"     # ...shown positive (or "negative") when it is spent
        quantity = "qty"             # optional, as are tax, shipping and total (the order's, taken from
        tax = "tax"                  # the first row of the order that fills them in)
        shipping = "shipping"
        total = "order total"

    Raises formats.FormatsError naming the problem."""
    for key in ("name", "hint", "spending_is", "order_id", "date", "item", "amount",
                "quantity", "tax", "shipping", "total"):
        if not isinstance(entry.get(key) or "", str):
            raise FormatsError(f"{where}: {key} must be text in quotes")
    if not config.is_text_list(entry.get("headers", [])):
        raise FormatsError(f"{where}: headers must be a list of names in quotes")
    name = entry.get("name")
    headers = [header_key(cell) for cell in entry.get("headers", [])]
    if not name or not headers:
        raise FormatsError(f"{where}: a receipt layout needs a name and its headers")
    label = f"{where} ({name})"
    for required in ("order_id", "date", "item", "amount"):
        if not entry.get(required):
            raise FormatsError(f"{label}: name the {required.replace('_', ' ')} column")
    named = {key: entry.get(key) for key in ("order_id", "date", "item", "amount", "quantity", "tax", "shipping", "total")}
    missing = [value for value in named.values() if value and header_key(value) not in headers]
    if missing:
        raise FormatsError(f"{label}: {', '.join(missing)} isn't one of its headers")
    hint = normalize(str(entry.get("hint") or ""))
    if not hint:
        raise FormatsError(f"{label}: give a hint, the text a charge's description contains (the store's name)")
    if entry.get("spending_is") not in formats.SPENDING:
        raise FormatsError(f"{label}: spending_is must be negative or positive")
    layout = {"name": name, "headers": headers, "hint": hint, "spending_is": entry["spending_is"]}
    for key, value in named.items():
        layout[key] = header_key(value) if value else None
    return layout


def read_receipt_layouts(path: Path | None = None) -> list[dict]:
    """The [[receipt]] layouts in formats.toml, checked; empty when there is no file or none. Raises
    FormatsError naming the first problem."""
    path = path or config.FORMATS_PATH
    if not path.exists():
        return []
    raw = config.load_toml(path, FormatsError)
    return [check_receipt_layout(entry, f"{path.name}, receipt layout {number}")
            for number, entry in enumerate(config.table_list(raw, "receipt", path.name, FormatsError), start=1)]


def read_layout_receipts(rows: list[list[str]], header_index: int, layout: dict) -> list[dict]:
    """The items under a taught layout's header row (rows[header_index]). Order-level tax, shipping and
    total are the first value the order's rows give, repeated on each of its items. Raises
    ReceiptError naming the row when a date or amount can't be read."""
    names = [header_key(cell) for cell in rows[header_index]]

    def position(key: str) -> int | None:
        column = layout.get(key)
        return names.index(column) if column and column in names else None

    spots = {key: position(key) for key in ("order_id", "date", "item", "amount", "quantity", "tax", "shipping", "total")}
    if any(spots[key] is None for key in ("order_id", "date", "item", "amount")):
        raise ReceiptError(f"{layout['name']}: the file's header row doesn't hold the layout's columns")
    flip = -1 if layout["spending_is"] == "negative" else 1
    items: list[dict] = []
    order_level: dict[str, dict] = {}
    for number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        def cell(key: str) -> str:
            spot = spots[key]
            return row[spot] if spot is not None and spot < len(row) else ""

        if not any(value.strip() for value in row):
            continue
        where = f"{layout['name']}, row {number}"
        order_id, order_date = cell("order_id").strip(), to_date(cell("date"))
        amount = to_cents(cell("amount"), where, "the amount")
        if not order_id or not order_date:
            if amount is None:
                continue  # a note or a footer
            raise ReceiptError(f"{where}: no order id or date")
        level = order_level.setdefault(order_id, {"tax": None, "shipping": None, "total": None})
        for key in level:
            if level[key] is None:
                value = to_cents(cell(key), where, f"the {key}")
                level[key] = None if value is None else value * flip
        if amount is None:
            continue  # the order's own row, with its total alone, or a note: it holds no item
        amount *= flip
        quantity = to_quantity(cell("quantity"), where)
        items.append({
            "source": layout["name"], "order_id": order_id, "order_date": order_date, "ship_date": None,
            "tracking": "", "name": cell("item").strip(), "quantity": quantity,
            "subtotal": amount, "total_owed": None,
            "pay": "card", "status": "", "tax": None, "shipping": None, "total": None})
    for item in items:
        item.update(order_level[item["order_id"]])
    return items


# ---------------------------------------------------------------- receipt files in the exports folder

HEAD_BYTES = 64 * 1024
HEAD_ROWS = 30


UPLOAD_NAME = re.compile(r"^(\d{8}-\d{6})_(?:(\d+)_)?")


def upload_order(path: Path) -> tuple[str, int, str]:
    """Where a kept export sorts among the others, oldest first: the timestamp its name starts with
    (actions.save_upload), then which copy saved in the same second (a "_2_" after the stamp sorts
    after a name without one), then the name. A file with no stamp sorts first."""
    found = UPLOAD_NAME.match(path.name)
    return (found.group(1), int(found.group(2) or 1), path.name) if found else ("", 0, path.name)


def csv_head(path: Path) -> list[list[str]]:
    """The first rows of a CSV file (read from its first 64 KB), or none when it can't be read as CSV."""
    try:
        with path.open("rb") as file:
            raw = file.read(HEAD_BYTES)
        if len(raw) == HEAD_BYTES:  # end on a whole line: half a letter would read as another encoding
            raw = raw[:raw.rfind(b"\n") + 1] or raw
        return list(csv.reader(io.StringIO(decode(raw), newline="")))[:HEAD_ROWS]
    except (OSError, csv.Error):
        return []


def file_kind(path: Path, layouts: list[dict] | None = None) -> tuple[str, dict | None] | None:
    """What a kept export is as a receipt file: ("amazon", None), (a taught layout's name, the layout),
    or None when it is no receipt file (a bank export, an OFX file, a damaged zip or one with no order
    history). A CSV with Amazon's columns, or a header exactly a [[receipt]] layout's, is one; a file that names
    some of Amazon's columns but lacks a required one is not (the import said why)."""
    suffix = path.suffix.lower()
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                return (AMAZON_SOURCE, None) if amazon_members(archive) else None
        except (zipfile.BadZipFile, OSError, NotImplementedError, ValueError):
            return None
    if suffix != ".csv":
        return None
    rows = csv_head(path)
    if rows and is_amazon_header(rows[0]):
        return AMAZON_SOURCE, None
    for row in rows:
        layout = formats.match_layout(row, layouts or [])
        if layout:
            return layout["name"], layout
    return None


def receipt_files(folder: Path | None = None, layouts: list[dict] | None = None) -> list[tuple[Path, str, dict | None]]:
    """The receipt files kept in the exports folder (config.EXPORTS_DIR), oldest first by name (an
    upload's name starts with its timestamp), as (path, source, layout). Reads only the head of each CSV."""
    folder = folder or config.EXPORTS_DIR
    try:
        names = sorted((path for path in folder.iterdir() if path.is_file()), key=upload_order)
    except OSError:
        return []
    found = []
    for path in names:
        kind = file_kind(path, layouts)
        if kind:
            found.append((path, *kind))
    return found


def read_receipt_file(path: Path, layout: dict | None = None) -> list[dict]:
    """The items in one receipt file: an Amazon zip or CSV (layout None), or a CSV in a taught layout.
    Raises ReceiptError (no product names in it) when the file can't be used."""
    if layout is None:
        return read_amazon(path)
    rows = rows_of(decode(path.read_bytes()), path.name)
    for index, row in enumerate(rows):
        if formats.match_layout(row, [layout]):
            return read_layout_receipts(rows, index, layout)
    raise ReceiptError(f"{path.name}: its header row no longer matches {layout['name']}")


# ---------------------------------------------------------------- charge groups

def charge_groups(items: list[dict], source: str) -> list[dict]:
    """The charge groups of one file's items. Amazon: one per (order, ship date, tracking); anything
    else: one per order. Cancelled orders and items never sent (quantity 0, nothing owed) are skipped.
    A group is a dict: key, source, order_id, order_date, ship_date, ref_dates (the dates a charge is
    expected after), total and subtotal (cents), paid_other_way, items."""
    grouped: dict[tuple, list[dict]] = {}
    for item in items:
        if cancelled(item.get("status")) or (item["quantity"] == 0 and not item["total_owed"]):
            continue
        if source == AMAZON_SOURCE:
            ident = (item["order_id"], item.get("ship_date") or "", item.get("tracking") or "")
        else:
            ident = (item["order_id"],)
        grouped.setdefault(ident, []).append(item)
    groups = []
    for ident, members in grouped.items():
        first = members[0]
        subtotal = sum(item["subtotal"] for item in members)
        if source == AMAZON_SOURCE:
            total = sum(item["total_owed"] for item in members)
            key = f"{source}:" + ":".join(ident)
        else:
            totals = [item["total"] for item in members if item.get("total") is not None]
            tax = next((item["tax"] for item in members if item.get("tax") is not None), 0)
            shipping = next((item["shipping"] for item in members if item.get("shipping") is not None), 0)
            total = totals[0] if totals else subtotal + tax + shipping
            key = f"{source}:{first['order_id']}"
        ship = first.get("ship_date") or None
        groups.append({
            "key": key, "source": source, "order_id": first["order_id"], "order_date": first["order_date"],
            "ship_date": ship, "ref_dates": first.get("ref_dates") or (first["order_date"],),
            "total": total, "subtotal": subtotal,
            "paid_other_way": total <= 0 or all(item["pay"] == "other" for item in members), "items": members})
    return groups


def dedupe_groups(groups_by_file: list[list[dict]], orders_by_file: list[set[tuple[str, str]]] | None = None) -> list[dict]:
    """The groups of every kept file, one order seen in several files taken from the latest file that
    has it (files in the order given, oldest first). The later file wins a whole order, so a shipment
    that changed its ship date between exports isn't counted twice. `orders_by_file` is each file's
    (source, order id) pairs, cancelled ones included: an order the later file cancels has no group
    there, and those of earlier files are dropped."""
    latest: dict[tuple[str, str], list[dict]] = {}
    for index, groups in enumerate(groups_by_file):
        for order in orders_by_file[index] if orders_by_file else ():
            latest.pop(order, None)
        mine: dict[tuple[str, str], list[dict]] = {}
        for group in groups:
            mine.setdefault((group["source"], group["order_id"]), []).append(group)
        latest.update(mine)
    return [group for groups in latest.values() for group in groups]


def whole_orders(groups: list[dict]) -> list[dict]:
    """The groups merged into one per order (key "<source>:<order id>"), their items, totals and
    expected dates combined. A merged order is paid another way only when every part was."""
    orders: dict[tuple[str, str], list[dict]] = {}
    for group in groups:
        orders.setdefault((group["source"], group["order_id"]), []).append(group)
    merged = []
    for (source, order_id), parts in orders.items():
        refs = tuple(sorted({ref for part in parts for ref in part["ref_dates"]}))
        ships = [part["ship_date"] for part in parts if part["ship_date"]]
        merged.append({
            "key": f"{source}:{order_id}", "source": source, "order_id": order_id,
            "order_date": min(part["order_date"] for part in parts), "ship_date": max(ships) if ships else None,
            "ref_dates": refs, "total": sum(part["total"] for part in parts),
            "subtotal": sum(part["subtotal"] for part in parts),
            "paid_other_way": all(part["paid_other_way"] for part in parts),
            "items": [item for part in parts for item in part["items"]],
            "parts": [part["key"] for part in parts]})
    return merged


# ---------------------------------------------------------------- matching

def candidate_rows(rows: list[dict], hints: tuple[str, ...] | list[str]) -> list[dict]:
    """The rows a receipt may match, as {"id", "date", "cents"}: negative amounts on a card, checking
    or savings account (kind credit or cash; a row's "kind", else its account's) whose normalized
    description contains a hint, and that pass 2 left alone. Never an income row, built in or one of
    your own: a receipt's items are spending, so it would move the row out of Income. Rows carry id,
    date, amount (dollars, signed), description, category, and kind or account."""
    wanted = [normalize(hint) for hint in hints if normalize(hint)]
    found = []
    for row in rows:
        kind = row.get("kind") or config.ACCOUNTS.get(row.get("account") or "", {}).get("kind")
        category = row.get("category") or ""
        if kind not in CANDIDATE_KINDS or category in NOT_CANDIDATE_CATEGORIES or category in config.INCOME_CATEGORIES:
            continue
        amount = row.get("amount")
        if amount is None or amount >= 0:
            continue
        description = normalize(row.get("description") or "")
        if not any(hint in description for hint in wanted):
            continue
        cents = int((Decimal(str(amount)).copy_abs() * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        found.append({"id": row["id"], "date": row["date"], "cents": cents})
    return found


class Matches(NamedTuple):
    matched: dict[str, object]       # group key -> row id (a key may be a whole order's, see `groups`)
    paid_other_way: list[str]        # keys of groups with nothing to match
    unmatched: list[str]             # keys of groups that should have matched and didn't
    groups: dict[str, dict]          # the group behind every key above, whole orders included


def _gap(reference: date, charged: date) -> int:
    return (charged - reference).days


def _best(group: dict, candidates: list[dict], used: set, window_days: int) -> dict | None:
    best, best_rank = None, None
    for candidate in candidates:
        if candidate["id"] in used or candidate["cents"] != group["total"]:
            continue
        charged = date.fromisoformat(candidate["date"])
        gaps = [gap for ref in group["ref_dates"] if 0 <= (gap := _gap(date.fromisoformat(ref), charged)) <= window_days]
        if not gaps:
            continue
        rank = (min(gaps), candidate["date"], str(candidate["id"]))
        if best_rank is None or rank < best_rank:
            best, best_rank = candidate, rank
    return best


def _in_order(groups: list[dict]) -> list[dict]:
    return sorted(groups, key=lambda group: (min(group["ref_dates"]), group["order_id"], group["key"]))


def match_groups(groups: list[dict], candidates: list[dict], window_days: int = RECEIPT_WINDOW_DAYS) -> Matches:
    """Groups matched one-to-one to candidate rows, deterministically: groups in date order (ties by
    order id), each given the unused candidate of the same cents dated 0..window_days after its ship
    (else order) date with the smallest gap (ties: earlier date, then id). Groups left over are
    retried as whole orders (whole_orders of an order's unmatched groups) against one charge. Groups
    paid another way are never matched and aren't a problem."""
    used: set = set()
    matched: dict[str, object] = {}
    other = [group["key"] for group in _in_order(groups) if group["paid_other_way"]]
    pool = [group for group in groups if not group["paid_other_way"]]
    known = {group["key"]: group for group in groups}
    left = []
    for group in _in_order(pool):
        found = _best(group, candidates, used, window_days)
        if found:
            used.add(found["id"])
            matched[group["key"]] = found["id"]
        else:
            left.append(group)
    unmatched = []
    retried: dict[str, int] = {}
    for group in left:
        retried[group["order_id"]] = retried.get(group["order_id"], 0) + 1
    singles = [group for group in left if retried[group["order_id"]] < 2]
    unmatched += [group["key"] for group in singles]
    for order in _in_order(whole_orders([group for group in left if retried[group["order_id"]] >= 2])):
        found = _best(order, candidates, used, window_days)
        if found:
            used.add(found["id"])
            matched[order["key"]] = found["id"]
            known[order["key"]] = order
        else:
            unmatched += order["parts"]
    return Matches(matched, other, sorted(unmatched, key=lambda key: (known[key]["order_date"], key)), known)


# ---------------------------------------------------------------- spreading

def _divide(numerator: int, denominator: int) -> int:
    """numerator / denominator rounded half away from zero, in integers."""
    quotient, remainder = divmod(abs(numerator), denominator)
    if remainder * 2 >= denominator:
        quotient += 1
    return quotient if numerator >= 0 else -quotient


def spread(subtotals: list[int], total: int) -> list[int]:
    """Each item's cents when the charge `total` is spread over items priced `subtotals`: its own
    subtotal plus its share (by subtotal) of the difference (tax and shipping, less discounts, which may
    be negative), rounded to cents, the largest item taking the rounding remainder, so the result sums
    to `total` exactly. A negative subtotal (a coupon or a return) stays as it is: the positive ones
    share the difference. When the subtotals don't sum to more than zero (all free, or returns of as
    much as was bought) the total is spread evenly, the first item taking the remainder. Raises
    ValueError for no items with money to place."""
    count = len(subtotals)
    if not count:
        if total:
            raise ValueError("nothing to spread the total over")
        return []
    base = sum(subtotals)
    if base <= 0:
        each, extra = divmod(total, count)
        return [each + (extra if index == 0 else 0) for index in range(count)]
    difference = total - base
    weights = [max(value, 0) for value in subtotals]
    adjustments = [_divide(difference * weight, sum(weights)) for weight in weights]
    largest = max(range(count), key=lambda index: (subtotals[index], -index))
    adjustments[largest] += difference - sum(adjustments)
    return [value + adjustment for value, adjustment in zip(subtotals, adjustments)]


def memo(quantity: int | None) -> str:
    """A line's memo: "x3" (with the multiplication sign) for a quantity above one, else empty."""
    return f"{TIMES}{quantity}" if quantity and quantity > 1 else ""


def group_lines(group: dict) -> list[dict]:
    """A matched group's lines, one per item, summing to the group's total (the charge) to the cent:
    {"name", "quantity", "cents", "memo", "item"}, in the items' order, cents positive as spent."""
    items = group["items"]
    cents = spread([item["subtotal"] for item in items], group["total"])
    return [{"name": item["name"], "quantity": item["quantity"], "cents": value, "memo": memo(item["quantity"]),
             "item": item} for item, value in zip(items, cents)]


# ---------------------------------------------------------------- typed receipts

TYPED_COLUMNS = ["id", "line", "kind", "name", "quantity", "amount", "category", "attachment"]
TYPED_KINDS = ("item", "tax", "shipping", "discount")


def safe_attachment_name(name: str) -> bool:
    """Whether an attachment is a plain file name (no folder, no dots-only name), safe to join to
    config.RECEIPTS_DIR."""
    name = (name or "").strip()
    return bool(name) and name not in {".", ".."} and "/" not in name and "\\" not in name and ":" not in name \
        and name == Path(name).name


def read_typed(path: Path | None = None) -> dict[str, list[dict]]:
    """receipts.csv's lines by row id, each list in line order; empty when there is no file. A line is
    {"line", "kind", "name", "quantity" (1 when it isn't a whole number), "raw_quantity" (as typed then,
    kept for a rewrite, else empty), "cents" (amount as typed, integer cents, None when it can't be read),
    "raw_amount" (as typed, kept for a rewrite), "category" (lowercased, may be empty),
    "attachment", "file_line"}. Raises ReceiptError when the file can't be read as one; a line that
    can't be used (unknown kind, no amount) is for the caller to report."""
    path = path or config.RECEIPTS_PATH
    if not path.exists():
        return {}
    receipts: dict[str, list[dict]] = {}
    with read_text(path, ReceiptError) as file:
        reader = csv.DictReader(file)
        if not set(TYPED_COLUMNS[:6]) <= set(reader.fieldnames or []):
            raise ReceiptError(f"{path.name}: the first line must name the columns {', '.join(TYPED_COLUMNS)}")
        for row in reader:
            number = reader.line_num  # the file's own, blank lines counted
            try:
                cents = to_cents(row["amount"], f"{path.name} line {number}", "the amount")
            except ReceiptError:
                cents = None
            try:
                line = int((row["line"] or "").strip())
            except ValueError:
                line = number
            raw_quantity = ""
            try:
                quantity = to_quantity(row["quantity"], path.name)
            except ReceiptError:
                quantity, raw_quantity = 1, (row["quantity"] or "").strip()
            receipts.setdefault((row["id"] or "").strip(), []).append({
                "line": line, "kind": (row["kind"] or "").strip().lower(), "name": (row["name"] or "").strip(),
                "quantity": quantity, "raw_quantity": raw_quantity, "cents": cents,
                "raw_amount": (row["amount"] or "").strip(),
                "category": " ".join((row.get("category") or "").split()).lower(),
                "attachment": (row.get("attachment") or "").strip(), "file_line": number})
    for lines in receipts.values():
        lines.sort(key=lambda entry: entry["line"])
    return receipts


def write_typed(receipts: dict[str, list[dict]], path: Path | None = None) -> None:
    """Rewrite the whole receipts.csv from {row id: lines}, lines as read_typed gives them (or built
    with "cents" and no "raw_amount"). An amount or quantity that can't be read stays as typed.
    Written to a temporary file, then moved over the old one. An empty dict removes the file."""
    path = path or config.RECEIPTS_PATH
    if not any(receipts.values()):
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(TYPED_COLUMNS)
        for row_id, lines in receipts.items():
            for number, line in enumerate(lines, start=1):
                cents = line.get("cents")
                amount = format_cents(cents) if cents is not None else line.get("raw_amount", "")
                quantity = line.get("raw_quantity") or line.get("quantity") or 1
                writer.writerow([row_id, number, line.get("kind", "item"), line.get("name", ""),
                                 quantity, amount, line.get("category", ""), line.get("attachment", "")])
    os.replace(temporary, path)


def set_typed(row_id: str, lines: list[dict], path: Path | None = None) -> None:
    """Save one row's typed receipt, replacing its old one and leaving every other row's alone. No
    lines removes it. The attachments of a removed receipt stay on disk, unlinked."""
    receipts = read_typed(path)
    if lines:
        receipts[row_id] = lines
    else:
        receipts.pop(row_id, None)
    write_typed(receipts, path)


def typed_lines(items: list[dict], tax: int = 0, shipping: int = 0, discount: int = 0) -> list[dict]:
    """The lines of a typed receipt: each item ({"name", "quantity", "cents" as typed, "category"
    optional}) with its share of tax and shipping added and of the discount (typed positive) taken
    off, by the share of its own cents, so they sum to items + tax + shipping - discount exactly.
    Returns {"name", "quantity", "cents", "memo", "category"}; cents are positive as spent."""
    total = sum(item["cents"] for item in items) + tax + shipping - discount
    cents = spread([item["cents"] for item in items], total)
    return [{"name": item["name"], "quantity": item.get("quantity") or 1, "cents": value,
             "memo": memo(item.get("quantity")), "category": item.get("category", "")}
            for item, value in zip(items, cents)]


def typed_receipt(lines: list[dict]) -> tuple[list[dict], int]:
    """A saved typed receipt (read_typed's lines for one row) as (spread lines, total cents), by
    typed_lines. Lines of kind tax, shipping and discount are summed; a line with no readable amount
    or an unknown kind raises ReceiptError (no names), and so does a receipt with no item."""
    items, extras = [], {"tax": 0, "shipping": 0, "discount": 0}
    for line in lines:
        if line["kind"] not in TYPED_KINDS or line["cents"] is None:
            raise ReceiptError(f"line {line['line']}: a kind of item, tax, shipping or discount and an amount are needed")
        if line["kind"] == "item":
            items.append(line)
        else:
            extras[line["kind"]] += line["cents"]
    if not items:
        raise ReceiptError("a receipt needs at least one item")
    spread_lines = typed_lines(items, extras["tax"], extras["shipping"], extras["discount"])
    return spread_lines, sum(line["cents"] for line in spread_lines)


# ---------------------------------------------------------------- item rules

def ensure_item_rules_file(path: Path | None = None) -> Path:
    """The live item rules file, created from item_rules.example.csv the first time."""
    path = path or config.ITEM_RULES_PATH
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ITEM_RULES_EXAMPLE, path)
    return path


def read_item_rules(path: Path | None = None) -> list[dict]:
    """The item rules in file order: rules.csv's shape and checks (categorize.read_rules), and each
    category a spending category or subcategory. Raises categorize.RulesError naming the line."""
    path = path or config.ITEM_RULES_PATH
    rules = read_rules(path)
    spending = set(config.spending_names())
    for rule in rules:
        if rule["category"] not in spending:
            raise RulesError(f"{path.name} line {rule['line']}: item rules take spending categories only "
                             f"(not {rule['category']!r})")
    return rules


def item_key(name: str) -> str:
    """An item's key in Items without a rule: the first four words of its normalized name with digits
    (and the punctuation around them) removed."""
    return " ".join(merchant_key(name).split()[:4])


def item_category(item: dict, rules: list[dict], fallback: str) -> tuple[str, bool]:
    """(category, ruled): the first item rule matching the item's normalized name (its amount, from
    "cents" else "subtotal", and "account", the charge's, checked against a rule's conditions), or
    (fallback, False) when none does."""
    cents = item.get("cents", item.get("subtotal")) or 0
    row = {"description": item.get("name") or "", "account": item.get("account"), "amount": cents / 100}
    for rule in rules:
        if rule_matches(rule, row):
            return rule["category"], True
    return fallback, False
