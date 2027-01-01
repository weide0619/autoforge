import json
import os
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import batch, flowlink, ops
from .agent import investigate
from .db import StepLog, budget_used, connect, digest, encode, initialize, linked_case, save_draft, view
from .provider import MAX_BYTES, MAX_CALLS, LocalModel
from .reports import ROOT, Reports

METRICS = ops.Metrics("autoforge")
LIMITER = ops.RateLimiter()


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(title="AutoForge", lifespan=lifespan)
app.add_middleware(
    ops.OpsMiddleware,
    service="autoforge",
    env_prefix="AUTOFORGE",
    metrics=METRICS,
    limiter=LIMITER,
)


@app.get("/healthz")
def healthz():
    try:
        with connect() as db:
            db.execute("SELECT 1 FROM cases LIMIT 1").fetchone()
            db.execute("SELECT 1 FROM batches LIMIT 1").fetchone()
        return {"status": "ok", "service": "autoforge", "ready": True, "db": "ok"}
    except Exception:
        return JSONResponse({"status": "error", "service": "autoforge", "ready": False, "db": "error"}, 503)


@app.get("/readyz")
def readyz():
    return healthz()


@app.get("/api/config")
def config():
    return {"flowengine_public_url": os.getenv("FLOWENGINE_PUBLIC_URL", "").strip()}


@app.get("/metrics")
def metrics():
    def extra() -> list[str]:
        try:
            with connect() as db:
                case_rows = db.execute(
                    "SELECT state, count(*) FROM cases GROUP BY state ORDER BY state"
                ).fetchall()
                batch_rows = db.execute(
                    "SELECT state, count(*) FROM batches GROUP BY state ORDER BY state"
                ).fetchall()
            lines = [
                "# HELP autoforge_cases_total Stored single-line cases grouped by state.",
                "# TYPE autoforge_cases_total gauge",
            ]
            for row in case_rows:
                lines.append(f'autoforge_cases_total{{state="{row[0]}"}} {row[1]}')
            lines.extend(
                [
                    "# HELP autoforge_batches_total Stored multi-line batches grouped by state.",
                    "# TYPE autoforge_batches_total gauge",
                ]
            )
            for row in batch_rows:
                lines.append(f'autoforge_batches_total{{state="{row[0]}"}} {row[1]}')
            return lines
        except Exception:
            return []

    return ops.metrics_response(METRICS, extra)


