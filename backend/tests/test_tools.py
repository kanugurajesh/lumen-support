import json
import uuid

import pytest

from app import commerce, db
from app.config import Settings
from app.rag import Retriever, load_chunks
from app.tools import TOOLS, ToolContext, openai_tool_schemas, run_tool


@pytest.fixture
def ctx_for(conn, settings):
    retriever = Retriever(settings, load_chunks(settings.kb_dir))

    def make(customer_id="cus_maya"):
        cid = str(uuid.uuid4())
        conn.execute("INSERT INTO conversations (id, customer_id, created_at, updated_at) VALUES (?,?,?,?)",
                     (cid, customer_id, db.now_iso(), db.now_iso()))
        return ToolContext(conn=conn, customer=commerce.get_customer(conn, customer_id), conversation_id=cid,
                           settings=settings, retriever=retriever)
    return make


def test_schemas_are_valid_openai_tools():
    schemas = openai_tool_schemas()
    assert {s["function"]["name"] for s in schemas} == set(TOOLS)
    for s in schemas:
        params = s["function"]["parameters"]
        assert params["type"] == "object"
        json.dumps(s)  # serialisable
        for p in params["properties"].values():
            assert "anyOf" not in p


def test_customer_cannot_see_other_customers_orders(ctx_for):
    ctx = ctx_for("cus_maya")
    r = run_tool(ctx, "get_order_details", {"order_id": "LH-1061"})  # James's sofa
    assert not r.ok and r.data["error"] == "order_not_found"
    r = run_tool(ctx, "cancel_order", {"order_id": "LH-1063"})  # James's pending order
    assert r.data["error"] == "order_not_found"
    assert not ctx.actions


def test_order_details_normalises_id_and_includes_eligibility(ctx_for):
    r = run_tool(ctx_for(), "get_order_details", {"order_id": "#1031"})
    assert r.ok and r.data["order_id"] == "LH-1031" and r.data["status"] == "Delivered"
    by_sku = {i["sku"]: i for i in r.data["items"]}
    assert by_sku["DEC-CVS-03"]["returnable"] is False  # final sale
    assert by_sku["ELE-ASL-01"]["returnable"] is True   # electronics, 10 days ago
    assert r.data["can_cancel"] is False


def test_stalled_tracking_alert(ctx_for):
    r = run_tool(ctx_for("cus_sofia"), "get_order_details", {"order_id": "LH-1078"})
    assert "tracking_alert" in r.data


def test_cancel_shipped_order_is_refused_without_action(ctx_for):
    ctx = ctx_for()
    r = run_tool(ctx, "cancel_order", {"order_id": "LH-1042", "reason": "changed mind"})
    assert r.data["eligible"] is False and "shipped" in r.data["reason"]
    assert ctx.actions == []


def test_cancel_processing_order_creates_proposal_only(ctx_for, conn):
    ctx = ctx_for()
    r = run_tool(ctx, "cancel_order", {"order_id": "LH-1050", "reason": "wrong size"})
    assert r.data["status"] == "awaiting_customer_confirmation"
    assert len(ctx.actions) == 1
    assert conn.execute("SELECT status FROM orders WHERE id='LH-1050'").fetchone()[0] == "processing"  # not mutated


def test_reproposal_expires_previous(ctx_for, conn):
    ctx = ctx_for()
    run_tool(ctx, "cancel_order", {"order_id": "LH-1050", "reason": "wrong size"})
    run_tool(ctx, "cancel_order", {"order_id": "LH-1050", "reason": "found it cheaper"})  # different request -> supersedes
    run_tool(ctx, "cancel_order", {"order_id": "LH-1050", "reason": "found it cheaper"})  # identical -> reused
    statuses = [r[0] for r in conn.execute("SELECT status FROM pending_actions WHERE order_id='LH-1050' ORDER BY created_at")]
    assert sorted(statuses) == ["awaiting_confirmation", "expired"]


def test_refund_excludes_final_sale_and_reports_it(ctx_for):
    ctx = ctx_for()
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1031", "reason": "changed_mind"})
    assert r.data["status"] == "awaiting_customer_confirmation"
    assert {i["sku"] for i in r.data["refund_items"]} == {"ELE-ASL-01", "KIT-SDS-12"}
    assert [i["sku"] for i in r.data["excluded_items"]] == ["DEC-CVS-03"]
    assert ctx.actions[0]["summary"].startswith("Refund $268.00")


def test_refund_item_matching_by_name(ctx_for):
    ctx = ctx_for()
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1031", "reason": "changed_mind", "items": ["the smart lamp"]})
    assert [i["sku"] for i in r.data["refund_items"]] == ["ELE-ASL-01"]
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1031", "reason": "changed_mind", "items": ["toaster"]})
    assert r.data["error"] == "unknown_items"


