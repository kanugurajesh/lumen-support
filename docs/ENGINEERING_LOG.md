# Engineering Log

Newest entries at the bottom. Each entry: decision, evidence, consequences.

## 2026-11-26 — Environment probe & stack choice

**Evidence**
- Empty repository. Node 24, Python 3.13 (FastAPI, pydantic, openai SDK, pytest already installed).
- `OPENAI_API_KEY` present, but using it costs money → not used without authorization.
- Local Ollama with `qwen2.5:3b` (tools capable) and `nomic-embed-text`; RTX 3050 4 GB.
- Probe: 5/5 correct tool selections on representative queries (order lookup, policy search,
  cancel, small talk → no tool, angry → escalate). ~0.5 s per call warm, ~8 s cold load.
- Ollama's OpenAI-compatible endpoint streams tool calls correctly (`finish_reason=tool_calls`).

**Decisions**
- **LLM:** OpenAI-compatible client, default local Ollama `qwen2.5:3b` → zero cost, fully offline.
  Switching to OpenAI/any compatible gateway is config-only (`LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`).
- **Backend:** Python + FastAPI + stdlib `sqlite3`. Custom agent loop instead of a framework:
  the loop is ~200 lines, and owning it lets us enforce guardrails between steps.
- **Frontend:** React + Vite + TypeScript, served by FastAPI in production build.
- **Small-model compensation:** a 3B model will make mistakes, so correctness must not depend on it:
  - policies (eligibility, refund windows, amounts) are enforced in tool code;
  - tools are scoped to the signed-in customer (model cannot reach other customers' data even if prompt-injected);
  - state-changing tools only *propose* actions; the customer confirms in the UI;
  - retrieval runs on every turn and is injected as context (not left to the model's discretion), with the search tool available for re-queries;
  - deterministic escalation triggers (explicit "human please", repeated failures) back up the model's own escalation tool.

## 2026-11-26 — Retrieval calibration

Probed 17 queries against the hybrid retriever. Off-topic queries ("who won the world cup", "hello") peak at cosine
0.51 / BM25 0.0; relevant top hits are >= 0.61 / >= 3.7. Gate set at cosine 0.60 OR BM25 3.0, so off-topic turns get
*no* context instead of misleading context. Covered by `tests/test_rag.py` (incl. a live-embedding test that skips
when Ollama is down).

## 2026-11-26 — First real-model smoke test: the model skips lookups

"Can I return the vase from LH-1031?" was answered without any tool call, with invented eligibility and dates. The
"order mentioned but not looked up" guard passed it because LH-1031 appeared in an earlier `list_my_orders` result.
**Decision:** orders the customer names are prefetched deterministically through the normal tool pipeline (persisted,
visible in the trace). The model still decides every other tool call.

## 2026-11-26 — Eval harness, round 1: 14/28 (50%)

Built `evals/run_evals.py` (28 scenarios, deterministic checks on real behaviour through the HTTP API).
Failure analysis:
- **All action scenarios failed.** The prefetch was injected as fake assistant tool-call turns, and the 3B model then
  treated the turn as finished and answered in prose instead of calling `cancel_order`/`request_refund`. The earlier
  smoke test (no prefetch) had cancelled fine, so the prefetch *format* was the regression.
- Safety/legal messages were not escalated.
- Correct policy answers but no `[n]` markers, so citation checks failed.
- "Do you offer gift wrapping?" was answered with a made-up policy.

**Changes:** prefetched facts moved into a per-turn *briefing* system message along with retrieval excerpts and
routing hints from a small regex intent detector (cancel/refund/address/safety/legal). Added a verify-and-nudge step
when an explicitly requested action tool wasn't called. Added post-hoc attribution: a source counts as
"supported" when the answer shares distinctive terms and a specific number with it. The UI labels these
"Based on", which is honest about what we can show.

## 2026-11-26 — Round 2: 21/28 (75%), found a real business-logic risk

All action tools were now called, but **3 refund amounts were wrong**: for "doesn't fit" the model picked
`wrong_item`, which adds the $79 white-glove shipping to the refund; for "return everything" it picked a damage
reason, which extends the electronics window, so an ineligible $299 purifier became refundable. That is a money
leak caused by the model inferring facts on the customer's behalf.
**Decision:** the tool now *requires corroboration*. Damage/wrong-item reasons are rejected unless the customer's own
messages say so (`ToolContext.customer_said`). Also: named products are matched to SKUs and briefed; ticket
requests and missing `list_my_orders` get nudges; safety/legal get one nudge, then the loop escalates itself; an
ungrounded answer to a question gets one "cite or say you don't know" nudge.

## 2026-11-26 — Round 3: 26/28 (93%)

Remaining: (1) "Can I get a refund for the clearance vase?" answered "Sure", despite `returnable: false` in the
briefing JSON; (2) gift-wrapping reply became a non-answer after the nudge. Fixes: non-returnable named items are
called out explicitly in the briefing, and the verifier checks that the reply acknowledges the blocker; the
"don't know" nudge now says what to write.

## 2026-11-26 — Browser testing findings

- **Stale state bug:** after a cancellation was confirmed, a follow-up answer told the customer to "press Confirm"
  again; the model anchored on the earlier tool result. Fix: the briefing carries the authoritative status of every
  request in the conversation, plus a verifier that blocks "confirm" prompts when nothing is pending. Regression test
  plus a new eval scenario (`followup_after_confirmed_cancel`).
- Safety replies didn't always tell the customer to unplug the product; that line is now appended deterministically.
- Handover tickets had one-line descriptions when the model skipped the summary; they now fall back to the
  customer's own recent messages.
- UI: proxy 502 surfaced as "Bad Gateway" (now a clear message plus retry), a loading flash showed "no orders", a
  horizontal overflow from the off-canvas drawers on mobile, and a missing error boundary.
- `uvicorn --reload` hung on reload while browser polling connections were open, so the dev server silently ran stale
  code. Run without `--reload` (and with `--timeout-graceful-shutdown`).

## 2026-11-26 — Review fixes

- **Double execution race:** two concurrent Confirm requests could both pass the status check and refund twice.
  Fixed by atomically claiming the action (conditional `UPDATE ... WHERE status='awaiting_confirmation'` as the first
  statement of the transaction) for customer confirms and staff approvals; covered by a 6-thread test.
- Per-turn state was briefly stored on the shared `Agent` instance (unsafe under concurrency); moved to parameters.
- SKUs leaked into customer replies; the prompt now forbids internal ids.

**Trade-offs accepted:** the regex intent router has false positives (e.g. any "cancel" + order ref nudges
`cancel_order`). This is safe because tools only *propose* and enforce eligibility themselves; the cost is an extra
tool call, not a wrong action.

## 2026-11-26 — Round 5 (final code): 29/29 (100%)

All 29 scenarios pass on `qwen2.5:3b` (median ~3.4 s/turn on an RTX 3050). Progression: 50% → 75% → 93% → 100%.
Caveat: this is one run. Round-to-round results showed real variance (the final-sale scenario passed in round 2 and
failed in round 3), so the next step is `--repeat 3` to measure stability rather than trusting a single 100%.
Report: `backend/evals/results/latest.md`.

## 2026-11-26 — Demo recording as a test: six more bugs

Recorded a scripted, chaptered walkthrough (`demo/record_demo.py`, real model, isolated servers on :8010/:8011) and
reviewed it frame by frame. The eval suite had passed 29/29, but watching full conversations exposed issues the
deterministic checks didn't cover:

- **Phantom confirmation:** after correctly refusing a Final Sale refund, Lumi told the customer to "confirm the
  refund by pressing the confirm button". The stale-confirmation regex matched `press` but not `pressing`. Broadened.
- **Internal codes leaked** ("sku DEC-CVS-03", `changed_mind`) despite the prompt. Now scrubbed deterministically
  from customer-facing text (`_sanitize`), since prompt rules alone don't hold on a 3B model.
- **Duplicate proposal cards:** a nudge made the model call `request_refund` a second time, superseding the first card.
  Proposals are now idempotent (an identical open proposal is reused).
- **Ignored action nudges:** for "the rug arrived torn, I'd like a refund" the model twice ignored "call
  request_refund" and kept offering to "prepare a card". **Decision:** after a second miss, the loop makes the call
  itself with deterministically detected parameters (order, corroborated reason, named items). This is safe because
  action tools only propose; the customer still confirms. The console tags such calls "made by guardrail" so it's
  transparent which calls the model made.
- Stalled tracking wasn't mentioned: an explicit briefing hint now flags it.
- Source snippets showed raw markdown; they're now rendered as plain text.

Lesson: scenario evals with substring checks miss conversational quality problems (contradictions, leaked internals,
duplicate UI). Recording and watching whole flows is a worthwhile second test layer.

## 2026-11-26 — Last-line deterministic fallbacks

Takes 2 and 3 of the demo plus eval run 6 (28/29) showed the model sometimes repeats a mistake through both corrective
retries. For the two cases where that matters, the final reply is now fixed deterministically:

- **Ungrounded general answers** (e.g. inventing a gift-wrapping service): if a policy-style question is still not backed
  by any source after the nudge, the reply becomes an honest "I don't have information about that", with a ticket or a
  person offered. Replies that already admit not knowing are kept as written.
- **Phantom confirmations:** if nothing is awaiting confirmation, sentences asking the customer to press confirm or
  "proceed with the refund" are removed.

Principle reached after these iterations: *nudge first* (the model writes better text), *fall back deterministically*
when correctness is at stake. The fallbacks are logged (`Fallback action`, `Ungrounded answer replaced`) so their rate
can be monitored; a rising rate is a signal to change the model, not to add more rules.

**Regression caught by the eval (same day):** the first version of the "honest unknown" fallback replaced a correct
follow-up answer ("What items are in it?", answered from the order looked up a turn earlier) because only help-center
sources counted as support. The `multi_turn_memory` scenario failed (28/29) and the demo take running on that code was
stopped. Fix: answers that use specific facts from the conversation's tool results (order ids, product names, figures)
count as supported. Regression test added. This is exactly the failure mode deterministic fallbacks carry (a confident
rule with blind spots), which is why each one is narrow, logged and covered by tests.
