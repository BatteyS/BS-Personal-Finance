"""Tests for the S&P 500 line on the Net worth tab: the fund's prices (fund_prices), the made-up net worth with
every dollar in the fund (queries.index_line), and the line on the page. All made up; nothing here asks Yahoo."""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

import config
import fund_prices
import queries
from test_history_start import DASHBOARD, start_on
from test_net_worth import database, row

START = date(2026, 12, 26)  # a Saturday: the fund's last price is from the 24th
PRICES = {date(2026, 12, 24): 100.0, date(2026, 12, 28): 110.0, date(2026, 12, 31): 120.0, date(2027, 1, 4): 125.0,
          date(2027, 1, 29): 150.0}
NOW = datetime(2026, 12, 28, 15, tzinfo=timezone.utc)


def yahoo(prices: dict[date, float], symbol: str = "FXAIX") -> bytes:
    stamps = [int(datetime(day.year, day.month, day.day, 14, 30, tzinfo=timezone.utc).timestamp()) for day in prices]
    return json.dumps({"chart": {"result": [{"meta": {"symbol": symbol, "gmtoffset": -18000}, "timestamp": stamps,
                                             "indicators": {"adjclose": [{"adjclose": list(prices.values())}]}}],
                                 "error": None}}).encode()


def a_month(tmp_path: Path) -> Path:
    return database(tmp_path, rows=(
        row("pay", "bofa_checking", "2026-12-28", 500.0, "income", None),
        row("food", "amex", "2026-12-30", -50.0, "groceries", None),
        row("bill", "bofa_checking", "2026-12-31", -300.0), row("paid", "amex", "2026-12-31", 300.0),
        row("out", "bofa_checking", "2027-01-02", -400.0), row("in", "fidelity_brokerage", "2027-01-02", 400.0),
        row("buy", "fidelity_brokerage", "2027-01-04", -400.0, "investment", None),
        row("plan", "fidelity_401k", "2027-01-10", 200.0, "retirement", None),
    ), readings=(("bofa_checking", "2026-12-26", 1000.0), ("fidelity_brokerage", "2026-12-26", 2000.0),
                 ("amex", "2026-12-26", -300.0), ("fidelity_401k", "2027-01-29", 210.0)))


# ---------------------------------------------------------------- the line


def line(db_path: Path, today: date, prices: dict[date, float] = PRICES) -> dict:
    return queries.index_line(queries.net_worth(today, db_path), prices, db_path).to_dict()


