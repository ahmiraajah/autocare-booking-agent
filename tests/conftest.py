"""A scripted stand-in for Claude, so tests are free and offline. It answers with the SDK's own types."""

import json
from types import SimpleNamespace as NS

import pytest
from anthropic.types.beta import BetaMessage
from fastapi.testclient import TestClient

from desk import agents, db
from desk.app import create_app


def message(stop, content, model="claude-opus-5-6"):
    return BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": content, "stop_reason": stop,
        "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 1000}})


def say(text):
    return message("end_turn", [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": text}])


def use(name, /, **args):
    return message("tool_use", [{"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": args}])


def answer(**fields):
    return message("end_turn", [{"type": "text", "text": json.dumps(fields)}])


class FakeClaude:
    def __init__(self):
        self.script, self.requests = [], []
        self.beta = NS(messages=NS(create=self.create))
        self.messages = NS(count_tokens=lambda **kw: NS(input_tokens=5))

    def create(self, **kw):
        self.requests.append(json.loads(json.dumps(kw)))  # also proves the request can be sent
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class Platform:
    """The whole app plus shortcuts for tests."""

    def __init__(self, folder):
        self.path, self.files = folder / "test.db", folder / "photos"
        self.claude, self.sent, self.mail_error = FakeClaude(), [], None
        self.app = create_app(self.path, self.claude, self.files, worker=False, send=self.send)
        self.team = self.browser(headers={"x-desk": "1"})
        self.team.post("/api/setup", json={"company": "Test Co", "name": "Sam", "email": "sam@example.com",
                                           "password": "a long password"}).raise_for_status()
        self.customer = self.browser()

    def browser(self, ip="127.0.0.1", **kw):
        return TestClient(self.app, client=(ip, 5000), **kw)

    def send(self, sender, to, subject, body, from_name=""):
        if self.mail_error:
            raise self.mail_error
        self.sent.append((to, subject, body))

    def agent(self, template="vehicle", live=True, **changes):
        config = agents.TEMPLATES[template]["config"] | {"min_notice_minutes": 0} | changes
        with db.opened(self.path) as conn:
            agent_id = agents.create(conn, "Test agent", agents.Config(**config))
            conn.execute("UPDATE agents SET live = ? WHERE id = ?", (live, agent_id))
            self.slug = agents.get(conn, agent_id)["slug"]
        return agent_id

    def script(self, *steps):
        self.claude.script = list(steps)

    def chat(self, text, token=None, after=0, **more):
        r = self.customer.post(f"/api/public/{self.slug}/messages", json={"text": text, "token": token, "after": after} | more)
        r.raise_for_status()
        return r.json()

    def get(self, url, **params):
        r = self.team.get(f"/api/team/{url}", params=params)
        r.raise_for_status()
        return r.json()


@pytest.fixture
def p(tmp_path):
    return Platform(tmp_path)
