"""FastAPI backend: call API, voice proxy, mock OMS, sales-ops dashboard, web console.

Run:  .venv\\Scripts\\python -m uvicorn server:app --port 8000
Open: http://localhost:8000      API docs: http://localhost:8000/docs

Design notes:
- One HTTP request per conversational turn (no WebSockets): simpler, enough for a
  prototype with one browser call at a time (DECISIONS: PLAN v2 item 9).
- Sessions live in memory; every finished call is persisted as JSON by the agent.
- Voice keys (Sarvam) never reach the browser; the browser sends audio, gets text and audio back.
"""
from __future__ import annotations

import glob
import json
import threading
from collections import Counter, defaultdict

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from marico_agent import config, oms, voice
from marico_agent.agent import LANG_NAMES, Call
from marico_agent.data import load
from marico_agent.planner import call_brief, call_queue

app = FastAPI(title="Marico AI Telecalling Agent", version="1.0")
STORE = load()
CALLS: dict[str, Call] = {}
LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)
WEB = config.ROOT / "web"


# ------------------------------------------------------------------ helpers
def call_state(c: Call, turn=None) -> dict:
    o = c.order
    st = {
        "call_id": c.call_id, "retailer_id": c.retailer.id, "retailer_name": c.retailer.name,
        "identity_verified": c.identity_verified, "ended": c.ended,
        "retailer_language": c.retailer_language, "agent_language": c.language,
        "retailer_language_name": LANG_NAMES.get(c.retailer_language, "English"),
        "order": {**o.summary(), "status": o.status, "order_id": o.order_id,
                  "unfulfilled": o.unfulfilled, "record": o.to_record() if o.status == "confirmed" else None},
        "callbacks": c.outcomes["callbacks"], "issues": c.outcomes["issues"],
        "do_not_call": c.outcomes["do_not_call"], "end": c.outcomes["end"],
        "oms": getattr(c, "oms_ack", None),
    }
    if turn is not None:
        st["agent"] = {"text": turn.text, "language": turn.language, "latency_s": turn.latency_s,
                       "provider": turn.provider, "tokens": turn.tokens, "failovers": turn.failovers,
                       "tools": [{"tool": t["tool"], "args": t["args"], "result": t["result"]} for t in turn.tools]}
    return st


def _push_to_oms(c: Call):
    """Push a confirmed order to the OMS once (idempotent on order_id)."""
    if c.order.status == "confirmed" and not getattr(c, "oms_ack", None):
        try:
            c.oms_ack = oms.submit(c.order.to_record())
        except Exception as e:   # never lose the order because the OMS hiccuped: flag for retry
            c.oms_ack = {"status": "error", "error": str(e), "retry": True}


def get_call(call_id: str) -> Call:
    c = CALLS.get(call_id)
    if c is None:
        raise HTTPException(404, "Unknown call")
    return c


# ------------------------------------------------------------------ planning
@app.get("/api/queue")
def api_queue():
    """Today's call queue: whom to call, when, and why (Deliverable C: 'when to call')."""
    return [p.__dict__ for p in call_queue(STORE)]


@app.get("/api/retailers/{rid}/brief")
def api_brief(rid: str):
    if rid not in STORE.retailers:
        raise HTTPException(404, "Unknown retailer")
    b = call_brief(STORE, rid)
    r = STORE.retailers[rid]
    return {"retailer": {k: getattr(r, k) for k in ("id", "name", "city", "state", "language", "outlet_type",
                                                     "segment", "distributor_id", "calling_window", "do_not_call",
                                                     "purchase_frequency_days", "typical_order_value",
                                                     "cross_sell_opportunity")},
            "focus": [s.__dict__ for s in b.focus_skus], "out_of_stock_due": [s.__dict__ for s in b.out_of_stock_due],
            "cross_sell": b.cross_sell.__dict__ if b.cross_sell else None}


# ------------------------------------------------------------------ calls
class StartReq(BaseModel):
    retailer_id: str


class TurnReq(BaseModel):
    text: str


@app.post("/api/calls")
def api_start(req: StartReq):
    if req.retailer_id not in STORE.retailers:
        raise HTTPException(404, "Unknown retailer")
    try:
        c = Call(STORE, req.retailer_id)
    except PermissionError as e:   # Do-Not-Call: blocked by rule, before any dialling
        raise HTTPException(403, str(e))
    CALLS[c.call_id] = c
    with LOCKS[c.call_id]:
        turn = c.start()
    return call_state(c, turn)


