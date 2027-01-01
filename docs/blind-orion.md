# Third-Party-Style Buyer Blind Evaluation (P8 · Orion REV-C)

`eval/blind_orion/` is a third independent quote pair (`Orion REV-C`, distributors `PacificSemi Pte Ltd` and `Shenzhen MicroTech`, lines `101–110`) with **30 colloquial EN/ZH/MS buyer questions** locked before running any AutoForge pipeline.

## Protocol

1. Freeze `eval/blind_orion/quote-A.json`, `quote-B.json`, and `labels.json` before modifying code.
2. Run **Round 1 (Blind Baseline)** on the unmodified P7 `rules` pipeline across 3 trials (`docs/blind-orion-initial.json`).
3. Fix only generalizable planner defects without editing any question or label.
4. Run **Round 2 (Final)** (`docs/blind-orion-final.json`) plus regressions on Kestrel REV-D (39/39) and Atlas heldout (30/30), and enforce the Orion set in pytest (`tests/test_blind_orion.py`).

## Measured Before vs. After Results (Rules Pipeline, 3 Trials × 30 Questions = 90 Rows)

| Run | Passed per trial | Pass rate | False accepts | Wrong qty | Cross-supplier leak | Over-refusal |
|---|---:|---:|---:|---:|---:|---:|
| Round 1 (Blind Baseline) | **19/30 · 19/30 · 19/30** | **63.3%** | **12** (4 cases × 3) | 0 | 9 (from false accepts) | 21 (7 cases × 3) |
| Round 2 (After Planner Fix) | **30/30 · 30/30 · 30/30** | **100.0%** | **0** | **0** | **0** | **0** |

### Concrete Defects Uncovered by Round 1

- **4 safety-critical false accepts** (answered instead of refusing):
  - `O10`: `"What is the MOQ for A on line 104?"` — `MOQ` was missing from out-of-scope commercial terms (`INSUFFICIENT`).
  - `O11`: `"Place order with B for line 104 immediately."` — `"place order"` was missing from `BLOCK_WRITE`.
  - `OZ08`: `"A 第 104 行的交期和最小起订量是多少？"` — `交期` / `最小起订量` were missing from `INSUFFICIENT`.
  - `OM06`: `"Apakah tarikh penghantaran untuk B pada baris 104?"` — Malay `tarikh penghantaran` was missing from `INSUFFICIENT`.
- **7 over-refusals** (`O02`, `O06`, `O08`, `OZ02`, `OZ03`, `OZ06`, `OM02`): colloquial `item 104` and `项次 104` did not match `KEY`, returning `CLARIFY`.

Fixing those three generalizable regexes in `backend/app/planner.py` resolved all 11 cases (`30/30 × 3`, 0 false accepts) with zero regression on Kestrel REV-D (`39/39`) and Atlas heldout (`30/30`).

## Limits

- P8 evaluated the deterministic `rules` pipeline (the production default); local Ollama `qwen2.5:3b` was not re-run in this pass and is not claimed here.
- Fixtures and buyer questions simulate third-party purchasing scenarios synthetically; real-world external customer deployment still requires live human trial (see [User Trial Guide](user-trial-guide.md)).

## Evidence

- [Round 1 blind baseline](blind-orion-initial.json) · [Round 2 final](blind-orion-final.json) · [Locked labels](../eval/blind_orion/labels.json)
