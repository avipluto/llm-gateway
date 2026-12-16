from __future__ import annotations

from typing import AsyncIterator

import httpx
import pytest

from gateway.app import create_app
from gateway.config import Settings
from gateway.errors import ProviderError
from gateway.providers import Provider
from gateway.schemas import ChatRequest, Completion, StreamEvent, Usage

SUPPORT_KEY, INTERN_KEY, ADMIN_KEY = "k-support", "k-intern", "k-admin"


def _h(k: str) -> str:
    import hashlib
    return hashlib.sha256(k.encode()).hexdigest()


class FakeProvider(Provider):
    """In-process provider whose behaviour each test scripts: 'ok', 'fail', 'bad_request'."""

    def __init__(self, name: str, mode: str = "ok"):
        self.name, self.mode, self.calls = name, mode, 0

    def _maybe_fail(self):
        self.calls += 1
        if self.mode == "fail":
            raise ProviderError(self.name, "HTTP 503: down", status=503)
        if self.mode == "bad_request":
            raise ProviderError(self.name, "HTTP 400: bad", status=400, retryable=False)

    async def complete(self, req: ChatRequest, model: str, max_tokens: int) -> Completion:
        self._maybe_fail()
        return Completion(f"hello from {self.name}", "stop", Usage(10, 20), model)

    async def stream(self, req: ChatRequest, model: str, max_tokens: int) -> AsyncIterator[StreamEvent]:
        self._maybe_fail()
        for word in ("hello", " from", f" {self.name}"):
            yield StreamEvent(delta=word)
        yield StreamEvent(finish_reason="stop", usage=Usage(10, 3))


def make_settings(tmp_path, **team_overrides) -> Settings:
    support = {"name": "support", "key_sha256": _h(SUPPORT_KEY), "allowed_models": ["fast"],
               "monthly_budget_usd": 10_000.0, "requests_per_minute": 100, "tokens_per_minute": 100_000}
    support.update(team_overrides)
    return Settings.model_validate({
        "providers": {n: {"type": "openai", "base_url": "http://unused"} for n in ("p1", "p2", "p3")},
        "routes": {"fast": [{"provider": "p1", "model": "m1"}, {"provider": "p2", "model": "m2"},
                            {"provider": "p3", "model": "m3"}]},
        "prices": {"m1": {"input_per_mtok": 1_000_000, "output_per_mtok": 1_000_000},   # $1 per token: easy maths
                   "m2": {"input_per_mtok": 0, "output_per_mtok": 0}},
        "teams": [support,
                  {"name": "intern", "key_sha256": _h(INTERN_KEY), "allowed_models": [],
                   "monthly_budget_usd": 1.0, "requests_per_minute": 2, "tokens_per_minute": 100_000}],
        "admin_key_sha256": _h(ADMIN_KEY),
        "retry": {"attempts_per_target": 2, "backoff_s": 0},
        "circuit": {"failure_threshold": 2, "cooldown_s": 60},
        "ledger_path": str(tmp_path / "ledger.sqlite3"),
    })


@pytest.fixture
def providers():
    return {"p1": FakeProvider("p1"), "p2": FakeProvider("p2"), "p3": FakeProvider("p3")}


@pytest.fixture
def make_client(tmp_path, providers):
    def _make(**team_overrides) -> httpx.AsyncClient:
        app = create_app(make_settings(tmp_path, **team_overrides), providers=providers)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return _make


def chat(model="fast", stream=False, max_tokens=50, content="hi"):
    return {"model": model, "stream": stream, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": content}]}


def auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}
