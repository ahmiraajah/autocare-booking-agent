import base64
import smtplib
import threading
from datetime import date, datetime, timedelta

import anthropic
import httpx2
import pytest

from conftest import answer, message, say, use
from desk import agents, app, assist, booking, chat, db, engagement, guardrails
from desk.booking import BookingError

OFFLINE = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))


def next_monday():
    today = date.today()
    return today + timedelta(days=7 - today.weekday())


MONDAY = next_monday()
while MONDAY.strftime("%m-%d") in ("12-25", "01-01"):
    MONDAY += timedelta(days=7)
DAY = MONDAY.isoformat()

REGISTER = use("register_customer", name="Ana Ruiz", phone="5550101234", email="ana@example.com")
BOOK = use("book_appointment", service_id="oil_and_filter_change", transport_id="shuttle_ride", date=DAY, time="09:00",
           details="2019 Honda Civic")
PERSON = use("request_person", reason="Wants to dispute a bill", contact="Ana, 555 0101")


# --- logins ----------------------------------------------------------------

def test_everything_needs_a_login(p):
    stranger = p.browser(headers={"x-desk": "1"})
    paths = [r.path for r in _routes(p.app) if r.path.startswith("/api/team")]
    assert len(paths) > 30
    for route in _routes(p.app):
        if route.path.startswith("/api/team"):
            url = route.path.replace("{name}", "x")
            for part in ("agent_id", "version_id", "scenario_id", "conversation_id", "appointment_id", "recipient_id", "user_id"):
                url = url.replace("{%s}" % part, "1")
            for method in route.methods:
                assert stranger.request(method, url).status_code == 401, (method, url)


def _routes(application):
    found = []

    def walk(routes):
        for r in routes:
            if hasattr(r, "path") and hasattr(r, "methods"):
                found.append(r)
            elif hasattr(r, "original_router"):
                walk(r.original_router.routes)
    walk(application.routes)
    return found


def test_setup_happens_once_and_only_locally(p, tmp_path):
    body = {"company": "X", "name": "Eve", "email": "eve@example.com", "password": "a long password"}
    assert p.browser().post("/api/setup", json=body).status_code == 409
    fresh = app.create_app(tmp_path / "fresh" / "a.db", worker=False)
    from fastapi.testclient import TestClient
    assert TestClient(fresh, client=("10.0.0.9", 1)).post("/api/setup", json=body).status_code == 403


def test_login_rules(p):
    b = p.browser(ip="10.0.0.5", headers={"x-desk": "1"})
    assert b.post("/api/login", json={"email": "SAM@example.com", "password": "a long password"}).status_code == 200
    assert b.get("/api/me").json()["user"]["role"] == "owner"
    assert b.post("/api/logout").status_code == 200 and b.get("/api/team/agents").status_code == 401
    codes = [b.post("/api/login", json={"email": "sam@example.com", "password": "wrong"}).status_code for _ in range(9)]
    assert codes[0] == 401 and codes[-1] == 429


def test_members_cannot_change_settings_and_other_sites_cannot_act(p):
    agent_id = p.agent()
    p.team.post("/api/team/users", json={"name": "Mo", "email": "mo@example.com", "password": "another password"}).raise_for_status()
    mo = p.browser(headers={"x-desk": "1"})
    mo.post("/api/login", json={"email": "mo@example.com", "password": "another password"}).raise_for_status()
    assert mo.get("/api/team/agents").status_code == 200
    assert mo.post(f"/api/team/agents/{agent_id}/live", json={"live": False}).status_code == 403
    assert mo.put("/api/team/engagement/sender", json={"email": "a@b.co", "password": "x"}).status_code == 403
    del mo.headers["x-desk"]
    assert mo.post("/api/logout").status_code == 403