def test_damaged_final_sale_refund_includes_shipping(ctx_for):
    ctx = ctx_for("cus_james")
    ctx.customer_said = "The rug from LH-1020 arrived torn and stained"
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1020", "reason": "damaged_or_defective", "items": ["rug"]})
    assert r.data["status"] == "awaiting_customer_confirmation"  # final sale but damaged
    # LH-1020 shipped free (subtotal >= $75), so nothing extra to refund
    assert ctx.actions[0]["summary"].startswith("Refund $140.00")


def test_refund_out_of_window(ctx_for):
    r = run_tool(ctx_for(), "request_refund", {"order_id": "LH-0998", "reason": "changed_mind"})
    assert r.data["eligible"] is False


def test_large_refund_flagged_for_review(ctx_for):
    r = run_tool(ctx_for("cus_james"), "request_refund", {"order_id": "LH-1061", "reason": "changed_mind"})
    assert r.data["requires_specialist_review"] is True


def test_invalid_arguments_returned_to_model(ctx_for):
    r = run_tool(ctx_for(), "request_refund", {"order_id": "LH-1031", "reason": "because"})
    assert not r.ok and r.data["error"] == "invalid_arguments"
    r = run_tool(ctx_for(), "get_order_details", {})
    assert r.data["error"] == "invalid_arguments"
    r = run_tool(ctx_for(), "drop_tables", {})
    assert r.data["error"] == "unknown_tool"


def test_address_change_validation(ctx_for):
    ctx = ctx_for()
    base = {"order_id": "LH-1050", "line1": "1 Main St", "city": "Seattle", "state": "wa", "postal_code": "9810"}
    assert run_tool(ctx, "change_shipping_address", base).data["error"] == "invalid_postal_code"
    r = run_tool(ctx, "change_shipping_address", {**base, "postal_code": "98101"})
    assert r.data["status"] == "awaiting_customer_confirmation"
    r = run_tool(ctx, "change_shipping_address", {**base, "order_id": "LH-1042", "postal_code": "98101"})
    assert r.data["eligible"] is False


def test_ticket_limit(ctx_for):
    ctx = ctx_for()
    args = {"subject": "Warranty claim", "description": "Lamp flickers after two weeks of use", "category": "warranty"}
    for _ in range(3):
        assert run_tool(ctx, "create_support_ticket", args).ok
    assert run_tool(ctx, "create_support_ticket", args).data["error"] == "ticket_limit"


def test_execute_cancel_and_refund(conn, ctx_for):
    ctx = ctx_for()
    run_tool(ctx, "cancel_order", {"order_id": "LH-1050"})
    action = commerce.get_action(conn, ctx.actions[0]["id"])
    result = commerce.execute_action(conn, action, refund_limit=500, actor="test")
    assert result["outcome"] == "executed"
    assert conn.execute("SELECT status FROM orders WHERE id='LH-1050'").fetchone()[0] == "cancelled"

    run_tool(ctx, "request_refund", {"order_id": "LH-1031", "reason": "changed_mind", "items": ["ELE-ASL-01"]})
    action = commerce.get_action(conn, ctx.actions[-1]["id"])
    result = commerce.execute_action(conn, action, refund_limit=500, actor="test")
    assert result["outcome"] == "executed" and result["amount"] == 149.0
    # Can't refund the same item twice
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1031", "reason": "changed_mind", "items": ["ELE-ASL-01"]})
    assert r.data["eligible"] is False


def test_execute_rechecks_policy(conn, ctx_for):
    ctx = ctx_for()
    run_tool(ctx, "cancel_order", {"order_id": "LH-1050"})
    conn.execute("UPDATE orders SET status='shipped' WHERE id='LH-1050'")  # shipped in the meantime
    result = commerce.execute_action(conn, commerce.get_action(conn, ctx.actions[0]["id"]), refund_limit=500, actor="test")
    assert result["outcome"] == "failed"


def test_damage_reason_must_be_backed_by_customer_words(ctx_for):
    ctx = ctx_for("cus_sofia")
    ctx.customer_said = "I want to return everything from order LH-1075."
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1075", "reason": "damaged_or_defective"})
    assert r.data["error"] == "reason_not_supported" and not ctx.actions
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1075", "reason": "wrong_item"})
    assert r.data["error"] == "reason_not_supported"
    # With the honest reason only the jars qualify (purifier is past the 15-day electronics window)
    r = run_tool(ctx, "request_refund", {"order_id": "LH-1075", "reason": "changed_mind"})
    assert ctx.actions[0]["summary"].startswith("Refund $34.00")
