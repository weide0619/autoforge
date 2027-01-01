# Full-Stack Deployment, Auth, Rate Limiting & Observability (P7)

This guide covers running **BOMGuard**, **FlowEngine** (PostgreSQL + API + 2 workers), and **AutoForge** behind one reverse proxy with authentication, rate limiting, health probes, structured JSON logs, and Prometheus monitoring.

## Topology

```mermaid
flowchart LR
  Browser[Browser / Client] -->|HTTPS / HTTP :8080| GW[Nginx Gateway]
  GW -->|/bomguard/| BG[BOMGuard :8425]
  GW -->|/flowengine/| FE[FlowEngine API :8450]
  GW -->|/autoforge/| AF[AutoForge :8460]
  BG -->|Bearer token + X-Request-ID| FE
  AF -->|Bearer token + X-Request-ID| BG
  AF -->|Bearer token + X-Request-ID| FE
  FE --> PG[(PostgreSQL 16)]
  W1[Worker 1] --> PG
  W2[Worker 2] --> PG
  Prom[Prometheus :9090] -.->|internal /metrics| BG
  Prom -.->|internal /metrics| FE
  Prom -.->|internal /metrics| AF
```

- **Single-origin routing**: `/` serves the live health portal (`deploy/nginx/index.html`); `/bomguard/`, `/flowengine/`, and `/autoforge/` route to each service. All frontends build with relative asset/API paths and automatically resolve cross-service links (`../flowengine/`, `../autoforge/`) when served under the gateway, while keeping `127.0.0.1:8425/8450/8460` standalone defaults intact.
- **Metrics isolation**: Each service exposes Prometheus text metrics on `/metrics`. On the internal Docker network, Prometheus scrapes `:8425/metrics`, `:8450/metrics`, and `:8460/metrics` directly (`*_METRICS_PUBLIC=1`), while the edge Nginx gateway returns `403` on `/<service>/metrics`.

## Security Controls (Opt-in via Environment Variables)

When auth/rate-limit variables are unset, each service runs in local single-workstation mode (preserving all unit and Playwright tests). In deployed mode (`deploy/compose.stack.yaml`), all controls are enabled:

| Control | BOMGuard | FlowEngine | AutoForge |
|---|---|---|---|
| Bearer tokens (`token:actor,...`) | `BOMGUARD_AUTH_TOKENS` | `FLOW_AUTH_TOKENS` | `AUTOFORGE_AUTH_TOKENS` |
| HTTP Basic (`user:pass,...`) | `BOMGUARD_BASIC_AUTH` | `FLOW_BASIC_AUTH` | `AUTOFORGE_BASIC_AUTH` |
| Per-IP API rate limit (req/min) | `BOMGUARD_RATE_LIMIT_RPM` | `FLOW_RATE_LIMIT_RPM` | `AUTOFORGE_RATE_LIMIT_RPM` |
| Trust `X-Forwarded-For` | `BOMGUARD_TRUST_PROXY=1` | `FLOW_TRUST_PROXY=1` | `AUTOFORGE_TRUST_PROXY=1` |
| Outbound service tokens | `FLOWENGINE_API_TOKEN` | — | `BOMGUARD_API_TOKEN`, `FLOWENGINE_API_TOKEN` |

- Credential verification uses constant-time comparison (`hmac.compare_digest` in Python, `crypto/subtle.ConstantTimeCompare` in Go).
- Unauthorized API calls return `401` with `WWW-Authenticate: Bearer, Basic ...`; throttled clients receive `429` with `Retry-After` and `X-RateLimit-*` headers.
- Every response carries `X-Request-ID`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, and `X-Frame-Options: DENY`.
- Access logs emit one compact JSON line per request (`ts`, `service`, `request_id`, `method`, `path`, `status`, `duration_ms`, `client_ip`, `actor`).

## Run with Docker Compose

Clone the three sibling repositories (`bomguard`, `flowengine`, `autoforge`) into the same parent directory:

```sh
cd autoforge/deploy
cp .env.example .env
# Edit .env with strong passwords/tokens
docker compose -f compose.stack.yaml --profile monitoring up --build --wait -d
```

- Live portal: `http://127.0.0.1:8080/`
- Prometheus UI: `http://127.0.0.1:9090/` (targets & alert rules from `deploy/prometheus/`)
- Automated gateway verification:

```sh
cd autoforge
python3 scripts/stack_e2e.py \
  --gateway http://127.0.0.1:8080 \
  --token "$DEMO_API_TOKEN" \
  --basic "$DEMO_BASIC_USER:$DEMO_BASIC_PASS" \
  --rate-limit-rpm 120
```

## Public Demo Exposure (Cloudflare Quick Tunnel / VPS)

To expose a running gateway over HTTPS without opening inbound firewall ports:

```sh
cloudflared tunnel --url http://127.0.0.1:8080
```

For hosts without Docker, `deploy/local_gateway.py` mirrors the Nginx gateway locally on port `8080`:

```sh
uv run python -m uvicorn deploy.local_gateway:app --host 127.0.0.1 --port 8080
```

Note: `trycloudflare.com` quick tunnels are ephemeral and stop when the host sleeps or the process exits. For a permanent public URL, run `compose.stack.yaml` on a Linux VPS behind Caddy/Nginx TLS or a named Cloudflare Tunnel.

## Limits

- In-memory sliding-window rate limiting is per process; horizontal scaling across multiple API replicas would require a shared Redis store or edge-only rate limiting.
- Basic/Bearer auth uses static environment-configured credentials suitable for single-team demos and internal tools, not multi-tenant OIDC/RBAC.
- Local Windows verification runs without Docker Engine; the full 7-container Compose stack (including PostgreSQL, 2 FlowEngine workers, Nginx gateway, Prometheus scraping, and `scripts/stack_e2e.py`) is built and verified on Ubuntu in GitHub Actions (`stack` job).
