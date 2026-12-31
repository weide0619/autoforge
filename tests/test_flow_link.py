import json

import httpx
import pytest
from app import flowlink
from app.main import app
from app.reports import ROOT, Reports
from fastapi.testclient import TestClient

REAL_CLIENT = httpx.Client
RUN_ID = "11111111-1111-4111-8111-111111111111"
QUESTION = "Draft a request for Supplier A line 004."
HEADERS = {"Idempotency-Key": "flow-1"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_DB", str(tmp_path / "test.db"))
    with TestClient(app) as client:
        yield client


def mock_flow(monkeypatch, payload):
    def handler(request):
        if isinstance(payload, httpx.Response):
            return payload
        if callable(payload):
            return payload(request)
        return httpx.Response(200, json=payload)

    def factory(*args, **kwargs):
        return REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("app.main.httpx.Client", factory)


def envelope(reports=None, **changes):
    data = flowlink.build_envelope(reports or Reports.fixture(), RUN_ID)
    data.update(changes)
    return data


def create_body(**extra):
    return {"question": QUESTION, "mode": "rules", "flow_run_id": RUN_ID} | extra


def test_shared_vector_matches_python():
    vector = json.loads((ROOT / "fixtures/receipt-vector.json").read_text(encoding="utf8"))
    assert [flowlink.report_digest(r) for r in vector["reports"]] == vector["report_digests"]
    assert flowlink.input_digest(vector["reports"]) == vector["input_digest"]
    atlas = Reports.fixture().raw
    assert [flowlink.report_digest(r) for r in atlas] == vector["atlas"]["report_digests"]
    assert flowlink.input_digest(atlas) == vector["atlas"]["input_digest"]


def test_verify_accepts_matching_receipt():
    reports = Reports.fixture()
    result = flowlink.verify(envelope(reports), reports)
    assert result["run_id"] == RUN_ID
    assert result["line_key"] == "004"
    assert result["quotes"] == [
        {"supplier": "Supplier A", "shortage": 40},
        {"supplier": "Supplier B", "shortage": 60},
    ]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(schema_version="flowengine.receipt/v0"),
        lambda e: e.update(state="FAILED"),
        lambda e: e.update(input_digest="sha256:" + "0" * 64),
        lambda e: e["reports"][0].update(quote_revision="Q9"),
        lambda e: e["reports"][0].update(digest="sha256:" + "0" * 64),
        lambda e: e["reports"][0].update(supplier="Supplier B"),
        lambda e: e.update(line_key="0041"),
        lambda e: e.update(quotes=[{"supplier": "Supplier A", "shortage": 40}]),
        lambda e: e.update(
            quotes=[
                {"supplier": "Supplier A", "shortage": 40},
                {"supplier": "Supplier C", "shortage": 60},
            ]
        ),
        lambda e: e.update(
            quotes=[
                {"supplier": "Supplier A", "shortage": 40},
                {"supplier": "Supplier A", "shortage": 60},
            ]
        ),
        lambda e: e.update(
            quotes=[
                {"supplier": "Supplier A", "shortage": 41},
                {"supplier": "Supplier B", "shortage": 60},
            ]
        ),
        lambda e: e.update(
            quotes=[
                {"supplier": "Supplier A", "shortage": 40},
                {"supplier": "Supplier B", "shortage": "60"},
            ]
        ),
        lambda e: e.update(line_key="999"),
    ],
)
def test_verify_rejects_tampered_receipt(mutate):
    reports = Reports.fixture()
    bad = envelope(reports)
    mutate(bad)
    with pytest.raises(flowlink.ReceiptError):
        flowlink.verify(bad, reports)


def test_verify_rejects_changed_snapshot():
    reports = Reports.fixture()
    good = envelope(reports)
    reports.raw[0]["findings"][3]["explanation"]["shortage"] = 41
    with pytest.raises(flowlink.ReceiptError):
        flowlink.verify(good, reports)


def test_verify_rejects_unverifiable_quantity():
    reports = Reports.fixture()
    good = envelope(reports)
    reports.raw[0]["findings"][3]["explanation"]["calculated_qty"] = None
    with pytest.raises(flowlink.ReceiptError):
        flowlink.verify(good, reports)


