"""An order is refunded at most once, however the request is repeated."""

import threading

import pytest

from resolution_agent import database as db
from resolution_agent import dispatcher
from resolution_agent.agent import run_agent, run_batch
from resolution_agent.cache import TTLCache
from resolution_agent.conversation import Conversation, escalation_ticket
from resolution_agent.models import PolicyModel


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset()


def refund(order_id="ORD-1002"):
    return dispatcher.dispatch("process_refund", {"order_id": order_id, "reason": "Damaged item"})


def test_second_refund_is_refused_with_the_original_reference():
    first = refund()
    second = refund(" ord-1002 ")
    assert first["status"] == "success"
    assert second["status"] == "error" and second["error_code"] == "ALREADY_REFUNDED"
    assert second["existing_refund"] == {"refund_reference": first["refund_reference"], "amount_refunded": 2499.0,
                                         "currency": "INR", "refunded_to": "UPI"}
    assert first["refund_reference"] in second["message"]
    assert len(db.REFUNDS) == 1


def test_other_orders_can_still_be_refunded():
    refund("ORD-1002")
    assert refund("ORD-1003")["status"] == "success"
    assert len(db.REFUNDS) == 2


def test_concurrent_refunds_of_one_order_move_money_once():
    results, barrier = [], threading.Barrier(16)

    def go():
        barrier.wait()
        results.append(refund())
    threads = [threading.Thread(target=go) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r["status"] == "success" for r in results) == 1
    assert len(db.REFUNDS) == 1


@pytest.mark.parametrize("optimised", [False, True])
def test_repeat_request_in_the_same_session(optimised):
    convo = Conversation(PolicyModel(), "dup", optimised=optimised, cache=TTLCache() if optimised else None)
    first = convo.send("The kettle from ORD-1002 arrived broken")
    second = convo.send("The kettle from ORD-1002 arrived broken")
    assert first.status == second.status == "resolved"
    assert second.resolution == "refund" and second.refund_reference == first.refund_reference
    assert "already been refunded" in second.reply and "haven't refunded it a second time" in second.reply
    assert [t["name"] for t in second.tools_used] == ["lookup_order", "check_inventory", "process_refund"]
    assert second.tools_used[-1]["status"] == "error"
    assert len(db.REFUNDS) == 1 and len(db.OUTBOX) == 1  # no second refund, no second email


def test_repeat_request_from_a_new_session_is_also_blocked():
    Conversation(PolicyModel()).send("ORD-1003 strap torn")
    again = Conversation(PolicyModel()).send("ORD-1003 strap torn, please refund")
    assert again.resolution == "refund" and "already been refunded" in again.reply
    assert len(db.REFUNDS) == 1


def test_thanks_after_a_blocked_duplicate():
    convo = Conversation(PolicyModel())
    convo.send("ORD-1002 broken")
    convo.send("ORD-1002 broken")
    turn = convo.send("ok thanks")
    assert turn.status == "resolved" and turn.tools_used == [] and "already resolved" in turn.reply


def test_duplicate_cases_in_a_concurrent_batch_refund_once():
    results = run_batch(["ORD-1004 speaker dead"] * 6, PolicyModel(), optimised=True, cache=TTLCache(), max_workers=6)
    assert len(db.REFUNDS) == 1
    assert sum("already been refunded" in r.final_answer for r in results) == 5


def test_a_failed_refund_is_handed_to_a_human(monkeypatch):
    monkeypatch.setitem(dispatcher.TOOL_REGISTRY, "process_refund", lambda order_id, reason: {
        "status": "error", "error_code": "PAYMENT_PROVIDER_DOWN", "message": "try later"})
    turn = Conversation(PolicyModel(), "pp").send("ORD-1002 broken")
    assert turn.status == "failed" and turn.resolution == "none"
    assert turn.escalation_ticket == escalation_ticket("pp") and turn.escalation_ticket in turn.reply


def test_first_refund_unchanged():
    # Same tools, same reply as before the fix.
    r = run_agent("The kettle from ORD-1002 arrived broken", PolicyModel())
    assert [n for n, _, _ in r.tool_calls] == ["lookup_order", "check_inventory", "process_refund", "send_notification"]
    assert "so I've refunded INR 2,499.00 to your UPI" in r.final_answer
