"""Typed Pydantic models for the Blast Radius PR Swarm JSON blackboard state."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

RunStatus = Literal["initialized", "mapped", "verified", "reported", "failed"]
RiskLevel = Literal["none", "low", "medium", "high"]
InteractionAction = Literal[
    "goto",
    "click",
    "fill",
    "wait_for_network_idle",
    "assert_no_nan",
    "assert_visible_text",
]
FailureType = Literal[
    "console_error",
    "page_error",
    "network_error",
    "dom_assertion",
]
GatekeeperDecision = Literal["silent", "comment"]


class DiffMetadata(BaseModel):
    changed_files: list[str] = Field(default_factory=list)
    diff_text: str = ""
    sql_changes_detected: bool = False


class InteractionStep(BaseModel):
    action: InteractionAction
    target: str | None = None
    selector: str | None = None
    value: str | None = None
    expected: str | None = None


class AffectedRoute(BaseModel):
    route: str
    reason: str
    expected_interactions: list[InteractionStep] = Field(default_factory=list)


class BlastRadius(BaseModel):
    summary: str = ""
    risk_level: RiskLevel = "none"
    affected_routes: list[AffectedRoute] = Field(default_factory=list)


class VerifiedFailure(BaseModel):
    route: str
    failure_type: FailureType
    error_message: str
    http_status: int | None = None
    failing_endpoint: str | None = None
    screenshot_path: str | None = None
    trace_path: str | None = None
    repro_steps: list[str] = Field(default_factory=list)


class VerificationResult(BaseModel):
    routes_tested: int = 0
    duration_ms: int = 0
    verified_failures: list[VerifiedFailure] = Field(default_factory=list)


class GatekeeperResult(BaseModel):
    decision: GatekeeperDecision = "silent"
    comment_markdown: str | None = None
    comment_url: str | None = None


class GatekeeperAnalysis(BaseModel):
    """Structured LLM synthesis used by Agent 3 when a verified failure exists."""

    summary: str
    root_cause: str
    offending_file: str
    suggested_patch: str


class SwarmMetrics(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_latency_ms: int = 0


class StateTransition(BaseModel):
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    agent: str
    from_status: RunStatus | None = None
    to_status: RunStatus
    note: str = ""


class BlackboardState(BaseModel):
    run_id: str
    pr_number: int
    repository: str
    base_ref: str
    head_ref: str = "HEAD"
    provider: str = "gemini"
    status: RunStatus = "initialized"
    diff_metadata: DiffMetadata = Field(default_factory=DiffMetadata)
    blast_radius: BlastRadius = Field(default_factory=BlastRadius)
    verification: VerificationResult = Field(default_factory=VerificationResult)
    gatekeeper: GatekeeperResult = Field(default_factory=GatekeeperResult)
    metrics: SwarmMetrics = Field(default_factory=SwarmMetrics)
    transitions: list[StateTransition] = Field(default_factory=list)
