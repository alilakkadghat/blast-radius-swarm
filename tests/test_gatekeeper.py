"""Unit tests for Agent 3 (Zero-Noise Gatekeeper & GitHub PR commenter)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from swarm.blackboard import BlackboardStore
from swarm.gatekeeper import COMMENT_MARKER, run_gatekeeper, upsert_github_pr_comment
from swarm.providers import HeuristicProvider
from swarm.schemas import DiffMetadata, VerificationResult, VerifiedFailure


def _setup_verified_store(
    tmp_path: Path,
    failures: list[VerifiedFailure],
    diff_text: str = "",
) -> BlackboardStore:
    store = BlackboardStore(tmp_path / "state.json")
    store.initialize(
        pr_number=42,
        repository="owner/blast-radius-swarm",
        base_ref="origin/main",
        diff_metadata=DiffMetadata(
            changed_files=["sample-app/backend/main.py"],
            diff_text=diff_text,
        ),
    )
    store.transition(agent="mapper", to_status="mapped")
    store.transition(
        agent="verifier",
        to_status="verified",
        updater=lambda s: setattr(
            s,
            "verification",
            VerificationResult(
                routes_tested=1 if failures else 0,
                duration_ms=500,
                verified_failures=failures,
            ),
        ),
    )
    return store


def test_gatekeeper_stays_silent_when_zero_failures(tmp_path: Path) -> None:
    store = _setup_verified_store(tmp_path, failures=[])

    with patch("swarm.gatekeeper.upsert_github_pr_comment") as mock_github:
        final_state = run_gatekeeper(
            store=store,
            provider=HeuristicProvider(),
            dry_run=False,
        )
        mock_github.assert_not_called()

    assert final_state.status == "reported"
    assert final_state.gatekeeper.decision == "silent"
    assert final_state.gatekeeper.comment_markdown is None
    assert final_state.gatekeeper.comment_url is None


def test_gatekeeper_generates_structured_comment_in_dry_run(tmp_path: Path) -> None:
    diff_text = (
        "--- a/sample-app/backend/main.py\n"
        "+++ b/sample-app/backend/main.py\n"
        '-        "total_price": summary["total_price"],\n'
        '+        "totalPrice": summary["total_price"],\n'
    )
    failure = VerifiedFailure(
        route="/checkout",
        failure_type="page_error",
        error_message="TypeError: Cannot read properties of undefined (reading 'toFixed')",
        screenshot_path="artifacts/pr-42/checkout-failure.png",
        trace_path="artifacts/pr-42/checkout-trace.zip",
        repro_steps=["Open /checkout", "Wait for network requests to settle"],
    )
    store = _setup_verified_store(tmp_path, failures=[failure], diff_text=diff_text)

    with patch("swarm.gatekeeper.upsert_github_pr_comment") as mock_github:
        final_state = run_gatekeeper(
            store=store,
            provider=HeuristicProvider(),
            dry_run=True,
        )
        mock_github.assert_not_called()

    assert final_state.status == "reported"
    assert final_state.gatekeeper.decision == "comment"
    md = final_state.gatekeeper.comment_markdown or ""
    assert COMMENT_MARKER in md
    assert "/checkout" in md
    assert "toFixed" in md
    assert "artifacts/pr-42/checkout-failure.png" in md
    assert "artifacts/pr-42/checkout-trace.zip" in md
    assert "```diff" in md


def test_upsert_github_pr_comment_creates_then_updates() -> None:
    # 1. No existing marker -> POST new comment
    with patch("httpx.Client") as mock_client_cls:
        client = mock_client_cls.return_value.__enter__.return_value
        list_resp = MagicMock()
        list_resp.json.return_value = [{"id": 100, "body": "Some human comment"}]
        post_resp = MagicMock()
        post_resp.json.return_value = {
            "html_url": "https://github.com/owner/repo/pull/42#issuecomment-201"
        }
        client.get.return_value = list_resp
        client.post.return_value = post_resp

        url = upsert_github_pr_comment(
            repository="owner/repo",
            pr_number=42,
            body=f"{COMMENT_MARKER}\nInitial report",
            github_token="ghp_test",
        )
        assert url.endswith("#issuecomment-201")
        client.post.assert_called_once()
        client.patch.assert_not_called()

    # 2. Existing marker found -> PATCH existing comment (no duplicate)
    with patch("httpx.Client") as mock_client_cls:
        client = mock_client_cls.return_value.__enter__.return_value
        list_resp = MagicMock()
        list_resp.json.return_value = [
            {"id": 201, "body": f"{COMMENT_MARKER}\nOld report"}
        ]
        patch_resp = MagicMock()
        patch_resp.json.return_value = {
            "html_url": "https://github.com/owner/repo/pull/42#issuecomment-201"
        }
        client.get.return_value = list_resp
        client.patch.return_value = patch_resp

        url = upsert_github_pr_comment(
            repository="owner/repo",
            pr_number=42,
            body=f"{COMMENT_MARKER}\nUpdated report",
            github_token="ghp_test",
        )
        assert url.endswith("#issuecomment-201")
        client.patch.assert_called_once()
        client.post.assert_not_called()
        patched_url = client.patch.call_args.args[0]
        assert patched_url.endswith("/repos/owner/repo/issues/comments/201")


def test_gatekeeper_hides_ephemeral_tmp_artifact_paths(tmp_path: Path) -> None:
    failure = VerifiedFailure(
        route="/checkout",
        failure_type="network_error",
        error_message="HTTP 500 on GET /api/orders",
        http_status=500,
        failing_endpoint="/api/orders",
        screenshot_path="/tmp/blast-radius-pr-2-abc/artifacts/pr-2/checkout-failure.png",
        trace_path="/tmp/blast-radius-pr-2-abc/artifacts/pr-2/checkout-trace.zip",
        repro_steps=["Open /checkout"],
    )
    store = _setup_verified_store(tmp_path, failures=[failure])
    final_state = run_gatekeeper(store=store, provider=HeuristicProvider(), dry_run=True)
    md = final_state.gatekeeper.comment_markdown or ""
    assert "/tmp/blast-radius-pr-2-abc" not in md
    assert "ephemeral GitHub App runner" in md
