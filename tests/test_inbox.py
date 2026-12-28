"""Phase 7a: the inbox, the bank's own category on Amex rows, suggestions, and saving many rules at
once. See docs/spec.md, Easier updates and finer detail. Every file and row is made up."""

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

import actions
import categorize
import config
import db
import load
import queries

DASHBOARD = str(Path(__file__).resolve().parent.parent / "dashboard.py")

AMEX_PLAIN = """\
Date,Description,Amount
10/03/2026,CORNER CAFE CHICAGO IL,18.40
10/04/2026,AplPay PAWS VET 0042 CHICAGO IL,80.00
"""
# The detailed download, its columns as in a real one (Dec 2026). Some may also have Card Member and
# Account #, as test_load.py has them.
AMEX_DETAILED = """\
Date,Description,Amount,Extended Details,Appears On Your Statement As,Address,City/State,Zip Code,Country,Reference,Category
10/03/2026,CORNER CAFE CHICAGO IL,18.40,,CORNER CAFE,1 EXAMPLE ST,"ANYTOWN
IL",00000,UNITED STATES,'1',Restaurant-Restaurant
10/04/2026,AplPay PAWS VET 0042 CHICAGO IL,80.00,,PAWS VET,2 EXAMPLE ST,"ANYTOWN
IL",00000,UNITED STATES,'2',Merchandise & Supplies-Pet Supplies
"""
INSTANTLY = -5  # a settle wait that counts a file written just now, even when its change time is ahead of the clock
UNKNOWN = "Posted,Memo,Value\n10/03/2026,SECRET MEMO TEXT,-5.00\n"


@pytest.fixture(autouse=True)
def settled_at_once(monkeypatch):
    """No wait for a file to settle; conftest gives each test its own empty data folder and inbox."""
    # A file written here is new by its change time, which no test can set back, so a file counts as
    # settled at once; the tests of settling set the wait back to the real one. Below zero, because
    # on Windows a new file's change time (its creation time) can land a moment ahead of time.time(),
    # and with no allowance for that such a file was sometimes passed over until the next check.
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", INSTANTLY)


def drop(name: str, text: str, settled: bool = True) -> Path:
    """Put a file in the inbox; settled means old enough to be taken."""
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    path = config.INBOX_DIR / name
    path.write_text(text, encoding="utf-8")
    if settled:
        os.utime(path, (time.time() - 60, time.time() - 60))
    return path


def stored(column: str = "category") -> dict[str, str]:
    with closing(db.connect()) as connection:
        return dict(connection.execute(f"SELECT description, {column} FROM transactions").fetchall())


# ---------------------------------------------------------------- the inbox


def test_a_file_in_the_inbox_imports_as_an_upload_would_and_leaves_the_inbox():
    drop("activity.csv", AMEX_PLAIN)
    outcome = actions.import_inbox()
    assert outcome["busy"] is False
    [result] = outcome["results"]
    assert result["rows_new"] == 2 and result["inbox"] == "activity.csv" and not result.get("held")
    assert result["file"].endswith("_activity.csv")  # the upload's timestamped name
    assert [path.name for path in config.EXPORTS_DIR.iterdir()] == [result["file"]]
    assert actions.inbox_files() == [] and not (config.INBOX_DIR / "activity.csv").exists()
    assert set(stored().values()) == {"uncategorized"}  # the rules ran: rows are categorized, by none here


def test_checking_twice_imports_nothing_twice():
    drop("activity.csv", AMEX_PLAIN)
    actions.import_inbox()
    drop("activity.csv", AMEX_PLAIN)  # the same download saved again
    [result] = actions.import_inbox()["results"]
    assert result["rows_new"] == 0 and result["rows_duplicate"] == 2


