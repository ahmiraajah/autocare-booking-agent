"""The booking rules. Plain Python, no AI: the agent can only do what this allows."""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta

from . import db
from .config import WEEKDAYS, Shop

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


def register_customer(conn, name: str, phone: str, email: str, now: datetime) -> sqlite3.Row:
    name = " ".join(name.split())[:100]
    if len(name) < 2:
        raise BookingError("Ask the customer for their name.")
    conn.execute("INSERT INTO customers (name, phone, email, created_at) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (phone, email) DO NOTHING",
                 (name, clean_phone(phone), clean_email(email), stamp(now)))
    return find_customer(conn, phone, email)


def upcoming(conn, customer_id: int, now: datetime) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM appointments WHERE customer_id = ? AND status = 'booked' "
                        "AND start_at > ? ORDER BY start_at", (customer_id, stamp(now))).fetchall()


# --- available times -------------------------------------------------------

def _choice(options: dict, key: str, what: str):
    if key not in options:
        raise BookingError(f"Unknown {what} '{key}'. Use one of: {', '.join(options)}.")
    return options[key]


def day_openings(conn, shop: Shop, service_id: str, transport_id: str, day: date, now: datetime,
                 ignore_id: int = -1) -> tuple[list[datetime], str]:
    """Free start times on one day, plus the reason when there are none.

    ignore_id leaves out an appointment that is being moved, so it doesn't block itself.
    """
    service = _choice(shop.services, service_id, "service")
    transport = _choice(shop.transportation, transport_id, "transportation option")
    if transport.max_service_minutes and service.minutes > transport.max_service_minutes:
        raise BookingError(f"'{transport.name}' isn't available for {service.name}: it takes "
                           f"{service.minutes} minutes and the limit is {transport.max_service_minutes}. "
                           "Offer another transportation option.")

    if day < now.date():
        return [], "That date is in the past."
    if day > now.date() + timedelta(days=shop.max_days_ahead):
        return [], f"We only book up to {shop.max_days_ahead} days ahead."
    weekday = WEEKDAYS[day.weekday()]
    hours = shop.hours[weekday]
    if hours is None or day in shop.closed_dates:
        return [], "The shop is closed that day."
    if weekday not in transport.days:
        return [], f"'{transport.name}' doesn't run that day."

    booked = conn.execute(
        "SELECT start_at, end_at, transport_id FROM appointments "
        "WHERE status = 'booked' AND substr(start_at, 1, 10) = ? AND id != ?",
        (day.isoformat(), ignore_id)).fetchall()
    if transport.max_per_day and sum(b["transport_id"] == transport_id for b in booked) >= transport.max_per_day:
        return [], f"'{transport.name}' is fully booked that day."
    busy = [(datetime.fromisoformat(b["start_at"]), datetime.fromisoformat(b["end_at"])) for b in booked]

    openings = []
    start, close = datetime.combine(day, hours[0]), datetime.combine(day, hours[1])
    length = timedelta(minutes=service.minutes)
    while start + length <= close:
        end = start + length
        # The most vehicles in the shop at once happens when one of them arrives.
        moments = [start] + [s for s, _ in busy if start < s < end]
        peak = max(sum(s <= m < e for s, e in busy) for m in moments)
        if (peak < shop.bays
                and transport.arrive_from <= start.time() <= transport.arrive_to
                and start >= now + timedelta(minutes=shop.min_notice_minutes)):
            openings.append(start)
        start += timedelta(minutes=shop.slot_minutes)
    return openings, "" if openings else "No times are left that day for this service and transportation option."


def soonest_openings(conn, shop, service_id, transport_id, after: date, now, ignore_id=-1,
                     days=2) -> list[list[datetime]]:
    """Openings on the next `days` days that have any, starting at `after`."""
    found = []
    for offset in range(shop.max_days_ahead + 1):
        openings, _ = day_openings(conn, shop, service_id, transport_id,
                                   max(after, now.date()) + timedelta(days=offset), now, ignore_id)
        if openings:
            found.append(openings)
            if len(found) == days:
                break
    return found


# --- book, reschedule, cancel ----------------------------------------------

def _alert(conn, event: str, appt, customer, now: datetime, was: str = "") -> None:
    """Saved in the same transaction as the change, so no booking goes without its alert."""
    start = datetime.fromisoformat(appt["start_at"])
    lines = [
        f"Appointment {event}: {appt['code']}",
        f"When: {when_label(start)}" + (f" (was {was})" if was else ""),
        f"Service: {appt['service_name']}",
        f"Transportation: {appt['transport_name']}",
        f"Customer: {customer['name']}, phone {customer['phone']}, {customer['email']}",
    ]
    if appt["vehicle"]:
        lines.append(f"Vehicle: {appt['vehicle']}")
    if appt["notes"]:
        lines.append(f"Notes: {appt['notes']}")
    twin = conn.execute("SELECT name FROM customers WHERE id != ? AND (phone = ? OR email = ?) LIMIT 1",
                        (customer["id"], customer["phone"], customer["email"])).fetchone()
    if twin:
        lines.append(f"Check: another customer record ({twin['name']}) has the same phone or email.")
    subject = f"{event.capitalize()}: {appt['service_name']}, {start:%a} {start:%b} {start.day} {time_label(start)}"
    conn.execute("INSERT INTO alerts (event, subject, body, created_at) VALUES (?, ?, ?, ?)",
                 (event, subject, "\n".join(lines), stamp(now)))


