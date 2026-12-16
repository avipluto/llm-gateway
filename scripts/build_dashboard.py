"""Generates observability/grafana/dashboards/gateway.json. Edit the panels here, then rerun."""
from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "observability" / "grafana" / "dashboards" / "gateway.json"
DS = {"type": "prometheus", "uid": "prometheus"}
_id = 0


def panel(title, kind, exprs, x, y, w, h, *, unit="short", desc="", legend=True, stack=False, overrides=None,
          options=None, mappings=None, thresholds=None, minmax=None):
    global _id
    _id += 1
    targets = [{"datasource": DS, "expr": e, "legendFormat": lf, "refId": chr(65 + i)} for i, (e, lf) in enumerate(exprs)]
    defaults = {"unit": unit}
    if kind == "timeseries":
        defaults["custom"] = {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 15, "showPoints": "never",
                              "stacking": {"mode": "normal" if stack else "none"}}
    if mappings:
        defaults["mappings"] = mappings
    if thresholds:
        defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
    if minmax:
        defaults["min"], defaults["max"] = minmax
    p = {"id": _id, "type": kind, "title": title, "description": desc, "datasource": DS, "targets": targets,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
         "options": options or {}}
    if kind == "timeseries":
        p["options"] = {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": legend},
                        "tooltip": {"mode": "multi", "sort": "desc"}}
    return p


def row(title, y):
    global _id
    _id += 1
    return {"id": _id, "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}}


GREEN, AMBER, RED = "#56A64B", "#F2A53A", "#E0434B"

panels = [
    row("Overview", 0),
    panel("Requests / s", "stat", [("sum(rate(gateway_requests_total[1m]))", "req/s")], 0, 1, 4, 4, unit="reqps"),
    panel("Served OK (5m)", "stat",
          [('sum(rate(gateway_requests_total{status="ok"}[5m])) / '
            'clamp_min(sum(rate(gateway_requests_total{status!="rejected"}[5m])), 1e-9)', "ok")],
          4, 1, 4, 4, unit="percentunit",
          desc="Share of admitted requests that got an answer. Rate-limit/budget refusals are excluded: they are the gateway working.",
          thresholds=[{"color": RED, "value": None}, {"color": AMBER, "value": 0.9}, {"color": GREEN, "value": 0.99}]),
    panel("p95 latency (5m)", "stat",
          [("histogram_quantile(0.95, sum by (le) (rate(gateway_request_duration_seconds_bucket[5m])))", "p95")],
          8, 1, 4, 4, unit="s"),
    panel("Failovers (15m)", "stat", [("sum(increase(gateway_failovers_total[15m]))", "failovers")], 12, 1, 4, 4,
          thresholds=[{"color": GREEN, "value": None}, {"color": AMBER, "value": 1}]),
    panel("Spend this month", "stat", [("sum(gateway_team_spend_usd)", "USD")], 16, 1, 4, 4, unit="currencyUSD",
          options={"reduceOptions": {"calcs": ["lastNotNull"]}}),
    panel("Provider circuit", "stat", [("max by (provider) (gateway_circuit_open)", "{{provider}}")], 20, 1, 4, 4,
          mappings=[{"type": "value", "options": {"0": {"text": "UP", "color": GREEN},
                                                  "1": {"text": "OPEN", "color": RED}}}],
          options={"colorMode": "background", "textMode": "value_and_name"}),

    row("Traffic & teams", 5),
    panel("Requests / s by team", "timeseries", [("sum by (team) (rate(gateway_requests_total[1m]))", "{{team}}")],
          0, 6, 8, 8, unit="reqps"),
    panel("Responses by outcome", "timeseries", [("sum by (status) (rate(gateway_requests_total[1m]))", "{{status}}")],
          8, 6, 8, 8, unit="reqps", stack=True,
          desc="ok = answered; rejected = rate limit / budget / model not allowed; others are upstream failures"),
    panel("Rejected before reaching a provider", "timeseries",
          [("sum by (team, reason) (rate(gateway_rejections_total[1m]))", "{{team}} · {{reason}}")],
          16, 6, 8, 8, unit="reqps"),

    row("Providers & failover", 14),
    panel("Provider calls by outcome", "timeseries",
          [("sum by (provider, outcome) (rate(gateway_provider_attempts_total[1m]))", "{{provider}} · {{outcome}}")],
          0, 15, 8, 8, unit="reqps"),
    panel("Failovers / min", "timeseries",
          [("sum by (from_provider, to_provider) (rate(gateway_failovers_total[1m])) * 60",
            "{{from_provider}} → {{to_provider}}")], 8, 15, 8, 8),
    panel("p95 latency by serving provider", "timeseries",
          [("histogram_quantile(0.95, sum by (le, provider) (rate(gateway_request_duration_seconds_bucket[1m])))",
            "{{provider}}")], 16, 15, 8, 8, unit="s"),

    row("Cost & budgets", 23),
    panel("Budget used", "bargauge",
          [("gateway_team_spend_usd / gateway_team_budget_usd", "{{team}}")], 0, 24, 8, 8, unit="percentunit",
          minmax=(0, 1),
          thresholds=[{"color": GREEN, "value": None}, {"color": AMBER, "value": 0.75}, {"color": RED, "value": 0.95}],
          options={"orientation": "horizontal", "displayMode": "gradient",
                   "reduceOptions": {"calcs": ["lastNotNull"]}}),
    panel("Spend rate by team (USD / hour)", "timeseries",
          [("sum by (team) (rate(gateway_cost_usd_total[5m])) * 3600", "{{team}}")], 8, 24, 8, 8,
          unit="currencyUSD"),
    panel("Tokens / s by provider", "timeseries",
          [("sum by (provider, kind) (rate(gateway_tokens_total[1m]))", "{{provider}} · {{kind}}")],
          16, 24, 8, 8, stack=True),
]

dashboard = {
    "uid": "llm-gateway", "title": "LLM Gateway", "tags": ["llm", "gateway"], "timezone": "browser",
    "schemaVersion": 39, "version": 1, "refresh": "5s", "time": {"from": "now-15m", "to": "now"},
    "panels": panels,
}

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(dashboard, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"wrote {OUT} ({len(panels)} panels)")
