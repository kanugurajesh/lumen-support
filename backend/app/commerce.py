"""Mock commerce backend: orders, refunds, tickets and the confirm-then-execute action pipeline.
Every read is scoped by customer_id, so a caller can never see or mutate another customer's data."""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import datetime
from typing import Any

from . import policies
from .db import audit, loads, now_iso, parse_dt, row_to_dict, utcnow

ORDER_ID_RE = re.compile(r"\b(?:LH[-\s]?)?(\d{4})\b", re.IGNORECASE)


def normalize_order_id(raw: str) -> str | None:
    """Accept 'LH-1042', 'lh1042', '#1042', '1042' -> 'LH-1042'."""
    if not raw:
        return None
    m = re.search(r"(?:LH[-\s#]?)?#?(\d{4})", raw.strip(), re.IGNORECASE)
    return f"LH-{m.group(1)}" if m else None


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3).upper()}"


# ---------------------------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------------------------
def get_customer(conn: sqlite3.Connection, customer_id: str) -> dict | None:
    return row_to_dict(conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone())


def get_order(conn: sqlite3.Connection, customer_id: str, order_id: str) -> dict | None:
    return row_to_dict(conn.execute("SELECT * FROM orders WHERE id=? AND customer_id=?", (order_id, customer_id)).fetchone())


def get_items(conn: sqlite3.Connection, order_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (order_id,))]


