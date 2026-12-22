"""SQLite storage. One file holds everything: data/platform.db

Times: appointments use the agent's local time (2027-01-05T09:30). Everything
else uses UTC (2027-01-05T14:30:00Z).
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# An empty key would override the `ant auth login` sign-in, so drop it.
if not os.environ.get("ANTHROPIC_API_KEY", "x").strip():
    del os.environ["ANTHROPIC_API_KEY"]

DATA_DIR = Path(os.getenv("DESK_DATA_DIR", ROOT / "data"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'member')), password TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL, config TEXT NOT NULL,
    live INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_versions (           -- every saved version of the settings
    id INTEGER PRIMARY KEY, agent_id INTEGER NOT NULL REFERENCES agents(id), config TEXT NOT NULL,
    saved_by TEXT NOT NULL, saved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scenarios (                -- practice chats in the Scenario Lab
    id INTEGER PRIMARY KEY, agent_id INTEGER NOT NULL REFERENCES agents(id), text TEXT NOT NULL,
    result TEXT, ran_at TEXT
);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL, email TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (phone, email)
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE, agent_id INTEGER NOT NULL REFERENCES agents(id),
    channel TEXT NOT NULL CHECK (channel IN ('chat', 'call')),
    status TEXT NOT NULL DEFAULT 'ai' CHECK (status IN ('ai', 'waiting', 'person', 'closed')),
    person_reason TEXT NOT NULL DEFAULT '', customer_id INTEGER REFERENCES customers(id),
    started_at TEXT NOT NULL, last_at TEXT NOT NULL, ended_at TEXT,
    system TEXT NOT NULL, tools TEXT NOT NULL,        -- fixed when the conversation starts
    history TEXT NOT NULL DEFAULT '[]',               -- what Claude has seen, exactly
    ai_seen_id INTEGER NOT NULL DEFAULT 0,            -- last event that is part of history
    failed_lookups INTEGER NOT NULL DEFAULT 0,
    messages INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0,
    booked INTEGER NOT NULL DEFAULT 0, rescheduled INTEGER NOT NULL DEFAULT 0, cancelled INTEGER NOT NULL DEFAULT 0,
    first_message TEXT NOT NULL DEFAULT '', summary TEXT, summarised_at TEXT
);
CREATE INDEX IF NOT EXISTS conversations_last ON conversations (last_at);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    turn INTEGER NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, ms INTEGER,
    is_error INTEGER NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_conversation ON events (conversation_id);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, agent_id INTEGER NOT NULL REFERENCES agents(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    service_id TEXT NOT NULL, service_name TEXT NOT NULL, transport_id TEXT NOT NULL, transport_name TEXT NOT NULL,
    start_at TEXT NOT NULL, end_at TEXT NOT NULL, details TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    reminded INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS appointments_start ON appointments (agent_id, start_at);
CREATE TABLE IF NOT EXISTS recipients (               -- who gets which alert
    id INTEGER PRIMARY KEY, email TEXT NOT NULL, agent_id INTEGER REFERENCES agents(id),  -- no agent = all agents
    booked INTEGER NOT NULL, rescheduled INTEGER NOT NULL, cancelled INTEGER NOT NULL, person INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY, agent_id INTEGER NOT NULL, conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    event TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS emails (                   -- every email waiting, sent or failed
    id INTEGER PRIMARY KEY, alert_id INTEGER REFERENCES alerts(id) ON DELETE CASCADE,
    to_email TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
    sent_at TEXT, attempts INTEGER NOT NULL DEFAULT 0, next_try TEXT NOT NULL, last_error TEXT
);
CREATE TABLE IF NOT EXISTS usage (                    -- every Claude call, for cost and limits
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, agent_id INTEGER, conversation_id INTEGER, purpose TEXT NOT NULL,
    model TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
    cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL, cost REAL
);
CREATE INDEX IF NOT EXISTS usage_at ON usage (at);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DATA_DIR / "platform.db", check_same_thread=False, isolation_level=None, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(path: Path | str | None = None) -> None:
    path = Path(path or DATA_DIR / "platform.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)  # customer details and the email password live here
    except OSError:
        pass
    conn = connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    conn.close()


@contextmanager
def opened(path=None):
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write(conn: sqlite3.Connection):
    """A transaction that takes the write lock first, so two customers can't both take the last slot."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def utc(shift: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) + shift).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_setting(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(conn, key: str, value) -> None:
    conn.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (key, json.dumps(value)))
