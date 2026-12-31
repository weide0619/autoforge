from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from app.main import app
from app.planner import baseline
from app.provider import LocalModel
from fastapi.testclient import TestClient

QUESTION = "Draft a request for Supplier A line 004."


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_DB", str(tmp_path / "test.db"))
    with TestClient(app) as client:
        yield client


def create_local(api, key="recovery-1"):
    return api.post(
        "/api/cases", json={"question": QUESTION, "mode": "local"}, headers={"Idempotency-Key": key}
    ).json()


def test_resume_reuses_completed_plan_and_recomputes_failed_verify(api, monkeypatch):
    calls = {"plan": 0, "ask": 0}

    def fake_plan(self, text):
        calls["plan"] += 1
        return baseline(text)

    def fake_ask(self, prompt, schema, system):
        calls["ask"] += 1
        if calls["ask"] == 1:
            raise httpx.ConnectError("offline")
        return '{"claims":[{"ref":"A/004","shortage":40}]}'

    monkeypatch.setattr(LocalModel, "plan", fake_plan)
    monkeypatch.setattr(LocalModel, "ask", fake_ask)

    case = create_local(api)
    assert case["state"] == "INTERRUPTED"
    assert len(case["attempts"]) == 1
    first = [(s["tool"], s["state"]) for s in case["steps"]]
    assert first == [("plan", "DONE"), ("get_line", "DONE"), ("verify", "FAILED")]

    resumed = api.post(f"/api/cases/{case['id']}/resume", json={"version": 1}).json()
    assert resumed["state"] == "NEEDS_REVIEW"
    assert len(resumed["attempts"]) == 2
    second = [(s["tool"], s["state"], s["reused"]) for s in resumed["steps"] if s["attempt"] == 2]
    assert second == [("plan", "DONE", 1), ("get_line", "DONE", 0), ("verify", "DONE", 0)]
    assert calls == {"plan": 1, "ask": 2}
    assert resumed["draft"]["content"]["target"] == "A"
    assert "40 pieces" in resumed["draft"]["content"]["body"]


def test_failed_model_step_records_unknown_usage(api, monkeypatch):
    def fake_plan(self, text):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(LocalModel, "plan", fake_plan)
    case = create_local(api)
    assert case["state"] == "INTERRUPTED"
    plan = case["steps"][0]
    assert plan["tool"] == "plan" and plan["state"] == "FAILED" and plan["error"] == "ReadTimeout"
    assert plan["tokens"] is None
    assert plan["reserved"] > 0
    assert case["attempts"][0]["state"] == "INTERRUPTED"


def test_budget_is_cumulative_across_resumes(api, monkeypatch):
    def fake_plan(self, text):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(LocalModel, "plan", fake_plan)
    case = create_local(api)
    sid = case["id"]
    for version in (1, 2, 3):
        response = api.post(f"/api/cases/{sid}/resume", json={"version": version})
        assert response.status_code == 200
        assert response.json()["state"] == "INTERRUPTED"
    blocked = api.post(f"/api/cases/{sid}/resume", json={"version": 4})
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == "Model budget exhausted"
    final = api.get(f"/api/cases/{sid}").json()
    assert len(final["attempts"]) == 4
    assert len([s for s in final["steps"] if s["tool"] == "plan"]) == 4


def test_resume_limit_when_budget_allows(api, monkeypatch):
    monkeypatch.setattr("app.main.MAX_CALLS", 99)

    def fake_plan(self, text):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(LocalModel, "plan", fake_plan)
    case = create_local(api)
    sid = case["id"]
    for version in (1, 2, 3):
        assert api.post(f"/api/cases/{sid}/resume", json={"version": version}).status_code == 200
    blocked = api.post(f"/api/cases/{sid}/resume", json={"version": 4})
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == "Resume limit reached"


def test_concurrent_resume_runs_once(api, monkeypatch):
    state = {"ask": 0}

    def fake_plan(self, text):
        return baseline(text)

    def fake_ask(self, prompt, schema, system):
        state["ask"] += 1
        if state["ask"] == 1:
            raise httpx.ConnectError("offline")
        return '{"claims":[{"ref":"A/004","shortage":40}]}'

    monkeypatch.setattr(LocalModel, "plan", fake_plan)
    monkeypatch.setattr(LocalModel, "ask", fake_ask)
    case = create_local(api)
    assert case["state"] == "INTERRUPTED"

    def resume(_):
        return api.post(f"/api/cases/{case['id']}/resume", json={"version": 1}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(resume, [0, 1])) == [200, 409]
    final = api.get(f"/api/cases/{case['id']}").json()
    assert final["state"] == "NEEDS_REVIEW"
    assert len(final["attempts"]) == 2
