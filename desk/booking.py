"""The booking rules. Plain Python, no AI: the agent can only do what this allows."""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta

from . import db, engagement
from .agents import DAYS, Config

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I/L


class BookingError(Exception):
    """A rule said no. The message goes back to the agent, which explains it."""


# --- formatting ------------------------------------------------------------

def stamp(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def time_label(t) -> str:
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def day_label(d: date) -> str:
    return f"{d:%A}, {d:%B} {d.day}, {d.year}"


def when_label(dt: datetime) -> str:
    return f"{day_label(dt.date())} at {time_label(dt)}"


# --- customers -------------------------------------------------------------

def clean_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if not 7 <= len(digits) <= 15:
        raise BookingError("That phone number doesn't look complete. Ask the customer to check it.")
    return digits


def clean_email(email: str) -> str:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+", email):
        raise BookingError("That email address doesn't look right. Ask the customer to check it.")
    return email


def find_customer(conn: sqlite3.Connection, phone: str, email: str) -> sqlite3.Row | None:
    """Both must match, so knowing only someone's email or phone shows nothing."""
    return conn.execute("SELECT * FROM customers WHERE phone = ? AND email = ?",
                        (clean_phone(phone), clean_email(email))).fetchone()


def register_customer(conn, name: str, phone: str, email: str) -> sqlite3.Row:
    name = " ".join(name.split())[:100]
    if len(name) < 2:
        raise BookingError("Ask the customer for their name.")
    conn.execute("INSERT INTO customers (name, phone, email, created_at) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (phone, email) DO NOTHING",
                 (name, clean_phone(phone), clean_email(email), db.utc()))
    return find_customer(conn, phone, email)


def upcoming(conn, agent_id: int, customer_id: int, now: datetime) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM appointments WHERE agent_id = ? AND customer_id = ? AND status = 'booked' "
                        "AND start_at > ? ORDER BY start_at", (agent_id, customer_id, stamp(now))).fetchall()


# --- available times -------------------------------------------------------

def _service(cfg: Config, key: str):
    if not (found := cfg.service(key)):
        raise BookingError(f"Unknown service '{key}'. Use one of: {', '.join(s.id for s in cfg.services)}.")
    return found


def _transport(cfg: Config, key: str):
    """None when this business has no transportation options."""
    if not cfg.transportation:
        return None
    if not (found := cfg.transport(key)):
        raise BookingError(f"Unknown transportation option '{key}'. Use one of: "
                           f"{', '.join(t.id for t in cfg.transportation)}.")
    return found


def day_openings(conn, cfg: Config, agent_id: int, minutes: int, transport_id: str, day: date, now: datetime,
                 ignore_id: int = -1) -> tuple[list[datetime], str]:
    """Free start times on one day, plus the reason when there are none.

    ignore_id leaves out an appointment that is being moved, so it doesn't block itself.
    """
    transport = _transport(cfg, transport_id)
    if transport and transport.max_service_minutes and minutes > transport.max_service_minutes:
        raise BookingError(f"'{transport.name}' isn't available for this service: it takes {minutes} minutes and the "
                           f"limit is {transport.max_service_minutes}. Offer another transportation option.")
    if day < now.date():
        return [], "That date is in the past."
    if day > now.date() + timedelta(days=cfg.max_days_ahead):
        return [], f"We only book up to {cfg.max_days_ahead} days ahead."
    hours = cfg.open_hours(day)
    if hours is None:
        return [], "We're closed that day."
    if transport and DAYS[day.weekday()] not in transport.days:
        return [], f"'{transport.name}' isn't offered that day."

    booked = conn.execute(
        "SELECT start_at, end_at, transport_id FROM appointments WHERE agent_id = ? AND status = 'booked' "
        "AND substr(start_at, 1, 10) = ? AND id != ?", (agent_id, day.isoformat(), ignore_id)).fetchall()
    if (transport and transport.max_per_day
            and sum(b["transport_id"] == transport.id for b in booked) >= transport.max_per_day):
        return [], f"'{transport.name}' is fully booked that day."
    busy = [(datetime.fromisoformat(b["start_at"]), datetime.fromisoformat(b["end_at"])) for b in booked]

    openings = []
    start, close = datetime.combine(day, hours[0]), datetime.combine(day, hours[1])
    length = timedelta(minutes=minutes)
    while start + length <= close:
        end = start + length
        # The busiest moment is always when some appointment starts.
        moments = [start] + [s for s, _ in busy if start < s < end]
        peak = max(sum(s <= m < e for s, e in busy) for m in moments)
        if (peak < cfg.capacity
                and (not transport or transport.arrive_from <= f"{start:%H:%M}" <= transport.arrive_to)
                and start >= now + timedelta(minutes=cfg.min_notice_minutes)):
            openings.append(start)
        start += timedelta(minutes=cfg.slot_minutes)
    return openings, "" if openings else "No times are left that day."


