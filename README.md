# Blast Radius PR Swarm

Noise-free runtime PR verification built on **Stateful Swarms** (shared, persistent plain-JSON blackboard state with zero database or hosted infrastructure) and **Playwright**.

Most AI code review bots flood pull requests with low-signal style nitpicks while missing silent runtime regressions (such as a renamed backend JSON key or SQL column breaking a frontend page). Blast Radius PR Swarm maps a PR's git diff to affected routes, tests **only** those routes in headless Chromium, and enforces a strict **Silence by Default** invariant — posting a single, evidence-backed PR comment only when it captures a reproducible runtime failure.

## Architecture

```mermaid
flowchart TD
    Diff["git diff + lightweight repo map"] --> A1["Agent 1: Blast-Radius Mapper<br/>(swarm/mapper.py)"]
    A1 -->|Writes affected_routes[] & risk_level| BB1[("JSON Blackboard<br/>.blackboard/state.json")]
    BB1 --> A2["Agent 2: Browser Verifier<br/>(swarm/verifier.py)"]
    A2 -->|"0 affected routes: skip Chromium<br/>≥1 route: Playwright + traces"| BB2[("JSON Blackboard<br/>.blackboard/state.json")]
    BB2 --> A3["Agent 3: Gatekeeper Reporter<br/>(swarm/gatekeeper.py)"]
    A3 -->|verified_failures == []| Silent["Exit 0 • 0 PR comments"]
    A3 -->|verified_failures != []| Comment["Upsert 1 PR comment<br/>with screenshot, trace & patch"]
```

## Core Principles

- **Silence by Default:** Clean refactors (docs, CSS, internal helper renames) produce **0 PR comments** and exit `0`.
- **Evidence-Backed Reports Only:** Breaking PRs receive **1 deduplicated comment** (`<!-- blast-radius-swarm-comment -->`) with the exact runtime error or HTTP status, reproduction steps, screenshot & Playwright trace paths, and a minimal unified diff fix.
- **Plain-JSON Shared State (`@iqidis/blackboard-mcp` Compatible):** Every run persists typed Pydantic state transitions (`initialized -> mapped -> verified -> reported`) in `.blackboard/state.json`. `.mcp.json` is pre-configured at the repo root so Claude Code or Codex CLI can inspect or continue runs via `@iqidis/blackboard-mcp`.
- **Pluggable LLM Providers:** Supports `gemini` (`google-genai`, default `gemini-2.5-flash`), `irys` (OpenAI-compatible REST adapter for Irys Long-Context API), and `heuristic` (deterministic offline static-analysis mode).

## Quickstart

### 1. Install Dependencies & Build Demo App

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows:     .venv\Scripts\activate

pip install -e ".[dev]"
playwright install chromium

cd sample-app/frontend
npm install
npm run build
cd ../..
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and populate your API keys:

```bash
cp .env.example .env
# GEMINI_API_KEY=...
# GITHUB_TOKEN=... (only needed when not using --dry-run)
# IRYS_API_KEY=... (optional, for --provider irys)
```

### 3. Run Locally (`--auto-start-app` + `--dry-run`)

```bash
python -m swarm.run \
  --pr 12 \
  --repo owner/blast-radius-swarm \
  --base-ref origin/main \
  --head-ref HEAD \
  --app-url http://127.0.0.1:8000 \
  --provider gemini \
  --state-file .blackboard/state.json \
  --auto-start-app \
  --dry-run
```

To test a specific scenario patch offline without API keys:

```bash
python -m swarm.run \
  --pr 42 \
  --repo owner/blast-radius-swarm \
  --diff-file benchmarks/scenarios/04_breaking_json_key_rename.patch \
  --provider heuristic \
  --auto-start-app \
  --dry-run
```

## GitHub Actions Drop-In CI

`.github/workflows/blast-radius.yml` runs automatically on every `pull_request` (`opened`, `synchronize`). Add `GEMINI_API_KEY` to your repository secrets; `GITHUB_TOKEN` is injected automatically with `pull-requests: write`. Screenshots, Playwright traces, and `.blackboard/state.json` are always uploaded as workflow artifacts.

## MCP Integration (`@iqidis/blackboard-mcp`)

The repository root includes `.mcp.json`:

```json
{
  "mcpServers": {
    "blackboard": {
      "type": "stdio",
      "command": "npx",
      "args": ["@iqidis/blackboard-mcp"]
    }
  }
}
```

## Benchmark Results

Run the built-in benchmark suite across all 6 reproducible scenarios (3 clean PRs + 3 silent breaking PRs):

```bash
python -m benchmarks.compare --provider gemini
# Or offline deterministic run:
python -m benchmarks.compare --provider heuristic
```

<!-- BENCHMARK_TABLE_START -->
Latest live benchmark results (`gemini` / `gemini-3.1-flash-lite` across all 6 scenarios — full per-scenario breakdown in [benchmarks/results.md](benchmarks/results.md)):

| System | False Positives (Clean PR Noise) | True Bugs Caught (Verified) | Avg Tokens / PR | Avg Runtime (s) |
| --- | :---: | :---: | ---: | ---: |
| Single-Prompt Generic AI Reviewer | 1/3 (33%) | 3/3 (100%) (unverified speculation) | 4852 | 22.59s |
| **Blast Radius PR Swarm (3-Agent + Playwright)** | **0/3 (0%)** | **3/3 (100%) (browser proof)** | **5797** | **47.85s** |
<!-- BENCHMARK_TABLE_END -->

### 3-Agent Live Walkthrough: Clean API Addition vs. Breaking Key Rename

Both runs below executed all 3 agents (`Mapper → Verifier → Gatekeeper`) with live `gemini-3.1-flash-lite` + headless Chromium:

| Dimension | Case 1: Clean API Addition (`"currency": "USD"`) | Case 2: Breaking Key Rename (`total_price` → `totalPrice`) |
| --- | --- | --- |
| **Agent 1 (Mapper — Gemini)** | Mapped `["/checkout"]` (`risk: low`) | Mapped `["/checkout"]` (`risk: medium`) |
| **Agent 2 (Verifier — Chromium)** | Tested 1 route → **0 failures** (`7.61s`) | Tested 1 route → **1 `page_error`** (`5.47s`) + `.png` + `.zip` |
| **Agent 3 (Gatekeeper)** | `silent` (0 PR comments, no LLM patch call) | `comment` (Gemini root cause + minimal unified diff) |
| **Total Tokens / Latency** | `5,215` tokens / `9.10s` | `5,981` tokens / `8.40s` |

## Running Unit Tests

```bash
pytest
```
