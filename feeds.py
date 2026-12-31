"""Bank data that comes in by itself: Fidelity through SnapTrade, the bank and the card through SimpleFIN Bridge.

    uv run feeds.py connect simplefin    # or snaptrade: asks for the key, and never shows it
    uv run feeds.py match                # which account there is which of yours (names on the screen: for you only)
    uv run feeds.py compare              # against what the page already holds: no names or amounts, safe to share
    uv run feeds.py on                   # or off; account keys may follow
    uv run feeds.py status
    uv run feeds.py fetch                # one fetch now
    uv run feeds.py run                  # a fetch each morning, for ever: what the server's second container does

Both services can only read. This program writes ordinary files into the page's inbox, a CSV of transactions for
each account and Fidelity's positions in the layout of its own download, and the page imports them when it is
opened. It never writes finance.db. Off until feeds.toml in the data folder holds a key and an account is switched on.

feeds.toml holds the keys, so only its owner can read it. No message here holds a key, an address with one in it,
an amount or a merchant: an error names the service and its HTTP status. See docs/spec.md, Bank feeds.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import csv
import getpass
import hashlib
import hmac
import http.client
import io
import json
import os
import re
import signal
import sqlite3
import sys
import time
import tomllib
import warnings
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import tomlkit

import categorize
import config
import desk_send
import load

SETTINGS_PATH = config.DATA_DIR / "feeds.toml"  # the keys and which account is which: mode 0600
STATUS_PATH = config.DATA_DIR / "feeds_status.json"  # when each service last answered, and what is wrong

SERVICES = {"simplefin": "SimpleFIN", "snaptrade": "SnapTrade"}
SECRETS = {"simplefin": ("access_url",), "snaptrade": ("client_id", "consumer_key")}
SNAPTRADE = "https://api.snaptrade.com"
SIMPLEFIN_SITE = "beta-bridge.simplefin.org"
MOVED_HOSTS = {"bridge.simplefin.org": SIMPLEFIN_SITE}  # the first only redirects, and no redirect is followed
USER_AGENT = "finance-tracker/1.0"  # SimpleFIN refuses urllib's own
TIMEOUT_SECONDS = 30
MOST_SECONDS = 120  # the whole answer: the timeout is for each read alone
MOST_BYTES = 20_000_000
PAGE_ROWS = 1000

HEADER = ["Feed", "Account", "Row Id", "Date", "Amount", "Description", "Balance", "Since"]
POSITIONS_HEADER = ["Account Number", "Account Name", "Symbol", "Description", "Quantity", "Last Price",
                    "Current Value", "Cost Basis Total", "Feed"]  # Fidelity's own, and Feed: load.py tells it from a download by that

MOST_DAYS = 89  # back from today, which makes 90 with today: SimpleFIN's limit for one question
OVERLAP_DAYS = 14  # asked for again behind the last good fetch
LEAST_DAYS = 30  # and never fewer than this
START_BEFORE_DAYS = 7  # an account's feed starts this long before its last stored transaction
QUIET_DAYS = 3  # without a good fetch, and the page says so
OLD_DATA_DAYS = 6  # the service answers, but with nothing newer than this
CARD_POST_DAYS = 4  # a card's charge is dated the day it was made, and is in the card's balance only some days later
CLOSE_HOUR = 16  # local time: by then the market has closed in every US time zone, and the day's prices are in
FETCH_HOUR = 6
MOST_TRIES = 4  # a day: the first and three more after a failure
TRY_AGAIN = timedelta(hours=4)
TICK_SECONDS = 300

# Words that pass 1 of the rules knows (config.INVESTMENT_ACTIONS), for a type whose description lacks them. The
# first pattern of pass 1 in them is what the description is looked through for.
ACTION_WORDS = {"BUY": "YOU BOUGHT", "SELL": "YOU SOLD", "REI": "REINVESTMENT", "DIVIDEND": "DIVIDEND RECEIVED",
                "INTEREST": "INTEREST EARNED", "FEE": "FEE CHARGED", "CAPITAL_GAINS_LONG": "CAPITAL GAIN",
                "CAPITAL_GAINS_SHORT": "CAPITAL GAIN", "CONTRIBUTION": "CONTRIBUTION"}
OWN_WORDS = tuple(words for words in ACTION_WORDS.values() if " " in words)  # how Fidelity itself starts such a row
TOO_OFTEN = re.compile(r"\brate\b|rate.?limit|\bquota\b|too many|too often|\brequests\b|\btoken\b.*\bdisabled\b",
                       re.IGNORECASE)
SIGN_IN_WORDS = ("Fidelity needs a new sign-in at SnapTrade: open dashboard.snaptrade.com and reconnect it. "
                 "If you connected it anew instead, run feeds.py match.")
CENT = Decimal("0.01")


class FeedError(Exception):
    """Something a person can be told: never a key, an address, an amount or a name. `again` is False when
    asking once more the same day would make it worse."""

    def __init__(self, message: str, again: bool = True):
        super().__init__(message)
        self.again = again


# ---------------------------------------------------------------- the two files in the data folder


def write_whole(path: Path, text: str) -> None:
    """Write a file only its owner can read, under a hidden name first, so that nobody meets half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    trial = path.with_name(f".{path.name}.{os.getpid()}.new")
    trial.unlink(missing_ok=True)
    try:
        with os.fdopen(os.open(trial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(trial, path)
    finally:
        trial.unlink(missing_ok=True)


def checked_feed(entry: object) -> dict:
    """One [[feed]] entry with its defaults. Raises FeedError when it can't be used."""
    if not isinstance(entry, dict) or entry.get("service") not in SERVICES or not all(
            isinstance(entry.get(name), str) and entry[name] for name in ("id", "account")):
        raise FeedError("feeds.toml has a [[feed]] without a service, id or account: run feeds.py match")
    feed = {"on": False, "start": "", "flip": False, "flip_balance": False, **entry}
    feed["start"] = str(feed["start"])  # a TOML date without quotes is fine too
    try:
        if feed["start"]:
            date.fromisoformat(feed["start"])
    except ValueError:
        raise FeedError("feeds.toml has a start that isn't a day like 2026-12-29") from None
    if not all(isinstance(feed[name], bool) for name in ("on", "flip", "flip_balance")):
        raise FeedError("feeds.toml: on, flip and flip_balance must be true or false")
    return feed


def read_settings() -> dict:
    """feeds.toml as {"simplefin": {...}, "snaptrade": {...}, "feed": [...]}, with nothing in it when there is no
    file. Raises FeedError when it can't be used, without its contents."""
    try:
        raw = tomllib.loads(SETTINGS_PATH.read_bytes().decode("utf-8-sig"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError):
        raise FeedError("feeds.toml in the data folder can't be read: put it right, or delete it and connect again") from None
    settings: dict = {}
    for service, names in SECRETS.items():
        given = raw.get(service, {})
        if not isinstance(given, dict) or not all(isinstance(given.get(name, ""), str) for name in names):
            raise FeedError(f"feeds.toml: [{service}] can't be used: run feeds.py connect {service}")
        settings[service] = given if all(given.get(name) for name in names) else {}
    entries = raw.get("feed", [])
    if not isinstance(entries, list):
        raise FeedError("feeds.toml: write each account under its own [[feed]] header")
    settings["feed"] = [checked_feed(entry) for entry in entries]
    for name, taken in (("account", [feed["account"] for feed in settings["feed"]]),
                        ("id", [(feed["service"], feed["id"]) for feed in settings["feed"]])):
        if len(set(taken)) < len(taken):
            raise FeedError(f"feeds.toml has two [[feed]] entries with the same {name}: run feeds.py match")
    return settings


def save_settings(settings: dict) -> None:
    kept = {service: settings[service] for service in SECRETS if settings[service]}
    write_whole(SETTINGS_PATH, tomlkit.dumps({**kept, **({"feed": settings["feed"]} if settings["feed"] else {})}))


def read_status() -> dict:
    """feeds_status.json: {"services": {service: {good, tried, tries, failed, on, problems}}, "accounts": {key:
    {day, row, whole, gap}}}: an account's newest day of data, its newest row, the day of data its last fetch without
    a problem reached, and the days no fetch can bring any more. Raises FeedError when it is there and can't be read."""
    try:
        raw = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        return {"services": {name: dict(raw["services"][name]) for name in raw["services"]},
                "accounts": {key: dict(raw["accounts"][key]) for key in raw["accounts"]}}
    except FileNotFoundError:
        return {"services": {}, "accounts": {}}
    except (OSError, ValueError, KeyError, TypeError):
        raise FeedError("feeds_status.json in the data folder can't be read. The next fetch writes it again.") from None


def status_to_change() -> dict:
    """The status, or an empty one in place of one that can't be read."""
    try:
        return read_status()
    except FeedError:
        return {"services": {}, "accounts": {}}


def save_status(status: dict) -> None:
    write_whole(STATUS_PATH, json.dumps(status, indent=1))


# ---------------------------------------------------------------- what the page shows


def day_words(day: date) -> str:
    return f"{day:%b} {day.day}"


def name_of(key: str) -> str:
    """What the page calls an account."""
    return config.ACCOUNTS.get(key, {}).get("name", key)


def problem_text(problem: dict, naming=name_of) -> str:
    """A kept problem with its account named: as the page names it, or by a label that says nothing."""
    return problem["text"].replace("{account}", naming(problem["account"]) if problem.get("account") else "An account")


def status_lines() -> list[tuple[str, str]]:
    """What to say about the feeds, as ("problem" or "ok", text) with the problems first; [] when they were never
    set up. Plain text, not markdown. Never raises: the page calls it while it is drawn."""
    try:
        return lines_at(datetime.now()) if SETTINGS_PATH.exists() else []
    except FeedError as error:
        return [("problem", f"Bank feeds: {error}")]
    except Exception as error:  # noqa: BLE001
        return [("problem", f"Bank feeds: their state can't be told ({type(error).__name__}). Your files by hand still work.")]


def gap_open(key: str, gap: list[str]) -> bool:
    """Whether no file has brought a row yet from the days the feed missed."""
    return not any(gap[0] < row["date"].isoformat() <= gap[1] for row in stored_rows(key))


def lines_at(now: datetime) -> list[tuple[str, str]]:
    """status_lines at one moment."""
    running = [feed for feed in read_settings()["feed"] if feed["on"]]
    if not running:
        return [("ok", "Bank feeds are set up, but no account is switched on.")]
    status = read_status()
    problems: list[str] = []
    good: list[str] = []
    for service, name in SERVICES.items():
        keys = [feed["account"] for feed in running if feed["service"] == service]
        if not keys:
            continue
        state = status["services"].get(service, {})
        problems += [problem_text(problem) for problem in state.get("problems", [])]
        last = state.get("good")
        since = last or state.get("on")
        if since and now - datetime.fromisoformat(since) > timedelta(days=QUIET_DAYS):
            problems.append(f"Nothing has come from {name} since {day_words(datetime.fromisoformat(since))}: check that the "
                            "feeds container is running, and import files by hand until it is.")
        if last:
            moment = datetime.fromisoformat(last)
            good.append(f"{name} {day_words(moment)}, {moment:%H:%M}")
        for key in keys:
            kept = status["accounts"].get(key, {})
            day, gap = kept.get("day"), kept.get("gap")
            if gap and gap_open(key, gap):
                first, last = (day_words(date.fromisoformat(end)) for end in gap)
                problems.append(f"{name_of(key)}: {name} can't bring {first} to {last} any more. Import a file for those days by hand.")
            if day and (now.date() - date.fromisoformat(day)).days > OLD_DATA_DAYS:
                problems.append(f"{name_of(key)}: {name} has nothing newer than {day_words(date.fromisoformat(day))}. Look at "
                                f"the connection at {site(service)}, and import its file by hand until then.")
    words = f"Bank feeds, last good fetch: {'; '.join(good)}." if good else "Bank feeds are on. No fetch has worked yet."
    return [("problem", text) for text in dict.fromkeys(problems)] + [("ok", words)]


def site(service: str) -> str:
    return "dashboard.snaptrade.com" if service == "snaptrade" else SIMPLEFIN_SITE


# ---------------------------------------------------------------- asking the services


class NoRedirect(HTTPRedirectHandler):
    """Follows no redirect, so credentials go to the address they were made for and nowhere else."""

    def redirect_request(self, *_args, **_named) -> None:
        return None


def open_url(request: Request):
    """The one place that reaches the network."""
    return build_opener(NoRedirect).open(request, timeout=TIMEOUT_SECONDS)


def refusal(service: str, code: int) -> FeedError:
    """What an HTTP error means, in words."""
    name = SERVICES[service]
    if code == 429:
        return FeedError(f"{name} was asked too often (HTTP 429). It is asked again tomorrow.", again=False)
    if code == 402:
        return FeedError(f"{name} asks for its subscription to be paid (HTTP 402): open {site(service)}.")
    if code in (401, 403):
        return FeedError(f"{name} doesn't accept the key any more (HTTP {code}): make a new one at {site(service)} and run "
                         f"feeds.py connect {service}.")
    if 300 <= code < 400:
        return FeedError(f"{name} pointed to another address (HTTP {code}), which this app doesn't follow.")
    return FeedError(f"{name} answered with an error (HTTP {code}). It is asked again later.")


def send(service: str, request: Request) -> bytes:
    """The answer to one request. Raises FeedError, which names the service and never the address."""
    name = SERVICES[service]
    if not request.full_url.startswith("https://"):
        raise FeedError(f"{name}: only an https address is asked.")
    request.add_header("User-Agent", USER_AGENT)
    try:
        with open_url(request) as answer:
            parts, size, until = [], 0, time.monotonic() + MOST_SECONDS
            while part := answer.read(65536):
                parts.append(part)
                size += len(part)
                if size > MOST_BYTES or time.monotonic() > until:
                    raise FeedError(f"{name}'s answer was too long.")
            return b"".join(parts)
    except HTTPError as error:
        code = error.code
        error.close()
        raise refusal(service, code) from None
    except (OSError, http.client.HTTPException, ValueError):
        raise FeedError(f"{name} didn't answer. It is asked again later.") from None


def read_json(service: str, answer: bytes) -> dict | list:
    try:
        return json.loads(answer)
    except ValueError:
        raise FeedError(f"{SERVICES[service]} gave an answer this app can't read.") from None


def simplefin_url(text: str, credentials: bool = True) -> tuple[str, str]:
    """An address of SimpleFIN's as (the address without its credentials, the header that carries them). Raises
    FeedError for any other host, for plain http, and without credentials when they are needed."""
    wrong = FeedError(f"That isn't a SimpleFIN address: make a new setup token at {SIMPLEFIN_SITE} and run "
                      "feeds.py connect simplefin.")
    try:
        parts = urlsplit(text.strip())
        host, port, user, password = (parts.hostname or "").rstrip("."), parts.port, parts.username, parts.password
    except ValueError:
        raise wrong from None
    if (parts.scheme != "https" or port not in (None, 443) or not (host == "simplefin.org" or host.endswith(".simplefin.org"))
            or (credentials and not (user and password)) or re.search(r"[\s\x00-\x1f]", text.strip())):
        raise wrong
    pair = f"{unquote(user or '')}:{unquote(password or '')}".encode()
    query = f"?{parts.query}" if parts.query and not credentials else ""
    return (f"https://{MOVED_HOSTS.get(host, host)}{parts.path.rstrip('/')}{query}",
            "Basic " + base64.b64encode(pair).decode())


def ask_simplefin(settings: dict, first: date | None = None, today: date | None = None) -> dict:
    """SimpleFIN's accounts: with their transactions from `first` to today, or without any."""
    base, authorization = simplefin_url(settings["simplefin"]["access_url"])
    query = {"version": 2, "balances-only": 1}
    if first:
        query = {"version": 2, "start-date": epoch(first), "end-date": epoch(today + timedelta(days=1))}
    request = Request(f"{base}/accounts?{urlencode(query)}", headers={"Authorization": authorization})
    answer = read_json("simplefin", send("simplefin", request))
    if not isinstance(answer, dict) or not isinstance(answer.get("accounts"), list):
        raise FeedError("SimpleFIN gave an answer this app can't read.")
    return answer


def signature(consumer_key: str, path: str, query: str, content: dict | None = None) -> str:
    """SnapTrade's signature of one request: HMAC-SHA256 over its path, its query as sent and its body."""
    signed = json.dumps({"content": content or None, "path": path, "query": query}, separators=(",", ":"), sort_keys=True)
    return base64.b64encode(hmac.new(consumer_key.encode(), signed.encode(), hashlib.sha256).digest()).decode()


def ask_snaptrade(settings: dict, path: str, **parameters) -> dict | list:
    """One of SnapTrade's answers to a GET."""
    keys = settings["snaptrade"]
    query = urlencode({"clientId": keys["client_id"], "timestamp": int(time.time()), **parameters})
    request = Request(f"{SNAPTRADE}{path}?{query}", headers={"Signature": signature(keys["consumer_key"], path, query)})
    return read_json("snaptrade", send("snaptrade", request))


def snaptrade_rows(settings: dict, account_id: str, first: date, today: date) -> list[dict]:
    """An account's transactions from `first` to today, page after page until the total."""
    path, rows, total = f"/accounts/{quote(account_id, safe='')}/transactions", [], None
    while total is None or len(rows) < total:
        answer = ask_snaptrade(settings, path, startDate=first.isoformat(), endDate=today.isoformat(),
                               offset=len(rows), limit=PAGE_ROWS)
        page, count = answer["data"], int(answer["pagination"]["total"])
        if total not in (None, count) or (not page and len(rows) < count):  # rows moved between the pages
            raise FeedError("SnapTrade's rows changed while they were read. They are asked for again later.")
        rows, total = rows + page, count
    return rows


# ---------------------------------------------------------------- reading the answers


def epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def epoch_day(stamp: object) -> date | None:
    """The UTC day of a time in seconds; None for 0, which means there is none, and for anything else."""
    try:
        seconds = int(stamp)
        return datetime.fromtimestamp(seconds, timezone.utc).date() if seconds > 0 else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def moment_of(stamp: object) -> datetime | None:
    """A time in seconds as local time, without a zone as everywhere here; None as in epoch_day."""
    return datetime.fromtimestamp(int(stamp)) if epoch_day(stamp) else None


def utc_moment(text: object) -> datetime | None:
    """A time as SnapTrade writes it. One without a zone is UTC."""
    try:
        moment = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def number(value: object) -> Decimal | None:
    """An amount that comes as text or as a number; None when it is missing or isn't one."""
    if value is None or isinstance(value, bool):
        return None
    try:
        found = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return found if found.is_finite() else None


def one_line(text: object) -> str:
    return " ".join(str(text or "").split())


def in_dollars(currency: object) -> bool:
    """Whether an amount is in dollars. SimpleFIN leaves the currency empty at times."""
    return not currency or str(currency).upper() == "USD"


def made_ids(key: str, rows: list[dict]) -> None:
    """Give each row without an id one made of what the row says and a count of equal ones, so that two equal
    purchases of a day both stay. `made_of` is what the service sent, before any sign is turned."""
    seen: Counter[str] = Counter()
    for row in rows:
        made_of = "|".join([key, *row.pop("made_of")])
        if not row["id"]:
            seen[made_of] += 1
            row["id"] = "made-" + hashlib.sha256(f"{made_of}|{seen[made_of]}".encode()).hexdigest()


def plain_number(value: Decimal | None) -> str:
    """A figure for a made id: "-430" and "-430.00" are the same one."""
    return "" if value is None else f"{value.normalize():f}"


def simplefin_rows(account: dict, feed: dict, since: date) -> tuple[list[dict], bool]:
    """The posted rows of one SimpleFIN account since a day, and whether one had an amount that can't be read. A
    card's row takes the day it was bought, any other the day it was posted."""
    card = config.ACCOUNTS[feed["account"]]["kind"] == "credit"
    rows, unread = [], False
    for entry in account.get("transactions") or []:
        posted = epoch_day(entry.get("posted"))
        if posted is None or posted < since or entry.get("pending"):
            continue
        amount = number(entry.get("amount"))
        if amount is None:
            unread = True
            continue
        day = (card and epoch_day(entry.get("transacted_at"))) or posted
        description = one_line(entry.get("description"))
        rows.append({"id": one_line(entry.get("id")), "date": day, "posted": posted, "amount": -amount if feed["flip"] else amount,
                     "description": description, "made_of": [day.isoformat(), plain_number(amount), description]})
    made_ids(feed["account"], rows)
    return rows, unread


def simplefin_balance(account: dict, feed: dict, rows: list[dict], since: date, now: datetime) -> tuple[date, Decimal] | None:
    """The account's balance as (day, amount) at the end of the last day it covers in full, or None. queries adds the
    rows dated after a reading's day to it, so a morning's balance kept for its own day would lack the rest of that
    day for good. It is kept for the day before instead, less the rows dated since. A card's goes back CARD_POST_DAYS
    more: until then a charge made by that day may still be missing from it."""
    moment, balance = moment_of(account.get("balance-date")), number(account.get("balance"))
    if moment is None or balance is None:
        return None
    back = 1 + (CARD_POST_DAYS if config.ACCOUNTS[feed["account"]]["kind"] == "credit" else 0)
    day = min(moment, now).date() - timedelta(days=back)
    if day < since - timedelta(days=1):
        return None  # the rows to take off weren't all asked for
    later = sum((row["amount"] for row in rows if row["date"] > day), Decimal(0))
    return day, (-balance if feed["flip_balance"] else balance) - later


def simplefin_problems(answer: dict, wanted: dict[str, dict]) -> tuple[list[dict], bool]:
    """What SimpleFIN says is wrong with the accounts wanted (by their id there), in this app's words, and whether
    it says it was asked too often. Its own words stay out: they may name anything."""
    problems: list[dict] = []
    listed = {str(account.get("id")): account for account in answer["accounts"]}
    errors = [error for error in answer.get("errlist") or [] if isinstance(error, dict)]
    said = [str(error.get("msg")) for error in errors]
    for field in ("errors", "x-api-message"):
        words = answer.get(field) or []
        said += [words] if isinstance(words, str) else [str(entry) for entry in words]
    often = any(TOO_OFTEN.search(words) for words in said)
    if often:
        problems.append({"text": f"SimpleFIN warns that it is asked too often. Don't fetch by hand today, and look at {SIMPLEFIN_SITE}."})
    if not errors and answer.get("errors"):  # the older protocol: texts alone
        errors = [{"code": "gen."} for words in answer["errors"] if not TOO_OFTEN.search(str(words))]
    for error in errors:
        words, code = str(error.get("msg")), str(error.get("code"))
        sign_in = code.endswith(".auth")
        if not sign_in and (TOO_OFTEN.search(words) or "date range" in words.lower()):
            continue
        connection, account_id = error.get("conn_id"), error.get("account_id")
        touched = [listed_id for listed_id, account in listed.items()
                   if listed_id == str(account_id) or (not account_id and connection and account.get("conn_id") == connection)]
        named = [wanted[each]["account"] for each in touched if each in wanted]
        if account_id and str(account_id) in wanted and not named:
            named = [wanted[str(account_id)]["account"]]
        if not named and (touched or account_id or (connection and wanted.keys() <= listed.keys())):
            continue  # about an account that isn't used here
        if sign_in and code.startswith("gen"):
            problems.append({"text": str(refusal("simplefin", 403))})
            continue
        what = (f"needs a new sign-in at SimpleFIN: open {SIMPLEFIN_SITE} and reconnect it." if sign_in else
                f"didn't come whole from SimpleFIN. If this stays, look at it at {SIMPLEFIN_SITE}.")
        problems += [{"text": "{account} " + what, "account": key} for key in named] or [{"text": f"A bank {what}"}]
    return problems, often


def read_simplefin(settings: dict, feeds: list[dict], since: dict[str, date], now: datetime) -> dict:
    """What SimpleFIN has for the accounts in `feeds`, each from its day in `since`: {"accounts": {key: {rows,
    balance, day, since}}, "problems": [...], "stop": whether to ask no more today}."""
    answer = ask_simplefin(settings, min(since.values()), now.date())
    wanted = {feed["id"]: feed for feed in feeds}
    problems, often = simplefin_problems(answer, wanted)
    found: dict[str, dict] = {}
    for account in answer["accounts"]:
        feed = wanted.get(str(account.get("id")))
        if feed is None:
            continue
        key = feed["account"]
        if not in_dollars(account.get("currency")):
            problems.append({"text": "{account} isn't in US dollars at SimpleFIN, so nothing was taken.", "account": key})
            continue
        rows, unread = simplefin_rows(account, feed, since[key])
        if unread:
            problems.append({"text": "{account} has a row at SimpleFIN whose amount this app can't read. It was left out.",
                             "account": key})
        moment = moment_of(account.get("balance-date"))
        # a time ahead of the clock doesn't say how old the data is: the newest row does
        day = moment.date() if moment and moment <= now else max((row["posted"] for row in rows), default=None)
        reading = None if unread else simplefin_balance(account, feed, rows, since[key], now)
        found[key] = {"rows": rows, "balance": reading, "since": since[key], "day": min(day, now.date()) if day else None}
    missing = [feed["account"] for feed in feeds if feed["account"] not in found
               and not any(problem.get("account") == feed["account"] for problem in problems)]
    if not any(not problem.get("account") for problem in problems):  # else the bank's own trouble explains it
        problems += [{"text": "{account} isn't at SimpleFIN any more. If you reconnected it, run feeds.py match.",
                      "account": key} for key in missing]
    return {"accounts": found, "problems": problems, "stop": often}


def worded(kind: str, description: str, key: str) -> str:
    """A SnapTrade row's description, with its type's words in front unless it has them, or says itself what it is
    in the words of another type. Single words the rules know don't count: a fund's own name can have DIVIDEND in it,
    and its sale is no dividend. A card purchase or a direct debit stays as it is: its text is a merchant's name. So
    does a contribution on an account without a limit, where the word means nothing to the rules."""
    words, cap, text = ACTION_WORDS.get(kind), config.ACCOUNTS[key]["cap_key"], load.normalize(description)
    if (not words or (kind == "CONTRIBUTION" and cap is None)
            or text.startswith((categorize.CARD_PURCHASE, categorize.DIRECT_DEBIT, *OWN_WORDS))
            or any(categorize.mentions(text, pattern)
                   for pattern, _ in config.INVESTMENT_ACTIONS if categorize.mentions(words, pattern))):
        return description
    return f"{words} {description}".strip()


def snaptrade_transactions(entries: list[dict], feed: dict) -> tuple[list[dict], bool]:
    """SnapTrade's rows that move money, and whether one had an amount or a day that can't be read."""
    rows, unread = [], False
    for entry in entries:
        amount, moment = number(entry.get("amount")), utc_moment(entry.get("date"))
        if amount == 0 or entry.get("amount") in (None, ""):
            continue  # shares alone
        if amount is None or moment is None:
            unread = True
            continue
        day, kind = moment.astimezone(timezone.utc).date(), str(entry.get("type") or "").upper()
        instrument, description = entry.get("instrument") or {}, one_line(entry.get("description"))
        rows.append({
            "id": one_line(entry.get("transaction_id")), "date": day, "amount": -amount if feed["flip"] else amount,
            "description": worded(kind, description, feed["account"]),
            "made_of": [day.isoformat(), kind, one_line(instrument.get("symbol") or instrument.get("id")),
                        plain_number(number(entry.get("units"))), plain_number(amount), description]})
    made_ids(feed["account"], rows)
    return rows, unread


def held(balances: dict, positions: dict, today: date) -> dict:
    """What an account holds: {net, cash, day, positions}; net is None without a total in dollars. A position's
    `value` is None when it has no price in dollars; its cost comes for one share and is kept for all of them. What is
    held before a day's close is what the day before ended with, so it is kept for that day."""
    total = balances.get("net_value") or {}
    moments = [utc_moment((answer.get("data_freshness") or {}).get("as_of")) for answer in (balances, positions)]
    ended = [(moment.astimezone() - timedelta(days=moment.astimezone().hour < CLOSE_HOUR)).date() for moment in moments if moment]
    days = [min(day, today) for day in ended]
    found = []
    for entry in positions["results"]:
        instrument = entry.get("instrument") or {}
        units, price, cost = (number(entry.get(name)) for name in ("units", "price", "cost_basis"))
        dollars = in_dollars(entry.get("currency"))
        symbol = one_line(instrument.get("symbol") or instrument.get("raw_symbol"))
        description = one_line(instrument.get("description"))
        if not symbol or desk_send.ACCOUNT_SHAPE.fullmatch(symbol):  # analyst-desk refuses the day for such a symbol
            symbol = description
        if units != 0:
            known = dollars and units is not None and price is not None
            found.append({"symbol": symbol, "description": description, "units": units, "price": price if dollars else None,
                          "value": (units * price).quantize(CENT) if known else None,
                          "cost": (units * cost).quantize(CENT) if dollars and None not in (units, cost) else None})
    cash = [number(entry.get("amount")) for entry in balances.get("cash") or [] if in_dollars(entry.get("currency"))]
    return {"net": number(total.get("amount")) if in_dollars(total.get("currency")) else None,
            "cash": sum(amount for amount in cash if amount is not None) if cash else None,
            "day": min(days, default=None), "positions": found}


def read_snaptrade(settings: dict, feeds: list[dict], since: dict[str, date], now: datetime) -> dict:
    """What SnapTrade has for the accounts in `feeds`, as read_simplefin gives it, and "held", what each holds. A
    disabled connection goes on giving its last answer as if nothing were wrong, so that is looked at first."""
    today = now.date()
    connections = {entry["id"]: entry for entry in ask_snaptrade(settings, "/authorizations")}
    listed = {entry["id"]: entry for entry in ask_snaptrade(settings, "/accounts/all")["results"]}
    problems: list[dict] = []
    found: dict[str, dict] = {}
    holding: dict[str, dict] = {}
    for feed in feeds:
        key, account = feed["account"], listed.get(feed["id"])
        connection = connections.get(account.get("connection_id")) if account else None
        if connection and connection.get("disabled"):
            problems.append({"text": SIGN_IN_WORDS})
            continue
        if not connection or account.get("status") in ("closed", "archived", "unavailable"):
            # an account of a disabled connection may be left out of the list
            if any(entry.get("disabled") for entry in connections.values()):
                problems.append({"text": SIGN_IN_WORDS})
            else:
                problems.append({"text": "{account} isn't at SnapTrade any more. If you connected it again, run feeds.py match.",
                                 "account": key})
            continue
        path = f"/accounts/{quote(feed['id'], safe='')}"
        try:
            rows, unread = snaptrade_transactions(snaptrade_rows(settings, feed["id"], since[key], today), feed)
            holding[key] = held(ask_snaptrade(settings, f"{path}/balances/v2"), ask_snaptrade(settings, f"{path}/positions/all"),
                                today)
        except FeedError as error:
            if not error.again:
                raise
            problems.append({"text": f"{{account}}: {error}", "account": key})
            continue
        if unread:
            problems.append({"text": "{account} has a row at SnapTrade whose amount or day this app can't read. It was left out.",
                             "account": key})
        synced = (account.get("sync_status") or {}).get("transactions") or {}
        if synced.get("initial_sync_completed") is False:
            problems.append({"text": "{account}: SnapTrade is still reading its history for the first time. The rest comes later.",
                             "account": key})
        moment = utc_moment(synced.get("last_successful_sync"))
        days = [day for day in (holding[key]["day"], moment.date() if moment else None) if day]
        found[key] = {"rows": rows, "balance": None, "since": since[key], "day": min(days, default=None)}
    return {"accounts": found, "problems": problems, "stop": False, "held": holding}


READERS = {"simplefin": read_simplefin, "snaptrade": read_snaptrade}


# ---------------------------------------------------------------- the files for the inbox


def csv_text(rows: list[list]) -> str:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue()


def write_transactions(service: str, key: str, reading: dict, now: datetime) -> Path | None:
    """One account's rows and balance as a file in the inbox; None when there is nothing to say."""
    since = reading["since"].isoformat()
    lines = [[service, key, row["id"], row["date"].isoformat(), f"{row['amount']:.2f}", row["description"], "", since]
             for row in reading["rows"]]
    if reading["balance"]:
        day, balance = reading["balance"]
        lines.append([service, key, "", day.isoformat(), "", "", f"{balance:.2f}", since])
    if not lines:
        return None
    path = config.INBOX_DIR / f"feed-{re.sub(r'[^A-Za-z0-9_-]', '_', key)}-{now:%Y%m%d-%H%M%S}.csv"
    write_whole(path, csv_text([HEADER, *lines]))
    return path


def fidelity_name(key: str) -> str | None:
    """An Account name that leads the loader back to this account, or None when none does."""
    spec = config.ACCOUNTS[key]
    for name in [*spec.get("fidelity_names", []), spec.get("fidelity_label", "")]:
        try:
            if name and load.match_fidelity_label(name) == key:
                return name
        except load.LoadError:  # two accounts answer to it
            continue
    return None


def position_lines(name: str, holding: dict) -> list[list[str]]:
    """One account's lines, which add up to its total: what the positions leave open is one more line. A money
    market fund is in the positions and in the service's cash, so that cash is never added."""
    def text(value: Decimal | None) -> str:
        return "" if value is None else f"{value:f}"

    priced = [entry for entry in holding["positions"] if entry["value"] is not None]
    lines = [["", name, entry["symbol"], entry["description"], text(entry["units"]), text(entry["price"]),
              text(entry["value"]), text(entry["cost"]), "snaptrade"] for entry in priced]
    rest = holding["net"].quantize(CENT) - sum(entry["value"] for entry in priced)
    if rest or not lines:
        words = "Cash" if len(priced) == len(holding["positions"]) else "Cash and holdings without a price"
        lines.append(["", name, "", words, "", "", f"{rest + 0:.2f}", "", "snaptrade"])
    return lines


def not_covered(keys: set[str]) -> list[str]:
    """Fidelity's investment accounts that held something on the newest positions day, downloaded or from a feed, and
    aren't among `keys`."""
    rows = from_database("SELECT account, balance FROM balances WHERE as_of = (SELECT MAX(as_of) FROM balances"
                         " WHERE source IN ('fidelity_positions', 'snaptrade'))")
    return [key for key, value in rows if round(value, 2) and key not in keys and config.ACCOUNTS.get(key, {}).get("kind")
            in config.INVESTMENT_KINDS and config.ACCOUNTS[key]["institution"] == "fidelity"]


def write_positions(feeds: list[dict], holding: dict[str, dict]) -> list[dict]:
    """Every Fidelity account's holdings as one positions file in the inbox, or no file and the reasons. It is
    whole or not there: analyst-desk replaces a day with what it is sent."""
    none = "so Fidelity's positions weren't taken this time."
    problems = []
    for key in (feed["account"] for feed in feeds):
        if key not in holding:
            return []  # already said: this account's own problem, or its connection's
        if holding[key]["net"] is None:
            problems.append({"text": f"SnapTrade gives no total in dollars for {{account}}, {none}", "account": key})
        elif holding[key]["day"] is None:
            problems.append({"text": f"SnapTrade doesn't say what day {{account}} is from, {none}", "account": key})
        elif fidelity_name(key) is None:
            problems.append({"text": f"{{account}} has no fidelity_label or fidelity_names of its own in accounts.toml, {none}",
                             "account": key})
    if desk_send.enabled():
        problems += [{"text": f"{{account}} was in your last positions and isn't switched on here, {none}", "account": key}
                     for key in not_covered(set(holding))]
    if problems:
        return problems
    days = [holding[feed["account"]]["day"] for feed in feeds]
    day = min(days)
    if (max(days) - day).days > 1:  # one day apart is a sync around midnight
        return [{"text": f"SnapTrade has Fidelity's accounts from different days, {none}"}]
    path = config.INBOX_DIR / f"Portfolio_Positions_{day:%b-%d-%Y}.csv"
    text = csv_text([POSITIONS_HEADER, *(line for feed in feeds for line in
                                         position_lines(fidelity_name(feed["account"]), holding[feed["account"]]))])
    if path.exists() and not load.read_text(path).startswith(csv_text([POSITIONS_HEADER])):
        return []  # a download of yours for the same day is waiting: it stays
    write_whole(path, text)
    return []


# ---------------------------------------------------------------- a fetch


def first_day(feed: dict, whole: str | None, today: date) -> date:
    """The day an account is asked from: its start, or some days behind the day of data its last good fetch reached.
    Not behind the fetch itself: a connection can stand still for weeks, answer all the while, and then catch up."""
    earliest = today - timedelta(days=MOST_DAYS)
    start = date.fromisoformat(feed["start"]) if feed["start"] else earliest
    if whole:
        behind = date.fromisoformat(whole) - timedelta(days=OVERLAP_DAYS)
        start = max(start, min(behind, today - timedelta(days=LEAST_DAYS)))
    return min(max(start, earliest), today)


def missed(key: str, kept: dict, today: date) -> list[str] | None:
    """The first and last day no fetch can bring an account any more, as they lie further back than a service is
    asked: from where its feed and the files both end. An account with neither has nothing to join on to."""
    old = kept.get("gap")
    if old and not gap_open(key, old):
        old = None
    ends = [day for day in (kept.get("whole"), max((row["date"].isoformat() for row in stored_rows(key)), default=None)) if day]
    last = (today - timedelta(days=MOST_DAYS + 1)).isoformat()
    if not ends or max(ends) > last:
        return old
    return [min(max(ends), old[0]) if old else max(ends), last]


def ask(service: str, settings: dict, feeds: list[dict], since: dict[str, date], now: datetime) -> dict:
    """What a service has for these accounts, with an answer of an unknown shape as a FeedError."""
    if not settings[service]:
        raise FeedError(f"{SERVICES[service]} has no key here: run feeds.py connect {service}.")
    try:
        return READERS[service](settings, feeds, since, now)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise FeedError(f"{SERVICES[service]} gave an answer this app can't read.") from None


def fetch_service(service: str, settings: dict, feeds: list[dict], now: datetime) -> str:
    """Fetch one service's accounts into the inbox and keep how it went. Returns a line for the log, with counts
    and no names. The try is kept before anything is asked, so a disk that can't be written never means asking
    over and over."""
    status = status_to_change()
    state = status["services"].setdefault(service, {})
    today, before = now.date(), state.get("tried")
    tries = state.get("tries", 0) if before and datetime.fromisoformat(before).date() == today else 0
    state |= {"tried": now.isoformat(timespec="seconds"), "tries": tries + 1, "failed": True}
    save_status(status)
    known = [feed for feed in feeds if feed["account"] in config.ACCOUNTS]
    problems = [{"text": f"feeds.toml feeds {feed['account']}, which isn't in accounts.toml: run feeds.py match."}
                for feed in feeds if feed not in known]
    rows = files = 0
    fresh: dict[str, dict] = {}
    gaps: dict[str, list[str] | None] = {}
    try:
        if known:
            since = {feed["account"]: first_day(feed, status["accounts"].get(feed["account"], {}).get("whole"), today)
                     for feed in known}
            reading = ask(service, settings, known, since, now)
            gaps = {key: missed(key, status["accounts"].get(key, {}), today) for key in reading["accounts"]}
            fresh = reading["accounts"]
            problems += reading["problems"]
            for key, account in fresh.items():
                files += write_transactions(service, key, account, now) is not None
                rows += len(account["rows"])
            if service == "snaptrade":
                problems += write_positions(known, reading["held"])
            if reading["stop"]:
                state["tries"] = MOST_TRIES
    except FeedError as error:
        problems.append({"text": str(error)})
        fresh = {}
        if not error.again:
            state["tries"] = MOST_TRIES
    except OSError:
        problems.append({"text": "The feeds can't write into the inbox: check that the data folder belongs to them."})
        fresh = {}
    problems = [problem for index, problem in enumerate(problems) if problem not in problems[:index]]
    moment = now.isoformat(timespec="seconds")
    for key, account in fresh.items():
        kept = status["accounts"].setdefault(key, {})
        newest = max((row["date"].isoformat() for row in account["rows"]), default="")
        kept["gap"] = gaps[key]
        kept["day"] = account["day"].isoformat() if account["day"] else kept.get("day")
        kept["row"] = max(newest, kept.get("row") or "") or None
        if not any(problem.get("account") == key for problem in problems):
            kept["whole"] = kept["day"] or today.isoformat()
    if fresh:
        state["good"] = moment
    state |= {"failed": bool(problems), "problems": problems}
    save_status(status)
    names = labels()
    said = "".join(f"\n  {problem_text(problem, lambda key: names.get(key, 'an account'))}" for problem in problems)
    return (f"{now:%Y-%m-%d %H:%M} {SERVICES[service]}: {len(fresh)} of {len(feeds)} accounts, {rows} rows read, "
            f"{files} files for the inbox{said}")


def running_feeds(settings: dict) -> dict[str, list[dict]]:
    """The accounts switched on, by service."""
    on = [feed for feed in settings["feed"] if feed["on"]]
    return {service: mine for service in SERVICES if (mine := [feed for feed in on if feed["service"] == service])}


def fetch(now: datetime | None = None) -> bool:
    """One fetch of everything that is on. Whether all of it worked."""
    settings = read_settings()
    running = running_feeds(settings)
    if not running:
        print("No account is switched on: run feeds.py on.")
        return False
    for service, feeds in running.items():
        print(fetch_service(service, settings, feeds, now or datetime.now()), flush=True)
    return not any(read_status()["services"][service]["failed"] for service in running)


def is_due(state: dict, now: datetime, minute: int) -> bool:
    """Whether a service is to be asked now: once a day from FETCH_HOUR and this installation's minute, and after a
    failure at most three more times that day, hours apart."""
    if now < now.replace(hour=FETCH_HOUR, minute=minute, second=0, microsecond=0):
        return False
    tried = datetime.fromisoformat(state["tried"]) if state.get("tried") else None
    if tried is None or tried.date() != now.date() or not state.get("tries"):
        return True
    return bool(state.get("failed")) and state["tries"] < MOST_TRIES and now - tried >= TRY_AGAIN


def fetch_minute(settings: dict) -> int:
    """A minute of the hour that stays the same here and differs elsewhere, as SimpleFIN asks for."""
    ids = "|".join(sorted(feed["id"] for feed in settings["feed"]))
    return int(hashlib.sha256(ids.encode()).hexdigest(), 16) % 60


def one_round(now: datetime) -> list[str]:
    """Fetch whatever is due, reading the settings anew. Returns the lines for the log."""
    if not SETTINGS_PATH.exists():
        return []
    settings = read_settings()
    config.reload_accounts()
    states, minute = status_to_change()["services"], fetch_minute(settings)
    return [fetch_service(service, settings, feeds, now) for service, feeds in running_feeds(settings).items()
            if is_due(states.get(service, {}), now, minute)]


def stop(*_signal) -> None:
    raise SystemExit(0)


def run() -> None:
    """Fetch each day, for ever. Nothing that goes wrong ends it; SIGTERM does, at once. Every file is written
    whole, so it can stop anywhere."""
    signal.signal(signal.SIGTERM, stop)
    print("Bank feeds: waiting for each morning's fetch.", flush=True)
    said = ""
    while True:
        try:
            for line in one_round(datetime.now()):
                print(line, flush=True)
            said = ""
        except Exception as error:  # noqa: BLE001: said once, not at every round
            words = str(error) if isinstance(error, FeedError) else f"something went wrong ({type(error).__name__})"
            if words != said:
                print(f"Bank feeds: {words}", flush=True)
            said = words
        time.sleep(TICK_SECONDS)


# ---------------------------------------------------------------- setting up


def ask_secret(prompt: str) -> str:
    """A secret typed or pasted without being shown. Refuses where it couldn't be hidden."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            text = getpass.getpass(prompt).strip()
    except (getpass.GetPassWarning, EOFError):
        raise FeedError("Run this in a terminal, where what you paste can stay hidden.") from None
    if not text:
        raise FeedError("Nothing was entered, so nothing changed.")
    return text


def claim_simplefin(token: str) -> str:
    """The access address a setup token gives, once and never again."""
    try:
        address = base64.b64decode("".join(token.split()), validate=True).decode("ascii")
    except (binascii.Error, ValueError):
        raise FeedError("That isn't a SimpleFIN setup token: copy the whole of it.") from None
    claim, _ = simplefin_url(address, credentials=False)
    try:
        answer = send("simplefin", Request(claim, data=b"", method="POST"))
    except FeedError as error:
        if "HTTP 403" in str(error):
            raise FeedError("SimpleFIN says this token was already used. If you didn't use it, somebody else may have: "
                            f"disable it at {SIMPLEFIN_SITE}. Then make a new one and connect again.") from None
        raise
    return answer.decode("ascii", "replace").strip()


def connect(service: str) -> None:
    """Take a service's key, keep it, and check that it answers."""
    settings = read_settings()
    if service == "simplefin":
        token = ask_secret("SimpleFIN setup token (it stays hidden): ")
        try:
            save_status(status_to_change())  # a token works once, so first see that this folder can be written
        except OSError:
            raise FeedError("The data folder can't be written, so the token wasn't used.") from None
        access = claim_simplefin(token)
        if not access.startswith("https://"):
            raise FeedError("SimpleFIN didn't answer with an address. Make a new setup token and connect again.")
        settings["simplefin"] = {"access_url": access}
        save_settings(settings)
        try:
            count = len(ask_simplefin(settings)["accounts"])
        except FeedError as error:
            raise FeedError(f"The key is saved, but it didn't work just now: {error}") from None
    else:
        settings["snaptrade"] = {"client_id": ask_secret("SnapTrade client id (it stays hidden): "),
                                 "consumer_key": ask_secret("SnapTrade consumer key (it stays hidden): ")}
        try:
            count = len(ask_snaptrade(settings, "/accounts/all")["results"])
        except (KeyError, TypeError):
            raise FeedError("SnapTrade gave an answer this app can't read. Nothing was saved.") from None
        except FeedError as error:
            raise FeedError(f"Nothing was saved: {error}") from None
        save_settings(settings)
    print(f"{SERVICES[service]} is connected. It sees {count} account{'s' * (count != 1)}. Next: feeds.py match")


def listed_simplefin(settings: dict) -> list[tuple[str, str, bool]]:
    """SimpleFIN's accounts as (id, what it calls each one, whether it is live)."""
    answer = ask_simplefin(settings)
    banks = {entry.get("conn_id"): one_line(entry.get("name")) for entry in answer.get("connections") or []}
    return [(str(account["id"]), " ".join(filter(None, [banks.get(account.get("conn_id")) or one_line(
        (account.get("org") or {}).get("name")), one_line(account.get("name"))])), True) for account in answer["accounts"]]


def listed_snaptrade(settings: dict) -> list[tuple[str, str, bool]]:
    """SnapTrade's accounts as (id, what it calls each one, whether it is live: a disabled connection's isn't, so
    the same account under a new connection can take its place)."""
    off = {entry["id"] for entry in ask_snaptrade(settings, "/authorizations") if entry.get("disabled")}
    return [(entry["id"], " ".join(filter(None, [
        one_line(entry.get("display_name")), one_line(entry.get("masked_account_number")),
        "(needs a new sign-in)" if entry.get("connection_id") in off else ""])), entry.get("connection_id") not in off)
        for entry in ask_snaptrade(settings, "/accounts/all")["results"]]


LISTED = {"simplefin": listed_simplefin, "snaptrade": listed_snaptrade}


def taken_by(feeds: list[dict], service: str, live: set[str], account_id: str, key: str) -> bool:
    """Whether another account that is still there brings this one of yours already."""
    return any(feed["account"] == key and (feed["service"] != service or (feed["id"] in live and feed["id"] != account_id))
               for feed in feeds)


def matched(feeds: list[dict], service: str, account_id: str, key: str | None) -> list[dict]:
    """The feeds after one account there is matched to `key`, or to none. Where `key` had an account that is gone,
    this one takes its place and its settings; else it starts afresh, switched off."""
    if any(feed["service"] == service and feed["id"] == account_id and feed["account"] == key for feed in feeds):
        return feeds
    old = next((feed for feed in feeds if feed["account"] == key), None)
    rest = [feed for feed in feeds if feed is not old and (feed["service"], feed["id"]) != (service, account_id)]
    if key is None:
        return rest
    fresh = {"service": service, "id": account_id, "account": key, "on": False, "start": "", "flip": False, "flip_balance": False}
    return [*rest, {**(old or fresh), "id": account_id}]


def match() -> None:
    """Ask which account at the services is which of yours. Saved at the end, all at once."""
    if config.ACCOUNTS_SOURCE == config.ACCOUNTS_EXAMPLE:
        raise FeedError("There is no accounts.toml in the data folder yet: set up your accounts on the page first.")
    settings = read_settings()
    services = [service for service in SERVICES if settings[service]]
    if not services:
        raise FeedError("No service is connected yet: run feeds.py connect simplefin or feeds.py connect snaptrade.")
    print("This screen shows account names: it is for you only.")
    for service in services:
        keys = [key for key, spec in config.ACCOUNTS.items() if (spec["institution"] == "fidelity") == (service == "snaptrade")]
        listed = LISTED[service](settings)
        live = {account_id for account_id, _, alive in listed if alive}
        print(f"\nYour accounts for {SERVICES[service]}:")
        for place, key in enumerate(keys, start=1):
            print(f"  {place}. {name_of(key)}")
        if not listed:
            print(f"  {SERVICES[service]} sees no account yet. Connect the bank on its own page, then run feeds.py match again.")
        for account_id, words, _ in listed:
            now = next((feed["account"] for feed in settings["feed"] if (feed["service"], feed["id"]) == (service, account_id)), None)
            prompt = f"{words}: " + (f"now {name_of(now)}. Enter keeps it, 0 leaves it out, or a number: " if now else
                                     "number, or Enter to leave it out: ")
            while True:
                try:
                    typed = input(prompt).strip()
                except EOFError:
                    raise FeedError("Stopped. Nothing was saved.") from None
                if not typed or (typed == "0" and now):
                    key = now if not typed else None
                elif typed.isdecimal() and 1 <= int(typed) <= len(keys):
                    key = keys[int(typed) - 1]
                    if taken_by(settings["feed"], service, live, account_id, key):
                        print("  That one already has another account. Leave that out first, or choose again.")
                        continue
                else:
                    print(f"  Type a number from 1 to {len(keys)}, or press Enter.")
                    continue
                if key or now:
                    settings["feed"] = matched(settings["feed"], service, account_id, key)
                break
    save_settings(settings)
    print(f"\nSaved: {len(settings['feed'])} matched. Next: feeds.py compare")


def switch(on: bool, keys: list[str], today: date | None = None) -> None:
    """Switch accounts on or off, all of them without `keys`. One that goes on starts a week before the last
    transaction the page has for it, so its feed takes over where the files end."""
    today = today or date.today()
    settings = read_settings()
    if unknown := [key for key in keys if key not in [feed["account"] for feed in settings["feed"]]]:
        raise FeedError(f"not matched to an account at a service: {', '.join(unknown)}. Run feeds.py match.")
    if not settings["feed"]:
        raise FeedError("no account is matched yet: run feeds.py match.")
    status = status_to_change()
    for feed in settings["feed"]:
        if (keys and feed["account"] not in keys) or feed["on"] == on:
            continue
        feed["on"] = on
        words, state = "off", status["services"].setdefault(feed["service"], {})
        state["problems"] = [problem for problem in state.get("problems", []) if problem.get("account") != feed["account"]]
        if on:
            [(last,)] = from_database("SELECT MAX(date) FROM transactions WHERE account = ?", (feed["account"],)) or [(None,)]
            start = date.fromisoformat(last) - timedelta(days=START_BEFORE_DAYS) if last else today - timedelta(days=90)
            feed["start"] = start.isoformat()
            status["accounts"].get(feed["account"], {}).pop("gap", None)
            words = f"on, from {day_words(start)}"
            if last and start < today - timedelta(days=MOST_DAYS):
                words += ". The service is asked for 90 days at most: import a file by hand for the days before"
            state |= {"on": datetime.now().isoformat(timespec="seconds"), "tries": 0}  # so it is due today
        print(f"{name_of(feed['account'])}: {words}")
    save_settings(settings)
    save_status(status)
    count = sum(feed["on"] for feed in settings["feed"])
    print(f"{count} of {len(settings['feed'])} matched accounts are on.")


# ---------------------------------------------------------------- comparing with what the page holds


def from_database(sql: str, values: tuple = ()) -> list[tuple]:
    """Rows of finance.db, opened so that it can't be written; [] when there is none yet."""
    if not config.DB_PATH.exists():
        return []
    try:
        with closing(sqlite3.connect(f"{config.DB_PATH.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as connection:
            return connection.execute(sql, values).fetchall()
    except sqlite3.Error as error:
        raise FeedError(f"finance.db can't be read ({type(error).__name__}).") from None


def labels() -> dict[str, str]:
    """Each account by its kind and a number, which says nothing about whose it is: "retirement 1 (401k)"."""
    seen: Counter[str] = Counter()
    found = {}
    for key, spec in config.ACCOUNTS.items():
        kind = "checking" if spec["kind"] == "cash" else spec["kind"]
        seen[kind] += 1
        found[key] = f"{kind} {seen[kind]}" + (f" ({spec['cap_key']})" if spec["kind"] == "retirement" and spec["cap_key"] else "")
    return found


def stored_rows(key: str) -> list[dict]:
    """The transactions the page has for an account from files, so without those only a feed brought."""
    fed = from_database("SELECT 1 FROM sqlite_master WHERE name = 'feed_rows'")
    only_fed = " AND id NOT IN (SELECT id FROM feed_rows WHERE file_id IS NULL)" if fed else ""
    marks, _ = categorize.move_choices()
    return [{"date": date.fromisoformat(day), "amount": Decimal(str(amount)).quantize(CENT), "description": description,
             "category": subcategory or category, "marked": row_id in marks}
            for row_id, day, amount, description, category, subcategory in from_database(
                f"SELECT id, date, amount, description, category, subcategory FROM transactions WHERE account = ?{only_fed}", (key,))]


def pairs(theirs: list[dict], ours: list[dict], turned: bool = False) -> list[tuple[dict, dict]]:
    """The rows that are the same in both: equal to the cent (or its opposite), at most load.FEED_WINDOW_DAYS apart, one to
    one, the nearest days first."""
    by_amount: dict[Decimal, list[int]] = {}
    for place, row in enumerate(ours):
        by_amount.setdefault(row["amount"], []).append(place)
    options = sorted((abs((row["date"] - ours[other]["date"]).days), place, other) for place, row in enumerate(theirs)
                     for other in by_amount.get((-row["amount"] if turned else row["amount"]).quantize(CENT), []))
    used_theirs: set[int] = set()
    used_ours: set[int] = set()
    found = []
    for apart, place, other in options:
        if apart <= load.FEED_WINDOW_DAYS and place not in used_theirs and other not in used_ours:
            used_theirs.add(place)
            used_ours.add(other)
            found.append((theirs[place], ours[other]))
    return found


def same_category(key: str, row: dict, stored: dict, rules: list[dict]) -> bool:
    """Whether the rules would sort a row as they did, given the service's description in place of the bank's. A
    transfer is found by its words too, so it is the same when it still fits every pair it fitted, or, when it
    fitted none, when its words would still find it (categorize.move_sign). What you chose for a row by hand
    stays, whatever its words."""
    if stored.get("marked"):
        return True
    new = {"account": key, "amount": float(stored["amount"]), "description": row["description"]}
    old = {**new, "description": stored["description"]}
    found, fitted = None, False
    if categorize.takes_pass_1(new):
        found = categorize.investment_category(new["description"], config.ACCOUNTS[key]["cap_key"])
    if stored["category"] == "transfer" and found in (None, "retirement"):
        for pair in config.TRANSFER_PAIRS:
            if key in pair["accounts"]:
                hint = load.normalize(pair["hints"].get(key, ""))
                fidelity = all(config.ACCOUNTS[each]["institution"] == "fidelity" for each in pair["accounts"])
                if categorize.fits_side(old, hint, fidelity):
                    fitted = True
                    if not categorize.fits_side(new, hint, fidelity):
                        return False
        if fitted or found:
            return True
        was, now = (categorize.move_sign(row, categorize.rule_category(row, rules)) for row in (old, new))
        return now == was or now == "rule" or (was != "rule" and now in ("hint", "words"))
    category = found or categorize.rule_category(new, rules)
    if category == "uncategorized" and categorize.unexplained_deposit(new):
        category = config.UNSORTED
    return category == stored["category"]


def close(first: Decimal, second: Decimal) -> bool:
    """Within 5% of the second, and so of the same sign."""
    return abs(first - second) <= abs(second) * Decimal("0.05")


def page_balance(key: str, day: date) -> Decimal | None:
    """A bank account's or card's balance on a day as the page has it from files: its last reading and the
    transactions since."""
    found = from_database("SELECT as_of, balance FROM balances WHERE account = ? AND as_of <= ? AND source <> 'simplefin'"
                          " ORDER BY as_of DESC LIMIT 1", (key, day.isoformat()))
    if not found:
        return None
    as_of, balance = found[0]
    since = [row["amount"] for row in stored_rows(key) if date.fromisoformat(as_of) < row["date"] <= day]
    return Decimal(str(balance)).quantize(CENT) + sum(since, Decimal(0))


def compare_rows(label: str, feed: dict, rows: list[dict], rules: list[dict]) -> list[str]:
    """How one account's rows at the service fit those from files. Turns `flip` when they fit only turned round."""
    ours = stored_rows(feed["account"])
    if not rows or not ours:
        where = "at the service" if not rows else "in the files"
        return [f"{label}: no transactions {where} to compare"]
    first = max(min(row["date"] for row in rows), min(row["date"] for row in ours))
    last = min(max(row["date"] for row in rows), max(row["date"] for row in ours))
    if first > last:
        return [f"{label}: the service and the files have no day in common"]

    def within(row: dict) -> bool:
        return first <= row["date"] <= last

    straight, turned = (pairs(rows, ours, way) for way in (False, True))
    lines = []
    if len(turned) >= 5 and len(turned) >= 5 * len(straight):
        feed["flip"] = not feed["flip"]
        lines.append(f"{label}: the signs were the wrong way round ({len(turned)} rows match turned round, {len(straight)} "
                     "as they are). Put right: flip is now " + ("true" if feed["flip"] else "false"))
        straight, turned = turned, straight
    both = [pair for pair in straight if within(pair[0]) or within(pair[1])]
    theirs, mine = ({id(pair[side]) for pair in straight} for side in (0, 1))
    alone = sum(within(row) and id(row) not in theirs for row in rows)
    missed = sum(within(row) and id(row) not in mine for row in ours)
    lines.append(f"{label}: {(last - first).days + 1} days in both. {len(both)} rows in both, {alone} only at the service, "
                 f"{missed} only in the files")
    left = pairs([row for row in rows if id(row) not in theirs], [row for row in ours if id(row) not in mine], turned=True)
    lines.append(f"{label}: {len(left)} of the others match with the sign turned round")
    if both:
        apart = max(abs((one["date"] - other["date"]).days) for one, other in both)
        same = sum(same_category(feed["account"], one, other, rules) for one, other in both)
        lines.append(f"{label}: matched rows are at most {apart} days apart, and {same} of {len(both)} get the same category")
    return lines


def compare_balance(label: str, feed: dict, balance: tuple[date, Decimal] | None) -> list[str]:
    """Whether the service's balance is the page's. Turns `flip_balance` when only its sign is wrong."""
    ours = page_balance(feed["account"], balance[0]) if balance else None
    if balance is None or ours is None:
        return [f"{label}: no balance {'at the service' if balance is None else 'on the page'} to compare"]
    if ours and close(-balance[1], ours):
        feed["flip_balance"] = not feed["flip_balance"]
        return [f"{label}: the balance had the wrong sign. Put right: flip_balance is now "
                + ("true" if feed["flip_balance"] else "false")]
    sign = "the same" if (balance[1] < 0) == (ours < 0) or 0 in (balance[1], ours) else "the other"
    return [f"{label}: the balance has {sign} sign and is {'' if close(balance[1], ours) else 'not '}within 5% of the page's"]


def compare_holdings(label: str, key: str, holding: dict) -> list[str]:
    """How an account's positions at SnapTrade fit those of the newest positions day the page has."""
    if holding["net"] is None:
        lines = [f"{label}: SnapTrade gives no total"]
    else:
        value = sum((entry["value"] for entry in holding["positions"] if entry["value"] is not None), Decimal(0))
        ways = {"positions alone": value, "positions and cash": value + (holding["cash"] or 0)}
        adds = [way for way, total in ways.items() if abs(total - holding["net"]) <= Decimal("0.05")]
        lines = [f"{label}: the total is that of {' and also of '.join(adds) or 'neither the positions nor positions and cash'}"]
    without = sum(not desk_send.TICKER.fullmatch(entry["symbol"]) for entry in holding["positions"])
    unpriced = sum(entry["value"] is None for entry in holding["positions"])
    lines.append(f"{label}: {len(holding['positions'])} holdings at the service, {without} without a ticker, {unpriced} without a price")
    stored = from_database("SELECT symbol, description, quantity, value, cost_basis FROM holdings WHERE account = ? AND as_of ="
                           " (SELECT MAX(as_of) FROM holdings WHERE account = ?)", (key, key))
    if not stored:
        return [*lines, f"{label}: no positions on the page to compare"]
    left = [dict(zip(("symbol", "description", "units", "value", "cost"), row)) for row in stored]
    both = []
    for entry in holding["positions"]:
        for field in ("symbol", "description"):
            words = load.normalize(entry[field])
            other = next((row for row in left if words and load.normalize(row[field]) == words), None)
            if other:
                left.remove(other)
                both.append((entry, other))
                break

    def agree(field: str, near) -> str:
        known = [(entry[field], Decimal(str(row[field]))) for entry, row in both if entry[field] is not None and row[field] is not None]
        return f"{sum(near(*pair) for pair in known)} of {len(known)}"

    return [*lines, f"{label}: {len(both)} holdings in both, {len(holding['positions']) - len(both)} only at the service, "
            f"{len(left)} only in the last positions file",
            f"{label}: same quantity {agree('units', lambda one, other: abs(one - other) <= Decimal('0.001'))}, value within 5% "
            f"{agree('value', close)}, cost basis within 5% {agree('cost', close)}"]


def compare(now: datetime | None = None) -> None:
    """Fetch what is matched and hold it against the page's data. Prints counts and labels alone, and writes
    nothing but a sign to turn in feeds.toml."""
    now = now or datetime.now()
    settings = read_settings()
    if not settings["feed"]:
        raise FeedError("no account is matched yet: run feeds.py match.")
    names = labels()
    try:
        rules = categorize.read_rules(config.RULES_PATH if config.RULES_PATH.exists() else categorize.RULES_EXAMPLE)
    except (categorize.RulesError, OSError):
        raise FeedError("rules.csv can't be used: open the page, which says what is wrong with it.") from None
    before = [dict(feed) for feed in settings["feed"]]
    for service, name in SERVICES.items():
        feeds = [feed for feed in settings["feed"] if feed["service"] == service and feed["account"] in config.ACCOUNTS]
        if not feeds:
            if settings[service]:  # else a service with a key and nothing to compare would go by without a word
                print(f"{name}: connected, but none of its accounts is matched to one of yours. Run feeds.py match.")
            continue
        since = {feed["account"]: now.date() - timedelta(days=MOST_DAYS) for feed in feeds}
        try:
            reading = ask(service, settings, feeds, since, now)
        except FeedError as error:
            print(f"{name}: {error}")
            continue
        for problem in reading["problems"]:
            print(f"{name}: {problem_text(problem, lambda key: names.get(key, 'an account'))}")
        for feed in feeds:
            key = feed["account"]
            if key in reading["accounts"]:
                lines = compare_rows(names[key], feed, reading["accounts"][key]["rows"], rules)
                lines += (compare_holdings(names[key], key, reading["held"][key]) if service == "snaptrade" else
                          compare_balance(names[key], feed, reading["accounts"][key]["balance"]))
                print(*lines, sep="\n")
    if settings["feed"] != before:
        save_settings(settings)


# ---------------------------------------------------------------- the command line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bring bank data into the page's inbox through SimpleFIN and SnapTrade.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("connect", help="take a service's key, without showing it").add_argument("service", choices=SERVICES)
    commands.add_parser("match", help="say which account there is which of yours")
    commands.add_parser("compare", help="hold the services against what the page has: no names, no amounts")
    for word in ("on", "off"):
        commands.add_parser(word, help=f"switch accounts {word}").add_argument("accounts", nargs="*", help="account keys; all without")
    commands.add_parser("fetch", help="fetch once, now")
    commands.add_parser("run", help="fetch every morning, for ever")
    commands.add_parser("status", help="how the feeds are doing")
    given = parser.parse_args(argv)
    try:
        if given.command == "connect":
            connect(given.service)
        elif given.command in ("on", "off"):
            switch(given.command == "on", given.accounts)
        elif given.command == "status":
            for state, text in status_lines() or [("ok", "Bank feeds aren't set up: run feeds.py connect simplefin or snaptrade.")]:
                print(f"{'Problem: ' if state == 'problem' else ''}{text}")
        elif given.command == "fetch":
            return 0 if fetch() else 1
        else:
            {"match": match, "compare": compare, "run": run}[given.command]()
    except FeedError as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    except Exception as error:  # noqa: BLE001: a traceback could quote a key or an amount
        print(f"Something went wrong ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
