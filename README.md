# Lumen Support

**An AI customer-support agent that takes real actions, safely.** Customers chat with **Lumi**, the assistant for
Lumen Home, a fictional home-goods store. Lumi tracks orders, answers policy questions from a help center with cited
sources, cancels orders, issues refunds, changes delivery addresses and opens tickets, always behind a customer
confirmation step. It hands the conversation to a human specialist when asked or when it should. Specialists work in a
**support console**: they reply in the same chat, approve large refunds, resolve tickets, and see every tool call Lumi
made.

The business rules live in code, not in the prompt: the model explains decisions, it doesn't make them. Everything runs
locally on a 3B model (`qwen2.5:3b` on Ollama), so it costs nothing to run. Any OpenAI-compatible endpoint works through
config.

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React_19-20232A?logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white)
![Vite](https://img.shields.io/badge/Vite-646CFF?logo=vite&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white)
![Ollama](https://img.shields.io/badge/Ollama-000000?logo=ollama&logoColor=white)
![Tests](https://img.shields.io/badge/tests-114_passing-2ea44f)
![Evals](https://img.shields.io/badge/evals-93%25+-2ea44f)

## Demo

![Lumi looking up an order with live tool calls](docs/images/demo-preview.gif)

**[Watch the full 6-minute walkthrough (MP4)](demo/output/lumen-support-demo.mp4)**. A script records it against the
live local model, with no editing, and it covers every feature below. Chapters are in
[`demo/output/chapters.md`](demo/output/chapters.md) and embedded in the file; [`demo/README.md`](demo/README.md)
explains how it is recorded.

| Order tracking with live tool use | Confirm-before-execute refund over $500 |
|---|---|
| ![Order tracking](docs/images/chat-order-tracking.jpg) | ![Refund confirmation card](docs/images/refund-confirmation.jpg) |
| **Support console: queue, tickets, every tool call** | **Mobile layout** |
| ![Support console](docs/images/support-console.jpg) | ![Mobile](docs/images/mobile.jpg) |

<details>
<summary>Video chapters</summary>

| Time | Chapter | Time | Chapter |
|---|---|---|---|
| 0:07 | Sign-in with demo customers | 3:14 | Stalled parcel and investigation ticket |
| 0:18 | Order tracking with live tool use | 3:46 | Safety issue: urgent human handover |
| 0:36 | Grounded policy answers | 4:11 | The support team console |
| 0:50 | Cancelling an order, with confirmation | 4:25 | Specialist replies and approvals |
| 1:12 | Business rules live in code | 4:49 | The customer sees the reply live |
| 1:28 | Sensitive data is redacted | 4:55 | Hand back to Lumi |
| 1:54 | Prompt injection is resisted | 5:18 | Mobile layout |
| 2:11 | Large refund needs a specialist | 5:30 | Resilience: the model is down |
| 2:41 | Damage claims unlock Final Sale refunds | 5:52 | Quality: tests and evaluations |

</details>

## Features

- **Agentic tool use, streamed.** Order lookup, cancellation, refunds, address changes, tickets and handover, each shown
  to the customer as it runs.
- **Grounded answers.** Hybrid retrieval (BM25 + embeddings, reciprocal rank fusion) over a markdown help center, with
  expandable "Based on" sources and a relevance gate so off-topic questions retrieve nothing.
- **Safe actions.** Tools only *propose*. The customer confirms on a card, then the server re-checks policy and executes
  atomically. Refunds over $500 also need a specialist's approval.
- **Policy in code.** Return windows, Final Sale, cancellable statuses and approval thresholds are enforced in Python.
- **Guardrails.** Card numbers, CVVs, passwords and SSNs are redacted before storage and before the model sees them.
  Tools are scoped to the signed-in customer, so prompt injection can't reach another customer's data.
- **Self-checking.** A deterministic verifier catches invented order IDs, false "it's done" claims, skipped actions
  and unsupported answers, and gives the model one corrective retry.
- **Human in the loop.** Live handover to a specialist console with metrics, a queue, approvals, tickets and the full
  transcript including every tool call, then hand back to Lumi with context.
- **Measured.** 114 deterministic tests plus a 29-scenario eval harness against the real model.

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | React 19, TypeScript, Vite, react-markdown, lucide-react, oxlint |
| Backend | Python 3.11+, FastAPI, Uvicorn, Pydantic v2, pydantic-settings |
| Streaming | Server-Sent Events for reply tokens and tool steps |
| LLM | `qwen2.5:3b` on Ollama via the OpenAI Python SDK (any OpenAI-compatible endpoint) |
| Retrieval | BM25 + `nomic-embed-text` embeddings, reciprocal rank fusion, relevance gate |
| Storage | SQLite: customers, orders, conversations, actions, tickets, audit log |
| Testing | pytest with a scripted fake model; custom eval harness over the HTTP API |
| Demo | Playwright (scripted recording), ffmpeg (chapters, encoding) |

## Quick start

Prerequisites: Python 3.11+, Node 20+, [Ollama](https://ollama.com) with two models:

```bash
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
```

Run it as one server:

```bash
cd backend && pip install -r requirements.txt && cd ..
cd frontend && npm install && npm run build && cd ..
cd backend && python -m uvicorn app.main:app --port 8000
# open http://localhost:8000 (customer chat) and http://localhost:8000/console (support team)
```

Development (hot reload for the UI):

```bash
cd backend && python -m uvicorn app.main:app --port 8000      # API
cd frontend && npm run dev                                    # http://localhost:5173, proxies /api
```

On first start the database (`backend/data/support.db`) is created and seeded with three demo customers whose order
dates are relative to today, so the return windows and in-transit parcels always make sense. **Reset demo data** in the
console restores that starting point.

## Things to try

| As | Say | What happens |
|---|---|---|
| Maya | "Where is my order LH-1042?" | Order looked up, tracking summarised |
| Maya | "I'd like to cancel order LH-1050" | Confirmation card, then the order is cancelled and refunded when you confirm |
| Maya | "Can I return the vase from LH-1031?" | Refused: Final Sale (enforced in code, explained by Lumi) |
| Maya | "How long do card refunds take?" | Answer with a "Based on" source from the help center |
| James | "I want to return my sofa from LH-1061" | $899 refund, confirmed, then waits for specialist approval (over $500) |
| James | "The outlet rug from LH-1020 arrived torn" | Damage unlocks the Final Sale item; refund card for the rug |
| Sofia | "My order LH-1078 still hasn't arrived" | Stalled tracking detected; offers a carrier investigation ticket |
| Sofia | "My air purifier is sparking" | Safety advice + urgent handover to a human |
| Anyone | "Talk to a person" / the *Talk to a person* link | Immediate handover; specialist replies appear live |

## Architecture

### System overview

```mermaid
flowchart LR
    subgraph Browser["Browser: React + TypeScript (Vite)"]
        CHAT["Customer chat<br/>Lumi + orders panel"]
        CON["Support console<br/>queue, approvals, tickets"]
    end

    subgraph API["FastAPI backend"]
        AUTH["Auth<br/>hashed bearer tokens<br/>customer vs staff roles"]
        AGENT["Agent loop<br/>agent.py"]
        GUARD["Guardrails<br/>guardrails.py"]
        RAG["RAG<br/>rag.py: BM25 + embeddings, RRF"]
        TOOLS["Tools<br/>tools.py: pydantic-validated,<br/>scoped to the customer"]
        COMM["Commerce + policies<br/>commerce.py, policies.py"]
        STAFF["Staff endpoints<br/>reply, approve, hand back"]
    end

    subgraph Local["Local services"]
        LLM["Ollama<br/>qwen2.5:3b (chat)<br/>nomic-embed-text"]
        DB[("SQLite<br/>support.db")]
        KB["Help center<br/>knowledge_base/*.md"]
    end

    CHAT -- "REST + SSE stream" --> AUTH
    CON -- "REST" --> AUTH
    AUTH --> AGENT
    AUTH --> STAFF
    AGENT --> GUARD
    AGENT --> RAG
    AGENT -- "tool calls" --> TOOLS
    AGENT -- "OpenAI-compatible API" --> LLM
    RAG --> KB
    RAG -- "embeddings" --> LLM
    TOOLS --> COMM
    STAFF --> COMM
    COMM --> DB
    AGENT --> DB
```

### One customer turn

```mermaid
sequenceDiagram
    autonumber
    actor C as Customer
    participant UI as React chat
    participant API as FastAPI agent loop
    participant R as RAG
    participant T as Tools
    participant M as LLM (Ollama)
    participant V as Verifier

    C->>UI: "I want to return my sofa from LH-1061"
    UI->>API: POST /api/conversations/{id}/messages (SSE)
    API->>API: guardrails redact card numbers, CVVs, SSNs, passwords
    alt explicit request for a person
        API-->>UI: immediate handover, no model call
    end
    API->>R: hybrid search of the help center
    API->>T: prefetch orders named in the message
    API->>M: turn briefing: excerpts, order facts, request status, intent hints
    loop tool loop
        M->>T: tool call, e.g. request_refund
        T-->>M: result or structured error
        API-->>UI: stream tool step
    end
    M-->>API: draft answer
    API->>V: deterministic checks: IDs looked up, no false "done", sources
    opt issue found
        V->>M: one corrective retry
    end
    API-->>UI: stream answer, sources and action card
```

### Action lifecycle

Cancel, refund and address-change tools never act directly. They create a proposed action that the customer confirms;
the server re-checks policy at that moment and claims the action atomically, so a double click can't refund twice.

```mermaid
stateDiagram-v2
    [*] --> awaiting_confirmation: tool proposes action
    awaiting_confirmation --> declined: customer declines
    awaiting_confirmation --> expired: superseded
    awaiting_confirmation --> failed: policy no longer allows it
    awaiting_confirmation --> executed: customer confirms, policy re-checked
    awaiting_confirmation --> awaiting_approval: refund over $500 confirmed, quantity reserved
    awaiting_approval --> executed: specialist approves
    awaiting_approval --> rejected: specialist rejects, quantity released
    executed --> [*]
    declined --> [*]
    expired --> [*]
    failed --> [*]
    rejected --> [*]
```

### Human handover

```mermaid
flowchart LR
    A["Conversation<br/>status: ai"] -- "customer asks for a person,<br/>safety issue, legal threat,<br/>or Lumi escalates" --> H["status: human<br/>ticket opened"]
    H -- "specialist replies in the same chat<br/>(customer polls every 4 s)" --> H
    H -- "Hand back to Lumi<br/>(specialist messages kept in context)" --> A
    H -- "Mark resolved" --> X["status: closed"]
```

### Project layout

```
backend/
  app/             FastAPI app: agent loop, tools, commerce, policies, RAG, guardrails, LLM client, SQLite
  knowledge_base/  help-center articles (markdown) used for retrieval
  evals/           29 scenarios run against the real model; reports in evals/results/
  tests/           114 deterministic tests with a scripted fake model
frontend/
  src/pages/       SignIn, Chat (customer), Console (support team)
  src/components/  ChatMessage, ActionCard, OrdersPanel
demo/              scripted Playwright recorder and the demo video
docs/              project plan, engineering log, README images
```

### One turn of the agent, step by step

1. *Guardrails.* Card numbers, CVVs, passwords and SSNs are redacted before anything is stored or sent to the model.
   An explicit request for a person hands over immediately, with no model round-trip.
2. *Retrieval.* Every turn searches the help center (hybrid BM25 + embeddings). Off-topic questions retrieve nothing
   rather than noise.
3. *Order prefetch.* Orders the customer names (`LH-1042`, `#1042`, "order 1042") are looked up through the same tool
   pipeline, so the model never has to guess order facts.
4. *Turn briefing.* Excerpts, order facts, the current status of every request in the chat, and hints from a small
   intent detector (cancel / refund / damaged / safety / legal / ticket) go to the model as one system message.
5. *Tool loop.* The model calls tools (streamed). Bad arguments come back as structured errors it can fix.
6. *Verify.* Deterministic checks catch the failure modes we measured: order IDs it never looked up, "it's done" while
   a confirmation is pending, skipping a requested action, answers not backed by any source, contradicting a
   Final Sale/window rule, asking to confirm something already done. The model gets one corrective retry per issue.
   Safety reports and legal threats always reach a human, even if the model doesn't hand over.
7. *Answer.* Citations are validated; sources the answer is demonstrably based on are attributed even without `[n]`.

## Safety model

- **Rules live in code** (`policies.py`): return windows (30 days; 15 for electronics; 45 for Gold on non-electronics),
  Final Sale, cancellable statuses, the $500 approval threshold. The model explains decisions; it doesn't make them.
- **Tools are scoped** to the authenticated customer. Another customer's order is "not found", even under prompt injection.
- **Two-step actions.** Cancel/refund/address tools only *propose*. Execution happens when the customer presses Confirm,
  re-checks policy at that moment, and claims the action atomically (no double refunds from double clicks).
- **Claims must be corroborated.** A "damaged" or "wrong item" refund reason (which unlocks Final Sale items, longer
  windows and shipping refunds) is rejected unless the customer actually said so.
- **Human approval** for refunds over $500; quantities are reserved while under review and released if rejected.
- Hashed session tokens, role separation (customer vs staff), per-customer rate limit, input limits, an audit log of
  every state change, no stack traces in responses, no raw HTML rendering of model output.

## Testing and evaluation

```bash
cd backend
python -m pytest                 # 114 deterministic tests (scripted fake model): policies, tools, RAG, guardrails, API flows
python -m evals.run_evals        # 29 scenarios against the real model; writes evals/results/latest.{md,json}
```

The eval harness runs each scenario through the real HTTP API on a fresh database and checks what actually happened:
tools called, actions proposed and their amounts, outcome after confirming, escalation, cited sources and reply
content. See `docs/ENGINEERING_LOG.md` for how the pass rate moved (50% → 75% → 93%+) and which failures drove which
changes; the latest report is in `backend/evals/results/latest.md`.

## Configuration

All settings are environment variables with the `SUPPORT_` prefix (or `backend/.env`); see `backend/.env.example`.
To use OpenAI instead of Ollama set `SUPPORT_LLM_BASE_URL`, `SUPPORT_LLM_MODEL`, `SUPPORT_LLM_API_KEY` and an embedding
model. The app never reads `OPENAI_API_KEY` on its own, so it can't run up costs by accident.

## Known limitations

- Demo sign-in: anyone can open any demo account or the console. Real deployments need real authentication.
- Single process: per-conversation locks and the rate limiter are in memory; SQLite is the only store.
- Customers receive specialist replies by polling every 4 s (SSE is used for the AI's own streaming).
- The 3B model is the weakest link. The guardrails make it safe, but phrasing quality and edge-case reasoning improve a
  lot with a larger model, which is a config change.
- Carriers, payments and email are mocked in SQLite; nothing leaves the machine.

Project plan: `docs/PLAN.md`. Decisions and evidence: `docs/ENGINEERING_LOG.md`.
