"""search_payment_receipt: chunking, BM25 retrieval, tool contract, and the warranty journey."""

import datetime

import pytest

from benchmarks import benchmark
from resolution_agent import database as db
from resolution_agent import retrieval
from resolution_agent.agent import run_agent
from resolution_agent.conversation import Conversation
from resolution_agent.dispatcher import TOOL_REGISTRY, dispatch
from resolution_agent.models import PolicyModel
from resolution_agent.schemas import TOOL_SCHEMAS


@pytest.fixture(autouse=True)
def pinned_day(monkeypatch):
    db.reset()
    monkeypatch.setattr(retrieval, "today", lambda: datetime.date(2026, 12, 8))


# --- indexing ------------------------------------------------------------------

def test_every_mock_order_has_a_receipt_indexed_in_sections():
    index = retrieval.get_index()
    for oid in ("ORD-1001", "ORD-1002", "ORD-1003", "ORD-1004"):
        sections = {c.section for c in index.chunks if c.doc_id == oid}
        assert sections == {"Header", "Item details", "Warranty", "Returns and exchanges"}


def test_chunking_splits_on_headings():
    chunks = retrieval.chunk_text("X", "x.pdf", 2, "Title line\nOrder ID: X\nWarranty\nValid until: 2027\nmore text.")
    assert [(c.section, c.text) for c in chunks] == [("Title line", "Order ID: X"),
                                                     ("Warranty", "Valid until: 2027 more text.")]
    assert chunks[0].source == "x.pdf#page=2"


def test_tokenizer_drops_stopwords_and_plurals():
    assert retrieval.tokenize("Is my watch still under the Warranties?") == ["watch", "warrantie"]
    assert "valid" in retrieval.expand(["expire"])


@pytest.mark.parametrize("query, section", [
    ("is it still under warranty", "Warranty"),
    ("when does the guarantee expire", "Warranty"),
    ("manufacturing ID", "Item details"),
    ("serial number", "Item details"),
    ("can I return it", "Returns and exchanges"),
    ("how much did I pay", "Item details"),   # "Amount paid" is printed under Item details
])
def test_best_passage_for_common_questions(query, section):
    (score, chunk), *_ = retrieval.get_index().search(query, doc_id="ORD-1003")
    assert chunk.section == section and score > 0


def test_search_never_returns_another_customers_receipt():
    hits = retrieval.get_index().search("Priya Nair smartwatch MFG-SW-4471-20573", doc_id="ORD-1001")
    assert hits and all(c.doc_id == "ORD-1001" for _, c in hits)
    assert not any("Priya" in c.text for _, c in hits)


def test_index_builds_from_any_directory(tmp_path):
    pytest.importorskip("reportlab")
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen", "scripts/generate_receipts.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.OUT = tmp_path
    gen.write("ORD-1003", gen.RECEIPTS["ORD-1003"])
    index = retrieval.build_index(tmp_path)
    assert index.has_doc("ORD-1003") and not index.has_doc("ORD-1001")


def test_generator_output_matches_committed_pdfs(tmp_path):
    pytest.importorskip("reportlab")
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen", "scripts/generate_receipts.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.OUT = tmp_path
    for oid, data in gen.RECEIPTS.items():
        assert gen.write(oid, data).read_bytes() == (retrieval.RECEIPTS_DIR / f"{oid}.pdf").read_bytes()


# --- tool contract ---------------------------------------------------------------

def test_tool_is_whitelisted_and_has_a_schema():
    assert "search_payment_receipt" in TOOL_REGISTRY
    schema = next(s for s in TOOL_SCHEMAS if s["name"] == "search_payment_receipt")
    assert schema["input_schema"]["required"] == ["order_id", "query"]


def test_tool_returns_passages_with_sources():
    r = dispatch("search_payment_receipt", {"order_id": " ord-1003 ", "query": "warranty expiry"})
    assert r["status"] == "success" and r["order_id"] == "ORD-1003" and r["retrieved_on"] == "2026-12-08"
    assert r["passages"][0]["source"] == "ORD-1003.pdf#page=1" and "2027-08-14" in r["passages"][0]["text"]
    assert len(r["passages"]) <= 3


