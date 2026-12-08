# Decision-Making Resolution Agent

**Assignment:** Building a Decision-Making Resolution Agent (Agentic AI: Build an Agent That Uses Tools)

## Why I built this

I built this as an assignment for Xebia's Forward Deployed Engineer (FDE) Launchpad programme. The goal was to learn how AI agents go beyond chatting and take real actions: reading data, making a decision, and carrying it out safely with guardrails.

## What it does

An autonomous, tool-using agent that resolves a customer's damaged-item complaint. It reads the order record and checks warehouse inventory. If the item can be exchanged, it confirms the exchange. If the replacement is out of stock or the order is ineligible, it initiates a refund. It then sends a confirmation notification and summarises the resolution for the customer.

## Run

```bash
pip install -r requirements.txt
python run_demo.py           # the 4 acceptance scenarios, with the full reasoning trace
python -m pytest -v          # agent tests: acceptance, guardrails, optimisation, journeys, retrieval
python run_demo.py --optimised   # same scenarios on the optimised path
python -m benchmarks.benchmark   # baseline vs optimised, writes benchmarks/results.md

export ANTHROPIC_API_KEY=... # optional: drive the same loop with Claude
python run_demo.py --claude
```

Without an API key, the demo uses `PolicyModel`, a deterministic offline stand-in for the LLM. It decides only from the conversation history, never from the database, so the tool loop, dispatcher and guardrails run exactly as they would with a real model.

## Full-stack app

```bash
docker compose up --build    # http://localhost:8080 (frontend) and :3000 (gateway API)
```

```
frontend/    React (Vite + TypeScript) chat UI, served by nginx, which forwards /api to the gateway
gateway/     Node/Express API gateway: validation, rate limiting, request IDs, SSE proxy
ai-service/  FastAPI around the resolution_agent package (reused, not rewritten)
docs/        user journeys, API contract, architecture
```

Screenshots of the UI on the offline `PolicyModel` (no API key):

| Start screen | Refund across two turns, then a repeat request refused (desktop) | The same on a phone |
|---|---|---|
| <img src="docs/screenshots/start.png" alt="Start screen with example prompts" width="300"> | <img src="docs/screenshots/refund-desktop.png" alt="Customer gives the order ID in a second turn, gets a refund, and a repeat request returns the original reference" width="300"> | <img src="docs/screenshots/refund-phone.png" alt="Repeat refund request refused on a phone layout" width="180"> |

Compose also starts Redis for sessions (30-minute TTL; the ai-service falls back to in-memory if Redis is down). Both services write JSON logs that share a request ID and expose `GET /metrics`. The gateway rate-limits chat requests. See [`docs/production.md`](docs/production.md) for what is done and what isn't.

The browser only talks to the gateway; the ai-service has no public port. The server keeps each conversation's history by `session_id`. Everything runs offline with `PolicyModel` by default. To use Claude, set `MODEL_BACKEND=claude` and `ANTHROPIC_API_KEY` (see `.env.example`). See [`docs/architecture.md`](docs/architecture.md) and [`docs/api-contract.md`](docs/api-contract.md).

## Testing

| Suite | Tools | Tests | Coverage (lines) |
|---|---|---|---|
| ai-service: agent package + FastAPI app | pytest, pytest-cov | 166 (+1 that runs only with a real Redis) | 99% |
| gateway | Mocha, Chai, Supertest, c8 | 40 | 99.0% (branches 94%) |
| frontend | Vitest, React Testing Library | 32 | 100% (branches 90.6%) |
| end-to-end, across the real stack, offline model | Playwright (desktop and phone viewports) | 2 × 2 | n/a |

```bash
PYTHONPATH=ai-service python -m pytest tests ai-service/tests --cov=resolution_agent --cov=ai-service/app
(cd gateway && npm run coverage)
(cd frontend && npm run coverage)
(cd e2e && npm install && npx playwright install chromium && npm test)
```

`.github/workflows/ci.yml` runs all of these, plus `docker compose build`. Each unit suite fails below 80% coverage.

## Structure (mapped to the assignment steps)

| Step | File | Implementation |
|---|---|---|
| 1. Functional tools | `resolution_agent/tools.py` | `lookup_order`, `check_inventory`, `process_refund`, `send_notification`. Each returns structured data with `status: success \| error`. |
| 2. Tool contracts | `resolution_agent/schemas.py` | A name, description, typed and described parameters, and `required` fields for each tool. The refund description says it is used only when a replacement is unavailable or the order is ineligible. |
| 3. Registration & safe dispatch | `resolution_agent/dispatcher.py` | `TOOL_REGISTRY` whitelist. `dispatch()` rejects unregistered tools with `UNAUTHORIZED_TOOL`. |
| 4. Agentic state loop (ReAct) | `resolution_agent/agent.py` | Ordered message history → model call with tool schemas → detect tool calls → execute through the dispatcher → append results, linked by `tool_use_id` → repeat until a final text answer. |
| 5. Guardrails | `agent.py`, `dispatcher.py`, `tools.py` | `MAX_ITERATIONS = 5`, then a safe halt and human escalation. Tools return error payloads (e.g. `ORDER_NOT_FOUND`) instead of crashing. Malformed or invalid arguments go back into the loop as errors so the model can self-correct. |

Supporting files: `database.py` (mock orders, inventory, refunds and outbox), `models.py` (`ClaudeModel`, `PolicyModel`, and `ScriptedModel` for the tests), `run_demo.py`, `demo_output.txt`, `tests/test_acceptance.py`.

## Optimisation pass

`run_agent(..., optimised=True)` is an opt-in path. The baseline path is unchanged.

