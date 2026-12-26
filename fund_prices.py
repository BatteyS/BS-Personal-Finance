"""FXAIX's daily prices, for the S&P 500 line on the Net worth tab: Fidelity's index fund, from Yahoo Finance.

The page asks only when the history has a start day (config.NET_WORTH_START), about once a day, and the
question holds the fund's name and a span of days: nothing about your accounts, balances or transactions leaves.
The answer is kept in fund_prices.json in the data folder. The prices are Yahoo's adjusted closes, so the change
between two days includes the dividends paid in between, as if they were reinvested. Every answer covers the whole
span and replaces the one before, since a new dividend lowers all the adjusted closes from before it.

The service is not an official one. When it doesn't answer, the last answer is used and its last day is shown.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

import config

SYMBOL = "FXAIX"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1={first}&period2={last}&interval=1d&events=div"
TIMEOUT_SECONDS = 5
MOST_BYTES = 5_000_000
MOST_SECONDS = 8  # the whole answer: the timeout is for each read alone
ASK_AGAIN = timedelta(hours=20)  # after an answer: a fund has one price a day, out in the evening
TRY_AGAIN = timedelta(hours=1)  # after no answer, so a page that can't reach Yahoo isn't slow at every click
DAYS_BEFORE = 14  # asked for ahead of the first day needed, so a weekend or holiday has a price before it
LOCK = threading.Lock()  # one Streamlit process serves every tab


def fetch(first: date, last: date) -> bytes:
    """Yahoo's answer for the days from first to last."""
    def seconds(day: date) -> int:
        return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())

    url = URL.format(symbol=SYMBOL, first=seconds(first), last=seconds(last + timedelta(days=1)))
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=TIMEOUT_SECONDS) as answer:
        parts, size, until = [], 0, time.monotonic() + MOST_SECONDS
        while part := answer.read1(65536):
            parts.append(part)
            size += len(part)
            if size > MOST_BYTES or time.monotonic() > until:
                raise OSError("too long an answer")
        return b"".join(parts)


def parse(answer: bytes) -> dict[date, float]:
    """The adjusted close of each day in an answer. Raises ValueError when it isn't one for this fund."""
    try:
        [result] = json.loads(answer)["chart"]["result"]
        if result["meta"]["symbol"] != SYMBOL:
            raise ValueError("another fund's prices")
        offset = int(result["meta"].get("gmtoffset", 0))
        closes = result["indicators"]["adjclose"][0]["adjclose"]
        found = {datetime.fromtimestamp(stamp + offset, timezone.utc).date(): float(close)
                 for stamp, close in zip(result["timestamp"], closes, strict=True) if close is not None}
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError(f"not a price answer ({type(error).__name__})") from None
    if not found or not all(math.isfinite(close) and close > 0 for close in found.values()):
        raise ValueError("no usable prices")
    return dict(sorted(found.items()))


def _stored() -> dict:
    """What fund_prices.json holds: {"first", "asked", "failed", "prices"}; empty when it can't be read."""
    try:
        kept = json.loads(config.FUND_PRICES_PATH.read_text(encoding="utf-8"))
        return {"first": date.fromisoformat(kept["first"]) if kept["first"] else None,
                "asked": datetime.fromisoformat(kept["asked"]) if kept["asked"] else None,
                "failed": datetime.fromisoformat(kept["failed"]) if kept["failed"] else None,
                "prices": {date.fromisoformat(day): float(close) for day, close in kept["prices"].items()}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"first": None, "asked": None, "failed": None, "prices": {}}


def _keep(state: dict) -> None:
    def words(value: date | None) -> str | None:
        return value.isoformat() if value else None

    path: Path = config.FUND_PRICES_PATH
    trial = path.with_name(path.name + ".new")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        trial.write_text(json.dumps({**{name: words(state[name]) for name in ("first", "asked", "failed")},
                                     "prices": {day.isoformat(): close for day, close in state["prices"].items()}}),
                         encoding="utf-8")
        os.replace(trial, path)
    except OSError:
        pass  # the prices are only asked for again


def prices(start: date, today: date | None = None, now: datetime | None = None) -> dict[date, float]:
    """The adjusted closes from before `start` to the newest there is, asking Yahoo when the kept ones are old or
    don't reach back far enough. Empty when there are none for the start; never raises."""
    today, now = today or date.today(), now or datetime.now(timezone.utc)
    first = start - timedelta(days=DAYS_BEFORE)
    with LOCK:
        state = _stored()
        covered = state["first"] is not None and state["first"] <= first
        fresh = covered and state["asked"] and timedelta(0) <= now - state["asked"] < ASK_AGAIN
        waiting = state["failed"] and timedelta(0) <= now - state["failed"] < TRY_AGAIN
        if not fresh and not waiting:
            try:
                found = parse(fetch(first, today))
                if min(found) > start or (covered and state["prices"] and max(found) < max(state["prices"])):
                    raise ValueError("an answer with less than the kept one")
                state = {"first": first, "asked": now, "failed": None, "prices": found}
                covered = True
            except Exception:  # noqa: BLE001: no answer, a refusal or something else must not take the tab down
                state["failed"] = now
            _keep(state)
    known = state["prices"]
    return known if covered and any(day <= start for day in known) else {}