def test_the_inbox_passes_over_what_isnt_an_export_yet(monkeypatch):
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 5)
    drop("activity.csv", AMEX_PLAIN, settled=False)  # still being written
    drop("._activity.csv", "Mac metadata")  # what a Mac leaves on a network share
    drop(".DS_Store", "x")
    drop("notes.txt", "x")
    drop("activity.csv.crdownload", "x")
    assert actions.inbox_files() == []
    assert actions.import_inbox()["results"] == []
    assert (config.INBOX_DIR / "activity.csv").exists()
    assert actions.inbox_files(now=time.time() + 60) == [config.INBOX_DIR / "activity.csv"]


def test_a_file_it_cant_read_is_held_with_its_reason_never_its_lines():
    drop("bank.csv", UNKNOWN)
    drop("activity.csv", AMEX_PLAIN)
    results = actions.import_inbox()["results"]
    held = next(result for result in results if result["inbox"] == "bank.csv")
    assert held["held"] and held["unknown"] == "csv" and Path(held["path"]).parent == config.EXPORTS_DIR
    assert actions.held_files() == [config.INBOX_DIR / "held" / "bank.csv"]
    why = (config.INBOX_DIR / "held" / "bank.csv.why.txt").read_text(encoding="utf-8")
    assert "teach" in why and "SECRET" not in why
    assert actions.inbox_files() == []  # the Amex file beside it imported all the same
    actions.release_held("bank.csv")  # as finish_teaching does once it is taught
    assert actions.held_files() == [] and not (config.INBOX_DIR / "held" / "bank.csv.why.txt").exists()


def test_held_files_go_back_in_the_inbox_to_try_again():
    drop("bank.csv", UNKNOWN)
    actions.import_inbox()
    assert actions.retry_held() == ["bank.csv"]
    assert actions.held_files() == [] and actions.inbox_files() == [config.INBOX_DIR / "bank.csv"]


def test_a_file_still_copying_waits_even_with_an_old_modified_time(monkeypatch):
    """A copy can carry the original's modified time; the file system's own change time says it is new."""
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 5)
    drop("activity.csv", AMEX_PLAIN)  # modified time a minute ago, written just now
    assert actions.inbox_files() == []
    assert actions.inbox_files(now=time.time() + 60) == [config.INBOX_DIR / "activity.csv"]
    assert actions.inbox_files(settled=["activity.csv"]) == [config.INBOX_DIR / "activity.csv"]


def test_a_time_from_a_clock_ahead_of_ours_is_passed_over(monkeypatch):
    monkeypatch.setattr(actions, "INBOX_SETTLE_SECONDS", 5)
    path = drop("activity.csv", AMEX_PLAIN)
    ahead = time.time() + 3600  # the share's machine an hour fast
    os.utime(path, (ahead, ahead))
    assert actions.inbox_files(now=time.time() + 60) == [path]  # settles by the change time instead


def test_a_positions_file_with_accounts_to_add_is_held_not_lost(monkeypatch):
    def with_skipped(paths, db_path=None, imported_at=None):
        return [{"file": paths[0].name, "institution": load.POSITIONS, "rows_read": 3, "rows_new": 1,
                 "rows_duplicate": 0, "imported_at": imported_at, "as_of": "2026-11-07", "accounts": 1,
                 "skipped": ["NEW ACCOUNT"], "path": str(paths[0]), "matched": ["fidelity_cash"]}]

    monkeypatch.setattr(load, "load_files", with_skipped)
    drop("Portfolio_Positions_Nov-07-2026.csv", "made up")
    [result] = actions.import_inbox()["results"]
    assert result["held"] and actions.held_files()[0].name == "Portfolio_Positions_Nov-07-2026.csv"
    why = (config.INBOX_DIR / "held" / "Portfolio_Positions_Nov-07-2026.csv.why.txt").read_text(encoding="utf-8")
    assert "NEW ACCOUNT" in why and "Add them" in why


