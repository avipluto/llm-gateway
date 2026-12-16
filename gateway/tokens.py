"""Cheap token estimates, used before a request is sent.

The real counts come back from the provider afterwards and are what gets billed;
the estimate only sizes the rate-limit reservation and the budget pre-check.
About 4 characters per token is close enough for English text with GPT/Claude tokenizers.
"""
from __future__ import annotations

from .schemas import ChatMessage

CHARS_PER_TOKEN = 4
PER_MESSAGE_OVERHEAD = 4


def estimate_text(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def estimate_prompt(messages: list[ChatMessage]) -> int:
    return 3 + sum(PER_MESSAGE_OVERHEAD + estimate_text(m.content) for m in messages)
