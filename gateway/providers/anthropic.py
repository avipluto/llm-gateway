"""Anthropic's Messages API, translated to and from the OpenAI format."""
from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from ..errors import ProviderError, provider_error_from_status
from ..schemas import ChatRequest, Completion, StreamEvent, Usage
from .base import Provider

API_VERSION = "2023-06-01"
_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls"}


def to_anthropic(req: ChatRequest, model: str, max_tokens: int, stream: bool) -> dict:
    """OpenAI messages -> Anthropic: system prompts move to `system`, same-role turns are merged."""
    system = "\n\n".join(m.content for m in req.messages if m.role in ("system", "developer"))
    messages: list[dict] = []
    for m in req.messages:
        if m.role in ("system", "developer"):
            continue
        if messages and messages[-1]["role"] == m.role:
            messages[-1]["content"] += "\n\n" + m.content
        else:
            messages.append({"role": m.role, "content": m.content})
    payload: dict = {"model": model, "max_tokens": max_tokens, "messages": messages, "stream": stream}
    if system:
        payload["system"] = system
    if req.temperature is not None:
        payload["temperature"] = min(req.temperature, 1.0)  # Anthropic's range is 0..1
    if req.top_p is not None:
        payload["top_p"] = req.top_p
    if req.stop_list:
        payload["stop_sequences"] = req.stop_list
    return payload


class AnthropicProvider(Provider):
    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key or "", "anthropic-version": API_VERSION}

    async def complete(self, req: ChatRequest, model: str, max_tokens: int) -> Completion:
        try:
            r = await self.client.post(f"{self.base_url}/v1/messages", headers=self._headers(),
                                       json=to_anthropic(req, model, max_tokens, False), timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
        if r.status_code >= 400:
            raise provider_error_from_status(self.name, r.status_code, r.text)
        try:
            data = r.json()
            text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
            usage = data.get("usage") or {}
            return Completion(
                text=text,
                finish_reason=_FINISH.get(data.get("stop_reason") or "", "stop"),
                usage=Usage(usage.get("input_tokens", 0), usage.get("output_tokens", 0)),
                model=data.get("model", model),
            )
        except (KeyError, ValueError) as exc:
            raise ProviderError(self.name, f"unexpected response: {r.text[:200]}") from exc

    async def stream(self, req: ChatRequest, model: str, max_tokens: int) -> AsyncIterator[StreamEvent]:
        usage = Usage()
        try:
            async with self.client.stream("POST", f"{self.base_url}/v1/messages", headers=self._headers(),
                                          json=to_anthropic(req, model, max_tokens, True),
                                          timeout=self.timeout) as r:
                if r.status_code >= 400:
                    body = (await r.aread()).decode(errors="replace")
                    raise provider_error_from_status(self.name, r.status_code, body)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    obj = json.loads(line[5:].strip())
                    kind = obj.get("type")
                    if kind == "message_start":
                        usage.prompt_tokens = obj["message"].get("usage", {}).get("input_tokens", 0)
                    elif kind == "content_block_delta" and obj["delta"].get("type") == "text_delta":
                        yield StreamEvent(delta=obj["delta"].get("text", ""))
                    elif kind == "message_delta":
                        usage.completion_tokens = (obj.get("usage") or {}).get("output_tokens", 0)
                        reason = _FINISH.get((obj.get("delta") or {}).get("stop_reason") or "", "stop")
                        yield StreamEvent(finish_reason=reason, usage=usage)
                    elif kind == "error":
                        raise ProviderError(self.name, f"stream error: {obj.get('error')}")
                    elif kind == "message_stop":
                        break
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
