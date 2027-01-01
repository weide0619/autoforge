import json

import httpx
import pytest
from app import batch, flowlink
from app.db import connect
from app.main import app
from app.reports import Reports
from fastapi.testclient import TestClient

REAL_CLIENT = httpx.Client
RUN_ID = "22222222-2222-4222-8222-222222222222"
KEYS = ["001", "004", "009", "017"]
HEADERS = {"Idempotency-Key": "batch-1"}


def mock_flow(monkeypatch, payload):
    def handler(request):
        if isinstance(payload, httpx.Response):
            return payload
        return httpx.Response(200, json=payload)

    def factory(*args, **kwargs):
        return REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("app.main.httpx.Client", factory)


def setup(monkeypatch, envelope=None, live=None):
    envelope = (
        envelope if envelope is not None else flowlink.build_batch_envelope(Reports.fixture(), RUN_ID, KEYS)
    )
    mock_flow(monkeypatch, envelope)
    monkeypatch.setattr("app.main.load_reports", lambda ids: Reports.fixture())

    def live_reports(cls, client, ids):
        return live() if live else Reports.fixture()

    monkeypatch.setattr(batch.Reports, "live", classmethod(live_reports))
    return envelope


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_DB", str(tmp_path / "batch.db"))
    with TestClient(app) as client:
        yield client


def body(**extra):
    return {"flow_run_id": RUN_ID, "quote_ids": [1, 2], "mode": "rules"} | extra


def create(api, key="batch-1", **extra):
    return api.post("/api/batches", json=body(**extra), headers={"Idempotency-Key": key})


def case_view(batch_json, alias):
    return next(item for item in batch_json["suppliers"] if item["alias"] == alias)


def decide(api, batch_id, alias, supplier, decision="approve", reviewer="Sam"):
    return api.post(
        f"/api/batches/{batch_id}/cases/{alias}/decision",
        json={
            "version": supplier["version"],
            "digest": supplier["draft"]["digest"],
            "reviewer": reviewer,
            "decision": decision,
        },
    )


def test_verify_batch_accepts_and_rejects_tamper():
    reports = Reports.fixture()
    good = flowlink.build_batch_envelope(reports, RUN_ID, KEYS)
    verified = flowlink.verify_batch(good, reports)
    assert verified["line_keys"] == KEYS
    assert [item["supplier"] for item in verified["suppliers"]] == ["Supplier A", "Supplier B"]
    assert [item["total_shortage"] for item in verified["suppliers"]] == [260, 200]
    assert verified["lines"][0]["individually_sufficient"] == ["Supplier B"]
    with pytest.raises(flowlink.ReceiptError):
        flowlink.verify(good, reports)  # v1 verifier rejects v2

    mutations = [
        lambda e: e.update(schema_version="flowengine.receipt/v1"),
        lambda e: e.update(state="FAILED"),
        lambda e: e.update(source="bomguard-live"),
        lambda e: e.update(input_digest="sha256:" + "0" * 64),
        lambda e: e.update(line_keys=["001", "004"]),
        lambda e: e.update(line_keys=["004", "001", "009", "017"]),
        lambda e: e["lines"][0].update(need=101),
        lambda e: e["lines"][1].update(individually_sufficient=["Supplier A"]),
        lambda e: e["lines"][1]["quotes"][0].update(shortage=41),
        lambda e: e["lines"][1]["quotes"][1].update(supplier="Supplier A"),
        lambda e: e["suppliers"][0]["lines"][0].update(shortage=49),
        lambda e: e["suppliers"][1].update(total_shortage=201),
        lambda e: e["suppliers"][1]["lines"].pop(),
        lambda e: e["suppliers"].reverse(),
        lambda e: e["reports"][0].update(digest="sha256:" + "0" * 64),
        lambda e: e["reports"][0].update(quote_revision="Q9"),
    ]
    for mutate in mutations:
        bad = json.loads(json.dumps(good))
        mutate(bad)
        with pytest.raises(flowlink.ReceiptError):
            flowlink.verify_batch(bad, reports)


