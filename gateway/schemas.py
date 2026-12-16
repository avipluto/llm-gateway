"""OpenAI-compatible request format, plus the internal types every provider returns."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: Literal["system", "developer", "user", "assistant"]
    content: str

    @field_validator("content", mode="before")
    @classmethod
    def _flatten(cls, v: Any) -> str:
        # Accept OpenAI "content parts" ([{type: text, text: ...}]) and keep the text.
        if v is None:
            return ""
        if isinstance(v, list):
            return "".join(p.get("text", "") for p in v if isinstance(p, dict) and p.get("type") == "text")
        return v


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[ChatMessage]
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    stop: str | list[str] | None = None
    stream: bool = False

    @field_validator("messages")
    @classmethod
    def _not_empty(cls, v: list[ChatMessage]) -> list[ChatMessage]:
        if not v:
            raise ValueError("messages must not be empty")
        return v

    @property
    def output_limit(self) -> int | None:
        return self.max_completion_tokens or self.max_tokens

    @property
    def stop_list(self) -> list[str] | None:
        if self.stop is None:
            return None
        return [self.stop] if isinstance(self.stop, str) else list(self.stop)


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class Completion:
    text: str
    finish_reason: str
    usage: Usage
    model: str


@dataclass
class StreamEvent:
    delta: str = ""
    finish_reason: str | None = None
    usage: Usage | None = None


@dataclass
class Attempt:
    provider: str
    model: str
    outcome: str  # ok | error | skipped_open_circuit
    error: str | None = None
    latency_s: float = 0.0


@dataclass
class RouteResult:
    provider: str
    model: str
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def failovers(self) -> int:
        return len({a.provider for a in self.attempts if a.outcome != "ok"} - {self.provider})
