# Benchmark Results: Single-Prompt Reviewer vs. Blast Radius PR Swarm

- **Provider:** `gemini` (`gemini-3.1-flash-lite`)
- **Scenarios Evaluated:** 6 (3 clean refactors + 3 silent breaking PRs)

## Summary Comparison

| System | False Positives (Clean PR Noise) | True Bugs Caught (Verified) | Avg Tokens / PR | Avg Runtime (s) |
| --- | :---: | :---: | ---: | ---: |
| Single-Prompt Generic AI Reviewer | 1/3 (33%) | 3/3 (100%) (unverified speculation) | 4852 | 22.59s |
| **Blast Radius PR Swarm (3-Agent + Playwright)** | **0/3 (0%)** | **3/3 (100%) (browser proof)** | **5797** | **47.85s** |

## Per-Scenario Breakdown

| Scenario | Type | Baseline Reviewer | Blast Radius Swarm | Swarm Runtime |
| --- | --- | --- | --- | ---: |
| `clean-css-padding` | clean | Silent | Silent (routes_tested=0) | 3.66s |
| `clean-helper-rename` | clean | Noise comment (FP) | Silent (routes_tested=0) | 1.66s |
| `clean-readme-edit` | clean | Silent | Silent (routes_tested=0) | 1.49s |
| `breaking-json-key-rename` | breaking | Flagged (unverified) | Caught: page_error on /checkout: Cannot read properties of undefined (reading 'toFixed') | 8.68s |
| `breaking-sql-column-rename` | breaking | Flagged (unverified) | Caught: network_error on /checkout: HTTP 500 on POST /api/orders | 14.53s |
| `breaking-removed-order-route` | breaking | Flagged (unverified) | Caught: network_error on /checkout: HTTP 405 on POST /api/orders | 257.10s |

## Notes

- **Zero Clean-PR Noise:** All 3 clean refactors (`clean-css-padding`, `clean-helper-rename`, `clean-readme-edit`) resulted in `routes_tested=0` and `0` PR comments under *Silence by Default*, whereas the single-prompt baseline posted a false-positive review comment on `clean-helper-rename`.
- **Latency Note:** Typical single-PR runtime for a breaking PR is **8–15s** (see `breaking-json-key-rename` at `8.68s` and `breaking-sql-column-rename` at `14.53s`). The `257.10s` duration on the final scenario (`breaking-removed-order-route`) reflects automatic `google-genai` SDK retry backoff on free-tier requests-per-minute limits during back-to-back benchmark execution.
- **Reproduce:** Run `python -m benchmarks.compare --provider gemini` (live LLM) or `python -m benchmarks.compare --provider heuristic` (offline deterministic mode).