- **Compact prompt and schemas** (`prompts.py`): the same rules, tool names, parameters and required fields, in shorter wording.
- **Payload pruning** (`pruning.py`): the model sees only the fields it needs. For example, `payment_method` and `amount_paid` are dropped from `lookup_order`. The full results stay in `AgentResult.tool_calls`.
- **Parallel tool calls**: independent calls the model requests in one turn run concurrently, and their results stay linked to their `tool_use_id`. `run_batch()` resolves several cases concurrently.
- **TTL cache** (`cache.py`): caches `lookup_order` and `check_inventory` only, and only successful results. `process_refund` invalidates that order's entry. Writes are never cached.

Measured by `python -m benchmarks.benchmark` with the offline model. Full tables are in [`benchmarks/results.md`](benchmarks/results.md).

| Metric | Result | How it was measured |
|---|---|---|
| Input tokens | about 39% fewer in total across the 5 scenarios (38–43% per scenario) | **Estimated** as characters ÷ 4, not a tokenizer count |
| Batch of 8 cases | 3.7× faster (4 workers) | Simulated delays of 50 ms per tool and 200 ms per model call |
| One case with 3 independent lookups per turn | 1.3× faster | Same simulated delays; the model calls dominate |
| Single case | no change (1.0×) | The calls depend on each other, so there's nothing to overlap |
| Cache hit rate, each scenario repeated 5 times | 64% overall: 80% exchange, 70% each refund, 0% unknown ID | A successful refund invalidates the order entry (repeats are refused, so only the first does); errors are never cached |
| Decisions | identical to the baseline in all 5 scenarios | Same tools, arguments, outcome and reply |

With no simulated delay, the in-memory tools leave nothing to overlap, and thread overhead makes the optimised path slightly slower. The benchmark reports this too.

## Conversations and user journeys

`resolution_agent/conversation.py` keeps a session's history across turns, so a customer can give the order ID in a later message. Each turn is classified as `awaiting`, `resolved` or `failed` (handed to a human with an `ESC-` reference). The journeys and the app state at each step are in [`docs/user-journeys.md`](docs/user-journeys.md), and the tests are in `tests/test_journeys.py`.

## Receipt retrieval (RAG)

`search_payment_receipt(order_id, query)` is a fifth whitelisted tool. It has a schema in `schemas.py`, an entry in `TOOL_REGISTRY`, and the same validation and error payloads as the other tools. It answers questions such as *"Is my watch still under warranty?"* from the order's receipt PDF.

- `scripts/generate_receipts.py` produces sample receipts for ORD-1001 to ORD-1004 (`resolution_agent/receipts/`). The generator is deterministic, and a test checks the committed files match its output.
- `resolution_agent/retrieval.py` extracts the text with `pypdf`, splits it into sections and indexes them with BM25. Everything runs locally: no embeddings API, no paid service. Results are restricted to the order's own receipt.
- The tool returns up to 3 passages with their source (`ORD-1003.pdf#page=1`) and today's date, so the model can compare warranty dates. The API returns the sources in `data.sources`.

## Refunds are idempotent

An order is refunded at most once. A repeated request, whether in the same session, a new session, a retry or concurrently, gets `ALREADY_REFUNDED` with the original reference, and the agent tells the customer the existing refund stands (`tests/test_refund_idempotency.py`).

## Mock data

| Order | Item | Eligible | Stock | Expected outcome |
|---|---|---|---|---|
| ORD-1001 | Headphones | Yes | 14 | Exchange confirmed |
| ORD-1002 | Kettle | Yes | 0 | Refund |
| ORD-1003 | Smartwatch | No | 22 | Refund (ineligible) |
| ORD-1004 | Speaker (final sale) | No | 9 | Refund (final sale: never exchanged, refunded when damaged) |
| ORD-9999 | n/a | n/a | n/a | "Order not found, please verify" |

## Acceptance criteria

| Criterion | Evidence |
|---|---|
| 1. Autonomous investigation | The agent calls `lookup_order`, then `check_inventory` with the looked-up `item_id`, without being told which tools to use (`test_agent_reads_order_and_inventory_on_its_own`). |
| 2. Correct branching | Stock 0 → `process_refund` (`test_stock_zero_triggers_refund`). Stock > 0 → exchange, no refund (`test_stock_available_triggers_exchange_not_refund`). Ineligible → refund (`test_ineligible_order_triggers_refund`). |
| 3. Complete fulfilment | Every resolution ends with `send_notification` and a polite summary (`test_resolution_ends_with_email_and_summary`). |
| 4. Resilience | An invalid order ID gets an explanation and a request to verify, with no crash (`test_invalid_order_id_is_explained`). |

## Sample trace (stock = 0 → refund)

```
CUSTOMER: The kettle I got in order ORD-1002 has a broken glass jug. Please sort this out.
  [1] tool : lookup_order({"order_id": "ORD-1002"})          -> exchange_eligible: true
  [2] tool : check_inventory({"item_id": "SKU-KETTLE-02"})   -> units_available: 0
  [3] model: Cannot exchange because the replacement is out of stock. Initiating a refund.
  [3] tool : process_refund({"order_id": "ORD-1002", ...})   -> RFD-…, INR 2,499.00
  [4] tool : send_notification({"customer_email": "rahul.mehta@example.com", ...})
  [5] AGENT: Hi Rahul, I'm sorry your Electric Glass Kettle 1.7L arrived damaged. I couldn't arrange an
             exchange because the replacement is out of stock, so I've refunded INR 2,499.00 ...
```

The full output for all four scenarios is in `demo_output.txt`.
