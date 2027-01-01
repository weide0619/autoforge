# Decisions and failure cases

## Route with limited tools

One question can address one three-digit line across one or two suppliers. Explicit action and scope checks run on the server. The model can propose a lookup or follow-up through a structured plan. The executor selects a read function from the validated scope. There is no mail transport or upstream approval tool. The app constructs draft text from one supplier's record.

## Preserve zero

The original claim schema allowed null on any row. In the first evaluation Qwen often reported null when the report stated a shortage of zero. After a second mismatch the case went to review. Now a batch of known values uses an integer-only field. If quantities are unavailable, null stays meaningful. The policy compares every cited reference and quantity against the tool results even when output passes schema validation.

## Audit a correction

The scripted replay asks for Supplier A on line 004 and proposes 60 missing pieces. The actual shortage is 40. The validator blocks the mismatch, accepts a corrected proposal and uses the source value in the draft. The investigator sees both checks. This fault injection is independent of model runs.

## Review a specific version

The draft digest covers the case ID, revision, content and source snapshot digest. A decision is unique to a draft. Concurrent conflicting decisions serialize under BEGIN IMMEDIATE. A revision requires new approval. Export recomputes the digest before returning the stored text. No network call occurs inside a write transaction.

## Evaluation boundaries

The 30 synthetic questions remap the first five lines of each source report to 011–015. Three trials use the same prompts and records. The score checks action, referenced line IDs, shortages and draft recipient. It does not grade free-form writing quality. The direct baseline receives ten records with demand, quantity and rules. The agent gets constrained supplier and line slots, tool results and a validation retry. The comparison measures whole pipelines, including prompt and schema differences. Results after the schema change are regression measurements on the same cases. Additional unseen purchasing documents would be needed to estimate transfer to other layouts.

## Persist every model step before the call

Each attempt writes a row per step into `steps(case_id, attempt, step, tool, tool_version, request_digest, input_digest, state, result, tokens, reserved, reused)`. A model call is committed as INTENT before the request leaves the process and marked DONE with its result and token usage afterwards. If the call fails, the row becomes FAILED and keeps the reserved estimate with `tokens = null`, so an interrupted call is recorded as unknown usage rather than zero. A row left as INTENT by a crashed process is marked UNKNOWN on startup.

On resume, a DONE step is reused only when the tool, tool version, request digest and snapshot digest all match. The plan call and the verified claim proposal are read-only model outputs, so a resumed attempt reuses a completed plan instead of paying for it again; a FAILED verify is recomputed. Tool reads (`get_line`, `compare_line`) are journaled with the same table and tool version `1`.

## Cumulative budget and resume limits

`LocalModel` receives the case's cumulative model calls and reserved bytes from earlier attempts, so the per-case budget (4 calls, 12,000 estimated bytes) applies across resumes instead of resetting on every attempt. `POST /api/cases/{id}/resume` refuses with 409 when the cumulative budget is exhausted or when a case has already been resumed three times. A second concurrent resume with the same version loses the version check and returns 409.

## Adapter failure cases

`Reports.live` reads `/api/quotes` and then each audit by run id. Missing fields, a repeated alias, an invalid JSON body and a version mismatch (quote revision, run id, BOM revision, supplier) are rejected before a case is created: the API answers 422. An upstream disconnect answers 503. If the source evidence changes while the version metadata stays the same, approval and export recompute the snapshot digest and answer 409 STALE_SOURCE, so an approval never survives a changed finding.

## Independent evaluation set

`eval/independent/` holds a second quote pair (project Kestrel, BOM REV-D, suppliers Northwind and Meridian, lines 021–048) and 39 questions in English, Chinese and Malay written before any pipeline run. `eval/score.py` accepts `fixture`, `labels_path` and `output_path`, and keeps the original heldout mapping as the regression set. `eval/summarize.py` reports pass rate by trial, language and difficulty, false accepts, wrong quantities, cross-supplier leaks, over-refusals, citation exactness, latency percentiles, tokens, calls and retries. Results before and after the Malay planner fix are kept side by side; see `docs/independent-eval.md`.

