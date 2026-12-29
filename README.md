# Blast Radius PR Swarm

Noise-free runtime PR verification built on **Stateful Swarms** (shared, persistent plain-JSON blackboard state with zero database or hosted infrastructure) and **Playwright**.

Most AI code review bots flood pull requests with low-signal style nitpicks while missing silent runtime regressions (such as a renamed backend JSON key or SQL column breaking a frontend page). Blast Radius PR Swarm maps a PR's git diff to affected routes, tests **only** those routes in headless Chromium, and enforces a strict **Silence by Default** invariant — posting a single, evidence-backed PR comment only when it captures a reproducible runtime failure.

## Watch the Live Demo

<video src="https://github.com/alilakkadghat/blast-radius-swarm/raw/main/docs/screens/Blast_Radius_PR_Swarm_Launch.mp4" controls="controls" width="100%"></video>

> If the inline player does not load in your viewer, [watch or download the launch walkthrough (`Blast_Radius_PR_Swarm_Launch.mp4`)](docs/screens/Blast_Radius_PR_Swarm_Launch.mp4).

## Who Uses It

| Who | How they use Blast Radius PR Swarm |
| :--- | :--- |
| **Solo developers & startups** | Install [`pr-swarm[bot]`](https://github.com/apps/pr-swarm) + add a 4-line `.blast-radius.yml` to catch silent API/SQL breaks before merging without maintaining brittle E2E suites. |
| **Security-conscious engineering teams** | Drop in [.github/workflows/blast-radius.yml](.github/workflows/blast-radius.yml) so every PR is verified inside their own GitHub Actions runners with zero external hosting. |
| **AI-assisted coding workflows (Claude Code / Codex CLI)** | Inspect, audit, or resume any `.blackboard/state.json` run directly via `@iqidis/blackboard-mcp` ([.mcp.json](.mcp.json)). |

## Use the Published `pr-swarm` GitHub App (2-Minute Setup)

Want to use **Blast Radius PR Swarm** on your own repositories right now with **zero servers to host**?

1. **Install the GitHub App:** Visit **[github.com/apps/pr-swarm](https://github.com/apps/pr-swarm)**, click **Install**, and select the repositories you want verified.
2. **Add `.blast-radius.yml` to your repository root** so `pr-swarm[bot]` knows how to build and start your app:
   ```yaml
   build_command: "npm ci && npm run build"
   start_command: "npm run preview -- --host 127.0.0.1 --port 3000"
   health_url: "http://127.0.0.1:3000"
   app_url: "http://127.0.0.1:3000"
   ```
   *(Works with any stack — FastAPI, Next.js, Vite, Express, Django, etc. See [.blast-radius.yml](.blast-radius.yml) in this repo for a FastAPI + React example.)*
3. **Open a Pull Request:**
   - **Clean PRs** (docs, CSS, safe refactors) → **0 comments** (*Silence by Default*).
   - **Breaking PRs** → **`pr-swarm[bot]`** posts **1 deduplicated comment** with the exact headless-Chromium error, reproduction steps, root cause, and minimal unified diff fix.

## Architecture

```mermaid
flowchart TD
    Diff["git diff + lightweight repo map"] --> A1["Agent 1: Blast-Radius Mapper<br/>(swarm/mapper.py)"]
    A1 -->|"Writes affected_routes and risk_level"| BB1[("JSON Blackboard<br/>.blackboard/state.json")]
    BB1 --> A2["Agent 2: Browser Verifier<br/>(swarm/verifier.py)"]
    A2 -->|"0 routes: skip Chromium<br/>1+ routes: Playwright + traces"| BB2[("JSON Blackboard<br/>.blackboard/state.json")]
    BB2 --> A3["Agent 3: Gatekeeper Reporter<br/>(swarm/gatekeeper.py)"]
    A3 -->|"0 verified failures"| Silent["Exit 0 • 0 PR comments"]
    A3 -->|"1+ verified failures"| Comment["Upsert 1 PR comment<br/>with screenshot, trace & patch"]
```

## Core Principles

- **Silence by Default:** Clean refactors (docs, CSS, internal helper renames, or verified non-breaking API changes) produce **0 PR comments** and exit `0`.
- **Evidence-Backed Reports Only:** Breaking PRs receive **1 deduplicated comment** (`<!-- blast-radius-swarm-comment -->`) with the exact runtime error or HTTP status, reproduction steps, screenshot & Playwright trace paths, and a minimal unified diff fix.
- **Plain-JSON Shared State (`@iqidis/blackboard-mcp` Compatible):** Every run persists typed Pydantic state transitions (`initialized -> mapped -> verified -> reported`) in `.blackboard/state.json`. `.mcp.json` is pre-configured at the repo root so Claude Code or Codex CLI can inspect or continue runs via `@iqidis/blackboard-mcp`.
- **Pluggable LLM Providers:** Supports `gemini` (`google-genai`, default `gemini-2.5-flash`, configurable via `GEMINI_MODEL`), `irys` (OpenAI-compatible REST adapter for Irys Long-Context API), and `heuristic` (deterministic offline static-analysis mode).
- **Drop-In Anywhere:** Run locally via CLI/MCP, inside GitHub Actions with a single workflow file, or across any repository via the hosted **GitHub App (`pr-swarm[bot]`)** + `.blast-radius.yml`.

## Repository Structure

```text
blast-radius-swarm/
├── swarm/                  # Core 3-agent engine (mapper, verifier, gatekeeper, blackboard, providers, CLI)
├── app/                    # Multi-repo GitHub App webhook server (HMAC auth, JWT -> install token, isolated runner)
├── sample-app/             # Self-contained FastAPI + SQLite + React/Vite storefront for instant demos
├── benchmarks/             # 6 reproducible PR patches (3 clean + 3 breaking) + compare.py harness + results.md
├── tests/                  # 20 unit tests (blackboard, mapper, gatekeeper, GitHub App webhook & auth)
├── .github/workflows/      # Automated GitHub Actions PR verification workflow
├── .blast-radius.yml       # Per-repo build/start/health config read by the GitHub App
├── .mcp.json               # @iqidis/blackboard-mcp server configuration
└── Dockerfile              # Production container (Playwright Chromium + Python + Node.js 20) for Cloud Run
```

## Live Proof on This Repository

- **Clean PR (Silence by Default):** [PR #2](https://github.com/alilakkadghat/blast-radius-swarm/pull/2) — 1-line CSS padding change → **0 PR comments**, green check, Chromium skipped.
- **Breaking PR (`pr-swarm[bot]` on Cloud Run):** [PR #4](https://github.com/alilakkadghat/blast-radius-swarm/pull/4) — removed `POST /api/orders` → caught `HTTP 405` on `/checkout` in headless Chromium and posted root cause + minimal unified diff patch.

![pr-swarm[bot] live regression comment on PR #4 with HTTP 405 proof, root cause, and minimal unified diff](docs/screens/pr-swarm-bot-comment.png)

![GitHub App webhook delivery returning 202 Accepted from Google Cloud Run in 0.43s](docs/screens/cloud-run-webhook-202.png)

## What Is Measured, and What Is Not

| Dimension | Status / Evidence | Source |
| :--- | :--- | :--- |
| **False-positive rate on clean PRs (3 scenarios)** | **0/3 (0%)** vs. **1/3 (33%)** for single-prompt generic AI reviewer (live `gemini-3.1-flash-lite`) | [benchmarks/results.md](benchmarks/results.md) |
| **Silent breaking bugs caught with browser proof (3 scenarios)** | **3/3 (100%)** (`TypeError`, `HTTP 500`, `HTTP 405` verified in headless Chromium) | [benchmarks/results.md](benchmarks/results.md) |
| **Live GitHub Actions & Cloud Run GitHub App** | Verified live on [PR #1](https://github.com/alilakkadghat/blast-radius-swarm/pull/1), [PR #2](https://github.com/alilakkadghat/blast-radius-swarm/pull/2), [PR #3](https://github.com/alilakkadghat/blast-radius-swarm/pull/3), and [PR #4](https://github.com/alilakkadghat/blast-radius-swarm/pull/4) (create + deduplicated `PATCH` + `0`-comment silence) | GitHub PRs & Actions |
| **Core unit tests (state transitions, auth, HMAC, gatekeeper)** | **23/23 passing** (`pytest -W error`, zero warnings) | [tests/](tests/) |
| **Unmeasured scope (not claimed)** | Large multi-service enterprise monorepos, visual/CSS layout diffs (skipped by design), and third-party OAuth-gated user flows | Out of current benchmark scope |

## Every Model Call

Blast Radius PR Swarm makes **at most 2 structured-JSON LLM calls per PR**—and **only 1 call on clean PRs**:

| Call | Module | When It Runs | Input | Structured Output |
| :--- | :--- | :--- | :--- | :--- |
| **1. Blast-Radius Mapping** | `swarm/mapper.py` | Once per PR | `git diff` + lightweight static route/schema map | `BlastRadius` JSON (`risk_level`, `affected_routes[]`, allowed Playwright steps) |
| **— Browser Verification** | `swarm/verifier.py` | **0 LLM calls** (skipped entirely if `affected_routes == []`) | `affected_routes[]` from `.blackboard/state.json` | Deterministic Playwright execution + `.png` screenshot + `.zip` trace |
| **2. Root-Cause & Patch** | `swarm/gatekeeper.py` | **Only when `verified_failures > 0`** (0 calls on clean PRs) | PR diff + captured Playwright failure payload | `GatekeeperAnalysis` JSON (summary, offending file, root cause, minimal unified diff) |
| **— Blackboard & GitHub Upsert** | `swarm/blackboard.py`, `app/` | **0 LLM calls** | Typed Pydantic state + GitHub REST API | Atomic JSON persistence + deduplicated `<!-- blast-radius-swarm-comment -->` upsert |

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
# GEMINI_MODEL=gemini-2.5-flash  # optional override
# GITHUB_TOKEN=...               # only needed when not using --dry-run
# IRYS_API_KEY=...               # optional, for --provider irys
```

### 3. Run Locally (`--auto-start-app` + `--dry-run`)

```bash
python -m swarm.run \
  --pr 12 \
  --repo alilakkadghat/blast-radius-swarm \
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
  --repo alilakkadghat/blast-radius-swarm \
  --diff-file benchmarks/scenarios/04_breaking_json_key_rename.patch \
  --provider heuristic \
  --auto-start-app \
  --dry-run
```

## Multi-Repo GitHub App (`pr-swarm[bot]`)

To verify pull requests across **any** repository with 1-click install and a dedicated `[bot]` commenter:

1. **Add `.blast-radius.yml` to the root of each target repository:**
   ```yaml
   build_command: "cd sample-app/frontend && npm ci && npm run build"
   start_command: "python -m uvicorn backend.main:app --app-dir sample-app --host 127.0.0.1 --port 8000"
   health_url: "http://127.0.0.1:8000/health"
   app_url: "http://127.0.0.1:8000"
   provider: "gemini"
   ```
2. **Deploy the webhook server (`Dockerfile` → Google Cloud Run / Railway / Render / Fly.io):**
   - Required environment variables / secrets: `GITHUB_APP_ID`, `GITHUB_PRIVATE_KEY` (or `GITHUB_PRIVATE_KEY_PATH`), `GITHUB_WEBHOOK_SECRET`, `GEMINI_API_KEY` (and optional `GEMINI_MODEL`).
   - **Cloud Run settings:** Enable **"CPU is always allocated"** (`--no-cpu-throttling`) so background verification jobs finish after returning `202 Accepted`, with **`4 GiB` RAM** (`2 GiB` minimum for lightweight apps) and **`2 vCPU`** for Node/Next.js builds + headless Chromium.
   - Orchestrator secrets are automatically stripped from target-repo `build_command` and `start_command` subprocesses (`app/config.py`).
3. **Testing Auth-Gated Routes & Multi-Tenant Credentials:**
   - If your app's affected routes sit behind a login wall, add an optional `auth:` block in `.blast-radius.yml` so Playwright authenticates *before* visiting protected routes (supports `login_api_url` + `login_body`, browser UI `login_url` + `steps`, static `headers`, or `cookies`):
     ```yaml
     auth:
       login_api_url: "/api/auth/login"
       login_body:
         email: "demo@example.test"      # dummy account created by db:seed
         password: "dev-seed-password"   # non-secret dev default, safe in git
     ```
   - **Self-contained seeded test accounts (hosted GitHub App):** Any repo using a disposable test DB can seed a dummy dev account in `build_command` and place those non-secret dev credentials directly in `.blast-radius.yml` — zero manual env-var setup needed on the host.
   - **Sensitive staging credentials (self-hosted GitHub Actions):** Teams that need real staging passwords or private `DATABASE_URL`s should use [.github/workflows/blast-radius.yml](.github/workflows/blast-radius.yml) so all secrets stay inside their own repository's GitHub Secrets (with `${ENV_VAR}` expansion supported in `auth:` for non-orchestrator variables).
   - **Future hosted SaaS upgrade:** For multi-tenant hosted dashboards, per-repo encrypted secrets can be stored per `installation_id` + `repository_id` in KMS / Secret Manager and injected only for that repository's run.
4. **Run the webhook server locally for development:**
   ```bash
   uvicorn app.webhook_server:app --host 0.0.0.0 --port 8080
   ```

## GitHub Actions Drop-In CI

Prefer zero external hosting? [.github/workflows/blast-radius.yml](.github/workflows/blast-radius.yml) runs automatically on every `pull_request` (`opened`, `synchronize`). Add `GEMINI_API_KEY` (and optional `GEMINI_MODEL`) to your repository secrets/variables; `GITHUB_TOKEN` is injected automatically with `pull-requests: write`. Screenshots, Playwright traces, and `.blackboard/state.json` are always uploaded as workflow artifacts.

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

All 23 unit tests (`test_blackboard.py`, `test_mapper.py`, `test_gatekeeper.py`, `test_webhook_app.py`) pass with zero warnings:

```bash
pytest -W error
```

## Credits & Author

- **Author:** Ali — GitHub: [@alilakkadghat](https://github.com/alilakkadghat) · Email: `ali280306@gmail.com`
- **Built with:** [Stateful Swarms](https://github.com/dl1683/irys-stateful-swarms) (`@iqidis/blackboard-mcp`), [Google Gemini](https://ai.google.dev/) (`google-genai`), [Playwright](https://playwright.dev/), [FastAPI](https://fastapi.tiangolo.com/), and [React + Vite](https://vite.dev/).

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) for details.