def test_batch_preview_is_read_only_and_reopens_existing_batch(api, monkeypatch):
    setup(monkeypatch)
    preview = api.get(f"/api/batch-flows/{RUN_ID}")
    assert preview.status_code == 200, preview.text
    info = preview.json()
    assert info["batch_id"] is None and info["line_keys"] == KEYS
    assert [(s["alias"], s["name"], s["total_shortage"]) for s in info["suppliers"]] == [
        ("A", "Supplier A", 260),
        ("B", "Supplier B", 200),
    ]
    assert [line["key"] for line in case_view(info, "A")["lines"]] == KEYS
    assert [line["key"] for line in case_view(info, "B")["lines"]] == ["004", "009"]
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 0
    created = create(api)
    assert created.status_code == 200, created.text
    assert api.get(f"/api/batch-flows/{RUN_ID}").json()["batch_id"] == created.json()["id"]


def test_batch_creates_two_isolated_multi_line_drafts(api, monkeypatch):
    setup(monkeypatch)
    response = create(api)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["state"] == "NEEDS_REVIEW"
    assert data["flow"]["line_keys"] == KEYS and data["flow"]["quote_ids"] == [1, 2]
    a, b = case_view(data, "A"), case_view(data, "B")
    assert a["state"] == b["state"] == "NEEDS_REVIEW"
    assert a["total_shortage"] == 260 and b["total_shortage"] == 200
    assert [line["key"] for line in a["lines"]] == KEYS
    assert [line["key"] for line in b["lines"]] == ["004", "009"]
    a_body, b_body = a["draft"]["content"]["body"], b["draft"]["content"]["body"]
    for needle in (
        "Line 001: 50 pieces",
        "Line 004: 40 pieces",
        "Line 009: 140 pieces",
        "Line 017: 30 pieces",
    ):
        assert needle in a_body
    assert "Supplier A" in a_body and "Supplier B" not in a_body and "60 pieces" not in a_body
    for needle in ("Line 004: 60 pieces", "Line 009: 140 pieces"):
        assert needle in b_body
    assert "Supplier B" in b_body and "Supplier A" not in b_body
    for forbidden in ("Supplier A", "Line 001", "Line 017", "Line 004: 40 pieces"):
        assert forbidden not in b_body
    assert a["draft"]["content"]["lines"] == a["lines"]
    assert b["draft"]["content"]["lines"] == b["lines"]
    kinds = [event["kind"] for event in data["events"]]
    assert kinds[0] == "BATCH_CREATED"
    assert kinds.count("CASE_STARTED") == 2 and kinds.count("DRAFT_CREATED") == 2
    assert kinds[-1] == "BATCH_NEEDS_REVIEW"
    assert data["audit_digest"].startswith("sha256:")
    audit = api.get(f"/api/batches/{data['id']}/audit").json()
    assert audit["audit_digest"] == data["audit_digest"]


def test_independent_approval_revision_and_export(api, monkeypatch):
    setup(monkeypatch)
    data = create(api).json()
    bid = data["id"]
    a, b = case_view(data, "A"), case_view(data, "B")
    b_digest = b["draft"]["digest"]

    approved_a = decide(api, bid, "A", a).json()
    a2, b2 = case_view(approved_a, "A"), case_view(approved_a, "B")
    assert a2["state"] == "APPROVED" and a2["export_ready"] is True
    assert b2["state"] == "NEEDS_REVIEW" and b2["draft"]["digest"] == b_digest
    assert approved_a["state"] == "NEEDS_REVIEW"
    export_a = api.get(f"/api/batches/{bid}/cases/A/export")
    assert export_a.status_code == 200 and "Line 001: 50 pieces" in export_a.text
    assert "Supplier B" not in export_a.text
    assert api.get(f"/api/batches/{bid}/cases/B/export").status_code == 409
    assert decide(api, bid, "A", a2, decision="reject").status_code == 409

    revised = api.post(f"/api/batches/{bid}/cases/A/drafts", json={"version": 1, "topic": "delivery"}).json()
    a3, b3 = case_view(revised, "A"), case_view(revised, "B")
    assert a3["state"] == "NEEDS_REVIEW" and a3["version"] == 2 and a3["decision"] is None
    assert "earliest delivery date" in a3["draft"]["content"]["body"]
    assert api.get(f"/api/batches/{bid}/cases/A/export").status_code == 409
    assert b3["draft"]["digest"] == b_digest and b3["version"] == 1
    approved_a2 = decide(api, bid, "A", a3).json()
    assert case_view(approved_a2, "A")["export_ready"] is True
    assert approved_a2["state"] == "NEEDS_REVIEW"
    approved_b = decide(api, bid, "B", case_view(approved_a2, "B"), reviewer="Lee").json()
    assert approved_b["state"] == "COMPLETED"
    assert case_view(approved_b, "B")["state"] == "APPROVED"
    export_b = api.get(f"/api/batches/{bid}/cases/B/export")
    assert export_b.status_code == 200 and "Line 004: 60 pieces" in export_b.text
    kinds = [event["kind"] for event in approved_b["events"]]
    assert {"APPROVED", "CASE_REVISED", "EXPORTED", "BATCH_COMPLETED"}.issubset(kinds)
    assert kinds.count("APPROVED") == 3


