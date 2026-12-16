"""Admin API (behind the admin key) and the admin portal page.

    GET    /admin                         the portal (static page; every API call needs the admin key)
    GET    /admin/api/overview            teams with spend, providers, routes with prices, presets
    POST   /admin/api/teams               register a team -> returns its key once
    PATCH  /admin/api/teams/{name}        change budget / limits / models / description / active
    POST   /admin/api/teams/{name}/rotate-key
    POST   /admin/api/estimate            cost estimate for a usage pattern on a route
    GET    /admin/usage, /admin/providers (kept from v0.1)
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from .auth import require_admin
from .config import TeamConfig
from .errors import GatewayError
from .estimate import PRESETS, EstimateRequest, estimate

if TYPE_CHECKING:
    from .app import Gateway

UI = Path(__file__).parent / "admin_ui" / "index.html"


class TeamCreate(BaseModel):
    name: str
    description: str = Field(default="", max_length=500)
    allowed_models: list[str] = Field(min_length=1)
    monthly_budget_usd: float = Field(ge=0, le=1_000_000)
    requests_per_minute: int = Field(ge=1, le=100_000)
    tokens_per_minute: int = Field(ge=1, le=100_000_000)


class TeamUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    allowed_models: list[str] | None = Field(default=None, min_length=1)
    monthly_budget_usd: float | None = Field(default=None, ge=0, le=1_000_000)
    requests_per_minute: int | None = Field(default=None, ge=1, le=100_000)
    tokens_per_minute: int | None = Field(default=None, ge=1, le=100_000_000)
    active: bool | None = None


def admin_router(gw: "Gateway") -> APIRouter:
    r = APIRouter()
    settings = gw.settings

    def admin(request: Request) -> None:
        require_admin(request, settings.admin_key_sha256)

    def team_view(t: TeamConfig) -> dict:
        spent = gw.ledger.spent(t.name)
        return {"name": t.name, "description": t.description, "allowed_models": t.allowed_models,
                "monthly_budget_usd": t.monthly_budget_usd, "requests_per_minute": t.requests_per_minute,
                "tokens_per_minute": t.tokens_per_minute, "active": t.active, "key_hint": t.key_hint,
                "spent_usd": round(spent, 6),
                "budget_used_pct": round(100 * spent / t.monthly_budget_usd, 2) if t.monthly_budget_usd else None}

    @r.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/admin", status_code=302)

    @r.get("/admin", include_in_schema=False)
    @r.get("/admin/", include_in_schema=False)
    async def portal():
        html = UI.read_text(encoding="utf-8")
        if os.environ.get("GW_OBSERVABILITY", "1") == "0":  # lite deploy: no Grafana/Jaeger/Prometheus to link to
            html = re.sub(r"<!--observability-->.*?<!--/observability-->", "", html, flags=re.S)
        return HTMLResponse(html, headers={"Cache-Control": "no-store",
                                         "Content-Security-Policy": "default-src 'self'; style-src 'self' "
                                         "'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                         # Hugging Face shows a Space inside an iframe on huggingface.co
                                         "frame-ancestors 'self' https://huggingface.co"})

    @r.get("/admin/api/overview")
    async def overview(request: Request):
        admin(request)
        return {
            "teams": [team_view(t) for t in gw.teams.all()],
            "routes": {alias: [{"provider": t.provider, "model": t.model,
                                "price": settings.prices[t.model].model_dump() if t.model in settings.prices else None}
                               for t in targets] for alias, targets in settings.routes.items()},
            "providers": {name: {"type": settings.providers[name].type, "circuit": b.state}
                          for name, b in gw.router.breakers.items()},
            "presets": PRESETS,
            "breakdown": gw.ledger.summary(),
        }

    @r.post("/admin/api/teams", status_code=201)
    async def create_team(request: Request, body: TeamCreate):
        admin(request)
        team, key = gw.teams.create(**body.model_dump())
        gw.on_team_changed(team)
        return {"team": team_view(team), "api_key": key}

    @r.patch("/admin/api/teams/{name}")
    async def update_team(request: Request, name: str, body: TeamUpdate):
        admin(request)
        team = gw.teams.update(name, **body.model_dump(exclude_none=True))
        gw.on_team_changed(team)
        return {"team": team_view(team)}

    @r.post("/admin/api/teams/{name}/rotate-key")
    async def rotate_key(request: Request, name: str):
        admin(request)
        team, key = gw.teams.rotate_key(name)
        return {"team": team_view(team), "api_key": key}

    @r.post("/admin/api/estimate")
    async def estimate_cost(request: Request, body: EstimateRequest):
        admin(request)
        if body.route not in settings.routes:
            raise GatewayError(404, "model_not_found", f"Unknown model {body.route!r}.")
        return estimate(body, settings.routes[body.route], gw.pricing)

    # v0.1 endpoints, kept for scripts
    @r.get("/admin/usage")
    async def usage(request: Request, month: str | None = None):
        admin(request)
        teams = [{"team": t["name"], "spent_usd": t["spent_usd"], "budget_usd": t["monthly_budget_usd"],
                  "budget_used_pct": t["budget_used_pct"]} for t in map(team_view, gw.teams.all())]
        return {"teams": teams, "breakdown": gw.ledger.summary(month)}

    @r.get("/admin/providers")
    async def providers(request: Request):
        admin(request)
        return {name: {"type": settings.providers[name].type, "circuit": b.state, "consecutive_failures": b.failures}
                for name, b in gw.router.breakers.items()}

    return r
