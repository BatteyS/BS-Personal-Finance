"""desk_send: the allow-listed message the page sends to analyst-desk after an import. Everything here is made up,
on the accounts in tests/accounts.toml, and the only server is one this file starts on 127.0.0.1."""

from __future__ import annotations

import http.client
import json
import socket
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import actions
import config
import desk_send
import queries

HERE = Path(__file__).resolve().parent
SHARED = json.loads((HERE / "desk_message.json").read_text(encoding="utf-8"))  # the same file as in analyst-desk
TOKEN = "made-up-token-made-up-token-made-up-1234"
HEADER = ("Account number,Account name,Symbol,Description,Quantity,Last price,Last price change,Current value,"
          "Today's gain/loss dollar,Today's gain/loss percent,Total gain/loss dollar,Total gain/loss percent,"
          "Percent of account,Cost basis total,Average cost basis,Type")
NUMBERS = ("Z00000001", "Z00000002", "Z00000003", "00004", "240000005", "240000006")


def row(number: str, name: str, symbol: str, quantity: str = "", price: str = "", value: str = "$1.00",
        cost: str = "") -> str:
    """A row with the marker word in every column that must not leave."""
    return (f'{number},{name} MARKER,{symbol},MARKER DESCRIPTION,{quantity},{price},MARKER,"{value}",MARKER,MARKER,'
            f'MARKER,MARKER,MARKER,"{cost}",MARKER,MARKER,')


ROWS = [
    row("240000006", "Cash Management", "SPAXX**", value="$9,999.00"),
    row("Z00000001", "Individual", "SPAXX**", value="$1,500.25"),
    row("Z00000001", "Individual", "ACME", "10.000", "$120.00", "$1,200.00", "$1,000.00"),
    row("Z00000001", "Individual", " -ACME270115C150", "-1", "$2.50", "-$250.00", "-$300.00"),
    row("Z00000001", "Individual", "Pending Activity", value="-$40.00"),
    row("Z00000002", "Joint WROS", "WIDG", "5", "$40.00", "$200.00", "--"),
    row("00004", "ACME CORP", "BROKERAGELINK", "100.00", "$80.00", "$8,000.00", "$7,600.00"),
    row("Z00000003", "ROTH IRA", "FAKEX", "2.500", "$80.00", "$200.00", "$150.00"),
    row("240000005", "HEALTH SAVINGS", "912828YY0", "1000", "$99.50", "$995.00", "$990.00"),
]
FOOTER = ["", '"The data and information in this spreadsheet is provided to you solely for your use."', "",
          "Date downloaded Nov-07-2026 at 1:42 a.m ET", ""]
NAME = "Portfolio_Positions_Nov-07-2026.csv"


def export(folder: Path, rows: list[str] = ROWS, name: str = NAME, header: str = HEADER,
           footer: list[str] = FOOTER) -> Path:
    path = folder / name
    path.write_text("\r\n".join([header, *rows, *footer]), newline="", encoding="utf-8")
    return path


def built(folder: Path, **changes) -> dict:
    found = desk_send.read_export(export(folder, **changes))
    return desk_send.message(found.day, found.accounts)


def reason(folder: Path, **changes) -> str:
    with pytest.raises(desk_send.Unsendable) as refused:
        built(folder, **changes)
    return str(refused.value)


# ---------------------------------------------------------------- what leaves


def test_a_made_up_download_becomes_exactly_the_shared_message(tmp_path):
    assert built(tmp_path, name="MARKER_" + NAME) == SHARED


def test_no_marker_name_or_account_number_leaves(tmp_path):
    text = json.dumps(built(tmp_path, name="MARKER_" + NAME))
    assert "MARKER" not in text and "Cash Management" not in text and "9999" not in text
    for number in NUMBERS:
        assert number not in text


def test_an_account_number_in_a_description_or_a_name_is_dropped_with_it(tmp_path):
    planted = row("Z00000001", "Individual Z00000001", "ACME", "1", "$1.00").replace("MARKER DESCRIPTION", "Z00000001")
    assert "Z00000001" not in json.dumps(built(tmp_path, rows=[planted]))


