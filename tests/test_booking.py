"""Offline tests: the rules, the agent loop with a scripted Claude, alerts and the web API."""

import threading
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from autocare import alerts, api, booking, config, db, guardrails, tools, traces
from autocare.agent import BookingAgent
from autocare.booking import BookingError

NOW = datetime(2027, 1, 4, 9, 10)  # a Monday
TUE = date(2027, 1, 5)
SHOP = config.load_shop()


@pytest.fixture
def path(tmp_path):
    return tmp_path / "test.db"


@pytest.fixture
def conn(path):
    return db.connect(path)


def customer(conn, n=1):
    return booking.register_customer(conn, f"Customer {n}", f"555010{n:04d}", f"c{n}@example.com", NOW)["id"]


def book(conn, n=1, service="oil_change", transport="drop_off", day="2027-01-05", clock="09:00"):
    return booking.book(conn, SHOP, customer(conn, n), service, transport, day, clock, "", "", NOW)


def openings(conn, service="oil_change", transport="drop_off", day=TUE, **kw):
    return booking.day_openings(conn, SHOP, service, transport, day, NOW, **kw)


def hhmm(times):
    return [f"{t:%H:%M}" for t in times]


# --- rules -----------------------------------------------------------------

def test_openings_follow_hours_and_transport_window(conn):
    assert hhmm(openings(conn)[0])[0] == "08:00" and hhmm(openings(conn)[0])[-1] == "16:30"
    assert hhmm(openings(conn, transport="shuttle")[0])[-1] == "10:30"
    assert hhmm(openings(conn, service="major_service")[0])[-1] == "13:00"  # must finish by closing


@pytest.mark.parametrize("day,transport,words", [
    (date(2027, 1, 10), "drop_off", "closed"),         # Sunday
    (date(2027, 1, 1), "drop_off", "past"),
    (date(2027, 1, 9), "shuttle", "doesn't run"),      # Saturday
    (date(2027, 6, 1), "drop_off", "days ahead"),
])
def test_days_without_openings_say_why(conn, day, transport, words):
    times, reason = openings(conn, transport=transport, day=day)
    assert times == [] and words in reason


def test_holiday_is_closed(conn):
    now = datetime(2026, 12, 24, 9, 0)
    assert booking.day_openings(conn, SHOP, "oil_change", "drop_off", date(2026, 12, 25), now)[1] == "The shop is closed that day."


def test_minimum_notice_today(conn):
    assert hhmm(openings(conn, day=NOW.date())[0])[0] == "10:30"


def test_waiting_not_offered_for_long_services(conn):
    with pytest.raises(BookingError, match="limit is 120"):
        openings(conn, service="major_service", transport="wait")


def test_bays_fill_up_and_overlap_counts(conn):
    for n in range(3):
        book(conn, n, service="brakes", clock="09:00")  # 9 to 11 in all three bays
    free = hhmm(openings(conn)[0])
    assert "08:30" in free and "11:00" in free and not {"09:00", "10:30"} & set(free)
    assert "08:30" not in hhmm(openings(conn, service="tire_rotation")[0])  # would run into 9:00
    with pytest.raises(BookingError, match="isn't available"):
        book(conn, 9, clock="10:00")


def test_loaner_daily_limit(conn):
    book(conn, 1, transport="loaner"), book(conn, 2, transport="loaner", clock="10:00")
    assert "fully booked" in openings(conn, transport="loaner")[1]


def test_book_reschedule_cancel_each_save_an_alert(conn):
    a = book(conn)
    cid = a["customer_id"]
    b = booking.reschedule(conn, SHOP, cid, a["code"], "2027-01-06", "14:00", "", NOW)
    assert (b["start_at"], b["end_at"], b["code"]) == ("2027-01-06T14:00", "2027-01-06T14:30", a["code"])
    booking.cancel(conn, cid, a["code"], NOW)
    assert booking.upcoming(conn, cid, NOW) == []
    rows = conn.execute("SELECT event, body FROM alerts ORDER BY id").fetchall()
    assert [r["event"] for r in rows] == ["booked", "rescheduled", "cancelled"]
    assert "was Tuesday, January 5, 2027 at 9:00 AM" in rows[1]["body"]
    with pytest.raises(BookingError, match="already cancelled"):
        booking.cancel(conn, cid, a["code"], NOW)


