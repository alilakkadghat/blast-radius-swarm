"""Unit tests for typed Blackboard schema, JSON persistence, transitions, and providers."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from swarm.blackboard import BlackboardStore
from swarm.git_utils import build_repo_context, parse_diff_metadata
from swarm.providers import (
    GeminiProvider,
    HeuristicProvider,
    IrysProvider,
    create_provider,
)
from swarm.schemas import (
    AffectedRoute,
    BlackboardState,
    BlastRadius,
    DiffMetadata,
    InteractionStep,
    VerifiedFailure,
)


def test_blackboard_lifecycle_transitions(tmp_path: Path) -> None:
    state_file = tmp_path / ".blackboard" / "state.json"
    store = BlackboardStore(state_file)

    initial = store.initialize(
        pr_number=42,
        repository="owner/repo",
        base_ref="origin/main",
        head_ref="HEAD",
        provider="gemini",
        diff_metadata=DiffMetadata(
            changed_files=["sample-app/backend/main.py"],
            diff_text="--- a/sample-app/backend/main.py\n+++ b/sample-app/backend/main.py\n",
            sql_changes_detected=False,
        ),
    )
    assert state_file.exists()
    assert initial.status == "initialized"
    assert initial.pr_number == 42
    assert len(initial.transitions) == 1

    # initialized -> mapped
    def _set_blast(state: BlackboardState) -> None:
        state.blast_radius = BlastRadius(
            summary="Checkout field rename",
            risk_level="high",
            affected_routes=[
                AffectedRoute(
                    route="/checkout",
                    reason="Reads total_price",
                    expected_interactions=[
                        InteractionStep(action="goto", target="/checkout"),
                        InteractionStep(action="wait_for_network_idle"),
                    ],
                )
            ],
        )

    mapped = store.transition(
        agent="mapper",
        to_status="mapped",
        updater=_set_blast,
        note="Mapped 1 affected route",
    )
    assert mapped.status == "mapped"
    assert len(mapped.blast_radius.affected_routes) == 1

    # mapped -> verified
    def _set_verif(state: BlackboardState) -> None:
        state.verification.routes_tested = 1
        state.verification.duration_ms = 1234
        state.verification.verified_failures = [
            VerifiedFailure(
                route="/checkout",
                failure_type="page_error",
                error_message="TypeError: Cannot read properties of undefined",
            )
        ]

    verified = store.transition(
        agent="verifier",
        to_status="verified",
        updater=_set_verif,
        note="Captured 1 verified failure",
    )
    assert verified.status == "verified"
    assert len(verified.verification.verified_failures) == 1

    # verified -> reported
    def _set_gatekeeper(state: BlackboardState) -> None:
        state.gatekeeper.decision = "comment"
        state.gatekeeper.comment_markdown = "<!-- blast-radius-swarm-comment -->\nBug found"

    reported = store.transition(
        agent="gatekeeper",
        to_status="reported",
        updater=_set_gatekeeper,
        note="Generated PR comment",
    )
    assert reported.status == "reported"
    assert reported.gatekeeper.decision == "comment"
    assert [t.to_status for t in reported.transitions] == [
        "initialized",
        "mapped",
        "verified",
        "reported",
    ]

    # Metrics accumulation
    after_metrics = store.add_metrics(prompt_tokens=300, completion_tokens=120, latency_ms=450)
    assert after_metrics.metrics.prompt_tokens == 300
    assert after_metrics.metrics.completion_tokens == 120
    assert after_metrics.metrics.total_latency_ms == 450


def test_blackboard_rejects_invalid_transition(tmp_path: Path) -> None:
    store = BlackboardStore(tmp_path / "state.json")
    store.initialize(pr_number=1, repository="o/r", base_ref="main")

    with pytest.raises(ValueError, match="Invalid blackboard state transition"):
        store.transition(agent="gatekeeper", to_status="reported")


def test_schema_rejects_disallowed_action() -> None:
    with pytest.raises(ValidationError):
        InteractionStep(action="eval_js", target="alert(1)")  # type: ignore[arg-type]


def test_parse_diff_metadata_detects_sql_and_files() -> None:
    diff = (
        "diff --git a/sample-app/backend/schema.sql b/sample-app/backend/schema.sql\n"
        "--- a/sample-app/backend/schema.sql\n"
        "+++ b/sample-app/backend/schema.sql\n"
        "@@ -18,3 +18,3 @@\n"
        "-    total_amount REAL NOT NULL,\n"
        "+    grand_total REAL NOT NULL,\n"
    )
    meta = parse_diff_metadata(diff)
    assert meta.changed_files == ["sample-app/backend/schema.sql"]
    assert meta.sql_changes_detected is True


def test_build_repo_context_indexes_sample_app() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    ctx = build_repo_context(repo_root)
    paths = {ep["path"] for ep in ctx.backend_endpoints}
    assert "/health" in paths
    assert "/api/checkout" in paths
    assert "/api/orders" in paths
    assert "/checkout" in ctx.frontend_routes
    assert "/orders" in ctx.frontend_routes
    assert "place-order-btn" in ctx.frontend_testids


def test_provider_factory_and_irys_http_adapter() -> None:
    provider = create_provider("heuristic")
    assert isinstance(provider, HeuristicProvider)

    with pytest.raises(ValueError, match="Unsupported provider"):
        create_provider("unknown-provider")

    with patch("httpx.Client") as mock_client_cls:
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '{"summary":"clean","risk_level":"none","affected_routes":[]}'
                    }
                }
            ],
            "usage": {"prompt_tokens": 110, "completion_tokens": 25},
        }
        mock_client = mock_client_cls.return_value.__enter__.return_value
        mock_client.post.return_value = mock_response

        irys = IrysProvider(api_key="test-key", base_url="https://api.irys.test/v1")
        res = irys.generate_json(
            system_prompt="sys",
            user_prompt="usr",
            response_model=BlastRadius,
        )
        assert res.parsed.risk_level == "none"
        assert res.prompt_tokens == 110
        assert res.completion_tokens == 25


def test_gemini_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiProvider()
