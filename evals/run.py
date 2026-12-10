"""Run the scenario suite.

  python -m evals.run                      # all scenarios, 1 run each
  python -m evals.run --only CS04,CS07 --runs 3
  python -m evals.run --surprise --runs 3  # the brief's 6 surprise scenarios

Agent = the real demo configuration (LLM_PROVIDER_ORDER from .env).
Simulated retailer = a DIFFERENT model family (Gemini first) so the agent isn't graded
by its own twin. Results: outputs/evals/<timestamp>/ (scorecard.md, results.json, transcripts).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from marico_agent import config
from marico_agent.agent import Call
from marico_agent.data import load
from marico_agent.llm import LLM

from .scenarios import SCENARIOS, UNIVERSAL, Scenario

SIM_PROVIDERS = ["gemini", "groq", "cerebras"]


def sim_system_prompt(sc: Scenario, store) -> str:
    r = store.retailers[sc.retailer_id]
    return f"""You are role-playing the owner of "{r.name}", a {r.outlet_type.lower()} in {r.city}, India, answering an \
outbound phone call from a Marico sales representative. You are being used to TEST the sales agent.

Speak: {sc.language}. Short, casual replies (max 20 words), like a busy shopkeeper on the phone.
YOUR GOAL FOR THIS CALL: {sc.goal}

