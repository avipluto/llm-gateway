"""Token-bucket rate limiting.

Each team has two buckets:
  requests: holds `requests_per_minute`, refills at rpm/60 per second, each request costs 1
  tokens:   holds `tokens_per_minute`,   refills at tpm/60 per second, each request costs its
            estimated tokens up front; the unused part is refunded once the real count is known

A full bucket allows a short burst; the refill rate caps the long-run average.
MemoryLimiter works for one gateway process. RedisLimiter shares buckets between many
gateway replicas, using a Lua script so check-and-take is one atomic step.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import Protocol

from .config import TeamConfig
from .errors import GatewayError

log = logging.getLogger("gateway.ratelimit")


@dataclass
class Decision:
    allowed: bool
    remaining: float
    retry_after_s: float  # math.inf = this request can never fit in the bucket


class Limiter(Protocol):
    async def take(self, key: str, cost: float, capacity: float, refill_per_s: float) -> Decision: ...


class MemoryLimiter:
    def __init__(self, clock=time.monotonic):
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = asyncio.Lock()
        self._clock = clock

    async def take(self, key: str, cost: float, capacity: float, refill_per_s: float) -> Decision:
        async with self._lock:
            now = self._clock()
            tokens, last = self._buckets.get(key, (capacity, now))
            tokens = min(capacity, tokens + (now - last) * refill_per_s)
            if cost > capacity:
                self._buckets[key] = (tokens, now)
                return Decision(False, tokens, math.inf)
            if tokens >= cost:
                tokens = min(capacity, tokens - cost)  # min() also caps refunds (negative cost)
                self._buckets[key] = (tokens, now)
                return Decision(True, tokens, 0.0)
            self._buckets[key] = (tokens, now)
            return Decision(False, tokens, (cost - tokens) / refill_per_s)


_LUA = """
local cost = tonumber(ARGV[1])
local cap = tonumber(ARGV[2])
local rate = tonumber(ARGV[3])
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])
if tokens == nil then tokens = cap; ts = now end
tokens = math.min(cap, tokens + (now - ts) * rate)
local allowed = 0
local retry = 0
if cost > cap then
  retry = -1
elseif tokens >= cost then
  tokens = math.min(cap, tokens - cost)
  allowed = 1
else
  retry = (cost - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) * 2 + 1)
return {allowed, tostring(tokens), tostring(retry)}
"""


class RedisLimiter:
    def __init__(self, redis_client):
        self._redis = redis_client
        self._script = redis_client.register_script(_LUA)

    async def take(self, key: str, cost: float, capacity: float, refill_per_s: float) -> Decision:
        allowed, remaining, retry = await self._script(keys=[f"gw:bucket:{key}"],
                                                       args=[cost, capacity, refill_per_s])
        retry_s = float(retry)
        return Decision(bool(int(allowed)), float(remaining), math.inf if retry_s < 0 else retry_s)


class TeamLimits:
    """Applies a team's request and token buckets."""

    def __init__(self, limiter: Limiter, on_backend_error=None):
        self.limiter = limiter
        self._on_backend_error = on_backend_error or (lambda: None)

    async def _take(self, key: str, cost: float, per_minute: int) -> Decision:
        try:
            return await self.limiter.take(key, cost, per_minute, per_minute / 60)
        except Exception:  # Redis down: fail open so an outage of the limiter is not an outage of AI.
            log.exception("rate limiter backend failed; allowing request")
            self._on_backend_error()
            return Decision(True, 0, 0)

    async def acquire(self, team: TeamConfig, est_tokens: int) -> None:
        req = await self._take(f"{team.name}:requests", 1, team.requests_per_minute)
        if not req.allowed:
            raise _limited(team, "requests_per_minute", req)
        tok = await self._take(f"{team.name}:tokens", est_tokens, team.tokens_per_minute)
        if not tok.allowed:
            await self._take(f"{team.name}:requests", -1, team.requests_per_minute)  # give the request back
            raise _limited(team, "tokens_per_minute", tok)

    async def settle(self, team: TeamConfig, reserved: int, actual: int) -> None:
        """Refund (or charge) the difference between the reservation and the real token count."""
        if reserved != actual:
            await self._take(f"{team.name}:tokens", actual - reserved, team.tokens_per_minute)


def _limited(team: TeamConfig, which: str, d: Decision) -> GatewayError:
    if math.isinf(d.retry_after_s):
        return GatewayError(429, "request_too_large",
                            f"Request is larger than team {team.name!r}'s {which} limit; lower max_tokens.",
                            kind="rate_limit_error")
    retry = max(1, math.ceil(d.retry_after_s))
    err = GatewayError(429, "rate_limit_exceeded",
                       f"Team {team.name!r} exceeded its {which} limit. Retry in {retry}s.",
                       kind="rate_limit_error", headers={"Retry-After": str(retry)})
    err.limit = which  # type: ignore[attr-defined]
    return err
