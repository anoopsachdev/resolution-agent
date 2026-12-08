"""Tests for the optimisation pass: TTL cache, pruning, parallel tool calls, decision equality."""

import threading

import pytest

from benchmarks import benchmark
from resolution_agent import database as db
from resolution_agent import dispatcher
from resolution_agent.agent import MAX_ITERATIONS, run_agent, run_batch
from resolution_agent.cache import TTLCache, cached_dispatch
from resolution_agent.models import PolicyModel, ScriptedModel
from resolution_agent.pruning import prune


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset()


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class CountingDispatch:
    def __init__(self):
        self.calls = []

    def __call__(self, name, args):
        self.calls.append(name)
        return dispatcher.dispatch(name, args)


# --- TTL cache ---------------------------------------------------------------

def test_cache_serves_repeat_lookup_without_dispatching():
    cache, spy = TTLCache(), CountingDispatch()
    first = cached_dispatch(cache, spy, "lookup_order", {"order_id": "ORD-1001"})
    second = cached_dispatch(cache, spy, "lookup_order", {"order_id": " ord-1001 "})
    assert first == second and spy.calls == ["lookup_order"]
    assert (cache.hits, cache.misses) == (1, 1)


def test_cache_entry_expires_after_ttl():
    clock = FakeClock()
    cache, spy = TTLCache(ttl_seconds=10, clock=clock), CountingDispatch()
    cached_dispatch(cache, spy, "check_inventory", {"item_id": "SKU-KETTLE-02"})
    clock.t = 9.9
    cached_dispatch(cache, spy, "check_inventory", {"item_id": "SKU-KETTLE-02"})
    clock.t = 10.0
    cached_dispatch(cache, spy, "check_inventory", {"item_id": "SKU-KETTLE-02"})
    assert spy.calls == ["check_inventory", "check_inventory"]


def test_cache_returns_copies_not_shared_state():
    cache = TTLCache()
    first = cached_dispatch(cache, dispatcher.dispatch, "lookup_order", {"order_id": "ORD-1001"})
    first["order"]["exchange_eligible"] = False
    again = cached_dispatch(cache, dispatcher.dispatch, "lookup_order", {"order_id": "ORD-1001"})
    assert again["order"]["exchange_eligible"] is True


def test_errors_are_not_cached():
    cache, spy = TTLCache(), CountingDispatch()
    for _ in range(2):
        assert cached_dispatch(cache, spy, "lookup_order", {"order_id": "ORD-9999"})["status"] == "error"
    assert spy.calls == ["lookup_order", "lookup_order"]


@pytest.mark.parametrize("name, args", [
    ("process_refund", {"order_id": "ORD-1002", "reason": "damaged"}),
    ("send_notification", {"customer_email": "a@example.com", "message": "hi"}),
])
def test_writes_are_never_cached(name, args):
    cache, spy = TTLCache(), CountingDispatch()
    cached_dispatch(cache, spy, name, args)
    cached_dispatch(cache, spy, name, args)
    assert spy.calls == [name, name] and cache.hits == 0
    assert TTLCache.key(name, args) is None


def test_refund_invalidates_the_order_lookup():
    cache, spy = TTLCache(), CountingDispatch()
    before = cached_dispatch(cache, spy, "lookup_order", {"order_id": "ORD-1002"})
    cached_dispatch(cache, spy, "process_refund", {"order_id": "ord-1002", "reason": "damaged"})
    after = cached_dispatch(cache, spy, "lookup_order", {"order_id": "ORD-1002"})
    assert spy.calls == ["lookup_order", "process_refund", "lookup_order"]
    assert before["order"]["order_status"] == "delivered" and after["order"]["order_status"] == "refunded"


def test_invalid_arguments_bypass_cache_and_still_fail_validation():
    cache = TTLCache()
    result = cached_dispatch(cache, dispatcher.dispatch, "lookup_order", {"order_id": "ORD-1001", "x": "y"})
    assert result["error_code"] == "INVALID_ARGUMENTS"
    assert cache.hits == cache.misses == 0


