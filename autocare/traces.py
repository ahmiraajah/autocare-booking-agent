"""Save every conversation and what happened behind it, for the /team page.

One conversation has many events, in order:

    customer_message   what the customer wrote (card numbers already removed)
    claude_call        one request to Claude: model, time, tokens, why it stopped
    tool_call          one action: what the agent asked for and what came back
    check              a guardrail stepped in
    error              something failed
    agent_reply        what the customer saw
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from typing import Callable

log = logging.getLogger("autocare.traces")

# US dollars per million tokens: input, output, cache read, cache write.
PRICES = {"claude-opus-5-6": (4, 20, 0.20, 5), "claude-opus-5-5": (4, 20, 0.20, 5)}
OUTCOMES = {"book_appointment": "booked", "reschedule_appointment": "rescheduled", "cancel_appointment": "cancelled"}


class Tracer:
    """Records one conversation. A problem here is logged, and never breaks the chat."""

    def __init__(self, conn: sqlite3.Connection, now: Callable[[], datetime] = datetime.now):
        self.conn, self.now = conn, now
        self.conversation_id: int | None = None
        self.turn = 0

    def _stamp(self) -> str:
        return self.now().isoformat(timespec="seconds")

    def start_turn(self, text: str) -> None:
        self.turn += 1
        try:
            if self.conversation_id is None:
                self._forget_old()
                self.conversation_id = self.conn.execute(
                    "INSERT INTO conversations (started_at, last_at) VALUES (?, ?)",
                    (self._stamp(), self._stamp())).lastrowid
        except sqlite3.Error:
            log.exception("could not start saving the conversation")
        self.add("customer_message", text=text)

    def add(self, kind: str, name: str = "", ms: int | None = None, is_error: bool = False, **data) -> None:
        if self.conversation_id is None:
            return
        try:
            self.conn.execute(
                "INSERT INTO events (conversation_id, turn, at, kind, name, ms, is_error, data) VALUES (?,?,?,?,?,?,?,?)",
                (self.conversation_id, self.turn, self._stamp(), kind, name, ms, int(is_error),
                 json.dumps(data, ensure_ascii=False, default=str)))
            self.conn.execute("UPDATE conversations SET last_at = ? WHERE id = ?",
                              (self._stamp(), self.conversation_id))
        except sqlite3.Error:
            log.exception("could not save a trace event")

    def claude_call(self, response, ms: int) -> None:
        usage = getattr(response, "usage", None)
        count = lambda key: getattr(usage, key, None) or 0
        self.add("claude_call", ms=ms, model=getattr(response, "model", ""), stop_reason=response.stop_reason,
                 input_tokens=count("input_tokens"), output_tokens=count("output_tokens"),
                 cache_read_tokens=count("cache_read_input_tokens"),
                 cache_write_tokens=count("cache_creation_input_tokens"))

    def set_customer(self, customer_id: int | None) -> None:
        if customer_id is None or self.conversation_id is None:
            return
        try:
            self.conn.execute("UPDATE conversations SET customer_id = ? WHERE id = ?",
                              (customer_id, self.conversation_id))
        except sqlite3.Error:
            log.exception("could not link the conversation to its customer")

    def _forget_old(self) -> None:
        """Chats hold personal details, so delete them after a while. Appointments stay."""
        days = int(os.getenv("AUTOCARE_KEEP_CHATS_DAYS", "90"))
        self.conn.execute("DELETE FROM conversations WHERE last_at < ?",
                          ((self.now() - timedelta(days=days)).isoformat(timespec="seconds"),))


# --- reading, for the team page --------------------------------------------

def _cost(calls: list[dict]) -> float | None:
    """Estimated dollars, or None if a call used a model that isn't in PRICES."""
    total = 0.0
    for c in calls:
        if c.get("model") not in PRICES:
            return None
        tokens = (c["input_tokens"], c["output_tokens"], c["cache_read_tokens"], c["cache_write_tokens"])
        total += sum(n * p for n, p in zip(tokens, PRICES[c["model"]])) / 1_000_000
    return total


def _events(conn, conversation_id: int) -> list[dict]:
    rows = conn.execute("SELECT turn, at, kind, name, ms, is_error, data FROM events WHERE conversation_id = ? "
                        "ORDER BY id", (conversation_id,))
    return [dict(r, is_error=bool(r["is_error"]), data=json.loads(r["data"])) for r in rows]


def _summary(row, events: list[dict]) -> dict:
    said = [e["data"]["text"] for e in events if e["kind"] == "customer_message"]
    calls = [e["data"] for e in events if e["kind"] == "claude_call"]
    outcomes = [OUTCOMES[e["name"]] for e in events
                if e["kind"] == "tool_call" and e["name"] in OUTCOMES and not e["is_error"]]
    return {
        "id": row["id"], "started_at": row["started_at"], "last_at": row["last_at"],
        "customer": row["name"], "phone": row["phone"], "email": row["email"],
        "first_message": said[0] if said else "", "messages": len(said),
        "outcomes": list(dict.fromkeys(outcomes)),
        "errors": sum(e["kind"] == "error" for e in events), "checks": sum(e["kind"] == "check" for e in events),
        "claude_calls": len(calls),
        "tokens": sum(c["input_tokens"] + c["output_tokens"] + c["cache_read_tokens"] + c["cache_write_tokens"]
                      for c in calls),
        "cost": _cost(calls),
    }


_SELECT = "SELECT v.*, c.name, c.phone, c.email FROM conversations v LEFT JOIN customers c ON c.id = v.customer_id "


def list_conversations(conn, search: str = "", limit: int = 100) -> list[dict]:
    where, args = "", []
    if search.strip():
        # instr() is a plain text search, so % and _ in the search box have no special meaning.
        where = ("WHERE instr(lower(coalesce(c.name,'') || ' ' || coalesce(c.phone,'') || ' ' || coalesce(c.email,'')), ?) "
                 "OR EXISTS (SELECT 1 FROM events e WHERE e.conversation_id = v.id AND instr(lower(e.data), ?)) ")
        args = [search.strip().lower()] * 2
    rows = conn.execute(f"{_SELECT}{where}ORDER BY v.last_at DESC, v.id DESC LIMIT ?", (*args, limit)).fetchall()
    return [_summary(r, _events(conn, r["id"])) for r in rows]


def get_conversation(conn, conversation_id: int) -> dict | None:
    row = conn.execute(f"{_SELECT}WHERE v.id = ?", (conversation_id,)).fetchone()
    if row is None:
        return None
    events = _events(conn, conversation_id)
    return _summary(row, events) | {"events": events}


def stats(conn, since: datetime) -> dict:
    """Totals for conversations active since a given time."""
    chats = [_summary(r, _events(conn, r["id"])) for r in conn.execute(
        f"{_SELECT}WHERE v.last_at >= ?", (since.isoformat(timespec="seconds"),)).fetchall()]
    times = [r["ms"] for r in conn.execute(
        "SELECT ms FROM events WHERE kind = 'agent_reply' AND ms IS NOT NULL AND at >= ? ORDER BY ms",
        (since.isoformat(timespec="seconds"),))]
    costs = [c["cost"] for c in chats]
    return {
        "conversations": len(chats),
        **{o: sum(o in c["outcomes"] for c in chats) for o in OUTCOMES.values()},
        "with_errors": sum(c["errors"] > 0 for c in chats),
        "typical_reply_ms": times[len(times) // 2] if times else None,
        "cost": None if None in costs else sum(costs),
    }
