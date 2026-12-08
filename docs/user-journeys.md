# User journeys

Each journey shows what the customer says, what the agent does, and the **state the app is in** after every step. All of them run on the offline `PolicyModel` and are covered by `tests/test_journeys.py` (on both the baseline and the optimised agent path).

## States

| Field | Values | Meaning |
|---|---|---|
| `status` | `awaiting` | The agent needs something from the customer (an order ID, a corrected ID). The session stays open. |
| | `resolved` | An exchange or refund was carried out and the confirmation email sent. Follow-up messages stay `resolved`. |
| | `failed` | The agent handed the case to a human: the customer asked for one, a guardrail error occurred, or the 5-iteration ceiling was hit. An `ESC-` reference is always given. |
| `resolution` | `exchange`, `refund`, `none` | What was done for the current order. |
| `session_id` | UUID | The same for every turn of one conversation. The server keeps the message history, so the customer never repeats themselves. |

While the agent works, the UI receives live status events: *Looking up your order… → Checking stock… → Processing refund… → Sending your confirmation…* (see `docs/api-contract.md`).

## Policy

| Order situation | Outcome |
|---|---|
| Eligible for exchange and replacement in stock | **Exchange** confirmed, no refund |
| Replacement out of stock | **Refund** to the original payment method |
| Not eligible for exchange (outside the window) | **Refund** |
| **Final-sale item** | **Refund.** Final-sale items are never exchanged (`exchange_eligible: false`, `final_sale: true`). Following the assignment's rule that anything not exchangeable is refunded, a damaged final-sale item is refunded. The reply and the refund reason name the final-sale status. |
| Order ID not found | No action; the customer is asked to verify the ID |

## Mock data

| Order | Item | Eligible | Final sale | Stock | Outcome |
|---|---|---|---|---|---|
| ORD-1001 | Headphones | yes | no | 14 | exchange |
| ORD-1002 | Kettle | yes | no | 0 | refund (no stock) |
| ORD-1003 | Smartwatch | no | no | 22 | refund (ineligible) |
| ORD-1004 | Bluetooth speaker (clearance) | no | **yes** | 9 | refund (final sale) |
| ORD-9999 | n/a | | | | not found |

---

## Journey 1: Missing order ID

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"Hi, my item arrived broken."* | none | | |
| 2 | Agent: *"I'm sorry about the problem with your item. Could you share your order ID (e.g. ORD-1234)?"* | none | `awaiting` | `none` |
| 3 | The session stays open. The next message continues it (see the multi-turn journey). | | `awaiting` | `none` |

Suggested action: *Talk to a human*.

## Journey 2: Invalid order ID (ORD-9999)

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"My order ORD-9999 arrived damaged."* | | | |
| 2 | Agent looks up the order | `lookup_order` → `error: ORDER_NOT_FOUND` | | |
| 3 | Agent: *"I couldn't find an order with the ID ORD-9999. Could you please verify the order ID from your confirmation email and send it again?"* | | `awaiting` | `none` |
| 4 | If the next message still has no ID, the agent asks for the correct one again. Nothing is cached for a not-found ID. | none | `awaiting` | `none` |

## Journey 3: In stock and eligible (exchange)

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"My headphones from ORD-1001 arrived damaged."* | | | |
| 2 | *Looking up your order…* | `lookup_order` → eligible | | |
| 3 | *Checking stock…* | `check_inventory` → 14 units | | |
| 4 | Decision: exchangeable, **no refund** | | | |
| 5 | *Sending your confirmation…* | `send_notification` | | |
| 6 | Agent: *"…A replacement is in stock, so I've confirmed an exchange for order ORD-1001…"* | | `resolved` | `exchange` |

## Journey 4: Out of stock (automatic refund)

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"The kettle from ORD-1002 arrived broken."* | | | |
| 2–3 | Look up the order, check stock | `lookup_order`, `check_inventory` → 0 units | | |
| 4 | *Processing refund…* | `process_refund` → `RFD-…` | | |
| 5 | Confirmation email with the refund reference | `send_notification` | | |
| 6 | Agent: *"…the replacement is out of stock, so I've refunded INR 2,499.00 to your UPI (reference RFD-…)…"* | | `resolved` | `refund` (with `refund_reference`) |

