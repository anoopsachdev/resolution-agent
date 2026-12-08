"""Contract tests for the ai-service: JSON turns, SSE streaming, session memory, errors."""

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, build_model
from app.contract import ChatResponse, ErrorEnvelope
from app.main import create_app, error_payload
from app.contract import ErrorCode
from app.sessions import InMemorySessionStore
from conftest import parse_sse
from resolution_agent import database as db
from resolution_agent.models import PolicyModel, ScriptedModel


def chat(client, message, session_id=None):
    body = {"message": message} | ({"session_id": session_id} if session_id else {})
    r = client.post("/v1/chat", json=body)
    return r, r.json()


# --- the five journeys over HTTP -------------------------------------------

@pytest.mark.parametrize("message, status, resolution, tools", [
    ("Hi, my item arrived broken", "awaiting", "none", []),
    ("My order ORD-9999 arrived damaged", "awaiting", "none", ["lookup_order"]),
    ("Headphones from ORD-1001 are cracked", "resolved", "exchange",
     ["lookup_order", "check_inventory", "send_notification"]),
    ("Kettle from ORD-1002 is broken", "resolved", "refund",
     ["lookup_order", "check_inventory", "process_refund", "send_notification"]),
    ("Speaker from ORD-1004 is dead", "resolved", "refund",
     ["lookup_order", "check_inventory", "process_refund", "send_notification"]),
])
def test_journeys_return_the_contract(client, message, status, resolution, tools):
    r, body = chat(client, message)
    assert r.status_code == 200
    ChatResponse.model_validate(body)
    assert body["status"] == status and body["data"]["resolution"] == resolution
    assert [t["name"] for t in body["toolsUsed"]] == tools
    assert set(body) == {"session_id", "status", "reply", "toolsUsed", "data", "suggestedActions"}
    if resolution == "refund":
        assert body["data"]["refund_reference"].startswith("RFD-")


def test_suggested_actions_are_label_value_pairs(client):
    _, body = chat(client, "ORD-1001 is cracked")
    assert body["suggestedActions"] and all(set(a) == {"label", "value"} for a in body["suggestedActions"])


# --- session memory ----------------------------------------------------------

def test_server_keeps_session_memory_across_turns(client):
    _, first = chat(client, "My kettle arrived with a cracked jug")
    _, second = chat(client, "It's ORD-1002", first["session_id"])
    assert first["status"] == "awaiting" and second["status"] == "resolved"
    assert first["session_id"] == second["session_id"]
    view = client.get(f"/v1/sessions/{first['session_id']}").json()
    assert [t["role"] for t in view["turns"]] == ["customer", "agent", "customer", "agent"]
    assert view["data"]["resolution"] == "refund"


def test_new_session_when_id_omitted(client):
    _, a = chat(client, "hello")
    _, b = chat(client, "hello")
    assert a["session_id"] != b["session_id"]


def test_expired_session_returns_not_found():
    clock = [0.0]
    store = InMemorySessionStore(ttl_seconds=1800, clock=lambda: clock[0])
    client = TestClient(create_app(Settings(), store=store))
    _, first = chat(client, "my item is broken")
    clock[0] = 1801
    r, body = chat(client, "ORD-1001", first["session_id"])
    assert r.status_code == 404 and body["error"]["code"] == "SESSION_NOT_FOUND"
    assert body["error"]["retryable"] is False


def test_unknown_session_view_is_404(client):
    r = client.get(f"/v1/sessions/{uuid.uuid4()}")
    assert r.status_code == 404 and r.json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_escalation_ticket_in_data(client):
    _, body = chat(client, "Let me talk to a human please")
    assert body["status"] == "failed" and body["data"]["escalation_ticket"].startswith("ESC-")
    assert body["data"]["escalation_ticket"] in body["reply"]


# --- streaming ---------------------------------------------------------------

def test_stream_sends_session_then_status_then_final(client):
    with client.stream("POST", "/v1/chat/stream", json={"message": "ORD-1002 arrived broken"}) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(r.read().decode())
    names = [n for n, _ in events]
    assert names[0] == "session" and names[-1] == "final"
    statuses = [d["message"] for n, d in events if n == "status"]
    assert statuses == ["Looking up your order…", "Checking stock…", "Processing refund…",
                        "Sending your confirmation…"]
    final = ChatResponse.model_validate(events[-1][1])
    assert str(final.session_id) == events[0][1]["session_id"] and final.status == "resolved"


def test_stream_continues_an_existing_session(client):
    _, first = chat(client, "my headphones are cracked")
    with client.stream("POST", "/v1/chat/stream",
                       json={"session_id": first["session_id"], "message": "ORD-1001"}) as r:
        events = parse_sse(r.read().decode())
    assert events[-1][1]["data"]["resolution"] == "exchange"


def test_stream_unknown_session_is_json_404_not_a_stream(client):
    r = client.post("/v1/chat/stream", json={"session_id": str(uuid.uuid4()), "message": "hi"})
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")


def test_stream_reports_errors_as_error_event():
    class Boom:
        def generate(self, *a):
            raise RuntimeError("model crashed")
    client = TestClient(create_app(Settings(), model=Boom()))
    with client.stream("POST", "/v1/chat/stream", json={"message": "ORD-1001"}) as r:
        events = parse_sse(r.read().decode())
    assert events[-1][0] == "error"
    assert events[-1][1]["code"] == "INTERNAL_ERROR" and events[-1][1]["retryable"] is True


