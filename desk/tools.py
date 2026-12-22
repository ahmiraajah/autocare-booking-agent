"""The actions an agent can take. Which ones it gets depends on its settings."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from . import booking, engagement
from .agents import Config
from .booking import BookingError

MAX_FAILED_LOOKUPS = 5


@dataclass
class Session:
    """What the tools know. customer_id is set only by code, after the customer is
    found or registered, so the model can't act for someone else."""
    conn: sqlite3.Connection
    cfg: Config
    agent_id: int
    conversation_id: int
    now: datetime
    customer_id: int | None = None
    failed_lookups: int = 0
    status: str = "ai"


def definitions(cfg: Config) -> list[dict]:
    text = lambda d: {"type": "string", "description": d}
    pick = lambda options, d: {"type": "string", "enum": options, "description": d}

    def tool(name, description, /, **props):
        return {"name": name, "description": description, "strict": True,
                "input_schema": {"type": "object", "properties": props, "required": list(props),
                                 "additionalProperties": False}}

    found = []
    if cfg.booking:
        service = pick([s.id for s in cfg.services], "Service id.")
        rides = [t.id for t in cfg.transportation]
        ride = {"transport_id": pick(rides, "Transportation option id.")} if rides else {}
        new_ride = {"transport_id": pick(["keep_current", *rides], "Transportation option for the new time.")} if rides else {}
        day = text("Date as YYYY-MM-DD.")
        clock = text("Start time in 24-hour HH:MM, one that get_available_times returned.")
        code = text("Appointment code, like AP-7KM2QX.")
        found += [
            tool("find_customer",
                 "Find a returning customer by phone and email (both must match their record). Lists their upcoming "
                 "appointments and notes from earlier conversations. Needed before booking, rescheduling or cancelling "
                 "for a returning customer.", phone=text("Phone number."), email=text("Email address.")),
            tool("register_customer", "Save a new customer's contact details. Needed before booking for a new customer.",
                 name=text("Full name."), phone=text("Phone number."), email=text("Email address.")),
            tool("get_available_times",
                 "Get open appointment times. Give a date to see that day, or an empty date for the soonest openings. If "
                 "the day has no openings, the result says why and gives the next days that do.",
                 service_id=service, **ride, date=text("Date as YYYY-MM-DD, or an empty string for the soonest openings."),
                 moving_code=text("When rescheduling, the code of the appointment being moved. Otherwise an empty string.")),
            tool("book_appointment", "Book a time the customer chose and alert the team. Returns the appointment code.",
                 service_id=service, **ride, date=day, time=clock,
                 details=text("Anything the customer mentioned that the team should know, such as the vehicle's year, make "
                              "and model or the symptoms. Otherwise an empty string.")),
            tool("reschedule_appointment", "Move one of this customer's appointments to a new time and alert the team.",
                 code=code, date=day, time=clock, **new_ride),
            tool("cancel_appointment",
                 "Cancel one of this customer's appointments and alert the team. It can't be undone, so call it only after "
                 "the customer has confirmed which appointment to cancel.", code=code),
        ]
    if cfg.person:
        found.append(tool(
            "request_person",
            "Alert the team that this customer needs a person, who can then join this conversation. Use it when the "
            "customer asks for a person, is upset, has an emergency, or needs something you can't do.",
            reason=text("One or two sentences for the team: what the customer needs and what was already tried."),
            contact=text("The customer's name, phone or email if they gave it, otherwise an empty string.")))
    return found


def _appointment(a) -> dict:
    out = {"code": a["code"], "service": a["service_name"], "service_id": a["service_id"],
           "when": booking.when_label(datetime.fromisoformat(a["start_at"])), "status": a["status"]}
    return out | ({"transportation": a["transport_name"], "transport_id": a["transport_id"]} if a["transport_id"] else {})


def day_out(openings: list[datetime]) -> dict:
    return {"date": openings[0].date().isoformat(), "day": booking.day_label(openings[0].date()),
            "times": [{"time": f"{o:%H:%M}", "label": booking.time_label(o)} for o in openings]}


def _need_customer(s: Session) -> int:
    if s.customer_id is None:
        raise BookingError("The customer isn't identified yet. Use find_customer or register_customer first.")
    return s.customer_id


