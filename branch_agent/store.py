import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DATA
from .domain import Lookup, Site

# Fictional service records. A submitted change never updates these values.
FIXTURES = [
    (Site.ST_LOUIS, "ACME-BIZ-STL-001", 50, 1000, 2000),
    (Site.TULSA, "ACME-BIZ-TUL-001", 50, 1000, 100),
]
COLUMNS = {Lookup.CURRENT: "current_mbps", Lookup.CIRCUIT: "circuit", Lookup.ROUTER: "router"}


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


@contextmanager
def db(write=False):
    conn = sqlite3.connect(DATA / "demo.sqlite3", timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize():
    DATA.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS inventory (
                site TEXT PRIMARY KEY, service_id TEXT NOT NULL, current_mbps INTEGER,
                circuit INTEGER, router INTEGER
            );
            CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, input TEXT NOT NULL,
                run_id TEXT, seq INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lookup_attempts (
                id INTEGER PRIMARY KEY, case_id TEXT NOT NULL, site TEXT NOT NULL,
                lookup TEXT NOT NULL, activity_id TEXT NOT NULL, attempt INTEGER NOT NULL,
                http INTEGER NOT NULL, at TEXT NOT NULL, mbps INTEGER, service_id TEXT
            );
            CREATE INDEX IF NOT EXISTS lookup_scope ON lookup_attempts(case_id, site, lookup);
            CREATE TABLE IF NOT EXISTS orders (
                key TEXT PRIMARY KEY, case_id TEXT NOT NULL, site TEXT NOT NULL,
                proposal_id TEXT NOT NULL, body TEXT NOT NULL, receipt TEXT NOT NULL,
                UNIQUE(case_id, site, proposal_id)
            );
            CREATE INDEX IF NOT EXISTS orders_case ON orders(case_id);
            CREATE TABLE IF NOT EXISTS order_attempts (
                id INTEGER PRIMARY KEY, case_id TEXT NOT NULL, site TEXT NOT NULL,
                key TEXT NOT NULL, activity_id TEXT NOT NULL, attempt INTEGER NOT NULL,
                http INTEGER NOT NULL, outcome TEXT NOT NULL, at TEXT NOT NULL, receipt_id TEXT
            );
            CREATE INDEX IF NOT EXISTS order_attempts_case ON order_attempts(case_id);
            CREATE TABLE IF NOT EXISTS model_attempts (
                id INTEGER PRIMARY KEY, case_id TEXT NOT NULL, activity_id TEXT NOT NULL,
                attempt INTEGER NOT NULL, model TEXT NOT NULL, outcome TEXT NOT NULL, at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS model_attempts_case ON model_attempts(case_id);
        """)
        conn.executemany(
            '''INSERT INTO inventory VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(site) DO UPDATE SET service_id = excluded.service_id
               WHERE inventory.service_id <> excluded.service_id''',
            FIXTURES,
        )


def case_row(case_id: str):
    with db() as conn:
        return conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()


def active_cases() -> list:
    from .domain import TERMINAL

    with db() as conn:
        return [
            dict(row) for row in conn.execute("SELECT id, run_id, state FROM cases")
            if json.loads(row["state"])["stage"] not in TERMINAL
        ]


def ledger(case_id: str) -> dict:
    with db() as conn:
        conn.execute("BEGIN")
        return {
            "lookups": [dict(row) for row in conn.execute(
                "SELECT * FROM lookup_attempts WHERE case_id = ? ORDER BY id", (case_id,)
            )],
            "order_attempts": [dict(row) for row in conn.execute(
                "SELECT * FROM order_attempts WHERE case_id = ? ORDER BY id", (case_id,)
            )],
            "orders": [json.loads(row["receipt"]) for row in conn.execute(
                "SELECT receipt FROM orders WHERE case_id = ? ORDER BY site", (case_id,)
            )],
            "model_attempts": [dict(row) for row in conn.execute(
                "SELECT * FROM model_attempts WHERE case_id = ? ORDER BY id", (case_id,)
            )],
        }
