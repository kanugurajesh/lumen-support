"""Mock commerce data. Dates are relative to 'now' so the demo scenarios (return windows,
in-transit packages, stalled tracking) stay meaningful whenever the app is started."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from .db import iso, utcnow

CUSTOMERS = [
    {"id": "cus_maya", "name": "Maya Patel", "email": "maya.patel@example.com", "tier": "gold"},
    {"id": "cus_james", "name": "James Carter", "email": "james.carter@example.com", "tier": "member"},
    {"id": "cus_sofia", "name": "Sofia Rossi", "email": "sofia.rossi@example.com", "tier": "silver"},
]

ADDRESSES = {
    "cus_maya": {"name": "Maya Patel", "line1": "418 Alder Street", "line2": "Apt 3B", "city": "Portland", "state": "OR", "postal_code": "97205", "country": "US"},
    "cus_james": {"name": "James Carter", "line1": "92 Lakeview Drive", "line2": "", "city": "Austin", "state": "TX", "postal_code": "78704", "country": "US"},
    "cus_sofia": {"name": "Sofia Rossi", "line1": "1550 Mission Street", "line2": "Unit 12", "city": "San Francisco", "state": "CA", "postal_code": "94103", "country": "US"},
}

SHIPPING_COST = {"standard": 5.99, "express": 14.99, "white_glove": 79.00}


def _order_specs(now: datetime) -> list[dict]:
    d = lambda days: now - timedelta(days=days)  # noqa: E731
    return [
        # --- Maya (gold) ---
        dict(id="LH-1042", customer_id="cus_maya", status="shipped", placed=d(4), shipped=d(2), eta=now + timedelta(days=2),
             carrier="UPS", tracking="1Z84A9F20312345678", method="standard", payment="Visa ending 4242",
             items=[("BED-LDC-Q", "Linen Duvet Cover Set (Queen)", "bedding", 129.00, 1, False),
                    ("DEC-CTL-01", "Ceramic Table Lamp", "decor", 89.00, 1, False)],
             events=[(d(4), "Portland, OR", "Order placed"), (d(3), "Reno, NV", "Shipped from Lumen Home warehouse"),
                     (d(2), "Sacramento, CA", "Departed UPS facility"), (d(1), "Medford, OR", "In transit to destination")]),
        dict(id="LH-1050", customer_id="cus_maya", status="processing", placed=d(1), eta=now + timedelta(days=6),
             method="standard", payment="Visa ending 4242",
             items=[("FUR-OST-02", "Oak Side Table", "furniture", 249.00, 1, False),
                    ("BED-WTB-01", "Wool Throw Blanket", "bedding", 79.00, 1, False)],
             events=[(d(1), "Portland, OR", "Order placed"), (d(0.5), "Reno, NV", "Being prepared at warehouse")]),
        dict(id="LH-1031", customer_id="cus_maya", status="delivered", placed=d(16), shipped=d(14), delivered=d(10),
             carrier="FedEx", tracking="7720 4513 9921", method="express", payment="Visa ending 4242",
             items=[("ELE-ASL-01", "Aura Smart Lamp", "electronics", 149.00, 1, False),
                    ("KIT-SDS-12", "Stoneware Dinner Set (12 pc)", "kitchen", 119.00, 1, False),
                    ("DEC-CVS-03", "Clearance Glass Vase", "decor", 24.00, 1, True)],
             events=[(d(16), "Portland, OR", "Order placed"), (d(14), "Reno, NV", "Shipped"), (d(10), "Portland, OR", "Delivered, left at front door")]),
        dict(id="LH-0998", customer_id="cus_maya", status="delivered", placed=d(85), shipped=d(83), delivered=d(80),
             carrier="USPS", tracking="9400 1112 0233 4455 6677 88", method="standard", payment="PayPal",
             items=[("BED-BBT-06", "Bamboo Bath Towels (set of 6)", "bedding", 59.00, 1, False)],
             events=[(d(85), "Portland, OR", "Order placed"), (d(83), "Reno, NV", "Shipped"), (d(80), "Portland, OR", "Delivered")]),
        # --- James (member) ---
        dict(id="LH-1061", customer_id="cus_james", status="delivered", placed=d(15), shipped=d(9), delivered=d(5),
             carrier="HomeRun Logistics", tracking="HR-558201", method="white_glove", payment="Mastercard ending 5454",
             items=[("FUR-HSS-03", "Harbor 3-Seat Sofa (Fog Grey)", "furniture", 899.00, 1, False)],
             events=[(d(15), "Austin, TX", "Order placed"), (d(9), "Dallas, TX", "Out with HomeRun Logistics"), (d(5), "Austin, TX", "Delivered and placed in living room")]),
        dict(id="LH-1063", customer_id="cus_james", status="pending", placed=d(0.2), eta=now + timedelta(days=7),
             method="standard", payment="Mastercard ending 5454",
             items=[("KIT-POK-01", "Pour-Over Coffee Kit", "kitchen", 45.00, 1, False),
                    ("KIT-CIS-10", "Cast Iron Skillet 10in", "kitchen", 39.00, 1, False)],
             events=[(d(0.2), "Austin, TX", "Order placed")]),
        dict(id="LH-1020", customer_id="cus_james", status="delivered", placed=d(9), shipped=d(7), delivered=d(3),
             carrier="UPS", tracking="1Z84A9F20398765432", method="standard", payment="Mastercard ending 5454",
             items=[("DEC-OAR-58", "Outlet Area Rug 5x8", "decor", 140.00, 1, True),
                    ("DEC-LCC-02", "Linen Cushion Covers (pair)", "decor", 38.00, 1, False)],
             events=[(d(9), "Austin, TX", "Order placed"), (d(7), "Reno, NV", "Shipped"), (d(3), "Austin, TX", "Delivered")]),
        # --- Sofia (silver) ---
        dict(id="LH-1070", customer_id="cus_sofia", status="out_for_delivery", placed=d(3), shipped=d(2), eta=now,
             carrier="FedEx", tracking="7720 9981 0042", method="express", payment="Amex ending 1005",
             items=[("ELE-SBS-01", "Sonic Bluetooth Speaker", "electronics", 129.00, 1, False)],
             events=[(d(3), "San Francisco, CA", "Order placed"), (d(2), "Reno, NV", "Shipped"), (d(0.2), "San Francisco, CA", "Out for delivery")]),
        dict(id="LH-1072", customer_id="cus_sofia", status="cancelled", placed=d(7), cancelled=d(6),
             method="standard", payment="Amex ending 1005",
             items=[("DEC-MCS-04", "Marble Coasters (set of 4)", "decor", 29.00, 1, False)],
             events=[(d(7), "San Francisco, CA", "Order placed"), (d(6), "San Francisco, CA", "Order cancelled by customer")]),
        dict(id="LH-1075", customer_id="cus_sofia", status="delivered", placed=d(26), shipped=d(24), delivered=d(20),
             carrier="UPS", tracking="1Z84A9F20311112222", method="standard", payment="Amex ending 1005",
             items=[("ELE-LPA-01", "Lumen Pro Air Purifier", "electronics", 299.00, 1, False),
                    ("KIT-GSJ-06", "Glass Storage Jars (set of 6)", "kitchen", 34.00, 1, False)],
             events=[(d(26), "San Francisco, CA", "Order placed"), (d(24), "Reno, NV", "Shipped"), (d(20), "San Francisco, CA", "Delivered")]),
        dict(id="LH-1078", customer_id="cus_sofia", status="shipped", placed=d(14), shipped=d(12), eta=d(7),
             carrier="USPS", tracking="9400 1112 0299 8877 6655 44", method="standard", payment="Amex ending 1005",
             items=[("BED-PCS-K", "Percale Cotton Sheet Set (King)", "bedding", 99.00, 1, False)],
             events=[(d(14), "San Francisco, CA", "Order placed"), (d(12), "Reno, NV", "Shipped"), (d(9), "Oakland, CA", "Arrived at USPS regional facility")]),
    ]


def seed(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    """Populate demo data if the database is empty. Returns True if seeded."""
    if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]:
        return False
    now = now or utcnow()
    for c in CUSTOMERS:
        conn.execute("INSERT INTO customers (id, name, email, tier, created_at) VALUES (?,?,?,?,?)",
                     (c["id"], c["name"], c["email"], c["tier"], iso(now - timedelta(days=400))))
    for o in _order_specs(now):
        subtotal = round(sum(p * q for _, _, _, p, q, _ in o["items"]), 2)
        ship = SHIPPING_COST[o["method"]]
        if o["method"] == "standard" and subtotal >= 75:
            ship = 0.0
        conn.execute(
            """INSERT INTO orders (id, customer_id, status, placed_at, shipped_at, delivered_at, cancelled_at,
               estimated_delivery, carrier, tracking_number, shipping_method, shipping_cost, shipping_address,
               payment_method, subtotal, total) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (o["id"], o["customer_id"], o["status"], iso(o["placed"]), iso(o.get("shipped")), iso(o.get("delivered")),
             iso(o.get("cancelled")), iso(o.get("eta")), o.get("carrier"), o.get("tracking"), o["method"], ship,
             json.dumps(ADDRESSES[o["customer_id"]]), o["payment"], subtotal, round(subtotal + ship, 2)),
        )
        for sku, name, cat, price, qty, final in o["items"]:
            conn.execute(
                "INSERT INTO order_items (order_id, sku, name, category, unit_price, quantity, final_sale) VALUES (?,?,?,?,?,?,?)",
                (o["id"], sku, name, cat, price, qty, int(final)),
            )
        for ts, loc, desc in o["events"]:
            conn.execute("INSERT INTO tracking_events (order_id, ts, location, description) VALUES (?,?,?,?)",
                         (o["id"], iso(ts), loc, desc))
    return True


# Child tables first so foreign keys are never violated.
DATA_TABLES = ["audit_log", "tickets", "pending_actions", "messages", "conversations", "refunds",
               "tracking_events", "order_items", "orders", "customers"]


def reset(conn: sqlite3.Connection) -> None:
    """Wipe business + conversation data and reseed. Sessions are kept (customer ids are stable),
    so signed-in demo users stay signed in."""
    for t in DATA_TABLES:
        conn.execute(f"DELETE FROM {t}")  # noqa: S608 — fixed table list
    seed(conn)