def test_changing_password_logs_out_other_devices(p):
    other = p.browser()
    other.post("/api/login", json={"email": "sam@example.com", "password": "a long password"}).raise_for_status()
    p.team.post("/api/team/password", json={"current": "a long password", "new": "a newer password"}).raise_for_status()
    assert other.get("/api/team/agents").status_code == 401 and p.team.get("/api/team/agents").status_code == 200


# --- agents ----------------------------------------------------------------

def test_templates_are_valid_and_settings_are_checked(p):
    for name in agents.TEMPLATES:
        new = p.team.post("/api/team/agents", json={"name": f"My {name}", "template": name}).json()
    a = p.get(f"agents/{new['id']}")
    assert a["live"] is False and len(a["versions"]) == 1
    bad = a["config"] | {"booking": True}
    r = p.team.put(f"/api/team/agents/{a['id']}", json={"name": "x", "config": bad})
    assert r.status_code == 422 and "at least one service" in r.json()["detail"]
    r = p.team.put(f"/api/team/agents/{a['id']}", json={"name": "x", "config": a["config"] | {"timezone": "Mars/Base"}})
    assert "Unknown time zone" in r.json()["detail"]


def test_versions_can_be_restored(p):
    agent_id = p.agent()
    a = p.get(f"agents/{agent_id}")
    first = a["versions"][0]["id"]
    b = p.team.put(f"/api/team/agents/{agent_id}", json={"name": "New", "config": a["config"] | {"greeting": "Changed"}}).json()
    assert b["name"] == "New" and b["config"]["greeting"] == "Changed" and b["versions"][0]["number"] == 2
    c = p.team.post(f"/api/team/agents/{agent_id}/versions/{first}/restore").json()
    assert c["config"] == a["config"] and len(c["versions"]) == 3


def test_agent_that_is_off_only_answers_the_team(p):
    p.agent(live=False)
    p.script(say("Hi"))
    assert p.customer.get(f"/api/public/{p.slug}").status_code == 403
    assert p.customer.post(f"/api/public/{p.slug}/messages", json={"text": "hi"}).status_code == 403
    assert p.team.post(f"/api/public/{p.slug}/messages", json={"text": "hi"}).status_code == 200


def test_draft_from_description(p):
    p.script(answer(name="Salon", business="Glow", agent_name="Lia", phone="", greeting="Hi, I'm Lia.", instructions="", knowledge="",
                    booking=True, services=[{"name": "Haircut", "minutes": 2}], transportation=[],
                    hours=[{"day": "mon", "opens": "09:00", "closes": "18:00"}], capacity=2))
    new = p.team.post("/api/team/agents/draft", json={"text": "A salon"}).json()
    cfg = p.get(f"agents/{new['id']}")["config"]
    assert cfg["services"] == [{"id": "haircut", "name": "Haircut", "minutes": 5}] and cfg["hours"]["mon"] == ["09:00", "18:00"]
    p.script(answer(name="Bad", business="B", agent_name="L", phone="", greeting="Hi", instructions="", knowledge="", booking=True,
                    services=[], transportation=[], hours=[], capacity=1))
    assert p.team.post("/api/team/agents/draft", json={"text": "?"}).status_code == 502


def test_prompt_follows_the_settings():
    from desk.prompts import system_prompt
    now = datetime(2027, 1, 4, 9, 0)
    car = agents.Config(**agents.TEMPLATES["vehicle"]["config"], knowledge="Free tire checks on Fridays.")
    text = system_prompt(car, now, "chat")
    assert "Shuttle ride" in text and "Free tire checks" in text and "request_person" in text and "Monday, January 4, 2027" in text
    plain = agents.Config(**agents.TEMPLATES["support"]["config"] | {"person": False, "phone": "555"})
    text = system_prompt(plain, now, "call")
    assert "book_appointment" not in text and "<services>" not in text and "request_person" not in text and "read aloud" in text


# --- conversations ---------------------------------------------------------

