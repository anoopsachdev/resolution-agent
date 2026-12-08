"""Model back-ends for the agent loop.

All share one interface:  generate(system, messages, tools) -> list of content blocks
(Anthropic Messages API format: "text" and "tool_use" blocks).

* ClaudeModel   - the real LLM (needs ANTHROPIC_API_KEY and `pip install anthropic`).
* PolicyModel   - offline, deterministic stand-in so the project runs without an API key.
                  It decides ONLY from the conversation history (what an LLM sees) and
                  never reads the database.
* ScriptedModel - replays fixed responses; used by the tests to simulate a model that
                  calls unknown tools, sends malformed arguments, or loops forever.
"""

import datetime
import itertools
import json
import os
import re

_ids = itertools.count(1)


def _tool_use(name, args, thought=""):
    blocks = [{"type": "text", "text": thought}] if thought else []
    blocks.append({"type": "tool_use", "id": f"toolu_{next(_ids):04d}", "name": name, "input": args})
    return blocks


def _text(msg):
    return [{"type": "text", "text": msg}]


class ClaudeModel:
    def __init__(self, model="claude-sonnet-5-5", max_tokens=1024):
        import anthropic

        self.client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
        self.model = model
        self.max_tokens = max_tokens

    def generate(self, system, messages, tools):
        response = self.client.messages.create(
            model=self.model, max_tokens=self.max_tokens, system=system, tools=tools, messages=messages
        )
        return [block.model_dump(exclude_none=True) for block in response.content]