@app.exception_handler(batch.BatchNotFound)
def batch_not_found(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(batch.BatchConflict)
def batch_conflict(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(batch.BatchUnavailable)
def batch_unavailable(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse({"detail": str(exc)}, status_code=503)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Question(Body):
    question: str = Field(min_length=1, max_length=500)
    mode: Literal["rules", "local", "replay"] = "rules"
    quote_ids: tuple[int, int] | None = None
    flow_run_id: str | None = Field(default=None, min_length=1, max_length=64)


class Version(Body):
    version: int


class Decision(Version):
    digest: str
    reviewer: str = Field(min_length=1, max_length=64)
    decision: Literal["approve", "reject"]


class Edit(Version):
    topic: Literal["availability", "delivery"]


class Fault(Body):
    supplier: str = Field(min_length=1, max_length=64)
    stage: Literal["draft"] = "draft"


class BatchCreate(Body):
    flow_run_id: str = Field(min_length=1, max_length=64)
    quote_ids: tuple[int, int] | None = None
    mode: Literal["rules"] = "rules"
    fault: Fault | None = None


class BatchRecover(Body):
    fault: Fault | None = None


def read(db, sid):
    row = db.execute("SELECT * FROM cases WHERE id=?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown case")
    return row


def load_reports(ids):
    if ids is None:
        return Reports.fixture()
    try:
        with httpx.Client(
            base_url=os.environ.get("BOMGUARD_URL", "http://127.0.0.1:8425"),
            headers=ops.service_headers("BOMGUARD_API_TOKEN"),
            timeout=5,
            trust_env=False,
        ) as client:
            return Reports.live(client, ids)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Source unavailable") from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(422, "Invalid source pair") from exc


def fetch_flow(run_id):
    try:
        with httpx.Client(
            base_url=os.environ.get("FLOWENGINE_URL", "http://127.0.0.1:8450"),
            headers=ops.service_headers("FLOWENGINE_API_TOKEN"),
            timeout=5,
            trust_env=False,
        ) as client:
            return flowlink.fetch(client, run_id)
    except flowlink.ReceiptError as exc:
        raise HTTPException(409, f"Flow receipt rejected: {exc}") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503, "FlowEngine unavailable") from exc


def verify_flow(run_id, envelope, reports):
    try:
        verified = flowlink.verify(envelope, reports)
    except flowlink.ReceiptError as exc:
        raise HTTPException(409, f"Flow receipt rejected: {exc}") from exc
    if verified["run_id"] != run_id:
        raise HTTPException(409, "Flow receipt rejected: run id mismatch")
    return verified


@app.get("/api/flows/{run_id}")
def preview_flow(run_id: str):
    envelope = fetch_flow(run_id)
    if not isinstance(envelope, dict):
        raise HTTPException(409, "Invalid receipt")
    ids = None
    if envelope.get("source") == "bomguard-live":
        metas = envelope.get("reports")
        if (
            not isinstance(metas, list)
            or len(metas) != 2
            or not all(isinstance(m, dict) and type(m.get("quote_id")) is int for m in metas)
        ):
            raise HTTPException(409, "Invalid live reports")
        ids = [m["quote_id"] for m in metas]
    reports = load_reports(ids)
    flow = verify_flow(run_id, envelope, reports)
    with connect() as db:
        row = linked_case(db, run_id, digest(reports.raw))
        if row:
            check_link(row)
    return {
        **flow,
        "quote_ids": ids,
        "case_id": row["id"] if row else None,
        "project": reports.raw[0]["project_code"],
        "revision": reports.raw[0]["bom_revision"],
        "suppliers": [
            {
                "alias": alias,
                "name": r["supplier_id"],
                "revision": r["quote_revision"],
                "shortage": reports.lines[f"{alias}/{flow['line_key']}"]["shortage"],
            }
            for alias, r in zip("AB", reports.raw, strict=True)
        ],
    }


def check_link(row, content=None):
    if not (row["flow_run_id"] or row["flow_receipt"] or row["flow_digest"]):
        return
    try:
        raw = json.loads(row["snapshot"])
        if digest(raw) != row["flow_digest"]:
            raise ValueError
        flow = json.loads(row["flow_receipt"])
        reports = Reports(raw)
        if not isinstance(flow, dict) or flow.get("run_id") != row["flow_run_id"]:
            raise ValueError
        if flow != flowlink.verify_summary(flow, reports, flowlink.input_digest(raw)):
            raise ValueError
        flowlink.check_scope(flow, reports, row["question"], content)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "STALE_SOURCE") from exc


def recheck(case):
    if case["source"] == "snapshot":
        return
    snapshots = json.loads(case["snapshot"])
    reports = load_reports([r["quote_id"] for r in snapshots])
    if digest(reports.raw) != digest(snapshots):
        raise HTTPException(409, "STALE_SOURCE")


def run(sid):
    with connect() as db:
        row = read(db, sid)
    version = row["version"]
    snapshot = json.loads(row["snapshot"])
    reports = Reports(snapshot)
    model = None
    replay = None
    if row["mode"] == "local":
        with connect() as db:
            calls, reserved = budget_used(db, sid)
        model = LocalModel(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), spent_calls=calls, spent_bytes=reserved
        )
    if row["mode"] == "replay":
        replay = {
            "plan": {"action": "DRAFT", "scope": "A", "target": "A", "key": "004"},
            "proposals": [
                {"claims": [{"ref": "A/004", "shortage": 60}]},
                {"claims": [{"ref": "A/004", "shortage": 40}]},
            ],
        }
    result = None
    error = None
    try:
        journal = StepLog(sid, version, snapshot)
        result = investigate(row["question"], reports, model=model, replay=replay, steps=journal)
        if row["flow_receipt"]:
            result["flow"] = json.loads(row["flow_receipt"])
            flowlink.check_scope(result["flow"], reports, row["question"], result["draft"])
            result["steps"].append(
                {"tool": "flow_receipt", "verified": True, "run_id": result["flow"]["run_id"]}
            )
        state = "NEEDS_REVIEW" if result["draft"] else "ANSWERED"
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        result = None
        state = "INTERRUPTED"
        error = type(exc).__name__
    with connect(True) as db:
        updated = db.execute(
            "UPDATE cases SET state=?,result=? WHERE id=? AND state='INVESTIGATING' AND version=?",
            (state, encode(result), sid, version),
        )
        if updated.rowcount != 1:
            raise HTTPException(409, "Stale run")
        db.execute(
            "UPDATE attempts SET state=?,calls=?,error=? WHERE case_id=? AND version=?",
            (state, encode(model.calls if model else []), error, sid, version),
        )
        if result and result["draft"]:
            save_draft(db, sid, version, result["draft"], reports.raw)
        return view(db, read(db, sid))