def test_book_over_chat_with_trace_and_alert(p):
    agent_id = p.agent()
    p.team.post("/api/team/engagement/recipients", json={"email": "boss@example.com"}).raise_for_status()
    p.script(say("How will you get here?"), REGISTER, BOOK, say("You're booked!"))
    first = p.chat("oil change")
    out = p.chat("shuttle, Ana, Monday 9", first["token"], first["events"][-1]["id"])
    assert [e["kind"] for e in out["events"]] == ["customer_message", "agent_reply"] and out["events"][1]["text"] == "You're booked!"

    [c] = p.get("conversations")["items"]
    assert c["customer"] == "Ana Ruiz" and c["booked"] == 1 and c["messages"] == 2
    full = p.get(f"conversations/{c['id']}")
    assert [e["kind"] for e in full["events"] if e["turn"] == 2] == [
        "customer_message", "claude_call", "tool_call", "claude_call", "tool_call", "claude_call", "agent_reply"]
    assert full["cost"] == pytest.approx(4 * (100 * 4 + 50 * 20 + 1000 * 0.2) / 1e6)
    e = p.get("engagement")
    assert e["alerts"][0]["event"] == "booked" and e["emails"][0]["to_email"] == "boss@example.com"

    # Claude always gets the earlier conversation back unchanged, thinking included.
    reqs = p.claude.requests
    for a, b in zip(reqs, reqs[1:]):
        assert b["messages"][:len(a["messages"])] == a["messages"] and a["system"] == b["system"] and a["tools"] == b["tools"]
    assert reqs[1]["messages"][1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    stats = p.get("overview", agent_id=agent_id)
    assert stats["conversations"] == 1 and stats["booked"] == 1 and stats["failed_steps"] == 0 and len(stats["per_day"]) == 30


def test_settings_changed_mid_chat_do_not_change_the_running_chat(p):
    agent_id = p.agent()
    p.script(say("Hi"), say("Hi again"))
    token = p.chat("hi")["token"]
    cfg = p.get(f"agents/{agent_id}")["config"] | {"instructions": "Talk like a pirate"}
    p.team.put(f"/api/team/agents/{agent_id}", json={"name": "A", "config": cfg}).raise_for_status()
    p.chat("hello", token)
    assert p.claude.requests[0]["system"] == p.claude.requests[1]["system"]
    p.script(say("Arr"))
    p.chat("new chat")
    assert "pirate" in p.claude.requests[2]["system"]


def test_person_takes_over_and_hands_back(p):
    p.agent()
    p.team.post("/api/team/engagement/recipients", json={"email": "help@example.com", "booked": False}).raise_for_status()
    p.script(PERSON, say("I've alerted the team."), PERSON, say("They know."))
    token = p.chat("I want a human")["token"]
    assert p.get("badges")["waiting"] == 1
    p.chat("hello?", token)
    e = p.get("engagement")
    assert len(e["alerts"]) == 1 and "dispute a bill" in e["alerts"][0]["body"]  # one alert per wait

    cid = p.get("conversations", status="needs")["items"][0]["id"]
    p.team.post(f"/api/team/conversations/{cid}/reply", json={"text": "Hi, Sam here. 10% off?"}).raise_for_status()
    calls = len(p.claude.requests)
    out = p.chat("Yes please <b>", token)
    assert out["status"] == "person" and len(p.claude.requests) == calls  # the AI stays quiet
    assert "staff_message" in [x["kind"] for x in out["events"]] and p.get("badges")["waiting"] == 0

    p.team.post(f"/api/team/conversations/{cid}/status", json={"status": "ai"}).raise_for_status()
    p.script(say("Anything else?"))
    p.chat("thanks", token)
    last = p.claude.requests[-1]["messages"][-1]["content"]
    assert '"team member", "text": "Hi, Sam here. 10% off?"' in last and "Yes please" in last and last.endswith("thanks")
    p.script(say("Bye"))
    p.chat("bye", token)
    assert p.claude.requests[-1]["messages"][-1]["content"] == "bye"  # missed messages are passed on once


def test_claude_offline_brings_in_a_person_and_nothing_is_lost(p):
    p.agent()
    p.script(OFFLINE)
    out = p.chat("I need brakes")
    assert "trouble answering" in out["events"][-1]["text"] and out["status"] == "waiting"
    assert "Couldn't reach Claude" in p.get("engagement")["alerts"][0]["body"]
    p.script(say("Sure, brakes."))
    p.chat("hello?", out["token"])
    sent = p.claude.requests[-1]["messages"]
    assert len(sent) == 1 and "I need brakes" in sent[0]["content"] and sent[0]["content"].endswith("hello?")


def test_connection_lost_after_booking_still_confirms(p):
    p.agent()
    p.script(REGISTER, BOOK, OFFLINE)
    reply = p.chat("book it")["events"][-1]["text"]
    assert "is booked" in reply and "9:00 AM" in reply and "trouble" not in reply


def test_unfinished_reply_and_false_claim(p):
    p.agent(person=False)
    p.script(message("refusal", []))
    out = p.chat("hi")
    assert "Please try again" in out["events"][-1]["text"] and out["status"] == "ai"
    p.script(say("You're booked for Monday."), say("Which day?"))
    assert p.chat("Monday", out["token"], out["events"][-1]["id"])["events"][-1]["text"] == "Which day?"
    p.script(say("You're booked."), say("You're all booked!"))
    assert p.chat("ok", out["token"])["events"][-1]["text"] == guardrails.UNCONFIRMED_REPLY


def test_card_numbers_are_never_stored(p):
    p.agent()
    p.script(say("OK"))
    assert guardrails.CARD_NOTICE in p.chat("card 4111 1111 1111 1111")["events"][-1]["text"]
    assert b"4111 1111" not in p.path.read_bytes() and "4111" not in str(p.claude.requests)


def test_photos(p):
    p.agent()
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 50).decode()
    p.script(say("That's the oil light."))
    p.chat("what is this?", photo=png)
    assert p.claude.requests[-1]["messages"][0]["content"][0]["source"]["media_type"] == "image/png"
    cid = p.get("conversations")["items"][0]["id"]
    name = p.get(f"conversations/{cid}")["events"][0]["data"]["photo"]
    assert p.team.get(f"/api/team/photos/{name}").headers["content-type"] == "image/png"
    assert p.customer.get(f"/api/team/photos/{name}").status_code == 401
    r = p.customer.post(f"/api/public/{p.slug}/messages", json={"text": "", "photo": base64.b64encode(b"<svg>").decode()})
    assert r.status_code == 422 and "JPEG" in r.json()["detail"]
    p.team.delete(f"/api/team/conversations/{cid}").raise_for_status()
    assert list(p.files.iterdir()) == []


