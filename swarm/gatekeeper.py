"""Agent 3: Zero-Noise Gatekeeper & GitHub PR Commenter.

Enforces the Silence by Default invariant:
- 0 verified failures -> decision="silent", 0 GitHub API calls, exit 0.
- >=1 verified failure -> synthesize root cause + minimal unified diff via LLM,
  and post or update a single deduplicated PR comment marked with
  <!-- blast-radius-swarm-comment -->.
"""

from __future__ import annotations

import json
import logging
import os

import httpx

from .blackboard import BlackboardStore
from .providers import LLMProvider
from .schemas import (
    BlackboardState,
    GatekeeperAnalysis,
    GatekeeperResult,
    VerifiedFailure,
)

logger = logging.getLogger(__name__)

COMMENT_MARKER = "<!-- blast-radius-swarm-comment -->"

GATEKEEPER_SYSTEM_PROMPT = """You are Agent 3 (Gatekeeper Reporter) in a noise-free PR verification swarm.
A headless Chromium browser has ALREADY captured one or more reproducible runtime failures caused by this PR.

Your job is to inspect the PR git diff and the verified Playwright failure payload, then produce:
1. `summary`: 1-sentence executive summary of the verified regression.
2. `root_cause`: Clear technical explanation tying the runtime error directly to the offending file/change in the PR diff.
3. `offending_file`: Exact path of the file in the PR diff that caused the break.
4. `suggested_patch`: Complete, minimal unified diff snippet (without backticks) that fixes the regression cleanly. Review EVERY destructive or breaking statement in the PR diff (dropped views, columns, constraints, triggers, or removed endpoints) — do not leave half-reverted destructive statements in the patch.

Be concise, factual, and avoid any unrelated style nitpicks.
"""


def _is_ephemeral_runner_path(path: str | None) -> bool:
    if not path:
        return False
    normalized = path.replace("\\", "/")
    return normalized.startswith(("/tmp/", "/var/folders/")) or "/AppData/Local/Temp/" in normalized


def format_pr_comment(
    analysis: GatekeeperAnalysis,
    failures: list[VerifiedFailure],
    pr_number: int,
    run_id: str,
) -> str:
    """Format a single evidence-backed Markdown PR comment with deduplication marker."""
    primary = failures[0]
    lines: list[str] = [
        COMMENT_MARKER,
        "### Blast Radius PR Swarm — Verified Runtime Regression",
        "",
        f"**Summary:** {analysis.summary}",
        "",
        "#### Captured Runtime Failure(s)",
    ]

    for idx, failure in enumerate(failures, start=1):
        endpoint_info = ""
        if failure.http_status is not None or failure.failing_endpoint:
            endpoint_info = (
                f" (`HTTP {failure.http_status}` on `{failure.failing_endpoint}`)"
                if failure.http_status and failure.failing_endpoint
                else f" (`{failure.failing_endpoint or failure.http_status}`)"
            )
        lines.append(
            f"{idx}. **Route:** `{failure.route}` | **Type:** `{failure.failure_type}`{endpoint_info}"
        )
        lines.append(f"   - **Error:** `{failure.error_message}`")

    lines.extend(
        [
            "",
            "#### Root Cause",
            f"- **Offending file:** `{analysis.offending_file}`",
            f"- **Explanation:** {analysis.root_cause}",
            "",
            "#### Reproduction Steps",
        ]
    )

    steps = primary.repro_steps or [f"Navigate to `{primary.route}`"]
    for i, step in enumerate(steps, start=1):
        lines.append(f"{i}. {step}")

    lines.append("")
    lines.append("#### Captured Playwright Evidence")
    if _is_ephemeral_runner_path(primary.screenshot_path) or _is_ephemeral_runner_path(primary.trace_path):
        lines.append(
            "- Full-page screenshot and Playwright trace were captured in an ephemeral GitHub App runner "
            "(run via `.github/workflows/blast-radius.yml` to attach downloadable workflow artifacts)."
        )
    else:
        if primary.screenshot_path:
            lines.append(f"- **Screenshot:** `{primary.screenshot_path}`")
        if primary.trace_path:
            lines.append(f"- **Playwright Trace:** `{primary.trace_path}`")

    lines.extend(
        [
            "",
            "#### Suggested Minimal Fix",
            "```diff",
            analysis.suggested_patch.strip(),
            "```",
            "",
            f"<sub>Run `{run_id}` • PR #{pr_number} • Verified in headless Chromium (zero speculative nitpicks)</sub>",
        ]
    )
    return "\n".join(lines)


