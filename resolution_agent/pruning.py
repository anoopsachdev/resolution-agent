"""Payload pruning: the model sees only the fields it needs to decide and reply.

The full tool result is still kept in AgentResult.tool_calls (for logs, tests and
audit); only the copy written into the conversation history is pruned.
"""

# Fields the model may see, per tool. Error payloads are never pruned.
_KEEP = {
    # payment_method, amount_paid and currency are dropped: the refund result
    # carries what the customer needs to be told.
    "lookup_order": {"order": ("order_id", "customer_name", "customer_email", "item_id",
                               "item_name", "order_status", "exchange_eligible", "final_sale")},
    "check_inventory": ("units_available", "in_stock"),
    "process_refund": ("refund_reference", "amount_refunded", "currency", "refunded_to"),
    "send_notification": ("notification_id",),
    "search_payment_receipt": ("order_id", "retrieved_on", "passages"),
}


def prune(tool_name: str, result: dict) -> dict:
    if result.get("status") != "success" or tool_name not in _KEEP:
        return result
    keep = _KEEP[tool_name]
    out = {"status": "success"}
    if isinstance(keep, dict):
        for key, fields in keep.items():
            if key in result:
                out[key] = {f: result[key][f] for f in fields if f in result[key]}
    else:
        out.update({f: result[f] for f in keep if f in result})
    return out
