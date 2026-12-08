"""Compact prompt and tool contracts for the optimised path.

Same rules, same tool names, parameters and required fields as agent.SYSTEM_PROMPT
and schemas.TOOL_SCHEMAS; only the wording is shorter. The dispatcher still validates
against schemas.TOOL_SCHEMAS, so the contract the code enforces is unchanged.
"""

COMPACT_SYSTEM_PROMPT = """You resolve damaged-item complaints for an online store using tools.
1. lookup_order. 2. check_inventory(item_id from the order).
3. exchange_eligible AND units_available>0: confirm exchange, no refund. Else: process_refund.
4. send_notification once to customer_email (include any refund reference).
5. Reply with a short, polite summary: outcome, reference, next steps.
Use only tool results. On a tool error, explain it; unknown order ID: ask the customer to
verify it. If unresolved, say a human agent will take over.
Warranty/manufacturing ID/receipt questions: search_payment_receipt; answer from passages, cite source."""

COMPACT_TOOL_SCHEMAS = [
    {
        "name": "lookup_order",
        "description": "Get an order: customer, email, item_id, item_name, exchange_eligible, final_sale. Call first.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string", "description": "e.g. ORD-1001"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "check_inventory",
        "description": "Replacement stock for an item: units_available, in_stock.",
        "input_schema": {
            "type": "object",
            "properties": {"item_id": {"type": "string", "description": "item_id from lookup_order"}},
            "required": ["item_id"],
        },
    },
    {
        "name": "process_refund",
        "description": ("Refund to the original payment method. ONLY if not exchangeable "
                        "(units_available 0 or not exchange_eligible). Once per order: a repeat returns "
                        "ALREADY_REFUNDED with the original reference."),
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "Order to refund"},
                "reason": {"type": "string", "description": "Why"},
            },
            "required": ["order_id", "reason"],
        },
    },
    {
        "name": "send_notification",
        "description": "Email the customer the resolution. Call once, after deciding.",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_email": {"type": "string", "description": "From lookup_order"},
                "message": {"type": "string", "description": "Plain-text body"},
            },
            "required": ["customer_email", "message"],
        },
    },
    {
        "name": "search_payment_receipt",
        "description": ("Search the order's receipt PDF: manufacturing ID, warranty expiry/terms, returns "
                        "policy. Returns passages + source + retrieved_on. Answer only from them; cite source."),
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "e.g. ORD-1003"},
                "query": {"type": "string", "description": "e.g. warranty expiry date"},
            },
            "required": ["order_id", "query"],
        },
    },
]
