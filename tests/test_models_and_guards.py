"""ClaudeModel adapter (with a fake SDK, no network), tool-crash guard, and verbose tracing."""

import sys
import types

import pytest

from resolution_agent import database as db
from resolution_agent import dispatcher
from resolution_agent.agent import run_agent
from resolution_agent.cache import TTLCache
from resolution_agent.models import PolicyModel


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset()


class _Block:
    def __init__(self, **kw):
        self.kw = kw

    def model_dump(self, exclude_none=True):
        return {k: v for k, v in self.kw.items() if v is not None or not exclude_none}


def test_claude_model_calls_messages_api_and_returns_blocks(monkeypatch):
    calls = []

    class FakeClient:
        def __init__(self, api_key=None):
            self.api_key = api_key
            self.messages = types.SimpleNamespace(create=self.create)

        def create(self, **kw):
            calls.append(kw)
            return types.SimpleNamespace(content=[_Block(type="text", text="hi", citations=None)])

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeClient))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    from resolution_agent.models import ClaudeModel

    model = ClaudeModel(model="claude-sonnet-5-5", max_tokens=64)
    assert model.client.api_key == "test-key-not-real"
    blocks = model.generate("sys", [{"role": "user", "content": "x"}], [{"name": "t"}])
    assert blocks == [{"type": "text", "text": "hi"}]
    assert calls[0] == {"model": "claude-sonnet-5-5", "max_tokens": 64, "system": "sys",
                        "tools": [{"name": "t"}], "messages": [{"role": "user", "content": "x"}]}


def test_a_crashing_tool_returns_tool_execution_failed(monkeypatch):
    def boom(order_id):
        raise ValueError("database offline")
    monkeypatch.setitem(dispatcher.TOOL_REGISTRY, "lookup_order", boom)
    result = dispatcher.dispatch("lookup_order", {"order_id": "ORD-1001"})
    assert result == {"status": "error", "error_code": "TOOL_EXECUTION_FAILED",
                      "message": "ValueError: database offline"}


def test_unknown_item_in_inventory_is_an_error_payload():
    assert dispatcher.dispatch("check_inventory", {"item_id": "SKU-NOPE"})["error_code"] == "ITEM_NOT_FOUND"
    assert dispatcher.dispatch("process_refund", {"order_id": "ORD-9999", "reason": "x"})["error_code"] == "ORDER_NOT_FOUND"
    assert dispatcher.dispatch("send_notification", {"customer_email": "nobody", "message": "x"})["error_code"] == "INVALID_EMAIL"


def test_dispatch_rejects_non_object_arguments():
    assert dispatcher.dispatch("lookup_order", "[1, 2]")["error_code"] == "MALFORMED_ARGUMENTS"


@pytest.mark.parametrize("optimised", [False, True])
def test_verbose_trace_prints_thoughts_and_tools(capsys, optimised):
    run_agent("ORD-1002 arrived broken", PolicyModel(), verbose=True, optimised=optimised)
    out = capsys.readouterr().out
    assert "tool  : process_refund" in out and "model: Cannot exchange" in out


def test_cache_clear_and_hit_rate():
    cache = TTLCache()
    assert cache.hit_rate == 0.0
    run_agent("ORD-1001 damaged", PolicyModel(), optimised=True, cache=cache)
    run_agent("ORD-1001 damaged", PolicyModel(), optimised=True, cache=cache)
    assert cache.hit_rate == 0.5
    cache.clear()
    assert (cache.hits, cache.misses) == (0, 0)
