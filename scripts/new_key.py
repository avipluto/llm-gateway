"""Make a new team API key.  python scripts/new_key.py support

Prints the key (give it to the team, it is shown once) and the hash to put in gateway.yaml.
"""
from __future__ import annotations

import hashlib
import secrets
import sys

team = sys.argv[1] if len(sys.argv) > 1 else "team"
key = f"gw-{team}-{secrets.token_urlsafe(24)}"
print(f"key:        {key}")
print(f"key_sha256: {hashlib.sha256(key.encode()).hexdigest()}")