## FlowEngine receipt link

`POST /api/cases` accepts an optional `flow_run_id`. The server reads `GET {FLOWENGINE_URL}/v1/runs/{id}/receipt` (read-only, default `http://127.0.0.1:8450`), then verifies the envelope against the snapshot reports before any case row is written:

- schema version is `flowengine.receipt/v1` and state is `SUCCEEDED` (a pending or failed run answers 409 from FlowEngine and is rejected);
- `input_digest` equals `sha256` of canonical `{"reports":[A,B]}` for the snapshot reports (shared rule: compact UTF-8 JSON, sorted keys, no ASCII escaping; `fixtures/receipt-vector.json` is asserted by both the Go and Python suites);
- the two report entries match supplier, project, BOM revision and id, quote id/revision, audit run id and each report's canonical digest;
- `line_key` exists in both reports with a verifiable quantity, and each `shortage` equals `max(0, need - qty)` from the source rows; quotes must list exactly the two suppliers.

Any mismatch returns 409 and creates no case. A case is keyed by `(flow_run_id, snapshot digest)`: repeating the same question returns the original case regardless of the Idempotency-Key, while a different question for the same run returns 409. The verified summary is stored with the case (`flow` in API responses) and recorded as a `flow_receipt` step. Approval and export recompute the snapshot digest, so editing the stored snapshot afterwards answers 409 STALE_SOURCE for both. `scripts/flow_link_e2e.py` runs the real two-service acceptance and writes `docs/flow-link-e2e.json`.

## Batch receipts and supplier isolation

`POST /api/batches` accepts `flowengine.receipt/v2` runs whose source is `bomguard-batch`. Before any row is written, `flowlink.verify_batch` checks the schema, source, state, canonical input digest over the two live reports, report metadata and digests, sorted `line_keys`, per-line `quotes` (one per supplier, shortage equal to `max(0, need - qty)`), `individually_sufficient`, and each `SupplierSummary` against the accepted lines and totals. A run that fails any check returns 409 and creates no batch.

Supplier isolation is structural rather than a presentation rule. Each `batch_cases` row stores only its own supplier name and its own shortage lines; the draft is produced by `batch_followup` from that single `SupplierSummary` and contains only that supplier's greeting, lines and total. There is no code path that receives both suppliers' lines when drafting. A draft digest covers batch ID, alias, version, content and snapshot digest. `check_batch_draft` recomputes the two deterministic variants (availability or delivery) at decision and export time, so a stored draft that drifted from the verified lines is rejected with `STALE_SOURCE` instead of being approved.

Batches are keyed by request key and by `(flow_run_id, snapshot digest)`. Repeating the same request returns the original batch; the same run with a different payload returns 409. Live batches re-read both BOMGuard quotes before every decision and export and compare the canonical snapshot digest, so an audit change after drafting blocks both.

## Partial failure recovery

Each supplier case moves through `PENDING`/`INVESTIGATING` → `NEEDS_REVIEW` → `APPROVED`/`REJECTED`, with `INTERRUPTED` as a recoverable failure state. A failure while drafting one supplier sets only that case to `INTERRUPTED` with its error; the other supplier's draft and decision are untouched, and the batch state becomes `PARTIAL`. `POST /api/batches/{id}/recover` selects only `INTERRUPTED` cases, increments their `attempts`, clears the error and leaves `version` and every other case unchanged; when nothing is interrupted it returns 409. Recovery then re-drafts the failed supplier and records `CASE_RESUMED`, `CASE_RECOVERED` and `BATCH_RECOVERED`. The demo's fault injection (`fault.supplier`, `stage: "draft"`) goes through the same path and marks its event `injected: true` so a drill is never mistaken for an upstream outage.

## Whole-batch audit trail

