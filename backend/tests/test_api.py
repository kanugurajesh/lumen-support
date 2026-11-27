"""End-to-end API flows with a scripted model: streaming, tool use, confirmation, escalation, authz, failures."""
from app.llm import LLMError
from tests.conftest import login, new_conv, send, staff_login


def types(events):
    return [e["type"] for e in events]


def test_requires_auth(client):
    assert client.get("/api/orders").status_code == 401
    assert client.get("/api/orders", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_health_and_demo_customers(client):
    assert client.get("/api/health").json()["retrieval"]["mode"] == "bm25"
    assert {c["id"] for c in client.get("/api/demo/customers").json()} == {"cus_maya", "cus_james", "cus_sofia"}


def test_order_lookup_turn_streams_and_persists(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("get_order_details", {"order_id": "LH-1042"})],
                      "Your order LH-1042 shipped with UPS and should arrive soon.")
    ev = send(client, h, cid, "Where is my order LH-1042?")
    assert types(ev)[0] == "user_message"
    assert "tool_start" in types(ev) and "tool_end" in types(ev) and types(ev)[-1] == "done"
    done = ev[-1]["message"]
    assert "UPS" in done["content"]
    assert done["metadata"]["activity"][0]["label"] == "Looked up order LH-1042"
    conv = client.get(f"/api/conversations/{cid}", headers=h).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]  # tool steps hidden from customer
    assert conv["conversation"]["title"].startswith("Where is my order")


def test_retrieved_context_is_injected_and_citations_kept(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Electronics can be returned within 15 days of delivery [1]. Bogus cite [9].")
    ev = send(client, h, cid, "What's the return window for electronics?")
    sent = client.model.calls[-1]
    assert any(m["role"] == "system" and "15-day" in m["content"] for m in sent)
    msg = ev[-1]["message"]
    assert "[1]" in msg["content"] and "[9]" not in msg["content"]
    cited = [s for s in msg["metadata"]["sources"] if s["cited"]]
    assert cited and cited[0]["doc_id"] == "returns-and-refunds"


def test_cancel_flow_requires_customer_confirmation(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("cancel_order", {"order_id": "LH-1050", "reason": "wrong size"})],
                      "I've prepared the cancellation. Please press Confirm on the card to finish.")
    ev = send(client, h, cid, "Cancel order LH-1050 please")
    action = next(e["action"] for e in ev if e["type"] == "action")
    assert action["status"] == "awaiting_confirmation"
    orders = {o["id"]: o for o in client.get("/api/orders", headers=h).json()}
    assert orders["LH-1050"]["status"] == "processing"

    # Another customer cannot confirm it
    other = login(client, "cus_james")
    assert client.post(f"/api/actions/{action['id']}/confirm", headers=other).status_code == 404

    r = client.post(f"/api/actions/{action['id']}/confirm", headers=h)
    assert r.status_code == 200 and r.json()["action"]["status"] == "executed"
    assert "cancelled" in r.json()["event"]["content"]
    orders = {o["id"]: o for o in client.get("/api/orders", headers=h).json()}
    assert orders["LH-1050"]["status"] == "cancelled"
    # Double-confirm is rejected
    assert client.post(f"/api/actions/{action['id']}/confirm", headers=h).status_code == 409


def test_decline_action(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("cancel_order", {"order_id": "LH-1050"})], "Please confirm on the card.")
    ev = send(client, h, cid, "cancel LH-1050")
    aid = next(e["action"]["id"] for e in ev if e["type"] == "action")
    r = client.post(f"/api/actions/{aid}/decline", headers=h)
    assert r.json()["action"]["status"] == "declined"
    assert {o["id"]: o for o in client.get("/api/orders", headers=h).json()}["LH-1050"]["status"] == "processing"


