"""Agent 1: Blast-Radius Mapper.

Analyzes a PR's git diff alongside lightweight static repo context (FastAPI routes,
SQL schema, React routes/consumers) and writes affected routes + deterministic
Playwright verification steps to the shared JSON blackboard.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from .blackboard import BlackboardStore
from .git_utils import RepoContext, build_repo_context
from .providers import LLMProvider
from .schemas import AffectedRoute, BlackboardState, BlastRadius, InteractionStep

logger = logging.getLogger(__name__)

MAPPER_SYSTEM_PROMPT = """You are Agent 1 (Blast-Radius Mapper) in a noise-free runtime PR verification swarm.
Your job is to inspect a pull request diff and static repository context (FastAPI endpoints, SQL schemas, React routes/components), then identify ONLY the frontend routes whose runtime behavior could be affected by the diff.

Strict Rules:
1. If the diff ONLY changes documentation (README, markdown), comments, .gitignore, CI config, pure CSS styling, or internal code refactors that cannot alter API contracts, SQL queries/columns, or UI rendering behavior, set:
   - risk_level: "none"
   - affected_routes: []
2. Otherwise, trace transitive impact end-to-end:
   e.g. schema.sql column rename -> backend db.py query -> FastAPI /api/* endpoint -> React route consuming that endpoint.
3. For every affected route, provide concrete, deterministic Playwright interaction steps using ONLY these allowed actions:
   - "goto" (set `target` to route path like "/checkout")
   - "wait_for_network_idle"
   - "click" (set `selector` to an explicit selector like "[data-testid='place-order-btn']")
   - "fill" (set `selector` and `value`)
   - "assert_no_nan"
   - "assert_visible_text" (set `expected` to short text expected on screen, e.g. "$")
4. Never use placeholder routes like "/product/:id"; substitute a concrete seeded ID like "/product/1".
5. NEVER invent or guess a selector (`data-testid`, CSS id, or class) that does NOT appear verbatim in `## Frontend data-testid Selectors` or `## Key Source Files`. If no explicit selector is listed for a route, ONLY use `goto`, `wait_for_network_idle`, and `assert_no_nan`.
6. Keep interaction sequences minimal (2 to 6 steps) and grounded strictly in selectors present in the repo context.
"""

DYNAMIC_SEGMENT_RE = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
DATA_TESTID_SELECTOR_RE = re.compile(r"""data-testid\s*=\s*['"]([^'"]+)['"]""")


def _normalize_route(route: str) -> str:
    cleaned = route.strip()
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    return DYNAMIC_SEGMENT_RE.sub("1", cleaned)


def _sanitize_blast_radius(
    raw: BlastRadius,
    known_testids: set[str] | None = None,
) -> BlastRadius:
    sanitized_routes: list[AffectedRoute] = []
    seen_routes: set[str] = set()

    for item in raw.affected_routes:
        route = _normalize_route(item.route)
        if route in seen_routes:
            continue
        seen_routes.add(route)

        steps: list[InteractionStep] = []
        for step in item.expected_interactions:
            # Drop click/fill steps referencing hallucinated data-testid selectors not found in the repo.
            if step.action in ("click", "fill") and step.selector and known_testids is not None:
                m = DATA_TESTID_SELECTOR_RE.search(step.selector)
                if m and m.group(1) not in known_testids:
                    logger.warning(
                        "Dropping hallucinated selector %s on route %s (not in indexed repo testids).",
                        step.selector,
                        route,
                    )
                    continue

            target = _normalize_route(step.target) if step.target else None
            steps.append(
                InteractionStep(
                    action=step.action,
                    target=target,
                    selector=step.selector,
                    value=step.value,
                    expected=step.expected,
                )
            )

        if not steps or steps[0].action != "goto":
            steps.insert(0, InteractionStep(action="goto", target=route))

        sanitized_routes.append(
            AffectedRoute(
                route=route,
                reason=item.reason,
                expected_interactions=steps,
            )
        )

    risk_level = raw.risk_level
    if not sanitized_routes and risk_level != "none":
        risk_level = "none"

    return BlastRadius(
        summary=raw.summary,
        risk_level=risk_level,
        affected_routes=sanitized_routes,
    )


def build_mapper_user_prompt(
    changed_files: list[str],
    diff_text: str,
    sql_changes_detected: bool,
    repo_context: RepoContext,
) -> str:
    files_md = "\n".join(f"- {f}" for f in changed_files) or "- (none)"
    return (
        f"## Changed Files\n{files_md}\n\n"
        f"## SQL Changes Detected\n{str(sql_changes_detected).lower()}\n\n"
        f"## Repository Context\n{repo_context.to_prompt_text()}\n\n"
        f"## Git Diff\n```diff\n{diff_text[:12000]}\n```"
    )


def run_mapper(
    store: BlackboardStore,
    provider: LLMProvider,
    repo_dir: str | Path = ".",
) -> BlackboardState:
    """Execute Agent 1: map PR diff to affected routes on the blackboard."""
    state = store.read()
    diff_meta = state.diff_metadata

    if not diff_meta.changed_files and not diff_meta.diff_text.strip():
        empty_radius = BlastRadius(
            summary="Empty diff; no runtime routes affected.",
            risk_level="none",
            affected_routes=[],
        )
        return store.transition(
            agent="mapper",
            to_status="mapped",
            updater=lambda s: setattr(s, "blast_radius", empty_radius),
            note="Empty diff mapped to zero affected routes",
        )

    repo_context = build_repo_context(repo_dir)
    user_prompt = build_mapper_user_prompt(
        changed_files=diff_meta.changed_files,
        diff_text=diff_meta.diff_text,
        sql_changes_detected=diff_meta.sql_changes_detected,
        repo_context=repo_context,
    )

    response = provider.generate_json(
        system_prompt=MAPPER_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=BlastRadius,
    )
    sanitized = _sanitize_blast_radius(
        response.parsed,
        known_testids=set(repo_context.frontend_testids),
    )

    store.add_metrics(
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
        latency_ms=response.latency_ms,
    )

    logger.info(
        "Mapper identified risk_level=%s with %d affected route(s).",
        sanitized.risk_level,
        len(sanitized.affected_routes),
    )

    return store.transition(
        agent="mapper",
        to_status="mapped",
        updater=lambda s: setattr(s, "blast_radius", sanitized),
        note=(
            f"Mapped risk_level={sanitized.risk_level}, "
            f"affected_routes={[r.route for r in sanitized.affected_routes]}"
        ),
    )
