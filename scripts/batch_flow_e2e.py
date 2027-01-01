"""P5 cross-service acceptance: multi-line batch -> isolated drafts -> recovery -> audit.

Requires running BOMGuard, FlowEngine (with a worker) and AutoForge services.
Run from the autoforge repository:
    .venv/Scripts/python.exe scripts/batch_flow_e2e.py \
        --bomguard http://127.0.0.1:8475 --flowengine http://127.0.0.1:8450 \
        --autoforge http://127.0.0.1:8460 --out docs/batch-e2e.json
"""

from __future__ import annotations

import argparse
import json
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bomguard", default="http://127.0.0.1:8475")
    parser.add_argument("--flowengine", default="http://127.0.0.1:8450")
    parser.add_argument("--autoforge", default="http://127.0.0.1:8460")
    parser.add_argument("--out", default=str(ROOT / "docs" / "batch-e2e.json"))
    args = parser.parse_args()
    bom = httpx.Client(base_url=args.bomguard, timeout=20, trust_env=False)
    flow = httpx.Client(base_url=args.flowengine, timeout=20, trust_env=False)
    auto = httpx.Client(base_url=args.autoforge, timeout=20, trust_env=False)
    result: dict = {}

    # 1. Fresh demo BOMGuard quotes (A then B, same BOM revision).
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
    check("BOMGuard exposes two current Atlas Q1 audits", a_quote["run_id"] != b_quote["run_id"], runs)

    # 2. Multi-line batch reconcile -> FlowEngine batch DAG.
    reconcile = bom.post(
        "/api/reconcile-batch",
        json={"runs": runs},
        headers={"Idempotency-Key": "p5-batch-" + uuid.uuid4().hex[:8]},
    )
    reconcile.raise_for_status()
    flow_run_id = reconcile.json()["id"]
    lines = reconcile.json()["lines"]
    check(
        "BOMGuard selects all 17 union shortage lines",
        len(lines) == 17 and lines == sorted(lines) and "001" in lines and "019" in lines,
        lines,
    )

    state = poll_flow(flow, flow_run_id)
    check(
        "FlowEngine batch run succeeds with a worker", state.get("state") == "SUCCEEDED", state.get("state")
    )
    receipt_response = flow.get(f"/v1/runs/{flow_run_id}/receipt")
    receipt_response.raise_for_status()
    envelope = receipt_response.json()
    check(
        "Receipt is flowengine.receipt/v2 with 17 lines",
        envelope["schema_version"] == "flowengine.receipt/v2"
        and envelope["source"] == "bomguard-batch"
        and envelope["line_keys"] == lines
        and len(envelope["lines"]) == 17,
        envelope["schema_version"],
    )
    suppliers_by_name = {item["supplier"]: item for item in envelope["suppliers"]}
    check(
        "Supplier summaries isolate lines and totals (A 540, B 480)",
        suppliers_by_name["Supplier A"]["total_shortage"] == 540
        and suppliers_by_name["Supplier B"]["total_shortage"] == 480
        and len(suppliers_by_name["Supplier A"]["lines"]) == 17
        and len(suppliers_by_name["Supplier B"]["lines"]) == 17,
        {name: item["total_shortage"] for name, item in suppliers_by_name.items()},
    )

    # 3. AutoForge preview is read-only and resolves live quote ids.
    preview = auto.get(f"/api/batch-flows/{flow_run_id}")
    preview.raise_for_status()
    info = preview.json()
    a_preview = next(item for item in info["suppliers"] if item["alias"] == "A")
    b_preview = next(item for item in info["suppliers"] if item["alias"] == "B")
    check(
        "AutoForge preview shows 11 A lines and 9 B lines with live quote ids",
        info["quote_ids"] == [a_quote["quote_id"], b_quote["quote_id"]]
        and len(a_preview["lines"]) == 11
        and len(b_preview["lines"]) == 9,
        [len(a_preview["lines"]), len(b_preview["lines"])],
    )
    check("Preview does not create a batch", info["batch_id"] is None)

    # 4. Create batch with deterministic fault for B -> partial failure.
    create_key = "p5-create-" + uuid.uuid4().hex[:8]
    create_body = {
        "flow_run_id": flow_run_id,
        "quote_ids": info["quote_ids"],
        "mode": "rules",
        "fault": {"supplier": "B", "stage": "draft"},
    }
    created = auto.post("/api/batches", json=create_body, headers={"Idempotency-Key": create_key})
    created.raise_for_status()
    batch = created.json()
    batch_id = batch["id"]
    a_case = next(item for item in batch["suppliers"] if item["alias"] == "A")
    b_case = next(item for item in batch["suppliers"] if item["alias"] == "B")
    check(
        "Batch reports PARTIAL after injected B failure",
        batch["state"] == "PARTIAL"
        and a_case["state"] == "NEEDS_REVIEW"
        and b_case["state"] == "INTERRUPTED"
        and b_case["draft"] is None,
        batch["state"],
    )
    a_body = a_case["draft"]["content"]["body"]
    check(
        "Supplier A draft lists all 11 A lines and no Supplier B data",
        len(a_case["lines"]) == 11
        and "Line 001: 50 pieces" in a_body
        and "Line 004: 40 pieces" in a_body
        and "Supplier B" not in a_body
        and "60 pieces" not in a_body,
        len(a_case["lines"]),
    )
    replay = auto.post("/api/batches", json=create_body, headers={"Idempotency-Key": create_key})
    replay.raise_for_status()
    check(
        "Repeating the same batch request is idempotent",
        replay.json()["id"] == batch_id and len(replay.json()["suppliers"]) == 2,
    )

    # 5. Approve and export A while B is still interrupted.
    a_decision = auto.post(
        f"/api/batches/{batch_id}/cases/A/decision",
        json={
            "version": a_case["version"],
            "digest": a_case["draft"]["digest"],
            "reviewer": "P5 Reviewer A",
            "decision": "approve",
        },
    )
    a_decision.raise_for_status()
    after_a = a_decision.json()
    a_after = next(item for item in after_a["suppliers"] if item["alias"] == "A")
    b_after = next(item for item in after_a["suppliers"] if item["alias"] == "B")
    check(
        "A is approved independently while B remains interrupted",
        after_a["state"] == "PARTIAL"
        and a_after["state"] == "APPROVED"
        and a_after["export_ready"]
        and b_after["state"] == "INTERRUPTED",
        after_a["state"],
    )
    export_a = auto.get(f"/api/batches/{batch_id}/cases/A/export")
    export_a.raise_for_status()
    check(
        "A exports its own multi-line draft without B data",
        "Line 001: 50 pieces" in export_a.text
        and "Supplier B" not in export_a.text
        and "60 pieces" not in export_a.text,
        len(export_a.text),
    )
    blocked_b = auto.get(f"/api/batches/{batch_id}/cases/B/export")
    check("Interrupted B cannot be exported", blocked_b.status_code == 409, blocked_b.status_code)
    a_digest = a_case["draft"]["digest"]

    # 6. Recover only B; A's approval and digest stay untouched.
    recovered = auto.post(f"/api/batches/{batch_id}/recover", json={})
    recovered.raise_for_status()
    after_recover = recovered.json()
    a_recovered = next(item for item in after_recover["suppliers"] if item["alias"] == "A")
    b_recovered = next(item for item in after_recover["suppliers"] if item["alias"] == "B")
    check(
        "Recovery retries only B and keeps A approved with the same digest",
        after_recover["state"] == "NEEDS_REVIEW"
        and a_recovered["state"] == "APPROVED"
        and a_recovered["draft"]["digest"] == a_digest
        and a_recovered["attempts"] == 1
        and b_recovered["state"] == "NEEDS_REVIEW"
        and b_recovered["attempts"] == 2,
        [a_recovered["attempts"], b_recovered["attempts"]],
    )
    b_body = b_recovered["draft"]["content"]["body"]
    check(
        "Supplier B draft lists only B lines and no Supplier A data",
        len(b_recovered["lines"]) == 9
        and "Line 004: 60 pieces" in b_body
        and "Line 019: 30 pieces" in b_body
        and "Supplier A" not in b_body
        and "Line 001" not in b_body,
        len(b_recovered["lines"]),
    )
    second_recover = auto.post(f"/api/batches/{batch_id}/recover", json={})
    check(
        "Recovering with no interrupted case is rejected",
        second_recover.status_code == 409,
        second_recover.status_code,
    )

    # 7. Approve B -> completed; both exports remain independent.
    b_decision = auto.post(
        f"/api/batches/{batch_id}/cases/B/decision",
        json={
            "version": b_recovered["version"],
            "digest": b_recovered["draft"]["digest"],
            "reviewer": "P5 Reviewer B",
            "decision": "approve",
        },
    )
    b_decision.raise_for_status()
    done = b_decision.json()
    check(
        "Batch completes after both independent approvals",
        done["state"] == "COMPLETED" and all(item["state"] == "APPROVED" for item in done["suppliers"]),
        done["state"],
    )
    export_b = auto.get(f"/api/batches/{batch_id}/cases/B/export")
    export_b.raise_for_status()
    check(
        "B exports its own draft without A data",
        "Line 004: 60 pieces" in export_b.text
        and "Supplier A" not in export_b.text
        and "Line 001" not in export_b.text,
        len(export_b.text),
    )

    # 8. Whole-batch audit trail and digest.
    audit = auto.get(f"/api/batches/{batch_id}/audit")
    audit.raise_for_status()
    audit_body = audit.json()
    kinds = [event["kind"] for event in audit_body["events"]]
    expected = {
        "BATCH_CREATED",
        "CASE_STARTED",
        "DRAFT_CREATED",
        "CASE_INTERRUPTED",
        "BATCH_PARTIAL",
        "APPROVED",
        "EXPORTED",
        "CASE_RESUMED",
        "BATCH_RECOVERED",
        "CASE_RECOVERED",
        "BATCH_NEEDS_REVIEW",
        "BATCH_COMPLETED",
    }
    check(
        "Whole-batch audit trail contains creation, failure, recovery, approval and export events",
        expected.issubset(set(kinds)) and audit_body["audit_digest"].startswith("sha256:"),
        sorted(set(kinds)),
    )
    audit_again = auto.get(f"/api/batches/{batch_id}/audit").json()
    check(
        "Batch audit digest is stable across identical reads",
        audit_again["audit_digest"] == audit_body["audit_digest"],
    )

    # 9. Live source change invalidates the batch's approved export.
    approve_source = bom.post("/api/audits/1/approve", json={"key": "001", "reviewer": "P5 Source Change"})
    approve_source.raise_for_status()
    stale_export = auto.get(f"/api/batches/{batch_id}/cases/A/export")
    stale_decision = auto.post(
        f"/api/batches/{batch_id}/cases/B/decision",
        json={
            "version": b_recovered["version"],
            "digest": b_recovered["draft"]["digest"],
            "reviewer": "P5 Reviewer B",
            "decision": "approve",
        },
    )
    check(
        "Upstream BOMGuard change blocks batch export and decision with STALE_SOURCE",
        stale_export.status_code == 409
        and stale_export.json().get("detail") == "STALE_SOURCE"
        and stale_decision.status_code == 409,
        [stale_export.status_code, stale_decision.status_code],
    )

    result = {
        "all_passed": all(item["passed"] for item in CHECKS),
        "checks_passed": sum(1 for item in CHECKS if item["passed"]),
        "checks_total": len(CHECKS),
        "flow_run_id": flow_run_id,
        "batch_id": batch_id,
        "input_digest": envelope["input_digest"],
        "line_keys": lines,
        "supplier_totals": {name: item["total_shortage"] for name, item in suppliers_by_name.items()},
        "audit_digest": audit_body["audit_digest"],
        "events": kinds,
        "checks": CHECKS,
    }
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"checks passed: {result['checks_passed']}/{result['checks_total']} -> {args.out}")
    print(f"flow run {flow_run_id} · batch {batch_id} · audit {audit_body['audit_digest']}")
    return 0 if result["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
