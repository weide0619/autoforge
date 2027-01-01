from __future__ import annotations

import base64
import contextvars
import hmac
import json
import logging
import os
import re
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, PlainTextResponse

REQUEST_ID_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
ACTOR_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("actor", default="")

_VALID_REQ_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ID_SEG = re.compile(r"^([0-9]+|[0-9a-f]{8,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


def normalize_path(path: str) -> str:
    if not path or path == "/":
        return "/"
    parts = ["{id}" if _ID_SEG.match(seg) else seg for seg in path.strip("/").split("/")]
    return "/" + "/".join(parts)


def service_headers(token_env: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(extra or {})
    req_id = REQUEST_ID_VAR.get("")
    if req_id:
        headers["X-Request-ID"] = req_id
    token = os.getenv(token_env, "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _parse_tokens(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" in item:
            token, actor = item.split(":", 1)
            if token.strip():
                pairs.append((token.strip(), actor.strip() or "service"))
        else:
            pairs.append((item, "service"))
    return pairs


def _parse_basic(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        item = item.strip()
        if ":" not in item:
            continue
        user, password = item.split(":", 1)
        if user.strip() and password:
            pairs.append((user.strip(), password))
    return pairs


def _authenticate(
    auth_header: str, tokens: list[tuple[str, str]], basics: list[tuple[str, str]]
) -> str | None:
    if not auth_header:
        return None
    parts = auth_header.split(" ", 1)
    if len(parts) != 2:
        return None
    scheme, credential = parts[0].lower(), parts[1].strip()
    if scheme == "bearer":
        for token, actor in tokens:
            if hmac.compare_digest(credential, token):
                return actor
        return None
    if scheme == "basic":
        try:
            decoded = base64.b64decode(credential, validate=True).decode("utf-8")
        except Exception:
            return None
        if ":" not in decoded:
            return None
        user, password = decoded.split(":", 1)
        for expected_user, expected_pass in basics:
            if hmac.compare_digest(user, expected_user) and hmac.compare_digest(password, expected_pass):
                return expected_user
    return None


class RateLimiter:
    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def allow(self, key: str, limit: int, now: float | None = None) -> tuple[bool, int, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(self.window - (ts - bucket[0])) + 1)
                return False, 0, retry_after
            bucket.append(ts)
            remaining = max(0, limit - len(bucket))
            return True, remaining, 0


class Metrics:
    def __init__(self, service: str) -> None:
        self.service = service
        self.started_at = time.monotonic()
        self._lock = threading.Lock()
        self.requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self.duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self.duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self.auth_rejected = 0
        self.rate_limited = 0

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()
            self.duration_sum.clear()
            self.duration_count.clear()
            self.auth_rejected = 0
            self.rate_limited = 0

    def observe(self, method: str, path: str, status: int, duration_seconds: float) -> None:
        norm = normalize_path(path)
        with self._lock:
            self.requests[(method, norm, status)] += 1
            self.duration_sum[(method, norm)] += duration_seconds
            self.duration_count[(method, norm)] += 1

    def inc_auth_rejected(self) -> None:
        with self._lock:
            self.auth_rejected += 1

    def inc_rate_limited(self) -> None:
        with self._lock:
            self.rate_limited += 1

    def render(self, extra_lines: list[str] | None = None) -> str:
        svc = self.service
        uptime = max(0.0, time.monotonic() - self.started_at)
        lines = [
            f"# HELP {svc}_up Service liveness indicator.",
            f"# TYPE {svc}_up gauge",
            f"{svc}_up 1",
            f"# HELP {svc}_uptime_seconds Seconds since process start.",
            f"# TYPE {svc}_uptime_seconds gauge",
            f"{svc}_uptime_seconds {uptime:.3f}",
        ]
        with self._lock:
            lines.extend(
                [
                    f"# HELP {svc}_auth_rejected_total Total unauthorized requests rejected.",
                    f"# TYPE {svc}_auth_rejected_total counter",
                    f"{svc}_auth_rejected_total {self.auth_rejected}",
                    f"# HELP {svc}_rate_limited_total Total requests rejected by rate limiting.",
                    f"# TYPE {svc}_rate_limited_total counter",
                    f"{svc}_rate_limited_total {self.rate_limited}",
                    f"# HELP {svc}_http_requests_total Total HTTP requests handled.",
                    f"# TYPE {svc}_http_requests_total counter",
                ]
            )
            for (method, path, status), count in sorted(self.requests.items()):
                lines.append(
                    f'{svc}_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {count}'
                )
            lines.extend(
                [
                    f"# HELP {svc}_http_request_duration_seconds HTTP request latency summary.",
                    f"# TYPE {svc}_http_request_duration_seconds summary",
                ]
            )
            for (method, path), total in sorted(self.duration_sum.items()):
                cnt = self.duration_count[(method, path)]
                lines.append(
                    f'{svc}_http_request_duration_seconds_sum{{method="{method}",path="{path}"}} {total:.6f}'
                )
                lines.append(
                    f'{svc}_http_request_duration_seconds_count{{method="{method}",path="{path}"}} {cnt}'
                )
        if extra_lines:
            lines.extend(extra_lines)
        return "\n".join(lines) + "\n"


def metrics_response(metrics: Metrics, extra_fn: Callable[[], list[str]] | None = None) -> PlainTextResponse:
    extra = extra_fn() if extra_fn else []
    return PlainTextResponse(metrics.render(extra), media_type="text/plain; version=0.0.4; charset=utf-8")


class OpsMiddleware:
    def __init__(self, app, *, service: str, env_prefix: str, metrics: Metrics, limiter: RateLimiter) -> None:
        self.app = app
        self.service = service
        self.prefix = env_prefix
        self.metrics = metrics
        self.limiter = limiter
        self.logger = logging.getLogger(f"{service}.access")

    def _client_ip(self, scope, headers: Headers) -> str:
        if os.getenv(f"{self.prefix}_TRUST_PROXY", "0") == "1":
            forwarded = headers.get("x-forwarded-for", "")
            if forwarded:
                first = forwarded.split(",", 1)[0].strip()
                if first:
                    return first
        client = scope.get("client")
        return client[0] if client else "unknown"

    def _requires_auth(self, path: str) -> bool:
        if path in ("/healthz", "/readyz", "/api/config"):
            return False
        if path == "/metrics":
            return os.getenv(f"{self.prefix}_METRICS_PUBLIC", "0") != "1"
        return path.startswith("/api/")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        headers = Headers(scope=scope)
        method = scope.get("method", "GET")
        path = scope.get("path", "/")
        incoming_id = headers.get("x-request-id", "").strip()
        req_id = incoming_id if _VALID_REQ_ID.match(incoming_id) else uuid4().hex[:16]
        client_ip = self._client_ip(scope, headers)

        tokens = _parse_tokens(os.getenv(f"{self.prefix}_AUTH_TOKENS", ""))
        basics = _parse_basic(os.getenv(f"{self.prefix}_BASIC_AUTH", ""))
        auth_enabled = bool(tokens or basics)
        actor = ""
        rate_headers: list[tuple[bytes, bytes]] = []

        token_req = REQUEST_ID_VAR.set(req_id)
        token_actor = ACTOR_VAR.set("")
        status_code = 500

        def apply_common_headers(raw_headers: MutableHeaders) -> None:
            raw_headers["X-Request-ID"] = req_id
            raw_headers["X-Content-Type-Options"] = "nosniff"
            raw_headers["Referrer-Policy"] = "same-origin"
            raw_headers["X-Frame-Options"] = "DENY"
            if actor:
                raw_headers["X-Authenticated-User"] = actor
            for k, v in rate_headers:
                raw_headers[k.decode("latin1")] = v.decode("latin1")

        async def send_with_headers(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                mutable = MutableHeaders(scope=message)
                apply_common_headers(mutable)
            await send(message)

        try:
            if auth_enabled and self._requires_auth(path):
                matched = _authenticate(headers.get("authorization", ""), tokens, basics)
                if not matched:
                    self.metrics.inc_auth_rejected()
                    resp = JSONResponse(
                        {"detail": "Authentication required"},
                        status_code=401,
                        headers={"WWW-Authenticate": f'Bearer, Basic realm="{self.service}"'},
                    )
                    await resp(scope, receive, send_with_headers)
                    return
                actor = matched
                ACTOR_VAR.set(actor)

            rpm_raw = os.getenv(f"{self.prefix}_RATE_LIMIT_RPM", "0").strip()
            rpm = int(rpm_raw) if rpm_raw.isdigit() else 0
            if rpm > 0 and path.startswith("/api/") and path != "/api/config":
                allowed, remaining, retry_after = self.limiter.allow(client_ip, rpm)
                rate_headers.append((b"X-RateLimit-Limit", str(rpm).encode("ascii")))
                rate_headers.append((b"X-RateLimit-Remaining", str(remaining).encode("ascii")))
                if not allowed:
                    self.metrics.inc_rate_limited()
                    resp = JSONResponse(
                        {"detail": "Rate limit exceeded"},
                        status_code=429,
                        headers={"Retry-After": str(retry_after)},
                    )
                    await resp(scope, receive, send_with_headers)
                    return

            await self.app(scope, receive, send_with_headers)
        finally:
            duration = time.perf_counter() - started
            self.metrics.observe(method, path, status_code, duration)
            entry = {
                "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "service": self.service,
                "request_id": req_id,
                "method": method,
                "path": path,
                "status": status_code,
                "duration_ms": round(duration * 1000, 2),
                "client_ip": client_ip,
            }
            if actor:
                entry["actor"] = actor
            self.logger.info(json.dumps(entry, separators=(",", ":")))
            REQUEST_ID_VAR.reset(token_req)
            ACTOR_VAR.reset(token_actor)