def test_partial_failure_recovery_retries_only_interrupted_supplier(api, monkeypatch):
    setup(monkeypatch)
    data = create(api, fault={"supplier": "B", "stage": "draft"}).json()
    bid = data["id"]
    assert data["state"] == "PARTIAL"
    a, b = case_view(data, "A"), case_view(data, "B")
    assert a["state"] == "NEEDS_REVIEW" and a["attempts"] == 1
    assert b["state"] == "INTERRUPTED" and b["error"] == "INJECTED_FAILURE" and b["draft"] is None
    a_digest = a["draft"]["digest"]
    assert any(
        event["kind"] == "CASE_INTERRUPTED" and event["detail"]["injected"] for event in data["events"]
    )
    assert any(event["kind"] == "BATCH_PARTIAL" for event in data["events"])

    approved_a = decide(api, bid, "A", a).json()
    assert case_view(approved_a, "A")["state"] == "APPROVED"
    assert approved_a["state"] == "PARTIAL"

    recovered = api.post(f"/api/batches/{bid}/recover", json={})
    assert recovered.status_code == 200, recovered.text
    after = recovered.json()
    assert after["state"] == "NEEDS_REVIEW"
    a2, b2 = case_view(after, "A"), case_view(after, "B")
    assert a2["state"] == "APPROVED" and a2["draft"]["digest"] == a_digest and a2["attempts"] == 1
    assert b2["state"] == "NEEDS_REVIEW" and b2["attempts"] == 2
    assert "Supplier A" not in b2["draft"]["content"]["body"]
    kinds = [event["kind"] for event in after["events"]]
    assert kinds.count("CASE_STARTED") == 2
    assert kinds.count("CASE_RESUMED") == 1
    assert kinds.count("CASE_RECOVERED") == 1
    assert any(
        event["kind"] == "BATCH_RECOVERED" and event["detail"]["retried"] == ["B"]
        for event in after["events"]
    )
    assert api.post(f"/api/batches/{bid}/recover", json={}).status_code == 409
    done = decide(api, bid, "B", b2).json()
    assert done["state"] == "COMPLETED"


def test_recovery_failure_keeps_other_supplier_untouched(api, monkeypatch):
    setup(monkeypatch)
    data = create(api, fault={"supplier": "Supplier B"}).json()
    bid = data["id"]
    a = case_view(data, "A")
    again = api.post(f"/api/batches/{bid}/recover", json={"fault": {"supplier": "B"}})
    assert again.status_code == 200
    after = again.json()
    assert after["state"] == "PARTIAL"
    assert case_view(after, "A")["draft"]["digest"] == a["draft"]["digest"]
    assert case_view(after, "B")["state"] == "INTERRUPTED" and case_view(after, "B")["attempts"] == 2
    final = api.post(f"/api/batches/{bid}/recover", json={}).json()
    assert final["state"] == "NEEDS_REVIEW"
    assert case_view(final, "B")["attempts"] == 3 and case_view(final, "B")["state"] == "NEEDS_REVIEW"
    assert case_view(final, "A")["attempts"] == 1