@pytest.mark.parametrize(("symbol", "quantity", "column"), [
    ("Z00000001", "1", "Symbol"),       # this file's own number
    ("Y98765432", "1", "Symbol"),       # anything shaped like one
    ("123456789", "1", "Symbol"),
    ("00004", "1", "Symbol"),           # a plan number from the Account number column
    ("X00004", "1", "Symbol"),
    ("ACME", "240000005", "Quantity"),  # a shifted column
])
def test_an_account_number_on_its_way_out_stops_everything(tmp_path, symbol, quantity, column):
    rows = [ROWS[1], ROWS[6], ROWS[8], row("Z00000001", "Individual", symbol, quantity, "$1.00")]
    text = reason(tmp_path, rows=rows)
    assert text == f"row 5, {column}, looks like an account number."


@pytest.mark.parametrize("missing", ["Account number", "Symbol", "Quantity", "Last price", "Cost basis total"])
def test_a_renamed_column_stops_it_and_is_named(tmp_path, missing):
    header = HEADER.replace(f"{missing},", "Renamed,", 1)
    assert reason(tmp_path, header=header) == f"no '{missing}' column. The layout may have changed."


def test_a_file_without_a_date_is_not_sent(tmp_path):
    assert reason(tmp_path, name="positions.csv", footer=[]) == "the file has no date."


def test_an_account_that_is_not_set_up_is_reported_not_guessed(tmp_path):
    found = desk_send.read_export(export(tmp_path, rows=[*ROWS, row("Z00000009", "Someone Else", "ACME")]))
    assert found.not_set_up


def test_other_symbols_are_numbered_and_the_same_one_keeps_its_number(tmp_path):
    rows = [row("00004", "ACME CORP", text) for text in ("BROKERAGELINK", "Some Fund", "BROKERAGELINK", "")]
    assert [p["symbol"] for p in built(tmp_path, rows=rows)["positions"]] == ["OTHER1", "OTHER2", "OTHER1", "OTHER3"]


# ---------------------------------------------------------------- sending


class Desk:
    """A stand-in for `desk receive`: it records what it is sent and answers what a test says."""

    def __init__(self) -> None:
        self.received: list[tuple[str, str, dict]] = []
        self.answer: tuple[int, dict] | None = None

    def reply(self, message: dict) -> tuple[int, dict]:
        if self.answer:
            return self.answer
        return 200, {"ok": True, "day": message["day"], "latest": message["day"],
                     "positions": len(message["positions"]),
                     "accounts": len({p["account"] for p in message["positions"]})}


@pytest.fixture
def desk():
    fake = Desk()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.received.append((self.path, self.headers["Authorization"], message))
            code, answer = fake.reply(message)
            body = json.dumps(answer).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    config.DESK_URL_PATH.write_text(f"http://127.0.0.1:{server.server_address[1]}/positions\n", encoding="utf-8")
    config.DESK_TOKEN_PATH.write_text(TOKEN + "\n", encoding="utf-8")
    yield fake
    server.shutdown()
    server.server_close()
    thread.join()


def closed_port() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{probe.getsockname()[1]}/positions"


def test_without_desk_url_nothing_is_sent_and_nothing_is_said(tmp_path):
    [result] = actions.import_files([export(tmp_path)])
    assert "desk" not in result and not config.DESK_OUTBOX_PATH.exists()


def test_an_import_sends_the_message_with_the_token(tmp_path, desk):
    [result] = actions.import_files([export(tmp_path)])
    assert desk.received == [("/positions", f"Bearer {TOKEN}", SHARED)]
    assert (result["desk_state"], result["desk"]) == (
        "sent", "Sent to analyst-desk: 8 positions in 5 accounts as of Nov 7.")
    assert not desk_send.waiting()


def test_the_same_file_twice_sends_the_same_message(tmp_path, desk):
    path = export(tmp_path)
    actions.import_files([path])
    actions.import_files([path])
    assert [message for _, _, message in desk.received] == [SHARED, SHARED]


