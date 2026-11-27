import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402
from app.config import Settings  # noqa: E402
from app.llm import LLMError, StreamEvent, ToolCall  # noqa: E402
from app.main import create_app  # noqa: E402


class FakeModel:
    """Scripted stand-in for the LLM. Each script entry is one model call:
    - str: a text answer
    - list[tuple[name, args]]: tool calls
    - Exception instance: raised
    Records every request so tests can assert on prompts/context."""

    name = "fake-model"

    def __init__(self, script: list[Any] | None = None):
        self.script = list(script or [])
        self.calls: list[list[dict]] = []

    def push(self, *steps: Any) -> None:
        self.script.extend(steps)

    async def stream_chat(self, messages, tools):
        self.calls.append(messages)
        if not self.script:
            raise AssertionError("FakeModel script exhausted")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            for i in range(0, len(step), 12):
                yield StreamEvent(kind="text", text=step[i:i + 12])
            yield StreamEvent(kind="done", finish_reason="stop")
        else:
            calls = [ToolCall(id=f"call_{len(self.calls)}_{i}", name=n,
                              arguments=a if isinstance(a, str) else json.dumps(a)) for i, (n, a) in enumerate(step)]
            yield StreamEvent(kind="done", tool_calls=calls, finish_reason="tool_calls")

    async def complete(self, messages, max_tokens=300):
        return "Customer needs help (fake summary)."


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=tmp_path / "test.db", embeddings_enabled=False, rate_limit_per_minute=1000)


@pytest.fixture
def conn(settings):
    from app import seed
    db.configure(settings.db_path)
    with db.connect() as c:
        seed.seed(c)
        yield c


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def client(settings, model):
    app = create_app(settings, model=model, build_embeddings=False)
    with TestClient(app) as c:
        c.model = model  # type: ignore[attr-defined]
        yield c


def login(client, customer_id="cus_maya") -> dict:
    r = client.post("/api/auth/demo-login", json={"customer_id": customer_id})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def staff_login(client) -> dict:
    r = client.post("/api/auth/staff-login", json={})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def send(client, headers, conversation_id, text) -> list[dict]:
    with client.stream("POST", f"/api/conversations/{conversation_id}/messages", json={"text": text}, headers=headers) as r:
        assert r.status_code == 200, r.read()
        events = []
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
        return events


def new_conv(client, headers) -> str:
    return client.post("/api/conversations", headers=headers).json()["conversation"]["id"]


__all__ = ["FakeModel", "LLMError", "login", "staff_login", "send", "new_conv"]
