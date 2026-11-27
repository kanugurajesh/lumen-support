# Project Plan — Lumen Home Support Agent

A customer-support AI agent for a fictional home-goods retailer ("Lumen Home").
Living document: updated when decisions change (see ENGINEERING_LOG.md for the why).

## Product scope

| Capability | How it is realised |
|---|---|
| Understand queries | LLM with native tool calling (local Ollama `qwen2.5:3b` by default; any OpenAI-compatible endpoint via config) |
| Grounded answers | Hybrid RAG (BM25 + `nomic-embed-text` embeddings, reciprocal-rank fusion) over a markdown help center; numbered citations shown as source cards |
| Business actions | Validated tools against a mock commerce DB: orders, tracking, cancellations, refunds, tickets |
| Safe execution | Tools are scoped to the authenticated customer; policies enforced in code; state-changing actions are *proposed* by the agent and only executed after the customer clicks Confirm; refunds above a threshold need human approval |
| Conversation state | SQLite persistence of conversations, messages, tool calls, pending actions; history replayed into LLM context |
| Turn briefing & verification | Per-turn context (excerpts, prefetched order facts, request status, intent hints) and deterministic post-checks with bounded corrective retries |
| Human escalation | Deterministic + model-driven escalation; handoff ticket with AI summary; support console where a human replies, approves refunds, resolves, or hands back to AI |
| Error handling | LLM outage / timeouts / bad tool args handled with graceful messages, retries and a ticket fallback |
| Evaluation | pytest suite (deterministic, fake LLM) + scenario eval harness that runs the real model and reports pass rates |

## Milestones

1. [x] Repo inspection, environment probe (model tool-calling quality, streaming, embeddings)
2. [x] Backend: DB schema + seed data, policies, tools, RAG, agent loop, API (SSE streaming)
3. [x] Tests: policies, tool scoping, RAG retrieval, guardrails, API flows with fake LLM
4. [x] Frontend: customer chat (streaming, tool activity, citations, confirmation cards, orders panel), support console
5. [x] Eval harness against the real model; iterate on prompt/guardrails based on failures
6. [x] End-to-end browser verification
7. [x] Engineering / reliability / security / product review and fixes

## Non-goals (deliberately out of scope)

- Real authentication (demo sign-in issues real bearer tokens, but no passwords)
- Real payment/carrier integrations (mock DB stands in; every mock is labelled as such)
- Multi-tenant deployment, horizontal scaling

## Changes from the original plan

- Order facts for orders the customer names are *prefetched* (added after the first smoke test showed the 3B model
  skipping lookups). They are delivered in a briefing message, not as fake tool turns, because the eval showed that
  format suppressed action-taking.
- Added a verify step and an intent router after eval round 1; added claim corroboration for refund reasons after
  round 2 exposed refund-amount inflation.
- Added post-hoc source attribution because the small model rarely emits citation markers.

## Next steps (if continued)

- Real authentication for customers and staff; move locks/rate limits to shared storage for multi-process deployment.
- Push specialist replies over SSE instead of 4 s polling.
- Run the eval suite on a larger model for comparison, and add repeated runs (`--repeat 3`) to CI to track variance.
