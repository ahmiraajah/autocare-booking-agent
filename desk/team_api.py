"""Everything behind the login: the API the platform's screens use."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import anthropic
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import agents, assist, auth, booking, chat, db, engagement, llm

MEDIA = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


class Login(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class Setup(Login):
    company: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=80)


class NewAgent(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    template: str


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class SaveAgent(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    config: agents.Config


class Live(BaseModel):
    live: bool


class Status(BaseModel):
    status: Literal["ai", "person", "closed"]


class Move(BaseModel):
    date: str
    time: str


class Recipient(BaseModel):
    email: str
    agent_id: int | None = None
    booked: bool = True
    rescheduled: bool = True
    cancelled: bool = True
    person: bool = True


class Sender(BaseModel):
    email: str
    password: str = Field("", max_length=200)
    host: str = Field("smtp.gmail.com", min_length=3, max_length=200)
    port: int = Field(587, ge=1, le=65535)


class Company(BaseModel):
    company: str = Field(min_length=1, max_length=100)
    keep_days: int = Field(ge=1, le=3650)


class NewUser(Login):
    name: str = Field(min_length=1, max_length=80)
    role: Literal["owner", "member"] = "member"


class Password(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


def _email(value: str) -> str:
    try:
        return booking.clean_email(value)
    except booking.BookingError:
        raise HTTPException(422, "That email address doesn't look right.") from None


def routes(path=None, client=None, files: Path | None = None, send=engagement.send) -> APIRouter:
    files = files or db.DATA_DIR / "photos"
    tries = auth.Limiter(8, 900)

    def database():
        with db.opened(path) as conn:
            yield conn

    def member(request: Request, conn=Depends(database)):
        user = auth.current_user(conn, request)
        if user is None:
            raise HTTPException(401, "Please log in.")
        # Another website can't add this header, so it can't act through someone's login.
        if request.method not in ("GET", "HEAD") and request.headers.get("x-desk") != "1":
            raise HTTPException(403, "Request blocked.")
        return user

    def owner(user=Depends(member)):
        if user["role"] != "owner":
            raise HTTPException(403, "Only an owner can do this.")
        return user

    def claude(job, *args, **kw):
        """Run an AI helper and turn its failures into messages people can act on."""
        try:
            return job(*args, using=client, **kw)
        except (anthropic.APIError, llm.NotConnected, llm.Incomplete) as e:
            raise HTTPException(502, llm.explain(e)) from None

    def agent_or_404(conn, agent_id: int):
        if (row := agents.get(conn, agent_id)) is None:
            raise HTTPException(404, "That agent doesn't exist.")
        return row

    def chat_or_404(conn, conversation_id: int):
        if (row := chat.get(conn, conversation_id)) is None:
            raise HTTPException(404, "That conversation doesn't exist.")
        return row

    # --- login ---------------------------------------------------------------
    door = APIRouter(prefix="/api")

    @door.get("/me")
    def me(request: Request, conn=Depends(database)):
        user = auth.current_user(conn, request)
        return {"setup_needed": conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None,
                "company": db.get_setting(conn, "company", "") if user else "",
                "user": {k: user[k] for k in ("id", "name", "email", "role")} if user else None}

    @door.post("/setup")
    def setup(body: Setup, request: Request, response: Response, conn=Depends(database)):
        if not auth.is_local(request):
            raise HTTPException(403, "Create the first login on the computer that runs the platform.")
        email, password = _email(body.email), auth.new_password(body.password)
        with db.write(conn):
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise HTTPException(409, "The platform is already set up. Log in instead.")
            user_id = conn.execute("INSERT INTO users (email, name, role, password, created_at) VALUES (?, ?, 'owner', ?, ?)",
                                   (email, body.name, password, db.utc())).lastrowid
            db.set_setting(conn, "company", body.company)
            auth.log_in(conn, user_id, request, response)
        return {"ok": True}

    @door.post("/login")
    def login(body: Login, request: Request, response: Response, conn=Depends(database)):
        email, ip = body.email.strip().lower(), request.client.host if request.client else ""
        if not tries.allow(email) or not tries.allow(ip):
            raise HTTPException(429, "Too many tries. Wait 15 minutes, then try again.")
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not auth.check_password(body.password, user["password"] if user else auth._NOBODY) or not user:
            raise HTTPException(401, "That email and password don't match.")
        tries.clear(email), tries.clear(ip)
        auth.log_in(conn, user["id"], request, response)
        return {"ok": True}

    @door.post("/logout")
    def logout(request: Request, response: Response, user=Depends(member), conn=Depends(database)):
        auth.log_out(conn, request, response)
        return {"ok": True}

    api = APIRouter(prefix="/api/team", dependencies=[Depends(member)])

    # --- numbers -------------------------------------------------------------
    def numbers(conn, days: int, agent_id: int | None) -> dict:
        since = db.utc(-timedelta(days=days))
        mine, args = ("AND v.agent_id = ? ", [agent_id]) if agent_id else ("", [])
        t = conn.execute(
            "SELECT count(*) AS conversations, coalesce(sum(channel = 'call'), 0) AS calls, coalesce(sum(booked), 0) AS booked, "
            "coalesce(sum(rescheduled), 0) AS rescheduled, coalesce(sum(cancelled), 0) AS cancelled, "
            "count(json_extract(summary, '$.solved')) AS summarised, coalesce(sum(json_extract(summary, '$.solved')), 0) AS solved, "
            "coalesce(sum(json_extract(summary, '$.mood') IN ('frustrated', 'angry')), 0) AS unhappy "
            f"FROM conversations v WHERE v.last_at >= ? AND v.messages > 0 {mine}", (since, *args)).fetchone()
        waiting = conn.execute(f"SELECT count(*) AS n, min(last_at) AS oldest FROM conversations v WHERE status = 'waiting' {mine}", args).fetchone()
        active = conn.execute(f"SELECT count(*) FROM conversations v WHERE last_at >= ? AND ended_at IS NULL AND messages > 0 {mine}",
                              (db.utc(-timedelta(minutes=15)), *args)).fetchone()[0]
        steps = conn.execute("SELECT count(*) AS total, coalesce(sum(e.kind = 'error'), 0) AS failed FROM events e "
                             f"JOIN conversations v ON v.id = e.conversation_id WHERE e.at >= ? {mine}", (since, *args)).fetchone()
        times = [r[0] for r in conn.execute(
            f"SELECT e.ms FROM events e JOIN conversations v ON v.id = e.conversation_id WHERE e.kind = 'agent_reply' AND e.at >= ? {mine}"
            "ORDER BY e.ms", (since, *args))]
        money = conn.execute("SELECT coalesce(sum(cost), 0) AS cost, coalesce(sum(cost IS NULL), 0) AS unknown FROM usage v WHERE at >= ? " + mine,
                             (since, *args)).fetchone()
        per_day = {r["day"]: r["n"] for r in conn.execute(
            f"SELECT substr(started_at, 1, 10) AS day, count(*) AS n FROM conversations v WHERE started_at >= ? AND messages > 0 {mine}GROUP BY day",
            (since, *args))}
        today = date.fromisoformat(db.utc()[:10])
        return dict(t) | {
            "waiting": waiting["n"], "waiting_since": waiting["oldest"], "active": active,
            "steps": steps["total"], "failed_steps": steps["failed"], "typical_reply_ms": times[len(times) // 2] if times else None,
            "cost": money["cost"], "cost_partial": bool(money["unknown"]),
            "per_day": [{"day": d, "n": per_day.get(d, 0)}
                        for d in ((today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1))]}

    @api.get("/overview")
    def overview(days: int = 30, agent_id: int | None = None, conn=Depends(database)):
        return numbers(conn, min(max(days, 1), 365), agent_id)

    @api.get("/checklist")
    def checklist(conn=Depends(database)):
        """The first steps, for the Home screen."""
        has = lambda sql: conn.execute(sql).fetchone() is not None
        return {"agent": has("SELECT 1 FROM agents WHERE NOT deleted"), "claude": has("SELECT 1 FROM usage"),
                "chat": has("SELECT 1 FROM conversations WHERE messages > 0"), "sender": db.get_setting(conn, "sender") is not None,
                "recipient": has("SELECT 1 FROM recipients"), "live": has("SELECT 1 FROM agents WHERE live AND NOT deleted")}

    @api.get("/badges")
    def badges(conn=Depends(database)):
        return {"waiting": conn.execute("SELECT count(*) FROM conversations WHERE status = 'waiting'").fetchone()[0]}

    # --- agents --------------------------------------------------------------
    def agent_out(row, **more) -> dict:
        return {"id": row["id"], "slug": row["slug"], "name": row["name"], "live": bool(row["live"]),
                "created_at": row["created_at"], "config": json.loads(row["config"])} | more

    @api.get("/agents")
    def list_agents(conn=Depends(database)):
        return [agent_out(r, conversations=r["n"], last_at=r["last"], waiting=r["w"]) for r in conn.execute(
            "SELECT a.*, count(v.id) AS n, max(v.last_at) AS last, coalesce(sum(v.status = 'waiting'), 0) AS w FROM agents a "
            "LEFT JOIN conversations v ON v.agent_id = a.id AND v.messages > 0 WHERE NOT a.deleted GROUP BY a.id ORDER BY a.id").fetchall()]

    @api.get("/templates")
    def templates():
        return [{"id": k, "title": t["title"], "about": t["about"], "services": [s["name"] for s in t["config"].get("services", [])]}
                for k, t in agents.TEMPLATES.items()]

    @api.get("/options")
    def options():
        return {"models": agents.MODELS, "timezones": sorted(z for z in agents.available_timezones() if "/" in z and not z.startswith("Etc/"))}

    @api.post("/agents")
    def new_agent(body: NewAgent, user=Depends(owner), conn=Depends(database)):
        if body.template not in agents.TEMPLATES:
            raise HTTPException(422, "Pick a preset.")
        return {"id": agents.create(conn, body.name, agents.Config(**agents.TEMPLATES[body.template]["config"]), user["name"])}

    @api.post("/agents/draft")
    def draft_agent(body: Text, user=Depends(owner), conn=Depends(database)):
        try:
            return {"id": claude(assist.draft, conn, body.text, user["name"])}
        except ValueError:  # Claude's settings didn't pass our checks
            raise HTTPException(502, "Claude's draft had settings that don't fit together. Try again, or add your hours "
                                     "and services to the description.") from None

    @api.get("/agents/{agent_id}")
    def one_agent(agent_id: int, conn=Depends(database)):
        row = agent_or_404(conn, agent_id)
        versions = conn.execute("SELECT id, saved_by, saved_at FROM agent_versions WHERE agent_id = ? ORDER BY id DESC", (agent_id,)).fetchall()
        return agent_out(row, versions=[dict(v, number=len(versions) - i) for i, v in enumerate(versions)][:30])

    @api.put("/agents/{agent_id}")
    def save_agent(agent_id: int, body: SaveAgent, user=Depends(owner), conn=Depends(database)):
        agent_or_404(conn, agent_id)
        with db.write(conn):
            conn.execute("UPDATE agents SET name = ? WHERE id = ?", (body.name, agent_id))
            agents.save(conn, agent_id, body.config, user["name"])
        return one_agent(agent_id, conn)

    @api.post("/agents/{agent_id}/live")
    def set_live(agent_id: int, body: Live, user=Depends(owner), conn=Depends(database)):
        agent_or_404(conn, agent_id)
        conn.execute("UPDATE agents SET live = ? WHERE id = ?", (body.live, agent_id))
        return {"ok": True}

    @api.post("/agents/{agent_id}/versions/{version_id}/restore")
    def restore(agent_id: int, version_id: int, user=Depends(owner), conn=Depends(database)):
        agent_or_404(conn, agent_id)
        old = conn.execute("SELECT config FROM agent_versions WHERE id = ? AND agent_id = ?", (version_id, agent_id)).fetchone()
        if old is None:
            raise HTTPException(404, "That version doesn't exist.")
        with db.write(conn):
            agents.save(conn, agent_id, agents.load(old), user["name"])
        return one_agent(agent_id, conn)

    @api.delete("/agents/{agent_id}")
    def delete_agent(agent_id: int, user=Depends(owner), conn=Depends(database)):
        agent_or_404(conn, agent_id)
        conn.execute("UPDATE agents SET deleted = 1, live = 0 WHERE id = ?", (agent_id,))  # its conversations stay readable
        return {"ok": True}

    @api.post("/agents/{agent_id}/review")
    def review(agent_id: int, user=Depends(owner), conn=Depends(database)):
        agent_or_404(conn, agent_id)
        return claude(assist.review, conn, agent_id)

    # --- scenario lab --------------------------------------------------------
    @api.get("/scenarios")
    def scenarios(conn=Depends(database)):
        return [dict(r, result=json.loads(r["result"]) if r["result"] else None) for r in conn.execute(
            "SELECT s.*, a.name AS agent FROM scenarios s JOIN agents a ON a.id = s.agent_id WHERE NOT a.deleted ORDER BY s.id DESC")]

    @api.post("/agents/{agent_id}/scenarios")
    def add_scenario(agent_id: int, body: Text, user=Depends(owner), conn=Depends(database)):
        agent_or_404(conn, agent_id)
        return {"id": conn.execute("INSERT INTO scenarios (agent_id, text) VALUES (?, ?)", (agent_id, body.text)).lastrowid}

    @api.post("/scenarios/{scenario_id}/run")
    def run_scenario(scenario_id: int, user=Depends(owner), conn=Depends(database)):
        row = conn.execute("SELECT * FROM scenarios WHERE id = ?", (scenario_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "That scenario doesn't exist.")
        agent_or_404(conn, row["agent_id"])
        result = claude(assist.practice, row["agent_id"], row["text"], path)
        conn.execute("UPDATE scenarios SET result = ?, ran_at = ? WHERE id = ?", (json.dumps(result), db.utc(), scenario_id))
        return result

    @api.delete("/scenarios/{scenario_id}")
    def delete_scenario(scenario_id: int, user=Depends(owner), conn=Depends(database)):
        conn.execute("DELETE FROM scenarios WHERE id = ?", (scenario_id,))
        return {"ok": True}

    # --- conversations and calls ---------------------------------------------
    CHAT = ("SELECT v.id, v.agent_id, a.name AS agent, v.channel, v.status, v.person_reason, v.started_at, v.last_at, v.ended_at, "
            "v.messages, v.errors, v.checks, v.booked, v.rescheduled, v.cancelled, v.first_message, v.summary, "
            "c.name AS customer, c.phone, c.email FROM conversations v JOIN agents a ON a.id = v.agent_id "
            "LEFT JOIN customers c ON c.id = v.customer_id ")

    def chat_out(r) -> dict:
        return dict(r, summary=json.loads(r["summary"]) if r["summary"] else None)

    @api.get("/conversations")
    def conversations(channel: str = "", status: str = "", show: str = "", agent_id: int | None = None, search: str = "",
                      days: int = 365, page: int = 1, conn=Depends(database)):
        where, args = ["v.messages > 0", "v.last_at >= ?"], [db.utc(-timedelta(days=min(max(days, 1), 3650)))]
        if channel in ("chat", "call"):
            where.append("v.channel = ?"), args.append(channel)
        if status == "needs":
            where.append("v.status IN ('waiting', 'person')")
        if show in ("booked", "errors"):
            where.append(f"v.{show} > 0")
        if agent_id:
            where.append("v.agent_id = ?"), args.append(agent_id)
        if search.strip():  # instr() is a plain text search, so % and _ have no special meaning
            where.append("(instr(lower(coalesce(c.name,'') || ' ' || coalesce(c.phone,'') || ' ' || coalesce(c.email,'')), ?) OR EXISTS "
                         "(SELECT 1 FROM events e WHERE e.conversation_id = v.id AND e.kind != 'claude_call' AND instr(lower(e.data), ?)))")
            args += [search.strip().lower()] * 2
        size, order = 50, "v.last_at" if status == "needs" else "v.last_at DESC"
        rows = conn.execute(f"{CHAT}WHERE {' AND '.join(where)} ORDER BY {order}, v.id DESC LIMIT ? OFFSET ?",
                            (*args, size + 1, (max(page, 1) - 1) * size)).fetchall()
        return {"items": [chat_out(r) for r in rows[:size]], "more": len(rows) > size}

    @api.get("/conversations/{conversation_id}")
    def conversation(conversation_id: int, conn=Depends(database)):
        row = conn.execute(f"{CHAT}WHERE v.id = ?", (conversation_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "That conversation doesn't exist.")
        spent = conn.execute("SELECT coalesce(sum(cost), 0), coalesce(sum(input_tokens + output_tokens + cache_read + cache_write), 0) "
                             "FROM usage WHERE conversation_id = ?", (conversation_id,)).fetchone()
        return chat_out(row) | {"cost": spent[0], "tokens": spent[1], "events": chat.events(conn, conversation_id)}

    @api.post("/conversations/{conversation_id}/reply")
    def reply(conversation_id: int, body: Text, user=Depends(member), conn=Depends(database)):
        chat_or_404(conn, conversation_id)
        chat.staff_reply(conn, conversation_id, body.text.strip(), user)
        return conversation(conversation_id, conn)

    @api.post("/conversations/{conversation_id}/status")
    def set_status(conversation_id: int, body: Status, user=Depends(member), conn=Depends(database)):
        chat_or_404(conn, conversation_id)
        chat.set_status(conn, conversation_id, body.status, user)
        return conversation(conversation_id, conn)

    @api.post("/conversations/{conversation_id}/summary")
    def summary(conversation_id: int, conn=Depends(database)):
        chat_or_404(conn, conversation_id)
        return claude(assist.summarise, conn, conversation_id)

    @api.post("/conversations/{conversation_id}/suggest")
    def suggest(conversation_id: int, conn=Depends(database)):
        chat_or_404(conn, conversation_id)
        return {"text": claude(assist.suggest_reply, conn, conversation_id)}

    @api.post("/conversations/{conversation_id}/translate")
    def translate(conversation_id: int, body: Text, conn=Depends(database)):
        chat_or_404(conn, conversation_id)
        return claude(assist.translate, conn, conversation_id, body.text[:40])

    @api.delete("/conversations/{conversation_id}")
    def delete_conversation(conversation_id: int, user=Depends(owner), conn=Depends(database)):
        chat.delete(conn, [chat_or_404(conn, conversation_id)["id"]], files)
        return {"ok": True}

    @api.get("/photos/{name}")
    def photo(name: str):
        if not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|webp)", name) or not (files / name).is_file():
            raise HTTPException(404, "That photo doesn't exist.")
        return FileResponse(files / name, media_type=MEDIA[name.rsplit(".", 1)[1]], headers={"X-Content-Type-Options": "nosniff"})

    # --- calendar ------------------------------------------------------------
    @api.get("/appointments")
    def appointments(start: date, end: date, agent_id: int | None = None, conn=Depends(database)):
        mine, args = ("AND a.agent_id = ? ", [agent_id]) if agent_id else ("", [])
        return [dict(r) for r in conn.execute(
            "SELECT a.*, c.name, c.phone, c.email, g.name AS agent FROM appointments a JOIN customers c ON c.id = a.customer_id "
            f"JOIN agents g ON g.id = a.agent_id WHERE substr(a.start_at, 1, 10) BETWEEN ? AND ? {mine}ORDER BY a.start_at",
            (start.isoformat(), end.isoformat(), *args))]

    def appointment(conn, appointment_id: int):
        row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "That appointment doesn't exist.")
        return row, agents.load(conn.execute("SELECT * FROM agents WHERE id = ?", (row["agent_id"],)).fetchone())

    def rules(job, *args, **kw):
        try:
            return job(*args, **kw)
        except booking.BookingError as e:
            raise HTTPException(422, str(e)) from None

    @api.get("/appointments/{appointment_id}/times")
    def times(appointment_id: int, day: date, conn=Depends(database)):
        a, cfg = appointment(conn, appointment_id)
        openings, reason = rules(booking.day_openings, conn, cfg, a["agent_id"], booking.length_of(a), a["transport_id"], day, cfg.now(), a["id"])
        return {"times": [{"time": f"{o:%H:%M}", "label": booking.time_label(o)} for o in openings], "reason": reason}

    @api.post("/appointments/{appointment_id}/move")
    def move(appointment_id: int, body: Move, user=Depends(member), conn=Depends(database)):
        a, cfg = appointment(conn, appointment_id)
        rules(booking.reschedule, conn, cfg, a["agent_id"], a["customer_id"], a["code"], body.date, body.time, "", cfg.now(),
              a["conversation_id"], by=user["name"])
        return {"ok": True}

    @api.post("/appointments/{appointment_id}/cancel")
    def cancel(appointment_id: int, user=Depends(member), conn=Depends(database)):
        a, cfg = appointment(conn, appointment_id)
        rules(booking.cancel, conn, cfg, a["agent_id"], a["customer_id"], a["code"], cfg.now(), a["conversation_id"], by=user["name"])
        return {"ok": True}

    # --- engagement ----------------------------------------------------------
    @api.get("/engagement")
    def engagement_page(user=Depends(member), conn=Depends(database)):
        sender = db.get_setting(conn, "sender")
        return {
            "sender": {k: sender[k] for k in ("email", "host", "port")} if sender else None,  # never the password
            "recipients": [dict(r) for r in conn.execute("SELECT * FROM recipients ORDER BY id")],
            "alerts": [dict(r) for r in conn.execute(
                "SELECT l.*, a.name AS agent FROM alerts l JOIN agents a ON a.id = l.agent_id ORDER BY l.id DESC LIMIT 100")],
            "emails": [dict(r, failed=r["sent_at"] is None and r["attempts"] > len(engagement.RETRY_MINUTES)) for r in conn.execute(
                "SELECT id, alert_id, to_email, subject, created_at, sent_at, attempts, last_error FROM emails ORDER BY id DESC LIMIT 300")]}

    @api.put("/engagement/sender")
    def save_sender(body: Sender, user=Depends(owner), conn=Depends(database)):
        old = db.get_setting(conn, "sender") or {}
        password = body.password.replace(" ", "") if body.host == "smtp.gmail.com" else body.password  # Gmail shows it with spaces
        if not password and (body.email.strip().lower(), body.host) != (old.get("email"), old.get("host")):
            raise HTTPException(422, "Enter the app password for this account.")
        sender = {"email": _email(body.email), "password": password or old["password"], "host": body.host, "port": body.port}
        try:
            send(sender, sender["email"], "Your alerts are connected",
                 "This account can now send alerts from your agent platform.", db.get_setting(conn, "company", ""))
        except Exception as e:
            raise HTTPException(422, f"Nothing was saved, because the test email failed. {engagement.explain(e)}") from None
        db.set_setting(conn, "sender", sender)
        conn.execute("UPDATE emails SET attempts = 0, next_try = ? WHERE sent_at IS NULL AND created_at > ?",
                     (db.utc(), db.utc(-timedelta(days=1))))
        # Old alerts that waited for an account would only confuse people now.
        conn.execute("DELETE FROM emails WHERE sent_at IS NULL AND created_at <= ?", (db.utc(-timedelta(days=1)),))
        engagement.wake.set()
        return {"ok": True}

    @api.delete("/engagement/sender")
    def remove_sender(user=Depends(owner), conn=Depends(database)):
        conn.execute("DELETE FROM settings WHERE key = 'sender'")
        return {"ok": True}

    def recipient_values(conn, body: Recipient):
        if body.agent_id is not None:
            agent_or_404(conn, body.agent_id)
        return _email(body.email), body.agent_id, body.booked, body.rescheduled, body.cancelled, body.person

    @api.post("/engagement/recipients")
    def add_recipient(body: Recipient, user=Depends(owner), conn=Depends(database)):
        return {"id": conn.execute("INSERT INTO recipients (email, agent_id, booked, rescheduled, cancelled, person) "
                                   "VALUES (?,?,?,?,?,?)", recipient_values(conn, body)).lastrowid}

    @api.put("/engagement/recipients/{recipient_id}")
    def edit_recipient(recipient_id: int, body: Recipient, user=Depends(owner), conn=Depends(database)):
        conn.execute("UPDATE recipients SET email = ?, agent_id = ?, booked = ?, rescheduled = ?, cancelled = ?, person = ? WHERE id = ?",
                     (*recipient_values(conn, body), recipient_id))
        return {"ok": True}

    @api.delete("/engagement/recipients/{recipient_id}")
    def remove_recipient(recipient_id: int, user=Depends(owner), conn=Depends(database)):
        conn.execute("DELETE FROM recipients WHERE id = ?", (recipient_id,))
        return {"ok": True}

    @api.post("/engagement/retry")
    def retry(user=Depends(owner), conn=Depends(database)):
        conn.execute("UPDATE emails SET attempts = 0, next_try = ? WHERE sent_at IS NULL", (db.utc(),))
        engagement.wake.set()
        return {"ok": True}

    # --- settings ------------------------------------------------------------
    @api.get("/settings")
    def settings(conn=Depends(database)):
        return {"company": db.get_setting(conn, "company", ""), "keep_days": db.get_setting(conn, "keep_days", 90),
                "users": [dict(r) for r in conn.execute("SELECT id, name, email, role, created_at FROM users ORDER BY id")]}

    @api.put("/settings")
    def save_settings(body: Company, user=Depends(owner), conn=Depends(database)):
        db.set_setting(conn, "company", body.company), db.set_setting(conn, "keep_days", body.keep_days)
        return {"ok": True}

    @api.post("/settings/claude")
    def check_claude(user=Depends(owner)):
        """Counting tokens is free, and it proves the sign-in works."""
        try:
            (client or llm.client()).messages.count_tokens(model=llm.HELPER_MODEL, messages=[{"role": "user", "content": "Hi"}])
        except anthropic.APIError as e:
            return {"ok": False, "message": llm.explain(e)}
        except TypeError:
            return {"ok": False, "message": "Claude isn't connected. Run `ant auth login` in the terminal, then restart."}
        return {"ok": True, "message": "Claude is connected."}

    @api.post("/users")
    def add_user(body: NewUser, user=Depends(owner), conn=Depends(database)):
        email, password = _email(body.email), auth.new_password(body.password)
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(409, "Someone already uses that email.")
        return {"id": conn.execute("INSERT INTO users (email, name, role, password, created_at) VALUES (?,?,?,?,?)",
                                   (email, body.name, body.role, password, db.utc())).lastrowid}

    @api.delete("/users/{user_id}")
    def remove_user(user_id: int, user=Depends(owner), conn=Depends(database)):
        if user_id == user["id"]:
            raise HTTPException(422, "You can't remove your own login.")
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return {"ok": True}

    @api.post("/password")
    def change_password(body: Password, request: Request, response: Response, user=Depends(member), conn=Depends(database)):
        if not auth.check_password(body.current, user["password"]):
            raise HTTPException(422, "Your current password isn't right.")
        conn.execute("UPDATE users SET password = ? WHERE id = ?", (auth.new_password(body.new), user["id"]))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))  # log out everywhere else
        auth.log_in(conn, user["id"], request, response)
        return {"ok": True}

    both = APIRouter()
    both.include_router(door), both.include_router(api)
    return both