def test_failed_booking_saves_nothing(conn):
    with pytest.raises(BookingError):
        book(conn, clock="03:00")
    with pytest.raises(BookingError):
        book(conn, clock="09:07")
    book(conn)
    with pytest.raises(BookingError, match="already has"):
        book(conn)
    assert conn.execute("SELECT count(*) FROM alerts").fetchone()[0] == 1


def test_moving_does_not_block_itself(conn):
    a = book(conn, 1, service="brakes")
    book(conn, 2, service="brakes"), book(conn, 3, service="brakes")
    moved = booking.reschedule(conn, SHOP, a["customer_id"], a["code"], "2027-01-05", "09:30", "", NOW)
    assert moved["start_at"].endswith("09:30")


def test_cannot_touch_another_customers_appointment(conn):
    a = book(conn, 1)
    with pytest.raises(BookingError, match="no appointment"):
        booking.cancel(conn, customer(conn, 2), a["code"], NOW)


def test_last_slot_goes_to_one_customer(path, conn):
    book(conn, 1), book(conn, 2)
    ids, results = [customer(conn, n) for n in range(10, 16)], []

    def attempt(cid):
        c = db.connect(path)
        try:
            booking.book(c, SHOP, cid, "oil_change", "drop_off", "2027-01-05", "09:00", "", "", NOW)
            results.append("ok")
        except BookingError:
            results.append("full")

    threads = [threading.Thread(target=attempt, args=(i,)) for i in ids]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(results) == ["full"] * 5 + ["ok"]


def test_customer_lookup_needs_both_details(conn):
    booking.register_customer(conn, "Ana Ruiz", "+1 (555) 010-1234", "Ana@Example.com", NOW)
    assert booking.find_customer(conn, "555-010-1234", "ana@example.com")["name"] == "Ana Ruiz"
    assert booking.find_customer(conn, "555-010-1234", "other@example.com") is None
    for phone, email in [("123", "a@example.com"), ("5550101234", "nope")]:
        with pytest.raises(BookingError):
            booking.register_customer(conn, "Bo Li", phone, email, NOW)


# --- agent with a scripted Claude ------------------------------------------

def say(text):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=text)])


def use(name, /, **args):
    return NS(stop_reason="tool_use", content=[NS(type="tool_use", id=f"id_{name}", name=name, input=args)])


class FakeClaude:
    def __init__(self, *script):
        self.script, self.requests = list(script), []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **kw):
        self.requests.append(kw | {"messages": list(kw["messages"])})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def make_agent(conn, *script):
    pings = []
    agent = BookingAgent(conn, SHOP, FakeClaude(*script), now=lambda: NOW, notify=lambda: pings.append(1))
    agent.pings = pings
    return agent


REGISTER = use("register_customer", name="Ana Ruiz", phone="5550101234", email="ana@example.com")
TIMES = use("get_available_times", service_id="oil_change", transport_id="shuttle", date="", moving_code="")
BOOK = use("book_appointment", service_id="oil_change", transport_id="shuttle", date="2027-01-05", time="09:00",
           vehicle="2019 Honda Civic", notes="")
OFFLINE = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))


def test_full_new_customer_chat(conn):
    agent = make_agent(conn, say("How would you like to get around?"), say("Have you been here before?"),
                       REGISTER, TIMES, say("The soonest is today at 10:30 AM."), BOOK, say("You're booked!"))
    for text in ["oil change", "shuttle"]:
        agent.respond(text)
    turn = agent.respond("New. Ana Ruiz, 555-010-1234, ana@example.com, soonest please")
    assert turn.tool_calls[1].result["soonest_openings"][0]["times"][0]["time"] == "10:30"
    turn = agent.respond("Tomorrow at 9")
    assert turn.reply == "You're booked!" and turn.tool_calls[0].result["team_alerted"]
    assert len(agent.pings) == 1
    assert "2019 Honda Civic" in conn.execute("SELECT body FROM alerts").fetchone()["body"]
    # The history only ever grows, and the instructions never change.
    reqs = agent.client.requests
    assert all(b["messages"][:len(a["messages"])] == a["messages"] and a["system"] == b["system"]
               for a, b in zip(reqs, reqs[1:]))


def test_booking_needs_an_identified_customer(conn):
    agent = make_agent(conn, BOOK, say("May I have your details?"))
    assert agent.respond("book it").tool_calls[0].is_error
    assert conn.execute("SELECT count(*) FROM appointments").fetchone()[0] == 0