def test_customers_only_see_their_own_chat(p):
    p.agent()
    p.script(REGISTER, say("Hi Ana"))
    out = p.chat("hi")
    assert "claude_call" not in str(out) and "5550101234" not in str(out)
    assert p.customer.get(f"/api/public/{p.slug}/messages", params={"token": "guess"}).status_code == 404
    assert p.customer.get(f"/api/public/{p.slug}/messages", params={"token": out["token"]}).json()["events"]


def test_limits(p):
    p.agent(daily_messages=2)
    p.script(say("1"), say("2"))
    token = p.chat("a")["token"]
    p.chat("b", token)
    r = p.customer.post(f"/api/public/{p.slug}/messages", json={"text": "c", "token": token})
    assert r.status_code == 429 and "today's message limit" in r.json()["detail"]


def test_calls_are_separate(p):
    p.agent()
    p.script(say("Which service?"), say("Hi"))
    out = p.chat("I need an oil change", channel="call")
    assert "read aloud" in p.claude.requests[0]["system"]
    p.chat("typed")
    assert len(p.get("conversations", channel="call")["items"]) == 1 == len(p.get("conversations", channel="chat")["items"])
    p.customer.post(f"/api/public/{p.slug}/end", json={"token": out["token"]}).raise_for_status()
    assert p.get("conversations", channel="call")["items"][0]["ended_at"]
    p.agent(calls=False)
    assert p.customer.post(f"/api/public/{p.slug}/messages", json={"text": "x", "channel": "call"}).status_code == 403


