"""Settings: shop.json describes the business, .env holds secrets and options."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# An empty key would override the `ant auth login` sign-in, so drop it.
if not os.environ.get("ANTHROPIC_API_KEY", "x").strip():
    del os.environ["ANTHROPIC_API_KEY"]

MODEL = os.getenv("AUTOCARE_MODEL", "claude-opus-5-6")
EFFORT = os.getenv("AUTOCARE_EFFORT", "medium")
MAX_TOKENS = 16000
DATA_DIR = Path(os.getenv("AUTOCARE_DATA_DIR", ROOT / "data"))

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    minutes: int


@dataclass(frozen=True)
class Transport:
    id: str
    name: str
    details: str
    arrive_from: time
    arrive_to: time
    days: tuple[str, ...] = tuple(WEEKDAYS)
    max_service_minutes: int | None = None
    max_per_day: int | None = None


@dataclass(frozen=True)
class Shop:
    name: str
    agent_name: str
    phone: str
    bays: int                 # how many vehicles can be worked on at once
    slot_minutes: int         # appointments start every N minutes
    min_notice_minutes: int
    max_days_ahead: int
    hours: dict[str, tuple[time, time] | None]
    closed_dates: frozenset[date]
    services: dict[str, Service]
    transportation: dict[str, Transport]

    @property
    def greeting(self) -> str:
        return (f"Hi, welcome to {self.name}! I'm {self.agent_name}, the AI service assistant. "
                "I can book, reschedule or cancel an appointment. "
                "Which service do you need for your vehicle today?")


def load_shop(path: Path = ROOT / "shop.json") -> Shop:
    raw = json.loads(path.read_text(encoding="utf-8"))
    hours = {}
    for day in WEEKDAYS:
        value = raw["hours"].get(day)
        hours[day] = (time.fromisoformat(value[0]), time.fromisoformat(value[1])) if value else None
    transports = {}
    for t in raw["transportation"]:
        t = dict(t, arrive_from=time.fromisoformat(t["arrive_from"]), arrive_to=time.fromisoformat(t["arrive_to"]))
        if "days" in t:
            t["days"] = tuple(t["days"])
        transports[t["id"]] = Transport(**t)
    simple = {k: raw[k] for k in ("name", "agent_name", "phone", "bays", "slot_minutes",
                                  "min_notice_minutes", "max_days_ahead")}
    return Shop(
        **simple,
        hours=hours,
        closed_dates=frozenset(date.fromisoformat(d) for d in raw.get("closed_dates", [])),
        services={s["id"]: Service(**s) for s in raw["services"]},
        transportation=transports,
    )