def test_an_older_day_than_the_desk_has_is_said(tmp_path, desk):
    desk.answer = 200, {"ok": True, "latest": "2026-12-01", "positions": 8, "accounts": 5}
    [result] = actions.import_files([export(tmp_path)])
    assert result["desk"] == "Sent. analyst-desk still shows Dec 1, which is newer."


def test_files_of_one_day_in_one_upload_are_merged_and_two_days_go_apart(tmp_path, desk):
    one = export(tmp_path, rows=ROWS[1:5], name="a_" + NAME)
    two = export(tmp_path, rows=ROWS[5:], name="b_" + NAME)
    other = export(tmp_path, rows=ROWS[7:8], name="Portfolio_Positions_Nov-01-2026.csv")
    results = actions.import_files([two, one, other])
    assert [message["day"] for _, _, message in desk.received] == ["2026-11-01", "2026-11-07"]
    merged = desk.received[1][2]["positions"]
    assert sorted(map(json.dumps, merged)) == sorted(map(json.dumps, SHARED["positions"]))
    assert results[0]["desk"] == results[1]["desk"] and "Nov 1." in results[2]["desk"]


def test_a_later_upload_of_a_day_wins_whole(tmp_path, desk):
    actions.import_files([export(tmp_path)])
    actions.import_files([export(tmp_path, rows=ROWS[7:8], name="later_" + NAME)])
    assert [p["account"] for p in desk.received[-1][2]["positions"]] == ["Roth IRA"]


def test_a_stopped_receiver_keeps_the_message_until_it_is_accepted(tmp_path, desk):
    url = config.DESK_URL_PATH.read_text(encoding="utf-8")
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    [result] = actions.import_files([export(tmp_path)])
    assert result["desk_state"] == "waiting" and "Send now" in result["desk"]
    assert desk_send.waiting() and "MARKER" not in config.DESK_OUTBOX_PATH.read_text(encoding="utf-8")
    assert TOKEN not in config.DESK_OUTBOX_PATH.read_text(encoding="utf-8")
    config.DESK_URL_PATH.write_text(url, encoding="utf-8")
    assert [outcome.state for outcome in desk_send.send_pending().values()] == ["sent"]
    assert desk.received[-1][2] == SHARED and not desk_send.waiting()


def three_days_waiting(folder: Path) -> list[str]:
    """Three days' messages kept while analyst-desk was off; returns the days."""
    url = config.DESK_URL_PATH.read_text(encoding="utf-8")
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    for day in ("02", "03", "04"):
        actions.import_files([export(folder, name=f"Portfolio_Positions_Jan-{day}-2026.csv")])
    config.DESK_URL_PATH.write_text(url, encoding="utf-8")
    return ["2026-01-02", "2026-01-03", "2026-01-04"]


def test_one_wait_is_enough_to_know_that_nothing_is_there(tmp_path, desk, monkeypatch):
    days = three_days_waiting(tmp_path)
    with socket.socket() as silent:  # it takes the connection and never answers
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        config.DESK_URL_PATH.write_text(f"http://127.0.0.1:{silent.getsockname()[1]}/positions", encoding="utf-8")
        monkeypatch.setattr(desk_send, "TIMEOUT_SECONDS", 0.2)
        tried, post = [], desk_send._post
        monkeypatch.setattr(desk_send, "_post", lambda body: tried.append(body["day"]) or post(body))
        outcomes = desk_send.send_pending()
    assert tried == days[:1]
    assert {day: outcome.state for day, outcome in outcomes.items()} == dict.fromkeys(days, "waiting")
    assert sorted(desk_send._read_state()["pending"]) == days


def test_a_day_the_desk_cannot_take_does_not_hold_up_the_later_ones(tmp_path, desk, monkeypatch):
    days = three_days_waiting(tmp_path)
    reply = desk.reply
    monkeypatch.setattr(desk, "reply", lambda sent: (500, {}) if sent["day"] == days[0] else reply(sent))
    assert [outcome.state for outcome in desk_send.send_pending().values()] == ["waiting", "sent", "sent"]
    assert list(desk_send._read_state()["pending"]) == days[:1]


