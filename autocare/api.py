"""The web server: the chat page, the chat API and the team page."""

from __future__ import annotations

import ipaddress
import logging
import os
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

import anthropic
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from . import alerts, booking, config, db, traces
from .agent import BookingAgent, NotSignedIn

log = logging.getLogger("autocare.api")
WEB = Path(__file__).resolve().parent.parent / "web"
MAX_CHATS = 500
IDLE_SECONDS = 60 * 60


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str = Field(min_length=1, max_length=4000)


class Chats:
    """Open chats, kept in memory: a restart forgets the conversation, never the bookings."""

    def __init__(self, factory):
        self.factory, self.lock, self.chats = factory, threading.Lock(), OrderedDict()

    def get(self, session_id):
        with self.lock:
            now = time.time()
            for sid in [s for s, c in self.chats.items() if now - c[2] > IDLE_SECONDS]:
                del self.chats[sid]
            if session_id not in self.chats:
                while len(self.chats) >= MAX_CHATS:
                    self.chats.popitem(last=False)
                session_id = uuid.uuid4().hex
                self.chats[session_id] = [self.factory(), threading.Lock(), now]
            self.chats[session_id][2] = now
            self.chats.move_to_end(session_id)
            return session_id, *self.chats[session_id][:2]


def team_only(request: Request, login: HTTPBasicCredentials | None = Depends(HTTPBasic(auto_error=False))):
    """The team page shows customer details: it needs a password, or this same computer."""
    password = os.getenv("TEAM_PASSWORD")
    if password:
        if login and secrets.compare_digest(login.password.encode(), password.encode()):
            return
        raise HTTPException(401, "Password needed", headers={"WWW-Authenticate": "Basic"})
    host = request.client.host if request.client else ""
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if not local:
        raise HTTPException(403, "Set TEAM_PASSWORD in .env to open this page from another computer.")


def create_app(agent_factory=BookingAgent, db_path=None, now=datetime.now) -> FastAPI:
    app = FastAPI(title="AutoCare booking agent")
    chats = Chats(agent_factory)
    shop = config.load_shop()

    @app.get("/", include_in_schema=False)
    def chat_page():
        return FileResponse(WEB / "index.html")

    @app.get("/team", include_in_schema=False, dependencies=[Depends(team_only)])
    def team_page():
        return FileResponse(WEB / "team.html")

    @app.get("/api/shop")
    def shop_info():
        return {"name": shop.name, "agent_name": shop.agent_name, "phone": shop.phone, "greeting": shop.greeting,
                "services": [{"name": s.name, "minutes": s.minutes} for s in shop.services.values()],
                "hours": [{"day": d.capitalize(), "hours": f"{booking.time_label(h[0])} to {booking.time_label(h[1])}"
                           if h else "Closed"} for d, h in shop.hours.items()]}

    @app.post("/api/chat")
    def chat(req: ChatRequest):
        session_id, agent, lock = chats.get(req.session_id)
        with lock:
            try:
                turn = agent.respond(req.message)
            except (NotSignedIn, anthropic.AuthenticationError):
                raise HTTPException(500, "Claude isn't signed in. Run `ant auth login` in the terminal, then restart.")
            except anthropic.RateLimitError:
                raise HTTPException(429, "We're busy right now. Please try again in a moment.")
            except anthropic.APIConnectionError:
                raise HTTPException(503, "Couldn't reach the AI service. Please try again.")
            except anthropic.APIError as e:
                log.error("Claude API error: %s", e)
                raise HTTPException(502, "The AI service returned an error. The terminal shows the details.")
        return {"session_id": session_id, "reply": turn.reply,
                "actions": [c.name for c in turn.tool_calls if not c.is_error]}

    @app.get("/api/team", dependencies=[Depends(team_only)])
    def team_data():
        conn = db.connect(db_path)
        try:
            appts = conn.execute(
                "SELECT a.code, a.start_at, a.service_name, a.transport_name, a.vehicle, a.notes, "
                "c.name, c.phone, c.email FROM appointments a JOIN customers c ON c.id = a.customer_id "
                "WHERE a.status = 'booked' AND a.end_at >= ? ORDER BY a.start_at",
                (booking.stamp(now()),)).fetchall()
            week = traces.stats(conn, now() - timedelta(days=7))
            recent = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT 50").fetchall()
        finally:
            conn.close()
        return {"shop": shop.name, "week": week, "email_ready": alerts.email_ready(),
                "appointments": [dict(a, when=booking.when_label(datetime.fromisoformat(a["start_at"]))) for a in appts],
                "alerts": [dict(a) for a in recent]}

    @app.get("/api/team/conversations", dependencies=[Depends(team_only)])
    def conversations(search: str = ""):
        conn = db.connect(db_path)
        try:
            return traces.list_conversations(conn, search)
        finally:
            conn.close()

    @app.get("/api/team/conversations/{conversation_id}", dependencies=[Depends(team_only)])
    def conversation(conversation_id: int):
        conn = db.connect(db_path)
        try:
            found = traces.get_conversation(conn, conversation_id)
        finally:
            conn.close()
        if found is None:
            raise HTTPException(404, "No conversation with that number.")
        return found

    return app


app = create_app()