def _customer(conn, customer_id):
    return conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()


def _parse_start(day: str, clock: str) -> datetime:
    try:
        return datetime.fromisoformat(f"{day.strip()}T{clock.strip()}")
    except ValueError:
        raise BookingError("Use a date like 2027-01-05 and a 24-hour time like 09:30.") from None


def _require_open(conn, shop, service_id, transport_id, start, now, ignore_id=-1):
    openings, reason = day_openings(conn, shop, service_id, transport_id, start.date(), now, ignore_id)
    if start not in openings:
        others = ", ".join(time_label(o) for o in openings)
        raise BookingError(f"{when_label(start)} isn't available. "
                           + (f"Open times that day: {others}." if others else reason))


def _own_appointment(conn, customer_id: int, code: str, now) -> sqlite3.Row:
    appt = conn.execute("SELECT * FROM appointments WHERE code = ? AND customer_id = ?",
                        (code.strip().upper(), customer_id)).fetchone()
    if appt is None:
        raise BookingError("This customer has no appointment with that code.")
    if appt["status"] == "cancelled":
        raise BookingError("That appointment is already cancelled. Book a new one instead.")
    if appt["start_at"] <= stamp(now):
        raise BookingError("That appointment has already started or passed, so it can't be changed here.")
    return appt


def _by_id(conn, appt_id):
    return conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()


def book(conn, shop: Shop, customer_id: int, service_id: str, transport_id: str, day: str, clock: str,
         vehicle: str, notes: str, now: datetime) -> sqlite3.Row:
    start = _parse_start(day, clock)
    with db.write(conn):
        if conn.execute("SELECT 1 FROM appointments WHERE customer_id = ? AND start_at = ? AND service_id = ? "
                        "AND status = 'booked'", (customer_id, stamp(start), service_id)).fetchone():
            raise BookingError("This customer already has this service booked at that time.")
        _require_open(conn, shop, service_id, transport_id, start, now)
        service, transport = shop.services[service_id], shop.transportation[transport_id]
        code = "AC-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        cur = conn.execute(
            "INSERT INTO appointments (code, customer_id, service_id, service_name, transport_id, transport_name, "
            "start_at, end_at, vehicle, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (code, customer_id, service.id, service.name, transport.id, transport.name, stamp(start),
             stamp(start + timedelta(minutes=service.minutes)), " ".join(vehicle.split())[:100],
             " ".join(notes.split())[:500], stamp(now)))
        appt = _by_id(conn, cur.lastrowid)
        _alert(conn, "booked", appt, _customer(conn, customer_id), now)
    return appt


def reschedule(conn, shop: Shop, customer_id: int, code: str, day: str, clock: str, transport_id: str,
               now: datetime) -> sqlite3.Row:
    start = _parse_start(day, clock)
    with db.write(conn):
        old = _own_appointment(conn, customer_id, code, now)
        service = _choice(shop.services, old["service_id"], "service")
        transport_id = transport_id or old["transport_id"]
        if (stamp(start), transport_id) == (old["start_at"], old["transport_id"]):
            raise BookingError("The appointment is already at that time.")
        _require_open(conn, shop, service.id, transport_id, start, now, ignore_id=old["id"])
        conn.execute("UPDATE appointments SET start_at = ?, end_at = ?, transport_id = ?, transport_name = ? "
                     "WHERE id = ?",
                     (stamp(start), stamp(start + timedelta(minutes=service.minutes)), transport_id,
                      shop.transportation[transport_id].name, old["id"]))
        appt = _by_id(conn, old["id"])
        _alert(conn, "rescheduled", appt, _customer(conn, customer_id), now,
               was=when_label(datetime.fromisoformat(old["start_at"])))
    return appt


def cancel(conn, customer_id: int, code: str, now: datetime) -> sqlite3.Row:
    with db.write(conn):
        old = _own_appointment(conn, customer_id, code, now)
        conn.execute("UPDATE appointments SET status = 'cancelled' WHERE id = ?", (old["id"],))
        appt = _by_id(conn, old["id"])
        _alert(conn, "cancelled", appt, _customer(conn, customer_id), now)
    return appt
