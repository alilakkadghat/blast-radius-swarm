"""Per-repository `.blast-radius.yml` configuration loader and secret-safe env builder."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

CONFIG_FILENAMES = (".blast-radius.yml", ".blast-radius.yaml")
ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# Secrets that must NEVER leak into untrusted target-repo build/start subprocesses.
SENSITIVE_ENV_KEYS = frozenset(
    {
        "GEMINI_API_KEY",
        "IRYS_API_KEY",
        "GITHUB_TOKEN",
        "GITHUB_APP_ID",
        "GITHUB_PRIVATE_KEY",
        "GITHUB_PRIVATE_KEY_PATH",
        "GITHUB_WEBHOOK_SECRET",
    }
)


class AuthCookie(BaseModel):
    name: str
    value: str
    url: str | None = None
    domain: str | None = None
    path: str = "/"


class AuthStep(BaseModel):
    action: Literal["goto", "fill", "click", "wait_for_network_idle", "wait"]
    target: str | None = None
    selector: str | None = None
    value: str | None = None
    timeout_ms: int = 5000


class AuthConfig(BaseModel):
    """Optional pre-verification authentication config for protected routes."""

    headers: dict[str, str] = Field(default_factory=dict)
    cookies: list[AuthCookie] = Field(default_factory=list)
    login_api_url: str | None = None
    login_method: Literal["POST", "PUT"] = "POST"
    login_body: dict[str, Any] = Field(default_factory=dict)
    login_url: str | None = None
    steps: list[AuthStep] = Field(default_factory=list)


class RepoSwarmConfig(BaseModel):
    """Schema for `.blast-radius.yml` in any repository where the GitHub App is installed."""

    build_command: str | None = None
    start_command: str
    health_url: str = "http://127.0.0.1:8000/health"
    app_url: str = "http://127.0.0.1:8000"
    provider: str = "gemini"
    startup_timeout_s: int = Field(default=30, ge=5, le=300)
    build_timeout_s: int = Field(default=180, ge=10, le=900)
    auth: AuthConfig | None = None


def _expand_safe_env_vars(obj: Any, safe_env: dict[str, str]) -> Any:
    """Recursively expand `${VAR}` placeholders using only non-orchestrator env vars."""
    if isinstance(obj, str):
        return ENV_VAR_RE.sub(lambda m: safe_env.get(m.group(1), m.group(0)), obj)
    if isinstance(obj, list):
        return [_expand_safe_env_vars(item, safe_env) for item in obj]
    if isinstance(obj, dict):
        return {k: _expand_safe_env_vars(v, safe_env) for k, v in obj.items()}
    return obj


def load_repo_config(repo_dir: str | Path) -> RepoSwarmConfig:
    """Load and validate `.blast-radius.yml` from a checked-out repository."""
    root = Path(repo_dir)
    safe_env = build_sanitized_env()
    for name in CONFIG_FILENAMES:
        candidate = root / name
        if candidate.is_file():
            raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError(f"{name} must contain a YAML mapping at the top level.")
            if "auth" in raw and raw["auth"] is not None:
                raw["auth"] = _expand_safe_env_vars(raw["auth"], safe_env)
            return RepoSwarmConfig.model_validate(raw)

    raise FileNotFoundError(
        f"No .blast-radius.yml found in {root}. "
        "Add a .blast-radius.yml file to configure how Blast Radius PR Swarm starts this app."
    )


def build_sanitized_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the process environment with orchestrator secrets stripped."""
    source = os.environ if base_env is None else base_env
    return {k: v for k, v in source.items() if k not in SENSITIVE_ENV_KEYS}
