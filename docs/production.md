# Production basics

What is **built and tested** in this repo, and what would come next. Nothing here is deployed: the stack runs locally with `docker compose up` and in CI.

## Done

### Rate limiting (gateway)
- `express-rate-limit` on `POST /api/chat` and `/api/chat/stream`: **20 requests per minute per client IP** by default (`RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_WINDOW_MS`).
- Over the limit, the response is `429 RATE_LIMITED` with `retryable: true` and a `Retry-After` header. The UI shows the wait time. Limited requests never reach the ai-service.
- `/health` is not limited. Behind nginx, `TRUST_PROXY=1` makes the limit apply per real client, not per proxy.
- **Sandbox only.** Free-tier LLM APIs typically allow about **5 requests per minute**, and one customer turn makes several model calls (4–5 for a refund). With `MODEL_BACKEND=claude` on a free tier, even one active user can hit the provider's limit. That shows up as `MODEL_UNAVAILABLE`, which is retryable. Real traffic needs a paid tier, a per-user budget, and a queue in front of the model.

### Session store (ai-service)
- **Redis** when `REDIS_URL` is set and reachable. Each conversation is stored as `session:<uuid>` with a **30-minute sliding TTL** (`SESSION_TTL_SECONDS`).
- Sessions survive an ai-service restart and are shared by replicas. This was tested with two app instances on one Redis, and checked by hand with `docker compose restart ai-service`.
- **Falls back to in-memory** when Redis isn't configured or is unreachable at start-up. If Redis fails mid-flight, the failing call falls back to memory and logs `redis_unavailable_falling_back_to_memory`. `/health` reports `"session_store": "redis (degraded: using memory)"`, and the store switches back when Redis recovers.
- Sessions saved during an outage live only in that process.

### Structured logs with a request ID
- Both services log **one JSON object per line**: `time`, `level`, `service`, `msg`, `request_id`, `session_id`, `status`, `duration_ms`.
- The request ID is taken from `X-Request-Id`: nginx sets `$request_id`, and the gateway generates one if it's missing. It is passed gateway → ai-service, returned in the response header, and included in every error envelope, so one ID finds a request across both services.
- The ai-service also logs a `turn` line: status, resolution, iterations, the tools called with their outcome, and any escalation ticket.

### Metrics (JSON at `GET /metrics`)

| Service | Metrics |
|---|---|
| gateway | Requests by method, route and status; latency (count, avg, p50, p95, max over the last 1000 requests); rate-limited count |
| ai-service | The same request and latency figures; turns by status; resolutions (exchange/refund/none); **tool calls** by tool and outcome; **escalations**; errors by code |

These metrics are in-process and reset on restart. They're good enough to see what's happening locally and in tests, but they are not a monitoring system.

### Refunds are idempotent
`process_refund` refunds an order at most once: a repeat (a resent message, a new session, a retry after a failed turn, or concurrent requests) returns `ALREADY_REFUNDED` with the original reference. The check is atomic within one ai-service process; with several replicas and a real payment system, the same rule belongs in the payments database (a unique constraint on the order) or as an idempotency key sent to the payment provider.

### Also in place
- `/health` on every service, used by Docker health checks; `depends_on` waits for healthy dependencies.
- The ai-service has no published port. Containers run as non-root users.
- Timeouts at each hop: ai-service turn 30 s, gateway 35 s, browser 45 s. SSE keep-alives every 15 s, and nginx buffering is off for the stream.
- Errors use one envelope with `retryable`, and the UI only offers "Try again" when retrying makes sense.
- No secrets in the repo: `.env` is gitignored and `.env.example` holds placeholders. With no key, the offline model is used.

## Known gaps (would fix before real users)
- **Per-session lock is per process:** two replicas could run turns for the same session at once. Fix: a short Redis lock (`SET NX PX`) around each turn.
- **Rate limit counters are per gateway instance** (in memory). Fix: the Redis store for `express-rate-limit`.
- **No authentication:** anyone with a session ID can continue that conversation. Fix: sign the session ID into an HttpOnly cookie, or put authentication in front of the gateway.
- **Mock data:** orders, refunds and email are in-memory mocks that reset on restart.

## Next steps (not built)

| Area | What it would look like |
|---|---|
| **CDN / edge** | Serve the static React build from a CDN (CloudFront, Cloudflare). Route `/api/*` to the gateway through the edge without caching, and make sure the edge doesn't buffer SSE. Basic bot protection and rate limiting at the edge before the gateway. |
| **Kubernetes** | One Deployment per service. Readiness and liveness probes on `/health`. HPA on the ai-service by CPU or in-flight turns. The gateway Service is `ClusterIP` behind an Ingress; the ai-service is never exposed. Redis via a managed service. Secrets (`ANTHROPIC_API_KEY`) from a secret manager, not env files. |
| **Monitoring** | Export metrics in Prometheus format (or OpenTelemetry) instead of JSON. Dashboards for p95 latency, turns by status, escalation rate and tool error rate. Alerts on error rate and on `MODEL_UNAVAILABLE`. Ship JSON logs to a log store (Loki, CloudWatch, ELK) and search by `request_id`. Add OpenTelemetry tracing across gateway → ai-service → model. |
| **LLM operations** | Track tokens and cost per turn. Use prompt caching on the model call. Keep a fallback model. Run an evaluation set (these journeys) on every prompt change, using the decision-equality test as the template. |