# --- Payload pruning ---------------------------------------------------------

def test_pruning_hides_payment_details_from_the_model():
    full = dispatcher.dispatch("lookup_order", {"order_id": "ORD-1001"})
    seen = prune("lookup_order", full)
    assert "payment_method" in full["order"]
    assert "payment_method" not in seen["order"] and "amount_paid" not in seen["order"]
    assert seen["order"]["exchange_eligible"] is True and seen["order"]["item_id"] == "SKU-HEADPHONES-01"


def test_pruning_never_touches_errors():
    err = dispatcher.dispatch("lookup_order", {"order_id": "ORD-9999"})
    assert prune("lookup_order", err) == err


def test_optimised_history_is_pruned_but_tool_log_is_complete():
    result = run_agent("ORD-1001 arrived damaged", PolicyModel(), optimised=True)
    history = str(result.messages)
    assert "Visa card ending 4417" not in history
    assert result.tool_calls[0][2]["order"]["payment_method"] == "Visa card ending 4417"


# --- Parallel tool calls -----------------------------------------------------

def test_independent_calls_in_one_turn_run_concurrently(monkeypatch):
    barrier = threading.Barrier(3, timeout=2)  # only passes if 3 calls are in flight at once
    real = dispatcher.TOOL_REGISTRY["lookup_order"]

    def waiting_lookup(order_id):
        barrier.wait()
        return real(order_id)

    monkeypatch.setitem(dispatcher.TOOL_REGISTRY, "lookup_order", waiting_lookup)
    model = benchmark.parallel_script()
    result = run_agent("Check three orders", model, optimised=True, max_workers=3)
    assert [r["order"]["order_id"] for _, _, r in result.tool_calls[:3]] == ["ORD-1001", "ORD-1002", "ORD-1003"]
    assert all(r["status"] == "success" for _, _, r in result.tool_calls)


def test_parallel_results_stay_linked_to_their_tool_use_ids():
    result = run_agent("Check three orders", benchmark.parallel_script(), optimised=True)
    uses = [b for b in result.messages[1]["content"] if b["type"] == "tool_use"]
    results = result.messages[2]["content"]
    assert [r["tool_use_id"] for r in results] == [u["id"] for u in uses]
    assert all(u["input"]["order_id"] in r["content"] for u, r in zip(uses, results))


def test_batch_matches_sequential_decisions():
    msgs = list(benchmark.SCENARIOS.values())
    base = [benchmark.fingerprint(r) for r in run_batch(msgs, PolicyModel())]
    db.reset()
    opt = [benchmark.fingerprint(r) for r in run_batch(msgs, PolicyModel(), optimised=True, cache=TTLCache())]
    assert base == opt


# --- Decision equality and guardrails on the optimised path ------------------

@pytest.mark.parametrize("message", list(benchmark.SCENARIOS.values()))
@pytest.mark.parametrize("cache", [None, "fresh"])
def test_optimised_decisions_identical_to_baseline(message, cache):
    base = benchmark.fingerprint(run_agent(message, PolicyModel()))
    db.reset()
    opt = benchmark.fingerprint(run_agent(message, PolicyModel(), optimised=True,
                                          cache=TTLCache() if cache else None))
    assert base == opt


def test_optimised_path_keeps_whitelist_and_iteration_ceiling():
    rogue = ScriptedModel([[{"type": "tool_use", "name": "delete_all_orders", "input": {}}]])
    result = run_agent("ORD-1001", rogue, optimised=True, cache=TTLCache())
    assert result.tool_calls[0][2]["error_code"] == "UNAUTHORIZED_TOOL"
    assert result.escalated and rogue.calls == MAX_ITERATIONS


def test_benchmark_runs_and_reports_equality(tmp_path):
    out = tmp_path / "results.md"
    code = benchmark.main(["--tool-delay-ms", "0", "--model-delay-ms", "0", "--repeats", "1",
                           "--batch-size", "4", "--cache-repeats", "2", "--out", str(out)])
    assert code == 0 and "All identical: yes" in out.read_text()
