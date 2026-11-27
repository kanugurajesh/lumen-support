"""Agent tools. Each tool = pydantic argument model (validation + JSON schema for the LLM) + handler.

Safety properties:
- Handlers receive the *authenticated* customer via ToolContext; the model cannot choose whose data it touches.
- State-changing tools never mutate orders. They validate eligibility and create a proposal the customer
  must confirm in the UI (see commerce.execute_action).
- Invalid arguments are returned to the model as structured errors so it can self-correct.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import commerce, guardrails, policies
from .config import Settings
from .rag import Hit, Retriever


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    customer: dict
    conversation_id: str
    settings: Settings
    retriever: Retriever
    # Collected side effects the agent loop surfaces to the UI:
    sources: list[Hit] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    escalation: dict | None = None
    tickets: list[dict] = field(default_factory=list)
    # Everything the customer has written in this conversation (redacted). Used to corroborate claims the
    # model makes on the customer's behalf, e.g. that an item arrived damaged.
    customer_said: str = ""


@dataclass
class ToolResult:
    data: dict[str, Any]
    label: str            # short human-readable activity label for the UI
    ok: bool = True


# ---------------------------------------------------------------------------------------------
# Argument models
# ---------------------------------------------------------------------------------------------
class OrderRef(BaseModel):
    order_id: str = Field(description="Order number, e.g. LH-1042")

    @field_validator("order_id")
    @classmethod
    def _norm(cls, v: str) -> str:
        norm = commerce.normalize_order_id(v)
        if not norm:
            raise ValueError("order_id must look like LH-1234")
        return norm


class SearchArgs(BaseModel):
    query: str = Field(min_length=2, max_length=300, description="What to look up in the help center, in plain words")


class ListOrdersArgs(BaseModel):
    status: Literal["any", "open", "delivered", "cancelled"] = Field(
        "any", description="'open' = not yet delivered or cancelled")


class CancelArgs(OrderRef):
    reason: str = Field("customer request", max_length=300, description="Why the customer wants to cancel")


class RefundArgs(OrderRef):
    reason: Literal["changed_mind", "damaged_or_defective", "wrong_item", "not_as_described", "too_late", "other"] = Field(
        description="Use damaged_or_defective / wrong_item only if the customer said so")
    items: list[str] | None = Field(
        None, description="SKUs or product names to refund. Omit to refund every eligible item in the order.")


class AddressArgs(OrderRef):
    line1: str = Field(min_length=3, max_length=120, description="Street address")
    line2: str = Field("", max_length=120, description="Apartment, suite, unit (optional)")
    city: str = Field(min_length=2, max_length=80)
    state: str = Field(min_length=2, max_length=40, description="State/province code, e.g. CA")
    postal_code: str = Field(min_length=3, max_length=12)
    country: Literal["US"] = Field("US", description="Address changes are supported for US addresses only")


class TicketArgs(BaseModel):
    subject: str = Field(min_length=4, max_length=150)
    description: str = Field(min_length=10, max_length=3000, description="All relevant details incl. order number")
    category: Literal["warranty", "shipping", "billing", "account", "product", "general"] = "general"
    priority: Literal["low", "normal", "high"] = "normal"


class EscalateArgs(BaseModel):
    reason: str = Field(min_length=3, max_length=300, description="Why a human is needed")
    summary: str = Field("", max_length=1500, description="Short summary of the issue and what was tried, for the human agent")
    priority: Literal["normal", "high", "urgent"] = "normal"


# ---------------------------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------------------------
CONFIRM_NEXT_STEP = ("In one or two sentences, say what will happen (amount, items) and ask the customer to check the "
                     "details below your message and press the confirm button if they're happy.")


def _not_found(order_id: str) -> ToolResult:
    return ToolResult({"error": "order_not_found",
                       "message": f"No order {order_id} exists on this customer's account. Ask them to double-check the "
                                  f"number, or call list_my_orders."}, f"Order {order_id} not found", ok=False)


def search_knowledge_base(ctx: ToolContext, a: SearchArgs) -> ToolResult:
    hits = ctx.retriever.search(a.query, k=3)
    known = {h.chunk.id for h in ctx.sources}
    results = []
    for h in hits:
        if h.chunk.id not in known:
            ctx.sources.append(h)
            known.add(h.chunk.id)
        ref = next(i for i, s in enumerate(ctx.sources, 1) if s.chunk.id == h.chunk.id)
        results.append({"ref": ref, "article": f"{h.chunk.doc_title} > {h.chunk.section}", "text": h.chunk.body})
    if not results:
        return ToolResult({"results": [], "note": "No help-center article covers this. Do not guess; offer a support ticket."},
                          f'Searched help center: "{a.query}" (no match)')
    return ToolResult({"results": results, "note": "Cite as [ref]."}, f'Searched help center: "{a.query}"')


def list_my_orders(ctx: ToolContext, a: ListOrdersArgs) -> ToolResult:
    orders = commerce.list_orders(ctx.conn, ctx.customer["id"])
    if a.status == "open":
        orders = [o for o in orders if o["status"] not in ("delivered", "cancelled")]
    elif a.status in ("delivered", "cancelled"):
        orders = [o for o in orders if o["status"] == a.status]
    return ToolResult({"orders": [commerce.order_summary(ctx.conn, o) for o in orders]}, f"Listed your orders ({len(orders)})")


def get_order_details(ctx: ToolContext, a: OrderRef) -> ToolResult:
    order = commerce.get_order(ctx.conn, ctx.customer["id"], a.order_id)
    if not order:
        return _not_found(a.order_id)
    return ToolResult(commerce.order_detail(ctx.conn, order, ctx.customer["tier"]), f"Looked up order {a.order_id}")


def _track(ctx: ToolContext, action: dict) -> None:
    if not any(a["id"] == action["id"] for a in ctx.actions):  # a reused proposal is shown once
        ctx.actions.append(_action_payload_for_ui(action))


def _action_payload_for_ui(action: dict) -> dict:
    return {k: action[k] for k in ("id", "type", "order_id", "summary", "status")} | {"details": action["payload"].get("display")}


def cancel_order(ctx: ToolContext, a: CancelArgs) -> ToolResult:
    order = commerce.get_order(ctx.conn, ctx.customer["id"], a.order_id)
    if not order:
        return _not_found(a.order_id)
    ok, reason = policies.cancellation_eligibility(order)
    if not ok:
        return ToolResult({"eligible": False, "reason": reason, "order_status": policies.STATUS_LABELS[order["status"]]},
                          f"Checked cancellation for {a.order_id}: not eligible", ok=True)
    items = commerce.get_items(ctx.conn, order["id"])
    display = {"Order": order["id"], "Items": ", ".join(f"{i['name']} x{i['quantity']}" for i in items),
               "Refund": f"${order['total']:.2f} to {order['payment_method']}"}
    action = commerce.propose_action(ctx.conn, conversation_id=ctx.conversation_id, customer_id=ctx.customer["id"],
                                     type="cancel_order", order_id=order["id"], payload={"reason": a.reason, "display": display},
                                     summary=f"Cancel order {order['id']} and refund ${order['total']:.2f}")
    _track(ctx, action)
    return ToolResult({"status": "awaiting_customer_confirmation", "summary": action["summary"],
                       "next_step": CONFIRM_NEXT_STEP + " Nothing has been cancelled yet."},
                      f"Prepared cancellation of {order['id']} for your confirmation")


def _match_items(items: list[dict], wanted: list[str]) -> tuple[list[dict], list[str]]:
    matched, unmatched = [], []
    for w in wanted:
        wl = w.strip().lower()
        hit = next((i for i in items if i["sku"].lower() == wl), None) or \
              next((i for i in items if wl and (wl in i["name"].lower() or i["name"].lower() in wl)), None)
        if hit is None:  # token overlap fallback: "the lamp" -> "Aura Smart Lamp"
            words = {t for t in wl.replace("-", " ").split() if len(t) > 2 and t not in {"the", "and", "set"}}
            scored = [(len(words & set(i["name"].lower().replace("(", " ").replace(")", " ").split())), i) for i in items]
            scored = [s for s in scored if s[0] > 0]
            if scored:
                scored.sort(key=lambda s: -s[0])
                if len(scored) == 1 or scored[0][0] > scored[1][0]:
                    hit = scored[0][1]
        if hit is None:
            unmatched.append(w)
        elif hit not in matched:
            matched.append(hit)
    return matched, unmatched


def request_refund(ctx: ToolContext, a: RefundArgs) -> ToolResult:
    order = commerce.get_order(ctx.conn, ctx.customer["id"], a.order_id)
    if not order:
        return _not_found(a.order_id)
    # Damage/wrong-item reasons unlock Final Sale items, longer windows and shipping refunds, so they must be
    # backed by what the customer actually said, not inferred by the model.
    if a.reason == "damaged_or_defective" and not guardrails.DAMAGE_RE.search(ctx.customer_said):
        return ToolResult({"error": "reason_not_supported", "message": "The customer has not said the item is damaged or "
                           "defective. Use reason 'changed_mind' (or the reason they gave), or ask them."},
                          "Refund reason needs confirming", ok=False)
    if a.reason == "wrong_item" and not guardrails.WRONG_ITEM_RE.search(ctx.customer_said):
        return ToolResult({"error": "reason_not_supported", "message": "The customer has not said they received the wrong "
                           "item (ordering the wrong size themselves is 'changed_mind'). Use the reason they gave."},
                          "Refund reason needs confirming", ok=False)
    items = commerce.get_items(ctx.conn, order["id"])
    if a.items:
        selected, unmatched = _match_items(items, a.items)
        if unmatched:
            return ToolResult({"error": "unknown_items", "unmatched": unmatched,
                               "items_on_order": [{"sku": i["sku"], "name": i["name"]} for i in items]},
                              f"Couldn't match items on {order['id']}", ok=False)
    else:
        selected = items
    now = commerce.utcnow()
    evaluated = [policies.item_refund_eligibility(order, it, ctx.customer["tier"], a.reason, now) for it in selected]
    eligible = [e for e in evaluated if e.eligible]
    ineligible = [e for e in evaluated if not e.eligible]
    if not eligible:
        return ToolResult({"eligible": False, "items": [e.to_public() for e in evaluated],
                           "next_step": "Explain why using the reasons above. Do not promise a refund."},
                          f"Checked refund eligibility for {order['id']}: not eligible")
    shipping_refund = 0.0
    if a.reason in policies.DAMAGE_REASONS and order["shipping_cost"] > 0:
        prior = commerce.order_refunds(ctx.conn, order["id"])
        if not any('"shipping"' in (r["items"] or "") and r["status"] != "rejected" for r in prior):
            shipping_refund = float(order["shipping_cost"])
    amount = round(sum(e.amount for e in eligible) + shipping_refund, 2)
    needs_approval = policies.requires_human_approval(amount, ctx.settings.refund_auto_approve_limit)
    display = {"Order": order["id"], "Items": ", ".join(e.name for e in eligible),
               "Reason": a.reason.replace("_", " "), "Refund": f"${amount:.2f} to {order['payment_method']}"}
    if shipping_refund:
        display["Includes"] = f"${shipping_refund:.2f} original shipping"
    if needs_approval:
        display["Review"] = f"Over ${ctx.settings.refund_auto_approve_limit:.0f}: a specialist approves within 1 business day"
    action = commerce.propose_action(
        ctx.conn, conversation_id=ctx.conversation_id, customer_id=ctx.customer["id"], type="refund", order_id=order["id"],
        payload={"reason": a.reason, "items": [{"item_id": e.item_id} for e in eligible], "shipping_refund": shipping_refund,
                 "amount": amount, "display": display},
        summary=f"Refund ${amount:.2f} for {len(eligible)} item(s) on {order['id']}")
    _track(ctx, action)
    data: dict[str, Any] = {"status": "awaiting_customer_confirmation", "summary": action["summary"],
                            "refund_items": [e.to_public() for e in eligible], "requires_specialist_review": needs_approval,
                            "next_step": CONFIRM_NEXT_STEP + " No refund has been issued yet." +
                                         (" Mention that refunds over $500 are reviewed by a specialist within 1 business day."
                                          if needs_approval else "")}
    if ineligible:
        data["excluded_items"] = [e.to_public() for e in ineligible]
    return ToolResult(data, f"Prepared refund of ${amount:.2f} on {order['id']} for your confirmation")


def change_shipping_address(ctx: ToolContext, a: AddressArgs) -> ToolResult:
    order = commerce.get_order(ctx.conn, ctx.customer["id"], a.order_id)
    if not order:
        return _not_found(a.order_id)
    ok, reason = policies.address_change_eligibility(order)
    if not ok:
        return ToolResult({"eligible": False, "reason": reason}, f"Checked address change for {a.order_id}: not eligible")
    if a.country == "US" and not (len(a.postal_code) == 5 and a.postal_code.isdigit()):
        return ToolResult({"error": "invalid_postal_code", "message": "US ZIP codes must be 5 digits. Ask the customer."},
                          "Address validation failed", ok=False)
    address = {"name": ctx.customer["name"], "line1": a.line1, "line2": a.line2, "city": a.city, "state": a.state.upper(),
               "postal_code": a.postal_code, "country": a.country}
    display = {"Order": order["id"], "New address": commerce._format_address(address)}
    action = commerce.propose_action(ctx.conn, conversation_id=ctx.conversation_id, customer_id=ctx.customer["id"],
                                     type="change_address", order_id=order["id"], payload={"address": address, "display": display},
                                     summary=f"Change shipping address for {order['id']}")
    _track(ctx, action)
    return ToolResult({"status": "awaiting_customer_confirmation", "summary": action["summary"],
                       "next_step": CONFIRM_NEXT_STEP + " The address has not been changed yet."},
                      f"Prepared address change for {order['id']}")


MAX_TICKETS_PER_CONVERSATION = 3


def create_support_ticket(ctx: ToolContext, a: TicketArgs) -> ToolResult:
    existing = ctx.conn.execute("SELECT COUNT(*) FROM tickets WHERE conversation_id=? AND category NOT IN ('escalation','refund_approval')",
                                (ctx.conversation_id,)).fetchone()[0]
    if existing >= MAX_TICKETS_PER_CONVERSATION:
        return ToolResult({"error": "ticket_limit", "message": "Several tickets already exist for this conversation; "
                                                               "offer to connect the customer to a human instead."},
                          "Ticket limit reached", ok=False)
    t = commerce.create_ticket(ctx.conn, customer_id=ctx.customer["id"], conversation_id=ctx.conversation_id,
                               subject=a.subject, description=a.description, category=a.category, priority=a.priority)
    ctx.tickets.append({"id": t["id"], "subject": t["subject"], "category": t["category"]})
    return ToolResult({"ticket_id": t["id"], "status": "open", "expected_response": "1–2 business days"},
                      f"Opened ticket {t['id']}")


def escalate_to_human(ctx: ToolContext, a: EscalateArgs) -> ToolResult:
    existing = commerce.open_escalation_ticket(ctx.conn, ctx.conversation_id)
    if existing:
        ticket = existing
    else:
        description = a.summary.strip()
        if len(description) < 60:  # small models often skip the summary; give the specialist the customer's own words
            recent = [l for l in ctx.customer_said.splitlines() if l.strip()][-3:]
            description = (description + "\n\n" if description else "") + "Customer said:\n" + "\n".join(f"- {l[:300]}" for l in recent)
        ticket = commerce.create_ticket(ctx.conn, customer_id=ctx.customer["id"], conversation_id=ctx.conversation_id,
                                        subject=f"Escalation: {a.reason}"[:150],
                                        description=description, category="escalation", priority=a.priority)
    commerce.escalate_conversation(ctx.conn, ctx.conversation_id, a.reason)
    ctx.escalation = {"ticket_id": ticket["id"], "reason": a.reason}
    return ToolResult({"status": "handed_off", "ticket_id": ticket["id"],
                       "next_step": "Tell the customer a human specialist will reply in this chat (Mon–Sat 8am–8pm ET; "
                                    "otherwise queued). Do not try to resolve further."},
                      "Connected you with a human specialist")


# ---------------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------------
@dataclass
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    handler: Callable[[ToolContext, Any], ToolResult]
    mutating: bool = False

    def schema(self) -> dict:
        s = self.args.model_json_schema()
        props = {}
        for k, v in s.get("properties", {}).items():
            v = {kk: vv for kk, vv in v.items() if kk not in ("title", "default")}
            if "anyOf" in v:  # Optional[list[str]] -> plain array for small models
                non_null = [x for x in v.pop("anyOf") if x.get("type") != "null"]
                v.update(non_null[0] if non_null else {})
            props[k] = v
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": {"type": "object", "properties": props,
                                                                "required": s.get("required", [])}}}


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("search_knowledge_base", "Search Lumen Home help-center articles (returns, refunds, shipping, warranty, payments, "
         "rewards, account). Use for any policy question not already answered by the provided excerpts.", SearchArgs,
         search_knowledge_base),
    Tool("list_my_orders", "List the signed-in customer's orders with status, date, total and items.", ListOrdersArgs, list_my_orders),
    Tool("get_order_details", "Get full details of one of the customer's orders: status, items, tracking events, delivery "
         "dates, whether it can be cancelled, and which items are returnable.", OrderRef, get_order_details),
    Tool("cancel_order", "Start cancelling an order (only possible before it ships). Creates a confirmation card; the "
         "customer must confirm.", CancelArgs, cancel_order, mutating=True),
    Tool("request_refund", "Start a refund/return for items in a delivered order. Checks eligibility and creates a "
         "confirmation card; the customer must confirm.", RefundArgs, request_refund, mutating=True),
    Tool("change_shipping_address", "Start changing the shipping address of an order that has not shipped yet. Creates a "
         "confirmation card.", AddressArgs, change_shipping_address, mutating=True),
    Tool("create_support_ticket", "Open a follow-up ticket for issues that need a specialist later (warranty claims, "
         "carrier investigations, price adjustments, account deletion).", TicketArgs, create_support_ticket),
    Tool("escalate_to_human", "Hand this conversation to a human support specialist now. Use when the customer asks for a "
         "person, is very upset, reports a safety issue, or the problem can't be solved with the other tools.",
         EscalateArgs, escalate_to_human),
]}


def openai_tool_schemas() -> list[dict]:
    return [t.schema() for t in TOOLS.values()]


def run_tool(ctx: ToolContext, name: str, raw_args: dict[str, Any]) -> ToolResult:
    tool = TOOLS.get(name)
    if tool is None:
        return ToolResult({"error": "unknown_tool", "message": f"There is no tool named {name}. Available: {', '.join(TOOLS)}"},
                          f"Unknown tool {name}", ok=False)
    try:
        args = tool.args.model_validate(raw_args)
    except ValidationError as e:
        problems = [f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}" for err in e.errors()]
        return ToolResult({"error": "invalid_arguments", "problems": problems,
                           "message": "Fix the arguments and call the tool again, or ask the customer for the missing detail."},
                          f"{name}: invalid arguments", ok=False)
    return tool.handler(ctx, args)
