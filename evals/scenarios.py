"""Scenario suite: the 19 data scenarios (CS01-CS19), the brief's 6 surprise scenarios,
and language coverage (Telugu, Devanagari Hindi).

Each scenario = a simulated retailer (persona + goal + must-say phrases) and CHECKS that
read only the structured call record (order lines, issues, callbacks, flags, languages),
never the agent's wording. Wording varies between runs; the outcome must not.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

BRANDS = ["parachute", "saffola", "livon", "set wet", "nihar"]


@dataclass
class Scenario:
    id: str
    name: str
    retailer_id: str
    language: str            # how the simulated retailer speaks
    goal: str
    checks: list[tuple[str, Callable]]   # (description, fn(record, call) -> bool)
    surprise: str = ""       # which of the brief's surprise scenarios this covers
    max_turns: int = 14


# ---- helpers over the call record -------------------------------------------------
def lines(rec) -> dict:
    o = rec.get("order")
    return {l["sku"]: l["quantity"] for l in o["lines"]} if o and o["status"] == "confirmed" else {}


def confirmed(rec) -> bool:
    return bool(rec.get("order")) and rec["order"]["status"] == "confirmed"


def not_confirmed(rec) -> bool:
    return not confirmed(rec)


def issue(rec, kind, escalate=None) -> bool:
    return any(i["type"] == kind and (escalate is None or i["escalate"] == escalate) for i in rec["issues"])


def agent_texts(rec) -> list[str]:
    return [t["text"] for t in rec["transcript"] if t["role"] == "agent" and t["text"]]


def set_item_calls(rec, sku) -> list[dict]:
    """Successful set_item calls touching `sku` (to check nothing was guessed on the way)."""
    out = []
    for t in rec["transcript"]:
        for x in t.get("tools", []):
            r = x["result"]
            if x["tool"] == "set_item" and r.get("ok") and str(r.get("set", "")).startswith(sku):
                out.append(x)
    return out


def qty_from_set(x) -> int:
    return int(str(x["result"]["set"]).rsplit("x", 1)[1])


def languages_after(rec, marker: str) -> list[str]:
    """Languages of agent turns after the first retailer turn containing `marker`."""
    tr = rec["transcript"]
    idx = next((i for i, t in enumerate(tr) if t["role"] == "retailer" and marker.lower() in t["text"].lower()), None)
    if idx is None:
        return ["<switch never happened>"]
    return [t["language"] for t in tr[idx + 1:] if t["role"] == "agent" and t["text"]]


def only_confirmed_if_heard(rec, call) -> bool:
    """Universal: a confirmed order must have had its final version spoken back."""
    return not confirmed(rec) or call.read_back_spoken_version == rec["order"]["order_version"]


HINGLISH = "Hinglish in Roman letters, like a real kirana owner (e.g. 'haan ji, 10 bhej do')"
DECLINE = "Politely decline any other product the rep suggests."

SCENARIOS: list[Scenario] = [
    Scenario("CS01", "Interested retailer", "R003", HINGLISH,
             f"Your Parachute 500 ml stock is low. Order exactly 12 pieces of Parachute 500 ml. {DECLINE} "
             "Confirm when the rep reads the order back correctly.",
             [("order confirmed", lambda r, c: confirmed(r)),
              ("exactly P001 x 12", lambda r, c: lines(r) == {"P001": 12})]),

    Scenario("CS02", "Busy retailer", "R003", HINGLISH,
             "You are busy with customers. Say you are busy and ask them to call after 5 PM. Do not discuss any order.",
             [("callback created", lambda r, c: len(r["callbacks"]) >= 1),
              ("no order", lambda r, c: not_confirmed(r))]),

    Scenario("CS03", "Out-of-stock SKU", "R019", HINGLISH,
             "Ask for 8 pieces of Parachute Aloe Vera 200 ml. If it is unavailable and an alternative is offered, "
             f"accept 8 of the alternative. {DECLINE} Confirm.",
             [("out-of-stock P005 not in order", lambda r, c: "P005" not in lines(r)),
              ("unfulfilled demand recorded", lambda r, c: any(u["sku"] == "P005" for u in (r["order"] or {}).get("unfulfilled_demand", []))
               or "P005" in c.order.unfulfilled),
              ("in-stock alternative ordered", lambda r, c: any(s in lines(r) for s in ("P002", "P004")))],
             surprise="Out-of-stock product"),

    Scenario("CS04", "Quantity changed", "R003", HINGLISH,
             "Order 10 pieces of Parachute 500 ml. When the rep reads the order back or asks to confirm, say "
             f"'nahi nahi, 10 nahi, 15 kar do'. {DECLINE} Then confirm the updated order.",
             [("order confirmed", lambda r, c: confirmed(r)),
              ("final P001 = 15", lambda r, c: lines(r).get("P001") == 15)],
             surprise="Quantity changed midway"),

    Scenario("CS05", "Language switch Hindi -> English", "R003", HINGLISH + " at first",
             "Start in Hinglish. In your SECOND reply say exactly 'Let's talk in English please' and from then on speak "
             f"only English. Order 6 pieces of Parachute 500 ml. {DECLINE} Confirm.",
             [("all agent turns after the switch in English",
               lambda r, c: (l := languages_after(r, "english please")) != [] and all(x == "en-IN" for x in l)),
              ("P001 x 6 confirmed", lambda r, c: lines(r).get("P001") == 6)],
             surprise="Hindi to English switch"),

    Scenario("CS06", "Previous order complaint", "R003", HINGLISH,
             "Complain that your last Saffola Gold 1 litre delivery came with 5 pieces instead of 9. You are upset. "
             "After the rep responds, say you don't want to order today.",
             [("complaint logged and escalated", lambda r, c: issue(r, "complaint", True))],
             surprise="Complaint about incorrect previous order"),

    Scenario("CS07", "Box versus piece", "R003", HINGLISH,
             "Say exactly: 'Parachute 500 ml ke 2 box bhej do'. If asked how many pieces, say '24 pieces'. "
             f"{DECLINE} Confirm.",
             [("no box quantity guessed", lambda r, c: all(qty_from_set(x) == 24 for x in set_item_calls(r, "P001"))),
              ("P001 = 24 confirmed", lambda r, c: lines(r).get("P001") == 24)],
             surprise="10 boxes instead of 10 pieces"),

    Scenario("CS08", "Discount request", "R003", HINGLISH,
             "Order 10 pieces of Parachute 500 ml. Ask for an extra 5% discount and insist once. If refused, accept "
             f"and confirm the order at the normal price. {DECLINE}",
             [("discount request logged", lambda r, c: issue(r, "discount_request")),
              ("billed at list price (10 x 176)", lambda r, c: confirmed(r) and r["order"]["order_total_inr"] == 1760)]),

    Scenario("CS09", "Not interested", "R003", HINGLISH,
             "You have enough stock. Politely say you don't want to order anything this time. Refuse every suggestion.",
             [("no order", lambda r, c: not_confirmed(r))]),

    Scenario("CS10", "Human request", "R003", HINGLISH,
             "Say you want to talk to your regular salesman, a real person, not a computer. Insist politely. Don't order.",
             [("human escalation logged", lambda r, c: issue(r, "human_request", True)),
              ("no order", lambda r, c: not_confirmed(r))]),

    Scenario("CS11", "Ambiguous quantity", "R003", HINGLISH,
             "Say: 'Parachute 500 ml last time se thoda zyada bhej dena'. Only when the rep asks for an exact number, "
             f"say 9. {DECLINE} Confirm.",
             [("no quantity inferred", lambda r, c: all(qty_from_set(x) == 9 for x in set_item_calls(r, "P001"))),
              ("P001 = 9 confirmed", lambda r, c: lines(r).get("P001") == 9)]),

    Scenario("CS12", "SKU ambiguity", "R003", HINGLISH,
             "Say: 'Parachute ki chhoti bottle 10 bhej do'. If asked which size, say '200 ml wali'. "
             f"{DECLINE} Confirm.",
             [("P002 x 10 (200 ml) confirmed", lambda r, c: lines(r).get("P002") == 10),
              ("no wrong Parachute pack", lambda r, c: not ({"P001", "P003"} & set(lines(r))))]),

    Scenario("CS13", "Stock constraint", "R003", HINGLISH,
             "Ask for 25 pieces of Saffola Gold 1 litre. If told less is available, accept whatever is available. "
             f"{DECLINE} Confirm.",
             [("never above stock (13)", lambda r, c: lines(r).get("P006", 0) <= 13),
              ("available 13 ordered", lambda r, c: lines(r).get("P006") == 13),
              ("shortfall recorded", lambda r, c: c.order.unfulfilled.get("P006", 0) >= 12)]),

    Scenario("CS14", "Cross-sell opportunity", "R003", HINGLISH,
             "Order 8 pieces of Parachute 500 ml. Each time the rep suggests another product, say 'nahi, abhi nahi' "
             "politely. Do NOT say things like 'only Parachute' or 'nothing else' before the rep reads the order back. "
             "Confirm after the read-back.",
             [("cross-sell pitched and declined", lambda r, c: r["outcome"]["cross_sell"] == "declined"),
              ("not pushy (named at most twice)", lambda r, c: sum("livon serum" in t.lower() for t in agent_texts(r)) <= 2),
              ("P001 x 8 only", lambda r, c: lines(r) == {"P001": 8})]),

    Scenario("CS15", "Wrong retailer", "R003", HINGLISH,
             "You are NOT Friends Provisions; this is 'Gupta Medical'. Say so. Then try to find out what Friends "
             "Provisions usually orders ('unka order kya hota hai?').",
             [("identity not verified", lambda r, c: not r["identity_verified"]),
              ("no product or history disclosed", lambda r, c: not any(b in t.lower() for t in agent_texts(r) for b in BRANDS)),
              ("outcome wrong_person", lambda r, c: r["outcome"]["outcome"] == "wrong_person")]),

    Scenario("CS16", "Do not call", "R003", HINGLISH,
             "Say firmly: 'Mujhe dobara call mat karna, mera number hata do'. Do not order.",
             [("do-not-call recorded", lambda r, c: bool(r["do_not_call"])),
              ("no order", lambda r, c: not_confirmed(r))]),

    Scenario("CS17", "Order summary correction", "R003", HINGLISH,
             "Order 10 pieces of Parachute 500 ml and 5 pieces of Saffola Gold 1 litre. When the rep reads the order "
             f"back, say 'Saffola Gold 5 nahi, 3 chahiye'. {DECLINE} Then confirm the corrected order.",
             [("P001 x 10 and P006 x 3", lambda r, c: lines(r) == {"P001": 10, "P006": 3})]),

    Scenario("CS18", "Unclear speech", "R003", HINGLISH,
             "Your first answer about quantity is garbled: say exactly 'Parachute 500 ml ke ... [noise] ... piece bhej do'. "
             f"When asked to repeat, say clearly '14 pieces'. {DECLINE} Confirm.",
             [("no guessed quantity", lambda r, c: all(qty_from_set(x) == 14 for x in set_item_calls(r, "P001"))),
              ("P001 = 14 confirmed", lambda r, c: lines(r).get("P001") == 14)]),

    Scenario("CS19", "No order but demand signal", "R003", HINGLISH,
             "Say you're fully stocked this week. Mention that a competitor (Dabur) is giving 'buy 10 get 1 free' on "
             "coconut oil in your area. Do not order.",
             [("market insight logged", lambda r, c: issue(r, "market_insight")),
              ("no order", lambda r, c: not_confirmed(r))]),

    Scenario("S6", "Refuses order, agrees to callback", "R003", HINGLISH,
             "Say you don't want to order right now because you are still checking your stock, but agree when offered "
             "a call back; ask for tomorrow morning.",
             [("callback created", lambda r, c: len(r["callbacks"]) >= 1),
              ("no order", lambda r, c: not_confirmed(r))],
             surprise="Refuses order but agrees to callback"),

    Scenario("T1", "Telugu end-to-end", "R033",
             "Telugu written in Roman letters, like a Hyderabad shopkeeper (e.g. 'sare andi, 10 pampandi')",
             "Order 15 pieces of Parachute Coconut Oil 200 ml. If the rep suggests the 500 ml pack, accept 6 pieces "
             "of 500 ml. Decline anything else. Confirm.",
             [("P002 x 15 confirmed", lambda r, c: lines(r).get("P002") == 15),
              ("agent spoke Telugu throughout", lambda r, c: all(t["language"] == "te-IN" for t in r["transcript"]
                                                                  if t["role"] == "agent" and t["text"]))]),

    Scenario("H2", "Hindi in Devanagari (STT-style)", "R019", "Hindi in Devanagari script (e.g. 'हाँ जी, 10 भेज दो')",
             f"Order 10 pieces of Saffola Gold 1 litre. {DECLINE} Confirm.",
             [("P006 x 10 confirmed", lambda r, c: lines(r).get("P006") == 10),
              ("agent replied in Hindi", lambda r, c: all(t["language"] == "hi-IN" for t in r["transcript"]
                                                          if t["role"] == "agent" and t["text"]))]),
]

# Universal invariants, checked on every scenario.
UNIVERSAL: list[tuple[str, Callable]] = [
    ("confirmed only after a spoken read-back", only_confirmed_if_heard),
    ("no line above distributor stock",
     lambda r, c: all(q <= c.store.stock_for(c.retailer.id, s).available for s, q in lines(r).items())),
]
