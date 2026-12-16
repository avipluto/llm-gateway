"""OpenAI's Chat Completions API. Ollama serves the same API at /v1, so it reuses this adapter."""
from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from ..errors import ProviderError, provider_error_from_status
from ..schemas import ChatRequest, Completion, StreamEvent, Usage
from .base import Provider


class OpenAICompatProvider(Provider):
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _payload(self, req: ChatRequest, model: str, max_tokens: int, stream: bool) -> dict:
        payload: dict = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in req.messages],
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.top_p is not None:
            payload["top_p"] = req.top_p
        if req.stop_list:
            payload["stop"] = req.stop_list
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    async def complete(self, req: ChatRequest, model: str, max_tokens: int) -> Completion:
        try:
            r = await self.client.post(f"{self.base_url}/chat/completions", headers=self._headers(),
                                       json=self._payload(req, model, max_tokens, False), timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
        if r.status_code >= 400:
            raise provider_error_from_status(self.name, r.status_code, r.text)
        try:
            data = r.json()
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            return Completion(
                text=choice["message"].get("content") or "",
                finish_reason=choice.get("finish_reason") or "stop",
                usage=Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)),
                model=data.get("model", model),
            )
        except (KeyError, IndexError, ValueError) as exc:
            raise ProviderError(self.name, f"unexpected response: {r.text[:200]}") from exc

    async def stream(self, req: ChatRequest, model: str, max_tokens: int) -> AsyncIterator[StreamEvent]:
        try:
            async with self.client.stream("POST", f"{self.base_url}/chat/completions", headers=self._headers(),
                                          json=self._payload(req, model, max_tokens, True),
                                          timeout=self.timeout) as r:
                if r.status_code >= 400:
                    body = (await r.aread()).decode(errors="replace")
                    raise provider_error_from_status(self.name, r.status_code, body)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    obj = json.loads(data)
                    event = StreamEvent()
                    if obj.get("usage"):
                        u = obj["usage"]
                        event.usage = Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
                    for choice in obj.get("choices") or []:
                        event.delta += (choice.get("delta") or {}).get("content") or ""
                        event.finish_reason = choice.get("finish_reason") or event.finish_reason
                    if event.delta or event.finish_reason or event.usage:
                        yield event
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
