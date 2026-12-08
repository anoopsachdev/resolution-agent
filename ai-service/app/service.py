"""Turns an HTTP request into a conversation turn and back into the JSON contract."""

import asyncio
import logging
import uuid

from resolution_agent.cache import TTLCache
from resolution_agent.conversation import Conversation, TurnResult

from .contract import (
    ChatRequest, ChatResponse, ErrorCode, ResolutionData, SessionView, SuggestedAction, ToolUsed, Turn,
)


log = logging.getLogger("ai_service.turns")


class ServiceError(Exception):
    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _is_model_error(exc: Exception) -> bool:
    mod = type(exc).__module__ or ""
    return mod.startswith("anthropic") or mod.startswith("httpx")


def to_response(turn: TurnResult) -> ChatResponse:
    return ChatResponse(
        session_id=turn.session_id,
        status=turn.status,
        reply=turn.reply,
        toolsUsed=[ToolUsed(**t) for t in turn.tools_used],
        data=ResolutionData(order_id=turn.order_id, resolution=turn.resolution,
                            refund_reference=turn.refund_reference, escalation_ticket=turn.escalation_ticket,
                            sources=turn.sources),
        suggestedActions=[SuggestedAction(**a) for a in turn.suggested_actions],
    )


class AgentService:
    def __init__(self, model, store, settings, metrics=None):
        self.model = model
        self.store = store
        self.settings = settings
        self.metrics = metrics
        self.cache = TTLCache(settings.cache_ttl_seconds) if settings.optimised else None
        self._locks: dict[str, asyncio.Lock] = {}

    def prepare(self, req: ChatRequest) -> Conversation:
        """Load (or start) the conversation. Raises SESSION_NOT_FOUND for an unknown/expired id."""
        kw = dict(optimised=self.settings.optimised, cache=self.cache)
        if req.session_id is None:
            return Conversation(self.model, str(uuid.uuid4()), **kw)
        state = self.store.get(str(req.session_id))
        if state is None:
            raise ServiceError(ErrorCode.SESSION_NOT_FOUND,
                               "This conversation has expired or does not exist. Start a new one.")
        return Conversation.from_state(self.model, state, **kw)

    async def run_turn(self, req: ChatRequest, on_event=None, conv: Conversation | None = None) -> ChatResponse:
        conv = conv or self.prepare(req)
        lock = self._locks.setdefault(conv.session_id, asyncio.Lock())
        if lock.locked():
            raise ServiceError(ErrorCode.SESSION_BUSY, "A reply is still being prepared for this conversation.")
        async with lock:
            try:
                turn = await asyncio.wait_for(asyncio.to_thread(conv.send, req.message, on_event),
                                              timeout=self.settings.turn_timeout_seconds)
            except asyncio.TimeoutError:
                raise ServiceError(ErrorCode.UPSTREAM_TIMEOUT, "The agent took too long to respond.") from None
            except ServiceError:
                raise
            except Exception as exc:
                if _is_model_error(exc):
                    raise ServiceError(ErrorCode.MODEL_UNAVAILABLE,
                                       "The language model is unavailable right now.") from exc
                raise ServiceError(ErrorCode.INTERNAL_ERROR, "Something went wrong while handling your message.") from exc
            self.store.save(conv.session_id, conv.state())
        if self.metrics:
            self.metrics.record_turn(turn)
        log.info("turn", extra={"session_id": turn.session_id, "status": turn.status,
                                "resolution": turn.resolution, "iterations": turn.iterations,
                                "tools": [f"{t['name']}:{t['status']}" for t in turn.tools_used],
                                "escalation_ticket": turn.escalation_ticket})
        return to_response(turn)

    def session_view(self, session_id: str) -> SessionView:
        state = self.store.get(session_id)
        if state is None:
            raise ServiceError(ErrorCode.SESSION_NOT_FOUND, "This conversation has expired or does not exist.")
        turns = []
        for m in state["messages"]:
            if m["role"] == "user" and isinstance(m["content"], str):
                turns.append(Turn(role="customer", text=m["content"]))
            elif m["role"] == "assistant" and not any(b["type"] == "tool_use" for b in m["content"]):
                text = " ".join(b["text"] for b in m["content"] if b["type"] == "text").strip()
                if text:
                    turns.append(Turn(role="agent", text=text))
        case = state.get("case", {})
        return SessionView(session_id=session_id, turns=turns,
                           data=ResolutionData(order_id=case.get("order_id"),
                                               resolution=case.get("resolution", "none"),
                                               refund_reference=case.get("refund_reference")))
