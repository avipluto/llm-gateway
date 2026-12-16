from __future__ import annotations

import httpx

from ..config import ProviderConfig
from .anthropic import AnthropicProvider
from .base import Provider
from .openai_compat import OpenAICompatProvider

__all__ = ["Provider", "build_provider"]


def build_provider(name: str, cfg: ProviderConfig, client: httpx.AsyncClient) -> Provider:
    cls = AnthropicProvider if cfg.type == "anthropic" else OpenAICompatProvider
    return cls(name, cfg.base_url, cfg.api_key, cfg.timeout_s, client)
