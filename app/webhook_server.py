"""FastAPI GitHub App webhook server for multi-repository Blast Radius PR verification."""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, status

from .github_auth import verify_webhook_signature
from .runner import PullRequestJob, verify_pull_request

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s [%(name)s] %(message)s",
    force=True,
)
logger = logging.getLogger("blast_radius_github_app")

HANDLED_PR_ACTIONS = frozenset({"opened", "synchronize", "reopened"})

app = FastAPI(title="Blast Radius PR Swarm — GitHub App")


def _run_job_safely(job: PullRequestJob) -> None:
    try:
        verify_pull_request(job)
    except Exception:
        logger.exception(
            "Verification job failed for %s PR #%d",
            job.repository,
            job.pr_number,
        )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhook", status_code=status.HTTP_202_ACCEPTED)
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_github_event: str = Header(default="", alias="X-GitHub-Event"),
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
) -> dict[str, str | int]:
    webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    if not webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GITHUB_WEBHOOK_SECRET is not configured on the server.",
        )

    body = await request.body()
    if not verify_webhook_signature(body, x_hub_signature_256, webhook_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature.",
        )

    payload = await request.json()

    if x_github_event == "ping":
        return {"status": "pong"}

    if x_github_event != "pull_request":
        return {"status": "ignored", "event": x_github_event}

    action = payload.get("action", "")
    if action not in HANDLED_PR_ACTIONS:
        return {"status": "ignored", "action": action}

    installation = payload.get("installation") or {}
    installation_id = installation.get("id")
    repo = payload.get("repository") or {}
    pr = payload.get("pull_request") or {}

    if not installation_id or not repo.get("full_name") or not pr.get("number"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed pull_request webhook payload.",
        )

    job = PullRequestJob(
        installation_id=int(installation_id),
        repository=str(repo["full_name"]),
        clone_url=str(repo["clone_url"]),
        pr_number=int(pr["number"]),
        base_ref=str(pr["base"]["ref"]),
        head_sha=str(pr["head"]["sha"]),
    )
    background_tasks.add_task(_run_job_safely, job)

    return {
        "status": "accepted",
        "repository": job.repository,
        "pr_number": job.pr_number,
    }