def test_search_and_filters(p):
    p.agent()
    p.script(REGISTER, BOOK, say("You're booked!"), say("Hi"))
    p.chat("book"), p.chat("something else")
    code = p.get("appointments", start=DAY, end=DAY)[0]["code"]
    for words, n in ((code.lower(), 1), ("ANA@", 1), ("else", 1), ("%", 0), ("sig", 0)):
        assert len(p.get("conversations", search=words)["items"]) == n, words
    assert len(p.get("conversations", show="booked")["items"]) == 1


def test_returning_customer_is_remembered(p):
    p.agent()
    p.script(REGISTER, BOOK, say("You're booked!"))
    p.chat("book")
    with db.opened(p.path) as conn:
        p.script(answer(summary="Booked an oil change.", topic="Oil change", mood="happy", solved=True, follow_up=""))
        assist.summarise(conn, 1, p.claude)
    p.script(use("find_customer", phone="555-010-1234", email="ana@example.com"), say("Welcome back"))
    p.chat("I'm back")
    result = p.claude.requests[-1]["messages"][-1]["content"][0]["content"]
    assert "Booked an oil change." in result and "AP-" in result
    assert p.get("overview")["solved"] == 1


# --- appointments ----------------------------------------------------------

CAR = agents.Config(**agents.TEMPLATES["vehicle"]["config"])
NOW = datetime(2027, 1, 4, 9, 10)  # a Monday
TUE = "2027-01-05"


@pytest.fixture
def shop(p):
    agent_id = p.agent()
    with db.opened(p.path) as conn:
        def book(n=1, service="oil_and_filter_change", ride="drop_off_the_vehicle", day=TUE, clock="09:00"):
            cid = booking.register_customer(conn, f"Customer {n}", f"555010{n:04d}", f"c{n}@example.com")["id"]
            return booking.book(conn, CAR, agent_id, cid, service, ride, day, clock, "", NOW)

        def free(minutes=30, ride="drop_off_the_vehicle", day=TUE, **kw):
            times, reason = booking.day_openings(conn, CAR, agent_id, minutes, ride, date.fromisoformat(day), NOW, **kw)
            return [f"{t:%H:%M}" for t in times], reason
        yield conn, agent_id, book, free


def test_opening_rules(shop):
    conn, agent_id, book, free = shop
    assert free()[0][0] == "08:00" and free()[0][-1] == "16:30" and free(ride="shuttle_ride")[0][-1] == "10:30"
    assert free(240)[0][-1] == "13:00" and free(day="2027-01-04")[0][0] == "10:30"
    assert "closed" in free(day="2027-01-10")[1] and "past" in free(day="2027-01-03")[1] and "ahead" in free(day="2027-08-01")[1]
    assert "isn't offered" in free(day="2027-01-09", ride="shuttle_ride")[1]
    with pytest.raises(BookingError, match="limit is 120"):
        free(240, ride="wait_at_the_shop")
    book(1, ride="loaner_car"), book(2, ride="loaner_car", clock="10:00")
    assert "fully booked" in free(ride="loaner_car")[1]


def test_capacity(shop):
    conn, agent_id, book, free = shop
    for n in range(3):
        book(n, "brake_service")  # 9 to 11
    assert "08:30" in free()[0] and "11:00" in free()[0] and not {"09:00", "10:30"} & set(free()[0])
    assert "08:30" not in free(60)[0]
    with pytest.raises(BookingError, match="isn't available"):
        book(9, clock="10:00")


