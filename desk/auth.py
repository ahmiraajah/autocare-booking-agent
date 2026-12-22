"""Team logins: password hashing, sessions and roles.

Owners can do everything. Members work with conversations and appointments but
can't change agents, email settings or other people's logins.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time
from datetime import timedelta

from fastapi import HTTPException, Request, Response

from . import db

COOKIE = "desk_session"
SESSION_DAYS = 14


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, digest = stored.split(":")
    return hmac.compare_digest(hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), digest)


_NOBODY = hash_password(secrets.token_hex(8))  # checked for unknown emails, so timing doesn't reveal who has a login


class Limiter:
    """Allows `most` tries per key in `seconds`. Kept in memory."""

    def __init__(self, most: int, seconds: int):
        self.most, self.seconds, self.seen, self.lock = most, seconds, {}, threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            if len(self.seen) > 10_000:
                self.seen = {k: v for k, v in self.seen.items() if v and now - v[-1] < self.seconds}
            tries = [t for t in self.seen.get(key, []) if now - t < self.seconds]
            if len(tries) >= self.most:
                self.seen[key] = tries
                return False
            self.seen[key] = tries + [now]
            return True

    def clear(self, key: str) -> None:
        with self.lock:
            self.seen.pop(key, None)


def is_local(request: Request) -> bool:
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except (AttributeError, ValueError):
        return False


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def log_in(conn, user_id: int, request: Request, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (db.utc(),))
    conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_hash(token), user_id, db.utc(timedelta(days=SESSION_DAYS))))
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")


def log_out(conn, request: Request, response: Response) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE)


def current_user(conn, request: Request):
    token = request.cookies.get(COOKIE)
    return conn.execute("SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ? AND s.expires_at > ?",
                        (_hash(token), db.utc())).fetchone() if token else None


def new_password(password: str) -> str:
    if len(password) < 10:
        raise HTTPException(422, "Use a password with at least 10 characters.")
    return hash_password(password)
