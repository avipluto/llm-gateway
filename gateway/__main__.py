"""Run the gateway:  python -m gateway   (GATEWAY_HOST / GATEWAY_PORT / GATEWAY_CONFIG)."""
from __future__ import annotations

import logging
import os

import uvicorn

from .app import create_app
from .config import load_settings
from .telemetry import setup_tracing


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    setup_tracing()
    app = create_app(load_settings())
    uvicorn.run(app, host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
                port=int(os.environ.get("GATEWAY_PORT", "8000")), log_level="warning")


if __name__ == "__main__":
    main()