# --- errors ------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    {},
    {"message": ""},
    {"message": "   "},
    {"message": "x" * 2001},
    {"message": "hi", "session_id": "not-a-uuid"},
    {"message": "hi", "extra": 1},
    {"message": 42},
])
def test_invalid_requests_get_validation_envelope(client, body):
    r = client.post("/v1/chat", json=body)
    assert r.status_code == 400
    env = ErrorEnvelope.model_validate(r.json())
    assert env.error.code == ErrorCode.VALIDATION_ERROR and env.error.retryable is False


def test_request_id_is_echoed_and_put_in_errors(client):
    r = client.post("/v1/chat", json={}, headers={"x-request-id": "req-123"})
    assert r.headers["x-request-id"] == "req-123" and r.json()["error"]["request_id"] == "req-123"


def test_unknown_route_uses_envelope(client):
    r = client.get("/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


def test_model_errors_map_to_model_unavailable():
    class APIConnectionError(Exception):
        pass
    APIConnectionError.__module__ = "anthropic._exceptions"

    class Down:
        def generate(self, *a):
            raise APIConnectionError("down")
    client = TestClient(create_app(Settings(), model=Down()))
    r, body = chat(client, "ORD-1001")
    assert r.status_code == 503 and body["error"] == {
        "code": "MODEL_UNAVAILABLE", "message": "The language model is unavailable right now.",
        "retryable": True, "request_id": r.headers["x-request-id"]}


def test_slow_turn_times_out():
    class Slow:
        def generate(self, *a):
            import time
            time.sleep(0.5)
            return [{"type": "text", "text": "late"}]
    client = TestClient(create_app(Settings(turn_timeout_seconds=0.05), model=Slow()))
    r, body = chat(client, "hello")
    assert r.status_code == 504 and body["error"]["code"] == "UPSTREAM_TIMEOUT" and body["error"]["retryable"]


def test_concurrent_turn_on_same_session_is_busy(settings):
    app = create_app(settings)
    service = app.state.service
    _, first = chat(TestClient(app), "hello")

    async def scenario():
        from app.contract import ChatRequest
        req = ChatRequest(session_id=first["session_id"], message="ORD-1001")
        lock = service._locks.setdefault(first["session_id"], asyncio.Lock())
        async with lock:
            with pytest.raises(Exception) as exc:
                await service.run_turn(req)
        return exc.value
    err = asyncio.run(scenario())
    assert err.code == ErrorCode.SESSION_BUSY


def test_error_codes_have_retry_semantics():
    for code in ErrorCode:
        status, body = error_payload(code, "m", None)
        assert 400 <= status < 600 and isinstance(body["error"]["retryable"], bool)


# --- health & config ---------------------------------------------------------

def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["model_backend"] == "policy" and body["session_store_ok"]


def test_policy_model_is_the_default(monkeypatch):
    for var in ("MODEL_BACKEND", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    assert isinstance(build_model(Settings.from_env()), PolicyModel)


def test_claude_requires_a_key(monkeypatch):
    monkeypatch.setenv("MODEL_BACKEND", "claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        build_model(Settings.from_env())


def test_unknown_backend_rejected():
    with pytest.raises(RuntimeError, match="Unknown MODEL_BACKEND"):
        build_model(Settings(model_backend="gpt"))


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("AGENT_OPTIMISED", "false")
    monkeypatch.setenv("SESSION_TTL_SECONDS", "60")
    monkeypatch.setenv("REDIS_URL", "redis://x:6379/0")
    s = Settings.from_env()
    assert (s.optimised, s.session_ttl_seconds, s.redis_url) == (False, 60, "redis://x:6379/0")


def test_baseline_agent_path_also_serves_the_contract():
    client = TestClient(create_app(Settings(optimised=False)))
    _, body = chat(client, "ORD-1003 is broken")
    assert body["data"]["resolution"] == "refund"


def test_guardrail_failure_over_http():
    rogue = ScriptedModel([[{"type": "tool_use", "name": "drop_tables", "input": {}}],
                           [{"type": "text", "text": "Passing this to a human agent."}]])
    client = TestClient(create_app(Settings(), model=rogue))
    _, body = chat(client, "ORD-1001")
    assert body["status"] == "failed" and body["toolsUsed"] == [{"name": "drop_tables", "status": "error"}]


def test_first_stream_of_a_fresh_app_delivers_every_status():
    # Regression: the first request after start-up used to lose its status events
    # (fire-and-forget hand-off from the worker thread). Delivery is now blocking.
    for _ in range(5):
        db.reset()
        client = TestClient(create_app(Settings()))
        with client.stream("POST", "/v1/chat/stream", json={"message": "ORD-1002 arrived broken"}) as r:
            names = [n for n, _ in parse_sse(r.read().decode())]
        assert names.count("status") == 4 and names[-1] == "final"


def test_warranty_question_returns_sources(client, monkeypatch):
    import datetime
    from resolution_agent import retrieval
    monkeypatch.setattr(retrieval, "today", lambda: datetime.date(2026, 12, 8))
    with client.stream("POST", "/v1/chat/stream", json={"message": "Is my watch ORD-1003 still under warranty?"}) as r:
        events = parse_sse(r.read().decode())
    assert [d["message"] for n, d in events if n == "status"] == ["Searching your receipt…"]
    final = events[-1][1]
    assert final["status"] == "resolved" and final["data"]["sources"] == ["ORD-1003.pdf#page=1"]
    assert final["data"]["resolution"] == "none" and "2027" in final["reply"]


def test_duplicate_refund_over_http_returns_the_original_reference(client):
    _, first = chat(client, "ORD-1002 kettle broken")
    _, second = chat(client, "ORD-1002 kettle broken", first["session_id"])
    assert second["status"] == "resolved"
    assert second["data"]["refund_reference"] == first["data"]["refund_reference"]
    assert second["toolsUsed"][-1] == {"name": "process_refund", "status": "error"}
    assert len(db.REFUNDS) == 1