def test_a_day_the_desk_hangs_up_on_does_not_hold_up_the_later_ones(tmp_path, desk, monkeypatch):
    days = three_days_waiting(tmp_path)
    post = http.client.HTTPConnection.getresponse
    answers = iter([http.client.RemoteDisconnected("closed")])

    def getresponse(connection):
        for error in answers:
            raise error
        return post(connection)

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", getresponse)
    assert [outcome.state for outcome in desk_send.send_pending().values()] == ["waiting", "sent", "sent"]
    assert list(desk_send._read_state()["pending"]) == days[:1]


@pytest.mark.parametrize(("answer", "kept"), [
    ((401, {"error": "the token is wrong"}), True),
    ((400, {"error": "day is in the future"}), False),
])
def test_a_refusal_says_why(tmp_path, desk, answer, kept):
    desk.answer = answer
    [result] = actions.import_files([export(tmp_path)])
    assert result["desk"] == f"Not sent: analyst-desk refused it: {answer[1]['error']}."
    assert desk_send.waiting() is kept


def test_a_missing_token_is_said_and_the_message_waits(tmp_path, desk):
    config.DESK_TOKEN_PATH.unlink()
    [result] = actions.import_files([export(tmp_path)])
    assert result["desk"] == "Not sent: desk.token is missing or unreadable." and desk_send.waiting()
    assert not desk.received


def test_a_refused_file_sends_nothing_and_drops_the_day_that_waited(tmp_path, desk):
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    actions.import_files([export(tmp_path)])
    bad = export(tmp_path, rows=[row("Z00000001", "Individual", "Z00000001")], name="bad_" + NAME)
    [result] = actions.import_files([bad])
    assert result["desk"] == "Not sent: row 2, Symbol, looks like an account number."
    assert not desk_send.waiting() and not desk.received


def test_an_account_to_add_holds_the_whole_day_until_it_is_added(tmp_path, desk, monkeypatch):
    known = export(tmp_path, rows=ROWS[1:5], name="a_" + NAME)
    new = export(tmp_path, rows=[row("Z00000009", "Someone Else", "WIDG")], name="b_" + NAME)
    results = actions.import_files([known, new])
    assert [result["desk"] for result in results] == ["Not sent: click **Add them** first. A form opens at the top of the page."] * 2
    assert not desk.received
    monkeypatch.setitem(config.ACCOUNTS, "extra", {
        "institution": "fidelity", "kind": "brokerage", "cap_key": None, "name": "Extra",
        "fidelity_label": "SOMEONE ELSE"})
    [again] = actions.import_files([new])  # what "Add them" does: the skipped file alone
    assert again["desk_state"] == "sent"
    assert len(desk.received[-1][2]["positions"]) == 5


def test_the_inbox_sends_what_it_imports(desk, monkeypatch):
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 0)
    config.INBOX_DIR.mkdir(parents=True)
    export(config.INBOX_DIR)
    [result] = actions.import_inbox()["results"]
    assert result["desk_state"] == "sent" and desk.received[-1][2] == SHARED


def test_a_bank_feeds_day_isnt_sent_over_your_own(tmp_path, desk):
    actions.import_files([export(tmp_path)])
    fed = export(tmp_path, [line + "snaptrade" for line in ROWS], "feed_" + NAME, HEADER + ",Feed")
    [result] = actions.import_files([fed])
    assert result["kept"] and "desk" not in result and len(desk.received) == 1


def test_a_typed_balance_doesnt_keep_a_feeds_day_from_the_desk(tmp_path, desk):
    actions.record_balance("fidelity_roth", date(2026, 11, 7), 210)
    [result] = actions.import_files([export(tmp_path, [line + "snaptrade" for line in ROWS], header=HEADER + ",Feed")])
    assert result["kept"] == 1 and result["desk_state"] == "sent" and len(desk.received) == 1


def test_a_failure_in_sending_never_fails_the_import(tmp_path, desk, monkeypatch):
    monkeypatch.setattr(desk_send, "read_export", lambda path: 1 / 0)
    [result] = actions.import_files([export(tmp_path)])
    assert result["rows_read"] == 9 and result["desk"] == "Not sent: something went wrong (ZeroDivisionError)."