def test_returning_customer_reschedules_then_cancels(conn):
    a = book(conn)
    agent = make_agent(
        conn, use("find_customer", phone="5550100001", email="c1@example.com"), say("Move it to when?"),
        use("get_available_times", service_id="oil_change", transport_id="drop_off", date="2027-01-10", moving_code=a["code"]),
        say("We're closed on Sunday. Monday?"),
        use("reschedule_appointment", code=a["code"], date="2027-01-11", time="08:00", transport_id="keep_current"),
        say("Your appointment is rescheduled."),
        use("cancel_appointment", code=a["code"]), say("Your appointment has been cancelled."))
    found = agent.respond("I need to move my appointment").tool_calls[0].result
    assert found["upcoming_appointments"][0]["code"] == a["code"]
    times = agent.respond("Jan 10").tool_calls[0].result
    assert "closed" in times["requested_day"]["reason"] and times["soonest_openings"][0]["date"] == "2027-01-11"
    assert agent.respond("Monday at 8").reply == "Your appointment is rescheduled."
    assert agent.respond("Actually cancel it. Yes.").reply == "Your appointment has been cancelled."
    assert len(agent.pings) == 2


def test_false_booking_claim_is_never_shown(conn):
    agent = make_agent(conn, say("You're booked for 9 AM."), say("Which time would you like?"),
                       say("You're booked for 9 AM."), say("You're all booked!"))
    assert agent.respond("9 please").reply == "Which time would you like?"
    assert agent.respond("9").reply == guardrails.UNCONFIRMED_REPLY


@pytest.mark.parametrize("text,claim", [
    ("Your appointment has been cancelled.", "cancelled"), ("I\u2019ve booked it.", "booked"),
    ("Once you're booked, we'll alert the team.", None), ("Is it confirmed?", None),
    ("That time is fully booked.", None), ("I can book that for you.", None),
])
def test_claim_detection(text, claim):
    assert guardrails.false_claim(text, set()) == claim


def test_connection_lost_after_booking_still_confirms(conn):
    agent = make_agent(conn, REGISTER, BOOK, OFFLINE, say("Anything else?"))
    reply = agent.respond("book it").reply
    assert "is booked" in reply and "January 5" in reply
    assert agent.respond("thanks").reply == "Anything else?"


def test_connection_lost_before_anything_can_be_retried(conn):
    agent = make_agent(conn, OFFLINE, say("Hello"))
    with pytest.raises(anthropic.APIConnectionError):
        agent.respond("hi")
    assert agent.history == [] and agent.respond("hi").reply == "Hello"


def test_card_numbers_never_reach_claude(conn):
    agent = make_agent(conn, say("OK"))
    assert guardrails.CARD_NOTICE in agent.respond("my card is 4111 1111 1111 1111").reply
    assert "4111" not in str(agent.history)


def test_lookup_guessing_is_limited(conn):
    s = tools.Session(conn, SHOP, lambda: NOW, lambda: None)
    for _ in range(tools.MAX_FAILED_LOOKUPS):
        tools.run_tool(s, "find_customer", {"phone": "5550109999", "email": "x@example.com"})
    assert tools.run_tool(s, "find_customer", {"phone": "5550109999", "email": "x@example.com"})[1]


# --- alerts and web --------------------------------------------------------

def test_alert_email_retries_then_sends_once(path, conn):
    book(conn)

    def broken(subject, body):
        raise OSError("mail server down")

    sent = []
    assert alerts.deliver_pending(path, broken) == 0
    assert conn.execute("SELECT last_error FROM alerts").fetchone()[0] == "mail server down"
    assert alerts.deliver_pending(path, lambda s, b: sent.append((s, b))) == 1
    assert alerts.deliver_pending(path, lambda s, b: sent.append((s, b))) == 0
    assert len(sent) == 1 and "Oil and filter change" in sent[0][0] and "555010" in sent[0][1]