def test_a_categories_file_that_cant_be_read_stops_saving_rules_before_any_is_written(tmp_path):
    rows = merchant_rows(tmp_path)
    before = config.RULES_PATH.read_text(encoding="utf-8")
    config.CATEGORIES_PATH.write_text('spending = ["groceries"]\n', encoding="utf-8")  # a built-in: refused
    cafe = next(row for row in rows if row["merchant"] == "CORNER CAFE CHICAGO IL") | {"category": "dining"}
    with pytest.raises(config.CategoriesError):
        actions.add_rules([cafe])
    assert config.RULES_PATH.read_text(encoding="utf-8") == before  # so a second click can't add it twice


def test_a_file_that_crashes_the_loader_is_held_and_the_rest_still_import(monkeypatch):
    drop("a_bad.csv", AMEX_PLAIN)
    drop("b_good.csv", AMEX_PLAIN.replace("CORNER CAFE", "OTHER CAFE"))
    real = load.load_files

    def flaky(paths, db_path=None, imported_at=None):
        if "a_bad" in paths[0].name:
            raise ValueError("boom")
        return real(paths, db_path, imported_at)

    monkeypatch.setattr(load, "load_files", flaky)
    results = actions.import_inbox()["results"]
    assert [result.get("held", False) for result in results] == [True, False]
    assert "ValueError: boom" in results[0]["error"]
    assert "OTHER CAFE CHICAGO IL" in stored()


