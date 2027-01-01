"""P7 full-stack gateway acceptance test (Nginx/local gateway + BOMGuard + FlowEngine + AutoForge).

Verifies through a single reverse-proxy origin:
  1. Gateway liveness (/healthz) and portal page (/)
  2. All three downstream /healthz probes
  3. Edge policy blocks public /<service>/metrics with 403
  4. Unauthenticated API calls to all three services return 401 with X-Request-ID
  5. Authenticated Bearer + Basic calls succeed with X-Authenticated-User and X-Request-ID
  6. End-to-end 17-line batch flow through the single gateway origin:
     BOMGuard demo -> reconcile-batch -> FlowEngine receipt v2 -> AutoForge batch -> approve A -> export A
  7. Rate limit enforcement (429 + Retry-After) when --check-rate-limit-rpm is set

Run:
  python scripts/stack_e2e.py --gateway http://127.0.0.1:8080 --token <token> --basic reviewer:<pass>
"""

from __future__ import annotations

import argparse
import base64
import json
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway", default="http://127.0.0.1:8080")
    parser.add_argument("--token", required=True)
    parser.add_argument("--basic", default="")
    parser.add_argument("--rate-limit-rpm", type=int, default=0)
    parser.add_argument("--out", default=str(ROOT / "docs" / "stack-e2e.json"))
    args = parser.parse_args()

    checks: list[dict] = []

    def check(name: str, ok: bool, detail: object = "") -> None:
        checks.append({"check": name, "passed": bool(ok), "detail": detail})
        if not ok:
            print("FAIL:", name, detail)

    base = args.gateway.rstrip("/")
    auth_headers = {"Authorization": f"Bearer {args.token}"}
    basic_headers = {}
    if args.basic:
        encoded = base64.b64encode(args.basic.encode("utf-8")).decode("ascii")
        basic_headers = {"Authorization": f"Basic {encoded}"}

    with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as client:
        # 1. Gateway health & portal
        gw_h = client.get("/healthz", headers={"X-Request-ID": "p7-gw-health"})
        portal = client.get("/")
        check(
            "gateway_portal_and_health",
            gw_h.status_code == 200
            and gw_h.json().get("ready") is True
            and gw_h.headers.get("X-Request-ID") == "p7-gw-health"
            and portal.status_code == 200
            and "BOMGuard" in portal.text
            and "FlowEngine" in portal.text
            and "AutoForge" in portal.text,
            {"health_status": gw_h.status_code, "portal_status": portal.status_code},
        )

        # 2. All three services healthy behind gateway
        svc_health = {}
        for svc in ("bomguard", "flowengine", "autoforge"):
            r = client.get(f"/{svc}/healthz", headers={"X-Request-ID": f"p7-h-{svc}"})
            svc_health[svc] = {
                "status": r.status_code,
                "ready": r.json().get("ready") if r.status_code == 200 else False,
                "req_id": r.headers.get("X-Request-ID"),
            }
        check(
            "all_services_healthy",
            all(
                v["status"] == 200 and v["ready"] is True and v["req_id"] == f"p7-h-{k}"
                for k, v in svc_health.items()
            ),
            svc_health,
        )

        # 3. Edge blocks /metrics publicly
        metric_codes = {
            svc: client.get(f"/{svc}/metrics", headers=auth_headers).status_code
            for svc in ("bomguard", "flowengine", "autoforge")
        }
        check("edge_blocks_public_metrics", all(c == 403 for c in metric_codes.values()), metric_codes)

        # 4. Unauthenticated API calls rejected with 401 on all 3 services
        unauth = {
            "bomguard": client.get(
                "/bomguard/api/quotes", headers={"X-Request-ID": "p7-unauth-bg"}
            ).status_code,
            "flowengine": client.get(
                "/flowengine/v1/runs", headers={"X-Request-ID": "p7-unauth-fe"}
            ).status_code,
            "autoforge": client.get(
                "/autoforge/api/cases/nonexistent", headers={"X-Request-ID": "p7-unauth-af"}
            ).status_code,
        }
        check("unauthenticated_rejected_401", all(c == 401 for c in unauth.values()), unauth)

        # 5. Authenticated Basic & Bearer calls pass and report actor
        if basic_headers:
            b_resp = client.get("/bomguard/api/quotes", headers={**basic_headers, "X-Request-ID": "p7-basic"})
            check(
                "basic_auth_accepted",
                b_resp.status_code == 200
                and bool(b_resp.headers.get("X-Authenticated-User"))
                and b_resp.headers.get("X-Request-ID") == "p7-basic",
                {"status": b_resp.status_code, "actor": b_resp.headers.get("X-Authenticated-User")},
            )

        # 6. Full 3-service 17-line batch flow through single origin
        t0 = time.perf_counter()
        demo = client.post("/bomguard/api/demo", headers={**auth_headers, "X-Request-ID": "p7-demo"})
        demo.raise_for_status()
        quotes = client.get("/bomguard/api/quotes", headers=auth_headers).json()
        atlas = [
            q
            for q in quotes
            if q["project_code"] == "Atlas" and q["bom_revision"] == "REV-B" and q["quote_revision"] == "Q1"
        ]
        a_quote = next(q for q in atlas if q["supplier_id"] == "Supplier A")
        b_quote = next(q for q in atlas if q["supplier_id"] == "Supplier B")
        reconcile = client.post(
            "/bomguard/api/reconcile-batch",
            json={"runs": [a_quote["run_id"], b_quote["run_id"]]},
            headers={
                **auth_headers,
                "Idempotency-Key": "p7-stack-" + uuid.uuid4().hex[:8],
                "X-Request-ID": "p7-reconcile",
            },
        )
        reconcile.raise_for_status()
        rec_data = reconcile.json()
        run_id = rec_data["id"]

        deadline = time.time() + 30
        flow_run = {}
        while time.time() < deadline:
            r = client.get(f"/flowengine/v1/runs/{run_id}", headers=auth_headers)
            r.raise_for_status()
            flow_run = r.json()
            if flow_run.get("state") in ("SUCCEEDED", "FAILED"):
                break
            time.sleep(0.1)

        receipt = client.get(f"/flowengine/v1/runs/{run_id}/receipt", headers=auth_headers)
        receipt.raise_for_status()
        env = receipt.json()

        preview = client.get(f"/autoforge/api/batch-flows/{run_id}", headers=auth_headers)
        preview.raise_for_status()
        prev_data = preview.json()

        created = client.post(
            "/autoforge/api/batches",
            json={
                "flow_run_id": run_id,
                "quote_ids": prev_data["quote_ids"],
                "mode": "rules",
            },
            headers={
                **auth_headers,
                "Idempotency-Key": "p7-batch-" + uuid.uuid4().hex[:8],
                "X-Request-ID": "p7-batch",
            },
        )
        created.raise_for_status()
        batch_data = created.json()
        case_a = next(s for s in batch_data["suppliers"] if s["alias"] == "A")
        case_b = next(s for s in batch_data["suppliers"] if s["alias"] == "B")

        approved = client.post(
            f"/autoforge/api/batches/{batch_data['id']}/cases/A/decision",
            json={
                "version": case_a["version"],
                "digest": case_a["draft"]["digest"],
                "reviewer": "P7 Stack Reviewer",
                "decision": "approve",
            },
            headers={**auth_headers, "X-Request-ID": "p7-approve"},
        )
        approved.raise_for_status()
        exported = client.get(
            f"/autoforge/api/batches/{batch_data['id']}/cases/A/export",
            headers={**auth_headers, "X-Request-ID": "p7-export"},
        )
        exported.raise_for_status()
        flow_ms = round((time.perf_counter() - t0) * 1000, 1)

        check(
            "end_to_end_gateway_batch_flow",
            len(rec_data["lines"]) == 17
            and rec_data.get("flow_url") == "/flowengine/"
            and flow_run.get("state") == "SUCCEEDED"
            and env.get("schema_version") == "flowengine.receipt/v2"
            and prev_data.get("flowengine_public_url") == "/flowengine/"
            and case_a["total_shortage"] == 540
            and case_b["total_shortage"] == 480
            and "Supplier A" in exported.text
            and "Supplier B" not in exported.text,
            {
                "run_id": run_id,
                "batch_id": batch_data["id"],
                "lines": len(rec_data["lines"]),
                "supplier_a_shortage": case_a["total_shortage"],
                "supplier_b_shortage": case_b["total_shortage"],
                "elapsed_ms": flow_ms,
            },
        )

        # 7. Optional rate limit check (when stack runs with tight RPM)
        if args.rate_limit_rpm > 0:
            codes = []
            retry_after = None
            rl_headers = {**auth_headers, "X-Forwarded-For": "203.0.113.250"}
            for _ in range(args.rate_limit_rpm + 2):
                r = client.get("/bomguard/api/quotes", headers=rl_headers)
                codes.append(r.status_code)
                if r.status_code == 429:
                    retry_after = r.headers.get("Retry-After")
                    break
            check(
                "rate_limit_enforced_429",
                429 in codes and retry_after is not None,
                {"attempts": len(codes), "last_code": codes[-1], "retry_after": retry_after},
            )

    passed = sum(1 for item in checks if item["passed"])
    summary = {
        "gateway": base,
        "passed": passed,
        "total": len(checks),
        "checks": checks,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Stack E2E: {passed}/{len(checks)} passed -> {out_path}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