def test_no_shortage_supplier_is_skipped(api, monkeypatch):
    setup(monkeypatch, flowlink.build_batch_envelope(Reports.fixture(), RUN_ID, ["001"]))
    data = create(api).json()
    a, b = case_view(data, "A"), case_view(data, "B")
    assert a["state"] == "NEEDS_REVIEW" and b["state"] == "NO_SHORTAGE" and b["draft"] is None
    assert data["state"] == "NEEDS_REVIEW"
    assert api.get(f"/api/batches/{data['id']}/cases/B/export").status_code == 409
    done = decide(api, data["id"], "A", a).json()
    assert done["state"] == "COMPLETED"


def test_batch_idempotency_and_run_lock(api, monkeypatch):
    setup(monkeypatch)
    first = create(api, key="same")
    assert first.status_code == 200
    replay = create(api, key="same")
    assert replay.status_code == 200 and replay.json()["id"] == first.json()["id"]
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM batch_cases").fetchone()[0] == 2
    assert create(api, key="same", fault={"supplier": "B"}).status_code == 409
    new_key = create(api, key="fresh")
    assert new_key.status_code == 200 and new_key.json()["id"] == first.json()["id"]
    assert create(api, key="fresh-other-fault", fault={"supplier": "B"}).status_code == 409
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 1


def test_batch_rejects_tampered_snapshot_draft_and_stale_live_source(api, monkeypatch):
    setup(monkeypatch)
    data = create(api).json()
    bid = data["id"]
    a = case_view(data, "A")
    with connect(True) as db:
        db.execute(
            "UPDATE batch_cases SET draft_json=? WHERE batch_id=? AND alias='A'", ('{"body":"tampered"}', bid)
        )
    assert (
        api.post(
            f"/api/batches/{bid}/cases/A/decision",
            json={"version": 1, "digest": a["draft"]["digest"], "reviewer": "Sam", "decision": "approve"},
        ).status_code
        == 409
    )
    assert (
        api.get(f"/api/batches/{bid}").status_code == 200
    )  # stored snapshot still valid; draft check is on decision
    with connect(True) as db:
        db.execute(
            "UPDATE batch_cases SET draft_json=? WHERE batch_id=? AND alias='A'",
            (json.dumps(a["draft"]["content"]), bid),
        )
    with connect(True) as db:
        row = db.execute("SELECT snapshot FROM batches WHERE id=?", (bid,)).fetchone()
        snapshot = json.loads(row["snapshot"])
        snapshot[0]["findings"][0]["explanation"]["shortage"] = 999
        db.execute("UPDATE batches SET snapshot=? WHERE id=?", (json.dumps(snapshot), bid))
    assert api.get(f"/api/batches/{bid}").status_code == 409
    assert (
        api.post(
            f"/api/batches/{bid}/cases/A/decision",
            json={"version": 1, "digest": a["draft"]["digest"], "reviewer": "Sam", "decision": "approve"},
        ).status_code
        == 409
    )


def test_batch_stale_live_source_blocks_decision_and_export(api, monkeypatch):
    state = {"changed": False}

    def live():
        reports = Reports.fixture()
        if state["changed"]:
            reports.raw[0]["findings"][0]["explanation"]["shortage"] = 51
        return reports

    setup(monkeypatch, live=live)
    data = create(api).json()
    bid = data["id"]
    a = case_view(data, "A")
    state["changed"] = True
    response = api.post(
        f"/api/batches/{bid}/cases/A/decision",
        json={"version": 1, "digest": a["draft"]["digest"], "reviewer": "Sam", "decision": "approve"},
    )
    assert response.status_code == 409 and response.json()["detail"] == "STALE_SOURCE"
    assert api.get(f"/api/batches/{bid}/cases/A/export").status_code == 409


