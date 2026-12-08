# API contract

One response shape for every turn, one error envelope, and a Server-Sent Events stream for live progress.

- Python models: `ai-service/app/contract.py` (Pydantic, validated in tests)
- TypeScript types: `frontend/src/types/contract.ts`

## Who calls what

```
Browser ──► gateway  /api/*   (public: validation, rate limiting, session handling)
              │
              └──► ai-service  /v1/*   (internal: the agent; never called by the browser)
```

| Public (gateway) | Internal (ai-service) | Purpose |
|---|---|---|
| `POST /api/chat` | `POST /v1/chat` | One turn; JSON response |
| `POST /api/chat/stream` | `POST /v1/chat/stream` | One turn; SSE status updates, then the final response |
| `GET /api/sessions/{session_id}` | `GET /v1/sessions/{session_id}` | The conversation so far (e.g. after a page reload) |
| `GET /health` | `GET /health` | Liveness; the gateway's also reports the ai-service |

## Request

```json
{ "session_id": "6f0c…-uuid (optional)", "message": "My kettle from ORD-1002 arrived broken" }
```

| Field | Rules |
|---|---|
| `message` | Required string, 1–2000 characters, not blank. Trimmed. |
| `session_id` | Optional UUID. **Omit it to start a new conversation**; the response returns the new id. Send it on every later turn. |
| anything else | Rejected (`VALIDATION_ERROR`). |

## Response (every turn)

```json
{
  "session_id": "6f0c2c1e-3b4f-4b8e-9d55-0f6a8a3c9e21",
  "status": "resolved",
  "reply": "Hi Rahul, I'm sorry your Electric Glass Kettle 1.7L arrived damaged. …",
  "toolsUsed": [
    {"name": "lookup_order", "status": "success"},
    {"name": "check_inventory", "status": "success"},
    {"name": "process_refund", "status": "success"},
    {"name": "send_notification", "status": "success"}
  ],
  "data": {
    "order_id": "ORD-1002",
    "resolution": "refund",
    "refund_reference": "RFD-1E58C96D",
    "escalation_ticket": null,
    "sources": []
  },
  "suggestedActions": [
    {"label": "That's all, thanks", "value": "That's all, thanks"},
    {"label": "Talk to a human", "value": "I'd like to talk to a human"}
  ]
}
```

| Field | Type | Notes |
|---|---|---|
| `session_id` | UUID | Same for every turn of a conversation. |
| `status` | `resolved` \| `failed` \| `awaiting` | See `docs/user-journeys.md`. `failed` means handed to a human. |
| `reply` | string | Text for the customer. When escalated, it contains the `ESC-` reference. |
| `toolsUsed` | `{name, status}[]` | Tools run **in this turn**, in order. |
| `data.order_id` | string \| null | The order the conversation is about. |
| `data.resolution` | `exchange` \| `refund` \| `none` | |
| `data.refund_reference` | string \| null | `RFD-…` when refunded. |
| `data.sources` | string[] | Receipt passages behind an answer (`"ORD-1003.pdf#page=1"`); empty otherwise. An addition to the original shape. |
| `data.escalation_ticket` | string \| null | `ESC-…` when `status` is `failed`. An addition to the original shape, so the UI can show the reference without parsing text. |
| `suggestedActions` | `{label, value}[]` | Buttons. Send `value` as the next `message`. |

Field names follow the agreed shape exactly, including the mix of `snake_case` and `camelCase`.

## Streaming (`POST /api/chat/stream`)

Same request body. The response is `text/event-stream`:

```
event: session
data: {"session_id": "6f0c…"}

event: status
data: {"tool": "lookup_order", "message": "Looking up your order…"}

event: tool_result
data: {"tool": "lookup_order", "status": "success"}

event: status
data: {"tool": "check_inventory", "message": "Checking stock…"}

event: tool_result
data: {"tool": "check_inventory", "status": "success"}

event: status
data: {"tool": "process_refund", "message": "Processing refund…"}

…

event: final
data: { …the response object above… }
```

| Event | When | Data |
|---|---|---|
| `session` | First, always | `{session_id}`: lets the UI keep the id even if the turn fails |
| `status` | Before each tool runs | `{tool, message}`: a customer-friendly progress line |
| `tool_result` | After each tool | `{tool, status}` |
| `final` | Last, on success | The full response object |
| `error` | Last, on failure | The error **body** (`{code, message, retryable, request_id}`) |
| `: keep-alive` comment | Every 15 s of silence | none; keeps proxies from closing the connection |

Status messages: `lookup_order` → *Looking up your order…*, `check_inventory` → *Checking stock…*, `process_refund` → *Processing refund…*, `send_notification` → *Sending your confirmation…*, `search_payment_receipt` → *Searching your receipt…*.

Errors found **before** the stream opens (invalid body, unknown session, rate limit) come back as a normal JSON error response, not as a stream. A stream always ends with exactly one `final` or `error` event. If it ends without either, the client should treat the turn as incomplete and offer a retry.

## Error envelope

```json
{
  "error": {
    "code": "SESSION_NOT_FOUND",
    "message": "This conversation has expired or does not exist. Start a new one.",
    "retryable": false,
    "request_id": "4b1d…"
  }
}
```

| `code` | HTTP | `retryable` | Meaning / what the client should do |
|---|---|---|---|
| `VALIDATION_ERROR` | 400 | no | Fix the request. |
| `SESSION_NOT_FOUND` | 404 | no | Session expired (30 min idle) or unknown. Start a new conversation. |
| `NOT_FOUND` | 404 | no | Unknown route. |
| `SESSION_BUSY` | 409 | yes | A turn for this session is still running. Retry shortly. |
| `RATE_LIMITED` | 429 | yes | Too many requests. Wait `Retry-After` seconds. |
| `INTERNAL_ERROR` | 500 | yes | Unexpected failure. Retry once; then escalate. |
| `UPSTREAM_UNAVAILABLE` | 502 | yes | The gateway couldn't reach the ai-service. |
| `MODEL_UNAVAILABLE` | 503 | yes | The LLM API failed (only with `MODEL_BACKEND=claude`). |
| `UPSTREAM_TIMEOUT` | 504 | yes | The turn took longer than the timeout (30 s by default). |

`request_id` matches the `X-Request-Id` response header and the server logs. The client may send its own `X-Request-Id`, and the gateway passes it through to the ai-service.

**Retries are safe for refunds:** a retryable error can happen after some tools have already run (for example, the model fails after a refund was issued). The session state is only saved when a turn completes, so a retry re-runs the turn. `process_refund` refunds an order at most once, so the retry reports the existing refund instead of issuing a second one.

## Sessions

- The server keeps each conversation's message history and current case, keyed by `session_id`, for **30 minutes after the last turn** (`SESSION_TTL_SECONDS`).
- The client only stores the `session_id`. It never resends history.
- One turn at a time per session; a concurrent turn gets `SESSION_BUSY`.

## Session view (`GET /api/sessions/{id}`)

```json
{
  "session_id": "6f0c…",
  "turns": [{"role": "customer", "text": "…"}, {"role": "agent", "text": "…"}],
  "data": {"order_id": "ORD-1002", "resolution": "refund", "refund_reference": "RFD-…", "escalation_ticket": null}
}
```
