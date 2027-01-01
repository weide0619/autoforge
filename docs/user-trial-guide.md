# External User Trial Guide (BOMGuard · FlowEngine · AutoForge)

This kit lets an independent reviewer (procurement engineer, operations lead, or technical interviewer) run an unscripted 10-minute trial against the live three-service stack and record objective friction findings.

## 1. Launch the Stack

**Option A — Docker Compose (recommended on Linux/macOS/Docker Desktop):**
```sh
cd autoforge/deploy
cp .env.example .env   # set passwords/tokens
docker compose -f compose.stack.yaml up --build --wait -d
# Open http://127.0.0.1:8080/
```

**Option B — Local non-Docker gateway + optional temporary HTTPS link:**
Start BOMGuard (`8425`), FlowEngine (`8450` + worker), AutoForge (`8460`), and:
```sh
cd autoforge
uv run python -m uvicorn deploy.local_gateway:app --host 127.0.0.1 --port 8080
# Optional temporary public HTTPS link for a remote reviewer:
cloudflared tunnel --url http://127.0.0.1:8080
```

## 2. Five Unscripted Trial Tasks (Target: 10 Minutes)

Ask the reviewer to complete these without coaching, while recording time-to-complete, hesitation points, and errors:

| # | Task | Starting Point | Pass Criteria |
|---|---|---|---|
| T1 | Inspect Atlas REV-B Supplier A line `001` and `004`, approve line `001` substitute, export Excel | `/bomguard/` | Reviewer identifies why line `001` stays flagged (50 short) and downloads `.xlsx` |
| T2 | Import a messy third-party CSV (`tests/fixtures/blind/spreadsheets/s2_comma_bom.csv` + `s2_comma_quote.csv`) as project `Trial01 / REV-1` | `/bomguard/` → Import quote | Column auto-mapping succeeds without errors; `0047-RES` and `1,200` pcs preserved |
| T3 | Upload distributor PDF (`tests/fixtures/blind/blind-pdf-01-reel-pack.pdf`) and confirm audit; also try wrong-BOM PDF (`blind-pdf-08-wrong-bom.pdf`) | `/bomguard/` → PDF or email | Valid PDF previews 60 pcs with page evidence and confirms; wrong-BOM PDF is blocked |
| T4 | Click **Compare all shortage lines ↗** on Atlas REV-B, inspect FlowEngine DAG, click **Open in AutoForge ↗** | `/bomguard/` → `/flowengine/` → `/autoforge/` | Single-origin handoff completes; 17 shortage lines verified (`flowengine.receipt/v2`) |
| T5 | Start batch with injected failure on Supplier B, approve & export Supplier A independently, recover Supplier B, export B | `/autoforge/` | A export contains only A's lines; B recovers on attempt 2 without touching A's approval |

## 3. Trial Feedback Log Template

Save completed human trial observations as JSON (do not mix automated smoke logs with human trial logs):

```json
{
  "trial_date": "YYYY-MM-DD",
  "reviewer_role": "e.g. hardware buyer / ops engineer / interviewer",
  "environment": "desktop 1440px | mobile 390px | gateway URL",
  "tasks": [
    {"id": "T1", "completed": true, "seconds": 95, "friction": "", "bugs": []},
    {"id": "T2", "completed": true, "seconds": 110, "friction": "", "bugs": []},
    {"id": "T3", "completed": true, "seconds": 120, "friction": "", "bugs": []},
    {"id": "T4", "completed": true, "seconds": 80, "friction": "", "bugs": []},
    {"id": "T5", "completed": true, "seconds": 140, "friction": "", "bugs": []}
  ],
  "top_confusions": [],
  "would_use_again": true
}
```
