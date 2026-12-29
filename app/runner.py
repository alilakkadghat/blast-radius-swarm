"""Isolated PR verification runner executed by the GitHub App webhook worker."""

from __future__ import annotations

import base64
import logging
import os
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx

from swarm.run import run_swarm
from swarm.schemas import BlackboardState

from .config import RepoSwarmConfig, build_sanitized_env, load_repo_config
from .github_auth import get_installation_token

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PullRequestJob:
    installation_id: int
    repository: str  # "owner/repo"
    clone_url: str  # "https://github.com/owner/repo.git"
    pr_number: int
    base_ref: str
    head_sha: str


def _git_auth_header(token: str) -> str:
    basic = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("utf-8")
    return f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"


def _run_git_authenticated(
    args: list[str],
    token: str,
    cwd: Path | None = None,
) -> None:
    cmd = ["git", "-c", "credential.helper=", "-c", _git_auth_header(token), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")


def _wait_for_health(health_url: str, timeout_s: int) -> None:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(health_url, timeout=2.0)
            if resp.status_code == 200:
                return
            last_err = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(
        f"Target app did not become healthy at {health_url} within {timeout_s}s ({last_err})"
    )


@contextmanager
def managed_target_app(repo_dir: Path, config: RepoSwarmConfig):
    """Build and start the target repository's app using a secret-stripped environment."""
    safe_env = build_sanitized_env()

    if config.build_command:
        logger.info("Running build_command in %s", repo_dir)
        build_proc = subprocess.run(
            config.build_command,
            shell=True,
            cwd=str(repo_dir),
            env=safe_env,
            capture_output=True,
            text=True,
            timeout=config.build_timeout_s,
            check=False,
        )
        if build_proc.returncode != 0:
            raise RuntimeError(
                f"build_command failed (exit {build_proc.returncode}):\n"
                f"--- STDOUT (tail) ---\n{build_proc.stdout[-1200:]}\n"
                f"--- STDERR (tail) ---\n{build_proc.stderr[-1200:]}"
            )

    logger.info("Starting target app: %s", config.start_command)
    popen_kwargs: dict = {
        "shell": True,
        "cwd": str(repo_dir),
        "env": safe_env,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(config.start_command, **popen_kwargs)
    try:
        _wait_for_health(config.health_url, timeout_s=config.startup_timeout_s)
        yield
    finally:
        if os.name != "nt":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name != "nt":
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            proc.wait(timeout=5)


def verify_pull_request(job: PullRequestJob) -> BlackboardState | None:
    """Clone PR repo, boot target app from .blast-radius.yml, run swarm, and comment as [bot]."""
    logger.info(
        "Starting GitHub App verification for %s PR #%d (%s)",
        job.repository,
        job.pr_number,
        job.head_sha[:8],
    )
    installation_token = get_installation_token(job.installation_id)

    with tempfile.TemporaryDirectory(
        prefix=f"blast-radius-pr-{job.pr_number}-",
        ignore_cleanup_errors=True,
    ) as tmp_dir:
        tmp_path = Path(tmp_dir)
        repo_dir = tmp_path / "repo"

        _run_git_authenticated(["clone", "--no-single-branch", job.clone_url, str(repo_dir)], installation_token)
        _run_git_authenticated(["fetch", "origin", job.base_ref, job.head_sha], installation_token, cwd=repo_dir)
        _run_git_authenticated(["checkout", "--detach", job.head_sha], installation_token, cwd=repo_dir)

        try:
            config = load_repo_config(repo_dir)
        except FileNotFoundError as exc:
            logger.warning("Skipping %s PR #%d: %s", job.repository, job.pr_number, exc)
            return None

        state_file = tmp_path / "blackboard" / "state.json"
        artifacts_dir = tmp_path / "artifacts"

        with managed_target_app(repo_dir, config):
            state = run_swarm(
                pr_number=job.pr_number,
                repository=job.repository,
                base_ref=f"origin/{job.base_ref}",
                head_ref="HEAD",
                app_url=config.app_url,
                provider_name=config.provider,
                state_file=state_file,
                artifacts_dir=artifacts_dir,
                dry_run=False,
                auto_start_app=False,
                repo_dir=repo_dir,
                github_token=installation_token,
                auth_config=config.auth.model_dump() if config.auth else None,
            )

        logger.info(
            "Completed %s PR #%d: decision=%s, failures=%d",
            job.repository,
            job.pr_number,
            state.gatekeeper.decision,
            len(state.verification.verified_failures),
        )
        return state
