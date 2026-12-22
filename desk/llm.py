"""The one place that calls Claude. It also records what every call cost."""

from __future__ import annotations

import json

import anthropic

from . import db

# US dollars per million tokens: input, output, cache read, cache write.
PRICES = {"claude-opus-5-6": (4, 20, 0.20, 5), "claude-opus-5-5": (4, 20, 0.20, 5),
          "claude-sonnet-5-6": (2, 10, 0.10, 2.5), "claude-sonnet-5-5": (2, 10, 0.10, 2.5)}
HELPER_MODEL = "claude-opus-5-6"  # for drafting, summaries, reviews and practice chats

_client = None


class NotConnected(RuntimeError):
    """No Claude sign-in or API key was found."""


class Incomplete(RuntimeError):
    """Claude stopped before giving a usable answer."""


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def call(conn, *, model: str, effort: str, system: str, messages: list, purpose: str, tools: list | None = None,
         schema: dict | None = None, agent_id: int | None = None, conversation_id: int | None = None, using=None):
    config = {"effort": effort}
    if schema:
        config["format"] = {"type": "json_schema", "schema": schema}
    extra = {"tools": tools} if tools else {}
    try:
        response = (using or client()).beta.messages.create(
            model=model, max_tokens=16000, system=system, messages=messages, output_config=config,
            cache_control={"type": "ephemeral"},  # reuse the repeated part of a chat at a lower price
            # If a safety check declines a message by mistake, the API retries it on another model.
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **extra)
    except TypeError as e:  # the SDK's error when it finds no credentials
        if "authentication" in str(e).lower():
            raise NotConnected("Claude isn't connected. Run `ant auth login` in the terminal, then restart.") from e
        raise
    count = lambda key: getattr(response.usage, key, None) or 0
    tokens = [count(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
    price = PRICES.get(response.model)
    cost = sum(n * p for n, p in zip(tokens, price)) / 1_000_000 if price else None
    conn.execute("INSERT INTO usage (at, agent_id, conversation_id, purpose, model, input_tokens, output_tokens, "
                 "cache_read, cache_write, cost) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (db.utc(), agent_id, conversation_id, purpose, response.model, *tokens, cost))
    return response


def text_of(response) -> str:
    return "".join(b.text for b in response.content if b.type == "text").strip()


def ask(conn, prompt: str, *, system: str, purpose: str, schema: dict | None = None, effort: str = "medium", **kw):
    """One question, one answer. With a schema, the answer comes back as a dict in that shape."""
    response = call(conn, model=HELPER_MODEL, effort=effort, system=system, purpose=purpose, schema=schema,
                    messages=[{"role": "user", "content": prompt}], **kw)
    if response.stop_reason != "end_turn":
        raise Incomplete(f"Claude stopped early ({response.stop_reason}). Try again.")
    text = text_of(response)
    if not schema:
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise Incomplete("Claude's answer came back in the wrong shape. Try again.") from None


def shape(**props) -> dict:
    """A JSON schema where every field is required."""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def explain(error: Exception) -> str:
    """An error in words an owner can act on."""
    if isinstance(error, (NotConnected, Incomplete)):
        return str(error)
    if isinstance(error, anthropic.AuthenticationError):
        return "Claude refused the sign-in. Run `ant auth login` again, then restart."
    if isinstance(error, anthropic.RateLimitError):
        return "Claude's rate limit was reached. Try again in a minute."
    if isinstance(error, anthropic.APIConnectionError):
        return "Couldn't reach Claude. Check the internet connection."
    if isinstance(error, anthropic.APIStatusError):
        return f"Claude returned an error ({error.status_code}): {error.message}"[:400]
    return f"{type(error).__name__}: {error}"[:400]
