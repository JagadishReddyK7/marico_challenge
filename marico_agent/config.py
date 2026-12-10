"""Central configuration: paths and every business-tunable policy knob in one place.

Why one place: a sales head should be able to ask "why 20% safety stock?" and we
point to a single named constant rather than a number buried in code.
"""
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "Marico_Synthetic_Data.xlsx"
OUTPUT_DIR = ROOT / "outputs"

# Simulated "today". Derived from the data: every Purchase_History row satisfies
# Order_Date + Days_Since_Last_Order == 2026-11-20, which is also the inventory
# snapshot date. The loader re-checks this and records an issue if it ever differs.
REF_DATE = date(2026, 11, 20)

# ---- Replenishment policy (periodic review, order-up-to) ----------------------
# The next chance to order is roughly one purchase cycle away, so this order must
# cover: cycle + delivery lead time + a safety buffer, minus what is still on the shelf.
DELIVERY_LEAD_DAYS = 2          # assumed distributor delivery time after the order
SAFETY_FRACTION = 0.20          # safety stock as a share of the purchase cycle

# ---- Call planning ----------------------------------------------------------------
MIN_CALL_VALUE_INR = 500        # below this expected basket, a call costs more than it earns
CALL_URGENCY_FLOOR = 0.5        # urgency multiplier bounds (days-since-order / cycle)
CALL_URGENCY_CAP = 2.0

# ---- Order guardrails -------------------------------------------------------------
# Flag quantities far above the retailer's normal (catches "fifteen" heard as "fifty").
QTY_ANOMALY_MULTIPLIER = 3
# Order value far above the typical order value is routed for human verification.
ORDER_VALUE_REVIEW_MULTIPLIER = 3

# ---- Cross-sell -------------------------------------------------------------------
BRIEF_TOP_SKUS = 4              # SKUs the agent proactively raises; a phone call can't run through 10
MAX_CROSS_SELL_PER_CALL = 1    # one relevant suggestion; more feels pushy (CS14)
MIN_PEER_PENETRATION = 0.50     # data-driven cross-sell needs >=50% of same-segment peers buying it
