import base64
import json
import logging

import httpx
from app import main as app_main
from fastapi.testclient import TestClient


def make_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_DB", str(tmp_path / "ops.db"))
    app_main.LIMITER.reset()
    app_main.METRICS.reset()
    return TestClient(app_main.app)


def test_healthz_readyz_config_and_security_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWENGINE_PUBLIC_URL", "https://demo.example.com/flowengine")
    with make_client(tmp_path, monkeypatch) as client:
        h = client.get("/healthz", headers={"X-Request-ID": "af-req-1"})
        assert h.status_code == 200
        assert h.json() == {"status": "ok", "service": "autoforge", "ready": True, "db": "ok"}
        assert h.headers["X-Request-ID"] == "af-req-1"
        assert h.headers["X-Content-Type-Options"] == "nosniff"
        assert h.headers["X-Frame-Options"] == "DENY"

        r = client.get("/readyz")
        assert r.status_code == 200 and r.json()["ready"] is True

        cfg = client.get("/api/config")
        assert cfg.status_code == 200
        assert cfg.json() == {"flowengine_public_url": "https://demo.example.com/flowengine"}


def test_auth_bearer_basic_and_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOFORGE_AUTH_TOKENS", "af-tok:alice,af-svc")
    monkeypatch.setenv("AUTOFORGE_BASIC_AUTH", "reviewer:demo-pass")
    with make_client(tmp_path, monkeypatch) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/config").status_code == 200
        assert client.get("/metrics").status_code == 401

        payload = {"question": "Compare both suppliers on line 004.", "mode": "rules"}
        denied = client.post("/api/cases", json=payload, headers={"Idempotency-Key": "k-denied"})
        assert denied.status_code == 401
        assert "Bearer" in denied.headers["WWW-Authenticate"]

        ok = client.post(
            "/api/cases",
            json=payload,
            headers={"Idempotency-Key": "k-ok-1", "Authorization": "Bearer af-tok"},
        )
        assert ok.status_code == 200
        assert ok.headers["X-Authenticated-User"] == "alice"

        creds = base64.b64encode(b"reviewer:demo-pass").decode("ascii")
        ok_basic = client.get(
            f"/api/cases/{ok.json()['id']}",
            headers={"Authorization": f"Basic {creds}"},
        )
        assert ok_basic.status_code == 200
        assert ok_basic.headers["X-Authenticated-User"] == "reviewer"

        monkeypatch.setenv("AUTOFORGE_METRICS_PUBLIC", "1")
        m = client.get("/metrics")
        assert m.status_code == 200
        assert "autoforge_up 1" in m.text
        assert "autoforge_auth_rejected_total 2" in m.text
        assert 'autoforge_cases_total{state="ANSWERED"} 1' in m.text
        assert 'path="/api/cases/{id}"' in m.text


def test_rate_limit_and_json_access_logs(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("AUTOFORGE_RATE_LIMIT_RPM", "2")
    monkeypatch.setenv("AUTOFORGE_TRUST_PROXY", "1")
    with (
        caplog.at_level(logging.INFO, logger="autoforge.access"),
        make_client(tmp_path, monkeypatch) as client,
    ):
        h = {"X-Forwarded-For": "198.51.100.77", "X-Request-ID": "rl-trace-1"}
        r1 = client.get("/api/cases/nonexistent", headers=h)
        r2 = client.get("/api/cases/nonexistent", headers=h)
        r3 = client.get("/api/cases/nonexistent", headers=h)
        assert r1.status_code == 404 and r1.headers["X-RateLimit-Remaining"] == "1"
        assert r2.status_code == 404 and r2.headers["X-RateLimit-Remaining"] == "0"
        assert r3.status_code == 429 and int(r3.headers["Retry-After"]) >= 1
        assert client.get("/healthz", headers=h).status_code == 200

        m = client.get("/metrics")
        assert "autoforge_rate_limited_total 1" in m.text

    logs = [json.loads(r.message) for r in caplog.records if r.name == "autoforge.access"]
    limited = next(item for item in logs if item["status"] == 429)
    assert limited["service"] == "autoforge"
    assert limited["request_id"] == "rl-trace-1"
    assert limited["client_ip"] == "198.51.100.77"


def test_outbound_service_headers_propagate_token_and_request_id(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWENGINE_API_TOKEN", "flow-secret")
    monkeypatch.setenv("BOMGUARD_API_TOKEN", "bom-secret")
    seen_headers = []
    real_client = httpx.Client

    def capture_client(*args, **kwargs):
        seen_headers.append(dict(kwargs.get("headers") or {}))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", capture_client)
    with make_client(tmp_path, monkeypatch) as client:
        # Triggers fetch_flow -> httpx.Client(headers=...) -> fails connection -> 503
        monkeypatch.setenv("FLOWENGINE_URL", "http://127.0.0.1:1")
        resp = client.get(
            "/api/flows/11111111-1111-4111-8111-111111111111",
            headers={"X-Request-ID": "prop-77"},
        )
        assert resp.status_code == 503
    assert seen_headers[0]["Authorization"] == "Bearer flow-secret"
    assert seen_headers[0]["X-Request-ID"] == "prop-77"
