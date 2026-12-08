"""Redis session store with in-memory fallback, structured logs, and metrics."""

import json
import logging
import os

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.observability import JsonFormatter, Metrics, configure_logging, request_id_var
from app.sessions import FallbackSessionStore, InMemorySessionStore, RedisSessionStore, build_store


@pytest.fixture
def redis_client():
    return fakeredis.FakeRedis()


def chat(client, message, sid=None, rid=None):
    headers = {"x-request-id": rid} if rid else {}
    body = {"message": message} | ({"session_id": sid} if sid else {})
    return client.post("/v1/chat", json=body, headers=headers).json()


# --- Redis store -----------------------------------------------------------------

def test_redis_store_round_trip_with_ttl(redis_client):
    store = RedisSessionStore(redis_client, ttl_seconds=1800)
    store.save("s1", {"session_id": "s1", "messages": [{"role": "user", "content": "hi"}], "case": {}})
    assert store.get("s1")["messages"][0]["content"] == "hi"
    assert 1790 < redis_client.ttl("session:s1") <= 1800
    redis_client.expire("session:s1", 5)
    store.get("s1")  # reading slides the expiry back to the full TTL
    assert redis_client.ttl("session:s1") > 1790
    store.delete("s1")
    assert store.get("s1") is None and store.ping()


def test_sessions_survive_a_restart_and_are_shared_between_replicas(redis_client):
    """Two app instances (a restart, or two replicas) sharing Redis see the same conversation."""
    first_app = TestClient(create_app(Settings(), store=build_store(None, 1800, client=redis_client)))
    second_app = TestClient(create_app(Settings(), store=build_store(None, 1800, client=redis_client)))
    turn1 = chat(first_app, "my kettle arrived broken")
    turn2 = chat(second_app, "ORD-1002", turn1["session_id"])
    assert turn1["status"] == "awaiting" and turn2["status"] == "resolved"


def test_falls_back_to_memory_when_redis_fails_mid_flight(redis_client, caplog):
    store = build_store(None, 1800, client=redis_client)
    assert isinstance(store, FallbackSessionStore) and store.kind == "redis"

    def down(*a, **k):
        raise ConnectionError("redis down")
    for op in ("get", "setex", "expire", "delete", "ping"):
        setattr(redis_client, op, down)
    with caplog.at_level(logging.WARNING):
        store.save("s2", {"session_id": "s2", "messages": [], "case": {}})
        assert store.get("s2") == {"session_id": "s2", "messages": [], "case": {}}
    assert store.degraded and "degraded" in store.kind
    assert "redis_unavailable_falling_back_to_memory" in caplog.text
    assert store.ping() is True  # still serving, on memory
    store.delete("s2")
    assert store.get("s2") is None


def test_recovers_when_redis_comes_back(redis_client):
    store = build_store(None, 1800, client=redis_client)
    real_setex = redis_client.setex
    redis_client.setex = lambda *a: (_ for _ in ()).throw(ConnectionError("blip"))
    store.save("s3", {"x": 1})
    assert store.degraded
    redis_client.setex = real_setex
    store.save("s3", {"x": 2})
    assert not store.degraded and store.get("s3") == {"x": 2}


def test_no_redis_url_means_memory():
    assert isinstance(build_store(None, 60), InMemorySessionStore)


def test_unreachable_redis_means_memory(caplog):
    with caplog.at_level(logging.WARNING):
        store = build_store("redis://127.0.0.1:1/0", 60)
    assert isinstance(store, InMemorySessionStore)
    assert any("Redis unreachable" in getattr(r, "reason", "") for r in caplog.records)


@pytest.mark.skipif(not os.environ.get("TEST_REDIS_URL"), reason="set TEST_REDIS_URL to test a real Redis")
def test_real_redis():
    store = build_store(os.environ["TEST_REDIS_URL"], 60)
    assert store.kind == "redis"
    store.save("real", {"ok": True})
    assert store.get("real") == {"ok": True}
    store.delete("real")


def test_health_reports_the_store(redis_client):
    client = TestClient(create_app(Settings(), store=build_store(None, 60, client=redis_client)))
    assert client.get("/health").json()["session_store"] == "redis"


# --- metrics -----------------------------------------------------------------------

def test_metrics_count_latency_turns_tools_escalations_and_errors():
    client = TestClient(create_app(Settings()))
    chat(client, "ORD-1002 arrived broken")
    chat(client, "talk to a human")
    client.post("/v1/chat", json={})
    m = client.get("/metrics").json()
    assert m["turns"] == {"resolved": 1, "failed": 1}
    assert m["resolutions"]["refund"] == 1
    assert m["tool_calls"]["process_refund:success"] == 1 and m["tool_calls_total"] == 4
    assert m["escalations"] == 1
    assert m["errors"] == {"VALIDATION_ERROR": 1}
    assert m["requests"]["POST /v1/chat 200"] == 2 and m["requests"]["POST /v1/chat 400"] == 1
    assert m["latency_ms"]["count"] == 3 and m["latency_ms"]["p95"] >= m["latency_ms"]["p50"] > 0


def test_metrics_snapshot_when_empty():
    snap = Metrics().snapshot()
    assert snap["latency_ms"] == {"count": 0, "avg": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}


def test_stream_errors_are_counted():
    class Boom:
        def generate(self, *a):
            raise RuntimeError("x")
    client = TestClient(create_app(Settings(), model=Boom()))
    with client.stream("POST", "/v1/chat/stream", json={"message": "ORD-1001"}) as r:
        r.read()
    assert client.get("/metrics").json()["errors"] == {"INTERNAL_ERROR": 1}


# --- structured logs -----------------------------------------------------------------

def test_request_and_turn_logs_carry_the_gateway_request_id(caplog):
    client = TestClient(create_app(Settings()))
    with caplog.at_level(logging.INFO):
        chat(client, "ORD-1001 is cracked", rid="req-from-gateway")
    records = {r.getMessage(): r for r in caplog.records if r.name.startswith("ai_service")}
    assert records["request"].request_id == "req-from-gateway"
    assert records["request"].status == 200 and records["request"].session_id
    turn = JsonFormatter().format(records["turn"])
    data = json.loads(turn)
    assert data["service"] == "ai-service" and data["msg"] == "turn"
    assert data["tools"] == ["lookup_order:success", "check_inventory:success", "send_notification:success"]
    assert data["resolution"] == "exchange"


def test_json_formatter_includes_context_request_id_and_exceptions():
    token = request_id_var.set("rid-9")
    try:
        try:
            raise ValueError("bad")
        except ValueError:
            rec = logging.getLogger("t").makeRecord("t", logging.ERROR, __file__, 1, "oops %s", ("x",),
                                                    exc_info=__import__("sys").exc_info(), extra={"k": 1})
        out = json.loads(JsonFormatter().format(rec))
    finally:
        request_id_var.reset(token)
    assert out["request_id"] == "rid-9" and out["msg"] == "oops x" and out["k"] == 1 and "ValueError" in out["exc"]


def test_configure_logging_is_idempotent():
    configure_logging()
    configure_logging()
    root = logging.getLogger()
    assert sum(isinstance(h.formatter, JsonFormatter) for h in root.handlers) == 1
