"""Whom to call, when, and what the agent should know before dialling.

WHEN TO CALL: rules, then a score
---------------------------------
Hard rules, never overridden by a score:
  - Do_Not_Call = Yes                   -> never call (compliance; R001 Sharma Traders is one).
  - Expected basket < MIN_CALL_VALUE    -> defer: a call costs more than it earns.
Score (ranks today's queue when capacity is limited):
  priority = expected_basket_inr x urgency
  urgency  = days since the retailer's most recent order / their purchase cycle, clamped [0.5, 2]
Slot: the retailer's Preferred_Calling_Window. Calling a kirana owner at rush hour
lowers pick-up and conversion, so the window is a constraint, not a nice-to-have.

Why value x urgency: it puts scarce calling capacity where both the rupees and the
risk of the retailer running out (and buying a competitor) are highest.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import config
from .data import DataStore
from .recommender import CrossSell, SkuInsight, cross_sell_candidate, replenishment_plan


@dataclass
class CallPlan:
    retailer_id: str
    name: str
    city: str
    language: str
    window: str
    action: str                 # call | blocked_dnc | defer_low_value
    priority: float
    expected_value_inr: float
    due_skus: int
    urgency: float
    reason: str


def plan_call(store: DataStore, retailer_id: str) -> CallPlan:
    r = store.retailers[retailer_id]
    recs = replenishment_plan(store, retailer_id)
    top = [s for s in recs if s.due and s.suggested_qty > 0][: config.BRIEF_TOP_SKUS]
    value = sum(s.value_inr for s in top)
    hist = store.history_for(retailer_id)
    last_any = min((h.days_since for h in hist), default=r.purchase_frequency_days)
    urgency = min(config.CALL_URGENCY_CAP,
                  max(config.CALL_URGENCY_FLOOR, last_any / r.purchase_frequency_days))
    due_n = sum(s.due for s in recs)

    if r.do_not_call:
        action, priority, reason = "blocked_dnc", 0.0, "Do-Not-Call flag set: never call"
    elif value < config.MIN_CALL_VALUE_INR:
        action, priority = "defer_low_value", 0.0
        reason = f"Only Rs {value:,.0f} of in-stock replenishment due: below Rs {config.MIN_CALL_VALUE_INR} call threshold"
    else:
        action, priority = "call", round(value * urgency, 1)
        reason = (f"{due_n} SKUs due, top {len(top)} worth Rs {value:,.0f}; last order {last_any}d ago "
                  f"vs {r.purchase_frequency_days}d cycle (urgency x{urgency:.2f})")
    return CallPlan(r.id, r.name, r.city, r.language, r.calling_window, action, priority,
                    round(value, 0), due_n, round(urgency, 2), reason)


def call_queue(store: DataStore) -> list[CallPlan]:
    plans = [plan_call(store, rid) for rid in store.retailers]
    order = {"call": 0, "defer_low_value": 1, "blocked_dnc": 2}
    return sorted(plans, key=lambda p: (order[p.action], -p.priority))


@dataclass
class CallBrief:
    """Everything the agent needs before dialling: a good rep's pre-call notes.
    Computed once, injected into the prompt, so most turns need no tool round trip."""
    retailer_id: str
    retailer_name: str
    city: str
    language: str
    distributor_id: str
    segment: str
    purchase_cycle_days: int
    typical_order_value_inr: float
    preferred_brands: tuple[str, ...]
    focus_skus: list[SkuInsight]                 # proactively discuss these
    out_of_stock_due: list[SkuInsight]           # due but unavailable: have alternatives ready
    other_regular_skus: list[str] = field(default_factory=list)  # labels, if the retailer asks
    cross_sell: CrossSell | None = None


def call_brief(store: DataStore, retailer_id: str) -> CallBrief:
    r = store.retailers[retailer_id]
    recs = replenishment_plan(store, retailer_id)
    focus = [s for s in recs if s.due and s.suggested_qty > 0][: config.BRIEF_TOP_SKUS]
    oos = [s for s in recs if s.due and s.stock_available == 0]
    focus_ids = {s.sku for s in focus} | {s.sku for s in oos}
    others = [s.label for s in recs if s.sku not in focus_ids]
    return CallBrief(
        retailer_id=r.id, retailer_name=r.name, city=r.city, language=r.language,
        distributor_id=r.distributor_id, segment=r.segment,
        purchase_cycle_days=r.purchase_frequency_days, typical_order_value_inr=r.typical_order_value,
        preferred_brands=r.preferred_brands, focus_skus=focus, out_of_stock_due=oos,
        other_regular_skus=others,
        cross_sell=cross_sell_candidate(store, retailer_id, basket={s.sku for s in focus}),
    )


if __name__ == "__main__":
    from .data import load
    store = load()
    q = call_queue(store)
    for p in q[:10] + [p for p in q if p.action != "call"]:
        print(f"{p.retailer_id} {p.name:26} {p.language:9} {p.window} {p.action:16} "
              f"prio={p.priority:9.0f} | {p.reason}")
    from collections import Counter
    print(Counter(p.action for p in q))