def test_batch_rejects_v1_receipt_and_bad_inputs(api, monkeypatch):
    setup(monkeypatch)
    v1 = flowlink.build_envelope(Reports.fixture(), RUN_ID)
    mock_flow(monkeypatch, v1)
    assert api.get(f"/api/batch-flows/{RUN_ID}").status_code == 409
    assert create(api).status_code == 409
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 0

    setup(monkeypatch)
    missing = api.post("/api/batches", json={"flow_run_id": RUN_ID, "mode": "rules"}, headers=HEADERS)
    assert missing.status_code == 409 and "requires BOMGuard quotes" in missing.json()["detail"]
    bad_fault = create(api, key="fault", fault={"supplier": "Supplier Z"})
    assert bad_fault.status_code == 409
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 0
    assert create(api, key="mode", mode="local").status_code == 422

    mock_flow(monkeypatch, httpx.Response(409, json={"error": "run has not succeeded"}))
    assert create(api, key="failed").status_code == 409
    mock_flow(monkeypatch, httpx.Response(503, json={"error": "unavailable"}))
    assert create(api, key="down").status_code == 503


def pending_batch(key="crashed"):
    """Create the batch row the way the API does, then stop before drafting."""
    envelope = flowlink.build_batch_envelope(Reports.fixture(), RUN_ID, KEYS)
    reports = Reports.fixture()
    summary = flowlink.verify_batch(envelope, reports)
    from app.db import digest

    return batch.create_batch(
        key=key,
        fingerprint=digest({"flow_run_id": RUN_ID, "quote_ids": [1, 2], "mode": "rules", "fault": None}),
        run_id=RUN_ID,
        snapshot=reports.raw,
        envelope=envelope,
        summary=summary,
        source="snapshot",
    )[0]


def test_replay_resumes_batch_left_pending_by_crash(api, monkeypatch):
    setup(monkeypatch)
    bid = pending_batch()
    with connect() as db:
        assert db.execute("SELECT state FROM batches WHERE id=?", (bid,)).fetchone()[0] == "INVESTIGATING"
        states = [
            row[0]
            for row in db.execute("SELECT state FROM batch_cases WHERE batch_id=? ORDER BY alias", (bid,))
        ]
        assert states == ["PENDING", "PENDING"]
        assert (
            db.execute(
                "SELECT count(*) FROM batch_cases WHERE batch_id=? AND draft_json IS NOT NULL", (bid,)
            ).fetchone()[0]
            == 0
        )
    resumed = create(api, key="crashed")
    assert resumed.status_code == 200, resumed.text
    data = resumed.json()
    assert data["id"] == bid and data["state"] == "NEEDS_REVIEW"
    a, b = case_view(data, "A"), case_view(data, "B")
    assert a["state"] == "NEEDS_REVIEW" and b["state"] == "NEEDS_REVIEW"
    assert a["attempts"] == 1 and b["attempts"] == 1
    assert (
        a["draft"]["content"]["supplier"] == "Supplier A"
        and b["draft"]["content"]["supplier"] == "Supplier B"
    )
    kinds = [event["kind"] for event in data["events"]]
    assert kinds.count("BATCH_CREATED") == 1 and kinds.count("CASE_STARTED") == 2
    assert kinds.count("DRAFT_CREATED") == 2 and kinds.count("BATCH_NEEDS_REVIEW") == 1
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM batch_cases").fetchone()[0] == 2
    again = create(api, key="crashed")
    assert again.status_code == 200 and again.json()["audit_digest"] == data["audit_digest"]


def test_recover_resumes_pending_cases_after_crash_before_execution(api, monkeypatch):
    setup(monkeypatch)
    bid = pending_batch("crash-recover")
    recovered = api.post(f"/api/batches/{bid}/recover", json={})
    assert recovered.status_code == 200, recovered.text
    data = recovered.json()
    assert data["state"] == "NEEDS_REVIEW"
    assert all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in data["suppliers"])
    kinds = [event["kind"] for event in data["events"]]
    assert kinds.count("CASE_RESUMED") == 2 and kinds.count("CASE_RECOVERED") == 2
    assert any(
        event["kind"] == "BATCH_RECOVERED" and event["detail"]["retried"] == ["A", "B"]
        for event in data["events"]
    )
    assert "CASE_STARTED" not in kinds
    assert api.post(f"/api/batches/{bid}/recover", json={}).status_code == 409