# ---------------------------------------------------------------- a file Finance itself refuses


BAD_AMOUNT = row("240000005", "HEALTH SAVINGS", "912828YY0", "1000", "$99.50", "abc", "$990.00")


UNREADABLE = "Not sent: a positions file of this day has a Current value this app can't read (row 2)."


def test_a_file_the_loader_refuses_holds_back_its_whole_day(tmp_path, desk):
    good = export(tmp_path, rows=ROWS[1:5], name="a_" + NAME)
    bad = export(tmp_path, name="b_" + NAME, header=HEADER.replace("Current value,", "Renamed,"))
    results = actions.import_files([good, bad])
    assert "error" in results[1] and not desk.received
    assert results[0]["desk"] == "Not sent: another file of this day couldn't be imported."


def test_an_account_finance_left_out_holds_back_its_whole_day(tmp_path, desk):
    """analyst-desk replaces the day it is sent, so without that account it would show it as holding nothing."""
    good = export(tmp_path, rows=ROWS[1:5], name="a_" + NAME)
    results = actions.import_files([good, export(tmp_path, rows=[BAD_AMOUNT, *ROWS[5:8]], name="b_" + NAME)])
    assert results[1]["unread"] == ["912828YY0 in Fidelity HSA"] and results[1]["accounts"] == 3
    assert [result["desk"] for result in results] == [UNREADABLE] * 2
    assert not desk.received and not desk_send.waiting()


def test_an_unreadable_value_in_an_account_the_desk_never_gets_stops_nothing(tmp_path, desk):
    rows = [row("240000006", "Cash Management", "SPAXX**", value="--"), *ROWS[1:]]
    [result] = actions.import_files([export(tmp_path, rows=rows)])
    assert result["unread"] == ["SPAXX in Cash Management"] and desk.received[-1][2] == SHARED


def test_a_refused_download_is_known_by_its_footer(tmp_path, desk):
    good = export(tmp_path, rows=ROWS[1:5])
    bad = export(tmp_path, header=HEADER.replace("Current value,", "Renamed,"), name="renamed.csv")
    actions.import_files([good, bad])
    assert not desk.received


def test_a_refused_file_of_no_known_day_holds_back_the_upload(tmp_path, desk):
    good = export(tmp_path, rows=ROWS[1:5])
    bad = export(tmp_path, rows=[BAD_AMOUNT], name="positions.csv", footer=[])
    results = actions.import_files([good, bad])
    assert not desk.received
    assert results[0]["desk"] == "Not sent: a positions file in this upload couldn't be imported and has no date."


def test_a_refused_file_alone_drops_the_day_that_waited(tmp_path, desk):
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    actions.import_files([export(tmp_path)])
    actions.import_files([export(tmp_path, rows=[BAD_AMOUNT], name="bad_" + NAME)])
    assert not desk_send.waiting()


def test_another_bank_file_that_is_refused_holds_nothing_back(tmp_path, desk):
    history = tmp_path / "History.csv"
    history.write_text("\r\n".join(["Run Date,Account,Action,Amount ($)", "11/07/2026,Individual,MARKER,abc",
                                    *FOOTER]), newline="", encoding="utf-8")
    results = actions.import_files([export(tmp_path), history])
    assert "error" in results[1] and results[0]["desk_state"] == "sent"


def test_the_inbox_holds_back_a_day_with_a_refused_file(desk, monkeypatch):
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 0)
    config.INBOX_DIR.mkdir(parents=True)
    export(config.INBOX_DIR, rows=ROWS[1:5], name="a_" + NAME)
    export(config.INBOX_DIR, rows=[BAD_AMOUNT], name="b_" + NAME)
    actions.import_inbox()
    assert not desk.received