def test_web_chat_and_team_page(path, conn, monkeypatch):
    monkeypatch.delenv("TEAM_PASSWORD", raising=False)
    app = api.create_app(lambda: make_agent(db.connect(path), REGISTER, BOOK, say("You're booked!")), path,
                         now=lambda: NOW)
    local = TestClient(app, client=("127.0.0.1", 5000))
    assert "Which service" in local.get("/api/shop").json()["greeting"]
    out = local.post("/api/chat", json={"message": "book"}).json()
    assert out["actions"] == ["register_customer", "book_appointment"]
    assert local.get("/api/team").json()["appointments"][0]["name"] == "Ana Ruiz"
    away = TestClient(app, client=("10.0.0.9", 5000))
    assert away.get("/api/team").status_code == 403
    monkeypatch.setenv("TEAM_PASSWORD", "s3cret")
    assert away.get("/api/team").status_code == 401
    assert away.get("/api/team", auth=("team", "s3cret")).status_code == 200


# --- saved conversations ---------------------------------------------------

def kinds(chat):
    return [(e["turn"], e["kind"], e["name"]) for e in chat["events"]]


def test_conversation_and_trace_are_saved(conn):
    agent = make_agent(conn, say("How will you get here?"), REGISTER, BOOK, say("You're booked!"))
    agent.respond("oil change")
    agent.respond("shuttle, I'm Ana, tomorrow at 9")
    chat = traces.get_conversation(conn, 1)
    assert kinds(chat) == [
        (1, "customer_message", ""), (1, "claude_call", ""), (1, "agent_reply", ""),
        (2, "customer_message", ""), (2, "claude_call", ""), (2, "tool_call", "register_customer"),
        (2, "claude_call", ""), (2, "tool_call", "book_appointment"), (2, "claude_call", ""), (2, "agent_reply", "")]
    assert chat["customer"] == "Ana Ruiz" and chat["outcomes"] == ["booked"] and chat["messages"] == 2
    code = chat["events"][7]["data"]["result"]["appointment"]["code"]
    for words in (code.lower(), "SHUTTLE", "ana@example"):
        assert len(traces.list_conversations(conn, words)) == 1
    assert traces.list_conversations(conn, "%") == []
    week = traces.stats(conn, NOW - timedelta(days=7))
    assert week["conversations"] == 1 and week["booked"] == 1 and week["typical_reply_ms"] is not None


def test_trace_shows_errors_and_checks_but_no_card(conn):
    agent = make_agent(conn, say("You're booked."), say("Which time?"), OFFLINE)
    agent.respond("card 4111 1111 1111 1111, 9 am")
    with pytest.raises(anthropic.APIConnectionError):
        agent.respond("hello?")
    chat = traces.get_conversation(conn, 1)
    assert "4111" not in str(chat) and chat["checks"] == 2 and chat["errors"] == 1
    assert chat["events"][-1]["name"] == "APIConnectionError"


def test_cost_estimate(conn):
    usage = NS(input_tokens=1000, output_tokens=1000, cache_read_input_tokens=1000, cache_creation_input_tokens=None)
    agent = make_agent(conn, NS(**vars(say("Hi")), model="claude-opus-5-6", usage=usage),
                       NS(**vars(say("Hi")), model="something-else", usage=usage))
    agent.respond("hi")
    assert traces.get_conversation(conn, 1)["cost"] == pytest.approx(0.0242)
    agent.respond("hi")
    assert traces.get_conversation(conn, 1)["cost"] is None


def test_old_chats_are_deleted_and_appointments_kept(conn):
    make_agent(conn, REGISTER, BOOK, say("You're booked!")).respond("book")
    conn.execute("UPDATE conversations SET last_at = '2026-01-01T09:00:00'")
    make_agent(conn, say("Hi")).respond("hi")
    assert [c["first_message"] for c in traces.list_conversations(conn)] == ["hi"]
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 3
    assert conn.execute("SELECT count(*) FROM appointments").fetchone()[0] == 1


def test_a_trace_problem_never_breaks_the_chat(conn):
    agent = make_agent(conn, say("Hello"), say("Still here"))
    agent.respond("hi")
    conn.execute("DROP TABLE events")
    assert agent.respond("hi").reply == "Still here"


def test_conversation_pages_are_team_only(path, conn):
    make_agent(conn, say("Hello")).respond("hi")
    app = api.create_app(db_path=path)
    local, away = (TestClient(app, client=(ip, 5000)) for ip in ("127.0.0.1", "10.0.0.9"))
    assert local.get("/api/team/conversations").json()[0]["first_message"] == "hi"
    assert len(local.get("/api/team/conversations/1").json()["events"]) == 3
    assert local.get("/api/team/conversations/99").status_code == 404
    for url in ("/team", "/api/team", "/api/team/conversations", "/api/team/conversations/1"):
        assert away.get(url).status_code == 403
