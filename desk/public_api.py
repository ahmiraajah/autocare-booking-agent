"""What customers can reach: the chat and call page for one agent."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import agents, auth, chat, db


class MessageIn(BaseModel):
    token: str | None = Field(None, max_length=100)
    text: str = Field("", max_length=4000)
    photo: str | None = Field(None, max_length=4_200_000)  # base64
    channel: str = Field("chat", pattern="^(chat|call)$")
    after: int = 0


class EndIn(BaseModel):
    token: str = Field(max_length=100)


def routes(path=None, engine: chat.Engine | None = None) -> APIRouter:
    api = APIRouter(prefix="/api/public")
    engine = engine or chat.Engine(path)
    per_minute = auth.Limiter(20, 60)
    new_per_hour = auth.Limiter(30, 3600)

    def find_agent(conn, slug: str, request: Request):
        agent = conn.execute("SELECT * FROM agents WHERE slug = ? AND NOT deleted", (slug,)).fetchone()
        if agent is None:
            raise HTTPException(404, "This assistant doesn't exist.")
        # While an agent is off, only the logged-in team can try it.
        if not agent["live"] and not auth.current_user(conn, request):
            raise HTTPException(403, "This assistant isn't available right now.")
        return agent

    def find_chat(conn, agent, token: str | None):
        return conn.execute("SELECT * FROM conversations WHERE token = ? AND agent_id = ?",
                            (token or "", agent["id"])).fetchone()

    def show(conn, conversation_id: int, after: int) -> dict:
        row = chat.get(conn, conversation_id)
        return {"token": row["token"], "status": row["status"], "events": [
            {"id": e["id"], "kind": e["kind"], "text": e["data"]["text"], "photo": bool(e["data"].get("photo")),
             "name": e["name"]} for e in chat.events(conn, conversation_id, after, only_visible=True)]}

    @api.get("/{slug}")
    def about(slug: str, request: Request):
        with db.opened(path) as conn:
            agent = find_agent(conn, slug, request)
            cfg = agents.load(agent)
            return {"business": cfg.business, "agent_name": cfg.agent_name, "greeting": cfg.greeting, "phone": cfg.phone,
                    "calls": cfg.calls, "photos": cfg.photos, "person": cfg.person, "live": bool(agent["live"]),
                    "services": [s.name for s in cfg.services][:8] if cfg.booking else []}

    @api.post("/{slug}/messages")
    def message(slug: str, body: MessageIn, request: Request):
        ip = request.client.host if request.client else ""
        if not per_minute.allow(ip):
            raise HTTPException(429, "You're sending messages very quickly. Please wait a moment.")
        with db.opened(path) as conn:
            agent = find_agent(conn, slug, request)
            cfg = agents.load(agent)
            if body.channel == "call" and not cfg.calls:
                raise HTTPException(403, "Calls are turned off for this assistant.")
            today = conn.execute("SELECT count(*) FROM events e JOIN conversations v ON v.id = e.conversation_id "
                                 "WHERE v.agent_id = ? AND e.kind = 'customer_message' AND e.at > ?",
                                 (agent["id"], db.utc(-timedelta(days=1)))).fetchone()[0]
            if today >= cfg.daily_messages:
                raise HTTPException(429, "We've reached today's message limit." +
                                    (f" Please call {cfg.phone}." if cfg.phone else " Please try again tomorrow."))
            row = find_chat(conn, agent, body.token)
            # Dates in the instructions go stale, so a chat that has been quiet for a day starts fresh.
            if row is None or (row["status"] in ("ai", "closed") and row["last_at"] < db.utc(-timedelta(days=1))):
                if not new_per_hour.allow(ip):
                    raise HTTPException(429, "Too many new conversations from here. Please try again later.")
                conversation_id, body.after = chat.start(conn, agent, body.channel), 0
            else:
                conversation_id = row["id"]
        try:
            engine.receive(conversation_id, body.text, body.photo)
        except chat.Refused as e:
            raise HTTPException(422, str(e)) from None
        with db.opened(path) as conn:
            return show(conn, conversation_id, body.after)

    @api.get("/{slug}/messages")
    def messages(slug: str, token: str, request: Request, after: int = 0):
        with db.opened(path) as conn:
            row = find_chat(conn, find_agent(conn, slug, request), token)
            if row is None:
                raise HTTPException(404, "That conversation has ended.")
            return show(conn, row["id"], after)

    @api.post("/{slug}/end")
    def end(slug: str, body: EndIn, request: Request):
        with db.opened(path) as conn:
            row = find_chat(conn, find_agent(conn, slug, request), body.token)
            if row and not row["ended_at"]:
                conn.execute("UPDATE conversations SET ended_at = ? WHERE id = ?", (db.utc(), row["id"]))
        return {"ok": True}

    return api
