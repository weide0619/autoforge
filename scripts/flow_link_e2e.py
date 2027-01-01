"""End-to-end acceptance for the FlowEngine -> AutoForge receipt link.

Prerequisites (two separate processes, started from their repository roots):

    # FlowEngine: PostgreSQL URL with an empty database (serve migrates it)
    DATABASE_URL=postgres://... FLOW_ADDR=127.0.0.1:8453 ./flowengine serve
    DATABASE_URL=postgres://... ./flowengine worker

    # AutoForge: the default SQLite path is data/cases.db; override with AUTOFORGE_DB
    AUTOFORGE_DB=data/e2e-link.db uv run python -m uvicorn app.main:app --app-dir backend --port 8463

Then from the AutoForge repository root:

    uv run python scripts/flow_link_e2e.py --flow http://127.0.0.1:8453 \
        --autoforge http://127.0.0.1:8463 --db data/e2e-link.db

The script writes docs/flow-link-e2e.json. The takeover variant of the same graph
(pause worker, second worker finishes attempt two) is covered by FlowEngine's
TestProcessTakeover and produces the same receipt envelope.
"""

import argparse
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
QUESTION = "Draft a request for Supplier A line 004."


def check(condition, message, evidence):
    evidence.append({"check": message, "ok": bool(condition)})
    if not condition:
        raise SystemExit(f"FAILED: {message}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--flow", default="http://127.0.0.1:8453")
    parser.add_argument("--autoforge", default="http://127.0.0.1:8463")
    parser.add_argument("--db", default="data/e2e-link.db")
    parser.add_argument("--out", default=str(ROOT / "docs" / "flow-link-e2e.json"))
    args = parser.parse_args()
    flow = httpx.Client(base_url=args.flow, timeout=10, trust_env=False)
    app = httpx.Client(base_url=args.autoforge, timeout=10, trust_env=False)
    evidence = []

    flow.get("/healthz").raise_for_status()
    stamp = str(int(time.time() * 1000))
    created = flow.post("/v1/demo", headers={"Idempotency-Key": "link-e2e-" + stamp}).json()
    run_id = created["id"]
    deadline = time.time() + 30
    state = "RUNNING"
    while time.time() < deadline:
        state = flow.get(f"/v1/runs/{run_id}").json()["state"]
        if state != "RUNNING":
            break
        time.sleep(0.1)
    check(state == "SUCCEEDED", "FlowEngine run succeeded", evidence)
    envelope = flow.get(f"/v1/runs/{run_id}/receipt").json()
    check(envelope["schema_version"] == "flowengine.receipt/v1", "receipt schema version", evidence)
    check(envelope["line_key"] == "004", "receipt line key is 004", evidence)
    shortages = {q["supplier"]: q["shortage"] for q in envelope["quotes"]}
    check(shortages == {"Supplier A": 40, "Supplier B": 60}, "receipt shortages A=40 B=60", evidence)
    check(
        len(envelope["reports"]) == 2 and len(envelope["input_digest"]) == 71,
        "receipt reports and digest",
        evidence,
    )

    body = {"question": QUESTION, "mode": "rules", "flow_run_id": run_id}
    for wrong in ("001", "004 and 001", ""):
        rejected = app.post(
            "/api/cases",
            json=body | {"question": QUESTION.replace("004", wrong)},
            headers={"Idempotency-Key": "link-case-" + stamp},
        )
        check(rejected.status_code == 409, f"Rejected first request for line {wrong or 'missing'}", evidence)
    case = app.post("/api/cases", json=body, headers={"Idempotency-Key": "link-case-" + stamp})
    check(case.status_code == 200, "AutoForge accepted the verified receipt", evidence)
    case = case.json()
    check(case["state"] == "NEEDS_REVIEW", "case awaits review", evidence)
    check(
        case["flow"]["line_key"] == "004" and case["flow"]["run_id"] == run_id,
        "case stores verified receipt",
        evidence,
    )
    draft = case["draft"]
    check(draft["content"]["target"] == "A", "draft recipient is Supplier A", evidence)
    check(
        "40 pieces" in draft["content"]["body"] and "Supplier B" not in draft["content"]["body"],
        "draft text uses A's shortage only",
        evidence,
    )

    again = app.post("/api/cases", json=body, headers={"Idempotency-Key": "link-case-again-" + stamp}).json()
    check(again["id"] == case["id"], "same run and snapshot is idempotent", evidence)
    conflict = app.post(
        "/api/cases",
        json=body | {"question": "Compare both suppliers on line 004."},
        headers={"Idempotency-Key": "link-case-other-" + stamp},
    )
    check(conflict.status_code == 409, "same run with another question is rejected", evidence)

    path = f"/api/drafts/{draft['id']}"
    decision = {"reviewer": "Sam", "version": 1, "digest": draft["digest"], "decision": "approve"}
    check(app.post(path + "/decision", json=decision).status_code == 200, "version 1 approved", evidence)
    export = app.get(path + "/export")
    check(export.status_code == 200 and "40 pieces" in export.text, "approved draft exports", evidence)
    revised = app.post(f"/api/cases/{case['id']}/drafts", json={"version": 1, "topic": "delivery"}).json()
    check(revised["version"] == 2, "revision bumps the version", evidence)
    check(app.get(path + "/export").status_code == 409, "old approval stops working after revision", evidence)
    new_draft = revised["draft"]
    new_path = f"/api/drafts/{new_draft['id']}"
    new_decision = {"reviewer": "Sam", "version": 2, "digest": new_draft["digest"], "decision": "approve"}
    check(
        app.post(new_path + "/decision", json=new_decision).status_code == 200, "version 2 approved", evidence
    )
    check("earliest delivery date" in app.get(new_path + "/export").text, "version 2 exports", evidence)

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    with sqlite3.connect(db_path) as db:
        row = db.execute("SELECT snapshot FROM cases WHERE id=?", (case["id"],)).fetchone()
        snapshot = json.loads(row[0])
        target = next(f for f in snapshot[0]["findings"] if f["key"] == "004")
        target["explanation"]["shortage"] = 41
        target["explanation"]["calculated_qty"] = 59
        db.execute("UPDATE cases SET snapshot=? WHERE id=?", (json.dumps(snapshot), case["id"]))
        db.commit()
    tampered_export = app.get(new_path + "/export")
    check(tampered_export.status_code == 409, "tampered snapshot blocks export", evidence)
    tampered_decision = app.post(new_path + "/decision", json=new_decision)
    check(tampered_decision.status_code == 409, "tampered snapshot blocks approval", evidence)
    check(tampered_decision.json().get("detail") == "STALE_SOURCE", "tamper reports STALE_SOURCE", evidence)

    record = {
        "generated_at": datetime.now(UTC).isoformat(),
        "flow_run_id": run_id,
        "autoforge_case_id": case["id"],
        "receipt": {
            "line_key": envelope["line_key"],
            "quotes": envelope["quotes"],
            "input_digest": envelope["input_digest"],
        },
        "checks": evidence,
        "all_passed": all(item["ok"] for item in evidence),
    }
    out = Path(args.out)
    out.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(f"checks passed: {len(evidence)} -> {out}")


if __name__ == "__main__":
    main()