def soonest_openings(conn, cfg, agent_id, minutes, transport_id, after: date, now, ignore_id=-1,
                     days=2) -> list[list[datetime]]:
    """Openings on the next `days` days that have any, starting at `after`."""
    found = []
    first = max(after, now.date())
    for offset in range(cfg.max_days_ahead + 1):
        openings, _ = day_openings(conn, cfg, agent_id, minutes, transport_id, first + timedelta(days=offset), now, ignore_id)
        if openings:
            found.append(openings)
            if len(found) == days:
                break
    return found


# --- book, reschedule, cancel ----------------------------------------------

def _tell(conn, cfg: Config, event: str, appt, conversation_id, was: str = "", by: str = "") -> None:
    """Alert the team, and email the customer if the agent is set to."""
    customer = conn.execute("SELECT * FROM customers WHERE id = ?", (appt["customer_id"],)).fetchone()
    start = datetime.fromisoformat(appt["start_at"])
    about = [f"When: {when_label(start)}" + (f" (was {was})" if was else ""), f"Service: {appt['service_name']}"]
    if appt["transport_name"]:
        about.append(f"Transportation: {appt['transport_name']}")
    team = [f"Appointment {event}: {appt['code']}", *about,
            f"Customer: {customer['name']}, phone {customer['phone']}, {customer['email']}"]
    if appt["details"]:
        team.append(f"Details: {appt['details']}")
    if by:
        team.append(f"Changed by: {by}")
    twin = conn.execute("SELECT name FROM customers WHERE id != ? AND (phone = ? OR email = ?) LIMIT 1",
                        (customer["id"], customer["phone"], customer["email"])).fetchone()
    if twin:
        team.append(f"Check: another customer record ({twin['name']}) has the same phone or email.")
    short = f"{start:%a} {start:%b} {start.day} {time_label(start)}"
    engagement.raise_alert(conn, appt["agent_id"], event, f"{event.capitalize()}: {appt['service_name']}, {short}",
                           "\n".join(team), conversation_id)
    if cfg.confirm_customer:
        engagement.queue_email(
            conn, customer["email"], f"Your appointment at {cfg.business} is {event}",
            "\n".join([f"Hi {customer['name']},", "", f"Your appointment is {event}.", "", *about,
                       f"Appointment code: {appt['code']}", "",
                       f"To change it, contact {cfg.business}" + (f" at {cfg.phone}." if cfg.phone else ".")]))


def _parse_start(day: str, clock: str) -> datetime:
    try:
        return datetime.fromisoformat(f"{day.strip()}T{clock.strip()}")
    except ValueError:
        raise BookingError("Use a date like 2027-01-05 and a 24-hour time like 09:30.") from None


def _require_open(conn, cfg, agent_id, minutes, transport_id, start, now, ignore_id=-1):
    openings, reason = day_openings(conn, cfg, agent_id, minutes, transport_id, start.date(), now, ignore_id)
    if start not in openings:
        others = ", ".join(time_label(o) for o in openings)
        raise BookingError(f"{when_label(start)} isn't available. "
                           + (f"Open times that day: {others}." if others else reason))


def own_appointment(conn, agent_id: int, customer_id: int, code: str, now) -> sqlite3.Row:
    appt = conn.execute("SELECT * FROM appointments WHERE code = ? AND customer_id = ? AND agent_id = ?",
                        (code.strip().upper(), customer_id, agent_id)).fetchone()
    if appt is None:
        raise BookingError("This customer has no appointment with that code.")
    if appt["status"] == "cancelled":
        raise BookingError("That appointment is already cancelled. Book a new one instead.")
    if appt["start_at"] <= stamp(now):
        raise BookingError("That appointment has already started or passed, so it can't be changed.")
    return appt


