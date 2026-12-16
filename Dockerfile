FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml README.md ./
COPY gateway ./gateway
COPY mock_provider ./mock_provider
RUN pip install --no-cache-dir .
COPY config ./config
RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app
EXPOSE 8000
CMD ["python", "-m", "gateway"]
