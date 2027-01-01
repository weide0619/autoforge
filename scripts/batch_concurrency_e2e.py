"""P6 concurrency acceptance: same-key creation, decisions, run lock and crash recovery races.

Requires running BOMGuard, FlowEngine (with a worker) and AutoForge services that share
the same AUTOFORGE_DB file as this script. Each race fires real concurrent HTTP requests
against the live server and then checks the SQLite rows and event log.

Run from the autoforge repository:
    .venv/Scripts/python.exe scripts/batch_concurrency_e2e.py --out docs/batch-concurrency-e2e.json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from batch_crash_e2e import db_rows, run_child  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CHECKS: list[dict] = []


def check(name: str, condition: bool, detail: object = "") -> None:
    CHECKS.append({"check": name, "passed": bool(condition), "detail": detail})
    if not condition:
        print("FAIL", name, detail)


def parallel(count: int, fn) -> list:
    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(fn, range(count)))


def post_json(url: str, body: dict, key: str | None = None, timeout: float = 30.0) -> tuple[int, dict]:
    headers = {"Idempotency-Key": key} if key else {}
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        response = client.post(url, json=body, headers=headers)
        try:
            data = response.json()
        except ValueError:
            data = {"text": response.text}
        return response.status_code, data


def poll_flow(client: httpx.Client, run_id: str, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        response = client.get(f"/v1/runs/{run_id}")
        response.raise_for_status()
        last = response.json()
        if last.get("state") in ("SUCCEEDED", "FAILED"):
            return last
        time.sleep(0.05)
    return last


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bomguard", default="http://127.0.0.1:8475")
    parser.add_argument("--flowengine", default="http://127.0.0.1:8450")
    parser.add_argument("--autoforge", default="http://127.0.0.1:8460")
    parser.add_argument("--out", default=str(ROOT / "docs" / "batch-concurrency-e2e.json"))
    args = parser.parse_args()
    db_path = os.environ.get("AUTOFORGE_DB")
    if not db_path:
        raise SystemExit("AUTOFORGE_DB must point at the AutoForge database used by the server")
    os.environ["BOMGUARD_URL"] = args.bomguard
    os.environ["FLOWENGINE_URL"] = args.flowengine
    bom = httpx.Client(base_url=args.bomguard, timeout=20, trust_env=False)
    flow = httpx.Client(base_url=args.flowengine, timeout=20, trust_env=False)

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
    flow_timings: list[float] = []

    def new_flow_run() -> tuple[str, list[int]]:
        started = time.perf_counter()
        response = bom.post(
            "/api/reconcile-batch",
            json={"runs": runs},
            headers={"Idempotency-Key": "p6-race-" + uuid.uuid4().hex[:8]},
        )
        response.raise_for_status()
        run_id = response.json()["id"]
        state = poll_flow(flow, run_id)
        if state.get("state") != "SUCCEEDED":
            raise SystemExit(f"flow run did not succeed: {state.get('state')}")
        flow_timings.append(round((time.perf_counter() - started) * 1000, 1))
        envelope = flow.get(f"/v1/runs/{run_id}/receipt").json()
        return run_id, [item["quote_id"] for item in envelope["reports"]]

    def db_count(sql: str, params: tuple) -> int:
        with sqlite3.connect(db_path) as db:
            return db.execute(sql, params).fetchone()[0]

    result: dict = {}

    # 1. Eight concurrent creates with the same Idempotency-Key.
    run1, quote_ids1 = new_flow_run()
    key1 = "race-create-" + uuid.uuid4().hex[:8]
    body1 = {"flow_run_id": run1, "quote_ids": quote_ids1, "mode": "rules"}
    created = parallel(8, lambda _: post_json(f"{args.autoforge}/api/batches", body1, key1))
    ids = {data.get("id") for status, data in created if status == 200}
    rows1 = db_rows(db_path, key1)
    check(
        "Eight concurrent same-key creates all return the same batch",
        all(status == 200 for status, _ in created) and len(ids) == 1 and rows1.get("id") in ids,
        [status for status, _ in created],
    )
    kinds1 = rows1.get("events", [])
    check(
        "Concurrent creates draft each supplier once",
        kinds1.count("BATCH_CREATED") == 1
        and kinds1.count("CASE_STARTED") == 2
        and kinds1.count("DRAFT_CREATED") == 2
        and kinds1.count("BATCH_NEEDS_REVIEW") == 1
        and db_count("SELECT count(*) FROM batch_cases WHERE batch_id=?", (rows1["id"],)) == 2,
        kinds1,
    )
    batch1 = next(data for status, data in created if status == 200)
    a1 = next(item for item in batch1["suppliers"] if item["alias"] == "A")
    check(
        "Batch and both supplier cases are ready for independent review",
        batch1["state"] == "NEEDS_REVIEW"
        and all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in batch1["suppliers"]),
        [item["attempts"] for item in batch1["suppliers"]],
    )

    # 2. Six concurrent approvals on the same draft with different reviewers.
    decision_body = {
        "version": a1["version"],
        "digest": a1["draft"]["digest"],
        "reviewer": "",
        "decision": "approve",
    }
    decisions = parallel(
        6,
        lambda index: post_json(
            f"{args.autoforge}/api/batches/{batch1['id']}/cases/A/decision",
            decision_body | {"reviewer": f"Racer {index}"},
        ),
    )
    statuses = sorted(status for status, _ in decisions)
    winners = [data for status, data in decisions if status == 200]
    with sqlite3.connect(db_path) as db:
        approved_events = db.execute(
            "SELECT detail FROM batch_events WHERE batch_id=? AND alias='A' AND kind='APPROVED'",
            (batch1["id"],),
        ).fetchall()
        reviewer = db.execute(
            "SELECT reviewer FROM batch_cases WHERE batch_id=? AND alias='A'", (batch1["id"],)
        ).fetchone()[0]
    winner_reviewer = next(item for item in winners[0]["suppliers"] if item["alias"] == "A")["decision"][
        "reviewer"
    ]
    check(
        "Six concurrent approvals record exactly one decision",
        statuses == [200, 409, 409, 409, 409, 409]
        and len(approved_events) == 1
        and reviewer == winner_reviewer
        and json.loads(approved_events[0][0])["reviewer"] == winner_reviewer,
        statuses,
    )
    with sqlite3.connect(db_path) as db:
        b_state = db.execute(
            "SELECT state, attempts FROM batch_cases WHERE batch_id=? AND alias='B'", (batch1["id"],)
        ).fetchone()
    check(
        "Losers of the approval race do not touch the other supplier", tuple(b_state) == ("NEEDS_REVIEW", 1)
    )

    # 3. Four concurrent creates for the same flow run with different payloads.
    # Same body with another key is idempotent (returns the same batch); differing
    # payloads must not create a second batch for the run.
    run2, quote_ids2 = new_flow_run()
    faults = [
        {"supplier": "A", "stage": "draft"},
        {"supplier": "B", "stage": "draft"},
        {"supplier": "Supplier A", "stage": "draft"},
        {"supplier": "Supplier B", "stage": "draft"},
    ]
    raced = parallel(
        4,
        lambda index: post_json(
            f"{args.autoforge}/api/batches",
            {"flow_run_id": run2, "quote_ids": quote_ids2, "mode": "rules", "fault": faults[index]},
            f"race-run-{index}-" + uuid.uuid4().hex[:6],
        ),
    )
    run_statuses = sorted(status for status, _ in raced)
    run_batches = db_count("SELECT count(*) FROM batches WHERE flow_run_id=?", (run2,))
    run_cases = db_count(
        "SELECT count(*) FROM batch_cases WHERE batch_id IN (SELECT id FROM batches WHERE flow_run_id=?)",
        (run2,),
    )
    check(
        "Concurrent differing creates for one FlowEngine run link exactly one batch",
        run_statuses == [200, 409, 409, 409] and run_batches == 1 and run_cases == 2,
        [run_statuses, run_batches, run_cases],
    )

    # 4. Five concurrent recover calls on a batch left PENDING by a killed process.
    run3, quote_ids3 = new_flow_run()
    key3 = "race-recover-" + uuid.uuid4().hex[:8]
    child = run_child("after-create", run3, quote_ids3, key3)
    pending = db_rows(db_path, key3)
    recoveries = parallel(5, lambda _: post_json(f"{args.autoforge}/api/batches/{pending['id']}/recover", {}))
    recover_statuses = sorted(status for status, _ in recoveries)
    after3 = db_rows(db_path, key3)
    kinds3 = after3.get("events", [])
    drafts3 = sum(1 for case in after3.get("cases", []) if case["draft_json"])
    check(
        "Concurrent recover on a crashed batch resumes it exactly once",
        child.returncode == 137
        and pending.get("state") == "INVESTIGATING"
        and recover_statuses == [200, 409, 409, 409, 409]
        and after3.get("state") == "NEEDS_REVIEW"
        and [(case["state"], case["attempts"]) for case in after3["cases"]]
        == [("NEEDS_REVIEW", 1), ("NEEDS_REVIEW", 1)]
        and drafts3 == 2,
        [recover_statuses, after3.get("state")],
    )
    check(
        "Recover race writes one resumed/created pair per supplier and no duplicate start",
        kinds3.count("CASE_RESUMED") == 2
        and kinds3.count("CASE_RECOVERED") == 2
        and kinds3.count("BATCH_RECOVERED") == 1
        and "CASE_STARTED" not in kinds3,
        kinds3,
    )

    # 5. Informational: sample latency of batch runs through BOMGuard -> FlowEngine -> worker.
    for _ in range(3):
        new_flow_run()
    ordered = sorted(flow_timings)
    p50 = ordered[len(ordered) // 2]
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]

    result = {
        "all_passed": all(item["passed"] for item in CHECKS),
        "checks_passed": sum(1 for item in CHECKS if item["passed"]),
        "checks_total": len(CHECKS),
        "flow_run_latency_ms": {"samples": flow_timings, "p50": p50, "p95": p95, "count": len(flow_timings)},
        "checks": CHECKS,
    }
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"concurrency checks passed: {result['checks_passed']}/{result['checks_total']} -> {args.out}")
    return 0 if result["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
