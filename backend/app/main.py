"""HTTP API. Customer endpoints are scoped to the session's customer; staff endpoints require a staff session."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, AsyncIterator

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import commerce, db, seed
from .agent import Agent, _public_message
from .config import Settings, get_settings
from .llm import ChatModel, OpenAICompatibleModel
from .rag import Retriever, load_chunks

log = logging.getLogger("support")

STAFF = {"staff_alex": {"id": "staff_alex", "name": "Alex Morgan", "role": "Support specialist"}}
ACTION_TTL = timedelta(minutes=30)
VISIBLE_ROLES = ("user", "assistant", "human_agent", "event")


# ---------------------------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------------------------
def create_app(settings: Settings | None = None, model: ChatModel | None = None, build_embeddings: bool = True) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.configure(settings.db_path)
        with db.connect() as conn:
            if seed.seed(conn):
                log.info("Seeded demo data")
        retriever = Retriever(settings, load_chunks(settings.kb_dir))
        if build_embeddings:
            await asyncio.to_thread(retriever.build_embeddings)
        else:
            retriever.embedding_error = "not built"
        app.state.retriever = retriever
        app.state.agent = Agent(settings, model or OpenAICompatibleModel(settings), retriever)
        yield

    app = FastAPI(title="Lumen Home Support Agent", lifespan=lifespan)
    app.state.settings = settings
    app.state.locks = defaultdict(asyncio.Lock)
    app.state.rate = defaultdict(deque)
    app.state.health_cache = (0.0, None)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                       allow_headers=["Authorization", "Content-Type"])

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):  # never leak stack traces to clients
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    _register_routes(app)
    _mount_frontend(app, settings)
    return app


# ---------------------------------------------------------------------------------------------
# Auth (demo sign-in, real bearer tokens; tokens stored hashed)
# ---------------------------------------------------------------------------------------------
@dataclass
class Session:
    role: str
    subject_id: str


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _issue(role: str, subject_id: str, ttl_hours: int) -> str:
    token = secrets.token_urlsafe(32)
    now = db.utcnow()
    with db.connect() as conn:
        conn.execute("INSERT INTO sessions (token, role, subject_id, created_at, expires_at) VALUES (?,?,?,?,?)",
                     (_hash(token), role, subject_id, db.iso(now), db.iso(now + timedelta(hours=ttl_hours))))
    return token


def current_session(authorization: str | None = Header(default=None)) -> Session:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Not signed in")
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE token=?", (_hash(authorization[7:].strip()),)).fetchone()
    if not row or db.parse_dt(row["expires_at"]) < db.utcnow():
        raise HTTPException(401, "Session expired, please sign in again")
    return Session(row["role"], row["subject_id"])


def customer_session(s: Session = Depends(current_session)) -> Session:
    if s.role != "customer":
        raise HTTPException(403, "Customer session required")
    return s


def staff_session(s: Session = Depends(current_session)) -> Session:
    if s.role != "staff":
        raise HTTPException(403, "Staff session required")
    return s


# ---------------------------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------------------------
class LoginIn(BaseModel):
    customer_id: str


class StaffLoginIn(BaseModel):
    staff_id: str = "staff_alex"


class MessageIn(BaseModel):
    text: str = Field(min_length=1)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class DecisionIn(BaseModel):
    approve: bool
    note: str = Field("", max_length=500)


# ---------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------
def _own_conversation(conn, conversation_id: str, customer_id: str) -> dict:
    conv = db.row_to_dict(conn.execute("SELECT * FROM conversations WHERE id=? AND customer_id=?",
                                       (conversation_id, customer_id)).fetchone())
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return conv


def _visible_messages(conn, conversation_id: str, after_id: int = 0) -> list[dict]:
    rows = conn.execute(
        f"SELECT * FROM messages WHERE conversation_id=? AND id>? AND role IN ({','.join('?' * len(VISIBLE_ROLES))}) ORDER BY id",
        (conversation_id, after_id, *VISIBLE_ROLES)).fetchall()
    out = []
    for r in rows:
        r = dict(r)
        if r["role"] == "assistant" and (r["tool_calls"] or not r["content"]):
            continue  # intermediate tool-calling step
        out.append(_public_message(r))
    return out


def _public_action(a: dict) -> dict:
    return {"id": a["id"], "type": a["type"], "order_id": a["order_id"], "summary": a["summary"], "status": a["status"],
            "details": a["payload"].get("display"), "result": a["result"], "created_at": a["created_at"]}


def _actions(conn, conversation_id: str) -> list[dict]:
    rows = conn.execute("SELECT id FROM pending_actions WHERE conversation_id=? ORDER BY created_at", (conversation_id,)).fetchall()
    return [_public_action(commerce.get_action(conn, r["id"])) for r in rows]  # type: ignore[arg-type]


def _conversation_payload(conn, conv: dict, after_id: int = 0) -> dict:
    return {"conversation": conv, "messages": _visible_messages(conn, conv["id"], after_id),
            "actions": _actions(conn, conv["id"])}


def _order_card(conn, o: dict) -> dict:
    items = commerce.get_items(conn, o["id"])
    return {"id": o["id"], "status": o["status"], "placed_at": o["placed_at"], "delivered_at": o["delivered_at"],
            "estimated_delivery": o["estimated_delivery"], "total": o["total"], "carrier": o["carrier"],
            "tracking_number": o["tracking_number"],
            "items": [{"name": i["name"], "quantity": i["quantity"], "price": i["unit_price"], "final_sale": bool(i["final_sale"]),
                       "refunded_quantity": i["refunded_quantity"]} for i in items]}


def _check_rate(app: FastAPI, key: str) -> None:
    window = app.state.rate[key]
    now = time.monotonic()
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= app.state.settings.rate_limit_per_minute:
        raise HTTPException(429, "You're sending messages too quickly. Please wait a moment.")
    window.append(now)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


# ---------------------------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------------------------
def _register_routes(app: FastAPI) -> None:
    settings: Settings = app.state.settings

    # ---- public ---------------------------------------------------------------------------
    @app.get("/api/health")
    async def health():
        ts, cached = app.state.health_cache
        if cached and time.monotonic() - ts < 15:
            return cached
        llm_ok, llm_detail = False, None
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                r = await client.get(settings.llm_base_url.rstrip("/") + "/models",
                                     headers={"Authorization": f"Bearer {settings.llm_api_key}"})
                llm_ok = r.status_code == 200
                if llm_ok:
                    ids = [m.get("id") for m in r.json().get("data", [])]
                    if ids and settings.llm_model not in ids and f"{settings.llm_model}:latest" not in ids:
                        llm_ok, llm_detail = False, f"model '{settings.llm_model}' not installed"
                else:
                    llm_detail = f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            llm_detail = type(e).__name__
        retriever: Retriever = app.state.retriever
        payload = {"status": "ok" if llm_ok else "degraded",
                   "llm": {"model": settings.llm_model, "reachable": llm_ok, "detail": llm_detail,
                           "local": "localhost" in settings.llm_base_url or "127.0.0.1" in settings.llm_base_url},
                   "retrieval": {"mode": retriever.mode, "chunks": len(retriever.chunks), "detail": retriever.embedding_error}}
        app.state.health_cache = (time.monotonic(), payload)
        return payload

    @app.get("/api/demo/customers")
    def demo_customers():
        with db.connect() as conn:
            rows = conn.execute("""SELECT c.id, c.name, c.email, c.tier, COUNT(o.id) AS orders FROM customers c
                                   LEFT JOIN orders o ON o.customer_id=c.id GROUP BY c.id ORDER BY c.name""").fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/auth/demo-login")
    def demo_login(body: LoginIn):
        with db.connect() as conn:
            customer = commerce.get_customer(conn, body.customer_id)
        if not customer:
            raise HTTPException(404, "Unknown customer")
        return {"token": _issue("customer", customer["id"], settings.session_ttl_hours), "customer": customer}

    @app.post("/api/auth/staff-login")
    def staff_login(body: StaffLoginIn):
        staff = STAFF.get(body.staff_id)
        if not staff:
            raise HTTPException(404, "Unknown staff member")
        return {"token": _issue("staff", staff["id"], settings.session_ttl_hours), "staff": staff}

    # ---- customer ------------------------------------------------------------------------
    @app.get("/api/me")
    def me(s: Session = Depends(customer_session)):
        with db.connect() as conn:
            customer = commerce.get_customer(conn, s.subject_id)
            if not customer:
                raise HTTPException(401, "Account no longer exists")
            return customer

    @app.get("/api/orders")
    def my_orders(s: Session = Depends(customer_session)):
        with db.connect() as conn:
            return [_order_card(conn, o) for o in commerce.list_orders(conn, s.subject_id)]

    @app.get("/api/conversations")
    def my_conversations(s: Session = Depends(customer_session)):
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM conversations WHERE customer_id=? ORDER BY updated_at DESC LIMIT 50",
                                (s.subject_id,)).fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/conversations")
    def new_conversation(s: Session = Depends(customer_session)):
        cid, ts = str(uuid.uuid4()), db.now_iso()
        with db.connect() as conn:
            conn.execute("INSERT INTO conversations (id, customer_id, created_at, updated_at) VALUES (?,?,?,?)",
                         (cid, s.subject_id, ts, ts))
            return _conversation_payload(conn, _own_conversation(conn, cid, s.subject_id))

    @app.get("/api/conversations/{conversation_id}")
    def get_conversation(conversation_id: str, after_id: int = 0, s: Session = Depends(customer_session)):
        with db.connect() as conn:
            return _conversation_payload(conn, _own_conversation(conn, conversation_id, s.subject_id), after_id)

    @app.post("/api/conversations/{conversation_id}/messages")
    async def send_message(conversation_id: str, body: MessageIn, s: Session = Depends(customer_session)):
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "Message is empty")
        if len(text) > settings.max_message_chars:
            raise HTTPException(413, f"Message is too long (max {settings.max_message_chars} characters)")
        with db.connect() as conn:
            _own_conversation(conn, conversation_id, s.subject_id)
            customer = commerce.get_customer(conn, s.subject_id)
        lock: asyncio.Lock = app.state.locks[conversation_id]
        if lock.locked():
            raise HTTPException(409, "Please wait for the current reply to finish")
        _check_rate(app, s.subject_id)
        agent: Agent = app.state.agent

        async def stream() -> AsyncIterator[str]:
            async with lock:
                try:
                    async for ev in agent.run_turn(conversation_id, customer, text):  # type: ignore[arg-type]
                        yield _sse(ev)
                except Exception:
                    log.exception("Agent turn crashed (conversation %s)", conversation_id)
                    yield _sse({"type": "error", "message": "Something went wrong on our side."})

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/conversations/{conversation_id}/escalate")
    async def customer_escalate(conversation_id: str, s: Session = Depends(customer_session)):
        with db.connect() as conn:
            conv = _own_conversation(conn, conversation_id, s.subject_id)
            customer = commerce.get_customer(conn, s.subject_id)
        if conv["status"] == "human":
            raise HTTPException(409, "Already connected to a specialist")
        agent: Agent = app.state.agent
        async with app.state.locks[conversation_id]:
            async for _ in agent._direct_escalation(conversation_id, customer, "Customer pressed 'Talk to a human'"):  # type: ignore[arg-type]
                pass
        with db.connect() as conn:
            return _conversation_payload(conn, _own_conversation(conn, conversation_id, s.subject_id))

    def _customer_action(conn, action_id: str, customer_id: str) -> dict:
        """Atomically claim an awaiting action. The conditional UPDATE runs first, so it opens the write transaction:
        a concurrent double-click waits on the lock, then sees the claimed status and gets 409 instead of
        executing the same cancellation/refund twice."""
        claimed = conn.execute("UPDATE pending_actions SET status='processing' WHERE id=? AND customer_id=? "
                               "AND status='awaiting_confirmation'", (action_id, customer_id)).rowcount
        action = commerce.get_action(conn, action_id)
        if not action or action["customer_id"] != customer_id:
            raise HTTPException(404, "Request not found")
        if not claimed:
            raise HTTPException(409, f"This request is already {action['status'].replace('_', ' ')}")
        if db.parse_dt(action["created_at"]) + ACTION_TTL < db.utcnow():
            conn.execute("UPDATE pending_actions SET status='expired', resolved_at=? WHERE id=?", (db.now_iso(), action_id))
            conn.commit()
            raise HTTPException(409, "This request expired. Please ask the assistant again.")
        return action

    @app.post("/api/actions/{action_id}/confirm")
    def confirm_action(action_id: str, s: Session = Depends(customer_session)):
        with db.connect() as conn:
            action = _customer_action(conn, action_id, s.subject_id)
            try:
                result = commerce.execute_action(conn, action, refund_limit=settings.refund_auto_approve_limit,
                                                 actor=f"customer:{s.subject_id}")
            except commerce.ActionError as e:
                raise HTTPException(409, str(e))
            event = commerce.add_message(conn, action["conversation_id"], "event",
                                         f"Confirmed: {action['summary']}. {result['message']}",
                                         metadata={"action_id": action_id, "outcome": result["outcome"]})
            return {"action": _public_action(commerce.get_action(conn, action_id)), "event": _public_message(event)}  # type: ignore[arg-type]

    @app.post("/api/actions/{action_id}/decline")
    def decline_action(action_id: str, s: Session = Depends(customer_session)):  # status set below from 'processing'
        with db.connect() as conn:
            action = _customer_action(conn, action_id, s.subject_id)
            conn.execute("UPDATE pending_actions SET status='declined', resolved_at=? WHERE id=?", (db.now_iso(), action_id))
            db.audit(conn, f"customer:{s.subject_id}", "action.decline", action_id)
            event = commerce.add_message(conn, action["conversation_id"], "event",
                                         f"Declined: {action['summary']}. Nothing was changed.",
                                         metadata={"action_id": action_id, "outcome": "declined"})
            return {"action": _public_action(commerce.get_action(conn, action_id)), "event": _public_message(event)}  # type: ignore[arg-type]

    # ---- staff ---------------------------------------------------------------------------
    @app.get("/api/staff/me")
    def staff_me(s: Session = Depends(staff_session)):
        return STAFF[s.subject_id]

    @app.get("/api/staff/queue")
    def staff_queue(s: Session = Depends(staff_session)):
        with db.connect() as conn:
            convs = [dict(r) for r in conn.execute(
                """SELECT c.*, cu.name AS customer_name, cu.tier AS customer_tier,
                   (SELECT role FROM messages m WHERE m.conversation_id=c.id AND m.role IN ('user','human_agent','assistant')
                      AND m.content IS NOT NULL AND m.tool_calls IS NULL ORDER BY m.id DESC LIMIT 1) AS last_role,
                   (SELECT content FROM messages m WHERE m.conversation_id=c.id AND m.role IN ('user','human_agent','assistant')
                      AND m.content IS NOT NULL AND m.tool_calls IS NULL ORDER BY m.id DESC LIMIT 1) AS last_message
                   FROM conversations c JOIN customers cu ON cu.id=c.customer_id
                   WHERE EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id=c.id)
                   ORDER BY CASE c.status WHEN 'human' THEN 0 WHEN 'ai' THEN 1 ELSE 2 END, c.updated_at DESC LIMIT 100""")]
            tickets = [dict(r) for r in conn.execute(
                """SELECT t.*, cu.name AS customer_name FROM tickets t JOIN customers cu ON cu.id=t.customer_id
                   ORDER BY CASE t.status WHEN 'open' THEN 0 ELSE 1 END,
                   CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, t.created_at DESC
                   LIMIT 100""")]
            approvals = [_public_action(commerce.get_action(conn, r["id"])) | {"conversation_id": r["conversation_id"],  # type: ignore[arg-type]
                                                                               "customer_name": r["customer_name"]}
                         for r in conn.execute("""SELECT a.id, a.conversation_id, cu.name AS customer_name FROM pending_actions a
                                                  JOIN customers cu ON cu.id=a.customer_id WHERE a.status='awaiting_approval'
                                                  ORDER BY a.created_at""")]
        return {"conversations": convs, "tickets": tickets, "approvals": approvals}

    @app.get("/api/staff/stats")
    def staff_stats(s: Session = Depends(staff_session)):
        with db.connect() as conn:
            one = lambda q, *a: conn.execute(q, a).fetchone()[0]  # noqa: E731
            total = one("SELECT COUNT(*) FROM conversations WHERE EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id=conversations.id)")
            escalated = one("SELECT COUNT(*) FROM conversations WHERE escalated_at IS NOT NULL")
            latencies = [db.loads(r[0], {}).get("latency_ms") for r in
                         conn.execute("SELECT metadata FROM messages WHERE role='assistant' AND metadata LIKE '%latency_ms%' ORDER BY id DESC LIMIT 200")]
            latencies = sorted(l for l in latencies if l is not None)
            return {
                "conversations": total,
                "escalated": escalated,
                "resolved_by_ai_rate": round(1 - escalated / total, 3) if total else None,
                "actions_executed": one("SELECT COUNT(*) FROM pending_actions WHERE status='executed'"),
                "actions_awaiting_approval": one("SELECT COUNT(*) FROM pending_actions WHERE status='awaiting_approval'"),
                "refunded_total": round(one("SELECT COALESCE(SUM(amount),0) FROM refunds WHERE status='processed'"), 2),
                "open_tickets": one("SELECT COUNT(*) FROM tickets WHERE status='open'"),
                "median_reply_ms": latencies[len(latencies) // 2] if latencies else None,
            }

    def _staff_conv(conn, conversation_id: str) -> dict:
        conv = db.row_to_dict(conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone())
        if not conv:
            raise HTTPException(404, "Conversation not found")
        return conv

    @app.get("/api/staff/conversations/{conversation_id}")
    def staff_conversation(conversation_id: str, s: Session = Depends(staff_session)):
        with db.connect() as conn:
            conv = _staff_conv(conn, conversation_id)
            msgs = [dict(r) for r in conn.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conversation_id,))]
            for m in msgs:
                m["metadata"] = db.loads(m["metadata"], {})
                m["tool_calls"] = db.loads(m["tool_calls"])
            customer = commerce.get_customer(conn, conv["customer_id"])
            return {"conversation": conv, "customer": customer, "messages": msgs, "actions": _actions(conn, conversation_id),
                    "orders": [_order_card(conn, o) for o in commerce.list_orders(conn, conv["customer_id"])],
                    "tickets": [dict(r) for r in conn.execute("SELECT * FROM tickets WHERE conversation_id=? ORDER BY created_at",
                                                              (conversation_id,))]}

    @app.post("/api/staff/conversations/{conversation_id}/reply")
    def staff_reply(conversation_id: str, body: ReplyIn, s: Session = Depends(staff_session)):
        staff = STAFF[s.subject_id]
        with db.connect() as conn:
            conv = _staff_conv(conn, conversation_id)
            if conv["status"] != "human":
                conn.execute("UPDATE conversations SET status='human', escalated_at=COALESCE(escalated_at, ?), "
                             "escalation_reason=COALESCE(escalation_reason, 'Specialist joined') WHERE id=?",
                             (db.now_iso(), conversation_id))
            joined = conn.execute("SELECT 1 FROM messages WHERE conversation_id=? AND role='human_agent' AND id > "
                                  "COALESCE((SELECT MAX(id) FROM messages WHERE conversation_id=? AND role='event' AND "
                                  "metadata LIKE '%handback%'), 0)", (conversation_id, conversation_id)).fetchone()
            if not joined:
                commerce.add_message(conn, conversation_id, "event", f"{staff['name']} from Lumen Home support joined the chat.",
                                     metadata={"kind": "joined"})
            msg = commerce.add_message(conn, conversation_id, "human_agent", body.text.strip(),
                                       metadata={"staff_id": staff["id"], "staff_name": staff["name"]})
            db.audit(conn, s.subject_id, "conversation.reply", conversation_id)
            return _public_message(msg)

    @app.post("/api/staff/conversations/{conversation_id}/handback")
    def staff_handback(conversation_id: str, s: Session = Depends(staff_session)):
        with db.connect() as conn:
            _staff_conv(conn, conversation_id)
            conn.execute("UPDATE conversations SET status='ai', updated_at=? WHERE id=?", (db.now_iso(), conversation_id))
            conn.execute("UPDATE tickets SET status='resolved', updated_at=? WHERE conversation_id=? AND category='escalation' "
                         "AND status='open'", (db.now_iso(), conversation_id))
            commerce.add_message(conn, conversation_id, "event", "The specialist handed the chat back to Lumi, the AI assistant.",
                                 metadata={"kind": "handback"})
            db.audit(conn, s.subject_id, "conversation.handback", conversation_id)
        return {"ok": True}

    @app.post("/api/staff/conversations/{conversation_id}/close")
    def staff_close(conversation_id: str, s: Session = Depends(staff_session)):
        with db.connect() as conn:
            _staff_conv(conn, conversation_id)
            conn.execute("UPDATE conversations SET status='closed', updated_at=? WHERE id=?", (db.now_iso(), conversation_id))
            conn.execute("UPDATE tickets SET status='resolved', updated_at=? WHERE conversation_id=? AND category='escalation' "
                         "AND status='open'", (db.now_iso(), conversation_id))
            commerce.add_message(conn, conversation_id, "event", "This conversation was marked as resolved by support.",
                                 metadata={"kind": "closed"})
            db.audit(conn, s.subject_id, "conversation.close", conversation_id)
        return {"ok": True}

    @app.post("/api/staff/tickets/{ticket_id}/resolve")
    def resolve_ticket(ticket_id: str, s: Session = Depends(staff_session)):
        with db.connect() as conn:
            t = conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not t:
                raise HTTPException(404, "Ticket not found")
            if t["category"] == "refund_approval" and t["status"] == "open":
                raise HTTPException(409, "Approve or reject the refund to resolve this ticket")
            conn.execute("UPDATE tickets SET status='resolved', updated_at=? WHERE id=?", (db.now_iso(), ticket_id))
            db.audit(conn, s.subject_id, "ticket.resolve", ticket_id)
        return {"ok": True}

    @app.post("/api/staff/actions/{action_id}/decision")
    def decide(action_id: str, body: DecisionIn, s: Session = Depends(staff_session)):
        with db.connect() as conn:
            # Claim first (see _customer_action): two specialists clicking at once can't both decide.
            claimed = conn.execute("UPDATE pending_actions SET status='deciding' WHERE id=? AND status='awaiting_approval'",
                                   (action_id,)).rowcount
            action = commerce.get_action(conn, action_id)
            if not action:
                raise HTTPException(404, "Action not found")
            if not claimed:
                raise HTTPException(409, f"Action is {action['status'].replace('_', ' ')}")
            try:
                result = commerce.decide_refund_approval(conn, action, approve=body.approve, staff_id=s.subject_id, note=body.note)
            except commerce.ActionError as e:
                raise HTTPException(409, str(e))
            commerce.add_message(conn, action["conversation_id"], "event", result["message"],
                                 metadata={"action_id": action_id, "outcome": result["outcome"]})
            return _public_action(commerce.get_action(conn, action_id))  # type: ignore[arg-type]

    @app.post("/api/staff/reset-demo")
    def reset_demo(s: Session = Depends(staff_session)):
        with db.connect() as conn:
            seed.reset(conn)
        return {"ok": True}


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    dist = settings.frontend_dist
    if not (dist / "index.html").exists():
        return
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and dist.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(dist / "index.html")


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = create_app()
