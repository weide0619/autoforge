# A worker timed out. Which draft can a buyer trust?

Atlas needs 100 pieces on line 004. Supplier A quotes 60 pieces and Supplier B quotes 40. The buyer evaluates the offers independently. A follow-up to A must ask for 40 pieces and must keep B's figures private.

## Follow one run

1. **BOMGuard** loads the two synthetic Excel quotes and submits the selected audits in order. The independent shortages are 40 and 60.
2. **FlowEngine** pauses the first worker after calculation and before committing node B. The lease expires. A second process completes attempt 2, and the inspector shows six attempts across five nodes. When the first process resumes, its late submission returns `STALE_ATTEMPT`. The accepted receipt stays unchanged.
3. **AutoForge** reads the receipt, reloads both current audits and checks their metadata, digests and line calculations. Opening the link does not create a case. Selecting A creates one. Reopening returns that case.
4. **A reviewer** approves v1, requests a delivery-date revision and sees the old export return 409. After approval of v2, Chrome downloads the text shown below. A new BOMGuard audit then invalidates v2 as well. The export returns `409 STALE_SOURCE`.
5. **Reverse the selection.** With B in the first slot, the generated request addresses Supplier B and asks for 60 pieces.

![Node B expired on one worker and succeeded on another](02-recovery-1440.png)

![The approved v2 draft and row evidence](04-approved-1440.png)

[Run, attempts, receipt, downloaded body and reverse-order example](handoff.json) · [Separate 24-check API run including tamper rejection](flow-link-e2e.json)

## Reproduce

Keep `bomguard`, `flowengine` and `autoforge` as sibling directories. Install each project's dependencies per its README. Build both React frontends. Use Node 22, the Go toolchain specified in FlowEngine, Python 3.12 and a fresh disposable PostgreSQL database. The harness uses installed Chrome on Windows and Playwright Chromium elsewhere.

Run these commands from AutoForge in PowerShell with `HANDOFF_DATABASE_URL` set to the empty database. The harness runs FlowEngine migrations and writes test runs there. It starts local services on 8475, 8450 and 8460, uses temporary SQLite databases and shuts down the processes at the end.

```powershell
$env:BOMGUARD_PYTHON = (Resolve-Path ../bomguard/.venv312/Scripts/python.exe).Path
node frontend/handoff.cjs ../handoff-results
```

The script uses FlowEngine's `TestProcessChild` test binary for the pause and takeover. Its 1.2 second test lease shortens the drill. The normal worker has no pause endpoint. The browser captures desktop and narrow layouts. The separate API test intentionally changes only the temporary case database.

The browser comparison targets line 004 and one case per run. The workflow label selects the source adapter. Verification establishes consistency with the two reports. The console assumes trusted local services and exports a text file without sending email.
