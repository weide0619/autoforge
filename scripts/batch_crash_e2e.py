"""P6 crash-window acceptance: kill a real process between batch creation and drafting.

Requires running BOMGuard, FlowEngine (with a worker) and AutoForge services that share
the same AUTOFORGE_DB file as this script. Two crash points are exercised with a real
hard process exit (`os._exit`), then the HTTP API is asked to resume the batch:

1. crash after the batch row and PENDING supplier cases were committed;
2. crash inside the drafting write transaction after the first supplier was computed.

Run from the autoforge repository:
    .venv/Scripts/python.exe scripts/batch_crash_e2e.py --out docs/batch-crash-e2e.json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
CHECKS: list[dict] = []


def check(name: str, condition: bool, detail: object = "") -> None:
    CHECKS.append({"check": name, "passed": bool(condition), "detail": detail})
    if not condition:
        print("FAIL", name, detail)


def poll_flow(client: httpx.Client, run_id: str, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        response = client.get(f"/v1/runs/{run_id}")
        response.raise_for_status()
        last = response.json()
        if last.get("state") in ("SUCCEEDED", "FAILED"):
            return last
        time.sleep(0.2)
    return last


def run_child(mode: str, run_id: str, quote_ids: list[int], key: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "backend")
    completed = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--child",
            mode,
            "--run-id",
            run_id,
            "--quote-ids",
            ",".join(str(item) for item in quote_ids),
            "--key",
            key,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode not in (0, 137):
        print("child stderr:", completed.stderr[-1500:])
    return completed


def child_main(mode: str, run_id: str, quote_ids: list[int], key: str) -> None:
    """Runs in a separate process and dies without cleanup at the chosen crash point."""
    from app import batch, flowlink
    from app.db import digest
    from app.reports import Reports

    flow_url = os.environ.get("FLOWENGINE_URL", "http://127.0.0.1:8450")
    bom_url = os.environ.get("BOMGUARD_URL", "http://127.0.0.1:8425")
    with httpx.Client(base_url=flow_url, timeout=5, trust_env=False) as flow:
        envelope = flowlink.fetch(flow, run_id)
    with httpx.Client(base_url=bom_url, timeout=5, trust_env=False) as bom:
        reports = Reports.live(bom, quote_ids)
    summary = flowlink.verify_batch(envelope, reports)
    body = {"flow_run_id": run_id, "quote_ids": list(quote_ids), "mode": "rules", "fault": None}
    batch_id, _ = batch.create_batch(
        key=key,
        fingerprint=digest(body),
        run_id=run_id,
        snapshot=reports.raw,
        envelope=envelope,
        summary=summary,
        source="live",
    )
    if mode == "after-create":
        os._exit(137)
    if mode == "mid-execute":
        original = flowlink.batch_followup
        calls = {"n": 0}

        def die_on_second_supplier(supplier_summary, topic="availability"):
            calls["n"] += 1
            if calls["n"] == 2:
                os._exit(137)
            return original(supplier_summary, topic)

        flowlink.batch_followup = die_on_second_supplier
        batch.execute_batch(batch_id)
    raise SystemExit(2)


def db_rows(db_path: str, key: str) -> dict:
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        batch = db.execute("SELECT * FROM batches WHERE request_key=?", (key,)).fetchone()
        if not batch:
            return {}
        cases = db.execute(
            "SELECT alias, state, attempts, draft_json, error FROM batch_cases WHERE batch_id=? ORDER BY alias",
            (batch["id"],),
        ).fetchall()
        events = [
            row[0]
            for row in db.execute("SELECT kind FROM batch_events WHERE batch_id=? ORDER BY id", (batch["id"],))
        ]
        return {
            "id": batch["id"],
            "state": batch["state"],
            "cases": [dict(case) for case in cases],
            "events": events,
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bomguard", default="http://127.0.0.1:8475")
    parser.add_argument("--flowengine", default="http://127.0.0.1:8450")
    parser.add_argument("--autoforge", default="http://127.0.0.1:8460")
    parser.add_argument("--out", default=str(ROOT / "docs" / "batch-crash-e2e.json"))
    parser.add_argument("--child")
    parser.add_argument("--run-id")
    parser.add_argument("--quote-ids")
    parser.add_argument("--key")
    args = parser.parse_args()
    if args.child:
        child_main(args.child, args.run_id, [int(x) for x in args.quote_ids.split(",")], args.key)
        return 0

    db_path = os.environ.get("AUTOFORGE_DB")
    if not db_path:
        raise SystemExit("AUTOFORGE_DB must point at the AutoForge database used by the server")
    os.environ["BOMGUARD_URL"] = args.bomguard
    os.environ["FLOWENGINE_URL"] = args.flowengine
    bom = httpx.Client(base_url=args.bomguard, timeout=20, trust_env=False)
    flow = httpx.Client(base_url=args.flowengine, timeout=20, trust_env=False)
    auto = httpx.Client(base_url=args.autoforge, timeout=20, trust_env=False)

    bom.post("/api/demo").raise_for_status()
    quotes = bom.get("/api/quotes").json()
    atlas = [
        q
        for q in quotes
        if q["project_code"] == "Atlas" and q["bom_revision"] == "REV-B" and q["quote_revision"] == "Q1"
    ]
    a_quote = next(q for q in atlas if q["supplier_id"] == "Supplier A")
    b_quote = next(q for q in atlas if q["supplier_id"] == "Supplier B")
    runs = [a_quote["run_id"], b_quote["run_id"]]

    def new_flow_run() -> tuple[str, list[int]]:
        response = bom.post(
            "/api/reconcile-batch",
            json={"runs": runs},
            headers={"Idempotency-Key": "p6-crash-" + uuid.uuid4().hex[:8]},
        )
        response.raise_for_status()
        run_id = response.json()["id"]
        state = poll_flow(flow, run_id)
        if state.get("state") != "SUCCEEDED":
            raise SystemExit(f"flow run did not succeed: {state.get('state')}")
        envelope = flow.get(f"/v1/runs/{run_id}/receipt").json()
        return run_id, [item["quote_id"] for item in envelope["reports"]]

    result: dict = {}

    # Scenario 1: process dies after the batch commit, before drafting starts.
    run1, quote_ids1 = new_flow_run()
    key1 = "crash-after-create-" + uuid.uuid4().hex[:8]
    child1 = run_child("after-create", run1, quote_ids1, key1)
    after1 = db_rows(db_path, key1)
    check("Child process died hard after committing the batch", child1.returncode == 137, child1.returncode)
    check(
        "Crash leaves batch INVESTIGATING with two PENDING cases and no drafts",
        after1.get("state") == "INVESTIGATING"
        and [(case["alias"], case["state"], case["attempts"], case["draft_json"]) for case in after1["cases"]]
        == [("A", "PENDING", 0, None), ("B", "PENDING", 0, None)]
        and after1.get("events") == ["BATCH_CREATED"],
        after1.get("events"),
    )
    body1 = {"flow_run_id": run1, "quote_ids": quote_ids1, "mode": "rules"}
    replay1 = auto.post("/api/batches", json=body1, headers={"Idempotency-Key": key1})
    data1 = replay1.json()
    check(
        "Replaying the same Idempotency-Key resumes the PENDING batch",
        replay1.status_code == 200
        and data1["id"] == after1["id"]
        and data1["state"] == "NEEDS_REVIEW"
        and all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in data1["suppliers"]),
        [replay1.status_code, data1.get("state")],
    )
    kinds1 = [event["kind"] for event in data1["events"]]
    check(
        "Resumed batch has one creation, two starts, two drafts and one review event",
        kinds1.count("BATCH_CREATED") == 1
        and kinds1.count("CASE_STARTED") == 2
        and kinds1.count("DRAFT_CREATED") == 2
        and kinds1.count("BATCH_NEEDS_REVIEW") == 1,
        kinds1,
    )
    again1 = auto.post("/api/batches", json=body1, headers={"Idempotency-Key": key1}).json()
    check(
        "Replaying again after recovery is idempotent",
        again1["audit_digest"] == data1["audit_digest"] and len(again1["events"]) == len(data1["events"]),
    )

    # Scenario 2: process dies inside the drafting transaction after one supplier was computed.
    run2, quote_ids2 = new_flow_run()
    key2 = "crash-mid-execute-" + uuid.uuid4().hex[:8]
    child2 = run_child("mid-execute", run2, quote_ids2, key2)
    after2 = db_rows(db_path, key2)
    check("Child process died hard inside the drafting transaction", child2.returncode == 137, child2.returncode)
    check(
        "Uncommitted drafts roll back to two PENDING cases and no draft rows",
        after2.get("state") == "INVESTIGATING"
        and [(case["alias"], case["state"], case["attempts"], case["draft_json"]) for case in after2["cases"]]
        == [("A", "PENDING", 0, None), ("B", "PENDING", 0, None)]
        and after2.get("events") == ["BATCH_CREATED"],
        after2.get("events"),
    )
    with sqlite3.connect(db_path) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
    check("SQLite recovers the WAL after the killed transaction", integrity == "ok", [integrity, mode])
    body2 = {"flow_run_id": run2, "quote_ids": quote_ids2, "mode": "rules"}
    replay2 = auto.post("/api/batches", json=body2, headers={"Idempotency-Key": key2})
    data2 = replay2.json()
    check(
        "Same-key replay after mid-execution crash drafts both suppliers on attempt 1",
        replay2.status_code == 200
        and data2["id"] == after2["id"]
        and data2["state"] == "NEEDS_REVIEW"
        and all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in data2["suppliers"]),
        [replay2.status_code, data2.get("state")],
    )
    with sqlite3.connect(db_path) as db:
        check(
            "Crash recovery leaves exactly one batch and two supplier cases",
            db.execute("SELECT count(*) FROM batches WHERE id=?", (after2["id"],)).fetchone()[0] == 1
            and db.execute("SELECT count(*) FROM batch_cases WHERE batch_id=?", (after2["id"],)).fetchone()[0] == 2,
        )

    # Scenario 3: a crashed PENDING batch can also be resumed through the explicit recover endpoint.
    run3, quote_ids3 = new_flow_run()
    key3 = "crash-explicit-recover-" + uuid.uuid4().hex[:8]
    child3 = run_child("after-create", run3, quote_ids3, key3)
    after3 = db_rows(db_path, key3)
    recovered3 = auto.post(f"/api/batches/{after3['id']}/recover", json={})
    data3 = recovered3.json()
    kinds3 = [event["kind"] for event in data3["events"]]
    check(
        "Explicit recover resumes PENDING cases left by a crash",
        child3.returncode == 137
        and recovered3.status_code == 200
        and data3["state"] == "NEEDS_REVIEW"
        and all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in data3["suppliers"])
        and kinds3.count("CASE_RESUMED") == 2
        and kinds3.count("CASE_RECOVERED") == 2
        and "CASE_STARTED" not in kinds3
        and any(event["kind"] == "BATCH_RECOVERED" and event["detail"]["retried"] == ["A", "B"] for event in data3["events"]),
        kinds3,
    )
    check(
        "Recovering a fully drafted batch is rejected with 409",
        auto.post(f"/api/batches/{after3['id']}/recover", json={}).status_code == 409,
    )

    result = {
        "all_passed": all(item["passed"] for item in CHECKS),
        "checks_passed": sum(1 for item in CHECKS if item["passed"]),
        "checks_total": len(CHECKS),
        "scenarios": {
            "after_create": {"flow_run_id": run1, "batch_id": after1["id"], "key": key1},
            "mid_execute": {"flow_run_id": run2, "batch_id": after2["id"], "key": key2},
            "explicit_recover": {"flow_run_id": run3, "batch_id": after3["id"], "key": key3},
        },
        "checks": CHECKS,
    }
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"crash checks passed: {result['checks_passed']}/{result['checks_total']} -> {args.out}")
    return 0 if result["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