def test_crash_mid_execution_rolls_back_and_replay_resumes(api, monkeypatch):
    setup(monkeypatch)
    bid = pending_batch("mid-crash")
    original = flowlink.batch_followup

    def die(_supplier_summary, _topic="availability"):
        raise SystemExit("simulated process death")

    monkeypatch.setattr(flowlink, "batch_followup", die)
    with pytest.raises(SystemExit):
        batch.execute_batch(bid)
    with connect() as db:
        row = db.execute("SELECT state FROM batches WHERE id=?", (bid,)).fetchone()
        assert row["state"] == "INVESTIGATING"
        cases = db.execute(
            "SELECT state, attempts, draft_json FROM batch_cases WHERE batch_id=? ORDER BY alias", (bid,)
        ).fetchall()
        assert [(case["state"], case["attempts"], case["draft_json"]) for case in cases] == [
            ("PENDING", 0, None),
            ("PENDING", 0, None),
        ]
        kinds = [
            event[0]
            for event in db.execute("SELECT kind FROM batch_events WHERE batch_id=? ORDER BY id", (bid,))
        ]
        assert kinds == ["BATCH_CREATED"]
    monkeypatch.setattr(flowlink, "batch_followup", original)
    resumed = create(api, key="mid-crash")
    assert resumed.status_code == 200, resumed.text
    data = resumed.json()
    assert data["id"] == bid and data["state"] == "NEEDS_REVIEW"
    assert all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in data["suppliers"])
    kinds = [event["kind"] for event in data["events"]]
    assert kinds.count("CASE_STARTED") == 2 and kinds.count("DRAFT_CREATED") == 2
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM batch_cases").fetchone()[0] == 2


def test_concurrent_recover_resumes_pending_batch_once(api, monkeypatch):
    setup(monkeypatch)
    bid = pending_batch("race-recover")
    from concurrent.futures import ThreadPoolExecutor

    def attempt(_):
        try:
            return batch.execute_batch(bid, recover=True)
        except batch.BatchConflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(attempt, range(4)))
    assert sum(1 for result in results if result is not None) == 1
    data = batch.view_batch(bid)
    assert data["state"] == "NEEDS_REVIEW"
    assert all(item["state"] == "NEEDS_REVIEW" and item["attempts"] == 1 for item in data["suppliers"])
    kinds = [event["kind"] for event in data["events"]]
    assert kinds.count("CASE_RESUMED") == 2
    assert kinds.count("CASE_RECOVERED") == 2
    assert kinds.count("BATCH_RECOVERED") == 1
    with connect() as db:
        assert db.execute("SELECT count(*) FROM batch_cases WHERE batch_id=?", (bid,)).fetchone()[0] == 2


def test_concurrent_decisions_on_same_draft_record_only_one(api, monkeypatch):
    setup(monkeypatch)
    data = create(api).json()
    bid = data["id"]
    a = case_view(data, "A")
    from concurrent.futures import ThreadPoolExecutor

    def approve(reviewer):
        try:
            return batch.decide_case(
                bid,
                "A",
                version=a["version"],
                digest_value=a["draft"]["digest"],
                reviewer=reviewer,
                decision="approve",
            )
        except batch.BatchConflict as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(approve, ["R1", "R2", "R3", "R4"]))
    winners = [result for result in results if isinstance(result, dict)]
    conflicts = [result for result in results if isinstance(result, str)]
    assert len(winners) == 1
    assert len(conflicts) == 3 and all("Decision already recorded" in item for item in conflicts)
    final = batch.view_batch(bid)
    approved_events = [
        event for event in final["events"] if event["kind"] == "APPROVED" and event["alias"] == "A"
    ]
    assert len(approved_events) == 1
    winner_reviewer = case_view(winners[0], "A")["decision"]["reviewer"]
    a_after = case_view(final, "A")
    assert a_after["state"] == "APPROVED"
    assert a_after["decision"]["reviewer"] == winner_reviewer
    assert approved_events[0]["detail"]["reviewer"] == winner_reviewer
    b_after = case_view(final, "B")
    assert b_after["state"] == "NEEDS_REVIEW" and b_after["attempts"] == 1
