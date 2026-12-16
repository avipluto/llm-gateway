"""Cost estimator: "what will this project cost per month on model X?"

A team describes its usage (requests per day and typical prompt/answer sizes, or picks a
use-case preset) and gets the monthly cost for every model in the route, plus a suggested
budget and rate limits. These are planning numbers; the gateway bills the real token counts.
"""
from __future__ import annotations

import math

from pydantic import BaseModel, Field

from .budget import Pricing
from .config import Target

# Typical sizes per request. Rough starting points, meant to be edited.
PRESETS: dict[str, dict] = {
    "chatbot": {"label": "Customer chatbot", "prompt_tokens": 800, "output_tokens": 200,
                "note": "system prompt plus a few turns of history"},
    "summarizer": {"label": "Document summarizer", "prompt_tokens": 3000, "output_tokens": 300,
                   "note": "a few pages in, one paragraph out"},
    "rag_search": {"label": "Search / Q&A over documents (RAG)", "prompt_tokens": 2500, "output_tokens": 250,
                   "note": "question plus about 5 retrieved chunks"},
    "classifier": {"label": "Classification / tagging", "prompt_tokens": 300, "output_tokens": 10,
                   "note": "short text in, one label out"},
    "content": {"label": "Content generation", "prompt_tokens": 400, "output_tokens": 800,
                "note": "short brief in, long draft out"},
    "coding": {"label": "Coding assistant", "prompt_tokens": 4000, "output_tokens": 600,
               "note": "file context in, code out"},
}

WORK_HOURS_PER_DAY = 8      # traffic is assumed to arrive during working hours...
PEAK_FACTOR = 3             # ...with peaks about 3x the average rate
BUDGET_HEADROOM = 1.25      # suggested budget = expected cost + 25 %


class EstimateRequest(BaseModel):
    route: str
    requests_per_day: int = Field(ge=1, le=10_000_000)
    prompt_tokens: int = Field(ge=1, le=2_000_000)
    output_tokens: int = Field(ge=1, le=200_000)
    days_per_month: int = Field(default=30, ge=1, le=31)


def _round_up_nice(x: float) -> float:
    """Round a budget up to a figure people would actually type: 0.37 -> 0.4, 1012 -> 1200, 240 -> 250."""
    if x <= 0:
        return 0.0
    magnitude = 10 ** math.floor(math.log10(x))
    for step in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8, 10):
        if x <= step * magnitude:
            return round(step * magnitude, 2)
    return round(10 * magnitude, 2)


def estimate(req: EstimateRequest, targets: list[Target], pricing: Pricing) -> dict:
    monthly_requests = req.requests_per_day * req.days_per_month
    per_model = []
    for i, t in enumerate(targets):
        per_request = pricing.cost(t.model, req.prompt_tokens, req.output_tokens)
        per_model.append({
            "position": "primary" if i == 0 else f"fallback {i}",
            "provider": t.provider, "model": t.model,
            "cost_per_request_usd": round(per_request, 6),
            "cost_per_month_usd": round(per_request * monthly_requests, 2),
        })
    primary = per_model[0]["cost_per_month_usd"]
    worst = max(m["cost_per_month_usd"] for m in per_model)

    avg_rpm = req.requests_per_day / (WORK_HOURS_PER_DAY * 60)
    rpm = max(10, math.ceil(avg_rpm * PEAK_FACTOR))
    tpm = rpm * (req.prompt_tokens + req.output_tokens)
    return {
        "route": req.route,
        "monthly_requests": monthly_requests,
        "monthly_tokens": monthly_requests * (req.prompt_tokens + req.output_tokens),
        "models": per_model,
        "expected_monthly_usd": primary,
        "worst_case_monthly_usd": worst,
        "suggested": {
            "monthly_budget_usd": _round_up_nice(primary * BUDGET_HEADROOM) if primary else 0.0,
            "requests_per_minute": rpm,
            "tokens_per_minute": tpm,
        },
        "assumptions": [
            f"{req.days_per_month} days a month; traffic spread over {WORK_HOURS_PER_DAY} working hours a day "
            f"with peaks {PEAK_FACTOR}x the average",
            "expected cost assumes the primary model answers; the worst case assumes the most expensive "
            "model in the route answers everything (for example during a long outage)",
            f"suggested budget = expected cost + {round((BUDGET_HEADROOM - 1) * 100)} %, rounded up",
            "prices come from gateway.yaml; models without a price (such as local Ollama) count as $0",
        ],
    }
