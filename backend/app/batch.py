"""Multi-line batch investigation with isolated supplier drafts and recovery."""

from __future__ import annotations

import json
import os
from uuid import uuid4

import httpx

from . import flowlink, ops
from .db import connect, digest, encode
from .reports import Reports


class BatchNotFound(LookupError):
    pass


class BatchConflict(ValueError):
    pass


class BatchUnavailable(RuntimeError):
    pass


def _event(db, batch_id, kind, detail, alias=None, supplier=None):
    db.execute(
        "INSERT INTO batch_events(batch_id,kind,alias,supplier,detail) VALUES(?,?,?,?,?)",
        (batch_id, kind, alias, supplier, encode(detail)),
    )


def _aliases(raw, summary):
    by_name = {item["supplier"]: item for item in summary["suppliers"]}
    result = {}
    for index, report in enumerate(raw):
        alias = "AB"[index]
        supplier = report["supplier_id"]
        result[alias] = {
            "alias": alias,
            "supplier": supplier,
            "quote_revision": report["quote_revision"],
            "quote_id": report["quote_id"],
            "audit_run_id": report["run_id"],
            "summary": by_name[supplier],
        }
    return result


def _expected_lines(summary):
    return [dict(line) for line in summary["lines"] if line["shortage"] > 0]


def _check_batch_row(db, batch):
    """Verify the stored snapshot, envelope and per-supplier line sets."""
    try:
        raw = json.loads(batch["snapshot"])
        if "sha256:" + digest(raw) != batch["snapshot_digest"]:
            raise ValueError
        reports = Reports(raw)
        envelope = json.loads(batch["flow_receipt"])
        summary = flowlink.verify_batch(envelope, reports)
        if summary["run_id"] != batch["flow_run_id"]:
            raise ValueError
        aliases = _aliases(raw, summary)
        cases = db.execute(
            "SELECT * FROM batch_cases WHERE batch_id=? ORDER BY alias", (batch["id"],)
        ).fetchall()
        if [case["alias"] for case in cases] != list(aliases):
            raise ValueError
        for case in cases:
            expected = aliases[case["alias"]]
            if case["supplier"] != expected["supplier"] or json.loads(case["lines_json"]) != _expected_lines(
                expected["summary"]
            ):
                raise ValueError
        return summary, aliases
    except flowlink.ReceiptError as exc:
        raise BatchConflict("STALE_SOURCE") from exc
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise BatchConflict("STALE_SOURCE") from exc


def _recheck_live(batch):
    if batch["source"] != "live":
        return
    raw = json.loads(batch["snapshot"])
    try:
        with httpx.Client(
            base_url=os.environ.get("BOMGUARD_URL", "http://127.0.0.1:8425"),
            headers=ops.service_headers("BOMGUARD_API_TOKEN"),
            timeout=5,
            trust_env=False,
        ) as client:
            fresh = Reports.live(client, [report["quote_id"] for report in raw])
    except httpx.HTTPError as exc:
        raise BatchUnavailable("Source unavailable") from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise BatchConflict("STALE_SOURCE") from exc
    if "sha256:" + digest(fresh.raw) != batch["snapshot_digest"]:
        raise BatchConflict("STALE_SOURCE")


def find_batch_for_run(run_id, snapshot_digest):
    with connect() as db:
        row = db.execute(
            "SELECT * FROM batches WHERE flow_run_id=? AND snapshot_digest=?", (run_id, snapshot_digest)
        ).fetchone()
    return row