def test_last_slot_goes_to_one_customer(p, shop):
    conn, agent_id, book, free = shop
    book(1), book(2)
    ids = [booking.register_customer(conn, f"C{n}", f"55501{n:05d}", f"x{n}@example.com")["id"] for n in range(6)]
    results = []

    def attempt(cid):
        with db.opened(p.path) as c:
            try:
                booking.book(c, CAR, agent_id, cid, "oil_and_filter_change", "drop_off_the_vehicle", TUE, "09:00", "", NOW)
                results.append("ok")
            except BookingError:
                results.append("full")
    threads = [threading.Thread(target=attempt, args=(i,)) for i in ids]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(results) == ["full"] * 5 + ["ok"]


def test_agents_do_not_share_calendars_or_appointments(p, shop):
    conn, agent_id, book, free = shop
    a = book(1)
    other = p.agent()
    with pytest.raises(BookingError, match="no appointment"):
        booking.cancel(conn, CAR, other, a["customer_id"], a["code"], NOW)


def test_team_moves_and_cancels(p):
    p.agent(confirm_customer=True)
    p.script(REGISTER, BOOK, say("You're booked!"))
    p.chat("book")
    [a] = p.get("appointments", start=DAY, end=DAY)
    times = p.get(f"appointments/{a['id']}/times", day=DAY)["times"]
    assert "10:00" in [t["time"] for t in times] and "11:00" not in [t["time"] for t in times]
    assert p.team.post(f"/api/team/appointments/{a['id']}/move", json={"date": DAY, "time": "15:00"}).status_code == 422
    p.team.post(f"/api/team/appointments/{a['id']}/move", json={"date": DAY, "time": "10:00"}).raise_for_status()
    p.team.post(f"/api/team/appointments/{a['id']}/cancel").raise_for_status()
    e = p.get("engagement")
    assert [x["event"] for x in e["alerts"]] == ["cancelled", "rescheduled", "booked"] and "Changed by: Sam" in e["alerts"][0]["body"]
    assert [x["to_email"] for x in e["emails"]] == ["ana@example.com"] * 3  # confirmations to the customer


def test_reminder_goes_out_once(p):
    agent_id = p.agent(remind_customer=True, hours={d: ("00:00", "23:30") for d in agents.DAYS}, transportation=[], closed_dates=[])
    with db.opened(p.path) as conn:
        cfg = agents.load(agents.get(conn, agent_id))
        cid = booking.register_customer(conn, "Ana Ruiz", "5550101234", "ana@example.com")["id"]
        for ahead in (0, 3):
            [[slot, *_], *_] = booking.soonest_openings(conn, cfg, agent_id, 30, "", cfg.now().date() + timedelta(days=ahead), cfg.now())
            booking.book(conn, cfg, agent_id, cid, "battery_test_and_replacement", "", slot.date().isoformat(), f"{slot:%H:%M}", "", cfg.now())
        assert booking.queue_reminders(conn) == 1 and booking.queue_reminders(conn) == 0


# --- engagement ------------------------------------------------------------

def sender(p, **more):
    return p.team.put("/api/team/engagement/sender", json={"email": "alerts@gmail.com", "password": "abcd efgh ijkl mnop"} | more)


def test_sender_is_tested_before_saving_and_password_never_leaves(p):
    p.mail_error = smtplib.SMTPAuthenticationError(535, b"no")
    r = sender(p)
    assert r.status_code == 422 and "app password" in r.json()["detail"] and p.get("engagement")["sender"] is None
    p.mail_error = None
    sender(p).raise_for_status()
    assert p.sent[0][0] == "alerts@gmail.com" and "abcd" not in p.team.get("/api/team/engagement").text
    with db.opened(p.path) as conn:
        assert db.get_setting(conn, "sender")["password"] == "abcdefghijklmnop"
    sender(p, password="", port=587).raise_for_status()  # keeps the saved password
    assert sender(p, password="", email="other@gmail.com").status_code == 422