def test_fetch_maps_http_failures():
    def transport(status, payload=None):
        return REAL_CLIENT(
            base_url="http://flow",
            transport=httpx.MockTransport(lambda request: httpx.Response(status, json=payload)),
        )

    with pytest.raises(flowlink.ReceiptError):
        flowlink.fetch(transport(200, {}), "not-a-run-id")
    with pytest.raises(flowlink.ReceiptError, match="not succeeded"):
        flowlink.fetch(transport(409, {"error": "run has not succeeded"}), RUN_ID)
    with pytest.raises(flowlink.ReceiptError, match="Unknown"):
        flowlink.fetch(transport(404, {"error": "no rows"}), RUN_ID)
    with pytest.raises(httpx.HTTPError):
        flowlink.fetch(transport(500, {"error": "storage error"}), RUN_ID)
    envelope_data = envelope()
    fetched = flowlink.fetch(transport(200, envelope_data), RUN_ID)
    assert fetched["line_key"] == "004"


def test_case_from_verified_receipt_creates_draft(api, monkeypatch):
    mock_flow(monkeypatch, envelope())
    case = api.post("/api/cases", json=create_body(), headers=HEADERS).json()
    assert case["state"] == "NEEDS_REVIEW"
    assert case["flow"]["run_id"] == RUN_ID
    assert case["flow"]["line_key"] == "004"
    assert case["draft"]["content"]["target"] == "A"
    assert "40 pieces" in case["draft"]["content"]["body"]
    assert any(step["tool"] == "flow_receipt" and step["verified"] for step in case["result"]["steps"])


def test_same_run_is_idempotent_and_question_locked(api, monkeypatch):
    mock_flow(monkeypatch, envelope())
    first = api.post("/api/cases", json=create_body(), headers={"Idempotency-Key": "a"}).json()
    again = api.post("/api/cases", json=create_body(), headers={"Idempotency-Key": "b"}).json()
    assert again["id"] == first["id"]
    assert len(again["attempts"]) == 1
    other = api.post(
        "/api/cases",
        json=create_body(question="Compare both suppliers on line 004."),
        headers={"Idempotency-Key": "c"},
    )
    assert other.status_code == 409
    assert other.json()["detail"] == "FlowEngine run already linked to another case"


def test_rejected_receipt_creates_no_case(api, monkeypatch):
    bad = envelope()
    bad["quotes"][0]["shortage"] = 41
    mock_flow(monkeypatch, bad)
    response = api.post("/api/cases", json=create_body(), headers=HEADERS)
    assert response.status_code == 409
    assert "does not match the source rows" in response.json()["detail"]
    from app.db import connect

    with connect() as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 0


def test_failed_run_and_unavailable_service_block_draft(api, monkeypatch):
    mock_flow(monkeypatch, httpx.Response(409, json={"error": "run has not succeeded"}))
    failed = api.post("/api/cases", json=create_body(), headers=HEADERS)
    assert failed.status_code == 409
    assert "not succeeded" in failed.json()["detail"]
    mock_flow(monkeypatch, httpx.Response(503, json={"error": "unavailable"}))
    down = api.post("/api/cases", json=create_body(), headers={"Idempotency-Key": "down"})
    assert down.status_code == 503


def test_tampered_snapshot_blocks_export_and_revision_is_version_bound(api, monkeypatch, tmp_path):
    mock_flow(monkeypatch, envelope())
    case = api.post("/api/cases", json=create_body(), headers=HEADERS).json()
    draft = case["draft"]
    path = f"/api/drafts/{draft['id']}"
    decision = dict(reviewer="Sam", version=1, digest=draft["digest"], decision="approve")
    assert api.post(path + "/decision", json=decision).status_code == 200
    assert "40 pieces" in api.get(path + "/export").text
    revised = api.post(f"/api/cases/{case['id']}/drafts", json={"version": 1, "topic": "delivery"}).json()
    assert revised["version"] == 2
    assert api.get(path + "/export").status_code == 409
    new_draft = revised["draft"]
    new_path = f"/api/drafts/{new_draft['id']}"
    new_decision = dict(reviewer="Sam", version=2, digest=new_draft["digest"], decision="approve")
    assert api.post(new_path + "/decision", json=new_decision).status_code == 200
    assert "earliest delivery date" in api.get(new_path + "/export").text
    # Tamper with the stored snapshot: approval and export must reject it.
    from app.db import connect

    with connect(True) as db:
        row = db.execute("SELECT snapshot FROM cases WHERE id=?", (case["id"],)).fetchone()
        snapshot = json.loads(row["snapshot"])
        snapshot[0]["findings"][3]["explanation"]["shortage"] = 41
        db.execute("UPDATE cases SET snapshot=? WHERE id=?", (json.dumps(snapshot), case["id"]))
    assert api.get(new_path + "/export").status_code == 409
    rejected = api.post(new_path + "/decision", json=new_decision)
    assert rejected.status_code == 409
    assert rejected.json()["detail"] == "STALE_SOURCE"
