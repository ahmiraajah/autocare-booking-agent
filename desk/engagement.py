"""Alerts to the team and emails to customers.

Every alert and email is saved first, in the same transaction as the change that
caused it. A background worker then sends what's waiting and retries failures.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import threading
from datetime import timedelta
from email.message import EmailMessage

import certifi

from . import db

log = logging.getLogger("desk.email")
EVENTS = ("booked", "rescheduled", "cancelled", "person")
RETRY_MINUTES = [1, 5, 30, 120]   # after that, the email is marked failed
_sending = threading.Lock()       # one sender at a time, so nothing goes out twice
wake = threading.Event()          # tells the worker there's something to do


def queue_email(conn, to: str, subject: str, body: str, alert_id: int | None = None) -> None:
    now = db.utc()
    conn.execute("INSERT INTO emails (alert_id, to_email, subject, body, created_at, next_try) VALUES (?,?,?,?,?,?)",
                 (alert_id, to, " ".join(subject.split())[:200], body, now, now))
    wake.set()


def raise_alert(conn, agent_id: int, event: str, subject: str, body: str, conversation_id: int | None) -> None:
    alert_id = conn.execute(
        "INSERT INTO alerts (agent_id, conversation_id, event, subject, body, created_at) VALUES (?,?,?,?,?,?)",
        (agent_id, conversation_id, event, subject, body, db.utc())).lastrowid
    assert event in EVENTS  # it becomes a column name below
    people = conn.execute(f"SELECT DISTINCT lower(email) AS email FROM recipients WHERE {event} "
                          "AND (agent_id IS NULL OR agent_id = ?)", (agent_id,)).fetchall()
    for p in people:
        queue_email(conn, p["email"], subject, body, alert_id)


def send(sender: dict, to: str, subject: str, body: str, from_name: str = "") -> None:
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    name = "".join(c for c in from_name if c.isalnum() or c in " &'-").strip()
    msg["From"] = f'"{name}" <{sender["email"]}>' if name else sender["email"]
    msg.set_content(body)
    tls = ssl.create_default_context(cafile=certifi.where())
    with smtplib.SMTP(sender["host"], sender["port"], timeout=20) as smtp:
        smtp.starttls(context=tls)
        smtp.login(sender["email"], sender["password"])
        smtp.send_message(msg)


def explain(error: Exception) -> str:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return ("The email account refused the password. For Gmail, use an app password from "
                "myaccount.google.com/apppasswords, not your normal password.")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "The mail server refused that address. Check it for typos."
    if isinstance(error, OSError) and not isinstance(error, smtplib.SMTPException):
        return f"Couldn't reach the mail server. Check the internet connection. ({error})"
    return str(error)[:300]


def deliver(path=None, send=send) -> int:
    """Send the emails that are due. Returns how many went out."""
    sent = 0
    with _sending, db.opened(path) as conn:
        sender = db.get_setting(conn, "sender")
        if not sender:
            return 0  # they wait until a sending account is connected
        company = db.get_setting(conn, "company", "")
        for e in conn.execute("SELECT * FROM emails WHERE sent_at IS NULL AND attempts <= ? AND next_try <= ? "
                              "ORDER BY id LIMIT 50", (len(RETRY_MINUTES), db.utc())).fetchall():
            try:
                send(sender, e["to_email"], e["subject"], e["body"], company)
            except Exception as error:
                log.warning("email %s failed: %s", e["id"], error)
                wait = RETRY_MINUTES[min(e["attempts"], len(RETRY_MINUTES) - 1)]
                conn.execute("UPDATE emails SET attempts = attempts + 1, last_error = ?, next_try = ? WHERE id = ?",
                             (explain(error), db.utc(timedelta(minutes=wait)), e["id"]))
            else:
                sent += 1
                conn.execute("UPDATE emails SET sent_at = ?, last_error = NULL WHERE id = ?", (db.utc(), e["id"]))
    return sent