class PolicyModel:
    ORDER_RE = re.compile(r"\bORD-\d+\b", re.IGNORECASE)
    # Receipt questions (warranty, serial number...) are answered from the receipt, not as a damage claim.
    RECEIPT_RE = re.compile(r"\b(warrant\w*|guarantee\w*|manufactur\w*|serial|expir\w*|receipt|invoice)\b",
                            re.IGNORECASE)

    def generate(self, system, messages, tools):
        # Multi-turn: the case is about the order ID in the most recent customer message that
        # has one, and only tool results from that point on count. In a single-turn
        # conversation that is messages[0] and every result, exactly as before.
        texts = [i for i, m in enumerate(messages) if m["role"] == "user" and isinstance(m["content"], str)]
        id_at = next((i for i in reversed(texts) if self.ORDER_RE.search(messages[i]["content"])), None)
        results = self._tool_results(messages[id_at if id_at is not None else texts[-1]:])
        if results and results[-1]["result"].get("error_code") in ("INVALID_ARGUMENTS", "MALFORMED_ARGUMENTS", "UNAUTHORIZED_TOOL"):
            return _text("I ran into a problem processing this request, so I'm passing it to a human agent.")

        if id_at is None:
            if self.RECEIPT_RE.search(messages[texts[-1]]["content"]):
                return _text("I can check that on your receipt. Could you share your order ID (e.g. ORD-1234)?")
            return _text("I'm sorry about the problem with your item. Could you share your order ID (e.g. ORD-1234)?")
        order_id = self.ORDER_RE.search(messages[id_at]["content"]).group(0).upper()

        if id_at != texts[-1]:  # the newest customer message carries no new order ID
            prior_refund = self._latest(results, "process_refund")
            if self._latest(results, "send_notification") is not None or (
                    prior_refund is not None and prior_refund.get("error_code") == "ALREADY_REFUNDED"):
                return _text(f"Your case for order {order_id} is already resolved and the confirmation has been "
                             "emailed to you. Is there anything else I can help with?")
            if self._latest(results, "search_payment_receipt") is not None:
                return _text("Glad I could help. Is there anything else you'd like to know about your order?")
            lookup = self._latest(results, "lookup_order")
            if lookup is not None and lookup["status"] == "error":
                return _text("Could you share the correct order ID (e.g. ORD-1234)? You'll find it in your "
                             "confirmation email.")

        question = self._receipt_question(messages, texts, id_at)
        if question is not None:
            return self._answer_from_receipt(order_id, question, results)

        lookup = self._latest(results, "lookup_order")
        if lookup is None:
            return _tool_use("lookup_order", {"order_id": order_id},
                             f"The customer reports an issue with {order_id}. Looking up the order first.")
        if lookup["status"] == "error":
            return _text(f"I'm sorry, but I couldn't find an order with the ID {order_id}. Could you please "
                         "verify the order ID from your confirmation email and send it again?")
        order = lookup["order"]
        first = order["customer_name"].split()[0]

        inventory = self._latest(results, "check_inventory")
        if inventory is None:
            return _tool_use("check_inventory", {"item_id": order["item_id"]},
                             f"Order found ({order['item_name']}). Checking whether a replacement is in stock.")

        exchangeable = order["exchange_eligible"] and inventory.get("units_available", 0) > 0
        refund = self._latest(results, "process_refund")

        if not exchangeable and refund is None:
            why = ("the item was a final-sale purchase" if order.get("final_sale")
                   else "the order is not eligible for exchange" if not order["exchange_eligible"]
                   else "the replacement is out of stock")
            return _tool_use("process_refund", {"order_id": order_id, "reason": f"Damaged item; {why}"},
                             f"Cannot exchange because {why}. Initiating a refund.")

        if refund is not None and refund["status"] == "error":
            if refund.get("error_code") == "ALREADY_REFUNDED":
                prev = refund["existing_refund"]
                return _text(f"Hi {first}, order {order_id} has already been refunded: {prev['currency']} "
                             f"{prev['amount_refunded']:,.2f} to your {prev['refunded_to']} (reference "
                             f"{prev['refund_reference']}). I haven't refunded it a second time. Refunds usually "
                             "take 5-7 working days to appear.")
            return _text("I couldn't complete the refund, so I'm passing your case to a human agent.")

        if self._latest(results, "send_notification") is None:
            if exchangeable:
                body = (f"Hi {first}, your exchange for order {order_id} ({order['item_name']}) is confirmed. "
                        "A replacement unit will be shipped to you.")
            else:
                body = (f"Hi {first}, we've refunded {refund['currency']} {refund['amount_refunded']:,.2f} for order "
                        f"{order_id} to your {refund['refunded_to']}. Refund reference: {refund['refund_reference']}.")
            return _tool_use("send_notification", {"customer_email": order["customer_email"], "message": body},
                             "Sending the confirmation email.")

        if exchangeable:
            return _text(f"Hi {first}, I'm sorry your {order['item_name']} arrived damaged. A replacement is in stock, "
                         f"so I've confirmed an exchange for order {order_id}. A confirmation has been sent to "
                         f"{order['customer_email']}.")
        why = ("it was a final-sale purchase, which isn't eligible for exchange" if order.get("final_sale")
               else "your order isn't eligible for exchange" if not order["exchange_eligible"]
               else "the replacement is out of stock")
        return _text(f"Hi {first}, I'm sorry your {order['item_name']} arrived damaged. I couldn't arrange an exchange "
                     f"because {why}, so I've refunded {refund['currency']} {refund['amount_refunded']:,.2f} to your "
                     f"{refund['refunded_to']} (reference {refund['refund_reference']}). A confirmation has been sent "
                     f"to {order['customer_email']}.")

    def _receipt_question(self, messages, texts, id_at):
        """The customer's receipt question, if this case is one (possibly asked a turn before the ID)."""
        if self.RECEIPT_RE.search(messages[id_at]["content"]):
            return messages[id_at]["content"]
        earlier = [i for i in texts if i < id_at]
        if earlier and not self.ORDER_RE.search(messages[earlier[-1]]["content"]) \
                and self.RECEIPT_RE.search(messages[earlier[-1]]["content"]):
            return messages[earlier[-1]]["content"]
        return None

    def _answer_from_receipt(self, order_id, question, results):
        receipt = self._latest(results, "search_payment_receipt")
        if receipt is None:
            return _tool_use("search_payment_receipt", {"order_id": order_id, "query": question},
                             f"This is a question about the receipt for {order_id}. Searching the receipt.")
        if receipt["status"] == "error":
            if receipt["error_code"] == "RECEIPT_NOT_FOUND":
                return _text(f"I couldn't find a receipt for order {order_id}. Could you please verify the order ID "
                             "from your confirmation email?")
            return _text(f"I couldn't find that detail on the receipt for order {order_id}. Would you like me to "
                         "pass your question to a human agent?")
        passages = receipt["passages"]
        text = " ".join(p["text"] for p in passages)
        top = passages[0]
        cite = lambda p: p["source"].replace("#page=", ", page ")
        if re.search(r"warrant|guarantee|expir", question, re.IGNORECASE):
            m = re.search(r"Warranty valid until: (\d{4}-\d{2}-\d{2})", text)
            if m:
                until = datetime.date.fromisoformat(m.group(1))
                today = datetime.date.fromisoformat(receipt["retrieved_on"])
                src = next(p for p in passages if m.group(1) in p["text"])
                covers = re.search(r"(Covers [^.]*\.(?: [^.]*\.)?)", src["text"])
                terms = f" {covers.group(1)}" if covers else ""
                nice = until.strftime("%d %B %Y").lstrip("0")
                if until >= today:
                    return _text(f"Yes. The receipt for order {order_id} shows the warranty is valid until {nice}, "
                                 f"so it is still covered.{terms} (Source: {cite(src)}.)")
                return _text(f"I'm sorry, the warranty for order {order_id} ended on {nice}, according to the "
                             f"receipt.{terms} (Source: {cite(src)}.)")
        if re.search(r"manufactur|serial", question, re.IGNORECASE):
            m = re.search(r"Manufacturing ID \(serial number\): (\S+)", text)
            if m:
                src = next(p for p in passages if m.group(1) in p["text"])
                return _text(f"The manufacturing ID (serial number) on the receipt for order {order_id} is "
                             f"{m.group(1)}. (Source: {cite(src)}.)")
        return _text(f"Here's what the receipt for order {order_id} says under \"{top['section']}\": "
                     f"{top['text']} (Source: {cite(top)}.)")

    @staticmethod
    def _tool_results(messages):
        names, out = {}, []
        for m in messages:
            if isinstance(m["content"], list):
                for b in m["content"]:
                    if b["type"] == "tool_use":
                        names[b["id"]] = b["name"]
                    elif b["type"] == "tool_result":
                        out.append({"name": names.get(b["tool_use_id"]), "result": json.loads(b["content"])})
        return out

    @staticmethod
    def _latest(results, name):
        return next((r["result"] for r in reversed(results) if r["name"] == name), None)


class ScriptedModel:
    """Replays a fixed list of responses; repeats the last one once exhausted."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def generate(self, system, messages, tools):
        response = self.responses[min(self.calls, len(self.responses) - 1)]
        self.calls += 1
        return [dict(b, id=f"toolu_s{self.calls}_{i}") if b["type"] == "tool_use" else b
                for i, b in enumerate(response)]
