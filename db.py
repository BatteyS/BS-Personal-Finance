"""The SQLite database: its tables, opening it, and keeping the accounts table in step with config.

See docs/spec.md, Data model.
"""

import sqlite3
from pathlib import Path

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    account TEXT NOT NULL,
    date TEXT NOT NULL,
    amount REAL NOT NULL,
    description TEXT NOT NULL,
    category TEXT,
    transfer_id TEXT,
    month TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    source_category TEXT,
    subcategory TEXT
);
CREATE INDEX IF NOT EXISTS transactions_by_month ON transactions (month);
CREATE INDEX IF NOT EXISTS transactions_by_account_date ON transactions (account, date);

CREATE TABLE IF NOT EXISTS accounts (
    name TEXT PRIMARY KEY,
    institution TEXT NOT NULL,
    kind TEXT NOT NULL,
    cap_key TEXT
);

CREATE TABLE IF NOT EXISTS imports (
    file TEXT NOT NULL,
    institution TEXT NOT NULL,
    rows_read INTEGER NOT NULL,
    rows_new INTEGER NOT NULL,
    rows_duplicate INTEGER NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS balances (
    account TEXT NOT NULL,
    as_of TEXT NOT NULL,
    balance REAL NOT NULL,
    source TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (account, as_of)
);

-- The lines of the rows splits.csv itemizes, rebuilt from it each time the rules run; only splits
-- that check out are here. amount is signed as its row's is.
CREATE TABLE IF NOT EXISTS splits (
    id TEXT NOT NULL,
    line INTEGER NOT NULL,
    category TEXT NOT NULL,
    parent TEXT NOT NULL,
    amount REAL NOT NULL,
    memo TEXT NOT NULL,
    PRIMARY KEY (id, line)
);

-- Receipts (docs/spec.md, 7c), rebuilt from the receipt files in EXPORTS_DIR and receipts.csv each time
-- the rules run. Money here is dollars. receipts.total is positive, what the charge group cost.
-- receipt_id is the group's key (a whole order's, when its shipments matched one charge) or
-- typed:<row id>. matched_id is the transactions row it matched (NULL: paid another way, or unmatched).
-- source is amazon, a taught layout's name, or typed. A group's items are stored only when matched.
CREATE TABLE IF NOT EXISTS receipts (
    receipt_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    order_id TEXT,
    order_date TEXT,
    ship_date TEXT,
    group_key TEXT,
    total REAL NOT NULL,
    paid_other_way INTEGER NOT NULL DEFAULT 0,
    matched_id TEXT,
    file TEXT
);
CREATE INDEX IF NOT EXISTS receipts_by_row ON receipts (matched_id);

-- One line per item of a matched receipt. subtotal is the item's own price (negative for a coupon or a
-- return), amount its share of the charge after tax, shipping and discounts are spread, signed as the matched row is
-- (so the view sums it directly), and the amounts of a receipt sum to its row's amount to the cent.
-- Beyond the spec's columns: parent (amount's top-level category, as splits has), memo ("x3"), and
-- ruled (1 when an item rule or a typed category chose category, 0 when it fell back to the row's
-- own, which Items without a rule lists).
CREATE TABLE IF NOT EXISTS receipt_items (
    receipt_id TEXT NOT NULL,
    line INTEGER NOT NULL,
    name TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    subtotal REAL NOT NULL,
    amount REAL NOT NULL,
    category TEXT NOT NULL,
    parent TEXT NOT NULL,
    memo TEXT NOT NULL DEFAULT '',
    ruled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (receipt_id, line)
);