def existing(db, key, fp):
    row = db.execute("SELECT * FROM cases WHERE request_key=?", (key,)).fetchone()
    if row and fp != row["fingerprint"]:
        raise HTTPException(409, "Key already used")
    if row:
        check_link(row)
        return view(db, row)


@app.post("/api/cases")
def create(
    body: Question, key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
):
    if body.mode == "replay" and (
        body.quote_ids is not None or body.question != "Draft a request for Supplier A line 004."
    ):
        raise HTTPException(422, "Replay requires the bundled draft scenario")
    if body.flow_run_id is not None and body.mode == "replay":
        raise HTTPException(422, "Replay does not accept a FlowEngine run")
    fp = digest(body.model_dump())
    with connect() as db:
        if previous := existing(db, key, fp):
            return previous
    reports = load_reports(body.quote_ids)
    flow = None
    if body.flow_run_id:
        envelope = fetch_flow(body.flow_run_id)
        flow = verify_flow(body.flow_run_id, envelope, reports)
        if envelope.get("source") == "bomguard-live" and not body.quote_ids:
            raise HTTPException(409, "Live receipt requires BOMGuard quotes")
    snapshot_digest = digest(reports.raw)
    sid = uuid4().hex
    with connect(True) as db:
        if previous := existing(db, key, fp):
            return previous
        if flow:
            row = linked_case(db, body.flow_run_id, snapshot_digest)
            if row:
                if row["question"] == body.question and row["mode"] == body.mode:
                    check_link(row)
                    return view(db, row)
                raise HTTPException(409, "FlowEngine run already linked to another case")
            try:
                flowlink.check_scope(flow, reports, body.question)
            except flowlink.ReceiptError as exc:
                raise HTTPException(409, f"Flow receipt rejected: {exc}") from exc
        db.execute(
            "INSERT INTO cases(id,request_key,fingerprint,question,mode,state,source,snapshot,flow_run_id,flow_digest,flow_receipt)"
            " VALUES(?,?,?,?,?,'INVESTIGATING',?,?,?,?,?)",
            (
                sid,
                key,
                fp,
                body.question,
                body.mode,
                "live" if body.quote_ids else "snapshot",
                encode(reports.raw),
                body.flow_run_id,
                snapshot_digest if flow else None,
                encode(flow) if flow else None,
            ),
        )
        db.execute("INSERT INTO attempts(case_id,version,state) VALUES(?,1,'INVESTIGATING')", (sid,))
    return run(sid)


@app.get("/api/batch-flows/{run_id}")
def preview_batch_flow(run_id: str):
    envelope = fetch_flow(run_id)
    if (
        not isinstance(envelope, dict)
        or envelope.get("schema_version") != flowlink.BATCH_SCHEMA_VERSION
        or envelope.get("source") != "bomguard-batch"
    ):
        raise HTTPException(409, "Not a batch receipt")
    metas = envelope.get("reports")
    if (
        not isinstance(metas, list)
        or len(metas) != 2
        or not all(isinstance(m, dict) and type(m.get("quote_id")) is int for m in metas)
    ):
        raise HTTPException(409, "Invalid live reports")
    ids = [m["quote_id"] for m in metas]
    reports = load_reports(ids)
    try:
        summary = flowlink.verify_batch(envelope, reports)
    except flowlink.ReceiptError as exc:
        raise HTTPException(409, f"Flow receipt rejected: {exc}") from exc
    if summary["run_id"] != run_id:
        raise HTTPException(409, "Flow receipt rejected: run id mismatch")
    snapshot_digest = "sha256:" + digest(reports.raw)
    existing = batch.find_batch_for_run(run_id, snapshot_digest)
    by_name = {item["supplier"]: item for item in summary["suppliers"]}
    suppliers = []
    for index, report in enumerate(reports.raw):
        alias = "AB"[index]
        item = by_name[report["supplier_id"]]
        lines = [dict(line) for line in item["lines"] if line["shortage"] > 0]
        suppliers.append(
            {
                "alias": alias,
                "name": report["supplier_id"],
                "revision": report["quote_revision"],
                "lines": lines,
                "total_shortage": sum(line["shortage"] for line in lines),
            }
        )
    out = {
        "run_id": run_id,
        "schema_version": summary["schema_version"],
        "input_digest": summary["input_digest"],
        "line_keys": summary["line_keys"],
        "project": reports.raw[0]["project_code"],
        "revision": reports.raw[0]["bom_revision"],
        "quote_ids": ids,
        "batch_id": existing["id"] if existing else None,
        "suppliers": suppliers,
        "lines": summary["lines"],
    }
    public = os.getenv("FLOWENGINE_PUBLIC_URL", "").strip()
    if public:
        out["flowengine_public_url"] = public
    return out


