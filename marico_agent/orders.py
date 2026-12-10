"""Code-owned order state. The LLM can *request* changes; only this class decides.

Guarantees (each maps to a scenario):
- Every line is a real SKU at a whole, positive quantity >= MOQ.
- A line never exceeds stock at the retailer's mapped distributor (CS03, CS13).
- Prices come from Distributor_Billing_Price only; there is no discount field (CS08).
- Each change bumps `version`. `confirm()` needs a read-back of the *current* version,
  so a change after the read-back forces a fresh read-back (CS04, CS17).
- Unusually large quantities need an explicit re-confirmation (STT "fifteen" vs "fifty").
- Shortfalls are recorded as unfulfilled demand: lost-sales data for supply planning.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from . import config
from .data import DataStore


@dataclass
class Result:
    ok: bool
    code: str = "OK"
    message: str = ""
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        d = {"ok": self.ok, "code": self.code}
        if self.message:
            d["message"] = self.message
        d.update(self.data)
        return d


@dataclass
class Order:
    store: DataStore
    retailer_id: str
    order_id: str = field(default_factory=lambda: "ORD-" + uuid.uuid4().hex[:8].upper())
    lines: dict[str, int] = field(default_factory=dict)       # sku -> units (insertion-ordered)
    version: int = 0
    read_back_version: int | None = None
    status: str = "draft"                                     # draft | confirmed | cancelled
    confirmed_at: str | None = None
    confirmation_utterance: str | None = None
    unfulfilled: dict[str, int] = field(default_factory=dict) # sku -> units requested beyond stock
    events: list[dict] = field(default_factory=list)

    def __post_init__(self):
        r = self.store.get_retailer(self.retailer_id)
        if r is None:
            raise ValueError(f"Unknown retailer {self.retailer_id}")
        self.distributor_id = r.distributor_id

    # ---- helpers ------------------------------------------------------------
    def _log(self, kind: str, **kw):
        self.events.append({"t": datetime.now().isoformat(timespec="seconds"), "event": kind, **kw})

    def _bump(self):
        self.version += 1

    def _normal_qty(self, sku: str) -> int | None:
        h = next((h for h in self.store.history_for(self.retailer_id) if h.sku == sku), None)
        return max(h.last_qty, h.prev_qty, h.avg_monthly) if h else None

    # ---- mutations ----------------------------------------------------------
    def set_line(self, sku: str, units: int, confirm_unusual: bool = False) -> Result:
        """Set the FINAL quantity for a SKU (also used for 'change 10 to 15')."""
        if self.status != "draft":
            return Result(False, "ORDER_CLOSED", f"Order is {self.status}; it cannot be changed.")
        p = self.store.products.get(sku)
        if p is None:
            return Result(False, "UNKNOWN_SKU", f"{sku} is not in the catalogue.")
        if not isinstance(units, int) or units <= 0:
            return Result(False, "INVALID_QUANTITY", "Quantity must be a positive whole number.")
        if units < p.moq:
            return Result(False, "BELOW_MOQ", f"Minimum order for {p.label} is {p.moq}.")

        stock = self.store.stock_for(self.retailer_id, sku)
        avail = stock.available if stock else 0
        if avail == 0:
            self.unfulfilled[sku] = max(self.unfulfilled.get(sku, 0), units)
            self._log("stock_shortfall", sku=sku, requested=units, available=0)
            return Result(False, "OUT_OF_STOCK", f"{p.label} is out of stock at the distributor.",
                          {"sku": sku, "available": 0})
        if units > avail:
            self.unfulfilled[sku] = max(self.unfulfilled.get(sku, 0), units - avail)
            self._log("stock_shortfall", sku=sku, requested=units, available=avail)
            return Result(False, "INSUFFICIENT_STOCK",
                          f"Only {avail} of {p.label} available; requested {units}. "
                          f"Offer {avail} now or a smaller quantity.",
                          {"sku": sku, "available": avail, "requested": units})

        normal = self._normal_qty(sku)
        if normal and units > config.QTY_ANOMALY_MULTIPLIER * normal and not confirm_unusual:
            return Result(False, "UNUSUAL_QUANTITY",
                          f"{units} is far above this retailer's usual {normal} for {p.label}. "
                          f"Repeat the number back and confirm before adding (set confirm_unusual=true).",
                          {"sku": sku, "requested": units, "usual": normal})

        previous = self.lines.get(sku)
        self.lines[sku] = units
        # Note: a shortfall recorded earlier is kept even when the retailer accepts the
        # available quantity: the original ask is real demand that went unserved.
        self._bump()
        self._log("line_set", sku=sku, units=units, previous=previous)
        return Result(True, data={"line": self._line(sku), "order_total_inr": self.total(), "version": self.version})

    def change_line(self, sku: str, delta: int) -> Result:
        """'5 more' / '2 less': the code does the arithmetic, not the LLM."""
        current = self.lines.get(sku, 0)
        new = current + delta
        if new <= 0:
            return self.remove_line(sku)
        return self.set_line(sku, new)

    def remove_line(self, sku: str) -> Result:
        if self.status != "draft":
            return Result(False, "ORDER_CLOSED", f"Order is {self.status}.")
        if sku not in self.lines:
            return Result(False, "NOT_IN_ORDER", f"{sku} is not in the order.")
        del self.lines[sku]
        self._bump()
        self._log("line_removed", sku=sku)
        return Result(True, data={"order_total_inr": self.total(), "version": self.version})

    # ---- read-back and confirmation ------------------------------------------
    def read_back(self) -> Result:
        if not self.lines:
            return Result(False, "EMPTY_ORDER", "Nothing in the order to read back.")
        self.read_back_version = self.version
        self._log("read_back", version=self.version)
        return Result(True, data={**self.summary(), "instruction":
                                  "Read every line (product, pack size, quantity) and the total, then ask for explicit confirmation."})

    def confirm(self, version: int, retailer_utterance: str) -> Result:
        if self.status != "draft":
            return Result(False, "ORDER_CLOSED", f"Order already {self.status}.")
        if not self.lines:
            return Result(False, "EMPTY_ORDER", "Cannot confirm an empty order.")
        if self.read_back_version is None:
            return Result(False, "NOT_READ_BACK", "Read the order back to the retailer before confirming.")
        if version != self.version or self.read_back_version != self.version:
            return Result(False, "STALE_READ_BACK",
                          "The order changed after the last read-back. Read back the updated order and ask again.",
                          {"current_version": self.version, "read_back_version": self.read_back_version})
        if not (retailer_utterance or "").strip():
            return Result(False, "NO_EVIDENCE", "Quote the retailer's confirming words.")
        self.status = "confirmed"
        self.confirmed_at = datetime.now().isoformat(timespec="seconds")
        self.confirmation_utterance = retailer_utterance.strip()
        self._log("confirmed", version=self.version)
        return Result(True, data={"order": self.to_record()})

    def cancel(self, reason: str) -> Result:
        if self.status == "confirmed":
            return Result(False, "ORDER_CLOSED", "Confirmed orders are changed through a human rep.")
        self.status = "cancelled"
        self._log("cancelled", reason=reason)
        return Result(True)

    # ---- views ------------------------------------------------------------------
    def _line(self, sku: str) -> dict:
        p = self.store.products[sku]
        q = self.lines[sku]
        return {"sku": sku, "product": p.name, "pack_size": p.pack_size, "quantity": q,
                "unit": p.selling_unit, "unit_price_inr": p.price, "line_value_inr": round(q * p.price, 2)}

    def total(self) -> float:
        return round(sum(self.store.products[s].price * q for s, q in self.lines.items()), 2)

    def summary(self) -> dict:
        return {"version": self.version, "lines": [self._line(s) for s in self.lines],
                "order_total_inr": self.total()}

    def to_record(self) -> dict:
        """Structured order for the distributor OMS."""
        r = self.store.retailers[self.retailer_id]
        total = self.total()
        flags = []
        if total > config.ORDER_VALUE_REVIEW_MULTIPLIER * r.typical_order_value:
            flags.append(f"order value > {config.ORDER_VALUE_REVIEW_MULTIPLIER}x typical: verify before dispatch")
        return {
            "order_id": self.order_id,
            "retailer_id": self.retailer_id,
            "retailer_name": r.name,
            "distributor_id": self.distributor_id,
            "status": self.status,
            "lines": [self._line(s) for s in self.lines],
            "order_total_inr": total,
            "currency": "INR",
            "pricing_basis": "Distributor_Billing_Price_INR",
            "confirmed_at": self.confirmed_at,
            "confirmation_utterance": self.confirmation_utterance,
            "order_version": self.version,
            "unfulfilled_demand": [{"sku": s, "units": u} for s, u in self.unfulfilled.items()],
            "review_flags": flags,
            "channel": "ai_telecall",
        }
