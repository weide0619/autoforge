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
