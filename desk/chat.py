"""Runs conversations: takes a customer message, lets Claude use its tools, saves everything.

Each conversation is a row in the database plus a list of events:

    customer_message   what the customer wrote or said (card numbers already removed)
    agent_reply        what the AI answered
    staff_message      what a team member answered
    claude_call, tool_call, check, error, status    what happened behind the scenes
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path

import anthropic

from . import agents, db, guardrails, llm, tools
from .prompts import system_prompt

log = logging.getLogger("desk.chat")

MAX_STEPS = 10
MAX_PHOTOS = 5
MAX_PHOTO_BYTES = 3_000_000
CHANGES = {"book_appointment": "booked", "reschedule_appointment": "rescheduled", "cancel_appointment": "cancelled"}
VISIBLE = ("customer_message", "agent_reply", "staff_message")

class Refused(Exception):
    """The message can't be accepted. The text is safe to show to the customer."""


def _since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def add_event(conn, conversation_id: int, turn: int, kind: str, name: str = "", ms: int | None = None,
              is_error: bool = False, **data) -> int:
    event_id = conn.execute(
        "INSERT INTO events (conversation_id, turn, at, kind, name, ms, is_error, data) VALUES (?,?,?,?,?,?,?,?)",
        (conversation_id, turn, db.utc(), kind, name, ms, int(is_error),
         json.dumps(data, ensure_ascii=False, default=str))).lastrowid
    column = {"error": "errors", "check": "checks", "customer_message": "messages"}.get(kind)
    bump = f", {column} = {column} + 1" if column else ""
    conn.execute(f"UPDATE conversations SET last_at = ?{bump} WHERE id = ?", (db.utc(), conversation_id))
    return event_id


def events(conn, conversation_id: int, after: int = 0, only_visible: bool = False) -> list[dict]:
    rows = conn.execute("SELECT * FROM events WHERE conversation_id = ? AND id > ? ORDER BY id", (conversation_id, after))
    return [{"id": r["id"], "turn": r["turn"], "at": r["at"], "kind": r["kind"], "name": r["name"], "ms": r["ms"],
             "is_error": bool(r["is_error"]), "data": json.loads(r["data"])}
            for r in rows if not only_visible or r["kind"] in VISIBLE]


def get(conn, conversation_id: int):
    return conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()


def start(conn, agent, channel: str = "chat") -> int:
    cfg = agents.load(agent)
    return conn.execute(
        "INSERT INTO conversations (token, agent_id, channel, started_at, last_at, system, tools) VALUES (?,?,?,?,?,?,?)",
        (secrets.token_urlsafe(24), agent["id"], channel, db.utc(), db.utc(), system_prompt(cfg, cfg.now(), channel),
         json.dumps(tools.definitions(cfg)))).lastrowid


def save_photo(data: str, folder: Path) -> tuple[str, str, str]:
    """Check an uploaded photo and save it. Returns (file name, media type, base64)."""
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise Refused("That photo couldn't be read. Please try another one.") from None
    if len(raw) > MAX_PHOTO_BYTES:
        raise Refused("That photo is too large. Please send one under 3 MB.")
    if raw.startswith(b"\xff\xd8\xff"):
        ext, media = "jpg", "image/jpeg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        ext, media = "png", "image/png"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        ext, media = "webp", "image/webp"
    else:
        raise Refused("Please send a JPEG, PNG or WebP photo.")
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{secrets.token_hex(16)}.{ext}"
    (folder / name).write_bytes(raw)
    return name, media, base64.b64encode(raw).decode()