def find_customer(s: Session, phone, email):
    if s.failed_lookups >= MAX_FAILED_LOOKUPS:
        raise BookingError("Too many failed lookups in this conversation. The team needs to help this customer.")
    customer = booking.find_customer(s.conn, phone, email)
    if customer is None:
        s.failed_lookups += 1
        return {"found": False, "message": "No customer has this phone and email together. Ask them to check both, "
                                           "or register them as a new customer."}
    s.customer_id = customer["id"]
    notes = s.conn.execute("SELECT started_at, summary FROM conversations WHERE customer_id = ? AND agent_id = ? AND id != ? "
                           "AND summary IS NOT NULL ORDER BY id DESC LIMIT 3",
                           (customer["id"], s.agent_id, s.conversation_id)).fetchall()
    return {"found": True, "name": customer["name"],
            "upcoming_appointments": [_appointment(a) for a in booking.upcoming(s.conn, s.agent_id, customer["id"], s.now)],
            "earlier_conversations": [{"date": n["started_at"][:10], "note": json.loads(n["summary"])["summary"]} for n in notes]}


def register_customer(s: Session, name, phone, email):
    customer = booking.register_customer(s.conn, name, phone, email)
    s.customer_id = customer["id"]
    return {"registered": True, "name": customer["name"]}


def get_available_times(s: Session, service_id, date, moving_code, transport_id=""):
    ignore, minutes = -1, booking._service(s.cfg, service_id).minutes
    if moving_code:
        moving = booking.own_appointment(s.conn, s.agent_id, _need_customer(s), moving_code, s.now)
        ignore, minutes = moving["id"], booking.length_of(moving)
    args = (s.conn, s.cfg, s.agent_id, minutes, transport_id)
    result = {"today": booking.day_label(s.now.date())}
    after = s.now.date()
    if date:
        try:
            after = datetime.fromisoformat(date).date()
        except ValueError:
            raise BookingError("Use a date like 2027-01-05.") from None
        openings, reason = booking.day_openings(*args, after, s.now, ignore)
        if openings:
            return result | {"requested_day": day_out(openings)}
        result["requested_day"] = {"date": date, "day": booking.day_label(after), "times": [], "reason": reason}
    return result | {"soonest_openings": [day_out(d) for d in booking.soonest_openings(*args, after, s.now, ignore)]}


def book_appointment(s: Session, service_id, date, time, details, transport_id=""):
    appt = booking.book(s.conn, s.cfg, s.agent_id, _need_customer(s), service_id, transport_id, date, time, details,
                        s.now, s.conversation_id)
    return {"booked": True, "team_alerted": True, "appointment": _appointment(appt)} | _emailed(s)


def reschedule_appointment(s: Session, code, date, time, transport_id=""):
    appt = booking.reschedule(s.conn, s.cfg, s.agent_id, _need_customer(s), code, date, time,
                              "" if transport_id == "keep_current" else transport_id, s.now, s.conversation_id)
    return {"rescheduled": True, "team_alerted": True, "appointment": _appointment(appt)} | _emailed(s)


def cancel_appointment(s: Session, code):
    appt = booking.cancel(s.conn, s.cfg, s.agent_id, _need_customer(s), code, s.now, s.conversation_id)
    return {"cancelled": True, "team_alerted": True, "appointment": _appointment(appt)} | _emailed(s)


def _emailed(s: Session) -> dict:
    return {"confirmation_email": "on its way to the customer"} if s.cfg.confirm_customer else {}


def request_person(s: Session, reason, contact=""):
    """Mark the conversation as waiting and alert the team, once per wait."""
    if s.status == "ai":
        s.conn.execute("UPDATE conversations SET status = 'waiting', person_reason = ? WHERE id = ? AND status = 'ai'",
                       (reason[:1000], s.conversation_id))
        s.status = "waiting"
        who = s.conn.execute("SELECT name, phone, email FROM customers WHERE id = ?", (s.customer_id,)).fetchone()
        contact = ", ".join(who) if who else contact or "not given yet"
        engagement.raise_alert(s.conn, s.agent_id, "person", f"Needs a person: {s.cfg.business}",
                               f"A customer is waiting for a person.\n\nWhy: {reason}\nContact: {contact}\n\n"
                               f"Open conversation {s.conversation_id} in the platform to reply.", s.conversation_id)
    return {"team_alerted": True, "note": "A team member can join this conversation. Nobody has joined yet."}


TOOLS = {f.__name__: f for f in (find_customer, register_customer, get_available_times, book_appointment,
                                 reschedule_appointment, cancel_appointment, request_person)}


def run_tool(s: Session, name: str, args: dict) -> tuple[dict, bool]:
    """Run one tool. Returns (result, is_error). Rule violations go back to the model as errors."""
    allowed = s.cfg.person if name == "request_person" else s.cfg.booking
    if name not in TOOLS or not allowed:
        return {"error": f"'{name}' isn't available any more."}, True
    try:
        return TOOLS[name](s, **args), False
    except BookingError as e:
        return {"error": str(e)}, True
