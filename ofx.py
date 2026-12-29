"""Read OFX and QFX files, the "Quicken" or "Money" download most banks and brokerages offer.

Both dialects: the older SGML one, where a field's tag is often never closed
(<TRNAMT>-42.10 on its own line), and XML. A file holds one or more statements (bank, credit card,
or a brokerage's cash), each with its account number and its transactions. Amounts are already
signed from the account's point of view, as the rest of the tracker wants: money out negative.

A brokerage's statement can also list what the account holds (INVPOSLIST): each position's
security, units, unit price and market value, as of the statement's DTASOF, with the account's
uninvested cash in INVBAL's AVAILCASH. The securities are named once for the whole file, in
SECLIST, by the same id (usually a CUSIP) the positions use. OFX has no cost basis.
"""

from __future__ import annotations

import html
import math
import re
from datetime import date

STATEMENT = re.compile(r"<(STMTRS|CCSTMTRS|INVSTMTRS)>(.*?)</\1>", re.S | re.I)
TRANSACTION = re.compile(r"<STMTTRN>(.*?)</STMTTRN>", re.S | re.I)
ACCOUNT = re.compile(r"<(?:BANKACCTFROM|CCACCTFROM|INVACCTFROM)>.*?<ACCTID>\s*([^<\r\n]+)", re.S | re.I)
CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)  # XML's way to write a text without escaping its & and <
KINDS = {"STMTRS": "bank", "CCSTMTRS": "credit card", "INVSTMTRS": "investment"}
POSITION_LIST = re.compile(r"<INVPOSLIST>(.*?)</INVPOSLIST>", re.S | re.I)
POSITION = re.compile(r"<INVPOS>(.*?)</INVPOS>", re.S | re.I)
BALANCE = re.compile(r"<INVBAL>(.*?)</INVBAL>", re.S | re.I)
SECURITY = re.compile(r"<SECINFO>(.*?)</SECINFO>", re.S | re.I)
SECURITY_ID = re.compile(r"<SECID>.*?<UNIQUEID>\s*([^<\r\n]+)", re.S | re.I)
WHOLE_THOUSANDS = re.compile(r"[-+]?[1-9]\d{0,2},\d{3}")  # "-1,234": its comma is no decimal point, since cents are two digits


class OfxError(ValueError):
    """A file that is OFX but holds a transaction the loader can't read, which it must refuse rather than skip."""


def is_ofx(text: str) -> bool:
    """Whether a file's text is OFX rather than CSV."""
    head = text.lstrip()[:2000].upper()
    return head.startswith("OFXHEADER") or "<OFX>" in head or (head.startswith("<?XML") and "<OFX" in text.upper())


def field(block: str, tag: str) -> str:
    """One field's text in a block, whether or not its tag is closed; empty when it's missing."""
    found = re.search(rf"<{tag}>\s*([^<\r\n]*)", block, re.I)
    return found.group(1).strip() if found else ""


def ofx_date(text: str) -> str | None:
    """ "20261015120000.000[-5:EST]" becomes "2026-10-15"; None if it isn't a date."""
    digits = text[:8]
    if len(digits) != 8 or not digits.isdigit():
        return None
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:])).isoformat()
    except ValueError:  # "20260231", "00000000"
        return None


def ofx_number(text: str) -> float | None:
    """A number as OFX writes it, which some institutions do with a comma for the decimal point;
    None if it isn't one. With both signs, the last is the decimal point: "1,234.56", "1.234,56"."""
    cleaned = text.strip()
    if "." in cleaned and cleaned.rfind(",") > cleaned.rfind("."):
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "." not in cleaned and cleaned.count(",") == 1:
        cleaned = cleaned.replace(",", ".")
    cleaned = cleaned.replace(",", "")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if math.isfinite(value) else None  # "NaN", "inf", "1e999" aren't numbers here


def ofx_amount(text: str) -> float | None:
    """A TRNAMT or MKTVAL, rounded to cents."""
    number = ofx_number(text.replace(",", "") if WHOLE_THOUSANDS.fullmatch(text.strip()) else text)
    return None if number is None else round(number, 2) + 0.0


