"""SQLite persistence. One short-lived connection per unit of work; WAL mode for concurrent reads."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'member',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL,              -- pending | processing | shipped | out_for_delivery | delivered | cancelled
    placed_at TEXT NOT NULL,
    shipped_at TEXT,
    delivered_at TEXT,
    cancelled_at TEXT,
    estimated_delivery TEXT,
    carrier TEXT,
    tracking_number TEXT,
    shipping_method TEXT NOT NULL,
    shipping_cost REAL NOT NULL,
    shipping_address TEXT NOT NULL,     -- JSON
    payment_method TEXT NOT NULL,
    subtotal REAL NOT NULL,
    total REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES orders(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,            -- electronics | furniture | kitchen | decor | bedding
    unit_price REAL NOT NULL,
    quantity INTEGER NOT NULL,
    final_sale INTEGER NOT NULL DEFAULT 0,
    refunded_quantity INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_items_order ON order_items(order_id);

CREATE TABLE IF NOT EXISTS tracking_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES orders(id),
    ts TEXT NOT NULL,
    location TEXT,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    customer_id TEXT NOT NULL,
    amount REAL NOT NULL,
    reason TEXT NOT NULL,
    items TEXT NOT NULL,               -- JSON [{item_id, sku, name, quantity, amount}]
    status TEXT NOT NULL,              -- processed | pending_approval | rejected
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    title TEXT NOT NULL DEFAULT 'New conversation',
    status TEXT NOT NULL DEFAULT 'ai',  -- ai | human | closed
    escalation_reason TEXT,
    escalated_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_customer ON conversations(customer_id);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role TEXT NOT NULL,                -- user | assistant | tool | human_agent | event
    content TEXT,
    tool_calls TEXT,                   -- JSON (assistant tool-call requests)
    tool_call_id TEXT,
    name TEXT,
    metadata TEXT,                     -- JSON (sources, activity, action ids, ...)
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS pending_actions (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    customer_id TEXT NOT NULL,
    type TEXT NOT NULL,                -- cancel_order | refund | change_address
    order_id TEXT NOT NULL,
    payload TEXT NOT NULL,             -- JSON
    summary TEXT NOT NULL,
    status TEXT NOT NULL,              -- awaiting_confirmation | executed | declined | expired | awaiting_approval | rejected | failed
    result TEXT,                       -- JSON
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_actions_conv ON pending_actions(conversation_id);

CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    conversation_id TEXT,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL,            -- escalation | refund_approval | general | warranty | shipping | account | billing
    priority TEXT NOT NULL,            -- low | normal | high | urgent
    status TEXT NOT NULL,              -- open | resolved
    related_action_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    role TEXT NOT NULL,                -- customer | staff
    subject_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    details TEXT
);

CREATE TABLE IF NOT EXISTS kb_embeddings (
    content_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    vector TEXT NOT NULL,              -- JSON float list
    PRIMARY KEY (content_hash, model)
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def now_iso() -> str:
    return iso(utcnow())  # type: ignore[return-value]


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


_db_path: Path | None = None


def configure(path: Path) -> None:
    global _db_path
    _db_path = Path(path)
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


def _open() -> sqlite3.Connection:
    if _db_path is None:
        raise RuntimeError("Database not configured; call db.configure() first")
    conn = sqlite3.connect(_db_path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Unit of work: commits on success, rolls back on error."""
    conn = _open()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def loads(value: str | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def audit(conn: sqlite3.Connection, actor: str, action: str, target: str | None = None, details: Any = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (ts, actor, action, target, details) VALUES (?, ?, ?, ?, ?)",
        (now_iso(), actor, action, target, json.dumps(details, default=str) if details is not None else None),
    )
