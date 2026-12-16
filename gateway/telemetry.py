"""Prometheus metrics and OpenTelemetry tracing setup."""
from __future__ import annotations

import logging
import os

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

log = logging.getLogger("gateway.telemetry")

LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120)


class Metrics:
    """All gateway metrics, on their own registry (so tests can build many apps)."""

    def __init__(self) -> None:
        r = self.registry = CollectorRegistry()
        self.requests = Counter("gateway_requests_total", "Requests handled, by outcome.",
                                ["team", "route", "status"], registry=r)
        self.latency = Histogram("gateway_request_duration_seconds", "End-to-end request latency.",
                                 ["team", "route", "provider"], buckets=LATENCY_BUCKETS, registry=r)
        self.attempts = Counter("gateway_provider_attempts_total", "Calls to providers, by outcome.",
                                ["provider", "outcome"], registry=r)
        self.attempt_latency = Histogram("gateway_provider_latency_seconds", "Latency of each provider call.",
                                         ["provider", "outcome"], buckets=LATENCY_BUCKETS, registry=r)
        self.failovers = Counter("gateway_failovers_total", "Times a route moved to its next provider.",
                                 ["route", "from_provider", "to_provider"], registry=r)
        self.rejections = Counter("gateway_rejections_total", "Requests refused before reaching a provider.",
                                  ["team", "reason"], registry=r)
        self.tokens = Counter("gateway_tokens_total", "Tokens processed.", ["team", "provider", "kind"], registry=r)
        self.cost = Counter("gateway_cost_usd_total", "Spend in USD.", ["team", "provider"], registry=r)
        self.spend = Gauge("gateway_team_spend_usd", "Spend this month.", ["team"], registry=r)
        self.budget = Gauge("gateway_team_budget_usd", "Monthly budget.", ["team"], registry=r)
        self.circuit_open = Gauge("gateway_circuit_open", "1 while a provider's circuit breaker is open.",
                                  ["provider"], registry=r)
        self.limiter_errors = Counter("gateway_limiter_backend_errors_total",
                                      "Rate-limiter backend failures (requests were allowed).", registry=r)


def setup_tracing(service_name: str = "llm-gateway") -> None:
    """Export traces over OTLP/HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set (e.g. Jaeger on :4318)."""
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        log.info("OTEL_EXPORTER_OTLP_ENDPOINT not set: tracing disabled")
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    log.info("tracing to %s", endpoint)
