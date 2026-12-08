"""Generate the sample receipt PDFs used by search_payment_receipt.

    python scripts/generate_receipts.py

Writes resolution_agent/receipts/ORD-100X.pdf. Output is deterministic (fixed
metadata), so re-running it does not change the committed files.
"""

from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parent.parent / "resolution_agent" / "receipts"

RECEIPTS = {
    "ORD-1001": {
        "date": "2025-10-02", "customer": "Aisha Khan", "item": "Wireless Noise-Cancelling Headphones",
        "sku": "SKU-HEADPHONES-01", "mfg": "MFG-HP-7Q2K-55190", "amount": "INR 7,999.00", "paid": "Visa card ending 4417",
        "warranty": "12 months manufacturer warranty", "warranty_until": "2026-10-02",
        "warranty_terms": "Covers manufacturing defects in the headband, drivers and battery. Physical damage "
                          "and water damage are not covered.",
        "returns": "Eligible for exchange within 30 days of delivery if damaged on arrival.",
    },
    "ORD-1002": {
        "date": "2026-11-20", "customer": "Rahul Mehta", "item": "Electric Glass Kettle 1.7L",
        "sku": "SKU-KETTLE-02", "mfg": "MFG-KT-2209-88341", "amount": "INR 2,499.00", "paid": "UPI",
        "warranty": "24 months manufacturer warranty", "warranty_until": "2028-11-20",
        "warranty_terms": "Covers the heating element, thermostat and switch. Glass breakage after delivery "
                          "is not covered.",
        "returns": "Eligible for exchange within 30 days of delivery if damaged on arrival.",
    },
    "ORD-1003": {
        "date": "2026-08-14", "customer": "Priya Nair", "item": "Fitness Smartwatch",
        "sku": "SKU-WATCH-03", "mfg": "MFG-SW-4471-20573", "amount": "INR 4,999.00", "paid": "Mastercard ending 9021",
        "warranty": "12 months manufacturer warranty", "warranty_until": "2027-08-14",
        "warranty_terms": "Covers charging faults, display defects and battery failure. Straps are consumables "
                          "and are covered for 90 days only.",
        "returns": "Exchange window: 30 days from delivery. This order is outside the exchange window.",
    },
    "ORD-1004": {
        "date": "2026-11-28", "customer": "Vikram Rao", "item": "Portable Bluetooth Speaker (clearance)",
        "sku": "SKU-SPEAKER-04", "mfg": "MFG-SP-0918-61207", "amount": "INR 1,799.00", "paid": "RuPay card ending 3308",
        "warranty": "6 months seller warranty", "warranty_until": "2027-05-28",
        "warranty_terms": "Covers battery and charging defects only.",
        "returns": "FINAL SALE: clearance item, not eligible for exchange. Items damaged on arrival are refunded.",
    },
}


def write(order_id: str, r: dict) -> Path:
    path = OUT / f"{order_id}.pdf"
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.setTitle(f"Payment receipt {order_id}")
    c.setAuthor("Demo Store (mock data)")
    w, h = A4
    y = h - 60

    def line(text, size=10, gap=16, bold=False):
        nonlocal y
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        c.drawString(50, y, text)
        y -= gap

    line("Demo Store - Payment Receipt (sample data)", 16, 28, bold=True)
    line(f"Order ID: {order_id}")
    line(f"Order date: {r['date']}")
    line(f"Customer: {r['customer']}")
    line(f"Payment method: {r['paid']}", gap=26)

    line("Item details", 12, 20, bold=True)
    line(f"Item: {r['item']}")
    line(f"SKU: {r['sku']}")
    line(f"Manufacturing ID (serial number): {r['mfg']}")
    line(f"Amount paid: {r['amount']}", gap=26)

    line("Warranty", 12, 20, bold=True)
    line(f"Warranty: {r['warranty']}")
    line(f"Warranty valid until: {r['warranty_until']}")
    for part in _wrap(r["warranty_terms"], 95):
        line(part)
    y -= 10

    line("Returns and exchanges", 12, 20, bold=True)
    for part in _wrap(r["returns"], 95):
        line(part)
    c.showPage()
    c.save()
    return path


def _wrap(text, width):
    words, lines, cur = text.split(), [], ""
    for wd in words:
        if len(cur) + len(wd) + 1 > width:
            lines.append(cur)
            cur = wd
        else:
            cur = f"{cur} {wd}".strip()
    return lines + [cur]


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for oid, data in RECEIPTS.items():
        print(write(oid, data))
