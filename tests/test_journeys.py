"""User journeys (docs/user-journeys.md) and multi-turn session behaviour."""

import pytest

from resolution_agent import database as db
from resolution_agent.agent import run_agent
from resolution_agent.conversation import Conversation, escalation_ticket
from resolution_agent.models import PolicyModel, ScriptedModel


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset()


def tools(turn):
    return [t["name"] for t in turn.tools_used]


@pytest.fixture(params=[False, True], ids=["baseline", "optimised"])
def convo(request):
    return Conversation(PolicyModel(), "test-session", optimised=request.param)


# Journey 1: missing order ID -> awaiting, same session continues
def test_j1_missing_order_id_asks_and_waits(convo):
    turn = convo.send("Hi, my item arrived broken")
    assert turn.status == "awaiting" and turn.tools_used == []
    assert "order ID" in turn.reply and turn.order_id is None


# Journey 2: invalid order ID -> explain, ask to verify
def test_j2_invalid_order_id(convo):
    turn = convo.send("My order ORD-9999 arrived damaged")
    assert turn.status == "awaiting"
    assert turn.tools_used == [{"name": "lookup_order", "status": "error"}]
    assert "couldn't find" in turn.reply and "verify" in turn.reply


# Journey 3: in stock and eligible -> exchange
def test_j3_exchange(convo):
    turn = convo.send("My headphones from ORD-1001 arrived damaged")
    assert (turn.status, turn.resolution, turn.order_id) == ("resolved", "exchange", "ORD-1001")
    assert tools(turn) == ["lookup_order", "check_inventory", "send_notification"]
    assert turn.refund_reference is None and db.REFUNDS == []


# Journey 4: out of stock -> automatic refund
def test_j4_out_of_stock_refund(convo):
    turn = convo.send("The kettle from ORD-1002 arrived broken")
    assert (turn.status, turn.resolution) == ("resolved", "refund")
    assert turn.refund_reference == db.REFUNDS[0]["refund_reference"]


# Journey 5: final sale -> refund (documented policy)
def test_j5_final_sale_is_refunded(convo):
    turn = convo.send("My speaker from ORD-1004 arrived damaged")
    assert (turn.status, turn.resolution) == ("resolved", "refund")
    assert tools(turn) == ["lookup_order", "check_inventory", "process_refund", "send_notification"]
    assert "final-sale" in turn.reply
    assert db.REFUNDS[0]["amount_refunded"] == 1799.00 and "final-sale" in db.REFUNDS[0]["reason"]


def test_ineligible_order_still_refunds_with_its_own_reason(convo):
    turn = convo.send("My smartwatch from ORD-1003 arrived damaged")
    assert turn.resolution == "refund" and "final-sale" not in turn.reply


# Multi-turn: missing ID, then the ID, resolved in the same session
def test_multi_turn_missing_id_then_resolves(convo):
    first = convo.send("Hi, my kettle arrived with a cracked jug")
    second = convo.send("Sorry, it's ORD-1002")
    assert first.status == "awaiting" and second.status == "resolved"
    assert first.session_id == second.session_id == "test-session"
    assert second.resolution == "refund" and second.order_id == "ORD-1002"
    # memory: the history holds both customer messages
    texts = [m["content"] for m in convo.messages if m["role"] == "user" and isinstance(m["content"], str)]
    assert texts == ["Hi, my kettle arrived with a cracked jug", "Sorry, it's ORD-1002"]


def test_multi_turn_wrong_id_then_correct_id(convo):
    assert convo.send("ORD-9999 arrived damaged").status == "awaiting"
    assert convo.send("my mistake, I can't find it").status == "awaiting"
    turn = convo.send("Found it: ORD-1001")
    assert (turn.status, turn.resolution) == ("resolved", "exchange")


def test_follow_up_after_resolution_does_not_refund_again(convo):
    convo.send("ORD-1002 arrived broken")
    turn = convo.send("Thanks!")
    assert turn.status == "resolved" and turn.tools_used == []
    assert "already resolved" in turn.reply and len(db.REFUNDS) == 1


def test_second_order_in_same_session_starts_a_new_case(convo):
    convo.send("ORD-1002 arrived broken")
    turn = convo.send("Also my headphones ORD-1001 are cracked")
    assert (turn.order_id, turn.resolution, turn.refund_reference) == ("ORD-1001", "exchange", None)


def test_session_state_round_trips():
    a = Conversation(PolicyModel(), "persist-me")
    a.send("my item is broken")
    b = Conversation.from_state(PolicyModel(), a.state())
    assert b.send("ORD-1001").status == "resolved"


# Escalation
def test_customer_can_ask_for_a_human():
    turn = Conversation(PolicyModel(), "abc").send("I want to talk to a human")
    assert turn.status == "failed" and turn.escalation_ticket == escalation_ticket("abc")
    assert turn.escalation_ticket in turn.reply


def test_iteration_ceiling_escalates_with_session_ticket():
    looping = ScriptedModel([[{"type": "tool_use", "name": "lookup_order", "input": {"order_id": "ORD-1001"}}]])
    turn = Conversation(looping, "loop").send("ORD-1001 is damaged")
    assert turn.status == "failed" and turn.escalation_ticket == escalation_ticket("loop")
    assert turn.reply.count(turn.escalation_ticket) == 1


def test_guardrail_error_fails_with_ticket():
    rogue = ScriptedModel([[{"type": "tool_use", "name": "lookup_order", "input": {}}],
                           [{"type": "text", "text": "Passing this to a human agent."}]])
    turn = Conversation(rogue, "g").send("ORD-1001")
    assert turn.status == "failed" and turn.escalation_ticket in turn.reply


def test_escalation_ticket_is_stable_per_session():
    assert escalation_ticket("x") == escalation_ticket("x") != escalation_ticket("y")


def test_status_events_stream_in_order():
    events = []
    Conversation(PolicyModel()).send("ORD-1002 arrived broken", events.append)
    assert [e["message"] for e in events if e["type"] == "status"] == [
        "Looking up your order…", "Checking stock…", "Processing refund…", "Sending your confirmation…"]
    assert [e["status"] for e in events if e["type"] == "tool_result"] == ["success"] * 4


def test_single_turn_run_agent_unchanged_by_history_support():
    assert run_agent("ORD-1001 damaged", PolicyModel()).final_answer == \
        run_agent("ORD-1001 damaged", PolicyModel(), history=[]).final_answer
