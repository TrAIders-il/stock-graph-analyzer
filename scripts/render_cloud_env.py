#!/usr/bin/env python3
"""Render the .env of a cloud host from the deploy workflow's environment.

Run by .github/workflows/deploy.yml with the GitHub environment's secrets and
variables exported as environment variables; writes the file given as the only
argument with mode 0600. Every value is written single-quoted, which Docker
Compose reads literally (no ``$`` interpolation), so bcrypt hashes and API keys
survive unchanged. Values that cannot be represented that way are refused.

Required: IMAGE_REPOSITORY, DEPLOY_SHA, POSTGRES_PASSWORD (hex), SITE_ADDRESS.
Optional: FINNHUB_KEY, TWELVEDATA_KEY, CADDY_AUTH (none|basic), BASIC_AUTH_USER,
BASIC_AUTH_HASH, AUTH_SESSION_MINUTES, AUTH_MAX_FAILURES, AUTH_LOCKOUT_MINUTES,
AUTH_REMEMBER_HOURS.
Off-host backups (all or none): R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID,
R2_SECRET_ACCESS_KEY, BACKUP_CERT_B64. Optional with them: BACKUP_PING_URL.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

POSTGRES_DB = "stockanalyzer"
POSTGRES_USER = "stockapp"
COMPOSE_FILE = "compose.yaml:compose.cloud.yaml"

_SHA = re.compile(r"[0-9a-f]{40}")
_HEX_PASSWORD = re.compile(r"[0-9a-f]{32,}")
_IMAGE_REPOSITORY = re.compile(r"[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+")
_HOST = re.compile(r"[A-Za-z0-9.-]+")
_OPTIONAL = ("FINNHUB_KEY", "TWELVEDATA_KEY", "AUTH_SESSION_MINUTES",
             "AUTH_MAX_FAILURES", "AUTH_LOCKOUT_MINUTES", "AUTH_REMEMBER_HOURS")
_BACKUP = {
    "R2_ENDPOINT": (re.compile(r"https://[a-z0-9.-]+"), "an https:// URL without a path"),
    "R2_BUCKET": (re.compile(r"[a-z0-9-]+"), "a bucket name"),
    "R2_ACCESS_KEY_ID": (re.compile(r"[A-Za-z0-9]+"), "an R2 access key ID"),
    "R2_SECRET_ACCESS_KEY": (re.compile(r"[A-Za-z0-9]+"), "an R2 secret access key"),
    "BACKUP_CERT_B64": (re.compile(r"[A-Za-z0-9+/]+=*"),
                        "the backup certificate, base64 on one line"),
}
_PING_URL = re.compile(r"https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9_-]+)+")


class EnvError(ValueError):
    pass


def _require(env: dict[str, str], name: str, pattern: re.Pattern[str], hint: str) -> str:
    value = env.get(name, "").strip()
    if not pattern.fullmatch(value):
        raise EnvError(f"{name} must be {hint}")
    return value


def _quote(name: str, value: str) -> str:
    if "'" in value or "\n" in value or "\r" in value:
        raise EnvError(f"{name} must not contain quotes or line breaks")
    return f"{name}='{value}'"


def render(env: dict[str, str]) -> str:
    """Return the .env text for ``env`` (the workflow's environment)."""
    sha = _require(env, "DEPLOY_SHA", _SHA, "a full 40-character commit SHA")
    repository = _require(env, "IMAGE_REPOSITORY", _IMAGE_REPOSITORY,
                          "a lowercase image repository such as ghcr.io/owner/name")
    password = _require(env, "POSTGRES_PASSWORD", _HEX_PASSWORD,
                        "hex, at least 32 characters (openssl rand -hex 32)")
    site = _require(env, "SITE_ADDRESS", _HOST, "a host name such as stock.example.com")
    auth = env.get("CADDY_AUTH", "").strip() or "none"
    if auth not in ("none", "basic"):
        raise EnvError("CADDY_AUTH must be 'none' or 'basic'")

    values: dict[str, str] = {
        "COMPOSE_FILE": COMPOSE_FILE,
        "APP_IMAGE": f"{repository}:{sha}",
        "POSTGRES_DB": POSTGRES_DB,
        "POSTGRES_USER": POSTGRES_USER,
        "POSTGRES_PASSWORD": password,
        "DATABASE_URL": (f"postgresql+psycopg://{POSTGRES_USER}:{password}"
                         f"@db:5432/{POSTGRES_DB}"),
        "SITE_ADDRESS": site,
        "CADDY_AUTH": auth,
    }
    if auth == "basic":
        user = env.get("BASIC_AUTH_USER", "").strip()
        digest = env.get("BASIC_AUTH_HASH", "").strip()
        if not user or not digest.startswith("$2"):
            raise EnvError("CADDY_AUTH=basic needs BASIC_AUTH_USER and a bcrypt "
                           "BASIC_AUTH_HASH (caddy hash-password)")
        values["BASIC_AUTH_USER"] = user
        values["BASIC_AUTH_HASH"] = digest
    for name in _OPTIONAL:
        value = env.get(name, "").strip()
        if value:
            values[name] = value
    if any(env.get(name, "").strip() for name in _BACKUP):
        for name, (pattern, hint) in _BACKUP.items():
            values[name] = _require(env, name, pattern, hint)
    if env.get("BACKUP_PING_URL", "").strip():
        values["BACKUP_PING_URL"] = _require(
            env, "BACKUP_PING_URL", _PING_URL, "an https:// ping URL without a trailing slash")
    lines = ["# Written by .github/workflows/deploy.yml; edits are overwritten."]
    lines += [_quote(name, value) for name, value in values.items()]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: render_cloud_env.py OUTPUT", file=sys.stderr)
        return 2
    try:
        text = render(dict(os.environ))
    except EnvError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    out = Path(argv[1])
    out.touch(mode=0o600, exist_ok=True)
    out.chmod(0o600)
    out.write_text(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