class Engine:
    """Answers customers. `path`, `client` and `files` can be swapped for tests and practice runs."""

    def __init__(self, path=None, client=None, files: Path | None = None):
        self.path, self.client = path, client
        self.files = files or db.DATA_DIR / "photos"
        self.locks: dict[int, threading.Lock] = {}
        self.guard = threading.Lock()

    def _lock(self, conversation_id: int) -> threading.Lock:
        """One message at a time per conversation."""
        with self.guard:
            return self.locks.setdefault(conversation_id, threading.Lock())

    def receive(self, conversation_id: int, text: str, photo: str | None = None) -> None:
        """Handle one customer message. Everything that happens is saved as events."""
        with self._lock(conversation_id), db.opened(self.path) as conn:
            row = get(conn, conversation_id)
            cfg = agents.load(conn.execute("SELECT * FROM agents WHERE id = ?", (row["agent_id"],)).fetchone())
            text = text.strip()
            if len(text) > guardrails.MAX_CHARS:
                raise Refused("That message is too long. Please shorten it.")
            if row["messages"] >= guardrails.MAX_MESSAGES:
                raise Refused("This conversation has gotten very long. Please start a new one.")
            image = None
            if photo:
                if not cfg.photos:
                    raise Refused("Photos are turned off for this chat.")
                sent = conn.execute("SELECT count(*) FROM events WHERE conversation_id = ? AND kind = 'customer_message' "
                                    "AND json_extract(data, '$.photo') IS NOT NULL", (conversation_id,)).fetchone()[0]
                if sent >= MAX_PHOTOS:
                    raise Refused(f"You can send up to {MAX_PHOTOS} photos in one conversation.")
                image = save_photo(photo, self.files)
            if not text and not image:
                raise Refused("Please type a message.")
            text, had_card = guardrails.redact_cards(text)

            turn = conn.execute("SELECT coalesce(max(turn), 0) + 1 FROM events WHERE conversation_id = ?",
                                (conversation_id,)).fetchone()[0]
            message_id = add_event(conn, conversation_id, turn, "customer_message", text=text,
                                   **({"photo": image[0]} if image else {}))
            conn.execute("UPDATE conversations SET ended_at = NULL, first_message = CASE first_message WHEN '' THEN ? "
                         "ELSE first_message END WHERE id = ?", ((text or "Photo")[:200], conversation_id))
            if had_card:
                add_event(conn, conversation_id, turn, "check", "Card number removed")
            if row["status"] == "person":
                return  # a team member is handling it
            if row["status"] == "closed":
                conn.execute("UPDATE conversations SET status = 'ai', person_reason = '' WHERE id = ?", (conversation_id,))
            _Turn(self, conn, get(conn, conversation_id), cfg, turn, message_id).run(text, image, had_card)


class _Turn:
    """One customer message being answered."""

    def __init__(self, engine, conn, row, cfg, turn, message_id):
        self.engine, self.conn, self.row, self.cfg = engine, conn, row, cfg
        self.id, self.turn, self.message_id = row["id"], turn, message_id
        self.history = json.loads(row["history"])
        self.session = tools.Session(conn, cfg, row["agent_id"], self.id, cfg.now(), row["customer_id"],
                                     row["failed_lookups"], row["status"])
        self.done = {e["name"] for e in events(conn, self.id) if e["kind"] == "tool_call" and not e["is_error"]
                     and e["data"]["result"].get("found") is not False}
        self.saved: list[str] = []

    def log(self, kind, name="", ms=None, is_error=False, **data):
        add_event(self.conn, self.id, self.turn, kind, name, ms, is_error, **data)

    def run(self, text, image, had_card):
        started = time.perf_counter()
        before = len(self.history)
        self.history.append({"role": "user", "content": self._content(text, image)})
        try:
            reply = self._loop()
            problem = None if reply else "Claude stopped before finishing the reply."
        except (anthropic.APIError, llm.NotConnected) as e:
            reply, problem = None, llm.explain(e)
            self.log("error", type(e).__name__, is_error=True, message=problem)
        except Exception as e:  # a bug must not leave the customer without an answer
            log.exception("conversation %s failed", self.id)
            reply, problem = None, str(e)
            self.log("error", type(e).__name__, is_error=True, message=str(e)[:500])

        if reply is None:
            if len(self.history) == before + 1:
                self.history.pop()  # nothing happened: Claude sees this message next time as a missed one
            reply = self._sorry(problem)
        if len(self.history) > before:
            self.conn.execute("UPDATE conversations SET ai_seen_id = ? WHERE id = ?", (self.message_id, self.id))
        if had_card:
            reply = f"{guardrails.CARD_NOTICE}\n\n{reply}"
        self.log("agent_reply", ms=_since(started), text=reply)
        self._save()

    def _content(self, text, image):
        """The customer's message, plus anything said while the AI wasn't answering."""
        missed = [{"from": "team member" if e["kind"] == "staff_message" else "customer", "text": e["data"]["text"]}
                  for e in events(self.conn, self.id, self.row["ai_seen_id"])
                  if e["kind"] in ("customer_message", "staff_message") and e["id"] < self.message_id and e["data"]["text"]]
        if missed:
            block = json.dumps(missed, ensure_ascii=False).replace("<", "\\u003c")
            text = f"<missed_messages>\n{block}\n</missed_messages>\n\n{text}"
        if not image:
            return text
        _, media, data = image
        return [{"type": "image", "source": {"type": "base64", "media_type": media, "data": data}},
                {"type": "text", "text": text or "(The customer sent this photo without a message.)"}]

    def _loop(self) -> str | None:
        corrected = False
        for _ in range(MAX_STEPS):
            asked = time.perf_counter()
            response = llm.call(self.conn, model=self.cfg.model, effort=self.cfg.effort, system=self.row["system"],
                                tools=json.loads(self.row["tools"]), messages=self.history, purpose="conversation",
                                agent_id=self.row["agent_id"], conversation_id=self.id, using=self.engine.client)
            u = response.usage
            self.log("claude_call", ms=_since(asked), model=response.model, stop_reason=response.stop_reason,
                     input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                     cache_read_tokens=u.cache_read_input_tokens or 0, cache_write_tokens=u.cache_creation_input_tokens or 0)

            if response.stop_reason == "tool_use":
                self._remember(response)
                self.history.append({"role": "user", "content": [
                    self._act(b) for b in response.content if b.type == "tool_use"]})
                self._save()  # a crash after a booking must not make the AI forget it
                continue

            if response.stop_reason == "end_turn":
                reply = llm.text_of(response)
                self._remember(response)
                claim = guardrails.false_claim(reply, self.done)
                if not claim:
                    return reply or None
                self.log("check", f"Reply held back: it said '{claim}', but nothing was saved", text=reply)
                if corrected:
                    return guardrails.UNCONFIRMED_REPLY
                corrected = True
                self.history.append({"role": "user", "content": guardrails.CORRECTION.format(what=claim)})
                continue

            if response.stop_reason != "schema_enforcement_failed":  # that one is worth another try
                self.log("error", "Claude stopped early", is_error=True, message=response.stop_reason)
                return None
        self.log("error", "Too many steps", is_error=True, message=f"No reply after {MAX_STEPS} steps.")
        return None

    def _remember(self, response):
        # Kept exactly as Claude sent it: the API checks that earlier turns come back unchanged.
        self.history.append({"role": "assistant", "content": [b.to_dict() for b in response.content]})

    def _act(self, block) -> dict:
        ran = time.perf_counter()
        result, is_error = tools.run_tool(self.session, block.name, block.input)
        self.log("tool_call", block.name, _since(ran), is_error, input=block.input, result=result)
        if not is_error:
            if result.get("found") is not False:
                self.done.add(block.name)
            if block.name in CHANGES:
                what, a = CHANGES[block.name], result["appointment"]
                self.conn.execute(f"UPDATE conversations SET {what} = {what} + 1 WHERE id = ?", (self.id,))
                self.saved.append(f"Your appointment {a['code']} is {what}: {a['service']}, {a['when']}.")
        return {"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(result, ensure_ascii=False),
                "is_error": is_error}

    def _save(self):
        self.conn.execute("UPDATE conversations SET history = ?, customer_id = ?, failed_lookups = ? WHERE id = ?",
                          (json.dumps(self.history, ensure_ascii=False), self.session.customer_id,
                           self.session.failed_lookups, self.id))

    def _sorry(self, problem: str) -> str:
        """The AI couldn't answer. Say what was saved, and bring in a person if the agent may."""
        parts = list(self.saved) or ["Sorry, I'm having trouble answering right now."]
        if self.cfg.person:
            tools.request_person(self.session, f"The AI couldn't answer. {problem}")
            if not self.saved:
                parts.append("I've alerted our team, and someone can join you here.")
        elif not self.saved:
            parts.append("Please try again in a moment" + (f", or call us at {self.cfg.phone}." if self.cfg.phone else "."))
        return " ".join(parts)


