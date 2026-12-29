"""Unit tests for Agent 1 (Blast-Radius Mapper) and Agent 2 zero-launch invariant."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from swarm.blackboard import BlackboardStore
from swarm.mapper import run_mapper
from swarm.providers import HeuristicProvider, LLMProvider, LLMResponse
from swarm.schemas import AffectedRoute, BlastRadius, DiffMetadata, InteractionStep
from swarm.verifier import run_verifier


class StubProvider(LLMProvider):
    name = "stub"

    def __init__(self, blast_radius: BlastRadius) -> None:
        self._blast_radius = blast_radius

    def generate_json(self, *, system_prompt, user_prompt, response_model):
        return LLMResponse(
            parsed=response_model.model_validate(self._blast_radius.model_dump()),
            raw_text=self._blast_radius.model_dump_json(),
            prompt_tokens=200,
            completion_tokens=80,
            latency_ms=42,
            model="stub-model",
        )

    def generate_text(self, *, system_prompt, user_prompt):
        return LLMResponse(
            parsed="",
            raw_text="",
            prompt_tokens=10,
            completion_tokens=1,
            latency_ms=5,
            model="stub-model",
        )


def test_mapper_clean_css_diff_returns_no_routes(tmp_path: Path) -> None:
    store = BlackboardStore(tmp_path / "state.json")
    store.initialize(
        pr_number=10,
        repository="owner/repo",
        base_ref="origin/main",
        diff_metadata=DiffMetadata(
            changed_files=["sample-app/frontend/src/styles.css"],
            diff_text=(
                "diff --git a/sample-app/frontend/src/styles.css b/sample-app/frontend/src/styles.css\n"
                "-  padding: 18px;\n"
                "+  padding: 20px;\n"
            ),
            sql_changes_detected=False,
        ),
    )

    repo_root = Path(__file__).resolve().parents[1]
    mapped = run_mapper(store=store, provider=HeuristicProvider(), repo_dir=repo_root)
    assert mapped.status == "mapped"
    assert mapped.blast_radius.risk_level == "none"
    assert mapped.blast_radius.affected_routes == []

    # Verifier must NOT launch Playwright when affected_routes is empty.
    with patch("playwright.sync_api.sync_playwright") as mock_pw:
        verified = run_verifier(store=store, app_url="http://127.0.0.1:8000")
        mock_pw.assert_not_called()

    assert verified.status == "verified"
    assert verified.verification.routes_tested == 0
    assert verified.verification.verified_failures == []


def test_mapper_traces_backend_json_rename_to_checkout(tmp_path: Path) -> None:
    store = BlackboardStore(tmp_path / "state.json")
    store.initialize(
        pr_number=11,
        repository="owner/repo",
        base_ref="origin/main",
        diff_metadata=DiffMetadata(
            changed_files=["sample-app/backend/main.py"],
            diff_text=(
                "diff --git a/sample-app/backend/main.py b/sample-app/backend/main.py\n"
                '-        "total_price": summary["total_price"],\n'
                '+        "totalPrice": summary["total_price"],\n'
            ),
            sql_changes_detected=False,
        ),
    )

    repo_root = Path(__file__).resolve().parents[1]
    mapped = run_mapper(store=store, provider=HeuristicProvider(), repo_dir=repo_root)
    assert mapped.status == "mapped"
    assert mapped.blast_radius.risk_level == "high"
    routes = [r.route for r in mapped.blast_radius.affected_routes]
    assert "/checkout" in routes


def test_mapper_normalizes_dynamic_route_segments(tmp_path: Path) -> None:
    store = BlackboardStore(tmp_path / "state.json")
    store.initialize(
        pr_number=12,
        repository="owner/repo",
        base_ref="origin/main",
        diff_metadata=DiffMetadata(
            changed_files=["sample-app/backend/main.py"],
            diff_text="diff --git a/sample-app/backend/main.py b/sample-app/backend/main.py\n+foo\n",
        ),
    )
    stub = StubProvider(
        BlastRadius(
            summary="Product detail changed",
            risk_level="medium",
            affected_routes=[
                AffectedRoute(
                    route="product/:id",
                    reason="Product API changed",
                    expected_interactions=[
                        InteractionStep(action="wait_for_network_idle"),
                    ],
                )
            ],
        )
    )

    repo_root = Path(__file__).resolve().parents[1]
    mapped = run_mapper(store=store, provider=stub, repo_dir=repo_root)
    assert mapped.blast_radius.affected_routes[0].route == "/product/1"
    # Sanitizer prepends goto if missing
    assert mapped.blast_radius.affected_routes[0].expected_interactions[0].action == "goto"
    assert mapped.blast_radius.affected_routes[0].expected_interactions[0].target == "/product/1"
    assert mapped.metrics.prompt_tokens == 200
    assert mapped.metrics.completion_tokens == 80


def test_mapper_strips_hallucinated_data_testid_selectors(tmp_path: Path) -> None:
    store = BlackboardStore(tmp_path / "state.json")
    store.initialize(
        pr_number=13,
        repository="owner/repo",
        base_ref="origin/main",
        diff_metadata=DiffMetadata(
            changed_files=["sample-app/backend/main.py"],
            diff_text="diff --git a/sample-app/backend/main.py b/sample-app/backend/main.py\n+foo\n",
        ),
    )
    stub = StubProvider(
        BlastRadius(
            summary="Checkout updated",
            risk_level="medium",
            affected_routes=[
                AffectedRoute(
                    route="/checkout",
                    reason="Checkout changed",
                    expected_interactions=[
                        InteractionStep(action="goto", target="/checkout"),
                        InteractionStep(
                            action="fill",
                            selector="[data-testid='hallucinated-nonexistent-input']",
                            value="abc",
                        ),
                        InteractionStep(
                            action="click",
                            selector="[data-testid='place-order-btn']",
                        ),
                    ],
                )
            ],
        )
    )

    repo_root = Path(__file__).resolve().parents[1]
    mapped = run_mapper(store=store, provider=stub, repo_dir=repo_root)
    selectors = [s.selector for s in mapped.blast_radius.affected_routes[0].expected_interactions]
    assert "[data-testid='hallucinated-nonexistent-input']" not in selectors
    assert "[data-testid='place-order-btn']" in selectors
