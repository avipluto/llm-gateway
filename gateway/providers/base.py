"""The interface every provider adapter implements."""
from __future__ import annotations

import abc
from typing import AsyncIterator

import httpx

from ..errors import ProviderError
from ..schemas import ChatRequest, Completion, StreamEvent


class Provider(abc.ABC):
    def __init__(self, name: str, base_url: str, api_key: str | None, timeout_s: float,
                 client: httpx.AsyncClient):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        self.client = client

    @abc.abstractmethod
    async def complete(self, req: ChatRequest, model: str, max_tokens: int) -> Completion: ...

    @abc.abstractmethod
    def stream(self, req: ChatRequest, model: str, max_tokens: int) -> AsyncIterator[StreamEvent]: ...

    def _transport_error(self, exc: Exception) -> ProviderError:
        kind = "timeout" if isinstance(exc, httpx.TimeoutException) else "connection error"
        return ProviderError(self.name, f"{kind}: {exc!r}", retryable=True)
