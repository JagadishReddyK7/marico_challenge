# Deliverable C: How the agent decides (draft)

> Principle: **the language model talks; the business engine decides.** Every rule below is deterministic Python (`marico_agent/`), unit-tested, and tunable from one file (`config.py`).

---

## 1. When to call a retailer (`planner.py`)

**Hard rules first; these are never traded off against value:**
1. `Do_Not_Call = Yes` → never call. 3 retailers, including **R001 Sharma Traders**, the retailer in the brief's own sample call.
2. Expected in-stock replenishment basket < ₹500 → defer. Below that, the call costs more than it earns.

**Then rank the rest:** `priority = expected basket (₹) × urgency`
- *Expected basket* = value of the top-4 due SKUs that are in stock at the retailer's mapped distributor.
- *Urgency* = days since the retailer's latest order ÷ their purchase cycle, clamped to 0.5–2.0.
- *Slot* = `Preferred_Calling_Window`. A shopkeeper called at rush hour doesn't pick up or doesn't buy.

**Example:** R027 Gupta Stores ranks #1: 9 SKUs due, top 4 worth ₹18,388, last order 14 days ago on an 11-day cycle (urgency ×1.27).

## 2. What to recommend (`recommender.py`)

For each SKU the retailer buys, estimate what is still on the shelf:

| Step | Formula | R003 Friends Provisions, Saffola Oats 1 kg |
|---|---|---|
| Daily sales rate | avg monthly ÷ 30 | 7/30 ≈ 0.23/day |
| Estimated on shelf | last qty − rate × days since | 7 − 0.23×33 → **~0 left** |
| Due? | runs out before next cycle + delivery? | yes (cycle 12 days) |

The agent raises the **top 4 due SKUs by rupee value**. A real rep doesn't read out ten SKUs, and the full list would average 1.5× the typical order. The agent always *asks* about stock too; the retailer's word overrides the estimate.

If a due SKU is **out of stock** at the distributor, the agent offers the closest in-stock substitute: same product in another pack, then same brand and category, then another Marico brand in the category.

## 3. How much to recommend

**Order-up-to level:** enough to last until the next order plus delivery time plus a safety buffer, minus what is still on the shelf.

`suggested = rate × (cycle + 2 days lead + 20% of cycle) − on-shelf`, then capped at distributor stock.

R003, Saffola Oats 1 kg: 0.23 × (12 + 2 + 2.4) ≈ **6** (they took 7 last time). This anchors the conversation on the last order ("pichhli baar 7 liye the, is baar 6 kaafi rahenge"), which feels like a rep who knows the shop.

## 4. When and what to cross-sell

**When:** only after the core order is captured, at most **once per call**, never during a complaint, busy or callback flow, and a "no" is accepted immediately.

**What, in priority order:**
1. The sales team's `Cross_Sell_Opportunity` flag:
   - *Parachute 200 → 500 ml trade-up*: 500 ml is 16% cheaper per ml for the retailer.
   - *Saffola Gold replenishment*: 18 of 22 flagged retailers already buy it, so it's a nudge, not a new product.
   - *Livon / Set Wet* and *Saffola Oats*: the SKU in the family that peers adopt most and this retailer doesn't stock.
2. "No clear opportunity" → **no pitch**. We respect the signal.
3. Data fallback: a preferred brand never bought, or a SKU stocked by ≥ 50% of same-segment peers.

**How much:** a **trial quantity** of half of what similar shops sell per cycle. It's a low-risk first order that's easy to say yes to.

**Pitch facts only from data:** retailer margin (MRP − billing price) and price per ml. Never an invented discount.

## 5. When to escalate to a human

| Trigger | Action |
|---|---|
| Retailer asks for a person (CS10) | Never obstruct. Log escalation with preferred callback time. |
| Complaint about a past order (CS06) | Acknowledge, capture details, escalate to the rep; continue the order only if the retailer wants. |
| Discount, credit or payment-terms request (CS08) | No promises. Log for the rep. |
| Speech not understood twice in a row (CS18) | Offer a callback or a human. Never guess an order. |
| Wrong person answers (CS15) | Disclose nothing, apologise, end, log. |
| Order value > 3× typical, or unusual qty confirmed | Order placed with a **review flag** before dispatch. |
| Anger, abuse, product quality or safety issue | Close politely, escalate with priority. |

## 6. Guardrails (enforced in `orders.py`, unit-tested)
- No line exceeds stock at the **mapped** distributor. A shortfall is logged as unfulfilled demand.
- Only master-data prices; no discount field exists.
- Boxes, cases or peti are never converted (no conversion data). Dozen and exact litres or kg are converted.
- Every change after a read-back forces a new read-back before confirmation.
- A quantity > 3× the retailer's usual needs explicit re-confirmation.
