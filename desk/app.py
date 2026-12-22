"""Puts it together: web pages, APIs and the background worker."""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import assist, booking, chat, db, engagement, llm
from .public_api import routes as public_routes
from .team_api import routes as team_routes

log = logging.getLogger("desk.worker")
WEB = Path(__file__).resolve().parent.parent / "web"


def work_once(path=None, client=None, files: Path | None = None) -> None:
    """One round of background jobs. A job that fails is logged and doesn't stop the others."""
    def reminders():
        with db.opened(path) as conn:
            booking.queue_reminders(conn)

    def summaries():
        with db.opened(path) as conn:
            assist.summarise_idle(conn, client)

    def tidy():
        with db.opened(path) as conn:
            chat.forget_old(conn, files or db.DATA_DIR / "photos")

    for job in (reminders, lambda: engagement.deliver(path), summaries, tidy):
        try:
            job()
        except llm.NotConnected as e:
            log.warning("%s", e)
        except Exception as e:
            log.warning("background job failed: %s", llm.explain(e))


def create_app(path=None, client=None, files: Path | None = None, worker: bool = True, send=engagement.send) -> FastAPI:
    db.init(path)

    @asynccontextmanager
    async def lifespan(app):
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                engagement.wake.clear()
                work_once(path, client, files)
                engagement.wake.wait(20)

        if worker:
            threading.Thread(target=loop, daemon=True).start()
        yield
        stop.set()
        engagement.wake.set()

    app = FastAPI(title="Agent platform", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def explain_bad_input(request: Request, error: RequestValidationError):
        parts = []
        for e in error.errors()[:3]:
            message = e["msg"].removeprefix("Value error, ")
            where = [str(p + 1) if isinstance(p, int) else p.replace("_", " ") for p in e["loc"] if p not in ("body", "config", "query")]
            parts.append(message if e["type"] == "value_error" else f"{' '.join(where).capitalize()}: {message}.")
        return JSONResponse({"detail": " ".join(parts)}, status_code=422)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/c/"):  # only the customer page may be shown inside other websites
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    engine = chat.Engine(path, client, files)
    app.include_router(team_routes(path, client, files, send))
    app.include_router(public_routes(path, engine))

    @app.get("/")
    def platform():
        return FileResponse(WEB / "app.html")

    @app.get("/c/{slug}")
    def customer_page(slug: str):
        return FileResponse(WEB / "chat.html")

    @app.get("/widget.js")
    def widget():
        return FileResponse(WEB / "widget.js", media_type="text/javascript")

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
