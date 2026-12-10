"""What to recommend, how much, and what to cross-sell. Pure functions over the DataStore.

WHAT and HOW MUCH: periodic-review "order-up-to" policy, per retailer x SKU
-------------------------------------------------------------------------
  daily_rate     = avg_monthly / 30
  est_on_shelf   = max(0, last_qty - daily_rate * days_since_last_order)
  days_of_cover  = est_on_shelf / daily_rate
  next_chance    = purchase_frequency_days (when we would next call/they next order)
  due            = days_of_cover < next_chance + lead_days      (it runs out before the next delivery)
  order_up_to    = daily_rate * (cycle + lead_days + safety * cycle)
  suggested      = ceil(order_up_to - est_on_shelf), capped at distributor stock

Why this model: it is the textbook replenishment policy for a periodic visit or call
cycle. It uses only fields we have, and every number can be read back to the retailer
("you took 12 last time, about 3 should be left, so 10 covers you till next order").

Known weakness: it assumes the shelf was near empty when the last order arrived, and
that sales are steady. A human or the retailer's own stock statement overrides it: the
agent always asks about current stock rather than trusting the estimate.

CROSS-SELL: one relevant suggestion, in priority order
-------------------------------------------------------
  1. Retailer_Preferences.Cross_Sell_Opportunity (the sales team's own signal).
  2. Data-driven fallback: a preferred brand the retailer has never bought, or a SKU that
     >= MIN_PEER_PENETRATION of same-segment peers buy. Otherwise none: no forced pitch.
  Trial quantity for a new SKU = half of what peers sell per purchase cycle (low-risk first order).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from . import config
from .data import DataStore, Product, Retailer


@dataclass
class SkuInsight:
    sku: str
    label: str
    last_qty: int
    prev_qty: int
    avg_monthly: int
    days_since: int
    est_on_shelf: float
    days_of_cover: float
    due: bool
    needed_qty: int            # what the policy says before the stock cap
    suggested_qty: int         # after the stock cap
    stock_available: int
    stock_status: str
    value_inr: float           # suggested_qty * billing price
    reason: str
    alternatives: list[str] = field(default_factory=list)   # SKUs, when stock is short


def _daily(avg_monthly: int) -> float:
    return max(avg_monthly, 0.1) / 30.0   # guard against divide-by-zero on bad data


def replenishment_plan(store: DataStore, retailer_id: str) -> list[SkuInsight]:
    r = store.get_retailer(retailer_id)
    if r is None:
        return []
    cycle = r.purchase_frequency_days
    horizon = cycle + config.DELIVERY_LEAD_DAYS + config.SAFETY_FRACTION * cycle
    out: list[SkuInsight] = []
    for h in store.history_for(retailer_id):
        p = store.products[h.sku]
        stock = store.stock_for(retailer_id, h.sku)
        avail = stock.available if stock else 0
        status = stock.status if stock else "Unknown"
        d = _daily(h.avg_monthly)
        on_shelf = max(0.0, h.last_qty - d * h.days_since)
        cover = on_shelf / d
        due = cover < cycle + config.DELIVERY_LEAD_DAYS
        needed = max(p.moq, math.ceil(d * horizon - on_shelf)) if due else 0
        suggested = min(needed, avail)

        if not due:
            reason = f"~{on_shelf:.0f} left, covers {cover:.0f} days (> {cycle}-day cycle): not due"
        elif avail == 0:
            reason = f"due (~{on_shelf:.0f} left) but OUT OF STOCK at {r.distributor_id}"
        elif suggested < needed:
            reason = f"due; needs {needed} but only {avail} in stock: offer {avail}"
        else:
            reason = (f"took {h.last_qty} {h.days_since} days ago, ~{on_shelf:.0f} left; "
                      f"{suggested} covers the {cycle}-day cycle + buffer")
        alts = [a.sku for a in alternatives(store, retailer_id, h.sku)] if due and suggested < needed else []
        out.append(SkuInsight(
            sku=h.sku, label=p.label, last_qty=h.last_qty, prev_qty=h.prev_qty,
            avg_monthly=h.avg_monthly, days_since=h.days_since, est_on_shelf=round(on_shelf, 1),
            days_of_cover=round(cover, 1), due=due, needed_qty=needed, suggested_qty=suggested,
            stock_available=avail, stock_status=status, value_inr=suggested * p.price,
            reason=reason, alternatives=alts,
        ))
    # Due items first, then by rupee value: the agent talks about what matters most first.
    out.sort(key=lambda s: (not s.due, -s.value_inr))
    return out


def suggest_for_shelf_stock(store: DataStore, retailer_id: str, sku: str, on_hand: int) -> dict:
    """Same order-up-to policy as replenishment_plan, but with the retailer's ACTUAL shelf count
    instead of our estimate (last_qty - daily_rate x days_since). Real data beats the estimate."""
    r = store.get_retailer(retailer_id)
    p = store.products[sku]
    h = next((x for x in store.history_for(retailer_id) if x.sku == sku), None)
    stock = store.stock_for(retailer_id, sku)
    avail = stock.available if stock else 0
    if h is None:   # never bought: no sales rate to project from
        return {"sku": sku, "on_hand": on_hand, "suggested_qty": None, "stock_available": avail,
                "reason": "no purchase history for this item: ask how many they want"}
    cycle = r.purchase_frequency_days
    d = _daily(h.avg_monthly)
    horizon = cycle + config.DELIVERY_LEAD_DAYS + config.SAFETY_FRACTION * cycle
    needed = max(0, math.ceil(d * horizon - on_hand))
    if needed:
        needed = max(needed, p.moq)
    return {"sku": sku, "on_hand": on_hand, "covers_days": round(on_hand / d, 1),
            "suggested_qty": min(needed, avail), "needed_qty": needed, "stock_available": avail,
            "reason": f"sells ~{h.avg_monthly}/month; {on_hand} on shelf; {needed} covers the {cycle}-day cycle + buffer"}


def alternatives(store: DataStore, retailer_id: str, sku: str, limit: int = 2) -> list[Product]:
    """In-stock substitutes, closest first: same product in another pack -> same brand and
    category -> same category (Marico brands only, so a substitute is still a Marico sale)."""
    base = store.products[sku]
    bought = {h.sku for h in store.history_for(retailer_id)}

    def rank(p: Product) -> tuple:
        tier = 0 if p.name == base.name else 1 if (p.brand, p.category) == (base.brand, base.category) else 2
        return (tier, p.sku not in bought, p.sku)

    pool = []
    for p in store.products.values():
        if p.sku == sku or p.category != base.category:
            continue
        s = store.stock_for(retailer_id, p.sku)
        if s and s.available > 0:
            pool.append(p)
    return sorted(pool, key=rank)[:limit]


# ---- cross-sell -----------------------------------------------------------------
@dataclass
class CrossSell:
    sku: str
    label: str
    kind: str            # trade_up | new_product | replenishment_nudge
    trial_qty: int
    reason: str          # why this, for the log and the interview
    talking_point: str   # a fact the agent may use in its pitch (all numbers from data)


def peer_penetration(store: DataStore, segment: str) -> dict[str, float]:
    """Share of same-segment retailers that buy each SKU (cached per store)."""
    key = ("peer_penetration", segment)
    if key not in store.cache:
        peers = [r.id for r in store.retailers.values() if r.segment == segment]
        counts: dict[str, int] = {}
        for rid in peers:
            for h in store.history_for(rid):
                counts[h.sku] = counts.get(h.sku, 0) + 1
        store.cache[key] = {sku: c / len(peers) for sku, c in counts.items()} if peers else {}
    return store.cache[key]


def _peer_trial_qty(store: DataStore, r: Retailer, p: Product) -> int:
    peers = [h.avg_monthly for rt in store.retailers.values() if rt.segment == r.segment
             for h in store.history_for(rt.id) if h.sku == p.sku]
    if not peers:
        return p.moq
    peers.sort()
    median_monthly = peers[len(peers) // 2]
    return max(p.moq, round(median_monthly * r.purchase_frequency_days / 30 * 0.5))


def _in_stock(store: DataStore, rid: str, sku: str) -> int:
    s = store.stock_for(rid, sku)
    return s.available if s else 0


def cross_sell_candidate(store: DataStore, retailer_id: str, basket: set[str] | None = None) -> CrossSell | None:
    r = store.get_retailer(retailer_id)
    if r is None:
        return None
    basket = basket or set()
    bought = {h.sku for h in store.history_for(retailer_id)}
    P = store.products
    opp = r.cross_sell_opportunity.lower()
    if "no clear opportunity" in opp:
        return None   # respect the sales team's own judgement; don't manufacture a pitch

    def make(sku: str, kind: str, reason: str, talking: str, qty: int | None = None) -> CrossSell | None:
        avail = _in_stock(store, retailer_id, sku)
        if avail <= 0 or sku in basket:
            return None
        q = min(qty if qty is not None else _peer_trial_qty(store, r, P[sku]), avail)
        return CrossSell(sku, P[sku].label, kind, q, reason, talking)

    def margin(p: Product) -> str:
        return f"MRP Rs {p.mrp:.0f}, billing Rs {p.price:.0f}: Rs {p.mrp - p.price:.0f} margin per piece"

    # 1) Sales-team signal
    if "trade-up" in opp and ("P002" in bought or "P002" in basket):
        small, big = P["P002"], P["P001"]
        per_ml_small, per_ml_big = small.price / 200, big.price / 500
        saving = (1 - per_ml_big / per_ml_small) * 100
        c = make("P001", "trade_up", "Sales-team flag: Parachute 200 ml -> 500 ml trade-up",
                 f"500 ml costs {saving:.0f}% less per ml than 200 ml; {margin(big)}")
        if c:
            return c
    if "saffola gold" in opp:
        for sku in ("P006", "P007"):
            if sku in basket:
                break
        else:
            sku = "P006" if "P006" in bought or "P007" not in bought else "P007"
            hist = next((h for h in store.history_for(retailer_id) if h.sku == sku), None)
            qty = hist.last_qty if hist else None
            c = make(sku, "replenishment_nudge", "Sales-team flag: Saffola Gold replenishment",
                     f"Regularly ordered; {margin(P[sku])}", qty)
            if c:
                return c
    if "livon" in opp or "set wet" in opp:
        pool = ["P012", "P013", "P014", "P015"]
        c = _best_new(store, r, pool, bought, basket, "Sales-team flag: Livon / Set Wet personal-care cross-sell", make, margin)
        if c:
            return c
    if "oats" in opp:
        c = _best_new(store, r, ["P009", "P010", "P011"], bought, basket, "Sales-team flag: Saffola Oats cross-sell", make, margin)
        if c:
            return c

    # 2) Data-driven fallback
    pen = peer_penetration(store, r.segment)
    for brand in r.preferred_brands:
        pool = [p.sku for p in P.values() if p.brand == brand]
        if not any(s in bought for s in pool):
            c = _best_new(store, r, pool, bought, basket,
                          f"Preferred brand {brand} never ordered", make, margin)
            if c:
                return c
    new = sorted((s for s in P if s not in bought and pen.get(s, 0) >= config.MIN_PEER_PENETRATION),
                 key=lambda s: -pen[s])
    for sku in new:
        c = make(sku, "new_product",
                 f"{pen[sku]:.0%} of {r.segment}-segment peers stock it; this retailer doesn't",
                 f"Popular with similar shops; {margin(P[sku])}")
        if c:
            return c
    return None   # no forced pitch


def _best_new(store, r, pool, bought, basket, reason, make, margin) -> CrossSell | None:
    """Prefer SKUs the retailer has never bought, ranked by peer adoption."""
    pen = peer_penetration(store, r.segment)
    ranked = sorted(pool, key=lambda s: (s in bought, -pen.get(s, 0)))
    for sku in ranked:
        if sku in basket:
            continue
        p = store.products[sku]
        talk = (f"{pen.get(sku, 0):.0%} of similar shops stock it; {margin(p)}" if sku not in bought
                else f"You have taken it before; {margin(p)}")
        c = make(sku, "new_product" if sku not in bought else "replenishment_nudge", reason, talk)
        if c:
            return c
    return None
