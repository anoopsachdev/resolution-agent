"""A customer conversation: session memory across turns, and the outcome of each turn.

The agent loop (agent.run_agent) is unchanged; this layer keeps the message history
between turns, classifies each turn as resolved / awaiting / failed, and extracts the
structured data the API returns. It is what the ai-service wraps.
"""

import hashlib
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field

from .agent import MAX_ITERATIONS, run_agent
from .cache import TTLCache

STATUS_MESSAGES = {
    "lookup_order": "Looking up your order…",
    "check_inventory": "Checking stock…",
    "process_refund": "Processing refund…",
    "send_notification": "Sending your confirmation…",
    "search_payment_receipt": "Searching your receipt…",
}

# Errors that mean the request itself went wrong (not the customer's data): hand to a human.
GUARDRAIL_ERRORS = {"UNAUTHORIZED_TOOL", "MALFORMED_ARGUMENTS", "INVALID_ARGUMENTS", "TOOL_EXECUTION_FAILED"}

HUMAN_RE = re.compile(r"\b(human|real person|agent|representative|someone)\b", re.IGNORECASE)
ORDER_RE = re.compile(r"\bORD-\d+\b", re.IGNORECASE)

HUMAN_HANDOFF = ("I've passed your case to a human support specialist. They'll contact you shortly. "
                 "Reference: {ticket}.")


def escalation_ticket(session_id: str) -> str:
    """Stable per session, so the customer, UI and logs all see the same reference."""
    return f"ESC-{int(hashlib.sha256(session_id.encode()).hexdigest(), 16) % 100000:05d}"


@dataclass
class TurnResult:
    session_id: str
    status: str                      # resolved | awaiting | failed
    reply: str
    tools_used: list = field(default_factory=list)   # [{"name": ..., "status": ...}]
    order_id: str | None = None
    resolution: str = "none"         # exchange | refund | none
    refund_reference: str | None = None
    escalation_ticket: str | None = None
    sources: list = field(default_factory=list)       # receipt passages used, e.g. "ORD-1003.pdf#page=1"
    suggested_actions: list = field(default_factory=list)  # [{"label": ..., "value": ...}]
    iterations: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


class Conversation:
    def __init__(self, model, session_id: str | None = None, *, optimised: bool = True,
                 cache: TTLCache | None = None, messages: list | None = None, case: dict | None = None,
                 max_iterations: int = MAX_ITERATIONS):
        self.model = model
        self.session_id = session_id or str(uuid.uuid4())
        self.optimised = optimised
        self.cache = cache
        self.messages = list(messages or [])
        self.case = dict(case or {})  # last known order_id / resolution / refund_reference
        self.max_iterations = max_iterations
        self._lock = threading.Lock()

    # --- persistence (the gateway/ai-service session store saves this) ---
    def state(self) -> dict:
        return {"session_id": self.session_id, "messages": self.messages, "case": self.case}

    @classmethod
    def from_state(cls, model, state: dict, **kw) -> "Conversation":
        return cls(model, state["session_id"], messages=state.get("messages"), case=state.get("case"), **kw)

    # --- one customer turn ---
    def send(self, text: str, on_event=None) -> TurnResult:
        with self._lock:
            return self._send(text, on_event)

    def _send(self, text, on_event):
        ticket = escalation_ticket(self.session_id)

        if HUMAN_RE.search(text) and not ORDER_RE.search(text):
            reply = HUMAN_HANDOFF.format(ticket=ticket)
            self.messages += [{"role": "user", "content": text},
                              {"role": "assistant", "content": [{"type": "text", "text": reply}]}]
            return self._finish("failed", reply, [], ticket=ticket)

        def on_tool(event, name, args, result):
            if on_event is None:
                return
            if event == "start":
                on_event({"type": "status", "tool": name,
                          "message": STATUS_MESSAGES.get(name, "Working on it…")})
            else:
                on_event({"type": "tool_result", "tool": name, "status": result.get("status", "error")})

        result = run_agent(text, self.model, self.max_iterations, optimised=self.optimised, cache=self.cache,
                           history=self.messages, ticket=ticket, on_tool=on_tool)
        self.messages = result.messages
        calls = result.tool_calls
        tools_used = [{"name": n, "status": r.get("status", "error")} for n, _, r in calls]

        for n, _, r in calls:
            if n == "lookup_order" and r.get("status") == "success":
                self.case = {"order_id": r["order"]["order_id"]}
            elif n == "process_refund" and r.get("status") == "success":
                self.case.update(resolution="refund", refund_reference=r["refund_reference"])
            elif n == "process_refund" and r.get("error_code") == "ALREADY_REFUNDED":
                # The earlier refund stands; report it rather than issuing a new one.
                self.case.update(resolution="refund", refund_reference=r["existing_refund"]["refund_reference"])
            elif n == "send_notification" and r.get("status") == "success":
                self.case.setdefault("resolution", "exchange")
            elif n == "search_payment_receipt" and r.get("status") == "success":
                self.case = {"order_id": r["order_id"], "answered": True,
                             "sources": sorted({p["source"] for p in r["passages"]})}
        if not self.case.get("order_id"):
            m = ORDER_RE.search(text)
            if m:
                self.case = {"order_id": m.group(0).upper()}

        if result.escalated:
            return self._finish("failed", result.final_answer, tools_used, result.iterations, ticket=ticket)
        refund_failed = any(n == "process_refund" and r.get("status") == "error"
                            and r.get("error_code") != "ALREADY_REFUNDED" for n, _, r in calls)
        if refund_failed or (calls and calls[-1][2].get("error_code") in GUARDRAIL_ERRORS
                             and "resolution" not in self.case):
            return self._finish("failed", result.final_answer, tools_used, result.iterations, ticket=ticket)
        if self.case.get("resolution") or self.case.get("answered"):
            return self._finish("resolved", result.final_answer, tools_used, result.iterations)
        return self._finish("awaiting", result.final_answer, tools_used, result.iterations)

    def _finish(self, status, reply, tools_used, iterations=0, ticket=None) -> TurnResult:
        if status == "resolved":
            actions = [{"label": "That's all, thanks", "value": "That's all, thanks"},
                       {"label": "Talk to a human", "value": "I'd like to talk to a human"}]
        elif status == "awaiting":
            actions = [{"label": "Talk to a human", "value": "I'd like to talk to a human"}]
        else:
            actions = []
        if ticket and ticket not in reply:
            reply = f"{reply} Your reference is {ticket}."
        return TurnResult(
            session_id=self.session_id, status=status, reply=reply, tools_used=tools_used,
            order_id=self.case.get("order_id"), resolution=self.case.get("resolution", "none"),
            refund_reference=self.case.get("refund_reference"), escalation_ticket=ticket,
            sources=list(self.case.get("sources", [])),
            suggested_actions=actions, iterations=iterations)