@app.post("/api/calls/{call_id}/turn")
def api_turn(call_id: str, req: TurnReq):
    c = get_call(call_id)
    if not req.text.strip():
        raise HTTPException(400, "Empty utterance")
    with LOCKS[call_id]:
        turn = c.respond(req.text.strip())
        _push_to_oms(c)
    return call_state(c, turn)


@app.post("/api/calls/{call_id}/hangup")
def api_hangup(call_id: str):
    c = get_call(call_id)
    with LOCKS[call_id]:
        c.hangup()
        _push_to_oms(c)
    return call_state(c)


@app.get("/api/calls/{call_id}")
def api_call(call_id: str):
    return call_state(get_call(call_id))


# ------------------------------------------------------------------ voice proxy
@app.get("/api/voice/status")
def api_voice_status():
    return {"sarvam": voice.available()}


@app.post("/api/voice/stt")
async def api_stt(file: UploadFile = File(...), language_code: str | None = Form(None)):
    audio = await file.read()
    if not audio:
        raise HTTPException(400, "Empty audio")
    try:
        return voice.stt(audio, file.filename or "audio.webm", language_code)
    except Exception as e:
        raise HTTPException(502, f"STT failed: {e}")


class TTSReq(BaseModel):
    text: str
    language_code: str


@app.post("/api/voice/tts")
def api_tts(req: TTSReq):
    try:
        return voice.tts(req.text, req.language_code)
    except Exception as e:
        raise HTTPException(502, f"TTS failed: {e}")


# ------------------------------------------------------------------ mock OMS
@app.post("/api/oms/orders")
def api_oms_submit(order: dict):
    """Distributor OMS intake (mock). Same contract the agent uses internally."""
    try:
        return oms.submit(order)
    except Exception as e:
        raise HTTPException(422, str(e))


@app.get("/api/oms/orders")
def api_oms_list():
    if not oms.LEDGER.exists():
        return []
    return [json.loads(l) for l in oms.LEDGER.read_text(encoding="utf-8").splitlines() if l.strip()]


# ------------------------------------------------------------------ sales-ops dashboard
@app.get("/api/dashboard")
def api_dashboard():
    """Aggregates over completed calls in outputs/calls (live console + CLI calls)."""
    recs = []
    for f in glob.glob(str(config.OUTPUT_DIR / "calls" / "*.json")):
        try:
            recs.append(json.loads(open(f, encoding="utf-8").read()))
        except Exception:
            continue
    orders = [r["order"] for r in recs if r.get("order") and r["order"]["status"] == "confirmed"]
    outcomes = Counter((r.get("outcome") or {}).get("outcome", "unknown") for r in recs)
    cross = Counter((r.get("outcome") or {}).get("cross_sell", "n/a") for r in recs)
    unfulfilled = Counter()
    for r in recs:
        for u in ((r.get("order") or {}).get("unfulfilled_demand") or []):
            unfulfilled[(r["distributor_id"], u["sku"])] += u["units"]
    lines_per_order = [len(o["lines"]) for o in orders]
    vs_typical = []
    for o in orders:
        t = STORE.retailers[o["retailer_id"]].typical_order_value
        vs_typical.append(o["order_total_inr"] / t if t else 0)
    return {
        "calls": len(recs), "orders": len(orders),
        "conversion": round(len(orders) / len(recs), 3) if recs else 0,
        "order_value_inr": round(sum(o["order_total_inr"] for o in orders), 2),
        "avg_order_value_inr": round(sum(o["order_total_inr"] for o in orders) / len(orders), 2) if orders else 0,
        "avg_lines_per_order": round(sum(lines_per_order) / len(orders), 2) if orders else 0,
        "avg_order_vs_typical": round(sum(vs_typical) / len(vs_typical), 2) if vs_typical else 0,
        "outcomes": dict(outcomes), "cross_sell": dict(cross),
        "escalations": [{"retailer_id": r["retailer_id"], "retailer_name": r["retailer_name"], **i}
                        for r in recs for i in r.get("issues", []) if i.get("escalate")],
        "market_insights": [{"retailer_id": r["retailer_id"], **i} for r in recs for i in r.get("issues", [])
                            if i["type"] == "market_insight"],
        "callbacks": [cb for r in recs for cb in r.get("callbacks", [])],
        "do_not_call": [{"retailer_id": r["retailer_id"], **r["do_not_call"]} for r in recs if r.get("do_not_call")],
        "unfulfilled_demand": [{"distributor_id": d, "sku": s, "product": STORE.products[s].label, "units": u}
                               for (d, s), u in unfulfilled.most_common()],
    }


# ------------------------------------------------------------------ web console
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")