@app.post("/api/batches")
def create_batch(
    body: BatchCreate, key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
):
    fp = digest(body.model_dump())
    with connect() as db:
        existing = db.execute("SELECT * FROM batches WHERE request_key=?", (key,)).fetchone()
        if existing:
            if existing["fingerprint"] != fp:
                raise HTTPException(409, "Key already used")
            pending = db.execute(
                "SELECT count(*) FROM batch_cases WHERE batch_id=? AND state='PENDING'", (existing["id"],)
            ).fetchone()[0]
            batch_id = existing["id"]
            if pending:
                # A previous process may have died between creating the batch and
                # drafting its supplier cases. Replaying the same request resumes it.
                return batch.execute_batch(batch_id, fault=body.fault.model_dump() if body.fault else None)
            return batch.view_batch(batch_id)
    envelope = fetch_flow(body.flow_run_id)
    if (
        not isinstance(envelope, dict)
        or envelope.get("schema_version") != flowlink.BATCH_SCHEMA_VERSION
        or envelope.get("source") != "bomguard-batch"
    ):
        raise HTTPException(409, "Not a batch receipt")
    if not body.quote_ids:
        raise HTTPException(409, "Live batch receipt requires BOMGuard quotes")
    reports = load_reports(body.quote_ids)
    try:
        summary = flowlink.verify_batch(envelope, reports)
    except flowlink.ReceiptError as exc:
        raise HTTPException(409, f"Flow receipt rejected: {exc}") from exc
    if summary["run_id"] != body.flow_run_id:
        raise HTTPException(409, "Flow receipt rejected: run id mismatch")
    if body.fault:
        allowed = {item["supplier"] for item in summary["suppliers"]} | {"A", "B"}
        if body.fault.supplier not in allowed:
            raise HTTPException(409, "Unknown supplier for fault injection")
    batch_id, _ = batch.create_batch(
        key=key,
        fingerprint=fp,
        run_id=body.flow_run_id,
        snapshot=reports.raw,
        envelope=envelope,
        summary=summary,
        source="live" if body.quote_ids else "snapshot",
    )
    return batch.execute_batch(batch_id, fault=body.fault.model_dump() if body.fault else None)


@app.get("/api/batches/{batch_id}")
def get_batch(batch_id: str):
    return batch.view_batch(batch_id)


@app.get("/api/batches/{batch_id}/audit")
def batch_audit(batch_id: str):
    return batch.view_batch(batch_id)


@app.post("/api/batches/{batch_id}/recover")
def recover_batch(batch_id: str, body: BatchRecover | None = None):
    return batch.execute_batch(
        batch_id, recover=True, fault=body.fault.model_dump() if body and body.fault else None
    )


@app.post("/api/batches/{batch_id}/cases/{alias}/decision")
def decide_batch_case(batch_id: str, alias: str, body: Decision):
    return batch.decide_case(
        batch_id,
        alias,
        version=body.version,
        digest_value=body.digest,
        reviewer=body.reviewer,
        decision=body.decision,
    )


@app.post("/api/batches/{batch_id}/cases/{alias}/drafts")
def revise_batch_case(batch_id: str, alias: str, body: Edit):
    return batch.revise_case(batch_id, alias, version=body.version, topic=body.topic)


