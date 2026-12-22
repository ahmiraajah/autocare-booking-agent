"""What an agent is: its settings, how they're checked, and the starting templates."""

from __future__ import annotations

import json
import re
import secrets
from datetime import date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo, available_timezones

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import db

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MODELS = {"claude-opus-5-6": "Claude Opus 5.6 (best quality)", "claude-sonnet-5-6": "Claude Sonnet 5.6 (half the price)"}


def _clock(value: str) -> str:
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Times must look like 09:30.")
    return value


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Service(Part):
    id: str = Field("", max_length=60)
    name: str = Field(min_length=1, max_length=80)
    minutes: int = Field(ge=5, le=720)


class Transport(Part):
    id: str = Field("", max_length=60)
    name: str = Field(min_length=1, max_length=80)
    details: str = Field("", max_length=300)
    arrive_from: str = "00:00"
    arrive_to: str = "23:59"
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] = DAYS
    max_service_minutes: int | None = Field(None, ge=5)
    max_per_day: int | None = Field(None, ge=1)

    _check = field_validator("arrive_from", "arrive_to")(_clock)


class Config(Part):
    # Who the agent is
    business: str = Field(min_length=1, max_length=100)
    agent_name: str = Field("Max", min_length=1, max_length=40)
    phone: str = Field("", max_length=40)
    greeting: str = Field(min_length=1, max_length=500)
    instructions: str = Field("", max_length=8000)
    knowledge: str = Field("", max_length=200_000)
    timezone: str = ""                       # empty = the clock of the computer running the platform
    # What it can do
    booking: bool = True
    person: bool = True
    calls: bool = True
    photos: bool = True
    auto_summary: bool = True
    # Emails to the customer
    confirm_customer: bool = False
    remind_customer: bool = False
    # Appointments
    services: list[Service] = Field([], max_length=60)
    transportation: list[Transport] = Field([], max_length=12)
    hours: dict[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"], tuple[str, str] | None] = {}
    closed_dates: list[date] = Field([], max_length=200)
    capacity: int = Field(1, ge=1, le=100)
    slot_minutes: int = Field(30, ge=5, le=240)
    min_notice_minutes: int = Field(60, ge=0, le=20160)
    max_days_ahead: int = Field(60, ge=1, le=365)
    # The AI
    model: str = "claude-opus-5-6"
    effort: Literal["low", "medium", "high"] = "medium"
    daily_messages: int = Field(500, ge=1, le=100_000)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value):
        if value and value not in available_timezones():
            raise ValueError("Unknown time zone. Use a name like America/New_York or Asia/Karachi.")
        return value

    @field_validator("model")
    @classmethod
    def _model(cls, value):
        if value not in MODELS:
            raise ValueError("Pick one of the listed Claude models.")
        return value

    @model_validator(mode="after")
    def _finish(self):
        for day, span in self.hours.items():
            if span and not _clock(span[0]) < _clock(span[1]):
                raise ValueError(f"On {day.capitalize()}, closing time must be after opening time.")
        for t in self.transportation:
            if t.arrive_from > t.arrive_to:
                raise ValueError(f"{t.name}: the last arrival time must be after the first.")
        for items in (self.services, self.transportation):
            taken = set()
            for item in items:  # ids stay the same when a name changes; new items get one
                base = item.id if re.fullmatch(r"[a-z0-9_]+", item.id) else \
                    re.sub(r"[^a-z0-9]+", "_", item.name.lower()).strip("_")[:40] or "item"
                item.id, n = base, 2
                while item.id in taken:
                    item.id, n = f"{base}_{n}", n + 1
                taken.add(item.id)
        if self.booking and not self.services:
            raise ValueError("Add at least one service, or turn off appointment booking.")
        if self.booking and not any(self.hours.values()):
            raise ValueError("Set opening hours for at least one day, or turn off appointment booking.")
        return self

    # Helpers
    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.timezone)).replace(tzinfo=None) if self.timezone else datetime.now()

    def service(self, key):
        return next((s for s in self.services if s.id == key), None)

    def transport(self, key):
        return next((t for t in self.transportation if t.id == key), None)

    def open_hours(self, day: date) -> tuple[time, time] | None:
        span = self.hours.get(DAYS[day.weekday()])
        if not span or day in self.closed_dates:
            return None
        return time.fromisoformat(span[0]), time.fromisoformat(span[1])