def test_add_them_does_not_send_part_of_a_day_that_had_a_refused_file(tmp_path, desk, monkeypatch):
    new = export(tmp_path, rows=[row("Z00000009", "Someone Else", "WIDG")], name="a_" + NAME)
    bad = export(tmp_path, rows=[BAD_AMOUNT], name="b_" + NAME)
    actions.import_files([new, bad])
    monkeypatch.setitem(config.ACCOUNTS, "extra", {
        "institution": "fidelity", "kind": "brokerage", "cap_key": None, "name": "Extra",
        "fidelity_label": "SOMEONE ELSE"})
    [again] = actions.import_files([new])
    assert not desk.received
    assert again["desk"] == UNREADABLE
    mended = export(tmp_path, rows=ROWS[8:9], name="c_" + NAME)  # downloaded again, and right this time
    results = actions.import_files([new, mended])
    assert [result["desk_state"] for result in results] == ["sent", "sent"]
    assert len(desk.received[-1][2]["positions"]) == 2


# ---------------------------------------------------------------- an address with no host, and figures


def test_a_url_with_no_host_is_said_not_raised(tmp_path, desk):
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    actions.import_files([export(tmp_path)])
    config.DESK_URL_PATH.write_text("http:/127.0.0.1/positions", encoding="utf-8")
    [outcome] = desk_send.send_pending().values()
    assert outcome.text == "Not sent: desk.url doesn't hold an http address."


def test_send_pending_never_raises(tmp_path, desk, monkeypatch):
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    actions.import_files([export(tmp_path)])
    monkeypatch.setattr(desk_send, "_post", lambda body: 1 / 0)
    [outcome] = desk_send.send_pending().values()
    assert outcome.text == "Not sent: something went wrong (ZeroDivisionError)."


@pytest.mark.parametrize(("symbol", "quantity", "price", "column"), [
    ("ACME", "1.240000005", "$1.00", "Quantity"),   # digits past the sixth decimal are sent too
    ("ACME", "1", "$0.240000005", "Last price"),
    ("X240000C005", "1", "$1.00", "Symbol"),        # a number split around an option's C or P
])
def test_an_account_number_hidden_in_a_figure_or_an_option_stops_everything(tmp_path, symbol, quantity, price, column):
    rows = [ROWS[8], row("Z00000001", "Individual", symbol, quantity, price)]
    assert reason(tmp_path, rows=rows) == f"row 3, {column}, looks like an account number."


# ---------------------------------------------------------------- the page forgets old notes


def test_an_old_waiting_note_goes_once_the_day_is_sent(tmp_path, desk):
    from streamlit.testing.v1 import AppTest

    url = config.DESK_URL_PATH.read_text(encoding="utf-8")
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    path = export(tmp_path)
    actions.import_files([path])
    page = AppTest.from_file(str(HERE.parent / "dashboard.py"), default_timeout=60).run()
    assert any("Not sent yet" in warning.value for warning in page.sidebar.warning)
    config.DESK_URL_PATH.write_text(url, encoding="utf-8")
    actions.import_files([path])  # sent from elsewhere: another tab
    page = page.run()
    assert not any("Not sent yet" in warning.value for warning in page.sidebar.warning)


def test_a_new_import_drops_the_earlier_note(tmp_path, desk, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 0)
    url = config.DESK_URL_PATH.read_text(encoding="utf-8")
    config.DESK_URL_PATH.write_text(closed_port(), encoding="utf-8")
    actions.import_files([export(tmp_path)])
    page = AppTest.from_file(str(HERE.parent / "dashboard.py"), default_timeout=60).run()
    assert any("Not sent yet" in warning.value for warning in page.sidebar.warning)
    config.DESK_URL_PATH.write_text(url, encoding="utf-8")
    [button] = [button for button in page.sidebar.button if button.label == "Send now"]
    page = button.click().run()
    assert desk.received[-1][2] == SHARED
    assert any("Sent to analyst-desk" in caption.value for caption in page.sidebar.caption)
    assert not [button for button in page.sidebar.button if button.label == "Send now"]
    assert any("as of Nov 7" in caption.value for caption in page.sidebar.caption)
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    export(config.INBOX_DIR, rows=ROWS[7:8], name="Portfolio_Positions_Nov-09-2026.csv",
           footer=[])
    [check] = [button for button in page.sidebar.button if button.label == "Check inbox"]
    page = check.click().run()
    captions = [caption.value for caption in page.sidebar.caption]
    assert any("as of Nov 9" in box.value for box in page.sidebar.success)
    assert not any("Sent" in text and "as of Nov 7" in text for text in captions)