@app.get("/api/batches/{batch_id}/cases/{alias}/export")
def export_batch_case(batch_id: str, alias: str):
    content, filename = batch.export_case(batch_id, alias)
    return Response(
        content,
        media_type="text/plain",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/cases/{sid}")
def detail(sid: str):
    with connect() as db:
        row = read(db, sid)
        check_link(row)
        return view(db, row)


@app.post("/api/cases/{sid}/resume")
def resume(sid: str, body: Version):
    with connect(True) as db:
        row = read(db, sid)
        check_link(row)
        if row["version"] != body.version or row["state"] != "INTERRUPTED":
            raise HTTPException(409, "Already resumed")
        calls, reserved = budget_used(db, sid)
        if calls >= MAX_CALLS or reserved >= MAX_BYTES:
            raise HTTPException(409, "Model budget exhausted")
        if row["version"] >= 4:
            raise HTTPException(409, "Resume limit reached")
        db.execute("UPDATE cases SET version=version+1,state='INVESTIGATING' WHERE id=?", (sid,))
        db.execute(
            "INSERT INTO attempts(case_id,version,state) VALUES(?,?,'INVESTIGATING')", (sid, body.version + 1)
        )
    return run(sid)


@app.post("/api/cases/{sid}/drafts")
def revise(sid: str, body: Edit):
    with connect(True) as db:
        row = read(db, sid)
        if row["version"] != body.version or row["state"] not in ("NEEDS_REVIEW", "APPROVED", "REJECTED"):
            raise HTTPException(409, "Draft cannot be revised")
        content = json.loads(row["result"])["draft"]
        if body.topic == "delivery":
            content["body"] = content["body"].replace(
                "availability and lead time", "the earliest delivery date"
            )
        check_link(row, content)
        save_draft(db, sid, body.version + 1, content, json.loads(row["snapshot"]))
        db.execute("UPDATE cases SET version=version+1,state='NEEDS_REVIEW' WHERE id=?", (sid,))
        return view(db, read(db, sid))


def lookup(db, did):
    draft = db.execute("SELECT * FROM drafts WHERE id=?", (did,)).fetchone()
    if not draft:
        raise HTTPException(404, "Unknown draft")
    case = read(db, draft["case_id"])
    if case["version"] != draft["revision"]:
        raise HTTPException(409, "Stale draft")
    content = json.loads(draft["content"])
    actual = digest([case["id"], case["version"], content, digest(json.loads(case["snapshot"]))])
    if actual != draft["digest"]:
        raise HTTPException(409, "STALE_SOURCE")
    check_link(case, content)
    return draft, case


@app.post("/api/drafts/{did}/decision")
def decide(did: str, body: Decision):
    with connect() as db:
        _, case = lookup(db, did)
    recheck(case)
    with connect(True) as db:
        draft, case = lookup(db, did)
        if (body.version, body.digest) != (case["version"], draft["digest"]):
            raise HTTPException(409, "Stale decision")
        old = db.execute("SELECT * FROM decisions WHERE draft_id=?", (did,)).fetchone()
        if old:
            if (old["reviewer"], old["decision"]) != (body.reviewer, body.decision):
                raise HTTPException(409, "Decision already recorded")
        else:
            db.execute(
                "INSERT INTO decisions(draft_id,reviewer,decision,digest) VALUES(?,?,?,?)",
                (did, body.reviewer, body.decision, body.digest),
            )
            db.execute(
                "UPDATE cases SET state=? WHERE id=?",
                ("APPROVED" if body.decision == "approve" else "REJECTED", case["id"]),
            )
        return view(db, read(db, case["id"]))


@app.get("/api/drafts/{did}/export")
def export(did: str):
    with connect() as db:
        _, case = lookup(db, did)
    recheck(case)
    with connect() as db:
        draft, case = lookup(db, did)
        content = json.loads(draft["content"])
        actual = digest([case["id"], case["version"], content, digest(json.loads(case["snapshot"]))])
        approved = db.execute(
            "SELECT 1 FROM decisions WHERE draft_id=? AND decision='approve' AND digest=?", (did, actual)
        ).fetchone()
        if not approved or actual != draft["digest"] or case["state"] != "APPROVED":
            raise HTTPException(409, "Approval required")
        return Response(
            content["body"],
            media_type="text/plain",
            headers={
                "Content-Disposition": f'attachment; filename="followup-{did}.txt"',
                "Cache-Control": "no-store",
            },
        )


if (ROOT / "frontend/dist").exists():
    app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True))