def upsert_github_pr_comment(
    *,
    repository: str,
    pr_number: int,
    body: str,
    github_token: str | None = None,
    api_base: str = "https://api.github.com",
) -> str:
    """Create or update the single deduplicated Blast Radius comment on a GitHub PR."""
    token = github_token or os.getenv("GITHUB_TOKEN")
    if not token:
        raise ValueError(
            "GITHUB_TOKEN is required to post or update GitHub PR comments (or pass --dry-run)."
        )

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base = api_base.rstrip("/")
    list_url = f"{base}/repos/{repository}/issues/{pr_number}/comments"

    with httpx.Client(timeout=20.0) as client:
        existing_resp = client.get(list_url, headers=headers)
        existing_resp.raise_for_status()
        comments = existing_resp.json()

        existing_comment = next(
            (c for c in comments if COMMENT_MARKER in (c.get("body") or "")),
            None,
        )

        if existing_comment is not None:
            comment_id = existing_comment["id"]
            patch_url = f"{base}/repos/{repository}/issues/comments/{comment_id}"
            resp = client.patch(patch_url, headers=headers, json={"body": body})
            if resp.status_code != 403:
                resp.raise_for_status()
                return str(resp.json().get("html_url", patch_url))
            logger.warning(
                "Cannot edit existing comment %s (authored by another actor); creating a new comment.",
                comment_id,
            )

        create_resp = client.post(list_url, headers=headers, json={"body": body})
        create_resp.raise_for_status()
        return str(create_resp.json().get("html_url", list_url))


def run_gatekeeper(
    store: BlackboardStore,
    provider: LLMProvider,
    *,
    dry_run: bool = False,
    github_token: str | None = None,
) -> BlackboardState:
    """Execute Agent 3: enforce Silence by Default or publish 1 evidence-backed PR comment."""
    state = store.read()
    failures = state.verification.verified_failures

    # Core Invariant: Silence by Default
    if not failures:
        logger.info("All affected routes verified clean. Staying silent.")
        silent_result = GatekeeperResult(
            decision="silent",
            comment_markdown=None,
            comment_url=None,
        )
        return store.transition(
            agent="gatekeeper",
            to_status="reported",
            updater=lambda s: setattr(s, "gatekeeper", silent_result),
            note="All affected routes verified clean. Staying silent.",
        )

    failures_json = json.dumps([f.model_dump() for f in failures], indent=2)
    user_prompt = (
        f"## PR Diff\n```diff\n{state.diff_metadata.diff_text[:10000]}\n```\n\n"
        f"## Verified Playwright Failures\n```json\n{failures_json}\n```"
    )

    response = provider.generate_json(
        system_prompt=GATEKEEPER_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=GatekeeperAnalysis,
    )
    store.add_metrics(
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
        latency_ms=response.latency_ms,
    )

    comment_markdown = format_pr_comment(
        analysis=response.parsed,
        failures=failures,
        pr_number=state.pr_number,
        run_id=state.run_id,
    )

    comment_url: str | None = None
    if not dry_run:
        comment_url = upsert_github_pr_comment(
            repository=state.repository,
            pr_number=state.pr_number,
            body=comment_markdown,
            github_token=github_token,
        )

    gatekeeper_result = GatekeeperResult(
        decision="comment",
        comment_markdown=comment_markdown,
        comment_url=comment_url,
    )

    return store.transition(
        agent="gatekeeper",
        to_status="reported",
        updater=lambda s: setattr(s, "gatekeeper", gatekeeper_result),
        note=(
            "Generated PR comment (dry-run)"
            if dry_run
            else f"Published PR comment to {comment_url}"
        ),
    )
