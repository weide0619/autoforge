# AutoForge

[![CI](https://github.com/weide0619/autoforge/actions/workflows/ci.yml/badge.svg)](https://github.com/weide0619/autoforge/actions/workflows/ci.yml)

A local procurement investigation desk. Compare quotes, trace shortages to original rows, and approve a follow-up draft for exactly one supplier. The demo uses [BOMGuard](https://github.com/weide0619/bomguard) reports from Atlas REV-B.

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

## Verification

Local results include 23 Python tests at 88.52% statement coverage, a Chrome workflow, and a live read of the existing BOMGuard demo through approval and export. One service process owns the local workspace. Identity is a self-entered reviewer name. Resume retries inference using the saved source, with a fresh per-attempt budget.

```sh
uv run ruff check backend tests eval
uv run pytest --cov=backend/app --cov-fail-under=85
cd frontend
npx playwright install chromium
uv run --project .. npm test
```

Windows tests use installed Chrome. [Mobile view](docs/mobile.png) · [Approval](docs/approval.png) · [Fixture license](fixtures/BOMGuard-LICENSE.txt) · [Inter license](docs/Inter-license.txt)