def securities(text: str) -> dict[str, dict]:
    """The file's SECLIST: each security's id, with its ticker and name."""
    found = {}
    for block in SECURITY.findall(text):
        unique_id = SECURITY_ID.search(block)
        if unique_id:
            found[unique_id.group(1).strip()] = {"ticker": html.unescape(field(block, "TICKER")),
                                                 "name": html.unescape(field(block, "SECNAME"))}
    return found


def positions(body: str, named: dict[str, dict]) -> tuple[list[dict] | None, list[str]]:
    """An investment statement's holdings as {symbol, description, quantity, price, value,
    cost_basis}: one per position, then the uninvested cash when there is any, or when there is
    nothing else, so an account that holds nothing still reads zero. None when the statement has
    no INVPOSLIST, which says nothing about what the account holds (a download of activity only).
    OFX has no cost basis, so it is always None.

    With them, the names of the holdings whose value can't be read. When there are any, the
    holdings are None too: the rest would add up to less than the account holds."""
    listed = POSITION_LIST.search(body)
    if listed is None:
        return None, []
    held, unread = [], []
    for block in POSITION.findall(listed.group(1)):
        value = ofx_amount(field(block, "MKTVAL"))
        unique_id = SECURITY_ID.search(block)
        security_id = unique_id.group(1).strip() if unique_id else ""
        security = named.get(security_id, {})
        if value is None:
            unread.append(security.get("ticker") or security.get("name") or security_id or "an unnamed holding")
            continue
        held.append({"symbol": security.get("ticker") or security_id, "description": security.get("name", ""),
                     "quantity": ofx_number(field(block, "UNITS")), "price": ofx_number(field(block, "UNITPRICE")),
                     "value": value, "cost_basis": None})
    balance = BALANCE.search(body)
    says_cash = balance and "<AVAILCASH>" in balance.group(1).upper()  # without the tag, there is none to count
    cash = ofx_amount(field(balance.group(1), "AVAILCASH")) if says_cash else 0.0
    if cash is None:
        unread.append("Cash")
    if unread:
        return None, unread
    if cash or not held:
        held.append({"symbol": "", "description": "Cash", "quantity": None, "price": None, "value": cash,
                     "cost_basis": None})
    return held, []


def transaction(block: str) -> dict:
    """One STMTTRN as {date, amount, description}. Raises OfxError, naming it, when its date or its
    amount is missing or can't be read: left out, its money would be missing without a word."""
    date_text, amount_text = field(block, "DTPOSTED"), field(block, "TRNAMT")
    posted, amount = ofx_date(date_text), ofx_amount(amount_text)
    name, memo = html.unescape(field(block, "NAME")), html.unescape(field(block, "MEMO"))  # &amp; is a &
    called = repr(name or memo or field(block, "TRNTYPE") or "(no name)")
    if amount is None:
        raise OfxError(f"the amount {amount_text!r} of the transaction {posted or 'undated'} {called} is not a number")
    if posted is None:
        raise OfxError(f"the date {date_text!r} of the transaction {called} is not one this app reads")
    description = name if not memo or memo.upper() in name.upper() else f"{name} {memo}".strip()
    return {"date": posted, "amount": amount, "description": description or field(block, "TRNTYPE")}


def statements(text: str) -> list[dict]:
    """Each statement in the file: its kind, its account number, and its transactions as
    {date, amount, description}. Raises OfxError for one that can't be read. An investment
    statement also has "as_of", the day its DTASOF names (None without one), and "positions" and
    "unread", what positions() finds; any other statement's are None and empty.
    A statement that is in the file twice, equal in full, counts once."""
    text = CDATA.sub(lambda block: html.escape(block[1]), text)  # escaped, as the file's other texts are
    named = securities(text)
    found = []
    for kind, body in dict.fromkeys(STATEMENT.findall(text)):
        account = ACCOUNT.search(body)
        investment = kind.upper() == "INVSTMTRS"
        held, unread = positions(body, named) if investment else (None, [])
        found.append({"kind": KINDS[kind.upper()], "account_number": account.group(1).strip() if account else "",
                      "transactions": [transaction(block) for block in TRANSACTION.findall(body)],
                      "as_of": ofx_date(field(body, "DTASOF")) if investment else None,
                      "positions": held, "unread": unread})
    return found