-- What was wrong with the receipts at the last rebuild, with no product names: kind is file (a
-- receipt file that couldn't be read), typed (a typed receipt that isn't used), category (a typed
-- line whose category is gone, which fell back) or rules (item_rules.csv). ref is a row id or file name.
CREATE TABLE IF NOT EXISTS receipt_problems (
    kind TEXT NOT NULL,
    ref TEXT,
    date TEXT,
    description TEXT,
    reason TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS holdings (
    account TEXT NOT NULL,
    as_of TEXT NOT NULL,
    line INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    description TEXT NOT NULL,
    quantity REAL,
    price REAL,
    value REAL NOT NULL,
    cost_basis REAL,
    source TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (account, as_of, line)
);

-- Which stored row each row of a bank feed is (docs/spec.md, Bank feeds). id is transactions.id. file_id
-- is the id the same row has in a bank's own file, NULL while only the feed brought it. date and
-- description are the feed's own, which the stored row may have from the bank's file instead: a
-- service that gives its rows new ids is recognized by them.
CREATE TABLE IF NOT EXISTS feed_rows (
    account TEXT NOT NULL,
    feed_id TEXT NOT NULL,
    id TEXT NOT NULL,
    file_id TEXT,
    date TEXT NOT NULL,
    description TEXT NOT NULL,
    PRIMARY KEY (account, feed_id)
);
"""
TABLES = {"transactions", "accounts", "imports", "balances", "holdings", "splits", "receipts", "receipt_items",
          "receipt_problems", "feed_rows"}

# The rows a receipt has itemized: matched, with its items stored. The rules, Uncategorized and the
# Itemize picker leave these to the receipt.
TAKEN_BY_RECEIPT = ("SELECT r.matched_id FROM receipts AS r JOIN receipt_items AS i ON i.receipt_id = r.receipt_id"
                    " WHERE r.matched_id IS NOT NULL")

# What every measure that sums by category reads: a split row's lines, then a matched receipt's
# lines for a row with no split, and every other row as one line in its own category (its
# subcategory where the rules gave one) under its top-level one. Each branch leaves out the rows the
# ones above it took, so a row's lines sum to its amount once. A view, so it is never stale: right
# for a database no rule has run on yet, and after an import whose rule re-run failed. See
# docs/spec.md, Easier updates and finer detail, 7b, and Receipts, 7c.
LINES_VIEW = f"""
CREATE VIEW IF NOT EXISTS transaction_lines AS
SELECT s.id, s.line, t.account, t.date, t.month, t.description, s.category, s.parent, s.amount, s.memo,
       'splits' AS source
FROM splits AS s JOIN transactions AS t ON t.id = s.id
UNION ALL
SELECT r.matched_id, i.line, t.account, t.date, t.month, t.description, i.category, i.parent, i.amount, i.memo,
       'receipt'
FROM receipt_items AS i JOIN receipts AS r ON r.receipt_id = i.receipt_id
JOIN transactions AS t ON t.id = r.matched_id
WHERE r.matched_id NOT IN (SELECT id FROM splits)
UNION ALL
SELECT t.id, 1, t.account, t.date, t.month, t.description, COALESCE(t.subcategory, t.category), t.category,
       t.amount, '', 'rules'
FROM transactions AS t WHERE t.id NOT IN (SELECT id FROM splits) AND t.id NOT IN ({TAKEN_BY_RECEIPT})
"""


# How long a connection waits for another one's write (an import, a re-run) before giving up.
BUSY_TIMEOUT_SECONDS = 30


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Open the database at config.DB_PATH (or db_path). The tables are created when the file is
    new or from before a table was added, and the accounts table is rewritten only when it differs
    from config, so opening the database to read it doesn't write."""
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)
    present = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not TABLES <= present:
        connection.executescript(SCHEMA)
    add_missing_columns(connection)
    refresh_lines_view(connection)
    stored = set(connection.execute("SELECT name, institution, kind, cap_key FROM accounts"))
    if stored != set(account_rows()):
        refresh_accounts(connection)
    return connection


def view_text(sql: str) -> str:
    """A view's SQL with whitespace collapsed and IF NOT EXISTS dropped, which SQLite doesn't store."""
    return " ".join(sql.split()).replace("IF NOT EXISTS ", "")


def stored_view(connection: sqlite3.Connection) -> str | None:
    """The SQL the database holds for transaction_lines, or None when it has no such view."""
    found = connection.execute("SELECT sql FROM sqlite_master WHERE type = 'view' AND name = 'transaction_lines'").fetchone()
    return found[0] if found else None


def refresh_lines_view(connection: sqlite3.Connection) -> None:
    """Make the database's transaction_lines the current LINES_VIEW. A file from before a branch was
    added (the two-branch view of 7b, say) holds the old one, which CREATE VIEW IF NOT EXISTS would
    keep, so one that differs is dropped and made again, in one transaction so a reader on another
    connection sees the old view or the new, never none. Two connections doing it at once take
    turns, and the second finds it already current. Writes nothing when the view is current."""
    wanted = view_text(LINES_VIEW)
    stored = stored_view(connection)
    if stored is not None and view_text(stored) == wanted:
        return
    connection.execute("BEGIN IMMEDIATE")  # waits (BUSY_TIMEOUT_SECONDS) for another connection doing the same
    try:
        stored = stored_view(connection)
        if stored is None or view_text(stored) != wanted:
            connection.execute("DROP VIEW IF EXISTS transaction_lines")
            connection.execute(LINES_VIEW)
        connection.commit()
    except Exception:
        connection.rollback()
        raise


# Columns added to a table after databases with that table already existed, with their types.
# CREATE TABLE IF NOT EXISTS never adds a column, so an older file gets each one here.
ADDED_COLUMNS = {"transactions": {"source_category": "TEXT", "subcategory": "TEXT"}}


def add_missing_columns(connection: sqlite3.Connection) -> None:
    """Add any column in ADDED_COLUMNS that an older database lacks. Writes nothing when none is
    missing, so opening an up-to-date database to read it still doesn't write."""
    for table, columns in ADDED_COLUMNS.items():
        have = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                try:
                    with connection:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                except sqlite3.OperationalError as error:
                    if "duplicate column" not in str(error):  # another connection added it just now
                        raise


def account_rows() -> list[tuple]:
    """config.ACCOUNTS as rows of the accounts table."""
    return [(name, spec["institution"], spec["kind"], spec["cap_key"]) for name, spec in config.ACCOUNTS.items()]


def refresh_accounts(connection: sqlite3.Connection) -> None:
    """Rewrite the accounts table from config.ACCOUNTS, so queries can join on kind and cap."""
    with connection:
        connection.execute("DELETE FROM accounts")
        connection.executemany("INSERT INTO accounts (name, institution, kind, cap_key) VALUES (?, ?, ?, ?)", account_rows())
