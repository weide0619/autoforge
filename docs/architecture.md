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