def get_events(conn: sqlite3.Connection, order_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT ts, location, description FROM tracking_events WHERE order_id=? ORDER BY ts", (order_id,))]


def list_orders(conn: sqlite3.Connection, customer_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM orders WHERE customer_id=? ORDER BY placed_at DESC", (customer_id,))]


def order_refunds(conn: sqlite3.Connection, order_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM refunds WHERE order_id=? ORDER BY created_at", (order_id,))]


def _date(v: str | None) -> str | None:
    dt = parse_dt(v)
    return dt.date().isoformat() if dt else None


def order_summary(conn: sqlite3.Connection, order: dict) -> dict[str, Any]:
    items = get_items(conn, order["id"])
    return {
        "order_id": order["id"],
        "status": policies.STATUS_LABELS.get(order["status"], order["status"]),
        "placed": _date(order["placed_at"]),
        "total": order["total"],
        "items": [f"{i['name']} x{i['quantity']}" for i in items],
    }


def order_detail(conn: sqlite3.Connection, order: dict, tier: str, now: datetime | None = None) -> dict[str, Any]:
    """Everything the agent needs to answer accurately about one order, including pre-computed eligibility
    so the model doesn't have to reason about dates itself."""
    now = now or utcnow()
    items = get_items(conn, order["id"])
    events = get_events(conn, order["id"])
    can_cancel, cancel_reason = policies.cancellation_eligibility(order)
    can_addr, addr_reason = policies.address_change_eligibility(order)
    stalled = policies.tracking_is_stalled(order, events[-1]["ts"] if events else None, now)
    refunds = order_refunds(conn, order["id"])
    detail: dict[str, Any] = {
        "order_id": order["id"],
        "status": policies.STATUS_LABELS.get(order["status"], order["status"]),
        "placed": _date(order["placed_at"]),
        "shipped": _date(order["shipped_at"]),
        "delivered": _date(order["delivered_at"]),
        "cancelled": _date(order["cancelled_at"]),
        "estimated_delivery": _date(order["estimated_delivery"]) if order["status"] not in ("delivered", "cancelled") else None,
        "carrier": order["carrier"],
        "tracking_number": order["tracking_number"],
        "shipping_method": order["shipping_method"].replace("_", " "),
        "shipping_cost": order["shipping_cost"],
        "subtotal": order["subtotal"],
        "total": order["total"],
        "payment_method": order["payment_method"],
        "ship_to": _format_address(loads(order["shipping_address"], {})),
        "items": [],
        "latest_tracking": [{"date": _date(e["ts"]), "location": e["location"], "event": e["description"]} for e in events[-4:]],
        "can_cancel": can_cancel,
        "can_change_address": can_addr,
    }
    if not can_cancel:
        detail["cancel_blocked_reason"] = cancel_reason
    if stalled:
        detail["tracking_alert"] = ("Tracking has not updated for more than 7 days. Per shipping policy, offer to open a "
                                    "carrier investigation ticket (create_support_ticket, category 'shipping').")
    for it in items:
        elig = policies.item_refund_eligibility(order, it, tier, "changed_mind", now)
        row = {"sku": it["sku"], "name": it["name"], "category": it["category"], "price": it["unit_price"],
               "quantity": it["quantity"], "final_sale": bool(it["final_sale"])}
        if it["refunded_quantity"]:
            row["refunded_quantity"] = it["refunded_quantity"]
        if order["status"] == "delivered":
            row["returnable"] = elig.eligible
            if not elig.eligible:
                row["not_returnable_because"] = elig.reason
            elif elig.window_ends:
                row["return_by"] = elig.window_ends.date().isoformat()
        detail["items"].append(row)
    if refunds:
        detail["refunds"] = [{"refund_id": r["id"], "amount": r["amount"], "status": r["status"].replace("_", " "),
                              "date": _date(r["created_at"])} for r in refunds]
    return {k: v for k, v in detail.items() if v is not None}


def _format_address(a: dict) -> str:
    parts = [a.get("name"), a.get("line1"), a.get("line2"), f"{a.get('city', '')}, {a.get('state', '')} {a.get('postal_code', '')}".strip(), a.get("country")]
    return ", ".join(p for p in parts if p)


# ---------------------------------------------------------------------------------------------
# Tickets & conversations
# ---------------------------------------------------------------------------------------------
def create_ticket(conn: sqlite3.Connection, *, customer_id: str, conversation_id: str | None, subject: str,
                  description: str, category: str, priority: str, related_action_id: str | None = None,
                  actor: str = "agent") -> dict:
    tid = new_id("TCK")
    ts = now_iso()
    conn.execute(
        """INSERT INTO tickets (id, customer_id, conversation_id, subject, description, category, priority, status,
           related_action_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (tid, customer_id, conversation_id, subject[:200], description[:4000], category, priority, "open",
         related_action_id, ts, ts),
    )
    audit(conn, actor, "ticket.create", tid, {"category": category, "priority": priority})
    return row_to_dict(conn.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone())  # type: ignore[return-value]


def escalate_conversation(conn: sqlite3.Connection, conversation_id: str, reason: str) -> None:
    conn.execute("UPDATE conversations SET status='human', escalation_reason=?, escalated_at=?, updated_at=? WHERE id=?",
                 (reason[:500], now_iso(), now_iso(), conversation_id))


def open_escalation_ticket(conn: sqlite3.Connection, conversation_id: str) -> dict | None:
    return row_to_dict(conn.execute(
        "SELECT * FROM tickets WHERE conversation_id=? AND category='escalation' AND status='open' ORDER BY created_at DESC LIMIT 1",
        (conversation_id,)).fetchone())


def add_message(conn: sqlite3.Connection, conversation_id: str, role: str, content: str | None, *,
                tool_calls: list | None = None, tool_call_id: str | None = None, name: str | None = None,
                metadata: dict | None = None) -> dict:
    cur = conn.execute(
        "INSERT INTO messages (conversation_id, role, content, tool_calls, tool_call_id, name, metadata, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (conversation_id, role, content, json.dumps(tool_calls) if tool_calls else None, tool_call_id, name,
         json.dumps(metadata) if metadata else None, now_iso()),
    )
    conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now_iso(), conversation_id))
    return row_to_dict(conn.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone())  # type: ignore[return-value]


# ---------------------------------------------------------------------------------------------
# Proposed actions (confirm-then-execute)
# ---------------------------------------------------------------------------------------------
def propose_action(conn: sqlite3.Connection, *, conversation_id: str, customer_id: str, type: str, order_id: str,
                   payload: dict, summary: str) -> dict:
    # Idempotent: an identical open proposal is reused (models sometimes call the same tool twice in a turn).
    for row in conn.execute("SELECT id, payload FROM pending_actions WHERE conversation_id=? AND type=? AND order_id=? "
                            "AND status='awaiting_confirmation'", (conversation_id, type, order_id)).fetchall():
        if loads(row["payload"], {}) == json.loads(json.dumps(payload)):
            return get_action(conn, row["id"])  # type: ignore[return-value]
    # Otherwise supersede earlier unconfirmed proposals for the same order/type so the customer can't double-submit.
    conn.execute(
        """UPDATE pending_actions SET status='expired', resolved_at=? WHERE conversation_id=? AND type=? AND order_id=?
           AND status='awaiting_confirmation'""", (now_iso(), conversation_id, type, order_id))
    aid = new_id("ACT")
    conn.execute(
        """INSERT INTO pending_actions (id, conversation_id, customer_id, type, order_id, payload, summary, status, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (aid, conversation_id, customer_id, type, order_id, json.dumps(payload), summary, "awaiting_confirmation", now_iso()),
    )
    audit(conn, "agent", "action.propose", aid, {"type": type, "order_id": order_id})
    return get_action(conn, aid)  # type: ignore[return-value]


def get_action(conn: sqlite3.Connection, action_id: str) -> dict | None:
    row = row_to_dict(conn.execute("SELECT * FROM pending_actions WHERE id=?", (action_id,)).fetchone())
    if row:
        row["payload"] = loads(row["payload"], {})
        row["result"] = loads(row["result"])
    return row


class ActionError(Exception):
    pass


def _resolve(conn, action_id: str, status: str, result: dict) -> None:
    conn.execute("UPDATE pending_actions SET status=?, result=?, resolved_at=? WHERE id=?",
                 (status, json.dumps(result), now_iso(), action_id))


def execute_action(conn: sqlite3.Connection, action: dict, *, refund_limit: float, actor: str,
                   now: datetime | None = None) -> dict:
    """Execute a customer-confirmed action. Policies are re-checked here because the world may have
    changed since the proposal (e.g. the order shipped in the meantime)."""
    now = now or utcnow()
    order = get_order(conn, action["customer_id"], action["order_id"])
    customer = get_customer(conn, action["customer_id"])
    if not order or not customer:
        raise ActionError("Order no longer available.")
    t = action["type"]
    if t == "cancel_order":
        ok, reason = policies.cancellation_eligibility(order)
        if not ok:
            result = {"outcome": "failed", "message": reason}
            _resolve(conn, action["id"], "failed", result)
            return result
        conn.execute("UPDATE orders SET status='cancelled', cancelled_at=? WHERE id=?", (now.isoformat(timespec="seconds"), order["id"]))
        conn.execute("INSERT INTO tracking_events (order_id, ts, location, description) VALUES (?,?,?,?)",
                     (order["id"], now.isoformat(timespec="seconds"), None, "Order cancelled by customer"))
        rid = new_id("RF")
        conn.execute("""INSERT INTO refunds (id, order_id, customer_id, amount, reason, items, status, created_at, resolved_at, resolved_by)
                        VALUES (?,?,?,?,?,?,?,?,?,?)""",
                     (rid, order["id"], order["customer_id"], order["total"], "order_cancelled", json.dumps([{"type": "full_order"}]),
                      "processed", now_iso(), now_iso(), actor))
        result = {"outcome": "executed", "message": f"Order {order['id']} was cancelled. A full refund of ${order['total']:.2f} "
                  f"was issued to {order['payment_method']} (5–7 business days to appear).", "refund_id": rid}
        _resolve(conn, action["id"], "executed", result)
        audit(conn, actor, "order.cancel", order["id"], {"action_id": action["id"], "refund_id": rid})
        return result

    if t == "refund":
        payload = action["payload"]
        reason = payload["reason"]
        items = {i["id"]: i for i in get_items(conn, order["id"])}
        lines, amount = [], 0.0
        for line in payload["items"]:
            it = items.get(line["item_id"])
            if not it:
                raise ActionError("Item no longer on order.")
            elig = policies.item_refund_eligibility(order, it, customer["tier"], reason, now)
            if not elig.eligible:
                result = {"outcome": "failed", "message": f"{it['name']}: {elig.reason}"}
                _resolve(conn, action["id"], "failed", result)
                return result
            lines.append({"item_id": it["id"], "sku": it["sku"], "name": it["name"], "quantity": elig.refundable_quantity,
                          "amount": elig.amount})
            amount += elig.amount
        shipping = float(payload.get("shipping_refund") or 0)
        if shipping:
            lines.append({"type": "shipping", "amount": shipping})
            amount += shipping
        amount = round(amount, 2)
        needs_approval = policies.requires_human_approval(amount, refund_limit)
        rid = new_id("RF")
        status = "pending_approval" if needs_approval else "processed"
        conn.execute("""INSERT INTO refunds (id, order_id, customer_id, amount, reason, items, status, created_at, resolved_at, resolved_by)
                        VALUES (?,?,?,?,?,?,?,?,?,?)""",
                     (rid, order["id"], order["customer_id"], amount, reason, json.dumps(lines), status, now_iso(),
                      None if needs_approval else now_iso(), None if needs_approval else actor))
        # Reserve the quantities immediately so the same items can't be submitted twice while under review.
        for line in lines:
            if "item_id" in line:
                conn.execute("UPDATE order_items SET refunded_quantity = refunded_quantity + ? WHERE id=?",
                             (line["quantity"], line["item_id"]))
        if needs_approval:
            ticket = create_ticket(conn, customer_id=order["customer_id"], conversation_id=action["conversation_id"],
                                   subject=f"Refund approval: ${amount:.2f} on {order['id']}",
                                   description=f"Customer-confirmed refund over the ${refund_limit:.0f} auto-approval limit.\n"
                                               f"Reason: {reason}\nItems: " + ", ".join(l.get("name", "shipping") for l in lines),
                                   category="refund_approval", priority="high", related_action_id=action["id"], actor=actor)
            result = {"outcome": "awaiting_approval", "refund_id": rid, "ticket_id": ticket["id"], "amount": amount,
                      "message": f"Refund {rid} of ${amount:.2f} was submitted. Because it is over ${refund_limit:.0f}, a support "
                                 f"specialist will review it within 1 business day."}
            _resolve(conn, action["id"], "awaiting_approval", result)
        else:
            result = {"outcome": "executed", "refund_id": rid, "amount": amount,
                      "message": f"Refund {rid} of ${amount:.2f} was issued to {order['payment_method']} "
                                 f"(5–7 business days to appear)."}
            _resolve(conn, action["id"], "executed", result)
        audit(conn, actor, "refund.create", rid, {"action_id": action["id"], "amount": amount, "status": status})
        return result

    if t == "change_address":
        ok, reason = policies.address_change_eligibility(order)
        if not ok:
            result = {"outcome": "failed", "message": reason}
            _resolve(conn, action["id"], "failed", result)
            return result
        conn.execute("UPDATE orders SET shipping_address=? WHERE id=?", (json.dumps(action["payload"]["address"]), order["id"]))
        result = {"outcome": "executed", "message": f"Shipping address for {order['id']} updated to "
                                                   f"{_format_address(action['payload']['address'])}."}
        _resolve(conn, action["id"], "executed", result)
        audit(conn, actor, "order.change_address", order["id"], {"action_id": action["id"]})
        return result

    raise ActionError(f"Unknown action type {t}")


def decide_refund_approval(conn: sqlite3.Connection, action: dict, *, approve: bool, staff_id: str, note: str = "") -> dict:
    refund_id = (action.get("result") or {}).get("refund_id")
    refund = row_to_dict(conn.execute("SELECT * FROM refunds WHERE id=?", (refund_id,)).fetchone()) if refund_id else None
    if not refund or refund["status"] != "pending_approval":
        raise ActionError("No refund awaiting approval for this action.")
    order = conn.execute("SELECT payment_method FROM orders WHERE id=?", (refund["order_id"],)).fetchone()
    if approve:
        conn.execute("UPDATE refunds SET status='processed', resolved_at=?, resolved_by=? WHERE id=?", (now_iso(), staff_id, refund_id))
        msg = (f"Refund {refund_id} of ${refund['amount']:.2f} was approved by a support specialist and issued to "
               f"{order['payment_method']} (5–7 business days to appear).")
        status = "executed"
    else:
        conn.execute("UPDATE refunds SET status='rejected', resolved_at=?, resolved_by=? WHERE id=?", (now_iso(), staff_id, refund_id))
        for line in loads(refund["items"], []):
            if "item_id" in line:  # release reserved quantities
                conn.execute("UPDATE order_items SET refunded_quantity = MAX(refunded_quantity - ?, 0) WHERE id=?",
                             (line["quantity"], line["item_id"]))
        msg = f"Refund {refund_id} was not approved by our support team." + (f" Note: {note}" if note else "")
        status = "rejected"
    result = {**(action.get("result") or {}), "outcome": status, "message": msg, "reviewed_by": staff_id}
    _resolve(conn, action["id"], status, result)
    conn.execute("UPDATE tickets SET status='resolved', updated_at=? WHERE related_action_id=? AND status='open'", (now_iso(), action["id"]))
    audit(conn, staff_id, "refund.approve" if approve else "refund.reject", refund_id, {"note": note})
    return result