def test_every_dollar_goes_in_the_day_it_comes_and_out_the_day_it_goes(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    december = 3000 * 120 / 100 + 500 * 120 / 110 - 300 - 50  # the start, the pay, the card's bill, the card's debt
    # January's transfer cancels, and the 401(k) is bought at the first price after it came: worth its own amount.
    january = 3000 * 150 / 100 + 500 * 150 / 110 - 300 * 150 / 120 + 210 - 50
    assert line(a_month(tmp_path), date(2027, 2, 1)) == pytest.approx(
        {"2026-12-26": 2700.0, "2026-12": december, "2027-01": january}, abs=0.01)


def test_at_a_flat_price_the_line_is_net_worth_without_the_markets_part(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    db_path = a_month(tmp_path)
    worth = queries.net_worth(date(2027, 2, 1), db_path)
    flat = queries.index_line(worth, dict.fromkeys(PRICES, 77.0), db_path)
    assert flat["2026-12"] == worth["total"]["2026-12"] == 3150.0
    assert flat["2027-01"] == worth["total"]["2027-01"]  # January's transfer is on top of the brokerage's old reading


def test_on_the_start_day_the_line_is_net_worth(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    db_path = a_month(tmp_path)
    assert queries.net_worth(START, db_path)["start_point"] is None
    assert line(db_path, START) == {"2026-12": 2700.0}


def test_todays_point_is_priced_today(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    assert line(a_month(tmp_path), date(2026, 12, 29)) == pytest.approx(
        {"2026-12-26": 2700.0, "2026-12": 3000 * 1.1 + 500 - 300}, abs=0.01)


def test_a_typed_balance_without_an_export_counts_what_came_in(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    db_path = database(tmp_path, readings=(("bofa_checking", "2026-12-26", 1000.0), ("bofa_checking", "2026-12-28", 1600.0)))
    assert line(db_path, date(2027, 1, 1))["2026-12"] == pytest.approx(1000 * 1.2 + 600 * 120 / 110, abs=0.01)


def test_no_line_without_a_start_or_prices_that_reach_it(tmp_path, monkeypatch):
    db_path = a_month(tmp_path)
    start_on(monkeypatch, None)
    assert line(db_path, date(2027, 2, 1)) == {}
    start_on(monkeypatch, START)
    assert line(db_path, date(2027, 2, 1), {}) == {}
    assert line(db_path, date(2027, 2, 1), {date(2026, 12, 28): 110.0}) == {}


def flat_gap(db_path: Path, today: date) -> dict:
    """The line less net worth at each month, at a price that never moves."""
    worth = queries.net_worth(today, db_path)
    flat = queries.index_line(worth, dict.fromkeys(PRICES, 50.0), db_path)
    return {month: round(flat[month] - worth["total"][month], 2) for month in worth["months"]}


CASH, HSA, OWN = "fidelity_cash", "fidelity_hsa", "fidelity_brokerage"


@pytest.mark.parametrize(("rows", "given"), [
    # pay that only the reading after the month end knows
    ((), ((CASH, "2026-12-26", 1000.0), (CASH, "2027-01-02", 4000.0))),
    # two typed readings, the later one nearer the month end
    ((), ((CASH, "2026-12-26", 1000.0), (CASH, "2027-01-10", 1000.0), (CASH, "2027-02-02", 4000.0))),
    # an account net worth reaches back for, before its first reading
    ((row("old", OWN, "2026-10-01", 5.0, "investment", None),),
     ((CASH, "2026-12-26", 1000.0), ("fidelity_401k", "2027-01-20", 50000.0))),
    # an account first read after the month end, with a deposit in between
    ((row("dep", CASH, "2027-01-01", 300.0, "income", None),), ((OWN, "2026-12-26", 1000.0), (CASH, "2027-01-02", 5000.0))),
    # money that reaches an investment account between the month end and its reading
    ((row("in", OWN, "2027-01-02", 300.0),), ((OWN, "2026-12-26", 1000.0), (OWN, "2027-01-03", 1300.0))),
    # money that never touches a cash account
    ((row("clinic", HSA, "2027-01-08", -500.0, "health", None),), ((HSA, "2026-12-26", 3000.0), (HSA, "2027-01-29", 2500.0))),
    ((row("pay", OWN, "2027-01-08", 3000.0, "income", None),), ((OWN, "2026-12-26", 1000.0), (OWN, "2027-01-29", 4000.0))),
])
def test_money_net_worth_counts_is_in_the_line_once(tmp_path, monkeypatch, rows, given):
    start_on(monkeypatch, START)
    assert set(flat_gap(database(tmp_path, rows=rows, readings=given), date(2027, 2, 5)).values()) == {0.0}


@pytest.mark.parametrize("first_read", ["2027-01-04", "2027-01-20"])  # stands for the month end; estimated back to it
def test_a_start_on_a_month_end_counts_the_accounts_net_worth_does(tmp_path, monkeypatch, first_read):
    """Net worth's point on such a day also has the accounts first read after it, so the line has them from there on."""
    start = date(2026, 12, 31)
    start_on(monkeypatch, start)
    db_path = database(tmp_path, rows=(
        row("old", OWN, "2026-10-01", 5.0, "investment", None),  # Fidelity's history reaches back over the start
        row("plan", "fidelity_401k", "2027-01-03", 200.0, "retirement", None),
        row("pay", CASH, "2027-01-02", 700.0, "income", None), row("food", "amex", "2027-01-10", -80.0, "groceries", None),
    ), readings=((OWN, "2026-12-31", 2000.0), ("fidelity_401k", first_read, 5200.0), (CASH, first_read, 1700.0),
                 ("amex", first_read, -300.0)))
    worth = queries.net_worth(date(2027, 2, 1), db_path)
    assert worth["start_point"] is None and worth["months"] == ["2026-12", "2027-01"]
    drawn = line(db_path, date(2027, 2, 1))
    assert drawn["2026-12"] == worth["total"]["2026-12"]
    held = 2000 + 5000 + 1000
    assert drawn["2027-01"] == pytest.approx(held * 150 / 120 + 900 * 150 / 125 + worth["by_account"]["amex"]["2027-01"], abs=0.01)
    assert set(flat_gap(db_path, date(2027, 2, 1)).values()) == {0.0}


@pytest.mark.parametrize("first_read", ["2027-01-04", "2027-01-20"])
def test_an_account_first_read_at_a_loss_arrives_at_zero_as_in_net_worth(tmp_path, monkeypatch, first_read):
    """Its balance before the money came is never below zero, so the loss is January's, in net worth alone."""
    start_on(monkeypatch, START)
    db_path = database(tmp_path, rows=(row("old", OWN, "2026-10-01", 5.0, "investment", None),
                                       row("out", CASH, "2027-01-02", -1000.0), row("in", OWN, "2027-01-02", 1000.0)),
                       readings=((CASH, "2026-12-26", 3000.0), (OWN, first_read, 900.0)))
    assert flat_gap(db_path, date(2027, 2, 1)) == {"2026-12": 0.0, "2027-01": 100.0}


@pytest.mark.parametrize(("rows", "given"), [
    ((row("clinic", HSA, "2027-01-02", -50.0, "health", None),), ((HSA, "2027-01-04", 2950.0),)),
    ((row("clinic", HSA, "2027-01-02", -50.0, "health", None),), ((HSA, "2026-12-20", 3000.0), (HSA, "2027-01-04", 2950.0))),
    ((row("clinic", HSA, "2027-01-02", -50.0, "health", None),), ((HSA, "2026-12-31", 3000.0), (HSA, "2027-01-04", 2950.0))),
    ((row("pay", OWN, "2027-01-02", 3000.0, "income", None), row("in", OWN, "2027-01-03", 200.0)), ((OWN, "2027-01-04", 4200.0),)),
    ((row("old", OWN, "2026-10-01", 5.0, "investment", None), row("pay", OWN, "2027-01-08", 3000.0, "income", None)),
     ((OWN, "2027-01-20", 4000.0),)),
])
def test_what_a_reading_after_a_month_end_start_holds_is_not_counted_again(tmp_path, monkeypatch, rows, given):
    start_on(monkeypatch, date(2026, 12, 31))
    db_path = database(tmp_path, rows=rows, readings=(*given, (given[0][0], "2027-02-27", given[-1][2])))
    assert set(flat_gap(db_path, date(2027, 3, 5)).values()) == {0.0}


def test_interest_on_cash_does_not_earn_beside_the_fund(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    db_path = database(tmp_path, rows=(
        row("div", CASH, "2027-01-29", 60.0, "investment", None, "DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX)"),
    ), readings=((CASH, "2026-12-26", 20000.0), (CASH, "2027-01-29", 20060.0)))
    assert line(db_path, date(2027, 2, 1))["2027-01"] == 30000.0


def test_buying_and_selling_in_a_cash_account_does_not_move_the_line(tmp_path, monkeypatch):
    start_on(monkeypatch, START)
    db_path = database(tmp_path, rows=(
        row("buy", CASH, "2026-12-28", -500.0, "investment", None, "YOU BOUGHT ACME DIVIDEND FUND"),
        row("sell", CASH, "2027-01-08", 500.0, "investment", None, "YOU SOLD ACME DIVIDEND FUND"),
    ), readings=((CASH, "2026-12-26", 1000.0),))
    assert set(flat_gap(db_path, date(2027, 2, 1)).values()) == {0.0}


# ---------------------------------------------------------------- the prices


def answers(monkeypatch, *given) -> list[tuple[date, date]]:
    """Yahoo's next answers (an exception is raised); returns what was asked for."""
    asked, left = [], list(given)

    def fetch(first, last):
        asked.append((first, last))
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(fund_prices, "fetch", fetch)
    return asked


def test_the_question_holds_the_fund_and_the_days_and_nothing_else(monkeypatch):
    seen = []

    class Answer:
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def __init__(self): self.left = [b"{", b"}", b""]
        def read1(self, _): return self.left.pop(0)

    def opened(request, timeout):
        seen.append(request)
        return Answer()

    monkeypatch.undo()  # the real fetch, with only the connection made up
    monkeypatch.setattr(fund_prices, "urlopen", opened)
    assert fund_prices.fetch(date(2026, 12, 12), date(2026, 12, 28)) == b"{}"
    assert seen[0].full_url == ("https://query1.finance.yahoo.com/v8/finance/chart/FXAIX?period1=1797033600"
                                "&period2=1798502400&interval=1d&events=div")
    assert seen[0].header_items() == [("User-agent", "Mozilla/5.0")] and seen[0].data is None


@pytest.mark.parametrize(("limit", "most"), [("MOST_BYTES", 5), ("MOST_SECONDS", -1)])
def test_an_answer_too_long_or_too_slow_is_given_up(monkeypatch, limit, most):
    class Endless:
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def __init__(self): self.left = 10
        def read1(self, _):
            self.left -= 1
            return b"{}" if self.left else b""

    monkeypatch.undo()  # the real fetch, with only the connection made up
    monkeypatch.setattr(fund_prices, "urlopen", lambda request, timeout: Endless())
    assert fund_prices.fetch(date(2026, 12, 12), date(2026, 12, 28)) == b"{}" * 9
    monkeypatch.setattr(fund_prices, limit, most)
    with pytest.raises(OSError, match="too long an answer"):
        fund_prices.fetch(date(2026, 12, 12), date(2026, 12, 28))


def test_prices_are_asked_for_once_and_kept(monkeypatch):
    asked = answers(monkeypatch, yahoo(PRICES), yahoo(PRICES))
    assert fund_prices.prices(START, NOW.date(), NOW) == PRICES
    assert fund_prices.prices(START, NOW.date(), NOW + timedelta(hours=19)) == PRICES
    assert asked == [(date(2026, 12, 12), date(2026, 12, 28))]
    fund_prices.prices(START, NOW.date(), NOW + timedelta(hours=21))
    assert len(asked) == 2


def test_an_earlier_start_asks_again_and_a_later_one_does_not(monkeypatch):
    early = {date(2026, 11, 2): 90.0, **PRICES}
    asked = answers(monkeypatch, yahoo(PRICES), yahoo(early))
    fund_prices.prices(START, NOW.date(), NOW)
    assert fund_prices.prices(date(2026, 11, 3), NOW.date(), NOW) == early
    assert fund_prices.prices(START, NOW.date(), NOW) == early and len(asked) == 2


@pytest.mark.parametrize("bad", [OSError("down"), b"<html>", b"[]", b'{"chart": {"result": null}}', yahoo(PRICES, "SPY"),
                                 yahoo({date(2026, 12, 24): -1.0}), yahoo({})])
def test_without_a_good_answer_the_last_prices_stay_and_it_waits_an_hour(monkeypatch, bad):
    asked = answers(monkeypatch, yahoo(PRICES), bad, yahoo(PRICES))
    fund_prices.prices(START, NOW.date(), NOW)
    later = NOW + timedelta(hours=21)
    assert fund_prices.prices(START, NOW.date(), later) == PRICES
    assert fund_prices.prices(START, NOW.date(), later + timedelta(minutes=59)) == PRICES and len(asked) == 2
    fund_prices.prices(START, NOW.date(), later + timedelta(minutes=61))
    assert len(asked) == 3


def test_an_answer_with_less_than_the_kept_one_is_not_taken(monkeypatch):
    late = {date(2027, 1, 5): 126.0}
    older = dict(list(PRICES.items())[:2])
    answers(monkeypatch, yahoo(PRICES), yahoo(late), yahoo(older))
    fund_prices.prices(START, NOW.date(), NOW)
    assert fund_prices.prices(START, NOW.date(), NOW + timedelta(hours=21)) == PRICES
    assert fund_prices.prices(START, NOW.date(), NOW + timedelta(hours=23)) == PRICES


def test_an_earlier_start_the_kept_prices_cover_needs_no_answer(monkeypatch):
    answers(monkeypatch, yahoo(PRICES), OSError("down"))
    fund_prices.prices(START, NOW.date(), NOW)
    earlier = START - timedelta(days=1)
    assert min(PRICES) <= earlier and fund_prices.prices(earlier, NOW.date(), NOW) == PRICES


def test_no_answer_and_nothing_kept_gives_no_prices(monkeypatch):
    answers(monkeypatch, OSError("down"))
    assert fund_prices.prices(START, NOW.date(), NOW) == {}
    config.FUND_PRICES_PATH.write_text("not json", encoding="utf-8")
    answers(monkeypatch, yahoo(PRICES))
    assert fund_prices.prices(START, NOW.date(), NOW) == PRICES


# ---------------------------------------------------------------- the page


def page(monkeypatch, db_path: Path, prices: bytes | None):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(config, "DB_PATH", db_path)
    if prices:
        monkeypatch.setattr(fund_prices, "fetch", lambda first, last: prices)
    shown = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not shown.exception
    return shown


def recent(tmp_path: Path) -> tuple[Path, dict[date, float]]:
    """Two readings of one account, ten and one days ago, and a fund that rose by a tenth between them."""
    today = date.today()
    start = today - timedelta(days=10)
    db_path = database(tmp_path, readings=(("fidelity_brokerage", start.isoformat(), 1000.0),
                                           ("fidelity_brokerage", (today - timedelta(days=1)).isoformat(), 1050.0)))
    return db_path, {start - timedelta(days=1): 100.0, **{start + timedelta(days=n): 100.0 for n in range(9)},
                     today - timedelta(days=1): 110.0}


def traces(shown) -> dict[str, dict]:
    [figure] = [json.loads(chart.proto.spec) for chart in shown.get("plotly_chart")
                if any(trace.get("name") == "Net worth" for trace in json.loads(chart.proto.spec)["data"])]
    return {trace["name"]: trace for trace in figure["data"]}


def test_the_page_draws_the_line_with_a_pill_that_hides_it(tmp_path, monkeypatch):
    db_path, prices = recent(tmp_path)
    start_on(monkeypatch, date.today() - timedelta(days=10))
    shown = page(monkeypatch, db_path, yahoo(prices))
    assert traces(shown)["All in S&P 500"]["line"]["dash"] == "dash"
    # from the 2nd to the 8th yesterday's reading stands for last month's end, a day with another price
    words = "can't be compared" if 2 <= date.today().day <= 8 else "than you have"
    assert any("All in S&P 500" in text.value.replace("\\", "") and words in text.value for text in shown.main.caption)
    [pills] = [group for group in shown.main.get("button_group") if "index:" in (group.value or [])]
    shown = pills.set_value([key for key in pills.value if key != "index:"]).run()
    assert "All in S&P 500" not in traces(shown) and "Net worth" in traces(shown)


def note(monkeypatch, read_on: date, today: date | None, month: str, gap: float = 0.0, prices: dict = PRICES) -> str:
    """The note for one investment account of 1,000 read on a day, and a line `gap` above it."""
    import dashboard

    said = []
    start_on(monkeypatch, START)
    monkeypatch.setattr(dashboard.st, "caption", lambda text: said.append(text.replace("\\", "")))
    accounts = pd.DataFrame([{"kind": "brokerage", "balance": 1000.0, "as_of": read_on}])
    dashboard.index_note({"today": today, "latest": month, "total": {month: 1000.0}, "accounts": accounts}, 1000.0 + gap, prices)
    return said[0]


@pytest.mark.parametrize(("gap", "words"), [(250.0, "$1,250, $250 more than you have."), (-250.0, "$750, $250 less than you have."),
                                            (0.0, "$1,000, the same as you have.")])
def test_the_note_compares_on_the_same_days_market(monkeypatch, gap, words):
    text = note(monkeypatch, date(2026, 12, 29), date(2026, 12, 30), "2026-12", gap)
    assert text.startswith(f"All in S&P 500, today, Dec 30: {words}") and text.endswith("Prices from Yahoo Finance to Dec 28.")


def test_the_note_does_not_compare_with_an_older_upload(monkeypatch):
    text = note(monkeypatch, date(2026, 12, 26), date(2026, 12, 31), "2026-12", 1260.0)
    assert "than you have" not in text and "can't be compared until a newer upload" in text
    assert "are from Dec 26 and the fund's price from Dec 31" in text


def test_the_note_of_a_month_end_names_it_and_its_own_price(monkeypatch):
    text = note(monkeypatch, date(2027, 1, 2), None, "2026-12", 10.0)
    assert text.startswith("All in S&P 500, end of December 2026: $1,010, $10 more") and text.endswith("to Dec 31.")


def test_the_note_says_when_the_prices_stopped(monkeypatch):
    text = note(monkeypatch, date(2027, 1, 15), date(2027, 1, 15), "2027-01", 10.0, dict(list(PRICES.items())[:4]))
    assert "than you have" not in text and text.endswith("to Jan 4; it has given none since, so the line stands still.")


def test_the_start_day_and_its_month_are_two_points(tmp_path, monkeypatch):
    import dashboard

    start_on(monkeypatch, START)
    db_path = a_month(tmp_path)
    worth = queries.net_worth(date(2027, 1, 3), db_path)
    figure = dashboard.net_worth_chart(worth["by_account"], worth["total"], ["total", "index:"], worth["estimated"], worth["today"],
                                       queries.index_line(worth, PRICES, db_path), worth["start_point"])
    assert [list(trace.x) for trace in figure.data if trace.name in ("Net worth", "All in S&P 500")] == [["Start", "Dec '26"]] * 2
    assert all(trace.y[0] == 2700.0 for trace in figure.data if trace.name in ("Net worth", "All in S&P 500"))


def test_without_prices_the_tab_says_so_and_still_draws(tmp_path, monkeypatch):
    db_path, _ = recent(tmp_path)
    start_on(monkeypatch, date.today() - timedelta(days=10))
    shown = page(monkeypatch, db_path, None)
    assert "All in S&P 500" not in traces(shown)
    assert any("Yahoo Finance gave no prices" in text.value for text in shown.main.caption)


def test_without_a_start_day_nothing_is_asked(tmp_path, monkeypatch):
    db_path, _ = recent(tmp_path)
    start_on(monkeypatch, None)
    asked = answers(monkeypatch)
    page(monkeypatch, db_path, None)
    assert asked == []
