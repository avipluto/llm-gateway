"""A fake LLM provider for free local testing.

Speaks both OpenAI's /v1/chat/completions and Anthropic's /v1/messages, and can be
told to misbehave so you can watch the gateway fail over:

    POST /_mock/state {"mode": "ok" | "error" | "slow" | "down", "latency_ms": 300, "error_rate": 0.0}

- ok:    answers after `latency_ms`
- slow:  waits 60 s (longer than the gateway's timeout)
- error: returns HTTP 500 for a fraction `error_rate` of requests (1.0 = all)
- down:  returns HTTP 503 for every request

Run:  python -m mock_provider.server --name mock-openai --port 9001
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

WORDS = ("the gateway routed this request to a mock provider which answers with plain filler text "
         "so you can test budgets limits and failover without paying for real tokens").split()


class MockState(BaseModel):
    mode: str = "ok"
    latency_ms: int = 300
    error_rate: float = 1.0


def _estimate(text: str) -> int:
    return max(1, len(text) // 4)


def create_app(name: str) -> FastAPI:
    app = FastAPI(title=f"mock provider ({name})")
    state = MockState()
    stats = {"requests": 0, "failed": 0}

    @app.get("/_mock/state")
    async def get_state():
        return {"name": name, **state.model_dump(), **stats}

    @app.post("/_mock/state")
    async def set_state(new: MockState):
        nonlocal state
        state = new
        return {"name": name, **state.model_dump()}

    async def misbehave() -> JSONResponse | None:
        stats["requests"] += 1
        if state.mode == "down":
            stats["failed"] += 1
            return JSONResponse({"error": {"message": f"{name} is down (mock)"}}, status_code=503)
        if state.mode == "error" and random.random() < state.error_rate:
            stats["failed"] += 1
            return JSONResponse({"error": {"message": f"{name} internal error (mock)"}}, status_code=500)
        await asyncio.sleep(60 if state.mode == "slow" else state.latency_ms / 1000)
        return None

    def answer(prompt: str, max_tokens: int) -> list[str]:
        n = max(1, min(max_tokens, random.randint(20, 60)))
        snippet = prompt.strip().replace("\n", " ")[:60]
        return [f"[{name}] Re: \"{snippet}\" -"] + [random.choice(WORDS) for _ in range(n - 1)]

    # ---------------- OpenAI format ----------------
    @app.post("/v1/chat/completions")
    async def openai_chat(request: Request):
        if (err := await misbehave()) is not None:
            return err
        body = await request.json()
        prompt = " ".join(str(m.get("content", "")) for m in body.get("messages", []))
        words = answer(prompt, body.get("max_tokens") or 256)
        usage = {"prompt_tokens": _estimate(prompt), "completion_tokens": len(words),
                 "total_tokens": _estimate(prompt) + len(words)}
        cid, model, created = f"chatcmpl-{uuid.uuid4().hex[:12]}", body.get("model", "mock"), int(time.time())

        if not body.get("stream"):
            return {"id": cid, "object": "chat.completion", "created": created, "model": model,
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": " ".join(words)}}],
                    "usage": usage}

        async def sse():
            for i, w in enumerate(words):
                chunk = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                         "choices": [{"index": 0, "delta": {"content": ("" if i == 0 else " ") + w},
                                      "finish_reason": None}]}
                yield f"data: {json.dumps(chunk)}\n\n"
                await asyncio.sleep(0.02)
            done = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {json.dumps(done)}\n\n"
            yield f"data: {json.dumps({**done, 'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream")

    # ---------------- Anthropic format ----------------
    @app.post("/v1/messages")
    async def anthropic_messages(request: Request):
        if (err := await misbehave()) is not None:
            return err
        body = await request.json()
        prompt = (body.get("system") or "") + " " + " ".join(str(m.get("content", "")) for m in body.get("messages", []))
        words = answer(prompt, body.get("max_tokens") or 256)
        mid, model = f"msg_{uuid.uuid4().hex[:12]}", body.get("model", "mock")
        in_tok, out_tok = _estimate(prompt), len(words)

        if not body.get("stream"):
            return {"id": mid, "type": "message", "role": "assistant", "model": model,
                    "content": [{"type": "text", "text": " ".join(words)}],
                    "stop_reason": "end_turn", "usage": {"input_tokens": in_tok, "output_tokens": out_tok}}

        def ev(kind: str, data: dict) -> str:
            return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"

        async def sse():
            yield ev("message_start", {"message": {"id": mid, "type": "message", "role": "assistant", "model": model,
                                                   "content": [], "usage": {"input_tokens": in_tok, "output_tokens": 1}}})
            yield ev("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}})
            for i, w in enumerate(words):
                yield ev("content_block_delta", {"index": 0, "delta": {"type": "text_delta",
                                                                       "text": ("" if i == 0 else " ") + w}})
                await asyncio.sleep(0.02)
            yield ev("content_block_stop", {"index": 0})
            yield ev("message_delta", {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": out_tok}})
            yield ev("message_stop", {})

        return StreamingResponse(sse(), media_type="text/event-stream")

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default=os.environ.get("MOCK_NAME", "mock"))
    parser.add_argument("--host", default=os.environ.get("MOCK_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MOCK_PORT", "9001")))
    parser.add_argument("--serve", default="",
                        help="several mocks in one process, e.g. mock-openai:9001,mock-anthropic:9002 "
                             "(saves memory and start-up time on small hosts)")
    args = parser.parse_args()
    if not args.serve:
        uvicorn.run(create_app(args.name), host=args.host, port=args.port, log_level="warning")
        return

    async def serve_all() -> None:
        servers = []
        for item in args.serve.split(","):
            name, port = item.strip().rsplit(":", 1)
            config = uvicorn.Config(create_app(name), host=args.host, port=int(port), log_level="warning")
            servers.append(uvicorn.Server(config))
        await asyncio.gather(*(s.serve() for s in servers))

    asyncio.run(serve_all())


if __name__ == "__main__":
    main()