def length_of(appt) -> int:
    """An appointment keeps its length even if the service list changes later."""
    return int((datetime.fromisoformat(appt["end_at"]) - datetime.fromisoformat(appt["start_at"])).total_seconds() // 60)


def _by_id(conn, appt_id):
    return conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()


def book(conn, cfg: Config, agent_id: int, customer_id: int, service_id: str, transport_id: str, day: str, clock: str,
         details: str, now: datetime, conversation_id: int | None = None) -> sqlite3.Row:
    start = _parse_start(day, clock)
    service, transport = _service(cfg, service_id), _transport(cfg, transport_id)
    with db.write(conn):
        if conn.execute("SELECT 1 FROM appointments WHERE agent_id = ? AND customer_id = ? AND start_at = ? "
                        "AND service_id = ? AND status = 'booked'",
                        (agent_id, customer_id, stamp(start), service_id)).fetchone():
            raise BookingError("This customer already has this service booked at that time.")
        _require_open(conn, cfg, agent_id, service.minutes, transport_id, start, now)
        code = "AP-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        cur = conn.execute(
            "INSERT INTO appointments (code, agent_id, customer_id, conversation_id, service_id, service_name, "
            "transport_id, transport_name, start_at, end_at, details, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, agent_id, customer_id, conversation_id, service.id, service.name,
             transport.id if transport else "", transport.name if transport else "", stamp(start),
             stamp(start + timedelta(minutes=service.minutes)), " ".join(details.split())[:500], db.utc()))
        appt = _by_id(conn, cur.lastrowid)
        _tell(conn, cfg, "booked", appt, conversation_id)
    return appt


def reschedule(conn, cfg: Config, agent_id: int, customer_id: int, code: str, day: str, clock: str,
               transport_id: str, now: datetime, conversation_id: int | None = None, by: str = "") -> sqlite3.Row:
    start = _parse_start(day, clock)
    with db.write(conn):
        old = own_appointment(conn, agent_id, customer_id, code, now)
        transport_id = transport_id or old["transport_id"]
        if (stamp(start), transport_id) == (old["start_at"], old["transport_id"]):
            raise BookingError("The appointment is already at that time.")
        minutes = length_of(old)
        _require_open(conn, cfg, agent_id, minutes, transport_id, start, now, ignore_id=old["id"])
        transport = _transport(cfg, transport_id)
        conn.execute("UPDATE appointments SET start_at = ?, end_at = ?, transport_id = ?, transport_name = ?, "
                     "reminded = 0 WHERE id = ?",
                     (stamp(start), stamp(start + timedelta(minutes=minutes)), transport.id if transport else "",
                      transport.name if transport else "", old["id"]))
        appt = _by_id(conn, old["id"])
        _tell(conn, cfg, "rescheduled", appt, conversation_id,
              was=when_label(datetime.fromisoformat(old["start_at"])), by=by)
    return appt


def cancel(conn, cfg: Config, agent_id: int, customer_id: int, code: str, now: datetime,
           conversation_id: int | None = None, by: str = "") -> sqlite3.Row:
    with db.write(conn):
        old = own_appointment(conn, agent_id, customer_id, code, now)
        conn.execute("UPDATE appointments SET status = 'cancelled' WHERE id = ?", (old["id"],))
        appt = _by_id(conn, old["id"])
        _tell(conn, cfg, "cancelled", appt, conversation_id, by=by)
    return appt


def queue_reminders(conn) -> int:
    """Email customers a day before, for agents that have reminders turned on."""
    from . import agents
    count = 0
    for row in conn.execute("SELECT * FROM agents WHERE NOT deleted").fetchall():
        cfg = agents.load(row)
        if not cfg.remind_customer:
            continue
        now = cfg.now()
        for a in conn.execute(
                "SELECT a.*, c.name, c.email FROM appointments a JOIN customers c ON c.id = a.customer_id "
                "WHERE a.agent_id = ? AND a.status = 'booked' AND NOT a.reminded AND a.start_at > ? AND a.start_at <= ?",
                (row["id"], stamp(now), stamp(now + timedelta(days=1)))).fetchall():
            with db.write(conn):
                conn.execute("UPDATE appointments SET reminded = 1 WHERE id = ?", (a["id"],))
                engagement.queue_email(
                    conn, a["email"], f"Reminder: your appointment at {cfg.business}",
                    f"Hi {a['name']},\n\nThis is a reminder of your appointment.\n\n"
                    f"When: {when_label(datetime.fromisoformat(a['start_at']))}\nService: {a['service_name']}\n"
                    f"Appointment code: {a['code']}\n\n"
                    f"To change it, contact {cfg.business}" + (f" at {cfg.phone}." if cfg.phone else "."))
            count += 1
    return count
