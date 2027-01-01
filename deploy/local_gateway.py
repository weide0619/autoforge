"""Local reverse-proxy gateway for non-Docker development and Cloudflare Tunnel demos.

Mirrors deploy/nginx/nginx.conf routing:
  /             -> deploy/nginx/index.html
  /healthz      -> gateway liveness JSON
  /bomguard/    -> BOMGUARD_URL    (default http://127.0.0.1:8425)
  /flowengine/  -> FLOWENGINE_URL  (default http://127.0.0.1:8450)
  /autoforge/   -> AUTOFORGE_URL   (default http://127.0.0.1:8460)
  /<svc>/metrics -> 403 (internal only, matching edge Nginx policy)

Run from autoforge repository:
  uv run python -m uvicorn deploy.local_gateway:app --host 127.0.0.1 --port 8080
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

ROOT = Path(__file__).resolve().parent
INDEX_HTML = (ROOT / "nginx" / "index.html").read_text(encoding="utf-8")

UPSTREAMS = {
    "bomguard": os.getenv("BOMGUARD_URL", "http://127.0.0.1:8425").rstrip("/"),
    "flowengine": os.getenv("FLOWENGINE_URL", "http://127.0.0.1:8450").rstrip("/"),
    "autoforge": os.getenv("AUTOFORGE_URL", "http://127.0.0.1:8460").rstrip("/"),
}
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}

app = FastAPI(title="Local Gateway")


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "gateway", "ready": True}


@app.get("/", response_class=HTMLResponse)
def portal():
    return HTMLResponse(INDEX_HTML)


@app.api_route("/{service}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"])
def redirect_slash(service: str):
    if service in UPSTREAMS:
        return RedirectResponse(f"/{service}/", status_code=308)
    return JSONResponse({"detail": "Not found"}, status_code=404)


@app.api_route("/{service}/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"])
async def proxy(service: str, path: str, request: Request):
    base = UPSTREAMS.get(service)
    if not base:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if path == "metrics":
        return JSONResponse({"detail": "metrics are internal only"}, status_code=403)

    req_id = request.headers.get("x-request-id") or uuid4().hex[:16]
    forward_headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    forward_headers["X-Request-ID"] = req_id
    peer = request.client.host if request.client else "127.0.0.1"
    prior_xff = request.headers.get("x-forwarded-for", "")
    forward_headers["X-Forwarded-For"] = f"{prior_xff}, {peer}".strip(", ") if prior_xff else peer
    forward_headers["X-Forwarded-Proto"] = request.url.scheme

    url = f"{base}/{path}"
    if request.url.query:
        url += f"?{request.url.query}"

    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            upstream = await client.request(
                request.method,
                url,
                content=body,
                headers=forward_headers,
                follow_redirects=False,
            )
    except httpx.HTTPError:
        return JSONResponse(
            {"detail": f"{service} upstream unavailable"},
            status_code=502,
            headers={"X-Request-ID": req_id},
        )

    out_headers = {
        k: v
        for k, v in upstream.headers.items()
        if k.lower() not in HOP_BY_HOP and k.lower() != "x-request-id"
    }
    out_headers["X-Request-ID"] = req_id
    return Response(content=upstream.content, status_code=upstream.status_code, headers=out_headers)