def test_right_people_get_the_right_alerts_with_retries(p):
    one, two = p.agent(), p.agent()
    for r in ({"email": "all@example.com"}, {"email": "ALL@example.com"}, {"email": "one@example.com", "agent_id": one},
              {"email": "two@example.com", "agent_id": two}, {"email": "cancel@example.com", "booked": False}):
        p.team.post("/api/team/engagement/recipients", json=r).raise_for_status()
    sender(p).raise_for_status()
    p.sent.clear()
    p.script(REGISTER, BOOK, say("You're booked!"))
    p.chat("book")  # talks to agent two
    p.mail_error = OSError("down")
    assert engagement.deliver(p.path, p.send) == 0
    p.mail_error = None
    assert engagement.deliver(p.path, p.send) == 0  # waits before trying again
    p.team.post("/api/team/engagement/retry").raise_for_status()
    assert engagement.deliver(p.path, p.send) == 2 and engagement.deliver(p.path, p.send) == 0
    assert sorted(x[0] for x in p.sent) == ["all@example.com", "two@example.com"]


# --- AI helpers ------------------------------------------------------------

def test_helpers_for_the_team(p):
    p.agent()
    p.script(say("Hola"))
    p.chat("Hola")
    p.script(answer(summary="S", topic="T", mood="happy", solved=True, follow_up=""), say("Dear Ana"),
             answer(messages=[{"id": 1, "text": "Hello"}, {"id": 999, "text": "x"}]), message("max_tokens", []))
    url = "/api/team/conversations/1/"
    assert p.team.post(url + "summary").json()["mood"] == "happy"
    assert p.team.post(url + "suggest").json()["text"] == "Dear Ana"
    assert p.team.post(url + "translate", json={"text": "English"}).json() == [{"id": 1, "text": "Hello"}]
    assert p.team.post(url + "suggest").status_code == 502
    p.script(answer(overview="Fine", suggestions=[]))
    assert p.team.post("/api/team/agents/1/review").json()["reviewed"] == 1


def test_practice_leaves_no_trace(p):
    agent_id = p.agent()
    p.team.post("/api/team/engagement/recipients", json={"email": "boss@example.com"}).raise_for_status()
    sid = p.team.post(f"/api/team/agents/{agent_id}/scenarios", json={"text": "Book an oil change"}).json()["id"]
    p.script(answer(done=False, message="Oil change please"), REGISTER, BOOK, say("You're booked!"), answer(done=True, message=""),
             answer(passed=True, verdict="Good", problems=[]))
    r = p.team.post(f"/api/team/scenarios/{sid}/run").json()
    assert r["passed"] and [a["action"] for a in r["actions"]] == ["register_customer", "book_appointment"] and len(r["lines"]) == 2
    assert p.get("conversations")["items"] == [] and p.get("engagement")["alerts"] == [] and p.get("appointments", start=DAY, end=DAY) == []
    assert p.get("overview")["cost"] > 0 and p.get("scenarios")[0]["result"]["verdict"] == "Good"


def test_background_round(p):
    p.agent()
    p.script(say("1"), say("2"), say("other"))
    token = p.chat("a")["token"]
    p.chat("b", token), p.chat("old chat")
    with db.opened(p.path) as conn:
        conn.execute("UPDATE conversations SET last_at = ? WHERE id = 1", (db.utc(-timedelta(minutes=30)),))
        conn.execute("UPDATE conversations SET last_at = '2020-01-01T00:00:00Z' WHERE id = 2")
    p.script(OFFLINE)
    app.work_once(p.path, p.claude, p.files)
    app.work_once(p.path, p.claude, p.files)  # a failed summary isn't tried again
    assert [c["id"] for c in p.get("conversations", days=3650)["items"]] == [1]


def test_pages_and_headers(p):
    p.agent()
    for url in ("/", f"/c/{p.slug}", "/widget.js"):
        r = p.customer.get(url)
        assert r.status_code == 200 and (("X-Frame-Options" in r.headers) != url.startswith("/c/"))
    assert p.team.post("/api/team/settings/claude").json()["ok"]
