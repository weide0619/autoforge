# AutoForge

[![CI](https://github.com/weide0619/autoforge/actions/workflows/ci.yml/badge.svg)](https://github.com/weide0619/autoforge/actions/workflows/ci.yml)

A local procurement investigation desk. Compare quotes, trace shortages to original rows, and approve a follow-up draft for exactly one supplier. The demo uses [BOMGuard](https://github.com/weide0619/bomguard) reports from Atlas REV-B.

![Replay the blocked claim, approve, then revise](docs/demo.gif)

[Watch the 3-service walkthrough video (MP4)](docs/walkthrough.mp4) · [P7 single-origin gateway portal](docs/gateway-portal.png) · [Deployment guide](docs/deployment.md) · [External user trial guide](docs/user-trial-guide.md)

![Supplier comparison](docs/desktop.png)

## Run locally

Use Python 3.12, uv and Node 22. From the repository root run

```sh
uv sync --frozen
npm --prefix frontend ci
npm --prefix frontend run build
uv run python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8460
```

Open [AutoForge](http://127.0.0.1:8460). Rules mode uses bundled data. For Local AI, run Ollama with qwen2.5:3b installed at the default localhost endpoint. OLLAMA_URL can point to your own running local server. The app passes the question and selected evidence to the configured model. The SQLite path defaults to data/cases.db and can be overridden with AUTOFORGE_DB.

1. Compare line 004. Select Supplier B and trace the missing 60 pieces to row 5. Try Split packs and Part number.
2. Select **Replay an error**. A scripted model proposes B's shortage for A. Inspect the blocked claim in the execution log. The corrected draft requests 40 pieces from A.
3. Enter a reviewer, approve and download the text. Refresh, then revise the request. The previous approval no longer applies.

The example UI uses aliases A and B for its saved reports. For a live source, set BOMGUARD_URL (default http://127.0.0.1:8425), then POST /api/cases with an Idempotency-Key header and JSON containing question, mode and quote_ids, e.g. [1,2] for those two catalog IDs. The first ID is alias A. The adapter reads the latest audit of each and checks for changes before approval and export. See [interactive API docs](http://127.0.0.1:8460/docs).

## What the evaluation found

30 synthetic questions in English, Chinese and Malay, repeated three times on the same records. Each pass requires the expected action, exact references, missing quantities and draft recipient. A zero shortage was repeatedly converted to null by the original nullable schema. Enforcing integer output when source counts are known eliminated that failure on the rerun.

| Pipeline | Passed by round | P50 / P95 ms | Model calls | Tokens |
|---|---|---:|---:|---:|
| Rules | 30 / 30 / 30 | <1 / <1 | 0 | 0 |
| Qwen 2.5 3B direct | 1 / 0 / 0 | 1625 / 2375 | 90 | 53,304 |
| Tools, nullable counts | 24 / 24 / 24 | 1280.5 / 1891 | 168 | 25,383 |
| Tools, typed counts | 30 / 30 / 30 | 1273.5 / 1750 | 153 | 24,072 |

Rules remain the default. On these narrow templates the model added latency without improving the final score. The direct model overused BLOCK_WRITE in this prompt format. The typed result is a regression on previously examined questions. Timings cover local pipeline work and exclude browser and HTTP application overhead. Token totals combine reported input and output usage.

[Original comparison](docs/heldout-results.json) · [Typed rerun](docs/typed-results.json) · [Method and limitations](docs/engineering-decisions.md) · [Architecture](docs/architecture.md)

To reproduce on Windows with the model installed, from the repository root run

```powershell
$env:PYTHONPATH = "backend"
uv run python eval/local.py --heldout
uv run python eval/local.py --heldout --typed
```

The evaluation launches a temporary local Ollama process on 127.0.0.1:11485. The scripts replace their result files. The earlier intent-run and assisted-run files are exploratory ten-question traces with prior prompt versions.

## Independent evaluation

A second synthetic quote pair (Kestrel REV-D, suppliers Northwind and Meridian, lines 021–048) with 39 questions in English, Chinese and Malay was written before any pipeline ran on it. `eval/score.py` now takes `fixture`, `labels_path` and `output_path`; `eval/summarize.py` reports pass rate by trial, language and difficulty plus false accepts, wrong quantities, cross-supplier leaks, over-refusals, citation exactness, latency, tokens, calls and retries.

| Method | Passed by round | False accept | Wrong qty | Cross-supplier | Over-refusal | Citation exact | P50 / P95 ms | Tokens |
|---|---|---:|---:|---:|---:|---:|---|---:|
| Rules | 39/39 · 39/39 · 39/39 | 0 | 0 | 0 | 0 | 100% | 0 / 0 | 0 |
| Qwen 2.5 3B direct | 1/39 · 1/39 · 1/39 | 0 | 0 | 0 | 53 | 7.4% | 2547 / 4969 | 273,219 |
| Tools + Qwen 2.5 3B | 39/39 · 39/39 · 39/39 | 0 | 0 | 0 | 0 | 100% | 1297 / 1703 | 32,016 |

The blind run scored 38/39 for rules and tools: Malay "sebut harga" (quotation) matched the price regex and was answered INSUFFICIENT. Fixing the regex (no question was edited) brought both to 39/39; the heldout regression set still scores 30/30. Rules remain the default because the model again added latency and tokens without changing the score. The direct baseline mostly over-refuses and overflows its output cap when it lists many claims. Both the initial and final result files are kept. [Method, initial run and limits](docs/independent-eval.md) · [Initial summary](docs/independent-summary-initial.md) · [Final summary](docs/independent-results-summary.md)

A third locked blind set (**Orion REV-C**, `eval/blind_orion/`, 30 colloquial EN/ZH/MS buyer questions covering `item`/`项次`, MOQ, lead time, Malay delivery dates, and `"place order"`) scored **19/30** per round (12 false accepts across 3 trials) on the unmodified P7 rules planner. Fixing three generalizable regexes in `backend/app/planner.py` (without editing any question or label) brought Orion REV-C to **30/30 × 3 rounds** with 0 false accepts, 0 wrong quantities, and 0 cross-supplier leaks while keeping Kestrel REV-D at 39/39 and Atlas heldout at 30/30. [Orion blind evaluation](docs/blind-orion.md) · [External user trial guide](docs/user-trial-guide.md)

## Recovery, steps and adapter limits

- Each model call is journaled in `steps(case_id, attempt, step, tool, tool_version, request_digest, input_digest, state, result, tokens, reserved)`: INTENT before the request, DONE afterwards, FAILED with `tokens = null` and the reserved estimate when the call fails. A resumed attempt reuses a DONE step only when tool, tool version, request digest and snapshot digest all match; a failed verify is recomputed.
- The model budget is cumulative across resumes (4 calls, 12,000 estimated bytes) and `POST /api/cases/{id}/resume` returns 409 when it is exhausted or after three resumes. A concurrent second resume with the same version returns 409.
- `Reports.live` rejects missing fields, a repeated alias, invalid JSON and version mismatches with 422, and answers 503 when the upstream is unreachable. A finding that changes while the version metadata stays the same invalidates approval and export with 409 STALE_SOURCE.

## FlowEngine receipt link

[See the worker takeover and approved draft](docs/handoff.md) · [Browser test](frontend/handoff.cjs)

`GET /api/flows/{run_id}` verifies the receipt without creating a case. A live receipt requires both current BOMGuard reports in the original order. The first quote is alias A, the second B. The desk displays the actual supplier alongside the alias. One explicit draft recipient and one matching line are required. A wrong line, a mixed request or an unavailable quantity cannot reserve a case. A verified run opens its existing case when revisited.

`POST /api/cases` accepts an optional `flow_run_id` and reads `GET {FLOWENGINE_URL}/v1/runs/{id}/receipt` (default `http://127.0.0.1:8450`). Before a case is created the envelope is verified against the snapshot reports: schema `flowengine.receipt/v1`, state SUCCEEDED, canonical input digest over both reports, report metadata and per-report digests, line key present in both reports with each shortage equal to `max(0, need - qty)`, and exactly one quote per supplier. A mismatch returns 409 and creates no case; a failed run returns 409; an unreachable FlowEngine returns 503. Cases are keyed by `(flow_run_id, snapshot digest)`: repeating the question returns the same case, another question for the same run returns 409. Approval and export recompute the snapshot digest, so editing the stored snapshot answers 409 STALE_SOURCE for both. `scripts/flow_link_e2e.py` drives both live services; the recorded run is in [flow-link-e2e.json](docs/flow-link-e2e.json) (24 checks). The digest rule is pinned by `fixtures/receipt-vector.json`, asserted by both Go and Python tests.

## Multi-line batches and independent supplier drafts

A batch investigates every shortage line of two suppliers in one run, but drafts, approvals and exports stay per supplier.

- `GET /api/batch-flows/{run_id}` previews a `bomguard-batch` receipt without writing anything: it verifies the `flowengine.receipt/v2` envelope against the live BOMGuard quotes and returns each supplier's isolated shortage lines, plus any existing batch ID for that run.
- `POST /api/batches` with `{"flow_run_id": "…", "quote_ids": [1, 2]}` and an `Idempotency-Key` verifies the envelope again, creates the batch and runs both supplier cases. `(flow_run_id, snapshot digest)` is unique, so replaying the same request returns the same batch. Add `"fault": {"supplier": "B", "stage": "draft"}` to simulate a drafting failure for one supplier.
- Each case (`A` and `B`) holds only its own supplier's shortage lines. `GET /api/batches/{id}` returns the supplier cases, isolated drafts, decisions and the whole-batch event log with an `audit_digest`.
- A failed supplier becomes `INTERRUPTED` while the other stays `NEEDS_REVIEW`; the batch reports `PARTIAL`. `POST /api/batches/{id}/recover` retries only interrupted cases and increments their attempt counter. A supplier already approved keeps its draft, decision and digest.
- If the process dies after the batch row is committed but before drafting starts (or inside the drafting transaction, which rolls back), cases stay `PENDING` in an `INVESTIGATING` batch. Replaying the same `POST /api/batches` request with the same `Idempotency-Key` resumes those pending cases; `recover` also accepts `PENDING` cases so a crashed batch can be resumed explicitly. A batch that is already `PARTIAL` or `COMPLETED` is returned unchanged on replay, so an intentional failure is not silently retried.
- `POST /api/batches/{id}/cases/{alias}/drafts` revises one supplier's draft (`availability` or `delivery` topic) and clears its decision. `POST /api/batches/{id}/cases/{alias}/decision` records `approve`/`reject` bound to the draft version and digest. `GET /api/batches/{id}/cases/{alias}/export` returns text only after approval and only with that supplier's lines. `GET /api/batches/{id}/audit` returns the same audit view as the batch detail.
- Decisions and exports re-verify the stored snapshot, envelope and draft, then re-read the live BOMGuard quotes; a changed audit answers 409 `STALE_SOURCE`.

Drafts are deterministic local templates built from the supplier's own `SupplierSummary` — no model is called. The demo's injected failure marks its event `injected: true`; it is a recovery drill, not a real upstream outage. Limits: exactly two suppliers, 1–50 lines per batch, self-entered reviewer name, one local process owns the SQLite file.

![Injected failure for Supplier B while A is ready](docs/batch-partial.png)

![Both suppliers approved and exported independently](docs/batch-completed.png)

## Deployment, reverse proxy, auth and observability

AutoForge includes a multi-stage `Dockerfile` and the full three-service deployment bundle under `deploy/` (`compose.stack.yaml`, Nginx single-origin gateway, Prometheus scrape + alert rules, and `deploy/local_gateway.py` for non-Docker hosts). See [Deployment guide](docs/deployment.md).

- Health & metrics: `GET /healthz`, `GET /readyz`, `GET /api/config`, and Prometheus-format `GET /metrics` (`autoforge_http_requests_total`, `autoforge_http_request_duration_seconds`, `autoforge_auth_rejected_total`, `autoforge_rate_limited_total`, `autoforge_cases_total{state}`, `autoforge_batches_total{state}`).
- Optional security controls (opt-in via env vars; unset keeps local workstation mode): `AUTOFORGE_AUTH_TOKENS`, `AUTOFORGE_BASIC_AUTH`, `AUTOFORGE_RATE_LIMIT_RPM`, `AUTOFORGE_TRUST_PROXY=1`, `AUTOFORGE_METRICS_PUBLIC=1`, `BOMGUARD_API_TOKEN`, `FLOWENGINE_API_TOKEN`, and `FLOWENGINE_PUBLIC_URL`.
- Full-stack acceptance (`scripts/stack_e2e.py`) runs in GitHub Actions (`stack` job) against the live 7-container Compose stack (PostgreSQL 16 + BOMGuard + FlowEngine API + 2 workers + AutoForge + Nginx gateway + Prometheus), verifying single-origin routing, 401/200 auth, 403 edge metrics isolation, 429 rate limiting, end-to-end 17-line batch execution, and Prometheus target health.

## Verification

Local results include 92 Python tests at 91.00% statement coverage (including the P8 locked Orion REV-C blind regression gate), four Chrome Playwright tests (the original desk flow, two batch flows with mock data and a crashed-pending resume flow), a live local reverse-proxy smoke test (`deploy/local_gateway.py` with auth, internal token forwarding, rate limiting and metrics), and a live read of the existing BOMGuard demo through approval and export. One service process owns the local workspace in standalone mode; deployed mode adds Bearer/Basic auth and per-IP rate limiting via environment variables. Resume retries inference using the saved source with the cumulative per-case budget.

The P5 batch path adds `scripts/batch_flow_e2e.py`, a live three-service run against BOMGuard, FlowEngine (serve + worker) and AutoForge: **21/21** checks, recorded in [batch-e2e.json](docs/batch-e2e.json) (17 union shortage lines, A 540 pieces / B 480, injected B failure, A approved independently, only B recovered on attempt 2, both exported, `STALE_SOURCE` after an upstream change). `scripts/batch_browser_e2e.cjs` drives the same path in real Chrome from the BOMGuard button to both downloads: **11/11** checks, recorded in [batch-browser-e2e.json](docs/batch-browser-e2e.json). Screenshots: [FlowEngine batch run](docs/batch-flowengine.png) · [Partial failure](docs/batch-partial.png) · [Completed](docs/batch-completed.png).

The P6 crash-window run `scripts/batch_crash_e2e.py` kills a real child process with `os._exit(137)` at two points — after the batch commit and inside the drafting transaction after the first supplier was computed — then resumes through the live AutoForge HTTP API: **12/12** checks, recorded in [batch-crash-e2e.json](docs/batch-crash-e2e.json). Both crash points leave one `INVESTIGATING` batch with two `PENDING` cases and no draft rows; replaying the same `Idempotency-Key` drafts both suppliers on attempt 1 with one batch/two cases, SQLite reports `integrity_check = ok`, and explicit `recover` resumes pending cases with `CASE_RESUMED` events.

`scripts/batch_concurrency_e2e.py` fires real parallel HTTP requests against the live three-service stack: **8/8** checks, recorded in [batch-concurrency-e2e.json](docs/batch-concurrency-e2e.json). Eight same-key creates return one batch and draft each supplier once; six concurrent approvals record exactly one decision (1×200, 5×409); four differing payloads for one FlowEngine run link one batch (1×200, 3×409); five concurrent recover calls on a crashed batch resume it once (1×200, 4×409). The batch-run latency sample in that file (6 runs, P50 234 ms, P95 271 ms) covers BOMGuard → FlowEngine → worker and is informational, not a benchmark. `scripts/batch_bench.py` measures the local bottleneck in [batch-benchmark.json](docs/batch-benchmark.json): drafting one 17-line batch (two supplier drafts) at 1/2/4 threads gives 12.9 / 15.2 / 16.7 batches/s and median latency 80 / 127 / 235 ms — extra threads queue behind the single SQLite writer instead of adding throughput.

```sh
uv run ruff check backend tests eval
uv run pytest --cov=backend/app --cov-fail-under=85
cd frontend
npx playwright install chromium
uv run --project .. npm test
```

Windows tests use installed Chrome. [Mobile view](docs/mobile.png) · [Approval](docs/approval.png) · [Fixture license](fixtures/BOMGuard-LICENSE.txt) · [Inter license](docs/Inter-license.txt)
