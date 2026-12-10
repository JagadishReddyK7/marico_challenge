"""Text-mode call. Interactive:  python scripts/chat.py R003
Scripted (one retailer line per arg after --):  python scripts/chat.py R003 -- "haan bolo" "..." """
import sys, json
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from marico_agent.data import load
from marico_agent.agent import Call

def show(turn):
    for t in turn.tools:
        print(f"    [tool] {t['tool']}({json.dumps(t['args'], ensure_ascii=False)}) -> {json.dumps(t['result'], ensure_ascii=False)[:220]}")
    fo = f" | FAILOVER: {turn.failovers}" if turn.failovers else ""
    print(f"AGENT [{turn.language} | {turn.provider} | {turn.latency_s}s | {turn.tokens} tok{fo}]: {turn.text}")

args = sys.argv[1:]
rid = args[0] if args else "R003"
script = args[args.index("--") + 1:] if "--" in args else None
call = Call(load(), rid)
print(f"=== {call.call_id} -> {call.retailer.name} ({call.retailer.language}) ===")
show(call.start())
lines = iter(script) if script is not None else None
while not call.ended:
    try:
        said = next(lines) if lines else input("RETAILER: ")
    except (StopIteration, EOFError):
        break
    if lines:
        print(f"RETAILER: {said}")
    show(call.respond(said))
rec = call.hangup()
o = rec["order"]
print(f"\n=== OUTCOME: {rec['outcome']} | ended_by={call.ended_by} | identity={rec['identity_verified']}")
if o:
    print(f"    ORDER {o['status']}: {[(l['sku'], l['quantity']) for l in o['lines']]} Rs {o['order_total_inr']} "
          f"unfulfilled={o['unfulfilled_demand']}")
for k in ("callbacks", "issues", "do_not_call"):
    if rec[k]:
        print(f"    {k}: {json.dumps(rec[k], ensure_ascii=False)}")
