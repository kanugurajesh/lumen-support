from datetime import timedelta

from app import policies
from app.db import iso, utcnow

NOW = utcnow()


def order(status="delivered", delivered_days_ago=5):
    return {"status": status, "delivered_at": iso(NOW - timedelta(days=delivered_days_ago)) if status == "delivered" else None}


def item(category="decor", final_sale=False, qty=1, refunded=0, price=50.0):
    return {"id": 1, "sku": "X", "name": "Thing", "category": category, "unit_price": price, "quantity": qty,
            "final_sale": int(final_sale), "refunded_quantity": refunded}


def test_standard_window():
    assert policies.item_refund_eligibility(order(delivered_days_ago=29), item(), "member", "changed_mind", NOW).eligible
    e = policies.item_refund_eligibility(order(delivered_days_ago=31), item(), "member", "changed_mind", NOW)
    assert not e.eligible and "30 days" in e.reason


def test_electronics_window_is_15_days():
    assert policies.item_refund_eligibility(order(delivered_days_ago=14), item("electronics"), "member", "changed_mind", NOW).eligible
    assert not policies.item_refund_eligibility(order(delivered_days_ago=16), item("electronics"), "member", "changed_mind", NOW).eligible


def test_gold_gets_45_days_but_not_on_electronics():
    assert policies.item_refund_eligibility(order(delivered_days_ago=40), item(), "gold", "changed_mind", NOW).eligible
    assert not policies.item_refund_eligibility(order(delivered_days_ago=40), item("electronics"), "gold", "changed_mind", NOW).eligible


def test_damaged_electronics_get_30_days():
    assert policies.item_refund_eligibility(order(delivered_days_ago=20), item("electronics"), "member", "damaged_or_defective", NOW).eligible


def test_final_sale_only_if_damaged():
    assert not policies.item_refund_eligibility(order(), item(final_sale=True), "member", "changed_mind", NOW).eligible
    assert policies.item_refund_eligibility(order(), item(final_sale=True), "member", "damaged_or_defective", NOW).eligible
    assert policies.item_refund_eligibility(order(), item(final_sale=True), "member", "wrong_item", NOW).eligible


def test_not_delivered_or_already_refunded():
    assert not policies.item_refund_eligibility(order("shipped"), item(), "member", "changed_mind", NOW).eligible
    e = policies.item_refund_eligibility(order(), item(refunded=1), "member", "changed_mind", NOW)
    assert not e.eligible and "already" in e.reason


def test_amount_uses_remaining_quantity():
    e = policies.item_refund_eligibility(order(), item(qty=3, refunded=1, price=10), "member", "changed_mind", NOW)
    assert e.eligible and e.amount == 20.0 and e.refundable_quantity == 2


def test_cancellation_rules():
    for s in ("pending", "processing"):
        assert policies.cancellation_eligibility({"status": s})[0]
    for s in ("shipped", "out_for_delivery", "delivered", "cancelled"):
        ok, reason = policies.cancellation_eligibility({"status": s})
        assert not ok and reason


def test_address_change_rules():
    assert policies.address_change_eligibility({"status": "processing"})[0]
    assert not policies.address_change_eligibility({"status": "shipped"})[0]


def test_stalled_tracking():
    o = {"status": "shipped"}
    assert policies.tracking_is_stalled(o, iso(NOW - timedelta(days=9)), NOW)
    assert not policies.tracking_is_stalled(o, iso(NOW - timedelta(days=2)), NOW)
    assert not policies.tracking_is_stalled({"status": "delivered"}, iso(NOW - timedelta(days=30)), NOW)


def test_approval_threshold():
    assert policies.requires_human_approval(500.01, 500)
    assert not policies.requires_human_approval(500, 500)
