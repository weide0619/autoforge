import json
from copy import deepcopy

import httpx
import pytest
from app import main as api_main
from app.main import app
from app.reports import Reports
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def pair():
    return Reports.fixture().raw


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_DB", str(tmp_path / "test.db"))
    with TestClient(app) as client:
        yield client


def route_from(pair, mutate=None):
    fields = (
        "quote_id",
        "run_id",
        "project_code",
        "bom_revision",
        "bom_revision_id",
        "supplier_id",
        "quote_revision",
    )

    def route(request):
        if request.url.path == "/api/quotes":
            return httpx.Response(200, json=[{k: r[k] for k in fields} for r in reversed(pair)])
        run = int(request.url.path.split("/")[-1])
        report = deepcopy(next(r for r in pair if r["run_id"] == run))
        if mutate:
            return mutate(report)
        return httpx.Response(200, json=report)

    return route


REAL_CLIENT = httpx.Client


def use_transport(monkeypatch, handler):
    def factory(*args, **kwargs):
        return REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(api_main.httpx, "Client", factory)


def test_live_pair_maps_aliases_by_quote_id(monkeypatch, pair):
    use_transport(monkeypatch, route_from(pair))
    reports = api_main.load_reports([1, 2])
    assert reports.lines["A/004"]["shortage"] == 40
    assert reports.lines["B/004"]["shortage"] == 60
    assert reports.lines["A/004"]["supplier"] == "Supplier A"


def test_missing_field_rejected(monkeypatch, pair):
    def mutate(report):
        report.pop("findings")
        return httpx.Response(200, json=report)

    use_transport(monkeypatch, route_from(pair, mutate))
    with pytest.raises(HTTPException) as err:
        api_main.load_reports([1, 2])
    assert err.value.status_code == 422


def test_duplicate_alias_rejected(monkeypatch, pair):
    use_transport(monkeypatch, route_from(pair))
    with pytest.raises(HTTPException) as err:
        api_main.load_reports([1, 1])
    assert err.value.status_code == 422


def test_invalid_json_rejected(monkeypatch, pair):
    def mutate(report):
        return httpx.Response(200, text="<html>gateway</html>", headers={"content-type": "text/html"})

    use_transport(monkeypatch, route_from(pair, mutate))
    with pytest.raises(HTTPException) as err:
        api_main.load_reports([1, 2])
    assert err.value.status_code == 422


def test_upstream_disconnect(monkeypatch, pair):
    def route(request):
        raise httpx.ConnectError("connection refused", request=request)

    use_transport(monkeypatch, route)
    with pytest.raises(HTTPException) as err:
        api_main.load_reports([1, 2])
    assert err.value.status_code == 503


def test_version_change_rejected(monkeypatch, pair):
    def mutate(report):
        report["quote_revision"] = "Q9"
        return httpx.Response(200, json=report)

    use_transport(monkeypatch, route_from(pair, mutate))
    with pytest.raises(HTTPException) as err:
        api_main.load_reports([1, 2])
    assert err.value.status_code == 422


def test_changed_finding_invalidates_approval(api, monkeypatch):
    reports = Reports.fixture()
    monkeypatch.setattr("app.main.load_reports", lambda ids: reports)
    payload = {
        "question": "Draft a request for Supplier A line 004.",
        "mode": "rules",
        "quote_ids": [1, 2],
    }
    case = api.post("/api/cases", json=payload, headers={"Idempotency-Key": "live-change"}).json()
    assert case["source"] == "live"
    draft = case["draft"]
    path = f"/api/drafts/{draft['id']}"
    data = dict(reviewer="Sam", version=1, digest=draft["digest"], decision="approve")
    assert api.post(path + "/decision", json=data).status_code == 200
    assert api.get(path + "/export").status_code == 200
    # The evidence changes while the version metadata stays identical.
    reports.raw[0]["findings"][3]["explanation"]["shortage"] = 41
    reports.raw[0]["findings"][3]["explanation"]["calculated_qty"] = 59
    assert api.get(path + "/export").status_code == 409
    response = api.post(path + "/decision", json=data)
    assert response.status_code == 409
    assert json.loads(response.text)["detail"] == "STALE_SOURCE"
