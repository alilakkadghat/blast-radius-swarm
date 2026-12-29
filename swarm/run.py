"""Main CLI orchestrator for Blast Radius PR Swarm."""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

from .blackboard import BlackboardStore
from .gatekeeper import run_gatekeeper
from .git_utils import get_git_diff
from .mapper import run_mapper
from .providers import LLMProvider, create_provider
from .schemas import BlackboardState
from .verifier import run_verifier

logger = logging.getLogger("blast_radius_swarm")


def _wait_for_health(app_url: str, timeout_s: float = 15.0) -> None:
    health_url = f"{app_url.rstrip('/')}/health"
    deadline = time.monotonic() + timeout_s
    last_error = ""
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(health_url, timeout=1.5)
            if resp.status_code == 200:
                return
            last_error = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.25)
    raise RuntimeError(
        f"Sample app failed to become healthy at {health_url} within {timeout_s}s ({last_error})"
    )


@contextmanager
def managed_sample_app(app_url: str, repo_dir: Path, enabled: bool):
    """Optionally start uvicorn for sample-app/backend/main.py and tear it down cleanly."""
    if not enabled:
        yield
        return

    parsed = urlparse(app_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8000
    sample_app_dir = repo_dir / "sample-app"

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "backend.main:app",
        "--app-dir",
        str(sample_app_dir),
        "--host",
        host,
        "--port",
        str(port),
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(repo_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_health(app_url, timeout_s=15.0)
        yield
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def run_swarm(
    *,
    pr_number: int,
    repository: str,
    base_ref: str,
    head_ref: str = "HEAD",
    app_url: str = "http://127.0.0.1:8000",
    provider_name: str = "gemini",
    state_file: str | Path = ".blackboard/state.json",
    artifacts_dir: str | Path = "artifacts",
    dry_run: bool = False,
    auto_start_app: bool = False,
    repo_dir: str | Path = ".",
    diff_file: str | Path | None = None,
    provider: LLMProvider | None = None,
    github_token: str | None = None,
    auth_config: dict | None = None,
) -> BlackboardState:
    """Execute the full 3-agent Blast Radius PR Swarm pipeline."""
    repo_path = Path(repo_dir).resolve()
    store = BlackboardStore(state_file)
    active_provider = provider or create_provider(provider_name)

    diff_metadata = get_git_diff(
        base_ref=base_ref,
        head_ref=head_ref,
        repo_dir=repo_path,
        diff_file=diff_file,
    )

    store.initialize(
        pr_number=pr_number,
        repository=repository,
        base_ref=base_ref,
        head_ref=head_ref,
        provider=active_provider.name,
        diff_metadata=diff_metadata,
    )

    try:
        # Agent 1: Blast-Radius Mapper
        mapped_state = run_mapper(store=store, provider=active_provider, repo_dir=repo_path)

        # Agent 2: Headless Browser Verifier (only start app if routes need verification)
        needs_browser = bool(mapped_state.blast_radius.affected_routes)
        with managed_sample_app(
            app_url=app_url,
            repo_dir=repo_path,
            enabled=auto_start_app and needs_browser,
        ):
            run_verifier(
                store=store,
                app_url=app_url,
                artifacts_dir=artifacts_dir,
                auth_config=auth_config,
            )

        # Agent 3: Zero-Noise Gatekeeper Reporter
        final_state = run_gatekeeper(
            store=store,
            provider=active_provider,
            dry_run=dry_run,
            github_token=github_token,
        )
        return final_state
    except Exception as exc:
        if store.exists():
            store.transition(
                agent="orchestrator",
                to_status="failed",
                note=f"Pipeline failed: {exc}",
            )
        raise


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m swarm.run",
        description="Blast Radius PR Swarm — Noise-free runtime PR verification",
    )
    parser.add_argument("--pr", type=int, default=1, help="Pull request number")
    parser.add_argument("--repo", default="owner/blast-radius-swarm", help="GitHub owner/repo")
    parser.add_argument("--base-ref", default="origin/main", help="Git base ref (or WORKTREE)")
    parser.add_argument("--head-ref", default="HEAD", help="Git head ref")
    parser.add_argument(
        "--diff-file",
        default=None,
        help="Optional path to a unified diff/patch file instead of querying git refs",
    )
    parser.add_argument(
        "--app-url",
        default="http://127.0.0.1:8000",
        help="Base URL where the running web app is served",
    )
    parser.add_argument(
        "--provider",
        default="gemini",
        choices=["gemini", "irys", "heuristic"],
        help="LLM provider backend (default: gemini)",
    )
    parser.add_argument(
        "--state-file",
        default=".blackboard/state.json",
        help="Path to plain-JSON blackboard state file",
    )
    parser.add_argument(
        "--artifacts-dir",
        default="artifacts",
        help="Directory for Playwright failure screenshots and traces",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip posting/updating GitHub PR comments; print comment Markdown to stdout",
    )
    parser.add_argument(
        "--auto-start-app",
        action="store_true",
        help="Automatically boot sample-app FastAPI server, wait for /health, and tear down on exit",
    )
    parser.add_argument(
        "--fail-on-bug",
        action="store_true",
        help="Exit with status code 1 when verified runtime regressions are found",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_arg_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s [%(name)s] %(message)s",
    )

    state = run_swarm(
        pr_number=args.pr,
        repository=args.repo,
        base_ref=args.base_ref,
        head_ref=args.head_ref,
        app_url=args.app_url,
        provider_name=args.provider,
        state_file=args.state_file,
        artifacts_dir=args.artifacts_dir,
        dry_run=args.dry_run,
        auto_start_app=args.auto_start_app,
        diff_file=args.diff_file,
    )

    if state.gatekeeper.decision == "silent":
        print("All affected routes verified clean. Staying silent.")
        return 0

    print(
        f"Verified {len(state.verification.verified_failures)} runtime failure(s) "
        f"across {state.verification.routes_tested} route(s)."
    )
    if args.dry_run and state.gatekeeper.comment_markdown:
        print("\n--- DRY-RUN PR COMMENT ---")
        print(state.gatekeeper.comment_markdown)
        print("--- END PR COMMENT ---")
    elif state.gatekeeper.comment_url:
        print(f"PR comment updated: {state.gatekeeper.comment_url}")

    return 1 if args.fail_on_bug else 0


if __name__ == "__main__":
    raise SystemExit(main())
