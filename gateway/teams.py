"""Team registry, stored in SQLite so the admin portal can add and change teams at runtime.

Teams listed in gateway.yaml are seeds: they are inserted the first time only, after which
the database is the source of truth (edits made in the portal survive restarts).
Keys are never stored, only their SHA-256 hash plus a short hint for display.
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from pathlib import Path

from .auth import hash_key
from .config import TeamConfig
from .errors import GatewayError

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
EDITABLE = {"description", "allowed_models", "monthly_budget_usd", "requests_per_minute", "tokens_per_minute",
            "active"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS teams (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    key_sha256 TEXT NOT NULL UNIQUE,
    key_hint TEXT NOT NULL DEFAULT '',
    allowed_models TEXT NOT NULL,
    monthly_budget_usd REAL NOT NULL,
    requests_per_minute INTEGER NOT NULL,
    tokens_per_minute INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""
_COLS = ("name", "description", "key_sha256", "key_hint", "allowed_models", "monthly_budget_usd",
         "requests_per_minute", "tokens_per_minute", "active", "created_at", "updated_at")


def new_key(team: str) -> str:
    return f"gw-{team}-{secrets.token_urlsafe(24)}"


def _hint(key: str) -> str:
    return f"{key[:len(key) - 28]}…{key[-4:]}"


class TeamStore:
    def __init__(self, path: str, seed: list[TeamConfig], routes: set[str]):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._routes = routes
        self.created_at: dict[str, float] = {}
        now = time.time()
        for t in seed:
            self._db.execute(f"INSERT OR IGNORE INTO teams ({','.join(_COLS)}) VALUES ({','.join('?' * len(_COLS))})",
                             (t.name, t.description, t.key_sha256, t.key_hint or "set in gateway.yaml",
                              json.dumps(t.allowed_models), t.monthly_budget_usd, t.requests_per_minute,
                              t.tokens_per_minute, int(t.active), now, now))
        self._db.commit()
        self._reload()

    def _reload(self) -> None:
        rows = self._db.execute(f"SELECT {','.join(_COLS)} FROM teams ORDER BY created_at, name").fetchall()
        self._by_name: dict[str, TeamConfig] = {}
        for r in rows:
            d = dict(zip(_COLS, r))
            self.created_at[d["name"]] = d.pop("created_at")
            d.pop("updated_at")
            d["allowed_models"] = json.loads(d["allowed_models"])
            d["active"] = bool(d["active"])
            self._by_name[d["name"]] = TeamConfig(**d)
        self._by_hash = {t.key_sha256: t for t in self._by_name.values()}

    # ------------------------------------------------------------ reads
    def by_key(self, key: str) -> TeamConfig | None:
        return self._by_hash.get(hash_key(key))

    def get(self, name: str) -> TeamConfig:
        team = self._by_name.get(name)
        if team is None:
            raise GatewayError(404, "team_not_found", f"No team named {name!r}.")
        return team

    def all(self) -> list[TeamConfig]:
        return list(self._by_name.values())

    # ------------------------------------------------------------ writes
    def _validate(self, fields: dict) -> None:
        unknown = [m for m in fields.get("allowed_models", []) if m != "*" and m not in self._routes]
        if unknown:
            raise GatewayError(400, "invalid_request", f"Unknown models: {unknown}. Available: {sorted(self._routes)}")

    def create(self, *, name: str, description: str, allowed_models: list[str], monthly_budget_usd: float,
               requests_per_minute: int, tokens_per_minute: int) -> tuple[TeamConfig, str]:
        if not NAME_RE.match(name):
            raise GatewayError(400, "invalid_request",
                               "Team name must be 2-32 characters: lowercase letters, digits and dashes.")
        if name in self._by_name:
            raise GatewayError(409, "team_exists", f"A team named {name!r} already exists.")
        self._validate({"allowed_models": allowed_models})
        key, now = new_key(name), time.time()
        self._db.execute(f"INSERT INTO teams ({','.join(_COLS)}) VALUES ({','.join('?' * len(_COLS))})",
                         (name, description, hash_key(key), _hint(key), json.dumps(allowed_models),
                          monthly_budget_usd, requests_per_minute, tokens_per_minute, 1, now, now))
        self._db.commit()
        self._reload()
        return self._by_name[name], key

    def update(self, name: str, **fields) -> TeamConfig:
        self.get(name)
        fields = {k: v for k, v in fields.items() if k in EDITABLE and v is not None}
        if not fields:
            return self.get(name)
        self._validate(fields)
        if "allowed_models" in fields:
            fields["allowed_models"] = json.dumps(fields["allowed_models"])
        if "active" in fields:
            fields["active"] = int(fields["active"])
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._db.execute(f"UPDATE teams SET {sets}, updated_at = ? WHERE name = ?",
                         (*fields.values(), time.time(), name))
        self._db.commit()
        self._reload()
        return self.get(name)

    def rotate_key(self, name: str) -> tuple[TeamConfig, str]:
        self.get(name)
        key = new_key(name)
        self._db.execute("UPDATE teams SET key_sha256 = ?, key_hint = ?, updated_at = ? WHERE name = ?",
                         (hash_key(key), _hint(key), time.time(), name))
        self._db.commit()
        self._reload()
        return self.get(name), key

    def close(self) -> None:
        self._db.close()
