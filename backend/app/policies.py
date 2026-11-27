"""Business rules, enforced in code. These are the source of truth; the knowledge base articles
describe the same rules to customers. Pure functions: easy to unit test, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .db import parse_dt

STANDARD_WINDOW_DAYS = 30
ELECTRONICS_WINDOW_DAYS = 15
GOLD_WINDOW_DAYS = 45            # gold tier, non-electronics
DAMAGE_REPORT_WINDOW_DAYS = 30

CANCELLABLE_STATUSES = {"pending", "processing"}
ADDRESS_CHANGEABLE_STATUSES = {"pending", "processing"}
DAMAGE_REASONS = {"damaged_or_defective", "wrong_item"}
REFUND_REASONS = ["changed_mind", "damaged_or_defective", "wrong_item", "not_as_described", "too_late", "other"]

STALLED_TRACKING_DAYS = 7

STATUS_LABELS = {
    "pending": "Pending",
    "processing": "Processing",
    "shipped": "Shipped",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "cancelled": "Cancelled",
}


def return_window_days(category: str, tier: str, reason: str) -> int:
    if category == "electronics":
        base = ELECTRONICS_WINDOW_DAYS
    elif tier == "gold":
        base = GOLD_WINDOW_DAYS
    else:
        base = STANDARD_WINDOW_DAYS
    if reason in DAMAGE_REASONS:
        return max(base, DAMAGE_REPORT_WINDOW_DAYS)
    return base


@dataclass
class ItemEligibility:
    item_id: int
    sku: str
    name: str
    category: str
    unit_price: float
    refundable_quantity: int
    amount: float
    eligible: bool
    reason: str | None
    window_ends: datetime | None

    def to_public(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "name": self.name,
            "refundable_amount": round(self.amount, 2) if self.eligible else 0.0,
            "eligible": self.eligible,
            "reason_if_not": self.reason,
            "return_window_ends": self.window_ends.date().isoformat() if self.window_ends else None,
        }


def item_refund_eligibility(order: dict, item: dict, tier: str, reason: str, now: datetime) -> ItemEligibility:
    remaining = int(item["quantity"]) - int(item["refunded_quantity"])
    base = dict(item_id=item["id"], sku=item["sku"], name=item["name"], category=item["category"],
                unit_price=float(item["unit_price"]), refundable_quantity=max(remaining, 0),
                amount=round(float(item["unit_price"]) * max(remaining, 0), 2))
    delivered_at = parse_dt(order.get("delivered_at"))

    if order["status"] == "cancelled":
        return ItemEligibility(**base, eligible=False, reason="Order was cancelled (already refunded in full).", window_ends=None)
    if order["status"] != "delivered" or delivered_at is None:
        return ItemEligibility(**base, eligible=False,
                               reason=f"Order has not been delivered yet (status: {STATUS_LABELS.get(order['status'], order['status'])}).",
                               window_ends=None)
    if remaining <= 0:
        return ItemEligibility(**base, eligible=False, reason="Item has already been refunded.", window_ends=None)

    window = return_window_days(item["category"], tier, reason)
    window_ends = delivered_at + timedelta(days=window)
    if item["final_sale"] and reason not in DAMAGE_REASONS:
        return ItemEligibility(**base, eligible=False,
                               reason="Final Sale item: only refundable if it arrived damaged, defective or was the wrong item.",
                               window_ends=window_ends)
    if now > window_ends:
        return ItemEligibility(**base, eligible=False,
                               reason=f"Return window of {window} days ended on {window_ends.date().isoformat()}.",
                               window_ends=window_ends)
    return ItemEligibility(**base, eligible=True, reason=None, window_ends=window_ends)


def cancellation_eligibility(order: dict) -> tuple[bool, str | None]:
    status = order["status"]
    if status in CANCELLABLE_STATUSES:
        return True, None
    if status == "cancelled":
        return False, "This order is already cancelled."
    if status in ("shipped", "out_for_delivery"):
        return False, ("The order has already shipped, so it can no longer be cancelled. The customer can refuse the "
                       "delivery or request a return after it arrives.")
    if status == "delivered":
        return False, "The order has been delivered, so it cannot be cancelled. A return/refund can be requested instead."
    return False, f"Orders with status '{status}' cannot be cancelled."


def address_change_eligibility(order: dict) -> tuple[bool, str | None]:
    if order["status"] in ADDRESS_CHANGEABLE_STATUSES:
        return True, None
    if order["status"] == "cancelled":
        return False, "This order is cancelled."
    return False, ("The order has already left our warehouse, so we can no longer change its address. The customer may be "
                   "able to redirect it on the carrier's website.")


def tracking_is_stalled(order: dict, last_event_ts: str | None, now: datetime) -> bool:
    if order["status"] not in ("shipped", "out_for_delivery"):
        return False
    last = parse_dt(last_event_ts)
    return bool(last and (now - last) > timedelta(days=STALLED_TRACKING_DAYS))


def requires_human_approval(amount: float, limit: float) -> bool:
    return amount > limit
