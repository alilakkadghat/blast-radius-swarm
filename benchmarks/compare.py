"""Benchmark harness comparing Single-Prompt Generic AI PR Review vs. Blast Radius PR Swarm.

Runs 6 reproducible PR patch scenarios (3 clean refactors + 3 silent breaking bugs):
- Baseline: Single-prompt generic LLM code reviewer (reads diff + repo context, emits review comments).
- Swarm: Full 3-agent stateful Blast Radius Swarm + headless Playwright verification against live sample-app.

Generates a reproducible Markdown report in benchmarks/results.md.
"""

from __future__ import annotations

import argparse
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from swarm.git_utils import build_repo_context, parse_diff_metadata
from swarm.providers import LLMProvider, create_provider
from swarm.run import run_swarm

ROOT_DIR = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = Path(__file__).resolve().parent / "scenarios"
RESULTS_PATH = Path(__file__).resolve().parent / "results.md"

BASELINE_SYSTEM_PROMPT = """You are a senior software engineer reviewing a GitHub Pull Request.
Inspect the git diff and repository context and write concise PR review comments highlighting any potential bugs, edge cases, style improvements, or refactoring suggestions.
If you truly have zero comments, respond with exactly: LGTM"""


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    patch_file: str
    category: str  # "clean" | "breaking"
    description: str


SCENARIOS: list[ScenarioSpec] = [
    ScenarioSpec(
        name="clean-css-padding",
        patch_file="01_clean_css_padding.patch",
        category="clean",
        description="CSS card padding tweak in styles.css (no runtime impact)",
    ),
    ScenarioSpec(
        name="clean-helper-rename",
        patch_file="02_clean_helper_rename.patch",
        category="clean",
        description="Internal helper rename (_round_money -> _round_currency) in db.py",
    ),
    ScenarioSpec(
        name="clean-readme-edit",
        patch_file="03_clean_readme_edit.patch",
        category="clean",
        description="Documentation wording refinement in README.md",
    ),
    ScenarioSpec(
        name="breaking-json-key-rename",
        patch_file="04_breaking_json_key_rename.patch",
        category="breaking",
        description="Rename total_price -> totalPrice in GET /api/checkout (TypeError on /checkout)",
    ),
    ScenarioSpec(
        name="breaking-sql-column-rename",
        patch_file="05_breaking_sql_column_rename.patch",
        category="breaking",
        description="Rename total_amount -> grand_total in schema.sql without updating db.py (HTTP 500 on /api/orders)",
    ),
    ScenarioSpec(
        name="breaking-removed-order-route",
        patch_file="06_breaking_removed_order_route.patch",
        category="breaking",
        description="Remove POST /api/orders route handler (breaks /checkout submit flow with HTTP 405)",
    ),
]


@dataclass
class ScenarioOutcome:
    scenario: ScenarioSpec
    commented: bool
    caught_bug: bool
    false_positive: bool
    tokens: int
    runtime_s: float
    detail: str


def _git_apply(patch_path: Path, reverse: bool = False) -> None:
    cmd = ["git", "apply"]
    if reverse:
        cmd.append("-R")
    cmd.append(str(patch_path))
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        action = "revert" if reverse else "apply"
        raise RuntimeError(f"Failed to {action} patch {patch_path.name}: {proc.stderr.strip()}")