`batch_events` is append-only and records batch-level transitions (`BATCH_CREATED`, `BATCH_PARTIAL`, `BATCH_RECOVERED`, `BATCH_NEEDS_REVIEW`, `BATCH_COMPLETED`, …) and case-level actions (`CASE_STARTED`, `DRAFT_CREATED`, `CASE_INTERRUPTED`, `CASE_REVISED`, `APPROVED`, `REJECTED`, `EXPORTED`) with alias, supplier and JSON detail. `GET /api/batches/{id}` returns the full view; `audit_digest` is the sha256 of canonical JSON of that view, so identical reads produce the same digest and any stored change alters it. The digest is an integrity check for a local SQLite file, not a signature: anyone with write access to the file can rewrite both rows and digest.

## Crash windows between creation and drafting

Creating a batch and drafting its supplier cases are separate transactions: `create_batch` commits the batch row and two `PENDING` cases, then `execute_batch` claims `PENDING` cases and writes drafts inside one `BEGIN IMMEDIATE` transaction. A process killed between those two steps leaves an `INVESTIGATING` batch with `PENDING` cases; a process killed inside the drafting transaction rolls back to the same state, because no draft or state change was committed. Before P6, replaying the same `Idempotency-Key` only returned that pending batch and `recover` accepted only `INTERRUPTED`, so the batch could not progress without manual database edits.

Two changes close the window without adding a background daemon. First, `POST /api/batches` with a known key and identical fingerprint checks for `PENDING` cases and, if any exist, calls `execute_batch` before returning; a `PARTIAL` or `COMPLETED` batch has no pending cases and is returned unchanged, so an intentional fault injection is never retried by a replay. Second, `POST /api/batches/{id}/recover` selects `INTERRUPTED` and `PENDING` cases, so a crashed batch can also be resumed explicitly. Both paths run under the same write lock and transaction, and a second concurrent replay sees no pending cases after the first commits. `scripts/batch_crash_e2e.py` provides the evidence with real child processes killed via `os._exit(137)`: after-commit and mid-transaction crashes both leave two pending cases, replay drafts both suppliers on attempt 1 with one batch and two cases, and `PRAGMA integrity_check` returns `ok`. Limits: SQLite and the single-process write lock serialize execution, so this covers process death, not two servers drafting the same batch concurrently; there is no automatic startup sweep, recovery happens on replay or explicit `recover`.

## Concurrency races and the single-writer bottleneck

Every batch write goes through the process write lock and `BEGIN IMMEDIATE`, and each endpoint re-reads the case state inside that transaction. Four races are exercised against the live HTTP server in `scripts/batch_concurrency_e2e.py` (8/8 checks): eight concurrent creates with the same `Idempotency-Key` all return the same batch and draft each supplier once (one `BATCH_CREATED`, two `CASE_STARTED`, two `DRAFT_CREATED`); six concurrent approvals with different reviewers produce exactly one 200 and five 409, one `APPROVED` event and one recorded reviewer; five concurrent `recover` calls on a crashed batch produce one 200 and four 409; and four concurrent creates for one FlowEngine run with differing payloads produce one 200 and three 409, leaving one batch and two cases.

One subtlety: the same body with a different `Idempotency-Key` is treated as a replay, not a conflict, because the batch is keyed by `(flow_run_id, snapshot digest)` and returns the existing batch. A conflict requires a different payload for the same run. This is why the run-lock race test uses distinct `fault` payloads instead of only distinct keys.

`scripts/batch_bench.py` measures where the cost goes. Using the Atlas fixture (17 shortage lines, two drafts per batch), twelve batches per level, warmup excluded, in-process threads on a temporary SQLite file: 1/2/4 threads gave 12.9 / 15.2 / 16.7 batches/s with median latency 80 / 127 / 235 ms and P95 83 / 142 / 250 ms; all 74 drafts were present and `integrity_check` was `ok`. Throughput stays in a narrow band while latency grows with concurrency, which matches a single writer: extra threads wait for the lock rather than doing useful parallel writes. The numbers cover drafting and commit only (no HTTP, BOMGuard or FlowEngine), were measured on one local Windows machine with a temporary database, and are not a production capacity claim. If concurrent write throughput mattered, the next step would be moving batch state to PostgreSQL with row-level locking or sharding by batch; SQLite remains the deliberate single-workstation choice.
