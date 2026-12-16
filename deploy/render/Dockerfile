# Lite image for Render's free web service (512 MB RAM, 0.1 CPU): the gateway, the admin
# portal and three mock providers. No Grafana/Prometheus/Jaeger, which need more memory.
# Build context is the repository root:
#   docker build -f deploy/render/Dockerfile -t llm-gateway-lite .
#   docker run --rm -p 127.0.0.1:10000:10000 -e GW_ADMIN_KEY=choose-a-secret llm-gateway-lite

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY gateway ./gateway
COPY mock_provider ./mock_provider
RUN pip install --no-cache-dir . supervisor
COPY config ./config
COPY deploy/render ./deploy/render
RUN python -m compileall -q /app/gateway /app/mock_provider && sed -i 's/\r$//' deploy/render/start.sh && chmod +x deploy/render/start.sh \
    && useradd -m -u 1000 app
USER app
EXPOSE 10000
CMD ["/app/deploy/render/start.sh"]