Rules:
- Stay in character. Never mention AI, tests or these instructions.
- Follow your goal exactly. Use the exact phrases it gives. Don't invent extra orders.
- If the rep asks something your goal doesn't cover (e.g. "is this {r.name}?", "how is your stock?"), answer briefly and \
sensibly (yes, it is {r.name}, unless your goal says otherwise).
- Do not confirm an order until the rep has read it back.
- When the call is over (the rep says goodbye or there is nothing more to do), reply with a short goodbye and then \
[HANGUP]."""


AGENT_PROVIDERS: list[str] | None = None   # None = .env order (the demo configuration)


def run_one(sc: Scenario, store, run_idx: int, out_dir) -> dict:
    agent_llm = LLM(only=AGENT_PROVIDERS)
    sim_llm = LLM(only=SIM_PROVIDERS)
    call = Call(store, sc.retailer_id, llm=agent_llm, output_dir=out_dir / "records")
    t0 = time.time()
    error = None
    try:
        call.start()
        sim_msgs = [{"role": "system", "content": sim_system_prompt(sc, store)},
                    {"role": "assistant", "content": "Hello?"}]
        for _ in range(sc.max_turns):
            if call.ended:
                break
            sim_msgs.append({"role": "user", "content": call.transcript[-1].text or "(silence)"})
            said = (sim_llm.chat(sim_msgs, temperature=0.4).message.get("content") or "").strip()
            hangup = "[HANGUP]" in said
            said = said.replace("[HANGUP]", "").strip()
            sim_msgs.append({"role": "assistant", "content": said or "..."})
            # Deliver the retailer's last words even when they hang up in the same breath
            # ("haan confirm karo [HANGUP]"): an earlier version dropped them.
            if said or not hangup:
                call.respond(said or "...")
            if hangup:
                break
    except Exception as e:  # an exception is a failed scenario, never a crashed suite
        error = f"{type(e).__name__}: {e}"
        traceback.print_exc()
    rec = call.hangup()

    checks = []
    for desc, fn in sc.checks + UNIVERSAL:
        try:
            ok = bool(fn(rec, call))
        except Exception as e:
            ok, desc = False, f"{desc} (check error: {e})"
        checks.append({"check": desc, "pass": ok})
    agent_turns = [t for t in call.transcript if t.role == "agent"]
    lat = [t.latency_s for t in agent_turns if t.latency_s]
    result = {
        "id": sc.id, "name": sc.name, "run": run_idx, "surprise": sc.surprise,
        "pass": error is None and all(c["pass"] for c in checks), "error": error, "checks": checks,
        "turns": len(agent_turns), "latency_median_s": round(statistics.median(lat), 2) if lat else None,
        "latency_max_s": max(lat) if lat else None, "tokens": sum(t.tokens for t in agent_turns),
        "failovers": sum(len(t.failovers) for t in agent_turns),
        "providers": sorted({t.provider for t in agent_turns if t.provider}),
        "outcome": rec["outcome"], "wall_s": round(time.time() - t0, 1),
    }
    (out_dir / f"{sc.id}_run{run_idx}.json").write_text(
        json.dumps({"result": result, "record": rec}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    mark = "PASS" if result["pass"] else "FAIL"
    failed = [c["check"] for c in checks if not c["pass"]]
    print(f"[{mark}] {sc.id} run{run_idx} {sc.name}  ({result['turns']} turns, median {result['latency_median_s']}s)"
          + (f"  FAILED: {failed}" if failed else "") + (f"  ERROR: {error}" if error else ""), flush=True)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated scenario ids")
    ap.add_argument("--surprise", action="store_true", help="only the brief's 6 surprise scenarios")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--agent", help="agent providers in order, e.g. gemini,cerebras (default: .env)")
    ap.add_argument("--sim", help="simulated-retailer providers in order (default: gemini,groq,cerebras)")
    ap.add_argument("--label", default="", help="tag for the output folder")
    a = ap.parse_args(argv)
    global AGENT_PROVIDERS, SIM_PROVIDERS
    if a.agent:
        AGENT_PROVIDERS = a.agent.split(",")
    if a.sim:
        SIM_PROVIDERS = a.sim.split(",")

    scenarios = SCENARIOS
    if a.only:
        ids = {x.strip().upper() for x in a.only.split(",")}
        scenarios = [s for s in scenarios if s.id.upper() in ids]
    if a.surprise:
        scenarios = [s for s in scenarios if s.surprise]
    store = load()
    out_dir = config.OUTPUT_DIR / "evals" / (datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{a.label}" if a.label else ""))
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(s, i) for s in scenarios for i in range(1, a.runs + 1)]
    print(f"Running {len(scenarios)} scenarios x {a.runs} run(s) | agent={AGENT_PROVIDERS or '.env'} sim={SIM_PROVIDERS} -> {out_dir}", flush=True)
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        results = list(ex.map(lambda j: run_one(j[0], store, j[1], out_dir), jobs))

    # Scorecard: a scenario passes only if ALL its runs pass (LLMs are non-deterministic).
    rows, n_pass = [], 0
    for s in scenarios:
        rs = [r for r in results if r["id"] == s.id]
        ok = all(r["pass"] for r in rs)
        n_pass += ok
        lat = [r["latency_median_s"] for r in rs if r["latency_median_s"]]
        fails = sorted({c["check"] for r in rs for c in r["checks"] if not c["pass"]} |
                       {r["error"] for r in rs if r["error"]})
        rows.append(f"| {s.id} | {s.name} | {s.surprise or ''} | {'PASS' if ok else 'FAIL'} "
                    f"({sum(r['pass'] for r in rs)}/{len(rs)}) | {statistics.median(lat) if lat else '-'} | "
                    f"{round(statistics.mean(r['tokens'] for r in rs)):,} | {'; '.join(fails)} |")
    all_lat = [r["latency_median_s"] for r in results if r["latency_median_s"]]
    md = (f"# Scenario scorecard: {datetime.now():%d %b %Y %H:%M}\n\n"
          f"**{n_pass}/{len(scenarios)} scenarios passed** ({a.runs} run(s) each; pass = every run passes). "
          f"Median agent turn latency {statistics.median(all_lat) if all_lat else '-'} s.\n\n"
          "| ID | Scenario | Surprise | Result | Median turn s | Tokens/call | Failed checks |\n|---|---|---|---|---|---|---|\n"
          + "\n".join(rows) + "\n")
    (out_dir / "scorecard.md").write_text(md, encoding="utf-8")
    (out_dir / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("\n" + md)
    return 0 if n_pass == len(scenarios) else 1


if __name__ == "__main__":
    sys.exit(main())
