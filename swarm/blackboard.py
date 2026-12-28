"""Plain-JSON blackboard state store with strict Pydantic validation and transition logging.

Designed for zero-infra persistence (.blackboard/state.json) and direct compatibility
with @iqidis/blackboard-mcp workflows.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from .schemas import BlackboardState, DiffMetadata, RunStatus, StateTransition

VALID_TRANSITIONS: dict[RunStatus, set[RunStatus]] = {
    "initialized": {"mapped", "failed"},
    "mapped": {"verified", "failed"},
    "verified": {"reported", "failed"},
    "reported": {"reported", "failed"},
    "failed": {"initialized", "mapped", "verified", "reported", "failed"},
}


def make_run_id(pr_number: int) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"pr-{pr_number}-{stamp}"


class BlackboardStore:
    """Manages typed reads, atomic writes, and state transitions on a JSON blackboard file."""

    def __init__(self, state_path: str | Path = ".blackboard/state.json") -> None:
        self.state_path = Path(state_path)

    def exists(self) -> bool:
        return self.state_path.exists()

    def initialize(
        self,
        *,
        pr_number: int,
        repository: str,
        base_ref: str,
        head_ref: str = "HEAD",
        provider: str = "gemini",
        diff_metadata: DiffMetadata | None = None,
        run_id: str | None = None,
    ) -> BlackboardState:
        state = BlackboardState(
            run_id=run_id or make_run_id(pr_number),
            pr_number=pr_number,
            repository=repository,
            base_ref=base_ref,
            head_ref=head_ref,
            provider=provider,
            status="initialized",
            diff_metadata=diff_metadata or DiffMetadata(),
            transitions=[
                StateTransition(
                    agent="orchestrator",
                    from_status=None,
                    to_status="initialized",
                    note="Initialized blackboard run state",
                )
            ],
        )
        return self.write(state)

    def read(self) -> BlackboardState:
        if not self.state_path.exists():
            raise FileNotFoundError(f"Blackboard state file not found: {self.state_path}")
        raw = self.state_path.read_text(encoding="utf-8")
        return BlackboardState.model_validate_json(raw)

    def write(self, state: BlackboardState) -> BlackboardState:
        validated = BlackboardState.model_validate(state.model_dump())
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = validated.model_dump_json(indent=2) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.state_path.parent),
            prefix=".state-",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, self.state_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return validated

    def transition(
        self,
        *,
        agent: str,
        to_status: RunStatus,
        updater: Callable[[BlackboardState], None] | None = None,
        note: str = "",
    ) -> BlackboardState:
        state = self.read()
        current = state.status
        allowed = VALID_TRANSITIONS.get(current, set())
        if to_status not in allowed:
            raise ValueError(
                f"Invalid blackboard state transition from '{current}' to '{to_status}'"
            )

        if updater is not None:
            updater(state)

        state.status = to_status
        state.transitions.append(
            StateTransition(
                agent=agent,
                from_status=current,
                to_status=to_status,
                note=note,
            )
        )
        return self.write(state)

    def add_metrics(
        self,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
    ) -> BlackboardState:
        state = self.read()
        state.metrics.prompt_tokens += max(0, int(prompt_tokens))
        state.metrics.completion_tokens += max(0, int(completion_tokens))
        state.metrics.total_latency_ms += max(0, int(latency_ms))
        return self.write(state)
