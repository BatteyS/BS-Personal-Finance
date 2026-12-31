"""The bank feeds' fetcher (feeds.py): both services' answers, the files it puts in the inbox, the daily
rounds, and what it may never show. Every answer, key, name and amount is made up, and nothing here
reaches the network. See docs/spec.md, Bank feeds."""

import base64
import csv
import http.server
import io
import json
import signal
import sqlite3
import stat
import sys
import threading
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import pytest

import actions
import categorize
import config
import db
import desk_send
import export_public
import feeds
import load
import queries

REAL_OPEN_URL = feeds.open_url  # before conftest takes it away
NOW = datetime(2026, 11, 20, 6, 30)
TODAY = NOW.date()
ACCESS = "https://someuser:s3cretpass" + "@beta-bridge.simplefin.org/simplefin"
SECRETS = ("someuser", "s3cretpass", "MY-CLIENT", "MY-CONSUMER-KEY")
PRIVATE = (*SECRETS, "https://", "GROCER", "BIG STORE", "23.10", "412.80", "25000", "Visa", "0042")


def stamp(day: str, hour: int = 12) -> int:
    return feeds.epoch(date.fromisoformat(day)) + hour * 3600


def local(day: str, hour: int = 6) -> int:
    """A moment by this machine's clock, as SimpleFIN writes it."""
    return int(datetime.combine(date.fromisoformat(day), datetime.min.time().replace(hour=hour)).timestamp())


def feed(account: str, service: str = "simplefin", **more) -> dict:
    return {"service": service, "id": f"id-{account}", "account": account, "on": True, "start": "2026-11-01",
            "flip": False, "flip_balance": False, **more}


def settings(*entries: dict, simplefin: bool = True, snaptrade: bool = True) -> dict:
    """Write feeds.toml with made-up keys and these accounts."""
    kept = {"simplefin": {"access_url": ACCESS} if simplefin else {},
            "snaptrade": {"client_id": "MY-CLIENT", "consumer_key": "MY-CONSUMER-KEY"} if snaptrade else {},
            "feed": list(entries)}
    feeds.save_settings(kept)
    return kept


class Answer(io.BytesIO):
    """What urlopen gives: bytes to read, in a with block."""


