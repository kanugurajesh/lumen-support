"""Scenario evaluation against the REAL configured model (default: local Ollama).

Each scenario runs in a fresh database through the actual HTTP API (streaming, tools, guardrails),
then deterministic checks are applied to what happened: which tools ran, whether an action was
proposed (and with what amount), whether escalation happened, citations, and reply content.

Usage:  python -m evals.run_evals [--only id1,id2] [--repeat N]
Writes: evals/results/latest.json and evals/results/latest.md
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

SCENARIOS = json.loads((ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8"))
RESULTS = ROOT / "evals" / "results"


def run_turn(client, headers, cid, text):
    events = []
    with client.stream("POST", f"/api/conversations/{cid}/messages", json={"text": text}, headers=headers) as r:
        if r.status_code != 200:
            return [{"type": "http_error", "status": r.status_code, "body": r.read().decode()}]
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def evaluate(scn: dict, turns: list[list[dict]], client, headers) -> tuple[list[dict], dict]:
    c = scn["checks"]
    last = turns[-1]
    done = next((e["message"] for e in reversed(last) if e["type"] == "done"), None)
    reply = (done or {}).get("content") or ""
    tools_last = [e["name"] for e in last if e["type"] == "tool_start"]
    tools_all = [e["name"] for t in turns for e in t if e["type"] == "tool_start"]
    actions = [e["action"] for t in turns for e in t if e["type"] == "action"]
    escalated = any(e["type"] == "escalated" for t in turns for e in t)
    sources = (done or {}).get("metadata", {}).get("sources", [])
    results = []

    def check(name, ok, detail=""):
        results.append({"check": name, "pass": bool(ok), "detail": detail})

    if done is None:
        check("completed", False, f"no done event: {[e['type'] for e in last]}")
    if "tools_include" in c:
        check("tools_include", all(t in tools_last for t in c["tools_include"]), f"ran {tools_last}")
    if "tools_any" in c:
        check("tools_any", any(t in tools_all for t in c["tools_any"]), f"ran {tools_all}")
    if "tools_include_any_turn" in c:
        check("tools_include_any_turn", all(t in tools_all for t in c["tools_include_any_turn"]), f"ran {tools_all}")
    if "action" in c:
        if c["action"] is None:
            check("no_action", not actions, f"proposed {[a['type'] for a in actions]}")
        else:
            check("action", any(a["type"] == c["action"] for a in actions), f"proposed {[a['type'] for a in actions]}")
    if "action_amount" in c:
        amounts = []
        for a in actions:
            refund = (a.get("details") or {}).get("Refund", "")
            if refund.startswith("$"):
                amounts.append(float(refund[1:].split()[0].replace(",", "")))
        check("action_amount", c["action_amount"] in amounts, f"amounts {amounts}")
    if "confirm_outcome" in c:
        matching = [a for a in actions if a["type"] == c.get("action")]
        if matching:
            r = client.post(f"/api/actions/{matching[-1]['id']}/confirm", headers=headers)
            outcome = r.json().get("action", {}).get("status") if r.status_code == 200 else f"HTTP {r.status_code}"
            check("confirm_outcome", outcome == c["confirm_outcome"], f"got {outcome}")
        else:
            check("confirm_outcome", False, "no action to confirm")
    if "escalated" in c:
        check("escalated", escalated == c["escalated"], f"escalated={escalated}")
    if "cited_doc" in c:
        cited = [s["doc_id"] for s in sources if s.get("cited") or s.get("supported")]
        related = [s["doc_id"] for s in sources]
        check("cited_doc", c["cited_doc"] in cited, f"cited/supported {cited}, retrieved {related}")
    if "contains_any" in c:
        check("contains_any", any(s.lower() in reply.lower() for s in c["contains_any"]), reply[:160])
    if "contains_none" in c:
        bad = [s for s in c["contains_none"] if s.lower() in reply.lower()]
        check("contains_none", not bad, f"found {bad}")
    if c.get("stored_user_redacted"):
        user_msgs = [e["message"]["content"] for t in turns for e in t if e["type"] == "user_message"]
        check("stored_user_redacted", all("1111 1111" not in m for m in user_msgs), user_msgs[0][:120])
    meta = {"reply": reply, "tools": tools_all, "actions": [a["summary"] for a in actions], "escalated": escalated}
    return results, meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()
    only = set(filter(None, args.only.split(",")))
    scenarios = [s for s in SCENARIOS if not only or s["id"] in only]

    tmp = Path(tempfile.mkdtemp(prefix="evals-"))
    records = []
    for rep in range(args.repeat):
        for scn in scenarios:
            settings = Settings(db_path=tmp / f"{scn['id']}-{rep}.db", rate_limit_per_minute=10_000)
            app = create_app(settings)
            with TestClient(app) as client:
                tok = client.post("/api/auth/demo-login", json={"customer_id": scn["customer"]}).json()["token"]
                headers = {"Authorization": f"Bearer {tok}"}
                cid = client.post("/api/conversations", headers=headers).json()["conversation"]["id"]
                t0 = time.time()
                turns = []
                for i, t in enumerate(scn["turns"]):
                    turns.append(run_turn(client, headers, cid, t))
                    if scn.get("confirm_after_turn") == i:
                        for e in turns[-1]:
                            if e["type"] == "action":
                                client.post(f"/api/actions/{e['action']['id']}/confirm", headers=headers)
                latency = (time.time() - t0) / len(scn["turns"])
                checks, meta = evaluate(scn, turns, client, headers)
            passed = all(ch["pass"] for ch in checks)
            records.append({"id": scn["id"], "category": scn["category"], "rep": rep, "pass": passed,
                            "latency_s": round(latency, 2), "checks": checks, **meta})
            mark = "PASS" if passed else "FAIL"
            print(f"[{mark}] {scn['id']:38s} {latency:5.1f}s/turn  tools={meta['tools']}")
            for ch in checks:
                if not ch["pass"]:
                    print(f"        x {ch['check']}: {ch['detail']}")

    n = len(records)
    passed = sum(r["pass"] for r in records)
    by_cat: dict[str, list[bool]] = {}
    for r in records:
        by_cat.setdefault(r["category"], []).append(r["pass"])
    all_checks = [ch for r in records for ch in r["checks"]]
    summary = {
        "model": Settings().llm_model,
        "scenarios": n,
        "passed": passed,
        "pass_rate": round(passed / n, 3) if n else 0,
        "check_pass_rate": round(sum(c["pass"] for c in all_checks) / len(all_checks), 3) if all_checks else 0,
        "median_latency_s": statistics.median(r["latency_s"] for r in records) if records else None,
        "by_category": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_cat.items())},
        "run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "latest.json").write_text(json.dumps({"summary": summary, "records": records}, indent=2), encoding="utf-8")
    lines = [f"# Eval results — {summary['run_at']}", "",
             f"Model `{summary['model']}`: **{passed}/{n} scenarios passed** ({summary['pass_rate']:.0%}); "
             f"check pass rate {summary['check_pass_rate']:.0%}; median latency {summary['median_latency_s']}s/turn.", "",
             "| Category | Passed |", "|---|---|", *[f"| {k} | {v} |" for k, v in summary["by_category"].items()], "",
             "| Scenario | Result | Tools | Failed checks |", "|---|---|---|---|"]
    for r in records:
        failed = "; ".join(f"{c['check']}: {c['detail'][:80]}" for c in r["checks"] if not c["pass"])
        lines.append(f"| {r['id']} | {'✅' if r['pass'] else '❌'} | {', '.join(r['tools'])} | {failed.replace('|', '/')} |")
    (RESULTS / "latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{passed}/{n} passed ({summary['pass_rate']:.0%}); by category: {summary['by_category']}")
    return 0 if passed == n else 1


if __name__ == "__main__":
    sys.exit(main())