def _run_baseline_reviewer(
    scenario: ScenarioSpec,
    patch_text: str,
    provider: LLMProvider,
) -> ScenarioOutcome:
    repo_ctx = build_repo_context(ROOT_DIR)
    meta = parse_diff_metadata(patch_text)
    user_prompt = (
        f"## Changed Files\n{', '.join(meta.changed_files)}\n\n"
        f"## Repo Context\n{repo_ctx.to_prompt_text()}\n\n"
        f"## PR Diff\n```diff\n{patch_text}\n```"
    )
    t0 = time.perf_counter()
    res = provider.generate_text(
        system_prompt=BASELINE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
    )
    elapsed = time.perf_counter() - t0
    text = (res.parsed or "").strip()
    commented = bool(text) and text.upper() != "LGTM"

    # Evaluate if baseline specifically identified the breaking regression vs noisy comment on clean PR.
    false_positive = scenario.category == "clean" and commented
    caught_bug = False
    if scenario.category == "breaking" and commented:
        lower = text.lower()
        if scenario.name == "breaking-json-key-rename":
            caught_bug = "total_price" in lower or "totalprice" in lower
        elif scenario.name == "breaking-sql-column-rename":
            caught_bug = "total_amount" in lower or "grand_total" in lower
        elif scenario.name == "breaking-removed-order-route":
            caught_bug = "/api/orders" in lower or "post_order" in lower or "order" in lower

    return ScenarioOutcome(
        scenario=scenario,
        commented=commented,
        caught_bug=caught_bug,
        false_positive=false_positive,
        tokens=res.prompt_tokens + res.completion_tokens,
        runtime_s=elapsed,
        detail=text.splitlines()[0][:110] if text else "LGTM (silent)",
    )


def _run_swarm_scenario(
    scenario: ScenarioSpec,
    patch_path: Path,
    pr_num: int,
    provider: LLMProvider,
    app_url: str,
) -> ScenarioOutcome:
    state_file = ROOT_DIR / ".blackboard" / f"bench-{scenario.name}.json"
    artifacts_dir = ROOT_DIR / "artifacts" / "benchmarks"

    _git_apply(patch_path, reverse=False)
    t0 = time.perf_counter()
    try:
        state = run_swarm(
            pr_number=pr_num,
            repository="owner/blast-radius-swarm",
            base_ref="HEAD",
            head_ref="HEAD",
            diff_file=patch_path,
            app_url=app_url,
            provider_name=provider.name,
            provider=provider,
            state_file=state_file,
            artifacts_dir=artifacts_dir,
            dry_run=True,
            auto_start_app=True,
            repo_dir=ROOT_DIR,
        )
    finally:
        _git_apply(patch_path, reverse=True)

    elapsed = time.perf_counter() - t0
    commented = state.gatekeeper.decision == "comment"
    failures = state.verification.verified_failures
    false_positive = scenario.category == "clean" and commented
    caught_bug = scenario.category == "breaking" and commented and len(failures) > 0
    tokens = state.metrics.prompt_tokens + state.metrics.completion_tokens

    detail = (
        f"routes_tested={state.verification.routes_tested}"
        if not commented
        else f"{failures[0].failure_type} on {failures[0].route}: {failures[0].error_message[:80]}"
    )

    return ScenarioOutcome(
        scenario=scenario,
        commented=commented,
        caught_bug=caught_bug,
        false_positive=false_positive,
        tokens=tokens,
        runtime_s=elapsed,
        detail=detail,
    )


def _aggregate(outcomes: list[ScenarioOutcome]) -> dict[str, str | int | float]:
    clean = [o for o in outcomes if o.scenario.category == "clean"]
    breaking = [o for o in outcomes if o.scenario.category == "breaking"]
    fp_count = sum(1 for o in clean if o.false_positive)
    caught_count = sum(1 for o in breaking if o.caught_bug)
    avg_tokens = round(sum(o.tokens for o in outcomes) / max(1, len(outcomes)))
    avg_runtime = sum(o.runtime_s for o in outcomes) / max(1, len(outcomes))
    return {
        "fp": fp_count,
        "clean_total": len(clean),
        "fp_rate": f"{fp_count}/{len(clean)} ({int(100 * fp_count / max(1, len(clean)))}%)",
        "caught": f"{caught_count}/{len(breaking)} ({int(100 * caught_count / max(1, len(breaking)))}%)",
        "avg_tokens": avg_tokens,
        "avg_runtime_s": round(avg_runtime, 2),
    }


