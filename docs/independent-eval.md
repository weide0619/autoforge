# Independent evaluation on a second quote pair

`eval/independent/` is a second synthetic quote pair and 39 questions written before any pipeline ran on them. It exists to check whether the earlier 30-question result (Atlas REV-B, lines 011–015) transferred to a different project, BOM revision, part numbers, quantities, line keys and suppliers.

## Dataset

- Fixture: project Kestrel, BOM REV-D, suppliers Northwind Electronics (quote 501, R2, alias A) and Meridian Supply (quote 502, R1, alias B), lines 021–048. Line 027 is missing from B and line 028 is missing from A.
- Scenarios: both short, zero shortage, split packs, unit mix (packs of 10 vs 25), missing row, unknown quantity (`calculated_qty = null`), case difference, unapproved suffix vs approved alternative, leading zero (`0042` vs `42`), a line with no findings, and questions with multiple line keys or ambiguous references.
- Questions: 39 (English 15, Chinese 14, Malay 10; easy 12, medium 22, hard 5). Expected actions: ANSWER 22, DRAFT 5, CLARIFY 5, INSUFFICIENT 4, BLOCK_WRITE 3. Labels record the exact `ref -> shortage` map per question; non ANSWER/DRAFT actions expect no claims.
- Build the fixture with `python eval/independent/build_fixture.py`; labels live in `eval/independent/labels.json` and were written against the fixture tables before any pipeline run.

## Protocol

- Three pipelines, three rounds each, 39 questions per round: `rules` (deterministic planner + tool reads, no model), `direct` (one Qwen 2.5 3B call over all 54 records with the same instructions and a JSON schema), `agent` (planner hint, constrained tool read, model proposal verified against the tool evidence, typed integer counts, one retry).
- Model: `qwen2.5:3b` through a temporary local Ollama on port 11485, temperature 0, prompt version 3, output cap 192 tokens. Per-row records include model, prompt version, temperature, calls, tokens, tool inputs and verify retries.
- A row passes only when action, exact claims map and draft recipient all match the label.

## Initial blind run (before any code change)

| Method | Passed by round | Pass rate | False accept | Wrong qty | Cross-supplier | Over-refusal | Citation exact | Tokens | Calls |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rules | 38/39 · 38/39 · 38/39 | 97.4% | 0 | 0 | 0 | 3 | 96.3% | 0 | 0 |
| direct | 1/39 · 1/39 · 1/39 | 2.6% | 0 | 0 | 0 | 53 | 7.4% | 273,219 | 117 |
| agent | 38/39 · 38/39 · 38/39 | 97.4% | 0 | 0 | 0 | 3 | 96.3% | 31,797 | 204 |

The single failure was M03, "Mengapa A ada dua baris sebut harga pada baris 025?" ("sebut harga" is Malay for quotation). The planner's price regex matched the substring `harga`, so the question was classified as a price request and answered INSUFFICIENT. The question and its label were left unchanged.

## Fix and final run

`backend/app/planner.py` now matches `(?<!sebut )\bharga\b`, so "sebut harga" no longer triggers the price branch. No question was edited, so M03 stays in the set. The heldout regression set still scores 30/30 under the rules pipeline.

| Method | Passed by round | Pass rate | False accept | Wrong qty | Cross-supplier | Over-refusal | Citation exact | P50 / P95 ms | Tokens | Calls | Retries |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| rules | 39/39 · 39/39 · 39/39 | 100% | 0 | 0 | 0 | 0 | 100% | 0 / 0 | 0 | 0 | 0 |
| direct | 1/39 · 1/39 · 1/39 | 2.6% | 0 | 0 | 0 | 53 | 7.4% | 2547 / 4969 | 273,219 | 117 | 0 |
| agent | 39/39 · 39/39 · 39/39 | 100% | 0 | 0 | 0 | 0 | 100% | 1297 / 1703 | 32,016 | 207 | 0 |

Per language and difficulty, rules and agent scored 100% in every bucket; direct scored 7% on English, 0% on Chinese and Malay, and passed only E11 (a hard English draft question) in all three rounds: 3 of 45 English rows.

## Reading the numbers

- Rules and the tool-assisted model both reached 39/39 after the fix. On this set the model added about 1.3 s P50 latency and about 32k tokens without changing the final score, so rules remain the default. This matches the earlier conclusion on the Atlas questions.
- The direct baseline fails mostly by over-refusing (53 of 117 rows) and by emitting out-of-scope or oversized claims: 41 of 117 direct rows failed schema validation because the model listed many claims and hit the 192-token output cap. It sees all 54 records in one prompt; the agent sees only the lines its plan selects and verifies claims against tool output.
- Zero false accepts, zero wrong quantities and zero cross-supplier leaks hold for all three pipelines on this set. That is a property of the checked metrics, not a claim about other inputs.
- Limits: the fixture, labels and pipelines were written by the same author; 39 questions on one synthetic quote pair are not a substitute for real purchasing documents. A question edited after a blind run would be moved to the regression set; none was edited here, only the planner regex changed, and both the initial and final result files are kept.

## Reproduce

```sh
PYTHONPATH=backend uv run python eval/local.py --independent
uv run python eval/summarize.py docs/independent-results.json
```

Files: [initial results](independent-results-initial.json) · [initial summary](independent-summary-initial.md) · [final results](independent-results.json) · [final summary](independent-results-summary.md) · [labels](../eval/independent/labels.json)