def staff_reply(conn, conversation_id: int, text: str, user) -> None:
    """A team member answers. That also takes the conversation over from the AI."""
    set_status(conn, conversation_id, "person", user)
    turn = conn.execute("SELECT coalesce(max(turn), 1) FROM events WHERE conversation_id = ?", (conversation_id,)).fetchone()[0]
    add_event(conn, conversation_id, turn, "staff_message", user["name"], text=text)


STATUS_NOTES = {"person": "{} took over", "ai": "{} handed it back to the AI", "closed": "{} closed the conversation"}


def set_status(conn, conversation_id: int, status: str, user) -> None:
    if get(conn, conversation_id)["status"] == status:
        return
    conn.execute("UPDATE conversations SET status = ?, person_reason = CASE ? WHEN 'person' THEN person_reason ELSE '' END, "
                 "ended_at = CASE ? WHEN 'closed' THEN ? ELSE NULL END WHERE id = ?",
                 (status, status, status, db.utc(), conversation_id))
    turn = conn.execute("SELECT coalesce(max(turn), 1) FROM events WHERE conversation_id = ?", (conversation_id,)).fetchone()[0]
    add_event(conn, conversation_id, turn, "status", STATUS_NOTES[status].format(user["name"]))


def delete(conn, conversation_ids: list[int], files: Path) -> None:
    for cid in conversation_ids:
        for e in events(conn, cid):
            if photo := e["data"].get("photo"):
                (files / photo).unlink(missing_ok=True)
        conn.execute("DELETE FROM conversations WHERE id = ?", (cid,))


def forget_old(conn, files: Path) -> int:
    """Conversations hold personal details, so delete them after a while. Appointments stay."""
    days = db.get_setting(conn, "keep_days", 90)
    old = [r["id"] for r in conn.execute("SELECT id FROM conversations WHERE last_at < ?", (db.utc(-timedelta(days=days)),))]
    delete(conn, old, files)
    return len(old)