def test_the_same_file_uploaded_again_opens_the_form_for_its_new_accounts(tmp_path, monkeypatch):
    new = [row("Z00000009", "Someone Else", "WIDG")]
    first = actions.save_upload(NAME, export(tmp_path, rows=ROWS[1:5] + new).read_bytes())
    [result] = actions.import_files([first])
    [label] = result["skipped"]
    assert "unknown" not in result  # the message and Add them, first
    again = actions.save_upload(NAME, first.read_bytes())
    [result] = actions.import_files([again])
    assert (result["unknown"], result["labels"], result["skipped"]) == ("fidelity", [label], [label])


def test_the_page_says_the_form_opens_at_the_top_and_names_it(tmp_path, desk):
    page = page_with(actions.import_files([upload(tmp_path)]))
    warnings = " ".join(warning.value for warning in page.sidebar.warning)
    assert "a form opens at the top of the page" in warnings and "A form opens at the top of the page" in warnings
    [button] = [button for button in page.sidebar.button if button.label == "Add them"]
    page = button.click().run()
    assert not page.exception
    assert [heading.value for heading in page.main.subheader][0] == "Add a Fidelity account"
    warnings = " ".join(warning.value for warning in page.sidebar.warning)
    assert "form at the top of the page" in warnings and "click **Add them**" not in warnings
    assert any("Fidelity positions" in caption.value for caption in page.sidebar.caption)  # still says what it read


NEW = [row("Z00000009", "Someone Else", "WIDG")]


def upload(folder: Path, name: str = "one_" + NAME, **changes) -> Path:
    """A positions export with an account that isn't yours, saved as an upload is."""
    path = export(folder, name=name, **{"rows": ROWS[1:5] + NEW, **changes})
    return actions.save_upload(NAME, path.read_bytes())


def page_with(results: list[dict]):
    from streamlit.testing.v1 import AppTest

    page = AppTest.from_file(str(HERE.parent / "dashboard.py"), default_timeout=60)
    page.session_state["import_results"] = results
    return page.run()


def test_a_second_download_of_the_same_positions_opens_the_form(tmp_path):
    actions.import_files([upload(tmp_path)])
    footer = [line.replace("1:42 a.m", "11:55 a.m") for line in FOOTER]
    [result] = actions.import_files([upload(tmp_path, footer=footer)])
    assert result["unknown"] == "fidelity"


def test_an_account_skipped_earlier_in_the_session_opens_the_form(tmp_path):
    earlier = actions.import_files([upload(tmp_path)])
    moved = [*ROWS[1:4], row("Z00000009", "Someone Else", "WIDG", "2", "$1.00", "$2.00")]
    results = actions.import_files([upload(tmp_path, rows=moved)])
    assert "unknown" not in results[0]  # other prices: not the same file
    actions.open_forms_for_skipped_again(results, earlier)
    assert (results[0]["unknown"], results[0]["labels"]) == ("fidelity", results[0]["skipped"])
    fresh = actions.import_files([upload(tmp_path, rows=ROWS[1:3] + NEW)])
    actions.open_forms_for_skipped_again(fresh, [])
    assert "unknown" not in fresh[0]


def test_what_is_typed_in_the_form_stays_when_the_file_comes_in_again(tmp_path):
    actions.import_files([upload(tmp_path)])
    [first] = actions.import_files([upload(tmp_path)])
    page = page_with([first])
    [name] = [box for box in page.main.text_input if box.label == "Its name on this page"]
    page = name.set_value("My typed name").run()
    again = actions.import_files([upload(tmp_path)])
    actions.open_forms_for_skipped_again(again, [first])  # as the Import button does
    page.session_state["import_results"] = again
    page = page.run()
    assert not page.exception
    assert [box.value for box in page.main.text_input if box.label == "Its name on this page"] == ["My typed name"]