def test_a_stop_partway_leaves_the_file_in_the_inbox_and_frees_the_lock(monkeypatch):
    drop("activity.csv", AMEX_PLAIN)

    def interrupted(paths, db_path=None, imported_at=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(load, "load_files", interrupted)
    with pytest.raises(KeyboardInterrupt):
        actions.import_inbox()
    assert actions.inbox_files() == [config.INBOX_DIR / "activity.csv"]
    assert not (config.INBOX_DIR / actions.LOCK_NAME).exists()


def test_another_session_importing_leaves_the_files_alone():
    drop("activity.csv", AMEX_PLAIN)
    (config.INBOX_DIR / actions.LOCK_NAME).write_text("another tab", encoding="utf-8")
    assert actions.import_inbox() == {"busy": True}
    assert actions.inbox_files() == [config.INBOX_DIR / "activity.csv"]


def test_a_lock_left_by_an_import_that_died_is_taken_over():
    drop("activity.csv", AMEX_PLAIN)
    lock = config.INBOX_DIR / actions.LOCK_NAME
    lock.write_text("long ago", encoding="utf-8")
    os.utime(lock, (time.time() - actions.INBOX_LOCK_SECONDS - 60,) * 2)
    outcome = actions.import_inbox()
    assert outcome["busy"] is False and outcome["results"][0]["rows_new"] == 2
    assert not lock.exists()


def test_releasing_a_lock_another_session_took_over_leaves_that_lock_alone():
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    lock = config.INBOX_DIR / actions.LOCK_NAME
    with actions.inbox_lock(config.INBOX_DIR) as mine:
        assert mine
        lock.write_text("2026-10-04T09:00:00-05:00 another session", encoding="utf-8")  # it took ours over, as stale
    assert lock.read_text(encoding="utf-8") == "2026-10-04T09:00:00-05:00 another session"
    lock.unlink()
    with actions.inbox_lock(config.INBOX_DIR) as mine:
        assert mine and lock.exists()
    assert not lock.exists()  # its own lock is still released


def stale_lock():
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    lock = config.INBOX_DIR / actions.LOCK_NAME
    lock.write_text("long ago", encoding="utf-8")
    os.utime(lock, (time.time() - actions.INBOX_LOCK_SECONDS - 60,) * 2)
    return lock


def test_two_sessions_that_saw_the_same_stale_lock_cannot_both_take_it_over():
    lock = stale_lock()
    now = time.time()
    first = actions.take_over_stale(lock, now)
    assert first and lock.read_text(encoding="utf-8") == first
    # The second one acts on what it saw before: it must not remove the first one's fresh lock.
    assert actions.take_over_stale(lock, now) is None
    assert lock.read_text(encoding="utf-8") == first
    with actions.inbox_lock(config.INBOX_DIR) as second:
        assert not second
    assert lock.read_text(encoding="utf-8") == first
    assert not (config.INBOX_DIR / (actions.LOCK_NAME + ".takeover")).exists()


def test_a_session_that_cant_get_the_takeover_guard_leaves_the_lock_alone():
    lock = stale_lock()
    guard = config.INBOX_DIR / (actions.LOCK_NAME + ".takeover")
    guard.write_text("", encoding="utf-8")  # another session is mid-takeover
    assert actions.take_over_stale(lock, time.time()) is None
    assert lock.read_text(encoding="utf-8") == "long ago"
    with actions.inbox_lock(config.INBOX_DIR) as mine:
        assert not mine


def test_a_takeover_guard_left_by_a_dead_session_is_cleared():
    lock = stale_lock()
    guard = config.INBOX_DIR / (actions.LOCK_NAME + ".takeover")
    guard.write_text("", encoding="utf-8")
    os.utime(guard, (time.time() - actions.TAKEOVER_GUARD_SECONDS - 5,) * 2)
    with actions.inbox_lock(config.INBOX_DIR) as mine:
        assert mine
    assert not guard.exists() and not lock.exists()


def test_a_session_that_finds_the_lock_gone_after_the_guard_takes_it_by_create():
    lock = stale_lock()
    lock.unlink()  # released between the age check and the takeover
    token = actions.take_over_stale(lock, time.time())
    assert token and lock.read_text(encoding="utf-8") == token


# A spawned session starts a fresh Python and imports the app before it reaches the barrier.
# On Windows under a full suite run, six of them took more than a minute to get there, so
# start-up gets its own generous limit. The race itself starts only once all six are in.
STARTUP_SECONDS = 300


def _race(inbox, start, results, answered, done):
    import actions as acts
    from pathlib import Path
    for _ in range(5):
        start.wait(STARTUP_SECONDS)  # every session has loaded, so they start together whatever the machine's speed
        with acts.inbox_lock(Path(inbox)) as mine:
            results.put(bool(mine))
            answered.wait(STARTUP_SECONDS)  # a holder lets go only once all six have answered, so a second True means two at once
        done.wait(STARTUP_SECONDS)  # every lock is let go before the round is looked at


def test_sessions_racing_on_a_stale_lock_in_separate_processes_never_both_hold_it(monkeypatch):
    import multiprocessing
    # A spawned session runs the program that started the tests once more, and one that takes the first
    # folder off its path would take this file's: so it is in there twice.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    context = multiprocessing.get_context("spawn")
    start, answered, done = context.Barrier(7), context.Barrier(6), context.Barrier(7)  # 7: this test joins them
    results = context.Queue()
    sessions = [context.Process(target=_race, args=(str(config.INBOX_DIR), start, results, answered, done))
                for _ in range(6)]
    for session in sessions:
        session.start()
    try:
        for _ in range(5):
            lock = stale_lock()
            start.wait(STARTUP_SECONDS)
            held = [results.get(timeout=STARTUP_SECONDS) for _ in sessions]
            done.wait(STARTUP_SECONDS)
            assert held.count(True) == 1, held
            assert not lock.exists()
        for session in sessions:
            session.join(STARTUP_SECONDS)
    finally:
        for barrier in (start, answered, done):
            barrier.abort()  # lets the sessions out if a round failed
        for session in sessions:
            session.join(STARTUP_SECONDS)


def test_the_inbox_folder_can_live_elsewhere(tmp_path):
    """In a fresh process, so config is never reloaded against a real data folder."""
    import subprocess
    import sys

    environment = {**os.environ, "FINANCE_DATA_DIR": str(tmp_path / "data"), "FINANCE_INBOX_DIR": str(tmp_path / "share")}
    shown = subprocess.run([sys.executable, "-c", "import config; print(config.INBOX_DIR)"], env=environment,
                           cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True, check=True)
    assert Path(shown.stdout.strip()) == tmp_path / "share"
    environment.pop("FINANCE_INBOX_DIR")
    shown = subprocess.run([sys.executable, "-c", "import config; print(config.INBOX_DIR)"], env=environment,
                           cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True, check=True)
    assert Path(shown.stdout.strip()) == tmp_path / "data" / "inbox"


def test_files_imported_from_the_inbox_together_show_as_one_import(monkeypatch):
    import load as loader

    real = loader.load_files

    def slow(paths, db_path=None, imported_at=None):
        time.sleep(1.1)  # each file takes over a second, as real ones may
        return real(paths, db_path, imported_at)

    monkeypatch.setattr(loader, "load_files", slow)
    drop("a.csv", AMEX_PLAIN)
    drop("b.csv", AMEX_PLAIN.replace("CORNER CAFE", "OTHER CAFE"))
    actions.import_inbox()
    assert len(queries.last_import()) == 2


def test_an_empty_file_waits_as_a_download_not_yet_written():
    drop("activity.csv", "")
    assert actions.inbox_files() == []


# ---------------------------------------------------------------- the bank's own category


def test_a_detailed_amex_download_keeps_amex_category_and_the_same_ids(tmp_path):
    plain, detailed = tmp_path / "plain.csv", tmp_path / "detailed.csv"
    plain.write_text(AMEX_PLAIN, encoding="utf-8")
    detailed.write_text(AMEX_DETAILED, encoding="utf-8")
    [first] = load.load_files([plain])
    [second] = load.load_files([detailed])
    assert first["rows_new"] == 2 and second["rows_new"] == 0  # the same rows, so nothing counted twice
    assert stored("source_category") == {"CORNER CAFE CHICAGO IL": "Restaurant-Restaurant",
                                         "AplPay PAWS VET 0042 CHICAGO IL": "Merchandise & Supplies-Pet Supplies"}
    assert stored("amount")["CORNER CAFE CHICAGO IL"] == -18.40


def older_schema() -> str:
    """The schema as it was before Phase 7: no source_category or subcategory, no splits table."""
    old = db.SCHEMA.replace(",\n    source_category TEXT,\n    subcategory TEXT\n", "\n")
    start = old.index("-- The lines of the rows splits.csv")
    old = old[:start] + old[old.index("CREATE TABLE IF NOT EXISTS holdings"):]
    assert "source_category" not in old and "subcategory" not in old and "splits (" not in old
    return old


def test_an_older_database_gains_the_new_columns_and_keeps_its_rows():
    with closing(sqlite3.connect(config.DB_PATH)) as connection, connection:
        connection.executescript(older_schema())
        connection.execute("INSERT INTO transactions (id, account, date, amount, description, category, month,"
                           " imported_at) VALUES ('x', 'amex', '2026-10-03', -5.0, 'CAFE', 'dining', '2026-10', 't')")
    with closing(db.connect()) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(transactions)")}
        assert {"source_category", "subcategory"} <= columns
        assert connection.execute("SELECT category FROM transactions").fetchall() == [("dining",)]
        assert connection.execute("SELECT category, parent, amount FROM transaction_lines").fetchall() == [
            ("dining", "dining", -5.0)]


# ---------------------------------------------------------------- suggestions


def group(merchant: str, source: str = "") -> dict:
    return {"merchant": merchant, "source_category": source}


RULES = [{"pattern": "COSTCO WHSE", "category": "groceries", "match": "contains"},
         {"pattern": "^CTA", "category": "transit", "match": "regex"},
         {"pattern": "METRA", "category": "transit", "match": "contains"}]
ALLOWED = set(config.all_categories()) - {"uncategorized"}


def test_a_rule_naming_the_same_merchant_suggests_its_category():
    assert categorize.suggest_category(group("COSTCO GAS CHICAGO IL"), RULES, {}, ALLOWED) == ("groceries", "rule COSTCO WHSE")


def test_payment_app_prefixes_are_looked_past():
    assert categorize.first_word("APLPAY METRA MOBILE IL") == "METRA"
    assert categorize.first_word("SQ *CORNER CAFE") == "CORNER"
    assert categorize.suggest_category(group("APLPAY METRA MOBILE IL"), RULES, {}, ALLOWED)[0] == "transit"
    assert categorize.suggest_category(group("APLPAY CORNER CAFE"), RULES, {}, ALLOWED) == ("", "")


def test_a_regex_rule_suggests_nothing():
    assert categorize.suggest_category(group("CTA VENTRA"), RULES, {}, ALLOWED) == ("", "")


def test_amex_category_suggests_through_the_mapping_only():
    mapping = {"Restaurant-Restaurant": "dining"}
    assert categorize.suggest_category(group("CORNER CAFE", "Restaurant-Restaurant"), [], mapping, ALLOWED) == (
        "dining", "Amex: Restaurant-Restaurant")
    assert categorize.suggest_category(group("PAWS VET", "Merchandise & Supplies-Pet Supplies"), [], mapping, ALLOWED) == ("", "")


def test_the_uncategorized_table_carries_suggestions(tmp_path):
    path = tmp_path / "detailed.csv"
    path.write_text(AMEX_DETAILED, encoding="utf-8")
    actions.import_files([path])
    actions.map_source_category("amex", "Restaurant-Restaurant", "dining")
    loose = queries.uncategorized("2026-10").set_index("merchant")
    assert loose.loc["CORNER CAFE CHICAGO IL", "suggested"] == "dining"
    assert loose.loc["APLPAY PAWS VET CHICAGO IL", "source_category"] == "Merchandise & Supplies-Pet Supplies"
    assert loose.loc["APLPAY PAWS VET CHICAGO IL", "suggested"] == ""


def test_reading_suggestions_never_makes_a_rules_file(tmp_path):
    path = tmp_path / "plain.csv"
    path.write_text(AMEX_PLAIN, encoding="utf-8")
    load.load_files([path])  # loaded without re-running the rules, which would start rules.csv
    assert not queries.uncategorized("2026-10").empty
    assert not config.RULES_PATH.exists()


def test_a_mapping_that_cant_be_read_keeps_every_category_in_use():
    actions.add_category("pets", "spending")
    with config.CATEGORIES_PATH.open("a", encoding="utf-8") as file:
        file.write('\n[source_categories.amex]\n"Travel-Airline" = "spaceflight"\n')
    assert "can't be read" in actions.category_uses("pets")
    assert queries.uncategorized("2026-10").empty  # and the table still draws, without suggestions


# ---------------------------------------------------------------- saving many rules, and the mapping


def merchant_rows(tmp_path) -> list[dict]:
    path = tmp_path / "plain.csv"
    path.write_text(AMEX_PLAIN, encoding="utf-8")
    actions.import_files([path])
    return queries.uncategorized("2026-10").to_dict("records")


def test_saving_many_rules_saves_the_good_ones_and_names_the_refused(tmp_path):
    cafe, vet = sorted(merchant_rows(tmp_path), key=lambda row: row["merchant"])[::-1]
    cafe |= {"category": "dining", "match": "contains"}
    vet |= {"category": "shopping", "match": "contains", "pattern": "NO SUCH SHOP"}
    refused = actions.add_rules([cafe, vet])
    assert list(refused) == [vet["merchant"]] and "doesn't match" in refused[vet["merchant"]]
    assert stored()["CORNER CAFE CHICAGO IL"] == "dining"  # re-run once, after the saves
    assert stored()["AplPay PAWS VET 0042 CHICAGO IL"] == "uncategorized"


def test_the_mapping_survives_adding_a_category_and_keeps_a_mapped_one_in_use():
    actions.add_category("pets", "spending")
    actions.map_source_category("amex", "Merchandise & Supplies-Pet Supplies", "pets")
    actions.add_category("freelance", "income")
    assert config.read_source_categories(config.CATEGORIES_PATH) == {
        "amex": {"Merchandise & Supplies-Pet Supplies": "pets"}}
    assert "Amex's Merchandise & Supplies-Pet Supplies" in actions.category_uses("pets")
    with pytest.raises(config.CategoriesError):
        actions.remove_category("pets")


def test_a_mapping_to_a_category_that_doesnt_exist_is_refused():
    with pytest.raises(config.CategoriesError, match="isn't a category"):
        actions.map_source_category("amex", "Travel-Airline", "spaceflight")
    assert not config.CATEGORIES_PATH.exists()


# ---------------------------------------------------------------- on the page


def test_the_page_imports_the_inbox_when_it_opens():
    from streamlit.testing.v1 import AppTest

    drop("activity.csv", AMEX_PLAIN)
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    assert actions.inbox_files() == [] and len(stored()) == 2
    assert any("Inbox: empty" in caption.value for caption in page.sidebar.caption)


def test_the_sidebar_shows_the_inbox_path_as_typed(monkeypatch, tmp_path):
    """A Windows path has backslashes before underscores; markdown would drop them."""
    from streamlit.testing.v1 import AppTest

    typed = tmp_path / "Bank-Files\\_inbox"
    typed.mkdir(parents=True)
    monkeypatch.setattr(config, "INBOX_DIR", typed)
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    [caption] = [c.value for c in page.sidebar.caption if c.value.startswith("Inbox:")]
    assert queries.plain_markdown(typed) in caption
    assert "Bank-Files\\\\\\_inbox" in caption


# Three merchants: one with two rows, one a rule can suggest a category for, one with neither.
AMEX_TABLE = """Date,Description,Amount
10/03/2026,CORNER CAFE CHICAGO IL,18.40
10/05/2026,7-ELEVEN 00036 CHICAGO IL,4.00
10/06/2026,7-ELEVEN 00037 CHICAGO IL,19.00
10/07/2026,COSTCO GAS #0123 ANYTOWN IL,45.00
"""


def table_page(rules: str = "pattern,category,match\nCOSTCO WHSE,groceries,contains\n"):
    """The page on AMEX_TABLE from the inbox, with rules.csv as given."""
    from streamlit.testing.v1 import AppTest

    config.RULES_PATH.write_text(rules, encoding="utf-8")
    drop("activity.csv", AMEX_TABLE)
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    return page


def tick(page, edits: dict[str, dict]) -> None:
    """Edit the Uncategorized table's rows, by merchant, as the page's editor would, then click Save."""
    import zlib

    loose = queries.uncategorized("2026-10")
    by_row = {int(loose.index[loose["merchant"] == merchant][0]): edit for merchant, edit in edits.items()}
    key = f"rules_2026-10_0_{zlib.crc32('|'.join(loose['merchant']).encode())}"
    page.session_state[key] = {"edited_rows": by_row, "added_rows": [], "deleted_rows": []}
    page.run()
    [save] = [button for button in page.button if button.label.startswith("Save ")]
    save.click().run()
    assert not page.exception


def test_the_page_saves_the_ticked_rows_of_the_rules_table():
    page = table_page()
    tick(page, {"CORNER CAFE CHICAGO IL": {"save": True, "category": "dining"},
                "ELEVEN CHICAGO IL": {"save": True, "category": "groceries"},  # a merchant with several rows
                "COSTCO GAS ANYTOWN IL": {"save": True}})  # its tick alone: prefilled groceries, from the COSTCO WHSE rule
    assert stored()["CORNER CAFE CHICAGO IL"] == "dining"
    assert "CORNER CAFE" in config.RULES_PATH.read_text(encoding="utf-8")
    assert stored()["7-ELEVEN 00036 CHICAGO IL"] == stored()["7-ELEVEN 00037 CHICAGO IL"] == "groceries"
    assert stored()["COSTCO GAS #0123 ANYTOWN IL"] == "groceries"


def test_the_page_says_a_ticked_row_needs_a_category():
    page = table_page()
    tick(page, {"CORNER CAFE CHICAGO IL": {"save": True}})
    assert any("choose a category first" in warning.value for warning in page.warning)
    assert stored()["CORNER CAFE CHICAGO IL"] == "uncategorized"


def test_the_inbox_error_shows_the_path_and_the_os_text_as_typed(monkeypatch, tmp_path):
    """A Windows path has backslashes before underscores, and an OS message may hold markup; markdown would eat them."""
    from streamlit.testing.v1 import AppTest

    def refused(*args, **kwargs):
        raise PermissionError(13, "Permission_denied [x]")

    typed = tmp_path / "Bank-Files\\_inbox"
    typed.mkdir(parents=True)
    monkeypatch.setattr(config, "INBOX_DIR", typed)
    monkeypatch.setattr(os, "open", refused)
    drop("activity.csv", AMEX_PLAIN)
    page = AppTest.from_file(DASHBOARD, default_timeout=60).run()
    assert not page.exception
    [error] = [e.value for e in page.sidebar.error if "can't be used" in e.value]
    assert queries.plain_markdown(typed) in error and "Bank-Files\\\\\\_inbox" in error
    assert queries.plain_markdown("Permission_denied [x]") in error
    page.run()  # a rerun doesn't try again, and still doesn't stop
    assert not page.exception


def test_a_file_the_inbox_cant_remove_says_so_and_the_rest_carry_on(monkeypatch):
    drop("a.csv", AMEX_PLAIN)
    drop("b.csv", AMEX_PLAIN.replace("CORNER CAFE", "OTHER CAFE"))
    real = Path.unlink

    def stuck(self, missing_ok=False):
        if self.name == "a.csv":
            raise PermissionError(13, "Permission denied")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stuck)
    results = actions.import_inbox()["results"]
    assert "couldn't be removed" in results[0]["inbox_error"] and "inbox_error" not in results[1]
    assert "OTHER CAFE CHICAGO IL" in stored()


