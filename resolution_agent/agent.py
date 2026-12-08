"""Step 4 - The agentic state loop (ReAct cycle) + Step 5 guardrails."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .cache import TTLCache, cached_dispatch
from .dispatcher import dispatch
from .prompts import COMPACT_SYSTEM_PROMPT, COMPACT_TOOL_SCHEMAS
from .pruning import prune
from .schemas import TOOL_SCHEMAS

log = logging.getLogger("resolution_agent")

MAX_ITERATIONS = 5  # Step 5.1 execution ceiling

SYSTEM_PROMPT = """You are an automated order-resolution specialist for an online store.
When a customer reports a problem with an item, resolve it end to end using your tools:
1. Look up the order with lookup_order.
2. Check replacement stock with check_inventory using the order's item_id.
3. Decide:
   - If the order is exchange_eligible AND units_available > 0: the item is exchangeable.
     Confirm the exchange (do NOT refund).
   - Otherwise (out of stock OR not eligible): call process_refund.
4. Call send_notification once with the customer's email, confirming the exchange or the
   refund (include the refund reference).
5. Finish with a short, polite summary for the customer: what happened, the reference,
   and what to expect next.
Rules: decide only from tool results, never invent order data. If a tool returns an error,
explain it plainly; for an unknown order ID, ask the customer to verify it. If you cannot
resolve the case, say it is being passed to a human agent.
For questions about warranty, manufacturing ID or other receipt details (not a damage claim),
use search_payment_receipt and answer only from the returned passages, citing the source."""

ESCALATION_MESSAGE = (
    "I wasn't able to fully resolve this automatically, so I've passed your case to a human "
    "support specialist. They'll contact you shortly. Reference: {ticket}."
)


@dataclass
class AgentResult:
    final_answer: str
    iterations: int
    escalated: bool = False
    tool_calls: list = field(default_factory=list)  # [(name, input, result), ...]
    messages: list = field(default_factory=list)


def run_agent(user_message: str, model, max_iterations: int = MAX_ITERATIONS, verbose: bool = False,
              *, optimised: bool = False, cache: TTLCache | None = None, max_workers: int = 4,
              history: list | None = None, ticket: str | None = None, on_tool=None) -> AgentResult:
    """Run the ReAct loop.

    optimised=False is the original baseline, unchanged. optimised=True uses the compact
    prompt and schemas, prunes tool results before the model sees them, runs independent
    tool calls from one turn concurrently, and (if a cache is given) serves read-only
    lookups from a TTL cache. Decisions are identical either way (see tests).

    history: earlier messages of the same conversation (multi-turn); None starts fresh.
    ticket:  escalation reference to use if the iteration ceiling is hit.
    on_tool: optional callback(event, name, input, result) with event "start" or "end",
             used to stream progress ("Looking up your order...") to a UI.
    """
    if optimised:
        return _run_optimised(user_message, model, max_iterations, verbose, cache, max_workers,
                              history, ticket, on_tool)

    # 1. State initialisation: ordered history of user input, model turns and tool results.
    messages = list(history or []) + [{"role": "user", "content": user_message}]
    tool_log = []

    for iteration in range(1, max_iterations + 1):
        # 2. Invoke the model with full history + tool schemas.
        blocks = model.generate(SYSTEM_PROMPT, messages, TOOL_SCHEMAS)
        messages.append({"role": "assistant", "content": blocks})

        # 3. Tool-call detection.
        tool_uses = [b for b in blocks if b["type"] == "tool_use"]
        text = " ".join(b["text"] for b in blocks if b["type"] == "text").strip()
        if verbose and text:
            print(f"  [{iteration}] model: {text}")

        if not tool_uses:
            return AgentResult(text, iteration, False, tool_log, messages)

        # 4. Execute each requested tool via the safe dispatcher and feed results back,
        #    linked to the originating tool_use id.
        results = []
        for call in tool_uses:
            if on_tool:
                on_tool("start", call["name"], call.get("input"), None)
            outcome = dispatch(call["name"], call.get("input"))
            if on_tool:
                on_tool("end", call["name"], call.get("input"), outcome)
            tool_log.append((call["name"], call.get("input"), outcome))
            if verbose:
                print(f"  [{iteration}] tool  : {call['name']}({json.dumps(call.get('input'))})")
                print(f"           -> {json.dumps(outcome)}")
            results.append({
                "type": "tool_result",
                "tool_use_id": call["id"],
                "content": json.dumps(outcome),
                "is_error": outcome.get("status") == "error",
            })
        messages.append({"role": "user", "content": results})
        # 5. Loop continues: the model observes the results and picks the next action.

    return _escalate(user_message, max_iterations, tool_log, messages, ticket)


def _escalate(user_message, max_iterations, tool_log, messages, ticket=None) -> AgentResult:
    # Execution ceiling reached: halt safely and flag for a human.
    ticket = ticket or f"ESC-{abs(hash(user_message)) % 100000:05d}"
    log.warning("Max iterations (%d) reached; escalating as %s", max_iterations, ticket)
    return AgentResult(ESCALATION_MESSAGE.format(ticket=ticket), max_iterations, True, tool_log, messages)


def _run_optimised(user_message, model, max_iterations, verbose, cache, max_workers,
                   history=None, ticket=None, on_tool=None) -> AgentResult:
    messages = list(history or []) + [{"role": "user", "content": user_message}]
    tool_log = []

    def run_tool(call):
        if on_tool:
            on_tool("start", call["name"], call.get("input"), None)
        if cache is not None:
            outcome = cached_dispatch(cache, dispatch, call["name"], call.get("input"))
        else:
            outcome = dispatch(call["name"], call.get("input"))
        if on_tool:
            on_tool("end", call["name"], call.get("input"), outcome)
        return outcome

    for iteration in range(1, max_iterations + 1):
        blocks = model.generate(COMPACT_SYSTEM_PROMPT, messages, COMPACT_TOOL_SCHEMAS)
        messages.append({"role": "assistant", "content": blocks})

        tool_uses = [b for b in blocks if b["type"] == "tool_use"]
        text = " ".join(b["text"] for b in blocks if b["type"] == "text").strip()
        if verbose and text:
            print(f"  [{iteration}] model: {text}")
        if not tool_uses:
            return AgentResult(text, iteration, False, tool_log, messages)

        # Independent calls requested in the same turn run concurrently; results keep
        # the model's order so each stays linked to its tool_use id.
        if len(tool_uses) > 1:
            with ThreadPoolExecutor(max_workers=min(max_workers, len(tool_uses))) as pool:
                outcomes = list(pool.map(run_tool, tool_uses))
        else:
            outcomes = [run_tool(tool_uses[0])]

        results = []
        for call, outcome in zip(tool_uses, outcomes):
            tool_log.append((call["name"], call.get("input"), outcome))
            seen = prune(call["name"], outcome)
            if verbose:
                print(f"  [{iteration}] tool  : {call['name']}({json.dumps(call.get('input'))})")
                print(f"           -> {json.dumps(seen)}")
            results.append({
                "type": "tool_result",
                "tool_use_id": call["id"],
                "content": json.dumps(seen, separators=(",", ":")),
                "is_error": outcome.get("status") == "error",
            })
        messages.append({"role": "user", "content": results})

    return _escalate(user_message, max_iterations, tool_log, messages, ticket)


def run_batch(user_messages, model, *, optimised: bool = False, cache: TTLCache | None = None,
              max_workers: int = 4, max_iterations: int = MAX_ITERATIONS) -> list[AgentResult]:
    """Resolve several independent cases. Baseline: one after another. Optimised: concurrently."""
    if not optimised:
        return [run_agent(m, model, max_iterations) for m in user_messages]
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(
            lambda m: run_agent(m, model, max_iterations, optimised=True, cache=cache, max_workers=max_workers),
            user_messages))
