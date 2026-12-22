"""The agent loop: send the chat to Claude, run the tools it asks for, repeat until it replies.

Try it in the terminal:  python -m autocare.agent
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

import anthropic

from . import config, db, guardrails, tools
from .prompts import system_prompt
from .traces import Tracer

log = logging.getLogger("autocare.agent")

MAX_STEPS = 10
CHANGES = {"book_appointment": "booked", "reschedule_appointment": "rescheduled", "cancel_appointment": "cancelled"}


class NotSignedIn(RuntimeError):
    """No Claude sign-in or API key was found."""


@dataclass
class ToolCall:
    name: str
    result: dict
    is_error: bool


@dataclass
class Turn:
    reply: str
    tool_calls: list[ToolCall] = field(default_factory=list)


def _since(started: float) -> int:
    """Milliseconds since a time.perf_counter() reading."""
    return round((time.perf_counter() - started) * 1000)


class BookingAgent:
    def __init__(self, conn=None, shop=None, client=None, now=datetime.now, notify=None):
        self.shop = shop or config.load_shop()
        self.session = tools.Session(conn or db.connect(), self.shop, now)
        if notify:
            self.session.notify = notify
        self.trace = Tracer(self.session.conn, now)
        self.client = client
        # Fixed for the whole chat: changing either one mid-chat breaks caching and thinking.
        self.system = system_prompt(self.shop, now())
        self.tools = tools.definitions(self.shop)
        self.history: list[dict] = []
        self.done: set[str] = set()  # tools that succeeded in this chat
        self.messages = 0

    @property
    def fallback_reply(self) -> str:
        return ("Sorry, something went wrong on my side. Please try again, "
                f"or call us at {self.shop.phone}.")

    def respond(self, text: str) -> Turn:
        """Answer one customer message and save what happened."""
        started = time.perf_counter()
        text, had_card = guardrails.redact_cards(text.strip())
        self.trace.start_turn(text)
        if had_card:
            self.trace.add("check", "Card number removed")
        try:
            turn = self._answer(text)
        except Exception as e:
            self.trace.add("error", type(e).__name__, is_error=True, message=str(e)[:1000])
            raise
        if had_card:
            turn.reply = f"{guardrails.CARD_NOTICE}\n\n{turn.reply}"
        self.trace.add("agent_reply", ms=_since(started), text=turn.reply)
        return turn

    def _answer(self, text: str) -> Turn:
        if len(text) > guardrails.MAX_CHARS:
            return Turn("That message is a bit long for me. Could you shorten it?")
        if self.messages >= guardrails.MAX_MESSAGES:
            return Turn(f"This chat has gotten long. Please start a new one, or call us at {self.shop.phone}.")
        self.messages += 1
        return self._loop(text)

    def _loop(self, text: str) -> Turn:
        start = len(self.history)
        self.history.append({"role": "user", "content": text})
        calls: list[ToolCall] = []
        corrected = False

        for _ in range(MAX_STEPS):
            asked = time.perf_counter()
            try:
                response = self._ask_claude()
            except (anthropic.APIError, NotSignedIn) as e:
                if any(not c.is_error and c.name in CHANGES for c in calls):
                    log.exception("Claude failed after an appointment was changed")
                    self.trace.add("error", type(e).__name__, is_error=True, message=str(e)[:1000])
                    return self._give_up(start, calls)
                self._give_up(start, calls)
                raise
            self.trace.claude_call(response, _since(asked))

            if response.stop_reason == "tool_use":
                self.history.append({"role": "assistant", "content": response.content})
                results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    ran = time.perf_counter()
                    result, is_error = tools.run_tool(self.session, block.name, block.input)
                    self.trace.add("tool_call", block.name, _since(ran), is_error, input=block.input, result=result)
                    self.trace.set_customer(self.session.customer_id)
                    log.info("tool %s%s", block.name, " (refused)" if is_error else "")
                    calls.append(ToolCall(block.name, result, is_error))
                    if not is_error and result.get("found") is not False:
                        self.done.add(block.name)
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": tools.to_text(result), "is_error": is_error})
                self.history.append({"role": "user", "content": results})
                continue

            if response.stop_reason == "end_turn":
                self.history.append({"role": "assistant", "content": response.content})
                reply = "".join(b.text for b in response.content if b.type == "text").strip()
                claim = guardrails.false_claim(reply, self.done)
                if not claim:
                    return Turn(reply or self.fallback_reply, calls)
                log.warning("reply claimed '%s' without a tool call", claim)
                self.trace.add("check", f"Reply held back: it said '{claim}', but nothing was saved", text=reply)
                if corrected:
                    return Turn(guardrails.UNCONFIRMED_REPLY, calls)
                corrected = True
                self.history.append({"role": "user", "content": guardrails.CORRECTION.format(what=claim)})
                continue

            log.warning("Claude stopped with %s", response.stop_reason)
            self.trace.add("error", "Claude stopped early", is_error=True, message=response.stop_reason)
            if response.stop_reason != "schema_enforcement_failed":  # that one is worth another try
                break
        return self._give_up(start, calls)

    def _give_up(self, start: int, calls: list[ToolCall]) -> Turn:
        """End a turn that failed. If tools already ran, keep them in the history so the
        agent remembers them, and tell the customer about any change that was saved."""
        if not calls:
            del self.history[start:]
        saved = [f"Your appointment {c.result['appointment']['code']} is {CHANGES[c.name]}: "
                 f"{c.result['appointment']['service']}, {c.result['appointment']['when']}."
                 for c in calls if c.name in CHANGES and not c.is_error]
        if saved:
            return Turn("\n\n".join(saved + ["Our team has been notified."]), calls)
        return Turn(self.fallback_reply, calls)

    def _ask_claude(self):
        if self.client is None:
            self.client = anthropic.Anthropic()
        try:
            return self.client.beta.messages.create(
                model=config.MODEL,
                max_tokens=config.MAX_TOKENS,
                system=self.system,
                tools=self.tools,
                messages=self.history,
                output_config={"effort": config.EFFORT},
                cache_control={"type": "ephemeral"},  # reuse the repeated part of the chat at a lower price
                # If a safety check declines a message by mistake, the API retries it on another model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except TypeError as e:  # the SDK's error when it finds no credentials
            if "authentication" in str(e).lower():
                raise NotSignedIn("Run `ant auth login` first.") from e
            raise


if __name__ == "__main__":
    agent = BookingAgent()
    print(f"{agent.shop.agent_name}: {agent.shop.greeting}\n(Type 'quit' to stop.)")
    while (line := input("\nYou: ").strip()).lower() not in ("quit", "exit"):
        if line:
            print(f"\n{agent.shop.agent_name}: {agent.respond(line).reply}")
