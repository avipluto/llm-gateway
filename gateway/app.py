"""The gateway's HTTP API (OpenAI-compatible) and the request pipeline:

    key -> model allowed? -> rate limits -> budget -> router (failover) -> ledger + metrics
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from .admin import admin_router
from .auth import key_from_request
from .budget import Ledger, Pricing, check_budget
from .config import Settings, TeamConfig
from .errors import GatewayError
from .providers import Provider, build_provider
from .ratelimit import Limiter, MemoryLimiter, RedisLimiter, TeamLimits
from .router import Router
from .schemas import Attempt, ChatRequest, Completion, RouteResult, Usage
from .teams import TeamStore
from .telemetry import Metrics
from .tokens import estimate_prompt, estimate_text

log = logging.getLogger("gateway")
tracer = trace.get_tracer("gateway")


class Gateway:
    """Everything one gateway process needs, built once at startup."""

    def __init__(self, settings: Settings, providers: dict[str, Provider] | None = None,
                 limiter: Limiter | None = None):
        self.settings = settings
        self.metrics = Metrics()
        self.http = httpx.AsyncClient(limits=httpx.Limits(max_connections=200, max_keepalive_connections=50))
        self.providers = providers or {name: build_provider(name, cfg, self.http)
                                       for name, cfg in settings.providers.items()}
        self.redis = None
        if limiter is None and settings.redis_url:
            import redis.asyncio as aioredis
            self.redis = aioredis.from_url(settings.redis_url)
            limiter = RedisLimiter(self.redis)
        self.limits = TeamLimits(limiter or MemoryLimiter(), on_backend_error=self.metrics.limiter_errors.inc)
        self.teams = TeamStore(settings.ledger_path, settings.teams, set(settings.routes))
        self.pricing = Pricing(settings.prices)
        self.ledger = Ledger(settings.ledger_path)
        self.router = Router(settings.routes, self.providers, settings.retry, settings.circuit,
                             on_attempt=self._on_attempt, on_failover=self._on_failover)
        for team in self.teams.all():
            self.on_team_changed(team)

    def on_team_changed(self, team: TeamConfig) -> None:
        self.metrics.budget.labels(team.name).set(team.monthly_budget_usd)
        self.metrics.spend.labels(team.name).set(self.ledger.spent(team.name))

    def team_for(self, request: Request) -> TeamConfig:
        key = key_from_request(request)
        team = self.teams.by_key(key) if key else None
        if team is None:
            raise GatewayError(401, "invalid_api_key", "Missing or invalid API key.", kind="authentication_error")
        if not team.active:
            raise GatewayError(403, "team_disabled", f"Team {team.name!r} is disabled. Ask an admin.",
                               kind="permission_error")
        return team

    def _on_attempt(self, a: Attempt) -> None:
        self.metrics.attempts.labels(a.provider, a.outcome).inc()
        if a.outcome != "skipped_open_circuit":
            self.metrics.attempt_latency.labels(a.provider, a.outcome).observe(a.latency_s)
        self.refresh_circuits()

    def _on_failover(self, alias: str, from_p: str, to_p: str) -> None:
        self.metrics.failovers.labels(alias, from_p, to_p).inc()
        log.warning("failover route=%s %s -> %s", alias, from_p, to_p)

    def refresh_circuits(self) -> None:
        for name, breaker in self.router.breakers.items():
            self.metrics.circuit_open.labels(name).set(1 if breaker.state == "open" else 0)

    async def close(self) -> None:
        await self.http.aclose()
        if self.redis is not None:
            await self.redis.aclose()
        self.ledger.close()
        self.teams.close()

    # ---------------------------------------------------------------- pipeline
    async def admit(self, team: TeamConfig, req: ChatRequest) -> tuple[int, int]:
        """Checks that run before any provider is called. Returns (max_tokens, reserved_tokens)."""
        if req.model not in self.settings.routes:
            raise GatewayError(404, "model_not_found",
                               f"Unknown model {req.model!r}. Available: {sorted(self.settings.routes)}")
        if not team.may_use(req.model):
            self.metrics.rejections.labels(team.name, "model_not_allowed").inc()
            raise GatewayError(403, "model_not_allowed", f"Team {team.name!r} may not use {req.model!r}.",
                               kind="permission_error")
        max_tokens = req.output_limit or self.settings.default_max_tokens
        prompt_est = estimate_prompt(req.messages)
        reserved = prompt_est + max_tokens
        try:
            await self.limits.acquire(team, reserved)
        except GatewayError as exc:
            self.metrics.rejections.labels(team.name, exc.code).inc()
            raise
        # Budget pre-check priced at the route's first choice (usually the one that will answer).
        first = self.settings.routes[req.model][0]
        estimate = self.pricing.cost(first.model, prompt_est, max_tokens)
        try:
            check_budget(team, self.ledger.spent(team.name), estimate)
        except GatewayError:
            self.metrics.rejections.labels(team.name, "budget_exceeded").inc()
            await self.limits.settle(team, reserved, 0)
            raise
        return max_tokens, reserved

    async def account(self, team: TeamConfig, req: ChatRequest, result: RouteResult, usage: Usage,
                      reserved: int, started: float) -> float:
        latency = time.perf_counter() - started
        cost = self.pricing.cost(result.model, usage.prompt_tokens, usage.completion_tokens)
        spent = await self.ledger.record(team=team.name, route=req.model, provider=result.provider,
                                         model=result.model, usage=usage, cost=cost,
                                         latency_ms=int(latency * 1000), failovers=result.failovers)
        await self.limits.settle(team, reserved, usage.total)
        m = self.metrics
        m.requests.labels(team.name, req.model, "ok").inc()
        m.latency.labels(team.name, req.model, result.provider).observe(latency)
        m.tokens.labels(team.name, result.provider, "prompt").inc(usage.prompt_tokens)
        m.tokens.labels(team.name, result.provider, "completion").inc(usage.completion_tokens)
        m.cost.labels(team.name, result.provider).inc(cost)
        m.spend.labels(team.name).set(spent)
        log.info("ok team=%s route=%s provider=%s model=%s tokens=%d+%d cost=$%.6f latency=%.2fs failovers=%d",
                 team.name, req.model, result.provider, result.model, usage.prompt_tokens,
                 usage.completion_tokens, cost, latency, result.failovers)
        return cost


def _completion_body(completion: Completion, req_id: str) -> dict:
    u = completion.usage
    return {
        "id": req_id, "object": "chat.completion", "created": int(time.time()), "model": completion.model,
        "choices": [{"index": 0, "finish_reason": completion.finish_reason,
                     "message": {"role": "assistant", "content": completion.text}}],
        "usage": {"prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens,
                  "total_tokens": u.total},
    }


def _route_headers(result: RouteResult, req_id: str) -> dict[str, str]:
    return {"x-gateway-request-id": req_id, "x-gateway-provider": result.provider,
            "x-gateway-model": result.model, "x-gateway-failovers": str(result.failovers)}


def create_app(settings: Settings, providers: dict[str, Provider] | None = None,
               limiter: Limiter | None = None) -> FastAPI:
    gw = Gateway(settings, providers, limiter)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await gw.close()

    app = FastAPI(title="LLM Gateway", version="0.2.0", lifespan=lifespan)
    app.state.gateway = gw

    @app.exception_handler(GatewayError)
    async def _gateway_error(_request: Request, exc: GatewayError):
        return exc.response()

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        return GatewayError(400, "invalid_request", f"Invalid request: {exc.errors()[:3]}").response()

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics():
        gw.refresh_circuits()
        return Response(generate_latest(gw.metrics.registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/models")
    async def list_models(request: Request):
        team = gw.team_for(request)
        return {"object": "list", "data": [{"id": alias, "object": "model", "owned_by": "llm-gateway"}
                                           for alias in settings.routes if team.may_use(alias)]}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request, body: ChatRequest):
        team = gw.team_for(request)
        req_id = f"chatcmpl-gw-{uuid.uuid4().hex[:16]}"
        started = time.perf_counter()
        span = tracer.start_span("gateway.chat", attributes={
            "gateway.team": team.name, "gateway.route": body.model, "gateway.stream": body.stream,
            "gateway.request_id": req_id})
        reserved = 0
        try:
            with trace.use_span(span, end_on_exit=False):
                max_tokens, reserved = await gw.admit(team, body)
                if body.stream:
                    events, result = await gw.router.stream(body, body.model, max_tokens)
                else:
                    completion, result = await gw.router.complete(body, body.model, max_tokens)
        except GatewayError as exc:
            if exc.code not in ("rate_limit_exceeded", "request_too_large", "budget_exceeded",
                                "model_not_allowed"):
                gw.metrics.requests.labels(team.name, body.model, exc.code).inc()
            else:
                gw.metrics.requests.labels(team.name, body.model, "rejected").inc()
            if reserved:  # admitted but no provider answered: give the reserved tokens back
                await gw.limits.settle(team, reserved, 0)
            span.set_attribute("gateway.error", exc.code)
            span.end()
            raise

        span.set_attributes({"gateway.provider": result.provider, "gateway.model": result.model,
                             "gateway.failovers": result.failovers})
        headers = _route_headers(result, req_id)

        if not body.stream:
            await gw.account(team, body, result, completion.usage, reserved, started)
            span.set_attributes({"gateway.prompt_tokens": completion.usage.prompt_tokens,
                                 "gateway.completion_tokens": completion.usage.completion_tokens})
            span.end()
            return JSONResponse(_completion_body(completion, req_id), headers=headers)

        async def sse():
            try:
                async for part in _sse_body():
                    yield part
            finally:  # also runs if the client disconnects mid-stream
                span.end()

        async def _sse_body():
            text_len, usage, created = 0, None, int(time.time())
            try:
                async for ev in events:
                    if ev.usage:
                        usage = ev.usage
                    text_len += len(ev.delta)
                    if ev.delta or ev.finish_reason:
                        chunk = {"id": req_id, "object": "chat.completion.chunk", "created": created,
                                 "model": result.model,
                                 "choices": [{"index": 0, "delta": {"content": ev.delta} if ev.delta else {},
                                              "finish_reason": ev.finish_reason}]}
                        yield f"data: {json.dumps(chunk)}\n\n"
            except Exception as exc:  # provider died mid-stream: too late to fail over
                gw.metrics.requests.labels(team.name, body.model, "upstream_error_midstream").inc()
                span.record_exception(exc)
                err = {"error": {"message": f"Provider failed mid-stream: {exc}", "type": "api_error",
                                 "code": "upstream_error_midstream"}}
                yield f"data: {json.dumps(err)}\n\n"
                usage = usage or Usage(estimate_prompt(body.messages), estimate_text("x" * text_len))
            if usage is None:  # provider sent no usage: fall back to estimates
                usage = Usage(estimate_prompt(body.messages), estimate_text("x" * text_len) if text_len else 0)
            await gw.account(team, body, result, usage, reserved, started)
            final = {"id": req_id, "object": "chat.completion.chunk", "created": created, "model": result.model,
                     "choices": [], "usage": {"prompt_tokens": usage.prompt_tokens,
                                              "completion_tokens": usage.completion_tokens,
                                              "total_tokens": usage.total}}
            yield f"data: {json.dumps(final)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream", headers=headers)

    app.include_router(admin_router(gw))

    return app