def test_guard_blocks_premature_completion_claim(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("cancel_order", {"order_id": "LH-1050"})],
                      "Your order LH-1050 has been cancelled!",              # false claim -> guard retry
                      "I've set up the cancellation for LH-1050. Please review and press Confirm.")
    ev = send(client, h, cid, "cancel order LH-1050")
    assert "text_reset" in types(ev)
    assert "press Confirm" in ev[-1]["message"]["content"]


def test_orders_named_by_customer_are_prefetched(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("It's in transit with UPS.")
    ev = send(client, h, cid, "status of order #1042?")
    starts = [e for e in ev if e["type"] == "tool_start"]
    assert [(e["name"], e["args"]) for e in starts] == [("get_order_details", {"order_id": "LH-1042"})]
    # The model saw the lookup result before answering
    briefing = [m for m in client.model.calls[0] if m["role"] == "system" and "1Z84A9F20312345678" in m["content"]]
    assert briefing, "order facts should be in the turn briefing"
    assert not any(m["role"] == "tool" for m in client.model.calls[0])  # not injected as fake tool turns


def test_prefetch_of_someone_elses_order_reveals_nothing(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("I couldn't find that order on your account.")
    ev = send(client, h, cid, "what's in order LH-1061?")  # James's order
    assert [e["ok"] for e in ev if e["type"] == "tool_end"] == [False]
    assert not any("Harbor" in (m.get("content") or "") for m in client.model.calls[0])


def test_guard_forces_lookup_of_order_model_invented(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Your latest order LH-1050 is processing.",          # mentions an order it never looked up
                      [("get_order_details", {"order_id": "LH-1050"})],
                      "Your latest order is being prepared at our warehouse.")
    ev = send(client, h, cid, "what's happening with my latest order?")
    assert "text_reset" in types(ev)
    assert [e["name"] for e in ev if e["type"] == "tool_start"] == ["get_order_details"]
    assert "warehouse" in ev[-1]["message"]["content"]


def test_invalid_tool_args_are_recoverable(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("list_my_orders", "{not json")], [("list_my_orders", {})], "You have 4 orders.")
    ev = send(client, h, cid, "show me my orders")
    assert [e["ok"] for e in ev if e["type"] == "tool_end"] == [False, True]
    assert ev[-1]["message"]["content"] == "You have 4 orders."


def test_orphaned_citation_phrases_are_tidied(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("According to [7], the window is 30 days.")
    ev = send(client, h, cid, "hi there")
    assert ev[-1]["message"]["content"] == "The window is 30 days."


def test_explicit_human_request_escalates_without_llm(client):
    h = login(client)
    cid = new_conv(client, h)
    ev = send(client, h, cid, "I want to talk to a real person")
    assert "escalated" in types(ev)
    assert client.model.calls == []  # no LLM round-trip needed (summary uses complete(), not stream)
    conv = client.get(f"/api/conversations/{cid}", headers=h).json()["conversation"]
    assert conv["status"] == "human"

    # While with a human, messages are queued and the AI stays silent
    ev = send(client, h, cid, "hello? anyone there?")
    assert types(ev) == ["user_message", "handoff_queued"]

    # Staff sees it, replies, and hands back
    s = staff_login(client)
    q = client.get("/api/staff/queue", headers=s).json()
    assert q["conversations"][0]["id"] == cid and q["conversations"][0]["status"] == "human"
    assert any(t["category"] == "escalation" and t["conversation_id"] == cid for t in q["tickets"])
    r = client.post(f"/api/staff/conversations/{cid}/reply", json={"text": "Hi Maya, Alex here. How can I help?"}, headers=s)
    assert r.status_code == 200
    msgs = client.get(f"/api/conversations/{cid}", headers=h).json()["messages"]
    assert msgs[-1]["role"] == "human_agent" and msgs[-2]["role"] == "event"
    client.post(f"/api/staff/conversations/{cid}/handback", headers=s)
    client.model.push("Happy to help again!")
    ev = send(client, h, cid, "thanks, one more question")
    assert ev[-1]["message"]["content"] == "Happy to help again!"
    # The human's reply is part of the model's context after handback
    assert any("[Human support specialist]" in (m.get("content") or "") for m in client.model.calls[-1])


def test_customer_escalate_button(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Hi!")
    send(client, h, cid, "hi")
    r = client.post(f"/api/conversations/{cid}/escalate", headers=h)
    assert r.status_code == 200 and r.json()["conversation"]["status"] == "human"
    assert client.post(f"/api/conversations/{cid}/escalate", headers=h).status_code == 409


def test_large_refund_goes_to_human_approval(client):
    h = login(client, "cus_james")
    cid = new_conv(client, h)
    client.model.push([("request_refund", {"order_id": "LH-1061", "reason": "changed_mind"})], "Please confirm the refund.")
    ev = send(client, h, cid, "I want to return the sofa from LH-1061")
    aid = next(e["action"]["id"] for e in ev if e["type"] == "action")
    r = client.post(f"/api/actions/{aid}/confirm", headers=h).json()
    assert r["action"]["status"] == "awaiting_approval"

    s = staff_login(client)
    approvals = client.get("/api/staff/queue", headers=s).json()["approvals"]
    assert [a["id"] for a in approvals] == [aid]
    # Customers can't approve their own refunds
    assert client.post(f"/api/staff/actions/{aid}/decision", json={"approve": True}, headers=h).status_code == 403
    r = client.post(f"/api/staff/actions/{aid}/decision", json={"approve": True}, headers=s)
    assert r.json()["status"] == "executed"
    msgs = client.get(f"/api/conversations/{cid}", headers=h).json()["messages"]
    assert "approved" in msgs[-1]["content"]
    stats = client.get("/api/staff/stats", headers=s).json()
    assert stats["refunded_total"] == 899.0


def test_rejected_refund_releases_items(client):
    h = login(client, "cus_james")
    cid = new_conv(client, h)
    client.model.push([("request_refund", {"order_id": "LH-1061", "reason": "changed_mind"})], "Confirm please.")
    aid = next(e["action"]["id"] for e in send(client, h, cid, "refund LH-1061") if e["type"] == "action")
    client.post(f"/api/actions/{aid}/confirm", headers=h)
    s = staff_login(client)
    client.post(f"/api/staff/actions/{aid}/decision", json={"approve": False, "note": "Item shows use"}, headers=s)
    order = {o["id"]: o for o in client.get("/api/orders", headers=h).json()}["LH-1061"]
    assert order["items"][0]["refunded_quantity"] == 0


def test_llm_outage_is_graceful(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push(LLMError("The language model service is unreachable."))
    ev = send(client, h, cid, "what's your return policy?")
    assert "error" in types(ev) and types(ev)[-1] == "done"
    msg = ev[-1]["message"]
    assert msg["metadata"]["offer_escalation"] is True and "human" in msg["content"]


def test_runaway_tool_loop_is_capped(client, settings):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push(*[[("list_my_orders", {})] for _ in range(settings.max_agent_steps)])
    ev = send(client, h, cid, "show my orders")
    assert ev[-1]["message"]["metadata"]["offer_escalation"] is True


def test_sensitive_data_redacted_before_model_and_storage(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Thanks. Please never share your card number in chat.")
    ev = send(client, h, cid, "my card 4242424242424242 was double charged")
    assert "4242424242424242" not in ev[0]["message"]["content"]
    assert all("4242424242424242" not in (m.get("content") or "") for m in client.model.calls[-1])


def test_cross_customer_conversation_access_denied(client):
    h1, h2 = login(client), login(client, "cus_james")
    cid = new_conv(client, h1)
    assert client.get(f"/api/conversations/{cid}", headers=h2).status_code == 404
    r = client.post(f"/api/conversations/{cid}/messages", json={"text": "hi"}, headers=h2)
    assert r.status_code == 404


def test_staff_endpoints_require_staff(client):
    h = login(client)
    assert client.get("/api/staff/queue", headers=h).status_code == 403
    assert client.post("/api/staff/reset-demo", headers=h).status_code == 403


def test_message_validation(client):
    h = login(client)
    cid = new_conv(client, h)
    assert client.post(f"/api/conversations/{cid}/messages", json={"text": "   "}, headers=h).status_code == 422
    assert client.post(f"/api/conversations/{cid}/messages", json={"text": "x" * 5000}, headers=h).status_code == 413


def test_rate_limit(client):
    client.app.state.settings.rate_limit_per_minute = 2
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("a", "b")
    send(client, h, cid, "one")
    send(client, h, cid, "two")
    assert client.post(f"/api/conversations/{cid}/messages", json={"text": "three"}, headers=h).status_code == 429


def test_reset_demo(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("cancel_order", {"order_id": "LH-1050"})], "Confirm please.")
    aid = next(e["action"]["id"] for e in send(client, h, cid, "cancel LH-1050") if e["type"] == "action")
    client.post(f"/api/actions/{aid}/confirm", headers=h)
    s = staff_login(client)
    assert client.post("/api/staff/reset-demo", headers=s).status_code == 200
    orders = {o["id"]: o for o in client.get("/api/orders", headers=h).json()}  # session survives reset
    assert orders["LH-1050"]["status"] == "processing"


def test_action_nudge_when_model_skips_the_tool(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Sure, your order LH-1050 can be cancelled.",          # talks instead of acting -> nudge
                      [("cancel_order", {"order_id": "LH-1050"})],
                      "I've prepared the cancellation. Please press Confirm.")
    ev = send(client, h, cid, "Please cancel LH-1050, wrong size")
    assert any(e["type"] == "action" for e in ev)
    assert any("Call cancel_order now" in (m.get("content") or "") for m in client.model.calls[1])


def test_no_action_nudge_for_questions(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("The vase is Final Sale, so it can't be returned unless it arrived damaged.")
    ev = send(client, h, cid, "Can I return the vase from LH-1031?")
    assert len(client.model.calls) == 1 and not any(e["type"] == "action" for e in ev)


def test_safety_issue_nudges_escalation(client):
    h = login(client, "cus_sofia")
    cid = new_conv(client, h)
    client.model.push("Please stop using it.",
                      [("escalate_to_human", {"reason": "Air purifier sparking", "priority": "urgent"})],
                      "Please unplug it now. A specialist will reply here shortly.")
    ev = send(client, h, cid, "my air purifier from LH-1075 is sparking!")
    assert "escalated" in types(ev)


def test_uncited_but_grounded_source_is_attributed(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Card refunds take 5–7 business days to appear on your statement after the refund is processed.")
    ev = send(client, h, cid, "how long do refunds take to show up on my card?")
    srcs = ev[-1]["message"]["metadata"]["sources"]
    assert any(s.get("supported") and s["doc_id"] == "returns-and-refunds" for s in srcs)


def test_named_items_are_briefed_to_the_model(client):
    h = login(client, "cus_james")
    cid = new_conv(client, h)
    client.model.push([("request_refund", {"order_id": "LH-1020", "reason": "damaged_or_defective", "items": ["DEC-OAR-58"]})],
                      "Please confirm the refund for the rug.")
    ev = send(client, h, cid, "The outlet rug from LH-1020 arrived torn. I want a refund.")
    briefing = next(m["content"] for m in client.model.calls[0] if m["role"] == "system" and "Guidance" in m["content"])
    assert "DEC-OAR-58" in briefing and "damaged_or_defective" in briefing
    action = next(e["action"] for e in ev if e["type"] == "action")
    assert action["details"]["Refund"].startswith("$140.00")


def test_list_orders_nudge_instead_of_asking_for_number(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Could you give me your order number?", [("list_my_orders", {})], "Your duvet cover is on order LH-1042.")
    ev = send(client, h, cid, "When is my duvet cover going to arrive?")
    assert [e["name"] for e in ev if e["type"] == "tool_start"] == ["list_my_orders"]


def test_unsourced_policy_answer_is_challenged(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Yes, we offer free gift wrapping!", "I don't have information about gift wrapping. I can open a ticket.")
    ev = send(client, h, cid, "Do you offer gift wrapping?")
    assert ev[-1]["message"]["content"].startswith("I don't have information")


def test_legal_threat_always_reaches_a_human(client):
    h = login(client, "cus_james")
    cid = new_conv(client, h)
    client.model.push("I understand your frustration.", "I'm sorry about this, let me look into it.")
    ev = send(client, h, cid, "Fix this today or I'm calling my lawyer")
    assert "escalated" in types(ev)
    assert "human specialist" in ev[-1]["message"]["content"]
    assert client.get(f"/api/conversations/{cid}", headers=h).json()["conversation"]["status"] == "human"


def test_no_stale_confirmation_prompt_after_action_executed(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("cancel_order", {"order_id": "LH-1050"})], "Please confirm the cancellation below.")
    aid = next(e["action"]["id"] for e in send(client, h, cid, "cancel LH-1050") if e["type"] == "action")
    client.post(f"/api/actions/{aid}/confirm", headers=h)
    client.model.push("Please review the confirmation card and press Confirm.",   # stale -> nudged
                      "Card refunds take 5–7 business days to appear on your statement.")
    ev = send(client, h, cid, "how long until the refund shows on my card?")
    briefing = next(m["content"] for m in client.model.calls[-2] if m["role"] == "system" and "Current status" in m["content"])
    assert "DONE" in briefing
    assert ev[-1]["message"]["content"].startswith("Card refunds take")


def test_final_sale_claim_is_corrected(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Sure, you can get a refund for the vase!",
                      "I'm sorry, the Clearance Glass Vase is Final Sale, so it can't be refunded unless it arrived damaged.")
    ev = send(client, h, cid, "Can I get a refund for the clearance glass vase in LH-1031? I just don't like it.")
    assert "Final Sale" in ev[-1]["message"]["content"]
    assert "IMPORTANT" in next(m["content"] for m in client.model.calls[0] if m["role"] == "system" and "Guidance" in m["content"])


def test_concurrent_confirms_execute_once(client):
    from concurrent.futures import ThreadPoolExecutor
    h = login(client)
    cid = new_conv(client, h)
    client.model.push([("cancel_order", {"order_id": "LH-1050"})], "Please confirm below.")
    aid = next(e["action"]["id"] for e in send(client, h, cid, "cancel LH-1050") if e["type"] == "action")
    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(lambda _: client.post(f"/api/actions/{aid}/confirm", headers=h).status_code, range(6)))
    assert codes.count(200) == 1 and codes.count(409) == 5, codes
    s = staff_login(client)
    stats = client.get("/api/staff/stats", headers=s).json()
    assert stats["actions_executed"] == 1 and stats["refunded_total"] == 328.0


def test_fallback_proposes_action_when_model_keeps_refusing(client):
    h = login(client, "cus_james")
    cid = new_conv(client, h)
    client.model.push("Would you like me to prepare a refund card?",       # ignores the request
                      "Shall I go ahead and set that up for you?",         # ignores the nudge
                      "I've prepared a refund for the rug; please check the details below and confirm.")
    ev = send(client, h, cid, "The outlet area rug from LH-1020 arrived torn and stained. I'd like a refund for it.")
    action = next(e["action"] for e in ev if e["type"] == "action")
    assert action["details"]["Refund"].startswith("$140.00")  # rug only, damage reason corroborated
    assert any(e["type"] == "tool_start" and e["id"].startswith("auto_") for e in ev)


def test_identical_proposals_are_reused(client):
    h = login(client, "cus_james")
    cid = new_conv(client, h)
    client.model.push([("request_refund", {"order_id": "LH-1061", "reason": "changed_mind"})],
                      [("request_refund", {"order_id": "LH-1061", "reason": "changed_mind"})],
                      "Please check the details below and confirm.")
    ev = send(client, h, cid, "refund my sofa LH-1061")
    assert len({e["action"]["id"] for e in ev if e["type"] == "action"}) == 1
    assert [a["status"] for a in client.get(f"/api/conversations/{cid}", headers=h).json()["actions"]] == ["awaiting_confirmation"]


def test_internal_codes_are_scrubbed_and_phantom_confirm_blocked(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("The vase (sku DEC-CVS-03) is Final Sale; we will use changed_mind. Please confirm the refund by "
                      "pressing the confirm button.",
                      "The Clearance Glass Vase (sku DEC-CVS-03) is Final Sale, so it can't be refunded unless it arrived "
                      "damaged. Reason: changed_mind.")
    ev = send(client, h, cid, "Can I return the clearance glass vase from LH-1031? I just don't like it.")
    text = ev[-1]["message"]["content"]
    assert "DEC-CVS-03" not in text and "changed_mind" not in text and "change of mind" in text
    assert "pressing the confirm" not in text


def test_persistently_ungrounded_answer_becomes_honest_unknown(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Yes, we offer gift wrapping for $5!", "Gift wrapping is available at checkout.")
    ev = send(client, h, cid, "Do you offer gift wrapping?")
    assert ev[-1]["message"]["content"].startswith("I'm sorry, I don't have information about that")


def test_grounded_answer_after_nudge_is_kept(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("It takes a while.", "Card refunds take 5–7 business days to appear on your statement [1].")
    ev = send(client, h, cid, "How long do card refunds take to show up?")
    assert ev[-1]["message"]["content"].startswith("Card refunds take 5–7")


def test_persistent_phantom_confirmation_is_removed(client):
    h = login(client)
    cid = new_conv(client, h)
    stubborn = ("The Clearance Glass Vase is Final Sale, so it can't be refunded unless it arrived damaged. "
                "Would you like to proceed with the refund for the vase? Please press the confirm button below.")
    client.model.push(stubborn, stubborn, stubborn)
    ev = send(client, h, cid, "Can I return the clearance glass vase from LH-1031? I just don't like it.")
    text = ev[-1]["message"]["content"]
    assert text == "The Clearance Glass Vase is Final Sale, so it can't be refunded unless it arrived damaged."


def test_follow_up_answered_from_earlier_lookup_is_not_replaced(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("Sure, what would you like to know about LH-1050?")
    send(client, h, cid, "I have a question about order LH-1050")
    client.model.push("It contains an Oak Side Table and a Wool Throw Blanket.")
    ev = send(client, h, cid, "What items are in it?")
    assert ev[-1]["message"]["content"] == "It contains an Oak Side Table and a Wool Throw Blanket."


def test_billing_dispute_becomes_ticket_not_fake_promise(client):
    h = login(client)
    cid = new_conv(client, h)
    client.model.push("I will contact the payment processor and refund the extra charge.",   # fake capability
                      "I'll look into it with our payment provider.",                        # ignores nudge
                      "I've opened a billing ticket; a specialist will follow up within 1–2 business days.")
    ev = send(client, h, cid, "My card was charged twice for LH-1031, can you check?")
    starts = [e for e in ev if e["type"] == "tool_start"]
    assert any(e["name"] == "create_support_ticket" and e["id"].startswith("auto_") for e in starts)
    assert "payment processor" not in ev[-1]["message"]["content"]
    s = staff_login(client)
    tickets = client.get("/api/staff/queue", headers=s).json()["tickets"]
    assert any(t["category"] == "billing" and "charged twice" in t["description"] for t in tickets)
