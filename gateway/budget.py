"""Pricing, the usage ledger (SQLite) and monthly per-team budgets.

Every finished request is written to the ledger with its real token counts and cost.
The current month's spend per team is kept in memory for the budget check.
Budgets are a soft limit: requests already in flight when a team crosses its budget
still finish, so a team can overshoot by at most those few requests.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import Price, TeamConfig
from .errors import GatewayError
from .schemas import Usage


class Pricing:
    def __init__(self, prices: dict[str, Price]):
        self._prices = prices

    def cost(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        p = self._prices.get(model)
        if p is None:
            return 0.0
        return (prompt_tokens * p.input_per_mtok + completion_tokens * p.output_per_mtok) / 1_000_000


def current_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    month TEXT NOT NULL,
    team TEXT NOT NULL,
    route TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    latency_ms INTEGER NOT NULL,
    failovers INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_month_team ON usage (month, team);
"""


class Ledger:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._lock = asyncio.Lock()
        self._month = current_month()
        self._spend = self._load_spend(self._month)

    def _load_spend(self, month: str) -> dict[str, float]:
        rows = self._db.execute("SELECT team, SUM(cost_usd) FROM usage WHERE month = ? GROUP BY team", (month,))
        return {team: total or 0.0 for team, total in rows}

    def spent(self, team: str) -> float:
        month = current_month()
        if month != self._month:  # new month: budgets start again from zero
            self._month, self._spend = month, self._load_spend(month)
        return self._spend.get(team, 0.0)

    async def record(self, *, team: str, route: str, provider: str, model: str, usage: Usage,
                     cost: float, latency_ms: int, failovers: int) -> float:
        row = (time.time(), self._month, team, route, provider, model, usage.prompt_tokens,
               usage.completion_tokens, cost, latency_ms, failovers)
        async with self._lock:
            await asyncio.to_thread(self._insert, row)
            self.spent(team)
            self._spend[team] = self._spend.get(team, 0.0) + cost
            return self._spend[team]

    def _insert(self, row: tuple) -> None:
        self._db.execute("INSERT INTO usage (ts, month, team, route, provider, model, prompt_tokens, "
                         "completion_tokens, cost_usd, latency_ms, failovers) VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)
        self._db.commit()

    def summary(self, month: str | None = None) -> list[dict]:
        month = month or current_month()
        rows = self._db.execute(
            "SELECT team, provider, model, COUNT(*), SUM(prompt_tokens), SUM(completion_tokens), SUM(cost_usd), "
            "AVG(latency_ms), SUM(failovers) FROM usage WHERE month = ? GROUP BY team, provider, model "
            "ORDER BY team, provider", (month,))
        keys = ("team", "provider", "model", "requests", "prompt_tokens", "completion_tokens", "cost_usd",
                "avg_latency_ms", "failovers")
        return [dict(zip(keys, r)) for r in rows]

    def close(self) -> None:
        self._db.close()


def check_budget(team: TeamConfig, spent: float, estimated_cost: float) -> None:
    if spent + estimated_cost > team.monthly_budget_usd:
        raise GatewayError(
            429, "budget_exceeded",
            f"Team {team.name!r} has used ${spent:.4f} of its ${team.monthly_budget_usd:.2f} monthly budget.",
            kind="insufficient_quota")