def create_batch(*, key, fingerprint, run_id, snapshot, envelope, summary, source):
    snapshot_digest = "sha256:" + digest(snapshot)
    with connect(True) as db:
        existing = db.execute("SELECT * FROM batches WHERE request_key=?", (key,)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise BatchConflict("Key already used")
            return existing["id"], True
        existing = db.execute("SELECT * FROM batches WHERE flow_run_id=?", (run_id,)).fetchone()
        if existing:
            if existing["fingerprint"] == fingerprint:
                return existing["id"], True
            raise BatchConflict("FlowEngine run already linked to another batch")
        batch_id = uuid4().hex
        aliases = _aliases(snapshot, summary)
        db.execute(
            "INSERT INTO batches(id,request_key,fingerprint,flow_run_id,snapshot_digest,source,snapshot,flow_receipt,state)"
            " VALUES(?,?,?,?,?,?,?,?,'INVESTIGATING')",
            (
                batch_id,
                key,
                fingerprint,
                run_id,
                snapshot_digest,
                source,
                encode(snapshot),
                encode(envelope),
            ),
        )
        for alias, item in aliases.items():
            lines = _expected_lines(item["summary"])
            db.execute(
                "INSERT INTO batch_cases(batch_id,alias,supplier,lines_json,state) VALUES(?,?,?,?,?)",
                (batch_id, alias, item["supplier"], encode(lines), "PENDING" if lines else "NO_SHORTAGE"),
            )
        _event(
            db,
            batch_id,
            "BATCH_CREATED",
            {
                "flow_run_id": run_id,
                "input_digest": snapshot_digest,
                "line_keys": summary["line_keys"],
                "suppliers": {
                    alias: len(_expected_lines(item["summary"])) for alias, item in aliases.items()
                },
                "source": source,
            },
        )
        return batch_id, False


def _refresh_state(db, batch_id):
    batch = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    cases = db.execute("SELECT * FROM batch_cases WHERE batch_id=? ORDER BY alias", (batch_id,)).fetchall()
    active = [case for case in cases if json.loads(case["lines_json"])]
    if not active:
        state = "NO_SHORTAGE"
    elif any(case["state"] == "INTERRUPTED" for case in active):
        state = "PARTIAL" if any(case["state"] != "INTERRUPTED" for case in active) else "INTERRUPTED"
    elif any(case["state"] in ("PENDING", "INVESTIGATING", "NEEDS_REVIEW") for case in active):
        state = "NEEDS_REVIEW"
    else:
        state = "COMPLETED"
    if state != batch["state"]:
        db.execute("UPDATE batches SET state=? WHERE id=?", (state, batch_id))
        kind = {
            "COMPLETED": "BATCH_COMPLETED",
            "NO_SHORTAGE": "BATCH_NO_SHORTAGE",
            "PARTIAL": "BATCH_PARTIAL",
            "INTERRUPTED": "BATCH_INTERRUPTED",
            "NEEDS_REVIEW": "BATCH_NEEDS_REVIEW",
        }[state]
        _event(db, batch_id, kind, {"state": state})


def _view(db, batch):
    raw = json.loads(batch["snapshot"])
    envelope = json.loads(batch["flow_receipt"])
    cases = db.execute("SELECT * FROM batch_cases WHERE batch_id=? ORDER BY alias", (batch["id"],)).fetchall()
    events = db.execute("SELECT * FROM batch_events WHERE batch_id=? ORDER BY id", (batch["id"],)).fetchall()
    suppliers = []
    for case in cases:
        content = json.loads(case["draft_json"]) if case["draft_json"] else None
        suppliers.append(
            {
                "alias": case["alias"],
                "supplier": case["supplier"],
                "quote_revision": next(
                    (r["quote_revision"] for r in raw if r["supplier_id"] == case["supplier"]), None
                ),
                "state": case["state"],
                "attempts": case["attempts"],
                "version": case["version"],
                "error": case["error"],
                "lines": json.loads(case["lines_json"]),
                "total_shortage": sum(line["shortage"] for line in json.loads(case["lines_json"])),
                "draft": None
                if content is None
                else {
                    "id": case["draft_id"],
                    "digest": case["draft_digest"],
                    "version": case["version"],
                    "content": content,
                },
                "decision": None
                if case["decision"] is None
                else {
                    "decision": case["decision"],
                    "reviewer": case["reviewer"],
                    "digest": case["decision_digest"],
                    "decided_at": case["decided_at"],
                },
                "export_ready": bool(
                    case["state"] == "APPROVED"
                    and case["decision"] == "approve"
                    and case["decision_digest"] == case["draft_digest"]
                ),
            }
        )
    event_list = [
        {
            "id": row["id"],
            "kind": row["kind"],
            "alias": row["alias"],
            "supplier": row["supplier"],
            "detail": json.loads(row["detail"]),
            "created_at": row["created_at"],
        }
        for row in events
    ]
    core = {
        "id": batch["id"],
        "state": batch["state"],
        "created_at": batch["created_at"],
        "flow_run_id": batch["flow_run_id"],
        "snapshot_digest": batch["snapshot_digest"],
        "source": batch["source"],
        "flow": {
            "run_id": batch["flow_run_id"],
            "schema_version": envelope["schema_version"],
            "input_digest": envelope["input_digest"],
            "line_keys": envelope["line_keys"],
            "project": raw[0]["project_code"],
            "revision": raw[0]["bom_revision"],
            "quote_ids": [report["quote_id"] for report in raw],
        },
        "suppliers": suppliers,
        "events": event_list,
    }
    core["audit_digest"] = "sha256:" + digest(core)
    return core


def view_batch(batch_id):
    with connect() as db:
        batch = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if not batch:
            raise BatchNotFound("Unknown batch")
        _check_batch_row(db, batch)
        return _view(db, batch)


def execute_batch(batch_id, *, recover=False, fault=None):
    with connect(True) as db:
        batch = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if not batch:
            raise BatchNotFound("Unknown batch")
        _check_batch_row(db, batch)
        cases = db.execute(
            "SELECT * FROM batch_cases WHERE batch_id=? ORDER BY alias", (batch_id,)
        ).fetchall()
        if recover:
            targets = [case for case in cases if case["state"] in ("INTERRUPTED", "PENDING")]
        else:
            targets = [case for case in cases if case["state"] == "PENDING"]
        if recover and not targets:
            raise BatchConflict("No interrupted cases to recover")
        fault_alias = None
        if fault:
            wanted = fault.get("supplier")
            matched = [case for case in cases if wanted in (case["alias"], case["supplier"])]
            if not matched:
                raise BatchConflict("Unknown supplier for fault injection")
            fault_alias = matched[0]["alias"]
            if fault_alias not in {case["alias"] for case in targets}:
                raise BatchConflict("Fault supplier is not part of this batch step")
        if recover:
            for case in targets:
                db.execute(
                    "UPDATE batch_cases SET state='INVESTIGATING',attempts=attempts+1,error=NULL,updated_at=unixepoch()"
                    " WHERE batch_id=? AND alias=?",
                    (batch_id, case["alias"]),
                )
                _event(
                    db,
                    batch_id,
                    "CASE_RESUMED",
                    {"attempt": case["attempts"] + 1},
                    case["alias"],
                    case["supplier"],
                )
            _event(db, batch_id, "BATCH_RECOVERED", {"retried": [case["alias"] for case in targets]})
        else:
            for case in targets:
                db.execute(
                    "UPDATE batch_cases SET state='INVESTIGATING',attempts=attempts+1,error=NULL,updated_at=unixepoch()"
                    " WHERE batch_id=? AND alias=?",
                    (batch_id, case["alias"]),
                )
                _event(
                    db,
                    batch_id,
                    "CASE_STARTED",
                    {"attempt": case["attempts"] + 1, "line_count": len(json.loads(case["lines_json"]))},
                    case["alias"],
                    case["supplier"],
                )
        for case in targets:
            alias, supplier = case["alias"], case["supplier"]
            lines = json.loads(case["lines_json"])
            if fault_alias == alias:
                db.execute(
                    "UPDATE batch_cases SET state='INTERRUPTED',error=?,updated_at=unixepoch() WHERE batch_id=? AND alias=?",
                    ("INJECTED_FAILURE", batch_id, alias),
                )
                _event(
                    db,
                    batch_id,
                    "CASE_INTERRUPTED",
                    {"error": "INJECTED_FAILURE", "stage": "draft", "injected": True},
                    alias,
                    supplier,
                )
                continue
            try:
                content = flowlink.batch_followup({"supplier": supplier, "lines": lines})
                version = case["version"] if case["draft_json"] else 1
                draft_id = uuid4().hex
                draft_digest = digest([batch_id, alias, version, content, batch["snapshot_digest"]])
                db.execute(
                    "UPDATE batch_cases SET state='NEEDS_REVIEW',version=?,draft_id=?,draft_json=?,draft_digest=?,"
                    "decision=NULL,reviewer=NULL,decision_digest=NULL,decided_at=NULL,error=NULL,updated_at=unixepoch()"
                    " WHERE batch_id=? AND alias=?",
                    (version, draft_id, encode(content), draft_digest, batch_id, alias),
                )
                _event(
                    db,
                    batch_id,
                    "CASE_RECOVERED" if recover else "DRAFT_CREATED",
                    {
                        "version": version,
                        "digest": draft_digest,
                        "line_count": len(content["lines"]),
                        "total_shortage": content["total_shortage"],
                    },
                    alias,
                    supplier,
                )
            except Exception as exc:  # a real failure leaves only this supplier interrupted
                db.execute(
                    "UPDATE batch_cases SET state='INTERRUPTED',error=?,updated_at=unixepoch() WHERE batch_id=? AND alias=?",
                    (type(exc).__name__, batch_id, alias),
                )
                _event(
                    db,
                    batch_id,
                    "CASE_INTERRUPTED",
                    {"error": type(exc).__name__, "stage": "draft", "injected": False},
                    alias,
                    supplier,
                )
        _refresh_state(db, batch_id)
    return view_batch(batch_id)


def _case(db, batch_id, alias):
    batch = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        raise BatchNotFound("Unknown batch")
    case = db.execute("SELECT * FROM batch_cases WHERE batch_id=? AND alias=?", (batch_id, alias)).fetchone()
    if not case:
        raise BatchNotFound("Unknown batch supplier case")
    return batch, case


def revise_case(batch_id, alias, *, version, topic):
    batch = view_batch(batch_id)  # checks stored integrity
    del batch
    with connect() as db:
        row = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if not row:
            raise BatchNotFound("Unknown batch")
        _recheck_live(row)
    with connect(True) as db:
        batch, case = _case(db, batch_id, alias)
        _check_batch_row(db, batch)
        if case["version"] != version or case["state"] not in ("NEEDS_REVIEW", "APPROVED", "REJECTED"):
            raise BatchConflict("Draft cannot be revised")
        lines = json.loads(case["lines_json"])
        if not lines:
            raise BatchConflict("This supplier has no shortage lines")
        content = flowlink.batch_followup({"supplier": case["supplier"], "lines": lines}, topic)
        new_version = case["version"] + 1
        draft_id = uuid4().hex
        draft_digest = digest([batch_id, alias, new_version, content, batch["snapshot_digest"]])
        db.execute(
            "UPDATE batch_cases SET state='NEEDS_REVIEW',version=?,draft_id=?,draft_json=?,draft_digest=?,"
            "decision=NULL,reviewer=NULL,decision_digest=NULL,decided_at=NULL,error=NULL,updated_at=unixepoch()"
            " WHERE batch_id=? AND alias=?",
            (new_version, draft_id, encode(content), draft_digest, batch_id, alias),
        )
        _event(
            db,
            batch_id,
            "CASE_REVISED",
            {"version": new_version, "digest": draft_digest, "topic": topic},
            alias,
            case["supplier"],
        )
        _refresh_state(db, batch_id)
    return view_batch(batch_id)


def decide_case(batch_id, alias, *, version, digest_value, reviewer, decision):
    with connect() as db:
        row = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if not row:
            raise BatchNotFound("Unknown batch")
        _recheck_live(row)
    with connect(True) as db:
        batch, case = _case(db, batch_id, alias)
        _check_batch_row(db, batch)
        if case["draft_json"] is None:
            raise BatchConflict("No draft for this supplier")
        content = json.loads(case["draft_json"])
        try:
            flowlink.check_batch_draft(
                content, {"supplier": case["supplier"], "lines": json.loads(case["lines_json"])}
            )
        except flowlink.ReceiptError as exc:
            raise BatchConflict("STALE_SOURCE") from exc
        if case["version"] != version or case["draft_digest"] != digest_value:
            raise BatchConflict("Stale decision")
        if case["decision"] is not None:
            if (case["reviewer"], case["decision"], case["decision_digest"]) != (
                reviewer,
                decision,
                digest_value,
            ):
                raise BatchConflict("Decision already recorded")
            return _view(db, batch)
        if case["state"] != "NEEDS_REVIEW":
            raise BatchConflict("Case is not awaiting review")
        db.execute(
            "UPDATE batch_cases SET state=?,decision=?,reviewer=?,decision_digest=?,decided_at=unixepoch(),"
            "updated_at=unixepoch() WHERE batch_id=? AND alias=?",
            (
                "APPROVED" if decision == "approve" else "REJECTED",
                decision,
                reviewer,
                digest_value,
                batch_id,
                alias,
            ),
        )
        _event(
            db,
            batch_id,
            "APPROVED" if decision == "approve" else "REJECTED",
            {"version": version, "digest": digest_value, "reviewer": reviewer},
            alias,
            case["supplier"],
        )
        _refresh_state(db, batch_id)
        fresh = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        return _view(db, fresh)


def export_case(batch_id, alias):
    with connect() as db:
        row = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if not row:
            raise BatchNotFound("Unknown batch")
        _recheck_live(row)
    with connect(True) as db:
        batch, case = _case(db, batch_id, alias)
        _check_batch_row(db, batch)
        if case["draft_json"] is None or case["state"] != "APPROVED" or case["decision"] != "approve":
            raise BatchConflict("Approval required")
        if case["decision_digest"] != case["draft_digest"]:
            raise BatchConflict("Approval required")
        content = json.loads(case["draft_json"])
        try:
            flowlink.check_batch_draft(
                content, {"supplier": case["supplier"], "lines": json.loads(case["lines_json"])}
            )
        except flowlink.ReceiptError as exc:
            raise BatchConflict("STALE_SOURCE") from exc
        _event(
            db,
            batch_id,
            "EXPORTED",
            {"version": case["version"], "digest": case["draft_digest"]},
            alias,
            case["supplier"],
        )
        return content["body"], f"followup-{batch_id[:8]}-{alias}.txt"
