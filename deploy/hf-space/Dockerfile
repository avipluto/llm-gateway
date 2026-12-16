# One-container image of the whole stack, for a Hugging Face Docker Space.
# Build context is the repository root:
#   docker build -f deploy/hf-space/Dockerfile -t llm-gateway-space .
#   docker run --rm -p 127.0.0.1:7860:7860 -e GW_ADMIN_KEY=choose-a-secret llm-gateway-space
#
# Inside, supervisord runs: Caddy (front door, :7860), the gateway, three mock providers,
# Prometheus, Grafana, Jaeger and a low-rate demo traffic generator.

FROM caddy:2.8-alpine AS caddy
FROM prom/prometheus:v2.55.1 AS prometheus
FROM jaegertracing/all-in-one:1.62.0 AS jaeger
FROM grafana/grafana:11.3.0-ubuntu AS grafana

FROM python:3.11-slim
COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
COPY --from=prometheus /bin/prometheus /usr/local/bin/prometheus
COPY --from=jaeger /go/bin/all-in-one-linux /usr/local/bin/jaeger
COPY --from=grafana /usr/share/grafana /opt/grafana

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY gateway ./gateway
COPY mock_provider ./mock_provider
RUN pip install --no-cache-dir . supervisor
COPY config ./config
COPY scripts ./scripts
COPY observability ./observability
COPY deploy/hf-space ./deploy/hf-space
RUN sed -i 's/\r$//' deploy/hf-space/start.sh && chmod +x deploy/hf-space/start.sh

# Hugging Face runs Spaces as user 1000
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user
EXPOSE 7860
CMD ["/app/deploy/hf-space/start.sh"]
