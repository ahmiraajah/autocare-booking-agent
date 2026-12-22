"""Send saved alerts to the team by email.

booking.py saves every alert in the database first. This module then emails the
ones that haven't gone out yet. If email isn't set up, or sending fails, the
alert stays on the /team page and is tried again after the next change.

To add another channel (Slack, SMS), write a function like send_email.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
import threading
from datetime import datetime
from email.message import EmailMessage

import certifi

from . import config, db  # config loads .env

log = logging.getLogger("autocare.alerts")
MAX_ATTEMPTS = 5
_sending = threading.Lock()  # one sender at a time, so nothing goes out twice


def email_ready() -> bool:
    return all(os.getenv(k) for k in ("ALERT_EMAIL_TO", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))


def send_email(subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ["SMTP_USER"]
    msg["To"] = os.environ["ALERT_EMAIL_TO"]
    msg.set_content(body)
    tls = ssl.create_default_context(cafile=certifi.where())
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=15) as smtp:
        smtp.starttls(context=tls)
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


def deliver_pending(db_path=None, send=send_email) -> int:
    """Email every alert that hasn't been sent. Returns how many went out."""
    sent = 0
    with _sending:
        conn = db.connect(db_path)
        try:
            for a in conn.execute("SELECT * FROM alerts WHERE emailed_at IS NULL AND attempts < ? ORDER BY id",
                                  (MAX_ATTEMPTS,)).fetchall():
                try:
                    send(a["subject"], a["body"])
                except Exception as e:  # a mail problem must never break a booking
                    log.warning("alert %s was not emailed: %s", a["id"], e)
                    conn.execute("UPDATE alerts SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                                 (str(e)[:300], a["id"]))
                else:
                    sent += 1
                    conn.execute("UPDATE alerts SET emailed_at = ?, last_error = NULL WHERE id = ?",
                                 (datetime.now().isoformat(timespec="minutes"), a["id"]))
        finally:
            conn.close()
    return sent


def notify() -> None:
    """Called after each change. Sends in the background so the customer doesn't wait."""
    if email_ready():
        threading.Thread(target=deliver_pending, daemon=True).start()


if __name__ == "__main__":
    # python -m autocare.alerts : send a test email
    if not email_ready():
        raise SystemExit("Email isn't set up. Fill in ALERT_EMAIL_TO and the SMTP_ lines in .env first.")
    send_email("AutoCare test alert", "Email alerts are working.")
    print("Test email sent to", os.environ["ALERT_EMAIL_TO"])
