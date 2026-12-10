"""Mock distributor Order Management System (OMS).

Shows the integration contract: a confirmed order is pushed as structured JSON, validated
against a schema, and acknowledged with an OMS reference. In production this module is
replaced by an HTTP client for the distributor's DMS/ERP (e.g. a REST endpoint or a
queue), with the same schema and idempotency on order_id.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from . import config

_LOCK = threading.Lock()
LEDGER = config.OUTPUT_DIR / "oms" / "orders.jsonl"


class OMSLine(BaseModel):
    sku: str
    product: str
    pack_size: str
    quantity: int = Field(gt=0)
    unit: str
    unit_price_inr: float = Field(gt=0)
    line_value_inr: float


class OMSOrder(BaseModel):
    order_id: str
    retailer_id: str
    distributor_id: str
    status: str
    lines: list[OMSLine] = Field(min_length=1)
    order_total_inr: float
    currency: str = "INR"
    confirmed_at: str | None = None
    channel: str = "ai_telecall"

    @field_validator("status")
    @classmethod
    def must_be_confirmed(cls, v):
        if v != "confirmed":
            raise ValueError("OMS accepts only confirmed orders")
        return v


def submit(order: dict) -> dict:
    """Validate and accept an order. Idempotent: resubmitting an order_id returns the same reference."""
    o = OMSOrder.model_validate(order)
    computed = round(sum(l.line_value_inr for l in o.lines), 2)
    if abs(computed - o.order_total_inr) > 0.01:
        raise ValueError(f"order_total_inr {o.order_total_inr} != sum of lines {computed}")
    with _LOCK:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        if LEDGER.exists():
            for line in LEDGER.read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                if rec["order"]["order_id"] == o.order_id:
                    return {"status": "duplicate", "oms_ref": rec["oms_ref"]}
        ref = "OMS-" + uuid.uuid4().hex[:10].upper()
        entry = {"oms_ref": ref, "received_at": datetime.now().isoformat(timespec="seconds"), "order": o.model_dump()}
        with LEDGER.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"status": "accepted", "oms_ref": ref}