@pytest.mark.parametrize("args, code", [
    ({"order_id": "ORD-1003"}, "INVALID_ARGUMENTS"),
    ({"order_id": "ORD-1003", "query": ""}, "INVALID_ARGUMENTS"),
    ({"order_id": "ORD-1003", "query": 5}, "INVALID_ARGUMENTS"),
    ({"order_id": "ORD-1003", "query": "x", "top_k": "9"}, "INVALID_ARGUMENTS"),
    ('{"order_id": ', "MALFORMED_ARGUMENTS"),
    ({"order_id": "ORD-9999", "query": "warranty"}, "RECEIPT_NOT_FOUND"),
    ({"order_id": "ORD-1003", "query": "zzz qqq"}, "NO_MATCHING_PASSAGE"),
])
def test_tool_uses_the_same_validation_and_error_payloads(args, code):
    assert dispatch("search_payment_receipt", args)["error_code"] == code


# --- journeys ----------------------------------------------------------------------

def test_warranty_journey_still_covered():
    turn = Conversation(PolicyModel()).send("Is my watch from ORD-1003 still under warranty?")
    assert turn.status == "resolved" and turn.resolution == "none"
    assert [t["name"] for t in turn.tools_used] == ["search_payment_receipt"]
    assert "valid until 14 August 2027" in turn.reply and "ORD-1003.pdf, page 1" in turn.reply
    assert turn.sources == ["ORD-1003.pdf#page=1"]
    assert db.REFUNDS == [] and db.OUTBOX == []  # read-only: nothing changes


def test_warranty_journey_expired():
    turn = Conversation(PolicyModel()).send("Is ORD-1001 still under warranty?")
    assert "ended on 2 October 2026" in turn.reply


def test_manufacturing_id_question():
    turn = Conversation(PolicyModel()).send("What's the manufacturing ID for ORD-1004?")
    assert "MFG-SP-0918-61207" in turn.reply


def test_general_receipt_question_quotes_the_passage():
    turn = Conversation(PolicyModel()).send("What does the receipt for ORD-1004 say about returns?")
    assert "FINAL SALE" in turn.reply and "Returns and exchanges" in turn.reply


def test_receipt_errors_are_explained(monkeypatch):
    assert "verify the order ID" in Conversation(PolicyModel()).send("Warranty on ORD-9999?").reply
    monkeypatch.setitem(TOOL_REGISTRY, "search_payment_receipt", lambda order_id, query: {
        "status": "error", "error_code": "NO_MATCHING_PASSAGE", "message": "nothing"})
    turn = Conversation(PolicyModel()).send("Receipt ORD-1003: zzz qqq")
    assert turn.status == "awaiting" and "couldn't find that detail" in turn.reply


def test_warranty_question_then_order_id_in_next_turn():
    convo = Conversation(PolicyModel())
    first = convo.send("Is my watch still under warranty?")
    second = convo.send("ORD-1003")
    third = convo.send("thanks")
    assert first.status == "awaiting" and "receipt" in first.reply
    assert second.status == "resolved" and "2027" in second.reply
    assert third.status == "resolved" and third.tools_used == []


def test_receipt_question_after_a_refund_starts_a_new_case():
    convo = Conversation(PolicyModel())
    convo.send("ORD-1002 arrived broken")
    turn = convo.send("Also, is ORD-1003 under warranty?")
    assert (turn.order_id, turn.resolution, turn.refund_reference) == ("ORD-1003", "none", None)


def test_damage_claims_are_unchanged_by_the_new_tool():
    for message in benchmark.SCENARIOS.values():
        db.reset()
        names = [n for n, _, _ in run_agent(message, PolicyModel()).tool_calls]
        assert "search_payment_receipt" not in names


@pytest.mark.parametrize("optimised", [False, True])
def test_receipt_journey_same_on_both_paths(optimised):
    r = run_agent("Is ORD-1003 under warranty?", PolicyModel(), optimised=optimised)
    assert "14 August 2027" in r.final_answer