def test_the_inbox_warning_shows_the_file_name_and_os_text_as_typed():
    """The message holds a file name and the OS's words; markdown would read ![x](...) and _ in them as markup."""
    from streamlit.testing.v1 import AppTest

    name = "my_file ![x](https://example.com/p.png).csv"
    message = f"{name} couldn't be removed in the inbox (Permission_denied [x]); check the folder's permissions"
    page = AppTest.from_file(DASHBOARD, default_timeout=60)
    page.session_state["import_results"] = [{"file": name, "inbox_error": message}]
    page.run()
    assert not page.exception
    [warning] = [w.value for w in page.sidebar.warning if "couldn't be removed" in w.value]
    assert warning == queries.plain_markdown(message)
    assert "![x](" not in warning and "my\\_file" in warning


def test_a_reused_download_name_never_takes_another_files_place():
    drop("activity.csv", UNKNOWN)
    actions.import_inbox()  # held as held/activity.csv
    drop("activity.csv", UNKNOWN.replace("SECRET", "OTHER"))
    [result] = actions.import_inbox()["results"]
    assert result["inbox"] == "activity (2).csv"  # held beside the first, not over it
    assert [path.name for path in actions.held_files()] == ["activity (2).csv", "activity.csv"]
    drop("activity.csv", AMEX_PLAIN)  # a new download waiting under the same name
    assert sorted(actions.retry_held()) == ["activity (2).csv", "activity (3).csv"]
    names = sorted(path.name for path in actions.inbox_files())
    assert names == ["activity (2).csv", "activity (3).csv", "activity.csv"]
    assert "Date,Description,Amount" in (config.INBOX_DIR / "activity.csv").read_text(encoding="utf-8")