## Journey 5: Final sale (refund)

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"The clearance speaker from ORD-1004 arrived with a dead battery."* | | | |
| 2 | Look up the order | `lookup_order` → `exchange_eligible: false`, `final_sale: true` | | |
| 3 | Check stock (9 in stock, but irrelevant because exchange isn't allowed) | `check_inventory` | | |
| 4 | Refund with reason *"Damaged item; the item was a final-sale purchase"* | `process_refund` | | |
| 5 | Confirmation email | `send_notification` | | |
| 6 | Agent: *"…I couldn't arrange an exchange because it was a final-sale purchase, which isn't eligible for exchange, so I've refunded INR 1,799.00…"* | | `resolved` | `refund` |

## Multi-turn: missing ID, then the ID, in the same session

| Turn | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"Hi, my kettle arrived with a cracked jug."* | none | | |
| 1 | Agent asks for the order ID | none | `awaiting` | `none` |
| 2 | Customer (same `session_id`): *"Sorry, it's ORD-1002."* | | | |
| 2 | Agent resolves using the history it already has | `lookup_order`, `check_inventory`, `process_refund`, `send_notification` | `resolved` | `refund` |
| 3 | Customer: *"Thanks!"* | none (no repeat refund) | `resolved` | `refund` |

Variants covered by tests: a wrong ID, then no ID, then the right ID (`awaiting → awaiting → resolved`); and a second order in the same session, which starts a new case.

## Journey 6: Warranty question answered from the receipt (RAG)

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer: *"Is my watch from ORD-1003 still under warranty?"* | | | |
| 2 | *Searching your receipt…* | `search_payment_receipt(order_id="ORD-1003", query=…)` → passages + `source` + `retrieved_on` | | |
| 3 | Agent compares *"Warranty valid until: 2027-08-14"* with today's date | | | |
| 4 | Agent: *"Yes. The receipt for order ORD-1003 shows the warranty is valid until 14 August 2027, so it is still covered. Covers charging faults, display defects and battery failure… (Source: ORD-1003.pdf, page 1.)"* | | `resolved` | `none` (`data.sources` = `["ORD-1003.pdf#page=1"]`) |

No order, refund or email is changed: the tool is read-only. Variants covered by tests:

- An expired warranty (ORD-1001: *"…ended on 2 October 2026"*).
- A manufacturing ID question (ORD-1004).
- A general receipt question (the returns policy).
- No receipt on file (ORD-9999: asks the customer to verify the ID).
- The question asked first and the order ID given in the next turn (`awaiting → resolved`).

**Routing rule (offline model):** a message that mentions warranty, guarantee, manufacturing ID, serial number, expiry, receipt or invoice is treated as a receipt question, not a damage claim. A damage claim never calls the receipt tool (tested).

## Escalation

| Trigger | Result |
|---|---|
| Customer asks for a human (*"I'd like to talk to a human"*) | `failed` with an `ESC-` reference; no model call |
| A guardrail error (unauthorised tool, malformed or invalid arguments, tool crash) and nothing resolved | `failed` with an `ESC-` reference |
| The 5-iteration ceiling is reached | `failed` with an `ESC-` reference |

The `ESC-` reference is derived from the `session_id`, so it stays the same for the whole conversation and matches the logs.

## Repeat refund request (never refunded twice)

`process_refund` refunds an order **at most once**. A repeat request returns `ALREADY_REFUNDED` with the original refund, and no money moves. The check-and-refund is atomic, so concurrent requests are covered too.

| Step | Customer / agent | Tools | `status` | `resolution` |
|---|---|---|---|---|
| 1 | Customer (earlier turn or another session): *"The kettle from ORD-1002 arrived broken"* → refunded, `RFD-AB12CD34` | full refund flow | `resolved` | `refund` |
| 2 | Customer sends it again: *"The kettle from ORD-1002 arrived broken"* | `lookup_order`, `check_inventory`, `process_refund` → `error: ALREADY_REFUNDED` | | |
| 3 | Agent: *"Hi Rahul, order ORD-1002 has already been refunded: INR 2,499.00 to your UPI (reference RFD-AB12CD34). I haven't refunded it a second time…"* No second email is sent. | | `resolved` | `refund` (same `refund_reference`) |

Covered by `tests/test_refund_idempotency.py`: the same session, a new session, a concurrent batch of duplicates (one refund), and a follow-up "thanks". Any other refund error (for example, a payment provider failure) hands the case to a human with an `ESC-` reference.
