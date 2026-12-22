"""SQLite storage: customers, appointments, team alerts and conversations.

Times are the shop's local time, stored as text like 2027-01-05T09:30.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,          -- digits only
    email TEXT NOT NULL,          -- lower case
    created_at TEXT NOT NULL,
    UNIQUE (phone, email)
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    service_id TEXT NOT NULL,
    service_name TEXT NOT NULL,
    transport_id TEXT NOT NULL,
    transport_name TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    vehicle TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS appointments_start ON appointments (start_at);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    event TEXT NOT NULL,          -- booked, rescheduled or cancelled
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    emailed_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    customer_id INTEGER REFERENCES customers(id)
);
CREATE TABLE IF NOT EXISTS events (   -- see traces.py
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    turn INTEGER NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    ms INTEGER,
    is_error INTEGER NOT NULL,
    data TEXT NOT NULL            -- JSON
);
CREATE INDEX IF NOT EXISTS events_conversation ON events (conversation_id);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    if path is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = config.DATA_DIR / "autocare.db"
    # FastAPI may run each message of a chat on a different thread; the
    # per-session lock in api.py keeps them one at a time.
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def write(conn: sqlite3.Connection):
    """A transaction that takes the write lock first, so two customers can't
    both see the last free slot and both book it."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