_WEEK = {**{d: ("08:00", "17:00") for d in DAYS[:5]}, "sat": ("09:00", "13:00"), "sun": None}

TEMPLATES = {
    "vehicle": {
        "title": "Vehicle service center",
        "about": "Books, moves and cancels service appointments, and offers a shuttle, loaner car or waiting room.",
        "config": dict(
            business="AutoCare Service Center", phone="(555) 010-0199",
            greeting="Hi, welcome to AutoCare Service Center! I'm Max, the AI service assistant. "
                     "Which service do you need for your vehicle today?",
            instructions="If a vehicle sounds unsafe to drive, such as failing brakes, smoke or a fuel smell, tell the "
                         "customer not to drive it and ask for a person.",
            services=[dict(name=n, minutes=m) for n, m in [
                ("Oil and filter change", 30), ("Tire rotation and balance", 60), ("Multi-point inspection", 60),
                ("Battery test and replacement", 30), ("Brake service", 120), ("Air conditioning service", 90),
                ("Diagnostic (warning light or unknown problem)", 120), ("Scheduled major maintenance", 240)]],
            transportation=[
                dict(name="Wait at the shop", details="Lounge with Wi-Fi, for services up to 2 hours",
                     arrive_from="08:00", arrive_to="15:00", max_service_minutes=120),
                dict(name="Drop off the vehicle", details="Leave it with us and come back when it's ready",
                     arrive_from="08:00", arrive_to="16:30"),
                dict(name="Shuttle ride", details="We drive you home or to work within 10 miles, and bring you back by 5:00 PM",
                     arrive_from="08:00", arrive_to="10:30", days=DAYS[:5]),
                dict(name="Loaner car", details="Bring your driver's license", arrive_from="08:00", arrive_to="12:00",
                     max_per_day=2)],
            hours=_WEEK, capacity=3),
    },
    "appointments": {
        "title": "Any appointment business",
        "about": "For a salon, clinic, studio or office. Books, moves and cancels appointments.",
        "config": dict(
            business="My Business", greeting="Hi, welcome! I'm Max, the AI assistant. What would you like to book today?",
            services=[dict(name="Consultation", minutes=30), dict(name="Standard appointment", minutes=60)], hours=_WEEK),
    },
    "support": {
        "title": "Questions and support",
        "about": "Answers questions from the knowledge you give it, and passes the rest to your team. No booking.",
        "config": dict(business="My Business", greeting="Hi! I'm Max, the AI assistant. How can I help you today?",
                       booking=False),
    },
}


def create(conn, name: str, config: Config, by: str = "") -> int:
    slug = f"{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:30] or 'agent'}-{secrets.token_hex(3)}"
    agent_id = conn.execute("INSERT INTO agents (slug, name, config, created_at) VALUES (?, ?, ?, ?)",
                            (slug, name, "{}", db.utc())).lastrowid
    save(conn, agent_id, config, by)
    return agent_id


def save(conn, agent_id: int, config: Config, by: str) -> None:
    """Save the settings and keep a copy, so any version can be restored."""
    text = config.model_dump_json()
    conn.execute("UPDATE agents SET config = ? WHERE id = ?", (text, agent_id))
    conn.execute("INSERT INTO agent_versions (agent_id, config, saved_by, saved_at) VALUES (?, ?, ?, ?)",
                 (agent_id, text, by, db.utc()))


def load(row) -> Config:
    return Config.model_validate(json.loads(row["config"]))


def get(conn, agent_id: int):
    return conn.execute("SELECT * FROM agents WHERE id = ? AND NOT deleted", (agent_id,)).fetchone()