@pytest.mark.parametrize("button", ["Check inbox", "Try held files again"])
def test_a_form_that_a_click_opens_is_brought_into_view(monkeypatch, button):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 0)
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    unknown = "Posted,What,How much\n11/02/2026,SHOP,-1.00\n"
    if button == "Try held files again":
        (config.INBOX_DIR / "other.csv").write_text(unknown, encoding="utf-8")
        actions.import_inbox()
    page = AppTest.from_file(str(HERE.parent / "dashboard.py"), default_timeout=60).run()
    assert "shown_forms" not in page.session_state
    if button == "Check inbox":
        (config.INBOX_DIR / "other.csv").write_text(unknown, encoding="utf-8")
    [click] = [each for each in page.sidebar.button if each.label == button]
    page = click.click().run()
    assert not page.exception and page.session_state["shown_forms"] == 1


def test_accounts_added_by_the_form_are_drawn_at_once(tmp_path):
    actions.import_files([upload(tmp_path)])
    page = page_with(actions.import_files([upload(tmp_path)]))
    [save] = [each for each in page.main.button if each.label == "Save and import"]
    page = save.click().run()
    assert not page.exception
    [pills] = [each for each in page.get("button_group") if each.label == "Lines"]
    assert len(pills.value) == len(pills.options)


# ---------------------------------------------------------------- what a finished upload says


def boxes(results: list[dict]) -> list[str]:
    page = page_with(results).run()
    assert not page.exception
    return [box.value for box in page.sidebar.success]


def test_a_finished_upload_says_so_in_a_green_box(tmp_path, desk):
    first = actions.save_upload(NAME, export(tmp_path).read_bytes())
    [box] = boxes(actions.import_files([first]))
    assert box.startswith("**Imported.** Portfolio") and "6 accounts as of Nov 7" in box
    assert "Every account" not in box


def test_the_same_file_again_says_it_was_here_and_where_newer_values_come_from(tmp_path, desk):
    first = actions.save_upload(NAME, export(tmp_path).read_bytes())
    actions.import_files([first])
    results = actions.import_files([actions.save_upload(NAME, first.read_bytes())])
    [box] = boxes(results)
    assert box.startswith("**Already imported.**") and "as of Nov 7" in box
    assert "Every account in it is set up" in box and "totals were here already" in box
    assert "download the positions at Fidelity again" in box
    assert "download" not in queries.import_words(results[0], date(2026, 11, 8), date(2026, 11, 7))  # as new as can be


def test_an_old_file_is_not_told_to_download_what_is_here_already(tmp_path, desk):
    first = actions.save_upload(NAME, export(tmp_path).read_bytes())
    newer = export(tmp_path, name="Portfolio_Positions_Nov-09-2026.csv", footer=[])
    actions.import_files([first, newer])
    [box] = boxes(actions.import_files([first]))
    assert "The newest positions here are from Nov 9." in box and "download" not in box


def test_a_file_with_an_account_still_to_add_gets_the_message_and_no_green_box(tmp_path):
    page = page_with(actions.import_files([upload(tmp_path)])).run()
    assert not page.exception and not page.sidebar.success
    assert any("Click Add them" in warning.value for warning in page.sidebar.warning)


def test_a_transactions_file_says_how_many_rows_were_new(tmp_path):
    path = tmp_path / "amex.csv"
    path.write_text("Date,Description,Amount\n10/14/2026,CORNER CAFE,12.50\n10/15/2026,PAWS VET,20.00\n", encoding="utf-8")
    assert boxes(actions.import_files([path])) == ["**Imported.** amex.csv: 2 rows, 2 new."]
    assert boxes(actions.import_files([path])) == ["**Already imported.** amex.csv: 2 rows, none new."]


@pytest.mark.parametrize("empty", ["positions", "amex"])
def test_a_file_without_rows_does_not_pass_for_an_import(tmp_path, empty):
    path = tmp_path / "amex.csv"
    path.write_text("Date,Description,Amount\n", encoding="utf-8")
    page = page_with(actions.import_files([export(tmp_path, rows=[]) if empty == "positions" else path])).run()
    assert not page.exception and not page.sidebar.success
    assert any("Nothing to import" in box.value for box in page.sidebar.info)
