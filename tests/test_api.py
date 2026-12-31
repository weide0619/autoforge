from concurrent.futures import ThreadPoolExecutor

import pytest
from app.main import app
from fastapi.testclient import TestClient


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_DB", str(tmp_path / "test.db"))
    with TestClient(app) as client:
        yield client


payload = {"question": "Draft a request for Supplier A line 004.", "mode": "replay"}
headers = {"Idempotency-Key": "one"}


def test_approval(api):
    case = api.post("/api/cases", json=payload, headers=headers).json()
    assert case["state"] == "NEEDS_REVIEW"
    assert api.post("/api/cases", json=payload, headers=headers).json()["id"] == case["id"]
    assert api.post("/api/cases", json={"question": "B 005"}, headers=headers).status_code == 409
    draft = case["draft"]
    path = "/api/drafts/" + draft["id"]
    assert api.get(path + "/export").status_code == 409
    data = dict(reviewer="Sam", version=1, digest=draft["digest"], decision="approve")
    assert api.post(path + "/decision", json=data | {"digest": "other"}).status_code == 409
    for _ in range(2):
        assert api.post(path + "/decision", json=data).json()["state"] == "APPROVED"
    assert "40 pieces" in api.get(path + "/export").text
    after = api.post(f"/api/cases/{case['id']}/drafts", json={"version": 1, "topic": "delivery"}).json()
    assert after["state"] == "NEEDS_REVIEW"
    assert api.get(path + "/export").status_code == 409
    assert api.get("/api/drafts/" + after["draft"]["id"] + "/export").status_code == 409


def test_race(api):
    d = api.post("/api/cases", json=payload, headers=headers).json()["draft"]

    def decide(choice):
        return api.post(
            "/api/drafts/" + d["id"] + "/decision",
            json=dict(reviewer="Sam", version=1, digest=d["digest"], decision=choice),
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(decide, ["approve", "reject"])) == [200, 409]


def test_resume(api, monkeypatch):
    import httpx
    from app.planner import baseline
    from app.provider import LocalModel

    def offline(self, text):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(LocalModel, "plan", offline)
    case = api.post("/api/cases", json=payload | {"mode": "local"}, headers=headers).json()
    assert case["state"] == "INTERRUPTED"
    monkeypatch.setattr(LocalModel, "plan", lambda self, q: baseline(q))
    monkeypatch.setattr(LocalModel, "ask", lambda *args: '{"claims":[{"ref":"A/004","shortage":40}]}')
    path = f"/api/cases/{case['id']}/resume"
    after = api.post(path, json={"version": 1}).json()
    assert after["state"] == "NEEDS_REVIEW" and len(after["attempts"]) == 2
    assert api.post(path, json={"version": 1}).status_code == 409


def test_upstream_change(api, monkeypatch):
    from app.reports import Reports

    reports = Reports.fixture()
    monkeypatch.setattr("app.main.load_reports", lambda ids: reports)
    case = api.post(
        "/api/cases", json=payload | {"mode": "rules", "quote_ids": [1, 2]}, headers=headers
    ).json()
    draft = case["draft"]
    path = f"/api/drafts/{draft['id']}"
    data = dict(reviewer="Sam", version=1, digest=draft["digest"], decision="approve")
    assert api.post(path + "/decision", json=data).status_code == 200
    reports.raw[0]["run_id"] += 1
    assert api.get(path + "/export").status_code == 409
