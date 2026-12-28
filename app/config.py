"""Per-repository `.blast-radius.yml` configuration loader and secret-safe env builder."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

CONFIG_FILENAMES = (".blast-radius.yml", ".blast-radius.yaml")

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


class RepoSwarmConfig(BaseModel):
    """Schema for `.blast-radius.yml` in any repository where the GitHub App is installed."""

    build_command: str | None = None
    start_command: str
    health_url: str = "http://127.0.0.1:8000/health"
    app_url: str = "http://127.0.0.1:8000"
    provider: str = "gemini"
    startup_timeout_s: int = Field(default=30, ge=5, le=300)
    build_timeout_s: int = Field(default=180, ge=10, le=900)


def load_repo_config(repo_dir: str | Path) -> RepoSwarmConfig:
    """Load and validate `.blast-radius.yml` from a checked-out repository."""
    root = Path(repo_dir)
    for name in CONFIG_FILENAMES:
        candidate = root / name
        if candidate.is_file():
            raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError(f"{name} must contain a YAML mapping at the top level.")
            return RepoSwarmConfig.model_validate(raw)

    raise FileNotFoundError(
        f"No .blast-radius.yml found in {root}. "
        "Add a .blast-radius.yml file to configure how Blast Radius PR Swarm starts this app."
    )


def build_sanitized_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the process environment with orchestrator secrets stripped."""
    source = os.environ if base_env is None else base_env
    return {k: v for k, v in source.items() if k not in SENSITIVE_ENV_KEYS}
