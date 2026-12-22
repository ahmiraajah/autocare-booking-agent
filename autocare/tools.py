"""The actions the agent can take. Each one calls the rules in booking.py."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from . import alerts, booking
from .booking import BookingError
from .config import Shop

MAX_FAILED_LOOKUPS = 5


@dataclass
class Session:
    """What the tools know about this chat. customer_id is set only by code, after
    the customer is found or registered, so the model can't act for someone else."""
    conn: sqlite3.Connection
    shop: Shop
    now: Callable[[], datetime] = datetime.now
    notify: Callable[[], None] = alerts.notify
    customer_id: int | None = None
    failed_lookups: int = 0


def definitions(shop: Shop) -> list[dict]:
    text = lambda d: {"type": "string", "description": d}
    pick = lambda options, d: {"type": "string", "enum": options, "description": d}
    service = pick(list(shop.services), "Service id.")
    transport = pick(list(shop.transportation), "Transportation option id.")
    day = text("Date as YYYY-MM-DD.")
    clock = text("Start time in 24-hour HH:MM, one that get_available_times returned.")
    code = text("Appointment code, like AC-7KM2QX.")

    def tool(name, description, /, **props):
        return {"name": name, "description": description, "strict": True,
                "input_schema": {"type": "object", "properties": props, "required": list(props),
                                 "additionalProperties": False}}

    return [
        tool("find_customer",
             "Find a returning customer by phone and email (both must match their record) and list their upcoming "
             "appointments. Needed before booking, rescheduling or cancelling for a returning customer.",
             phone=text("Phone number."), email=text("Email address.")),
        tool("register_customer",
             "Save a new customer's contact details. Needed before booking for a new customer.",
             name=text("Full name."), phone=text("Phone number."), email=text("Email address.")),
        tool("get_available_times",
             "Get open appointment times. Give a date to see that day, or an empty date for the soonest openings. "
             "If the day has no openings, the result says why and gives the next days that do.",
             service_id=service, transport_id=transport,
             date=text("Date as YYYY-MM-DD, or an empty string for the soonest openings."),
             moving_code=text("When rescheduling, the code of the appointment being moved. Otherwise an empty string.")),
        tool("book_appointment",
             "Book a time the customer chose and alert the team. Returns the appointment code.",
             service_id=service, transport_id=transport, date=day, time=clock,
             vehicle=text("Year, make and model if the customer mentioned it, otherwise an empty string."),
             notes=text("Symptoms or requests the customer mentioned that the mechanic should know, "
                        "otherwise an empty string.")),
        tool("reschedule_appointment",
             "Move one of this customer's appointments to a new time and alert the team.",
             code=code, date=day, time=clock,
             transport_id=pick(["keep_current", *shop.transportation], "Transportation option for the new time.")),
        tool("cancel_appointment",
             "Cancel one of this customer's appointments and alert the team. It can't be undone, so call it only "
             "after the customer has confirmed which appointment to cancel.",
             code=code),
    ]


def _appointment(a) -> dict:
    return {"code": a["code"], "service": a["service_name"], "service_id": a["service_id"],
            "transportation": a["transport_name"], "transport_id": a["transport_id"],
            "when": booking.when_label(datetime.fromisoformat(a["start_at"])), "status": a["status"]}


def _day(openings: list[datetime]) -> dict:
    return {"date": openings[0].date().isoformat(), "day": booking.day_label(openings[0].date()),
            "times": [{"time": f"{o:%H:%M}", "label": booking.time_label(o)} for o in openings]}


def _need_customer(s: Session) -> int:
    if s.customer_id is None:
        raise BookingError("The customer isn't identified yet. Use find_customer or register_customer first.")
    return s.customer_id


def find_customer(s: Session, phone, email):
    if s.failed_lookups >= MAX_FAILED_LOOKUPS:
        raise BookingError(f"Too many failed lookups in this chat. Ask the customer to call {s.shop.phone}.")
    customer = booking.find_customer(s.conn, phone, email)
    if customer is None:
        s.failed_lookups += 1
        return {"found": False, "message": "No customer has this phone and email together. Ask them to check both, "
                                           "or register them as a new customer."}
    s.customer_id = customer["id"]
    return {"found": True, "name": customer["name"],
            "upcoming_appointments": [_appointment(a) for a in booking.upcoming(s.conn, customer["id"], s.now())]}


def register_customer(s: Session, name, phone, email):
    customer = booking.register_customer(s.conn, name, phone, email, s.now())
    s.customer_id = customer["id"]
    return {"registered": True, "name": customer["name"]}


def get_available_times(s: Session, service_id, transport_id, date, moving_code):
    now, ignore = s.now(), -1
    if moving_code:
        ignore = booking._own_appointment(s.conn, _need_customer(s), moving_code, now)["id"]
    args = (s.conn, s.shop, service_id, transport_id)
    result = {"today": booking.day_label(now.date())}
    after = now.date()
    if date:
        try:
            after = datetime.fromisoformat(date).date()
        except ValueError:
            raise BookingError("Use a date like 2027-01-05.") from None
        openings, reason = booking.day_openings(*args, after, now, ignore)
        if openings:
            return result | {"requested_day": _day(openings)}
        result["requested_day"] = {"date": date, "day": booking.day_label(after), "times": [], "reason": reason}
    return result | {"soonest_openings": [_day(d) for d in booking.soonest_openings(*args, after, now, ignore)]}


def book_appointment(s: Session, service_id, transport_id, date, time, vehicle, notes):
    appt = booking.book(s.conn, s.shop, _need_customer(s), service_id, transport_id, date, time, vehicle, notes, s.now())
    s.notify()
    return {"booked": True, "team_alerted": True, "appointment": _appointment(appt)}


def reschedule_appointment(s: Session, code, date, time, transport_id):
    transport_id = "" if transport_id == "keep_current" else transport_id
    appt = booking.reschedule(s.conn, s.shop, _need_customer(s), code, date, time, transport_id, s.now())
    s.notify()
    return {"rescheduled": True, "team_alerted": True, "appointment": _appointment(appt)}


def cancel_appointment(s: Session, code):
    appt = booking.cancel(s.conn, _need_customer(s), code, s.now())
    s.notify()
    return {"cancelled": True, "team_alerted": True, "appointment": _appointment(appt)}


TOOLS = {f.__name__: f for f in (find_customer, register_customer, get_available_times, book_appointment,
                                 reschedule_appointment, cancel_appointment)}


def run_tool(s: Session, name: str, args: dict) -> tuple[dict, bool]:
    """Run one tool. Returns (result, is_error). Rule violations go back to the model as errors."""
    if name not in TOOLS:
        return {"error": f"Unknown tool {name}"}, True
    try:
        return TOOLS[name](s, **args), False
    except BookingError as e:
        return {"error": str(e)}, True


def to_text(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False)
