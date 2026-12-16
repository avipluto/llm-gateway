"""Load and validate gateway.yaml."""
from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

log = logging.getLogger("gateway.config")
_ENV = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _expand_env(text: str) -> str:
    return _ENV.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), text)


class ProviderConfig(BaseModel):
    type: Literal["openai", "anthropic", "ollama"]
    base_url: str
    api_key: str | None = None
    timeout_s: float = 30.0


class Target(BaseModel):
    provider: str
    model: str


class Price(BaseModel):
    input_per_mtok: float = 0.0
    output_per_mtok: float = 0.0


class TeamConfig(BaseModel):
    name: str
    key_sha256: str
    allowed_models: list[str]
    monthly_budget_usd: float
    requests_per_minute: int
    tokens_per_minute: int
    description: str = ""
    active: bool = True
    key_hint: str = ""

    def may_use(self, alias: str) -> bool:
        return "*" in self.allowed_models or alias in self.allowed_models


class RetryConfig(BaseModel):
    attempts_per_target: int = 1
    backoff_s: float = 0.2


class CircuitConfig(BaseModel):
    failure_threshold: int = 3
    cooldown_s: float = 30.0


class Settings(BaseModel):
    providers: dict[str, ProviderConfig]
    routes: dict[str, list[Target]]
    prices: dict[str, Price] = Field(default_factory=dict)
    teams: list[TeamConfig] = Field(default_factory=list)  # seed teams; the portal adds more at runtime
    admin_key_sha256: str | None = None
    retry: RetryConfig = Field(default_factory=RetryConfig)
    circuit: CircuitConfig = Field(default_factory=CircuitConfig)
    default_max_tokens: int = 512
    redis_url: str | None = None
    ledger_path: str = "data/ledger.sqlite3"

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        for alias, targets in self.routes.items():
            if not targets:
                raise ValueError(f"route {alias!r} has no targets")
            for t in targets:
                if t.provider not in self.providers:
                    raise ValueError(f"route {alias!r} uses unknown provider {t.provider!r}")
        for team in self.teams:
            for alias in team.allowed_models:
                if alias != "*" and alias not in self.routes:
                    raise ValueError(f"team {team.name!r} allows unknown model {alias!r}")
        if not self.redis_url:
            self.redis_url = None
        return self


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    path = Path(path or os.environ.get("GATEWAY_CONFIG", "config/gateway.yaml"))
    raw = yaml.safe_load(_expand_env(path.read_text(encoding="utf-8")))
    settings = Settings.model_validate(raw)
    apply_admin_key_env(settings)
    return settings


def apply_admin_key_env(settings: Settings) -> None:
    """GW_ADMIN_KEY (a secret env var) replaces the admin key from the config file.

    With GW_ADMIN_KEY_REQUIRED=1 (set for public deployments) and no GW_ADMIN_KEY,
    the admin API is switched off, so the public demo admin key never works there.
    """
    key = os.environ.get("GW_ADMIN_KEY", "").strip()
    if key:
        settings.admin_key_sha256 = hashlib.sha256(key.encode()).hexdigest()
    elif os.environ.get("GW_ADMIN_KEY_REQUIRED") == "1":
        settings.admin_key_sha256 = None
        log.warning("GW_ADMIN_KEY is not set: the admin portal and admin API are disabled")