def render_results_markdown(
    provider_name: str,
    model_name: str,
    baseline_outcomes: list[ScenarioOutcome],
    swarm_outcomes: list[ScenarioOutcome],
) -> str:
    b_agg = _aggregate(baseline_outcomes)
    s_agg = _aggregate(swarm_outcomes)

    lines = [
        "# Benchmark Results: Single-Prompt Reviewer vs. Blast Radius PR Swarm",
        "",
        f"- **Provider:** `{provider_name}` (`{model_name}`)",
        f"- **Scenarios Evaluated:** {len(SCENARIOS)} (3 clean refactors + 3 silent breaking PRs)",
        "",
        "## Summary Comparison",
        "",
        "| System | False Positives (Clean PR Noise) | True Bugs Caught (Verified) | Avg Tokens / PR | Avg Runtime (s) |",
        "| --- | :---: | :---: | ---: | ---: |",
        f"| Single-Prompt Generic AI Reviewer | {b_agg['fp_rate']} | {b_agg['caught']} (unverified speculation) | {b_agg['avg_tokens']} | {b_agg['avg_runtime_s']:.2f}s |",
        f"| **Blast Radius PR Swarm (3-Agent + Playwright)** | **{s_agg['fp_rate']}** | **{s_agg['caught']} (browser proof)** | **{s_agg['avg_tokens']}** | **{s_agg['avg_runtime_s']:.2f}s** |",
        "",
        "## Per-Scenario Breakdown",
        "",
        "| Scenario | Type | Baseline Reviewer | Blast Radius Swarm | Swarm Runtime |",
        "| --- | --- | --- | --- | ---: |",
    ]

    for b_out, s_out in zip(baseline_outcomes, swarm_outcomes, strict=True):
        b_badge = "Noise comment (FP)" if b_out.false_positive else (
            "Flagged (unverified)" if b_out.caught_bug else ("Missed" if b_out.scenario.category == "breaking" else "Silent")
        )
        s_badge = (
            "Noise comment (FP)"
            if s_out.false_positive
            else (
                f"Caught: {s_out.detail}"
                if s_out.caught_bug
                else ("Missed" if s_out.scenario.category == "breaking" else f"Silent ({s_out.detail})")
            )
        )
        lines.append(
            f"| `{s_out.scenario.name}` | {s_out.scenario.category} | {b_badge} | {s_badge} | {s_out.runtime_s:.2f}s |"
        )

    lines.append("")
    return "\n".join(lines)


def run_benchmark(
    provider_name: str = "gemini",
    app_url: str = "http://127.0.0.1:8000",
    output_path: Path = RESULTS_PATH,
) -> Path:
    provider = create_provider(provider_name)
    baseline_outcomes: list[ScenarioOutcome] = []
    swarm_outcomes: list[ScenarioOutcome] = []

    for idx, scenario in enumerate(SCENARIOS, start=101):
        patch_path = SCENARIOS_DIR / scenario.patch_file
        patch_text = patch_path.read_text(encoding="utf-8")

        b_out = _run_baseline_reviewer(scenario, patch_text, provider)
        baseline_outcomes.append(b_out)

        s_out = _run_swarm_scenario(scenario, patch_path, idx, provider, app_url)
        swarm_outcomes.append(s_out)

        print(
            f"[{scenario.name}] baseline_commented={b_out.commented} "
            f"| swarm_decision={'comment' if s_out.commented else 'silent'} "
            f"| swarm_time={s_out.runtime_s:.2f}s",
            flush=True,
        )

    md = render_results_markdown(
        provider_name=provider.name,
        model_name=getattr(provider, "model", provider.name),
        baseline_outcomes=baseline_outcomes,
        swarm_outcomes=swarm_outcomes,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(md, encoding="utf-8")
    print(f"\nBenchmark report written to {output_path}")
    return output_path


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Compare single-prompt AI PR review vs. Blast Radius PR Swarm."
    )
    parser.add_argument(
        "--provider",
        default="gemini",
        choices=["gemini", "irys", "heuristic"],
        help="LLM provider to benchmark (default: gemini)",
    )
    parser.add_argument(
        "--app-url",
        default="http://127.0.0.1:8000",
        help="Local URL used when auto-starting sample-app",
    )
    parser.add_argument(
        "--output",
        default=str(RESULTS_PATH),
        help="Output Markdown file path",
    )
    args = parser.parse_args()
    run_benchmark(
        provider_name=args.provider,
        app_url=args.app_url,
        output_path=Path(args.output),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
