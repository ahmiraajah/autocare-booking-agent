"""Checks around the model: what goes in, and what it claims on the way out."""

from __future__ import annotations

import re

MAX_CHARS = 4000
MAX_MESSAGES = 100
CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
CARD_NOTICE = "For your security I removed what looked like a card number. We never need one in this chat."

_CLAIMS = {
    "book_appointment": r"booked|scheduled|confirmed",
    "reschedule_appointment": r"rescheduled|moved",
    "cancel_appointment": r"cancell?ed",
}
_NOT_YET = re.compile(r"\b(once|after|when|until|before|if|not|hasn't|haven't|isn't)\b", re.IGNORECASE)

CORRECTION = ("[Automatic check, not the customer] Your last reply was not shown. It said an appointment was {what}, "
              "but no tool call in this chat did that. If the customer has asked for it and you have what you need, "
              "call the tool now. Otherwise reply again without that claim, and don't mention this check.")
UNCONFIRMED_REPLY = ("Sorry, I haven't been able to save that change yet, so please don't count on it. "
                     "Could you tell me again what you'd like to do?")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, d in enumerate(map(int, reversed(digits))):
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def redact_cards(text: str) -> tuple[str, bool]:
    out = CARD_RE.sub(lambda m: "[card number removed]" if _luhn_ok(re.sub(r"\D", "", m.group())) else m.group(), text)
    return out, out != text


def false_claim(reply: str, done: set[str]) -> str | None:
    """Return the claimed action ("booked"...) if the reply says it happened but no tool did it.

    `done` holds the tools that succeeded in this chat. find_customer counts for
    "booked", because it lists appointments that already exist.
    """
    for tool, words in _CLAIMS.items():
        if tool in done or (tool == "book_appointment" and done & {"find_customer", "reschedule_appointment"}):
            continue
        claim = re.compile(rf"\b(?:I've|I have|you're|you are|appointment is|appointment has been|it's|it is)\s+"
                           rf"(?:now |all |been |successfully )*({words})\b", re.IGNORECASE)
        for sentence in re.split(r"(?<=[.!?])\s+|\n", reply.replace("\u2019", "'")):
            m = claim.search(sentence)
            if m and not sentence.endswith("?") and not _NOT_YET.search(sentence[:m.end()]):
                return m.group(1).lower()
    return None