class Services:
    """Both services: answers by path, and every request that was made."""

    def __init__(self):
        self.answers: dict[str, object] = {}
        self.asked: list[Request] = []

    def __call__(self, request: Request) -> Answer:
        self.asked.append(request)
        answer = self.answers[urlsplit(request.full_url).path]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        return Answer(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    def paths(self) -> list[str]:
        return [urlsplit(request.full_url).path for request in self.asked]


def http_error(code: int) -> HTTPError:
    return HTTPError(ACCESS, code, "no", {}, io.BytesIO(b"someuser"))


@pytest.fixture
def services(monkeypatch) -> Services:
    """SimpleFIN with a card and a checking account, SnapTrade with a Roth IRA and a brokerage account."""
    found = Services()
    found.answers["/simplefin/accounts"] = {
        "errlist": [], "connections": [{"conn_id": "C1", "name": "My Bank"}, {"conn_id": "C2", "name": "My Card"}],
        "accounts": [
            {"id": "id-amex", "name": "Visa 0042", "conn_id": "C2", "currency": "USD", "balance": "-412.80",
             "balance-date": local("2026-11-20"), "transactions": [
                 {"id": "T1", "posted": stamp("2026-11-18"), "transacted_at": stamp("2026-11-16"), "amount": "-23.10",
                  "description": "GROCER  1133"},
                 {"id": "T2", "posted": 0, "transacted_at": stamp("2026-11-19"), "amount": "-5.00", "description": "HOLD"},
                 {"id": "T3", "posted": stamp("2026-11-19"), "amount": "-7.00", "description": "HOLD TOO", "pending": True}]},
            {"id": "id-bofa_checking", "name": "Checking 0042", "conn_id": "C1", "currency": "", "balance": "1000.5",
             "balance-date": stamp("2026-11-25"), "transactions": [
                 {"id": "T1", "posted": stamp("2026-11-17", 23), "transacted_at": stamp("2026-11-15"), "amount": "-05.50",
                  "description": 'A "QUOTED", NAME'}]},
        ]}
    connection = {"id": "K1", "disabled": False, "brokerage": {"slug": "FIDELITY", "name": "Fidelity"}}
    found.answers["/authorizations"] = [connection]
    found.answers["/accounts/all"] = {"results": [
        {"id": f"id-{key}", "connection_id": "K1", "display_name": name, "masked_account_number": "****0042", "status": "open",
         "sync_status": {"transactions": {"initial_sync_completed": True, "last_successful_sync": "2026-11-19"}}}
        for key, name in (("fidelity_roth", "Roth IRA"), ("fidelity_brokerage", "Individual"))]}
    for key in ("fidelity_roth", "fidelity_brokerage"):
        found.answers[f"/accounts/id-{key}/balances/v2"] = {
            "net_value": {"amount": "25000.00", "currency": "USD"}, "cash": [{"currency": "USD", "amount": "3500.00"}],
            "data_freshness": {"as_of": "2026-11-20T11:02:10Z"}}
        found.answers[f"/accounts/id-{key}/positions/all"] = {
            "results": [position("FXAIX", "100", "215", "180.25"), position("SPAXX", "3500", "1", None, cash_equivalent=True)],
            "data_freshness": {"as_of": "2026-11-20T11:02:10Z"}}
        found.answers[f"/accounts/id-{key}/transactions"] = pages([])
    monkeypatch.setattr(feeds, "open_url", found)
    return found


def position(symbol: str, units: str | None, price: str | None, cost: str | None, **more) -> dict:
    return {"instrument": {"kind": "mutualfund", "id": f"i-{symbol}", "symbol": symbol, "description": f"{symbol} FUND"},
            "units": units, "price": price, "cost_basis": cost, "currency": "USD", "cash_equivalent": False, **more}


def bought(**more) -> dict:
    return {"transaction_id": None, "type": "BUY", "date": "2026-11-18T00:00:00Z", "description": "BIG FUND",
            "instrument": {"symbol": "FXAIX"}, "amount": "-430", "price": "215", "units": "2", **more}


def pages(rows: list[dict]):
    """A transactions answer that pages, newest first, as the request asks."""
    def answer(request: Request) -> dict:
        query = parse_qs(urlsplit(request.full_url).query)
        offset, limit = int(query["offset"][0]), int(query["limit"][0])
        return {"data": rows[offset:offset + limit], "pagination": {"offset": offset, "limit": limit, "total": len(rows)}}
    return answer


def inbox() -> dict[str, list[dict]]:
    """The inbox's files, each as its rows by column."""
    if not config.INBOX_DIR.exists():
        return {}
    return {path.name: list(csv.DictReader(io.StringIO(path.read_text()))) for path in sorted(config.INBOX_DIR.iterdir())}


def state(service: str) -> dict:
    return feeds.read_status()["services"][service]


def problems() -> list[str]:
    return [text for kind, text in feeds.lines_at(NOW) if kind == "problem"]


def no_secrets(text: str, words: tuple = PRIVATE) -> None:
    for word in words:
        assert word not in text


# ---------------------------------------------------------------- settings and the status


def test_settings_are_kept_whole_and_for_their_owner_alone():
    written = settings(feed("amex", start="2026-10-01", flip=True))
    assert feeds.read_settings() == written
    if sys.platform != "win32":
        assert stat.S_IMODE(feeds.SETTINGS_PATH.stat().st_mode) == 0o600
    assert [path.name for path in feeds.SETTINGS_PATH.parent.iterdir() if "feeds" in path.name] == ["feeds.toml"]


@pytest.mark.parametrize("text", [
    "[simplefin]\naccess_url = s3cretpass", "[simplefin]\naccess_url = 5", "feed = 1", "[[feed]]\nservice = 'other'",
    "[[feed]]\nservice='simplefin'\nid='a'\naccount='amex'\nstart='soon'",
    "[[feed]]\nservice='simplefin'\nid='a'\naccount='amex'\non='yes'",
    "[[feed]]\nservice='simplefin'\nid='a'\naccount='amex'\n[[feed]]\nservice='simplefin'\nid='b'\naccount='amex'"])
def test_a_feeds_toml_that_cant_be_used_is_a_problem_line_without_its_contents(text):
    feeds.SETTINGS_PATH.write_text(text)
    [(kind, words)] = feeds.status_lines()
    assert kind == "problem" and "feeds" in words and "s3cretpass" not in words


def test_status_says_nothing_until_the_feeds_are_set_up():
    assert feeds.status_lines() == []


def test_status_lines_never_raise(monkeypatch):
    settings(feed("amex"))
    feeds.STATUS_PATH.write_text("{half")
    assert feeds.status_lines()[0][0] == "problem"
    feeds.STATUS_PATH.write_text('{"services": {"simplefin": {"good": "someday"}}, "accounts": {}}')
    assert feeds.status_lines()[0][0] == "problem"
    feeds.SETTINGS_PATH.unlink()
    feeds.SETTINGS_PATH.mkdir()
    assert feeds.status_lines()[0][0] == "problem"


def test_status_puts_problems_first_and_then_one_good_line():
    settings(feed("amex"), feed("fidelity_roth", "snaptrade"), feed("bofa_checking", on=False))
    feeds.save_status({"services": {
        "simplefin": {"good": "2026-11-16T06:12:00", "problems": [
            {"text": "{account} needs it.", "account": "amex"}]},
        "snaptrade": {"good": "2026-11-20T06:12:00", "problems": []}},
        "accounts": {"amex": {"day": "2026-11-16"}, "fidelity_roth": {"day": "2026-11-13"}}})
    lines = feeds.lines_at(NOW)
    assert [kind for kind, _ in lines] == ["problem"] * 3 + ["ok"]
    assert lines[0][1] == "Amex needs it."
    assert "Nothing has come from SimpleFIN since Nov 16" in lines[1][1]
    assert "Roth IRA: SnapTrade has nothing newer than Nov 13" in lines[2][1]
    assert lines[3][1] == "Bank feeds, last good fetch: SimpleFIN Nov 16, 06:12; SnapTrade Nov 20, 06:12."


def test_feeds_that_never_fetched_become_a_problem_after_three_days():
    settings(feed("amex"))
    feeds.save_status({"services": {"simplefin": {"on": "2026-11-19T08:00:00"}}, "accounts": {}})
    assert feeds.lines_at(NOW) == [("ok", "Bank feeds are on. No fetch has worked yet.")]
    assert feeds.lines_at(NOW + timedelta(days=3))[0][0] == "problem"


# ---------------------------------------------------------------- the network


@pytest.mark.parametrize("path, body, expected", [
    ("/symbols", {"substring": "AAPL"}, "TIrAXRIywVDtud68tti2kh1fDmzi/2aNdmhABjvabMw="),
    ("/accounts/all", None, "Od3Oa3stGTbYkQ+Ex4yeuqIf/1l5v9F6pEUVy5jPRts="),
    ("/snapTrade/login", {"broker": "FIDELITY", "connectionType": "read"}, "1iQsgsTIJ/O9tzBSNqKN6L7DsN1EI6Dazp4Hlf9tRuE="),
])
def test_the_signature_is_snaptrades(path, body, expected):
    query = "clientId=YOUR_CLIENT_ID&timestamp=1715123456"
    assert feeds.signature("YOUR_CONSUMER_KEY", path, query, body) == expected


def test_a_signed_request_signs_the_query_it_sends(services):
    feeds.snaptrade_rows(settings(), "id-fidelity_roth", date(2026, 11, 1), TODAY)
    [request] = services.asked
    parts = urlsplit(request.full_url)
    assert (parts.scheme, parts.hostname) == ("https", "api.snaptrade.com")
    assert "startDate=2026-11-01&endDate=2026-11-20&offset=0&limit=1000" in parts.query
    assert request.get_header("Signature") == feeds.signature("MY-CONSUMER-KEY", parts.path, parts.query)
    assert "MY-CONSUMER-KEY" not in request.full_url and "userId" not in request.full_url


def test_simplefin_gets_its_credentials_in_a_header_and_a_window_of_at_most_90_days(services):
    feeds.ask_simplefin(settings(), TODAY - timedelta(days=feeds.MOST_DAYS), TODAY)
    [request] = services.asked
    query = parse_qs(urlsplit(request.full_url).query)
    assert request.full_url.startswith("https://beta-bridge.simplefin.org/simplefin/accounts?version=2")
    assert request.get_header("Authorization") == "Basic " + base64.b64encode(b"someuser:s3cretpass").decode()
    assert request.get_header("User-agent") == "finance-tracker/1.0"
    assert int(query["end-date"][0]) - int(query["start-date"][0]) == 90 * 86400


@pytest.mark.parametrize("address", [
    "http://u:p AT beta-bridge.simplefin.org/simplefin", "https://u:p AT simplefin.org.example.com/x", "https://u:p AT notsimplefin.org/x",
    "https://u:p AT example.com/simplefin.org", "https://beta-bridge.simplefin.org/simplefin", "https://u:p AT simplefin.org:8443/x",
    "https://u:p AT [bad", ""])
def test_only_simplefins_own_https_addresses_are_asked(address, services):
    address = address.replace(" AT ", "@")  # written so that the check of shared files doesn't take it for an email
    with pytest.raises(feeds.FeedError) as error:
        feeds.ask_simplefin({"simplefin": {"access_url": address}})
    assert not services.asked and (not address or address not in str(error.value))


def test_the_host_that_only_redirects_is_asked_at_its_new_name():
    moved, plain = (text.replace(" AT ", "@") for text in (
        "https://u:p AT bridge.simplefin.org/simplefin", "https://u:p%2F AT simplefin.org/a/"))
    assert feeds.simplefin_url(moved)[0] == "https://beta-bridge.simplefin.org/simplefin"
    assert feeds.simplefin_url(plain)[1] == "Basic " + base64.b64encode(b"u:p/").decode()


def test_a_redirect_is_not_followed():
    """Against a server on this machine: the second address is never asked."""
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(HTTPError) as error:
            REAL_OPEN_URL(Request(f"http://127.0.0.1:{server.server_port}/first", headers={"Authorization": "Basic x"}))
        error.value.close()
        assert error.value.code == 302 and asked == ["/first"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("failure, words", [
    (http_error(302), "HTTP 302"), (http_error(402), "HTTP 402"), (http_error(403), "HTTP 403"), (http_error(429), "HTTP 429"),
    (http_error(503), "HTTP 503"), (URLError(f"no way to {ACCESS}"), "didn't answer"), (TimeoutError(ACCESS), "didn't answer"),
    (ValueError(ACCESS), "didn't answer"), (b"<html>s3cretpass", "can't read"), (b"[]", "can't read"),
    ({"accounts": [{"id": "id-amex", "transactions": 5}]}, "can't read")])
def test_a_failure_names_the_service_and_status_and_nothing_else(failure, words, services, capsys):
    settings(feed("amex"))
    services.answers["/simplefin/accounts"] = failure
    assert not feeds.fetch(NOW)
    said = capsys.readouterr().out + feeds.STATUS_PATH.read_text() + str(feeds.lines_at(NOW))
    assert "SimpleFIN" in said and words in said
    no_secrets(said)
    assert not inbox() and "good" not in state("simplefin")


def test_an_answer_has_a_size_limit(services, monkeypatch):
    monkeypatch.setattr(feeds, "MOST_BYTES", 100)
    services.answers["/simplefin/accounts"] = b"x" * 200
    with pytest.raises(feeds.FeedError, match="too long"):
        feeds.ask_simplefin(settings())


def test_plain_http_is_never_asked(services):
    with pytest.raises(feeds.FeedError):
        feeds.send("snaptrade", Request("http://api.snaptrade.com/x"))
    assert not services.asked


# ---------------------------------------------------------------- SimpleFIN's rows


def test_simplefin_rows_become_a_file_for_each_account(services):
    settings(feed("amex"), feed("bofa_checking", start="2026-11-10"))
    assert feeds.fetch(NOW)
    files = inbox()
    assert list(files) == ["feed-amex-20261120-063000.csv", "feed-bofa_checking-20261120-063000.csv"]
    amex, checking = files.values()
    assert list(amex[0]) == feeds.HEADER
    # Posted rows alone; the card's takes the day it was bought. Its balance goes back to the day by which every charge
    # has surely posted, without the charge made since.
    assert [tuple(row.values()) for row in amex] == [
        ("simplefin", "amex", "T1", "2026-11-16", "-23.10", "GROCER 1133", "", "2026-11-01"),
        ("simplefin", "amex", "", "2026-11-15", "", "", "-389.70", "2026-11-01")]
    # Checking takes the day it was posted, in UTC, and a balance from a day ahead counts as this morning's: yesterday's end.
    assert [tuple(row.values()) for row in checking] == [
        ("simplefin", "bofa_checking", "T1", "2026-11-17", "-5.50", 'A "QUOTED", NAME', "", "2026-11-10"),
        ("simplefin", "bofa_checking", "", "2026-11-19", "", "", "1000.50", "2026-11-10")]
    assert not [path for path in config.INBOX_DIR.iterdir() if path.name.startswith(".")]
    accounts = feeds.read_status()["accounts"]
    assert accounts["amex"] == {"day": "2026-11-20", "row": "2026-11-16", "gap": None, "whole": "2026-11-20"}
    assert accounts["bofa_checking"]["day"] == "2026-11-17"  # a balance-date ahead of the clock says nothing


def test_the_page_imports_a_fetch_and_the_next_one_adds_nothing(services):
    """From both services' answers through the inbox to the database, twice."""
    services.answers["/accounts/id-fidelity_roth/transactions"] = pages([bought(), bought()])
    settings(feed("amex"), feed("bofa_checking"), feed("fidelity_roth", "snaptrade"))
    for hours, new in ((0, 4), (4, 0)):
        assert feeds.fetch(NOW + timedelta(hours=hours))
        waiting = {path.name for path in config.INBOX_DIR.iterdir()}
        results = actions.import_inbox(settled=waiting)["results"]
        assert len(results) == 4 and not [result for result in results if "error" in result]
        assert sum(result["rows_new"] for result in results if "feed" in result) == new


def test_flips_turn_the_signs_but_not_a_made_id(services):
    account = services.answers["/simplefin/accounts"]["accounts"][0]
    account["transactions"][0]["id"] = None
    wanted = [feed("amex")]
    plain = feeds.read_simplefin(settings(), wanted, {"amex": date(2026, 11, 1)}, NOW)["accounts"]["amex"]
    turned = feeds.read_simplefin(settings(), [{**wanted[0], "flip": True, "flip_balance": True}], {"amex": date(2026, 11, 1)},
                                  NOW)["accounts"]["amex"]
    assert (plain["rows"][0]["amount"], turned["rows"][0]["amount"]) == (Decimal("-23.10"), Decimal("23.10"))
    assert (plain["balance"][1], turned["balance"][1]) == (Decimal("-389.70"), Decimal("389.70"))
    assert plain["rows"][0]["id"] == turned["rows"][0]["id"] != ""


def test_rows_from_before_an_accounts_own_start_stay_out(services):
    settings(feed("amex", start="2026-11-19"), feed("bofa_checking"))
    feeds.fetch(NOW)
    # nor is there a balance: the rows to take off it weren't all asked for
    assert list(inbox()) == ["feed-bofa_checking-20261120-063000.csv"]


@pytest.mark.parametrize("error, words", [
    ({"code": "con.auth", "msg": "GROCER s3cretpass", "conn_id": "C2"}, "Amex needs a new sign-in at SimpleFIN"),
    ({"code": "act.failed", "msg": "GROCER", "account_id": "id-amex"}, "Amex didn't come whole"),
    ({"code": "gen.api", "msg": "GROCER"}, "A bank didn't come whole"),
    ({"code": "gen.auth", "msg": "GROCER"}, "doesn't accept the key"),
])
def test_simplefins_errors_come_with_http_200_and_are_said_in_our_words(error, words, services, capsys):
    settings(feed("amex"))
    services.answers["/simplefin/accounts"]["errlist"] = [error]
    assert not feeds.fetch(NOW)
    assert any(words in line for line in problems())
    no_secrets(capsys.readouterr().out + feeds.STATUS_PATH.read_text())
    assert state("simplefin")["failed"]


def test_an_error_of_an_account_not_used_here_is_no_problem(services):
    settings(feed("amex"))
    services.answers["/simplefin/accounts"]["errlist"] = [
        {"code": "con.auth", "msg": "", "conn_id": "C1"}, {"code": "gen.api", "msg": "Requested date range exceeds limit"}]
    assert feeds.fetch(NOW) and not problems()


@pytest.mark.parametrize("extra", [
    {"errlist": [{"code": "gen.", "msg": "You are over the rate limit"}]}, {"errors": ["Too many requests today"]},
    {"x-api-message": ["Your token will be disabled if this goes on"]}])
def test_a_warning_about_asking_too_often_ends_the_day(extra, services):
    settings(feed("amex"))
    services.answers["/simplefin/accounts"] |= extra
    feeds.fetch(NOW)
    assert "asked too often" in problems()[0] and len(inbox()) == 1  # what came counts
    assert not feeds.is_due(state("simplefin"), NOW.replace(hour=23), 0)
    assert feeds.is_due(state("simplefin"), NOW + timedelta(days=1), 0)


def test_a_gone_account_an_unread_amount_and_another_currency_are_said(services):
    settings(feed("amex"), feed("bofa_checking", id="old-id"))
    account = services.answers["/simplefin/accounts"]["accounts"][0]
    account["transactions"][0]["amount"] = "lots"
    feeds.fetch(NOW)
    assert any("BofA checking isn't at SimpleFIN any more" in line and "match" in line for line in problems())
    assert any("Amex has a row at SimpleFIN whose amount this app can't read" in line for line in problems())
    assert "whole" not in feeds.read_status()["accounts"]["amex"]
    account["currency"] = "CAD"
    feeds.fetch(NOW)
    assert any("Amex isn't in US dollars" in line for line in problems())


# ---------------------------------------------------------------- SnapTrade's rows


def read_roth(services: Services, rows: list[dict], **more) -> list[dict]:
    services.answers["/accounts/id-fidelity_roth/transactions"] = pages(rows)
    reading = feeds.read_snaptrade(settings(), [feed("fidelity_roth", "snaptrade", **more)],
                                   {"fidelity_roth": date(2026, 11, 1)}, NOW)
    return reading["accounts"]["fidelity_roth"]["rows"]


def test_snaptrade_pages_until_the_total(services, monkeypatch):
    monkeypatch.setattr(feeds, "PAGE_ROWS", 2)
    rows = read_roth(services, [bought(transaction_id=f"S{number}") for number in range(5)])
    assert [row["id"] for row in rows] == ["S0", "S1", "S2", "S3", "S4"]
    assert services.paths().count("/accounts/id-fidelity_roth/transactions") == 3


@pytest.mark.parametrize("second", [{"data": [], "pagination": {"total": 2}}, {"data": [bought()], "pagination": {"total": 3}}])
def test_pages_that_dont_add_up_are_a_problem_not_an_endless_loop(second, services):
    answers = iter([{"data": [bought()], "pagination": {"total": 2}}, second])
    services.answers["/accounts/id-fidelity_roth/transactions"] = lambda _request: next(answers)
    settings(feed("fidelity_roth", "snaptrade"))
    assert not feeds.fetch(NOW)
    assert any("changed while they were read" in line for line in problems()) and not inbox()


def test_rows_without_an_id_get_one_that_lasts_and_equal_ones_stay_apart(services):
    first = read_roth(services, [bought(), bought(), bought(units="3")])
    ids = [row["id"] for row in first]
    assert len(set(ids)) == 3 and all(ids)
    again = read_roth(services, [bought(type="SELL", amount="1"), bought(units="3.00"), bought(amount="-430.00"), bought()])
    assert {row["id"] for row in again} > set(ids)


def test_rows_without_money_are_skipped_and_an_unreadable_one_is_said(services):
    rows = [bought(amount=None), bought(amount="0.00"), bought(amount="-1"), bought(amount="much")]
    settings(feed("fidelity_roth", "snaptrade"))
    services.answers["/accounts/id-fidelity_roth/transactions"] = pages(rows)
    feeds.fetch(NOW)
    assert [row["Amount"] for row in inbox()["feed-fidelity_roth-20261120-063000.csv"]] == ["-1.00"]
    assert any("can't read" in line for line in problems())


@pytest.mark.parametrize("kind, description, key, expected", [
    ("BUY", "BIG FUND", "fidelity_roth", "YOU BOUGHT BIG FUND"), ("BUY", "YOU BOUGHT BIG FUND", "fidelity_roth", "YOU BOUGHT BIG FUND"),
    ("SELL", "BIG FUND", "fidelity_cash", "YOU SOLD BIG FUND"), ("REI", "BIG FUND", "fidelity_roth", "REINVESTMENT BIG FUND"),
    ("DIVIDEND", "", "fidelity_roth", "DIVIDEND RECEIVED"), ("INTEREST", "COFFEE", "fidelity_cash", "INTEREST EARNED COFFEE"),
    ("FEE", "ADVISOR", "fidelity_roth", "FEE CHARGED ADVISOR"), ("CAPITAL_GAINS_LONG", "BIG FUND", "fidelity_roth", "CAPITAL GAIN BIG FUND"),
    ("CONTRIBUTION", "FROM BANK", "fidelity_roth", "CONTRIBUTION FROM BANK"), ("CONTRIBUTION", "PAYROLL", "fidelity_cash", "PAYROLL"),
    ("SELL", "US DIVIDEND EQUITY ETF", "fidelity_roth", "YOU SOLD US DIVIDEND EQUITY ETF"),
    ("BUY", "US DIVIDEND EQUITY ETF", "fidelity_cash", "YOU BOUGHT US DIVIDEND EQUITY ETF"),
    ("REI", "DIVIDEND FUND", "fidelity_roth", "REINVESTMENT DIVIDEND FUND"),
    ("REI", "DIVIDEND RECEIVED BIG FUND", "fidelity_cash", "DIVIDEND RECEIVED BIG FUND"),
    ("DIVIDEND", "US DIVIDEND EQUITY ETF", "fidelity_roth", "US DIVIDEND EQUITY ETF"),
    ("WITHDRAWAL", "TO BANK", "fidelity_roth", "TO BANK"), ("SOMETHING_NEW", "X", "fidelity_roth", "X"),
    ("FEE", "DEBIT CARD PURCHASE COFFEE", "fidelity_cash", "DEBIT CARD PURCHASE COFFEE")])
def test_a_type_adds_its_words_when_the_description_lacks_them(kind, description, key, expected):
    assert feeds.worded(kind, description, key) == expected


def test_a_disabled_connection_gives_no_file_and_says_what_to_do(services):
    services.answers["/authorizations"][0]["disabled"] = True
    settings(feed("fidelity_roth", "snaptrade"), feed("fidelity_brokerage", "snaptrade"))
    assert not feeds.fetch(NOW)
    assert not inbox() and services.paths() == ["/authorizations", "/accounts/all"]
    [line] = problems()
    assert line.startswith("Fidelity needs a new sign-in at SnapTrade: open dashboard.snaptrade.com and reconnect it.")


def test_one_account_that_fails_leaves_the_others_rows_but_no_positions(services):
    services.answers["/accounts/id-fidelity_roth/positions/all"] = http_error(503)
    services.answers["/accounts/id-fidelity_brokerage/transactions"] = pages([bought()])
    settings(feed("fidelity_roth", "snaptrade"), feed("fidelity_brokerage", "snaptrade"))
    feeds.fetch(NOW)
    assert list(inbox()) == ["feed-fidelity_brokerage-20261120-063000.csv"]
    assert any(line.startswith("Roth IRA: SnapTrade answered with an error (HTTP 503)") for line in problems())


# ---------------------------------------------------------------- Fidelity's positions


@pytest.mark.parametrize("own", ["typed", "download"])
def test_a_feeds_positions_leave_a_day_you_filled_yourself(services, own):
    config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if own == "typed":
        actions.record_balance("fidelity_roth", date(2026, 11, 19), 26000)
    else:
        mine = config.EXPORTS_DIR / "20261119-200000_Portfolio_Positions_Nov-19-2026.csv"
        mine.write_text(feeds.csv_text([["Account Name", "Symbol", "Current Value"],
                                        [feeds.fidelity_name("fidelity_roth"), "MINE", "26000.00"]]), encoding="utf-8")
        load.load_files([mine])
    settings(feed("fidelity_roth", "snaptrade"), feed("fidelity_brokerage", "snaptrade"))
    assert feeds.fetch(NOW)
    [path] = config.INBOX_DIR.iterdir()
    [result] = load.load_files([path])
    assert (result["fed"], result["kept"], result["accounts"], result["rows_new"], result["rows_duplicate"]) == (True, 1, 2, 1, 1)
    words = queries.import_words(result, date(2026, 11, 20))
    assert words.startswith("**Imported.**") and words.endswith("Your own balance of that day stays for 1 of them.")
    assert queries.import_words({**result, "accounts": 1}, date(2026, 11, 20)).endswith("Your own balance of that day stays.")
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT account, balance, source FROM balances ORDER BY account").fetchall() == [
            ("fidelity_brokerage", 25000, "snaptrade"),
            ("fidelity_roth", 26000, "page" if own == "typed" else "fidelity_positions")]
        assert [symbol for (symbol,) in connection.execute("SELECT symbol FROM holdings WHERE account = 'fidelity_roth'")] == (
            [] if own == "typed" else ["MINE"])


def test_your_own_download_takes_the_place_of_a_feeds_day(services):
    settings(feed("fidelity_roth", "snaptrade"))
    assert feeds.fetch(NOW)
    [path] = config.INBOX_DIR.iterdir()
    load.load_files([path])
    mine = config.INBOX_DIR / "mine_Portfolio_Positions_Nov-19-2026.csv"
    mine.write_text(feeds.csv_text([["Account Name", "Symbol", "Current Value"],
                                    [feeds.fidelity_name("fidelity_roth"), "MINE", "26000.00"]]), encoding="utf-8")
    load.load_files([mine])
    with closing(db.connect()) as connection:
        assert connection.execute("SELECT balance, source FROM balances").fetchall() == [(26000, "fidelity_positions")]
        assert connection.execute("SELECT symbol FROM holdings").fetchall() == [("MINE",)]


def test_positions_are_a_file_the_loader_and_desk_send_take(services):
    settings(feed("fidelity_roth", "snaptrade"), feed("fidelity_brokerage", "snaptrade"))
    assert feeds.fetch(NOW)
    [path] = config.INBOX_DIR.iterdir()
    assert path.name == "Portfolio_Positions_Nov-19-2026.csv"
    [result] = load.load_files([path])
    assert (result["institution"], result["as_of"], result["accounts"], result["skipped"]) == (load.POSITIONS, "2026-11-19", 2, [])
    connection = db.connect()
    assert connection.execute("SELECT account, balance FROM balances ORDER BY account").fetchall() == [
        ("fidelity_brokerage", 25000), ("fidelity_roth", 25000)]  # the money market fund counts once
    assert connection.execute("SELECT symbol, quantity, price, value, cost_basis FROM holdings WHERE account = 'fidelity_roth'"
                              ).fetchall() == [("FXAIX", 100, 215, 21500, 18025), ("SPAXX", 3500, 1, 3500, None)]
    connection.close()
    export = desk_send.read_export(path)
    assert export.day == "2026-11-19" and set(export.accounts) == {"fidelity_roth", "fidelity_brokerage"}


def lines_of(net: str, *entries: dict) -> list[list[str]]:
    holding = feeds.held({"net_value": {"amount": net, "currency": "USD"}}, {"results": list(entries)}, TODAY)
    return [line[2:-1] for line in feeds.position_lines("ROTH IRA", holding)]


def test_what_positions_leave_open_is_one_more_line():
    fund = position("FXAIX", "10", "2.005", "1")
    assert lines_of("50.00", fund) == [["FXAIX", "FXAIX FUND", "10", "2.005", "20.05", "10.00"], ["", "Cash", "", "", "29.95", ""]]
    assert lines_of("20.05", fund) == [["FXAIX", "FXAIX FUND", "10", "2.005", "20.05", "10.00"]]
    assert lines_of("20.00", fund)[1][4] == "-0.05"
    assert lines_of("0") == [["", "Cash", "", "", "0.00", ""]]  # an empty account is still a reading
    assert lines_of("30.05", fund, position("ODD", "1", None, None))[1][1] == "Cash and holdings without a price"


def test_a_symbol_that_looks_like_an_account_number_gives_way_to_the_description():
    [line] = lines_of("5.00", {**position("922908769", "1", "5", None)})
    assert line[0] == line[1] == "922908769 FUND"


@pytest.mark.parametrize("change, words", [
    (lambda found: found["/accounts/id-fidelity_roth/balances/v2"].update(net_value=None), "no total in dollars for Roth IRA"),
    (lambda found: found["/accounts/id-fidelity_roth/balances/v2"]["net_value"].update(currency="CAD"), "no total in dollars"),
    (lambda found: [found[f"/accounts/id-fidelity_roth/{part}"].pop("data_freshness") for part in ("balances/v2", "positions/all")],
     "what day Roth IRA is from"),
    (lambda found: found["/accounts/id-fidelity_roth/positions/all"].update(data_freshness={"as_of": "2026-11-15T11:00:00Z"}),
     "from different days"),
    (lambda found: found["/accounts/all"]["results"].pop(0), "Roth IRA isn't at SnapTrade any more"),
])
def test_an_account_that_isnt_whole_means_no_positions_file(change, words, services):
    change(services.answers)
    settings(feed("fidelity_roth", "snaptrade"), feed("fidelity_brokerage", "snaptrade"))
    assert not feeds.fetch(NOW)
    assert not [name for name in inbox() if name.startswith("Portfolio")]
    assert any(words in line for line in problems())


def positions_day(day: str, source: str, **totals: float) -> None:
    """The accounts' totals of one day, as an import of positions leaves them."""
    with closing(db.connect()) as connection, connection:
        load.write_readings(connection, [{"account": key, "as_of": day, "balance": total} for key, total in totals.items()],
                            source, "now")


@pytest.mark.parametrize("newest", ["fidelity_positions", "snaptrade"])
def test_a_partial_day_never_replaces_a_whole_one_at_analyst_desk(services, newest):
    """An account the last positions day had and the feed doesn't: only where analyst-desk is sent to."""
    positions_day("2026-11-07", newest, fidelity_401k=9, fidelity_roth=5)
    settings(feed("fidelity_roth", "snaptrade"))
    assert feeds.fetch(NOW)
    for path in config.INBOX_DIR.iterdir():
        path.unlink()
    config.DESK_URL_PATH.write_text("http://127.0.0.1:1/positions")
    assert not feeds.fetch(NOW)
    assert not inbox() and any("401(k) was in your last positions and" in line for line in problems())


def test_an_account_emptied_since_the_last_download_doesnt_stop_the_positions(services):
    positions_day("2026-11-01", "fidelity_positions", fidelity_401k=9, fidelity_roth=5)
    positions_day("2026-11-07", "snaptrade", fidelity_401k=0, fidelity_roth=5)
    settings(feed("fidelity_roth", "snaptrade"))
    config.DESK_URL_PATH.write_text("http://127.0.0.1:1/positions")
    assert feeds.fetch(NOW)
    assert "Portfolio_Positions_Nov-19-2026.csv" in inbox()


def test_a_download_of_yours_for_the_day_stays(services):
    config.INBOX_DIR.mkdir()
    path = config.INBOX_DIR / "Portfolio_Positions_Nov-19-2026.csv"
    path.write_text("Account number,Account name,Symbol,Current value\n")
    settings(feed("fidelity_roth", "snaptrade"))
    assert feeds.fetch(NOW)
    assert path.read_text().startswith("Account number")


def test_the_account_name_leads_back_to_its_account(monkeypatch):
    monkeypatch.setitem(config.ACCOUNTS, "fidelity_roth", {**config.ACCOUNTS["fidelity_roth"], "fidelity_names": ["My Roth"]})
    assert feeds.fidelity_name("fidelity_roth") == "My Roth" and load.match_fidelity_label("My Roth") == "fidelity_roth"
    monkeypatch.setitem(config.ACCOUNTS, "twin", {**config.ACCOUNTS["fidelity_hsa"]})
    assert feeds.fidelity_name("fidelity_hsa") is None


# ---------------------------------------------------------------- when to ask, and from what day


@pytest.mark.parametrize("start, whole, expected", [
    ("2026-11-01", None, "2026-11-01"), ("2026-01-01", None, "2026-08-23"),  # 90 days with today
    ("", None, "2026-08-23"), ("2026-09-01", "2026-11-19", "2026-10-21"),  # at least 30 back
    ("2026-09-01", "2026-10-20", "2026-10-06"), ("2026-11-15", "2026-11-19", "2026-11-15"),
    ("2026-01-01", "2026-03-01", "2026-08-23")])
def test_the_day_asked_from(start, whole, expected):
    assert feeds.first_day(feed("amex", start=start), whole, TODAY).isoformat() == expected


def daily_charges(services: Services, days: int, stuck: range) -> tuple[date, set[str]]:
    """Fetch checking each morning of these many days from 1 March, a charge posting every day. While stuck, the bank's
    data stays as it was. Returns the first day, and the days of the charges that never reached the inbox."""
    first, brought = date(2026, 3, 1), set()
    for number in range(days):
        today = first + timedelta(days=number)
        data = first + timedelta(days=stuck.start if number in stuck else number)

        def answer(request, data=data):
            since = int(parse_qs(urlsplit(request.full_url).query)["start-date"][0])
            rows = [{"id": f"T{count}", "posted": stamp(str(first + timedelta(days=count))), "amount": "-1.25", "description": "X"}
                    for count in range((data - first).days)]
            return {"accounts": [{"id": "id-bofa_checking", "currency": "USD", "balance": "50", "balance-date": local(str(data)),
                                  "transactions": [row for row in rows if row["posted"] >= since]}]}

        services.answers["/simplefin/accounts"] = answer
        kept = settings(feed("bofa_checking", start=str(first)))
        feeds.fetch_service("simplefin", kept, kept["feed"], datetime.combine(today, NOW.time()))
        for path in config.INBOX_DIR.iterdir():
            brought |= {row["Date"] for row in csv.DictReader(io.StringIO(path.read_text())) if row["Row Id"]}
            path.unlink()
    return first, {str(first + timedelta(days=count)) for count in range(days - 1)} - brought


def said_after(first: date, days: int) -> list[str]:
    return [text for kind, text in feeds.lines_at(datetime.combine(first + timedelta(days=days - 1), NOW.time())) if kind == "problem"]


def test_a_connection_that_stood_still_for_weeks_loses_nothing_when_it_catches_up(services):
    first, lost = daily_charges(services, 70, range(15, 60))
    assert not lost and not said_after(first, 70)


def test_days_further_back_than_a_service_is_asked_are_said_until_a_file_brings_them(services):
    first, lost = daily_charges(services, 125, range(15, 110))  # it stands still at 16 March and is back on 19 June
    assert (min(lost), max(lost)) == ("2026-03-16", "2026-03-21")
    [line] = said_after(first, 125)
    assert line == "BofA checking: SimpleFIN can't bring Mar 16 to Mar 21 any more. Import a file for those days by hand."
    store([("bofa_checking", "2026-03-10", -1, "A", "dining"), ("bofa_checking", "2026-05-10", -1, "A", "dining")])
    assert said_after(first, 125)  # not from those days
    with closing(db.connect()) as connection, connection:
        connection.execute("UPDATE transactions SET date = '2026-03-18' WHERE date = '2026-05-10'")
    assert not said_after(first, 125)


def test_files_that_end_before_the_first_fetch_can_reach_leave_days_to_import(services):
    store([("amex", "2026-07-01", -1, "A", "dining")])
    settings(feed("amex", on=False), feed("bofa_checking", on=False))
    feeds.switch(True, [], TODAY)
    feeds.fetch(NOW)
    assert problems() == ["Amex: SimpleFIN can't bring Jul 1 to Aug 22 any more. Import a file for those days by hand."]
    feeds.switch(False, ["amex"], TODAY)
    feeds.switch(True, ["amex"], TODAY)
    assert not problems()  # until the next fetch looks again


def test_a_fetch_with_a_problem_doesnt_count_as_reaching_its_day(services):
    settings(feed("amex"))
    feeds.save_status({"services": {}, "accounts": {"amex": {"day": "2026-10-01", "whole": "2026-10-01"}}})
    services.answers["/simplefin/accounts"]["errlist"] = [{"code": "act.failed", "msg": "", "account_id": "id-amex"}]
    feeds.fetch(NOW)
    kept = feeds.read_status()["accounts"]["amex"]
    assert (kept["day"], kept["whole"]) == ("2026-11-20", "2026-10-01")


# ---------------------------------------------------------------- a month's last day


def import_all(moment: datetime) -> None:
    """Fetch at a moment and let the page import what came."""
    feeds.fetch(moment)
    waiting = {path.name for path in config.INBOX_DIR.iterdir()}
    assert not [result for result in actions.import_inbox(settled=waiting)["results"] if "error" in result]


def end_of_december(key: str, today: date = date(2027, 1, 15)) -> tuple[float, bool]:
    found = queries.month_end_balances(today)[1][key]["2026-12"]
    return found["balance"], found["exact"]


def simplefin_mornings(services: Services, key: str, mornings: dict[str, tuple[int, str]], rows: list[tuple]) -> None:
    """Fetch on mornings: {day: (the balance's moment, balance)}, with (id, bought, posted, amount) rows:
    a morning has those that posted before it, and one named "Early" on its own day."""
    settings(feed(key, start="2026-12-01"))
    for day, (moment, balance) in mornings.items():
        services.answers["/simplefin/accounts"] = {"accounts": [
            {"id": f"id-{key}", "currency": "USD", "balance": balance, "balance-date": moment, "transactions": [
                {"id": name, "transacted_at": stamp(bought), "posted": stamp(posted), "amount": amount, "description": "X"}
                for name, bought, posted, amount in rows if posted < day or (name == "Early" and posted == day)]}]}
        import_all(datetime.combine(date.fromisoformat(day), NOW.time()))


def test_what_posts_on_a_months_last_day_is_in_that_month_end(services):
    simplefin_mornings(services, "bofa_checking", {
        "2026-12-30": (local("2026-12-30"), "5000"), "2026-12-31": (local("2026-12-31"), "5000"),
        "2027-01-01": (local("2027-01-01"), "3500"), "2027-01-02": (local("2027-01-02"), "3400")},
        [("Rent", "2026-12-31", "2026-12-31", "-1500"), ("Shop", "2027-01-01", "2027-01-01", "-100")])
    assert end_of_december("bofa_checking") == (3500, True)


def test_a_balance_that_already_has_some_of_its_days_rows_doesnt_count_them_twice(services):
    """The evening of the 31st, after the rent posted: in Chicago that is the 1st by UTC."""
    simplefin_mornings(services, "bofa_checking", {"2027-01-01": (local("2026-12-31", 20), "3500")},
                       [("Rent", "2026-12-31", "2026-12-31", "-1500")])
    assert end_of_december("bofa_checking") == (3500, True)


def test_what_posted_by_the_morning_of_the_1st_isnt_in_decembers_end(services):
    simplefin_mornings(services, "bofa_checking", {"2027-01-01": (local("2027-01-01"), "3400")},
                       [("Rent", "2026-12-31", "2026-12-31", "-1500"), ("Early", "2027-01-01", "2027-01-01", "-100")])
    assert end_of_december("bofa_checking") == (3500, True)


def test_a_cards_month_end_has_the_charges_that_post_days_later(services):
    rows = [("A", "2026-12-20", "2026-12-21", "-50"), ("B", "2026-12-30", "2027-01-01", "-20"),
            ("C", "2026-12-31", "2026-12-31", "-30"), ("D", "2027-01-01", "2027-01-02", "-7")]
    owed = {"2027-01-01": "-80", "2027-01-02": "-100", "2027-01-03": "-107", "2027-01-05": "-107", "2027-01-06": "-107"}
    for day, balance in owed.items():
        simplefin_mornings(services, "amex", {day: (local(day), balance)}, rows)
        # B is missing until it posts, and then the month end has it, whichever reading it comes from
        assert end_of_december("amex", date(2027, 1, 15)) == ((-80 if day == "2027-01-01" else -100), True)


def test_a_deposit_on_the_last_day_is_in_fidelity_cashs_month_end(services):
    settings(feed("fidelity_cash", "snaptrade", start="2026-12-01"))
    services.answers["/accounts/all"]["results"] = [{"id": "id-fidelity_cash", "connection_id": "K1"}]
    pay = bought(type="DEPOSIT", date="2026-12-31T00:00:00Z", description="PAYROLL", instrument=None, units=None, amount="3000")
    for day, net, rows in (("2026-12-31", "1000", []), ("2027-01-01", "4000", []), ("2027-01-02", "4000", [pay])):
        fresh = {"data_freshness": {"as_of": f"{day}T11:02:10Z"}}
        services.answers["/accounts/id-fidelity_cash/balances/v2"] = {"net_value": {"amount": net, "currency": "USD"}, **fresh}
        services.answers["/accounts/id-fidelity_cash/positions/all"] = {"results": [], **fresh}
        services.answers["/accounts/id-fidelity_cash/transactions"] = pages(rows)
        import_all(datetime.combine(date.fromisoformat(day), NOW.time()))
    assert end_of_december("fidelity_cash") == (4000, True)


@pytest.mark.parametrize("hour, day", [(6, "2026-11-19"), (15, "2026-11-19"), (16, "2026-11-20"), (23, "2026-11-20")])
def test_holdings_before_the_days_close_are_the_day_befores(hour, day):
    moment = datetime(2026, 11, 20, hour).astimezone().isoformat()
    assert str(feeds.held({"data_freshness": {"as_of": moment}}, {"results": []}, TODAY)["day"]) == day


def test_a_day_has_one_fetch_and_three_more_after_failures(services, monkeypatch):
    """The container's loop over two days with a clock of its own, a round every five minutes."""
    settings(feed("amex"))
    monkeypatch.setattr(config, "reload_accounts", lambda: None)
    monkeypatch.setattr(feeds, "fetch_minute", lambda _settings: 17)
    good = services.answers["/simplefin/accounts"]
    services.answers["/simplefin/accounts"] = http_error(503)
    clock, tried = datetime(2026, 11, 20, 0, 0), []
    while clock < datetime(2026, 11, 22):
        if clock == datetime(2026, 11, 21, 8, 0):
            services.answers["/simplefin/accounts"] = good
        tried += [f"{clock:%d %H:%M}" for _ in feeds.one_round(clock)]
        clock += timedelta(minutes=5)
    assert tried == ["20 06:20", "20 10:20", "20 14:20", "20 18:20", "21 06:20", "21 10:20"]
    assert len(services.asked) == 6 and not state("simplefin")["failed"]


def test_nothing_is_asked_without_settings_or_with_everything_off(services, monkeypatch):
    monkeypatch.setattr(config, "reload_accounts", lambda: None)
    assert feeds.one_round(NOW) == []
    settings(feed("amex", on=False))
    assert feeds.one_round(NOW) == [] and not services.asked and not feeds.STATUS_PATH.exists()
    assert feeds.status_lines() == [("ok", "Bank feeds are set up, but no account is switched on.")]


def test_a_status_that_cant_be_kept_means_nothing_is_asked(services, monkeypatch):
    """Else a full disk would ask every five minutes, and SimpleFIN switches such a key off."""
    settings(feed("amex"))

    def full(_status):
        raise OSError("full")

    monkeypatch.setattr(feeds, "save_status", full)
    with pytest.raises(OSError):
        feeds.fetch(NOW)
    assert not services.asked


def test_an_inbox_that_cant_be_written_is_a_problem(services):
    config.INBOX_DIR.write_text("a file where the folder belongs")
    settings(feed("amex"))
    assert not feeds.fetch(NOW)
    assert "can't write into the inbox" in problems()[0]


def test_an_account_that_isnt_in_accounts_toml_is_said_and_the_others_come(services):
    settings(feed("amex"), feed("nobody"))
    feeds.fetch(NOW)
    assert len(inbox()) == 1 and "nobody" in problems()[0]


def test_the_minute_is_the_same_each_time():
    kept = settings(feed("amex"))
    assert 0 <= feeds.fetch_minute(kept) == feeds.fetch_minute(kept) < 60


def test_run_goes_on_after_an_error_says_it_once_and_stops_on_sigterm(monkeypatch, capsys):
    rounds = []

    def one_round(_now):
        rounds.append(1)
        if len(rounds) < 4:
            raise ValueError(ACCESS)
        return []

    def sleep(_seconds):
        if len(rounds) == 5:
            signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(feeds, "one_round", one_round)
    monkeypatch.setattr(feeds.time, "sleep", sleep)
    before = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit) as ended:
            feeds.run()
    finally:
        signal.signal(signal.SIGTERM, before)
    said = capsys.readouterr().out
    assert ended.value.code == 0 and len(rounds) == 5 and said.count("ValueError") == 1
    no_secrets(said)


