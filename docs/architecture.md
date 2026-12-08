# Architecture

## Overview

```mermaid
flowchart LR
    subgraph Browser
        UI["React chat UI<br/>(Vite + TypeScript)"]
    end

    subgraph Edge["frontend container (nginx :8080)"]
        STATIC["static files"]
        PROXY["/api/* proxy<br/>(SSE: buffering off)"]
    end

    subgraph GW["gateway (Node/Express :3000)"]
        V["validation"]
        RL["rate limiting"]
        RID["request ID + logs"]
        SSEP["SSE pass-through"]
    end

    subgraph AI["ai-service (FastAPI :8000, internal only)"]
        API["/v1 endpoints<br/>contract + error envelope"]
        CONV["Conversation<br/>(session memory, turn status)"]
        AGENT["resolution_agent<br/>ReAct loop, dispatcher, tools"]
        STORE[("session store<br/>30 min TTL")]
    end

    UI -- "GET /" --> STATIC
    UI -- "POST /api/chat/stream" --> PROXY
    PROXY --> V --> RL --> SSEP
    SSEP -- "POST /v1/chat/stream<br/>X-Request-Id" --> API
    API --> CONV --> AGENT
    CONV <--> STORE
    API -. "event: status / final" .-> SSEP -.-> PROXY -.-> UI
```

| Service | Folder | Responsibility | Exposed |
|---|---|---|---|
| frontend | `frontend/` | React chat UI; nginx serves the build and forwards `/api/*` to the gateway | `:8080` |
| gateway | `gateway/` | The only public API: validation, rate limiting, request IDs, session-id checks, proxying JSON and SSE, consistent error envelope | `:3000` |
| ai-service | `ai-service/` | Wraps the existing `resolution_agent` package (imported, not rewritten): runs turns, keeps session memory, streams progress | internal `:8000` only |

The `resolution_agent` package at the repository root is installed into the ai-service image (`pip install .`). The CLI demo, tests and benchmark still use it directly.

## Request flow (one streamed turn)

```mermaid
sequenceDiagram
    participant B as Browser
    participant N as nginx
    participant G as gateway
    participant A as ai-service
    participant S as session store

    B->>N: POST /api/chat/stream {session_id?, message}
    N->>G: same (buffering off)
    G->>G: validate body, rate limit, assign X-Request-Id
    G->>A: POST /v1/chat/stream (X-Request-Id)
    A->>S: load history (if session_id)
    A-->>B: event: session
    loop each tool the agent calls
        A-->>B: event: status "Checking stock…"
        A-->>B: event: tool_result
    end
    A->>S: save history (TTL 30 min)
    A-->>B: event: final {status, reply, toolsUsed, data, suggestedActions}
```

## Two rules the design enforces

1. **The browser never calls the Python service.** The ai-service has no published port in `docker-compose.yml`, and the React client only uses same-origin `/api/*` paths (`frontend/src/api/client.ts`). The gateway test suite checks that `/v1/*` is not reachable through the gateway.
2. **The server remembers the session.** The client keeps only `session_id`. The ai-service stores the full message history and current case per session (30-minute TTL), so a customer who gives the order ID in a later message is understood (`tests/test_journeys.py`, `ai-service/tests/test_api.py`).

## Why a gateway instead of a single server

| | Single-server monolith (React served by FastAPI, which also runs the agent) | Gateway pattern (this repo) |
|---|---|---|
| Moving parts | One process, one deploy | Three services, compose file |
| Public attack surface | The agent process is directly on the internet | Only the gateway is public; the agent is internal |
| Cross-cutting concerns | Validation, rate limiting and auth mixed into agent code | Handled once at the edge, in Node, before any LLM cost is incurred |
| Cost control | Bad or abusive requests reach the model | Rejected at the gateway (400/429) without touching the ai-service; tests check this |
| Scaling | Scale everything together | Scale the ai-service (CPU/LLM-bound) separately from the cheap I/O-bound gateway |
| Swapping the AI side | Front end coupled to Python endpoints | Front end depends only on the gateway contract; the ai-service can change behind it |
| Latency | One hop fewer | One extra local hop (small next to LLM latency) |
| Best for | A prototype or a single developer | A team, or anything that will face real users and an LLM bill |

The monolith is simpler and would be fine for a demo. The gateway was chosen because the course flagged "front end calls the AI service directly" as a mistake, and because the edge is the right place to stop bad and excessive requests before they cost model calls.

## Running it

```bash
docker compose up --build     # http://localhost:8080
```

Local development without Docker:

```bash
pip install -e . -r ai-service/requirements.txt
(cd ai-service && uvicorn app.main:app --port 8000)
(cd gateway && npm install && npm start)        # :3000
(cd frontend && npm install && npm run dev)     # :5173, proxies /api to :3000
```
