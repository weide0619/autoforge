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
