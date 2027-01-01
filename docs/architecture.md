# Investigation lifecycle

```mermaid
flowchart LR
  A[Question and quote pair] --> B[Freeze reports]
  B --> C[Extract scope and line]
  C --> D[Rules / local intent / error replay]
  D --> E[Read source facts]
  E --> F[Verify claims]
  F --> G[Evidence with source rows]
  F --> H[Draft for one supplier]
  H --> I[Review digest and revision]
  I --> J[Local text export]
```

A single FastAPI process stores cases, attempts, drafts and decisions in SQLite WAL. The case contains immutable input JSON and the result with its tool steps and evidence. Each request key binds the normalized input. A retry with another question conflicts. A restart marks open investigations interrupted. A versioned resume starts another attempt on saved input. It may repeat inference and incur additional local compute.

The browser uses two Atlas demo snapshots. The optional API adapter takes quote IDs in alias order, checks the catalog against each returned run and re-reads the source before approval and download. A source update after the last check is possible. The web app is designed for one local reviewer. Reviewer names are self-entered.

See [API](../backend/app/main.py), [storage](../backend/app/db.py), [model adapter](../backend/app/provider.py), and [source contract](../backend/app/reports.py).

## Batch investigation (P5)

```mermaid
flowchart LR
  Receipt[flowengine.receipt/v2] --> Verify[Verify envelope vs live quotes]
  Verify --> Batch[(batches)]
  Batch --> A[batch_cases A: own lines only]
  Batch --> B[batch_cases B: own lines only]
  A --> DA[Draft A]
  B --> DB[Draft B]
  DA --> JA[Decision A]
  DB --> JB[Decision B]
  A -. failure .-> I[INTERRUPTED]
  I --> R[Recover only interrupted]
  R --> DB
  Batch --> Events[(batch_events + audit_digest)]
```

A batch is created from a verified `flowengine.receipt/v2` run and splits into two independent supplier cases keyed by `(batch_id, alias)`. Each case stores only its own supplier's shortage lines; drafting, revision, approval, export and failure recovery operate on one case at a time. A case-level failure marks only that supplier `INTERRUPTED`, leaving the other supplier's draft or approval untouched; `recover` retries only interrupted cases. Every transition appends to `batch_events`, and the batch view exposes an `audit_digest` over the returned state. Live batches re-read the BOMGuard quotes before decisions and exports.
