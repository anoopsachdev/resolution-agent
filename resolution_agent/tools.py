"""Step 1 - Functional tools.

Four isolated, deterministic functions. Each returns structured data with a
"status" field ("success" or "error") instead of unstructured prose.
"""

import threading
import uuid

from . import database as db
from . import retrieval


_REFUND_LOCK = threading.Lock()  # check-and-refund is atomic, even for concurrent requests


def _error(code: str, message: str) -> dict:
    return {"status": "error", "error_code": code, "message": message}


def lookup_order(order_id: str) -> dict:
    """Order Lookup Action: customer name, item details, order status, eligibility."""
    order = db.ORDERS.get(order_id.strip().upper())
    if order is None:
        return _error(
            "ORDER_NOT_FOUND",
            f"No order with ID '{order_id}' exists. Ask the customer to verify the order ID.",
        )
    return {"status": "success", "order": dict(order)}


def check_inventory(item_id: str) -> dict:
    """Inventory Inspection Action: real-time warehouse stock count and availability."""
    record = db.INVENTORY.get(item_id.strip().upper())
    if record is None:
        return _error("ITEM_NOT_FOUND", f"No inventory record for item '{item_id}'.")
    return {
        "status": "success",
        "item_id": item_id,
        "warehouse": record["warehouse"],
        "units_available": record["units_available"],
        "in_stock": record["units_available"] > 0,
    }


def process_refund(order_id: str, reason: str) -> dict:
    """Refund Processing Action: issues a refund reference and records the refunded amount.

    Idempotent per order: an order is refunded at most once. A repeat request returns
    ALREADY_REFUNDED with the original refund, and no money moves.
    """
    order = db.ORDERS.get(order_id.strip().upper())
    if order is None:
        return _error("ORDER_NOT_FOUND", f"No order with ID '{order_id}' exists.")
    with _REFUND_LOCK:
        existing = next((r for r in db.REFUNDS if r["order_id"] == order["order_id"]), None)
        if existing is not None:
            error = _error(
                "ALREADY_REFUNDED",
                f"Order {order['order_id']} was already refunded (reference {existing['refund_reference']}). "
                "Do not refund it again; give the customer the existing reference.",
            )
            error["existing_refund"] = {k: existing[k] for k in
                                        ("refund_reference", "amount_refunded", "currency", "refunded_to")}
            return error
        record = {
            "refund_reference": f"RFD-{uuid.uuid4().hex[:8].upper()}",
            "order_id": order["order_id"],
            "amount_refunded": order["amount_paid"],
            "currency": order["currency"],
            "refunded_to": order["payment_method"],
            "reason": reason,
        }
        db.REFUNDS.append(record)
        order["order_status"] = "refunded"
    return {"status": "success", **record}


def send_notification(customer_email: str, message: str) -> dict:
    """Customer Notification Action: dispatches a confirmation (to a mock outbox)."""
    if "@" not in customer_email:
        return _error("INVALID_EMAIL", f"'{customer_email}' is not a valid email address.")
    notification_id = f"NTF-{uuid.uuid4().hex[:8].upper()}"
    db.OUTBOX.append({"notification_id": notification_id, "to": customer_email, "body": message})
    return {"status": "success", "notification_id": notification_id, "delivered_to": customer_email}


def search_payment_receipt(order_id: str, query: str) -> dict:
    """Receipt Retrieval Action: best passages from the order's receipt PDF, with their source."""
    oid = order_id.strip().upper()
    index = retrieval.get_index()
    if not index.has_doc(oid):
        return _error("RECEIPT_NOT_FOUND", f"No receipt on file for order '{order_id}'.")
    hits = index.search(query, doc_id=oid, k=3)
    if not hits:
        return _error("NO_MATCHING_PASSAGE", f"Nothing in the receipt for {oid} matches '{query}'.")
    return {
        "status": "success",
        "order_id": oid,
        "retrieved_on": retrieval.today().isoformat(),
        "passages": [{"section": c.section, "text": c.text, "source": c.source, "score": round(score, 3)}
                     for score, c in hits],
    }
