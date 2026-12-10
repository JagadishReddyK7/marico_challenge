"""Print transcripts (with tool calls) of eval runs.  python scripts/show_eval.py [run_dir] [ID ...]"""
import glob, json, os, sys
d = sys.argv[1] if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else max(glob.glob("outputs/evals/*/"), key=os.path.getmtime)
ids = [a for a in sys.argv[1:] if not os.path.isdir(a)]
for f in sorted(glob.glob(os.path.join(d, "*_run*.json"))):
    data = json.load(open(f, encoding="utf-8"))
    r = data["result"]
    if (ids and r["id"] not in ids) or (not ids and r["pass"]):
        continue
    print(f"\n######## {r['id']} {r['name']} pass={r['pass']} failed={[c['check'] for c in r['checks'] if not c['pass']]} {r['error'] or ''}")
    for t in data["record"]["transcript"]:
        for x in t.get("tools", []):
            print(f"      [tool] {x['tool']}({json.dumps(x['args'], ensure_ascii=False)[:110]}) -> {json.dumps(x['result'], ensure_ascii=False)[:120]}")
        fo = f" FAILOVER{t['failovers']}" if t.get("failovers") else ""
        print(f"  {t['role'][:3].upper()} [{t['language']}|{t.get('provider','')}{fo}] {t['text'][:220]}")
    print("  OUTCOME:", data["record"]["outcome"], "| callbacks:", len(data["record"]["callbacks"]), "| issues:", [i["type"] for i in data["record"]["issues"]])
