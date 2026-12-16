"""Fallback routing with retries and per-provider circuit breakers.

For a model alias the router walks its ordered target list:
  - a provider whose circuit is open is skipped without being called
  - a retryable failure (timeout, connection error, 429, 5xx, 401/403) is retried
    `attempts_per_target` times with backoff, then the router fails over to the next target
  - a non-retryable failure (400/404/422: the request itself is bad) is returned to the caller
For streams, failover is only possible until the first chunk has been sent to the caller.
"""
from __future__ import annotations

import asyncio
import time
from typing import AsyncIterator, Callable

from opentelemetry import trace

from .config import CircuitConfig, RetryConfig, Target
from .errors import GatewayError, ProviderError
from .providers import Provider
from .schemas import Attempt, ChatRequest, Completion, RouteResult, StreamEvent

tracer = trace.get_tracer("gateway.router")


class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (cooldown) -> half-open -> one trial call."""

    def __init__(self, cfg: CircuitConfig, clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self._trial_running = False

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half_open" if self.clock() - self.opened_at >= self.cfg.cooldown_s else "open"

    def allow(self) -> bool:
        state = self.state
        if state == "closed":
            return True
        if state == "half_open" and not self._trial_running:
            self._trial_running = True
            return True
        return False

    def success(self) -> None:
        self.failures, self.opened_at, self._trial_running = 0, None, False

    def failure(self) -> None:
        self.failures += 1
        if self._trial_running or self.failures >= self.cfg.failure_threshold:
            self.opened_at = self.clock()
        self._trial_running = False


class Router:
    def __init__(self, routes: dict[str, list[Target]], providers: dict[str, Provider], retry: RetryConfig,
                 circuit: CircuitConfig, on_attempt: Callable[[Attempt], None] | None = None,
                 on_failover: Callable[[str, str, str], None] | None = None):
        self.routes = routes
        self.providers = providers
        self.retry = retry
        self.breakers = {name: CircuitBreaker(circuit) for name in providers}
        self._on_attempt = on_attempt or (lambda a: None)
        self._on_failover = on_failover or (lambda alias, a, b: None)

    def _record(self, result: RouteResult, attempt: Attempt) -> None:
        result.attempts.append(attempt)
        self._on_attempt(attempt)

    def _fail(self, alias: str, result: RouteResult, last: ProviderError | None) -> GatewayError:
        tried = ", ".join(f"{a.provider}({a.outcome})" for a in result.attempts) or "none"
        return GatewayError(503, "all_providers_failed",
                            f"No provider could serve {alias!r}. Tried: {tried}. Last error: {last}",
                            kind="api_error")

    def _note_failover(self, alias: str, targets: list[Target], i: int) -> None:
        if i + 1 < len(targets):
            self._on_failover(alias, targets[i].provider, targets[i + 1].provider)

    async def complete(self, req: ChatRequest, alias: str, max_tokens: int) -> tuple[Completion, RouteResult]:
        targets = self.routes[alias]
        result = RouteResult(provider="", model="")
        last: ProviderError | None = None
        for i, target in enumerate(targets):
            provider, breaker = self.providers[target.provider], self.breakers[target.provider]
            if not breaker.allow():
                self._record(result, Attempt(target.provider, target.model, "skipped_open_circuit"))
                self._note_failover(alias, targets, i)
                continue
            for attempt_no in range(self.retry.attempts_per_target):
                started = time.perf_counter()
                with tracer.start_as_current_span("provider.attempt") as span:
                    span.set_attributes({"gateway.provider": target.provider, "gateway.model": target.model,
                                         "gateway.attempt": attempt_no + 1})
                    try:
                        completion = await provider.complete(req, target.model, max_tokens)
                    except ProviderError as exc:
                        last = exc
                    except Exception as exc:  # malformed responses etc. count as provider failures
                        last = ProviderError(target.provider, f"unexpected error: {exc!r}")
                    else:
                        breaker.success()
                        span.set_attribute("gateway.outcome", "ok")
                        self._record(result, Attempt(target.provider, target.model, "ok",
                                                     latency_s=time.perf_counter() - started))
                        result.provider, result.model = target.provider, target.model
                        return completion, result
                    span.set_attribute("gateway.outcome", "error")
                    span.record_exception(last)
                self._record(result, Attempt(target.provider, target.model, "error", str(last),
                                             time.perf_counter() - started))
                if not last.retryable:
                    raise GatewayError(400, "upstream_rejected_request", str(last))
                breaker.failure()
                if not breaker.allow():
                    break  # circuit just opened: stop hammering this provider
                if attempt_no + 1 < self.retry.attempts_per_target:
                    await asyncio.sleep(self.retry.backoff_s * (2 ** attempt_no))
            self._note_failover(alias, targets, i)
        raise self._fail(alias, result, last)

    async def stream(self, req: ChatRequest, alias: str, max_tokens: int
                     ) -> tuple[AsyncIterator[StreamEvent], RouteResult]:
        """Opens a stream, failing over until a provider produces its first event."""
        targets = self.routes[alias]
        result = RouteResult(provider="", model="")
        last: ProviderError | None = None
        for i, target in enumerate(targets):
            provider, breaker = self.providers[target.provider], self.breakers[target.provider]
            if not breaker.allow():
                self._record(result, Attempt(target.provider, target.model, "skipped_open_circuit"))
                self._note_failover(alias, targets, i)
                continue
            started = time.perf_counter()
            agen = provider.stream(req, target.model, max_tokens)
            try:
                first = await agen.__anext__()
            except StopAsyncIteration:
                first = StreamEvent(finish_reason="stop")
            except Exception as exc:
                last = exc if isinstance(exc, ProviderError) else ProviderError(target.provider, repr(exc))
                await agen.aclose()
                self._record(result, Attempt(target.provider, target.model, "error", str(last),
                                             time.perf_counter() - started))
                if not last.retryable:
                    raise GatewayError(400, "upstream_rejected_request", str(last))
                breaker.failure()
                self._note_failover(alias, targets, i)
                continue
            result.provider, result.model = target.provider, target.model
            return self._continue(first, agen, breaker, result, target, started), result
        raise self._fail(alias, result, last)

    async def _continue(self, first: StreamEvent, agen: AsyncIterator[StreamEvent], breaker: CircuitBreaker,
                        result: RouteResult, target: Target, started: float) -> AsyncIterator[StreamEvent]:
        try:
            yield first
            async for event in agen:
                yield event
        except Exception as exc:
            breaker.failure()
            self._record(result, Attempt(target.provider, target.model, "error", f"mid-stream: {exc!r}",
                                         time.perf_counter() - started))
            raise
        else:
            breaker.success()
            self._record(result, Attempt(target.provider, target.model, "ok",
                                         latency_s=time.perf_counter() - started))