# ---------------------------------------------------------------- connect, match, on and off


def typed(monkeypatch, *answers: str) -> list[str]:
    """Answer getpass and input with these, in order; the prompts are kept."""
    left, prompts = iter(answers), []

    def answer(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(left)

    monkeypatch.setattr(feeds.getpass, "getpass", answer)
    monkeypatch.setattr("builtins.input", answer)
    return prompts


TOKEN = base64.b64encode(b"https://bridge.simplefin.org/simplefin/claim/ONCE").decode()


def test_connect_claims_the_token_once_and_saves_before_it_checks(services, monkeypatch, capsys):
    typed(monkeypatch, TOKEN)
    services.answers["/simplefin/claim/ONCE"] = (ACCESS + "\n").encode()

    def saved_already(_request):
        assert feeds.read_settings()["simplefin"] == {"access_url": ACCESS}
        return http_error(503)

    services.answers["/simplefin/accounts"] = saved_already
    assert feeds.main(["connect", "simplefin"]) == 1
    claim = services.asked[0]
    assert (claim.get_method(), claim.data, urlsplit(claim.full_url).hostname) == ("POST", b"", "beta-bridge.simplefin.org")
    assert services.paths().count("/simplefin/claim/ONCE") == 1
    said = capsys.readouterr()
    assert "The key is saved" in said.err and "HTTP 503" in said.err
    no_secrets(said.out + said.err, (*PRIVATE, "ONCE", TOKEN))


def test_connect_says_how_many_accounts_it_sees(services, monkeypatch, capsys):
    typed(monkeypatch, TOKEN, "MY-CLIENT", "MY-CONSUMER-KEY")
    services.answers["/simplefin/claim/ONCE"] = ACCESS.encode()
    assert feeds.main(["connect", "simplefin"]) == 0 == feeds.main(["connect", "snaptrade"])
    said = capsys.readouterr().out
    assert said.count("It sees 2 accounts") == 2
    no_secrets(said)
    assert "balances-only=1" in services.asked[1].full_url


@pytest.mark.parametrize("token, answer, words", [
    ("not a token!", None, "setup token"), (base64.b64encode(b"https://example.com/claim").decode(), None, "SimpleFIN address"),
    (TOKEN, http_error(403), "already used"), (TOKEN, b"<html>", "didn't answer with an address")])
def test_a_token_that_doesnt_work_keeps_the_key_there_was(token, answer, words, services, monkeypatch, capsys):
    before = settings(feed("amex"))
    typed(monkeypatch, token)
    services.answers["/simplefin/claim/ONCE"] = answer
    assert feeds.main(["connect", "simplefin"]) == 1
    assert words in capsys.readouterr().err and feeds.read_settings() == before
    assert len(services.asked) == (answer is not None)


def test_a_snaptrade_key_that_is_refused_isnt_saved(services, monkeypatch, capsys):
    typed(monkeypatch, "MY-CLIENT", "MY-CONSUMER-KEY")
    services.answers["/accounts/all"] = http_error(401)
    assert feeds.main(["connect", "snaptrade"]) == 1
    said = capsys.readouterr().err
    assert "HTTP 401" in said and not feeds.SETTINGS_PATH.exists()
    no_secrets(said)


def test_a_secret_is_never_typed_where_it_would_show(monkeypatch):
    def shown(_prompt):
        feeds.warnings.warn("echo", feeds.getpass.GetPassWarning)
        return "s3cretpass"

    monkeypatch.setattr(feeds.getpass, "getpass", shown)
    with pytest.raises(feeds.FeedError, match="terminal"):
        feeds.ask_secret("key: ")


def matching(services: Services, monkeypatch, *answers: str) -> list[dict]:
    typed(monkeypatch, *answers)
    feeds.match()
    return feeds.read_settings()["feed"]


def test_match_asks_for_each_account_and_leaves_them_off(services, monkeypatch, capsys):
    settings(snaptrade=False)
    # SimpleFIN offers the accounts that aren't Fidelity's: 1 is BofA checking, 2 is Amex.
    found = matching(services, monkeypatch, "7", "x", "2", "2", "1")
    assert found == [feed("amex", on=False, start=""), feed("bofa_checking", on=False, start="")]
    said = capsys.readouterr().out
    assert "for you only" in said and "Roth" not in said and "already has another account" in said
    no_secrets(said, SECRETS)


def test_match_says_so_when_a_service_sees_no_account(services, monkeypatch, capsys):
    services.answers["/accounts/all"] = {"results": []}
    settings(feed("amex"), feed("bofa_checking"))
    assert matching(services, monkeypatch, "", "") == [feed("amex"), feed("bofa_checking")]
    assert "SnapTrade sees no account yet" in capsys.readouterr().out


def test_match_again_keeps_changes_and_leaves_out(services, monkeypatch):
    settings(feed("amex", flip=True), feed("bofa_checking"), snaptrade=False)
    assert matching(services, monkeypatch, "", "0") == [feed("amex", flip=True)]


def test_an_account_with_a_new_id_keeps_its_settings(services, monkeypatch):
    settings(feed("amex", id="gone", flip=True, start="2026-10-01"), feed("bofa_checking"), snaptrade=False)
    found = matching(services, monkeypatch, "2", "")
    assert feed("amex", flip=True, start="2026-10-01") in found and len(found) == 2


def test_a_disabled_connections_account_can_be_replaced(services, monkeypatch):
    services.answers["/authorizations"].append({"id": "K0", "disabled": True})
    services.answers["/accounts/all"]["results"] = [
        {"id": "old", "connection_id": "K0", "display_name": "Roth IRA"}, {"id": "new", "connection_id": "K1", "display_name": "Roth IRA"}]
    settings(feed("fidelity_roth", "snaptrade", id="old"), simplefin=False)
    place = [key for key, spec in config.ACCOUNTS.items() if spec["institution"] == "fidelity"].index("fidelity_roth") + 1
    assert matching(services, monkeypatch, "", str(place)) == [feed("fidelity_roth", "snaptrade", id="new")]


def test_match_stopped_halfway_saves_nothing(services, monkeypatch):
    before = settings(snaptrade=False)
    answers = iter(["2"])

    def ended(_prompt):
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", ended)
    assert feeds.main(["match"]) == 1 and feeds.read_settings() == before


def store(rows: list[tuple]) -> None:
    """Put (account, day, amount, description, category) rows in the page's database, as from files."""
    connection = db.connect()
    connection.executemany(
        "INSERT INTO transactions (id, account, date, amount, description, category, month, imported_at) VALUES"
        " (?, ?, ?, ?, ?, ?, '2026-11', 'then')", [(f"row-{number}", *row) for number, row in enumerate(rows)])
    connection.commit()
    connection.close()


def test_on_starts_a_week_before_the_last_stored_row(services, capsys):
    store([("amex", "2026-11-10", -1, "A", "dining"), ("amex", "2026-11-12", -1, "B", "dining")])
    settings(feed("amex", on=False, start=""), feed("bofa_checking", on=False, start=""), feed("fidelity_roth", "snaptrade"))
    feeds.switch(True, [], TODAY)
    found = {entry["account"]: entry for entry in feeds.read_settings()["feed"]}
    assert (found["amex"]["start"], found["bofa_checking"]["start"]) == ("2026-11-05", "2026-08-22")
    assert found["fidelity_roth"]["start"] == "2026-11-01"  # it was on already
    feeds.switch(False, ["amex"], TODAY)
    assert [entry["on"] for entry in feeds.read_settings()["feed"]] == [False, True, True]
    with pytest.raises(feeds.FeedError, match="not matched"):
        feeds.switch(True, ["nobody"], TODAY)


def test_switching_an_account_off_takes_its_problem_away(services):
    settings(feed("amex"), feed("bofa_checking", id="gone"))
    feeds.fetch(NOW)
    assert problems()
    feeds.switch(False, ["bofa_checking"], TODAY)
    assert not problems()


def test_an_account_switched_on_later_that_day_is_fetched_that_day(services):
    settings(feed("amex"), feed("bofa_checking", on=False))
    feeds.fetch(NOW)
    assert not feeds.is_due(state("simplefin"), NOW + timedelta(hours=2), 0)
    feeds.switch(True, ["bofa_checking"], TODAY)
    assert feeds.is_due(state("simplefin"), NOW + timedelta(hours=2), 0)


# ---------------------------------------------------------------- compare


def test_compare_prints_counts_and_labels_alone_and_writes_nothing(services, capsys):
    services.answers["/accounts/id-fidelity_roth/transactions"] = pages([bought(description="BIG STORE")])
    store([("amex", "2026-11-15", -23.10, "GROCER #1133", "groceries"), ("amex", "2026-11-17", -9, "BIG STORE", "shopping"),
           ("fidelity_roth", "2026-11-18", -430, "YOU BOUGHT BIG FUND", "investment")])
    config.RULES_PATH.write_text("pattern,category,match\nGROCER,groceries,contains\n")
    connection = db.connect()
    load.write_readings(connection, [{"account": "amex", "as_of": "2026-11-14", "balance": -370.0}], "typed", "then")
    load.write_holdings(connection, [
        {"account": "fidelity_roth", "as_of": "2026-11-19", "symbol": symbol, "description": "", "quantity": quantity,
         "price": None, "value": value, "cost_basis": cost}
        for symbol, quantity, value, cost in (("FXAIX", 100, 21000, 18025), ("OLD", 1, 1, 1))], "fidelity_positions", "then")
    connection.commit()
    connection.close()
    before = config.DB_PATH.read_bytes()
    settings(feed("amex", on=False), feed("bofa_checking", on=False), feed("fidelity_roth", "snaptrade", on=False))
    feeds.compare(NOW)
    said = capsys.readouterr().out
    assert "credit 1: 1 days in both. 1 rows in both, 0 only at the service, 0 only in the files" in said
    assert "credit 1: matched rows are at most 1 days apart, and 1 of 1 get the same category" in said
    assert "credit 1: the balance has the same sign and is within 5% of the page's" in said  # -370 and -23.10 since
    assert "checking 2: no transactions in the files to compare" in said
    assert "(roth): the total is that of positions alone" in said and "positions and cash" not in said
    assert "2 holdings at the service, 0 without a ticker" in said
    assert "1 holdings in both, 1 only at the service, 1 only in the last positions file" in said
    assert "same quantity 1 of 1, value within 5% 1 of 1, cost basis within 5% 1 of 1" in said
    names = tuple(spec["name"] for key, spec in config.ACCOUNTS.items() if key in ("amex", "bofa_checking", "fidelity_roth"))
    no_secrets(said, (*PRIVATE, *names, "FXAIX", "430"))
    assert not inbox() and config.DB_PATH.read_bytes() == before and not feeds.STATUS_PATH.exists()


def test_compare_says_so_when_a_connected_service_has_no_matched_account(services, capsys):
    settings(feed("amex"))
    feeds.compare(NOW)
    assert "SnapTrade: connected, but none of its accounts is matched" in capsys.readouterr().out
    settings(feed("amex"), snaptrade=False)
    feeds.compare(NOW)
    assert "SnapTrade" not in capsys.readouterr().out


def test_compare_names_no_account_in_a_problem(services, capsys):
    settings(feed("amex", id="gone"), feed("fidelity_roth", "snaptrade", id="gone"))
    feeds.compare(NOW)
    said = capsys.readouterr().out
    assert "credit 1 isn't at SimpleFIN any more" in said and "Amex" not in said and "Roth IRA" not in said


@pytest.mark.parametrize("count, turned", [(5, True), (4, False)])
def test_compare_turns_a_sign_that_is_clearly_the_wrong_way_round(count, turned, services, capsys):
    account = services.answers["/simplefin/accounts"]["accounts"][0]
    account |= {"balance": "412.80", "transactions": [
        {"id": f"T{number}", "posted": stamp("2026-11-10"), "amount": f"{number}.25", "description": "GROCER"} for number in range(1, count + 1)]}
    store([("amex", "2026-11-10", -(number + 0.25), "GROCER", "groceries") for number in range(1, count + 1)])
    connection = db.connect()
    load.write_readings(connection, [{"account": "amex", "as_of": "2026-11-14", "balance": -410.0}], "typed", "then")
    connection.commit()
    connection.close()
    settings(feed("amex"))
    feeds.compare(NOW)
    [kept] = feeds.read_settings()["feed"]
    said = capsys.readouterr().out
    assert kept["flip"] is turned and ("flip is now true" in said) is turned
    assert kept["flip_balance"] is True and "flip_balance is now true" in said
    feeds.compare(NOW)  # now they fit, and nothing is turned back
    assert feeds.read_settings()["feed"] == [kept] and "is now" not in capsys.readouterr().out


def test_compare_leaves_out_rows_only_a_feed_brought():
    store([("amex", "2026-11-10", -1, "A", "dining"), ("amex", "2026-11-11", -2, "B", "dining")])
    with sqlite3.connect(config.DB_PATH) as connection:
        connection.execute("INSERT INTO feed_rows (account, feed_id, id, file_id, date, description) VALUES"
                           " ('amex', 'F', 'row-1', NULL, '2026-11-11', 'B')")
    connection.close()
    assert [row["description"] for row in feeds.stored_rows("amex")] == ["A"]


def test_a_transfer_is_the_same_while_its_words_still_fit_the_pair():
    stored = {"amount": Decimal("-50"), "description": "AMERICAN EXPRESS DES:ACH", "category": "transfer"}
    assert feeds.same_category("bofa_checking", {"description": "American Express payment"}, stored, [])
    assert not feeds.same_category("bofa_checking", {"description": "AMEX EPAY"}, stored, [])


@pytest.mark.parametrize(("theirs", "same"), [("Wire transfer in", True), ("Zelle payment", False), ("Deposit", False)])
def test_a_transfer_found_by_its_words_is_the_same_while_they_say_money_moved(theirs, same):
    stored = {"amount": Decimal("50"), "description": "WIRE TYPE:WIRE IN", "category": "transfer"}
    assert feeds.same_category("bofa_checking", {"description": theirs}, stored, []) is same


def test_a_transfer_by_a_rule_is_the_same_while_the_rule_finds_it():
    config.RULES_PATH.write_text("pattern,category,match\nMY WIRE,transfer,contains\n", encoding="utf-8")
    rules = categorize.read_rules(config.RULES_PATH)
    stored = {"amount": Decimal("50"), "description": "MY WIRE 12", "category": "transfer"}
    assert feeds.same_category("bofa_checking", {"description": "My wire"}, stored, rules)
    assert not feeds.same_category("bofa_checking", {"description": "Wire"}, stored, rules)


@pytest.mark.parametrize(("key", "theirs", "category", "same"), [
    ("bofa_checking", "ACME PAYROLL", config.UNSORTED, True), ("bofa_checking", "CHECKCARD 1210 ACME", config.UNSORTED, False),
    ("amex", "COSTCO", "uncategorized", True), ("amex", "PAYMENT THANK YOU", config.UNSORTED, True)])
def test_an_unsorted_deposit_is_compared_by_what_the_new_words_would_make_it(key, theirs, category, same):
    stored = {"amount": Decimal("50"), "description": "ANYTHING", "category": category}
    assert feeds.same_category(key, {"description": theirs}, stored, []) is same


# ---------------------------------------------------------------- the command line and the server


def test_an_unforeseen_error_shows_only_its_type(monkeypatch, capsys):
    def broken() -> None:
        raise RuntimeError(ACCESS)

    monkeypatch.setattr(feeds, "match", broken)
    assert feeds.main(["match"]) == 1
    said = capsys.readouterr()
    assert said.err == "Something went wrong (RuntimeError).\n" and not said.out


def test_no_command_takes_a_key_as_an_argument(capsys):
    with pytest.raises(SystemExit):
        feeds.main(["connect", "simplefin", "s3cret"])


def test_status_on_the_command_line(services, capsys):
    assert feeds.main(["status"]) == 0 and "aren't set up" in capsys.readouterr().out
    settings(feed("amex"))
    feeds.fetch(NOW)
    capsys.readouterr()
    feeds.main(["status"])
    said = capsys.readouterr().out
    assert "last good fetch: SimpleFIN Nov 20, 06:30" in said
    no_secrets(said)


def test_the_log_of_a_fetch_has_counts_and_no_names(services, capsys):
    settings(feed("amex"), feed("bofa_checking", id="gone"))
    feeds.fetch(NOW)
    said = capsys.readouterr().out
    assert "SimpleFIN: 1 of 2 accounts, 1 rows read, 1 files for the inbox" in said and "checking 2 isn't at" in said
    no_secrets(said, (*PRIVATE, "Amex", "BofA"))


def test_the_second_container_runs_the_feeds_with_the_pages_settings_and_no_port():
    compose = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    second = compose.split("\n  feeds:\n")[1]
    assert '["/app/.venv/bin/python", "feeds.py", "run"]' in second and "ports:" not in second
    for line in ("image: finance-tracker", "environment: *environment", "volumes: *volumes", "disable: true", "restart: unless-stopped"):
        assert line in second


def test_the_keys_never_reach_git_or_the_image():
    root = Path(__file__).resolve().parent.parent
    for name in ("feeds.toml", "feeds_status.json"):
        assert name in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
        assert f"**/{name}" in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
        assert not export_public.is_engine(name)
