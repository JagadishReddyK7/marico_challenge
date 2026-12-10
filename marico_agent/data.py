"""Load the synthetic workbook into typed, validated, in-memory objects.

Design choices:
- pandas only at the edge (reading Excel). The rest of the app uses small frozen
  dataclasses: clearer to read, impossible to mutate by accident, and fast enough
  for 100 retailers. Production would swap this module for a DB/API client with
  the same accessor methods (get_retailer, stock_for, ...).
- Validation never crashes on a data issue; it records it in `store.issues` so
  problems are visible (data-quality report) instead of silently "fixed".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from . import config


@dataclass(frozen=True)
class Product:
    sku: str
    brand: str
    name: str
    pack_size: str          # as written in the master, e.g. "500 ml", "1 litre"
    category: str
    mrp: float
    price: float            # distributor billing price: used for order value
    selling_unit: str       # "piece", "1-litre pack", "sachet", ...
    moq: int

    @property
    def label(self) -> str:
        return f"{self.name} {self.pack_size}"


@dataclass(frozen=True)
class Retailer:
    id: str
    name: str
    city: str
    state: str
    language: str
    outlet_type: str
    segment: str
    distributor_id: str
    contact_id: str
    est_monthly_sales: float
    calling_window: str
    preferred_brands: tuple[str, ...]
    purchase_frequency_days: int
    typical_order_value: float
    cross_sell_opportunity: str
    do_not_call: bool


@dataclass(frozen=True)
class HistoryRow:
    sku: str
    order_date: date
    last_qty: int
    prev_qty: int
    avg_monthly: int
    days_since: int


@dataclass(frozen=True)
class Stock:
    available: int
    status: str
    last_updated: date


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    setup: str
    expected: str
    pass_criteria: str


@dataclass
class DataStore:
    products: dict[str, Product]
    retailers: dict[str, Retailer]
    history: dict[str, list[HistoryRow]]          # retailer_id -> rows
    stock: dict[tuple[str, str], Stock]           # (distributor_id, sku) -> stock
    scenarios: list[Scenario]
    issues: list[str] = field(default_factory=list)
    cache: dict = field(default_factory=dict, repr=False)   # derived stats (e.g. peer penetration)

    # ---- accessors (the only way the rest of the app reads data) -------------
    def get_retailer(self, retailer_id: str) -> Retailer | None:
        return self.retailers.get(retailer_id)

    def history_for(self, retailer_id: str) -> list[HistoryRow]:
        return self.history.get(retailer_id, [])

    def stock_for(self, retailer_id: str, sku: str) -> Stock | None:
        """Stock at the retailer's *mapped* distributor (brief: use the mapping)."""
        r = self.retailers.get(retailer_id)
        if r is None:
            return None
        return self.stock.get((r.distributor_id, sku))


def _to_date(v) -> date:
    return pd.Timestamp(v).date()


def load(path: Path = config.DATA_FILE) -> DataStore:
    sheets = pd.read_excel(path, sheet_name=None)
    issues: list[str] = []

    required = {
        "Retailer_Master": ["Retailer_ID", "Retailer_Name", "Preferred_Language", "Distributor_ID"],
        "Product_Master": ["SKU_ID", "Distributor_Billing_Price_INR", "MOQ_Units"],
        "Purchase_History": ["Retailer_ID", "SKU_ID", "Last_Order_Quantity_Units"],
        "Distributor_Inventory": ["Distributor_ID", "SKU_ID", "Available_Stock_Units"],
        "Retailer_Preferences": ["Retailer_ID", "Do_Not_Call_Flag"],
        "Call_Scenarios": ["Scenario_ID"],
    }
    for sheet, cols in required.items():
        if sheet not in sheets:
            raise ValueError(f"Workbook is missing sheet {sheet!r}")
        missing = set(cols) - set(sheets[sheet].columns)
        if missing:
            raise ValueError(f"{sheet} is missing columns {sorted(missing)}")
        n_null = int(sheets[sheet].isna().sum().sum())
        if n_null:
            issues.append(f"{sheet}: {n_null} empty cells")

    pm = sheets["Product_Master"]
    products = {
        r.SKU_ID: Product(
            sku=r.SKU_ID, brand=r.Brand, name=r.Product_Name, pack_size=str(r.Pack_Size),
            category=r.Category, mrp=float(r.MRP_INR), price=float(r.Distributor_Billing_Price_INR),
            selling_unit=r.Selling_Unit, moq=int(r.MOQ_Units),
        )
        for r in pm.itertuples(index=False)
    }
    for p in products.values():
        if p.price > p.mrp:
            issues.append(f"{p.sku}: billing price {p.price} above MRP {p.mrp}")

    prefs = sheets["Retailer_Preferences"].set_index("Retailer_ID")
    retailers: dict[str, Retailer] = {}
    for r in sheets["Retailer_Master"].itertuples(index=False):
        if r.Retailer_ID not in prefs.index:
            issues.append(f"{r.Retailer_ID}: no Retailer_Preferences row; skipped")
            continue
        p = prefs.loc[r.Retailer_ID]
        if p.Preferred_Language != r.Preferred_Language:
            issues.append(
                f"{r.Retailer_ID}: language differs between sheets "
                f"({r.Preferred_Language} vs {p.Preferred_Language}); using Preferences"
            )
        retailers[r.Retailer_ID] = Retailer(
            id=r.Retailer_ID, name=r.Retailer_Name, city=r.City, state=r.State,
            language=p.Preferred_Language, outlet_type=r.Outlet_Type, segment=r.Retailer_Segment,
            distributor_id=r.Distributor_ID, contact_id=r.Synthetic_Contact_ID,
            est_monthly_sales=float(r.Estimated_Monthly_Sales_INR),
            calling_window=p.Preferred_Calling_Window,
            preferred_brands=tuple(b.strip() for b in str(p.Preferred_Brands).split(",") if b.strip()),
            purchase_frequency_days=int(p.Purchase_Frequency_Days),
            typical_order_value=float(p.Typical_Order_Value_INR),
            cross_sell_opportunity=str(p.Cross_Sell_Opportunity),
            do_not_call=str(p.Do_Not_Call_Flag).strip().lower() == "yes",
        )

    history: dict[str, list[HistoryRow]] = {}
    seen: set[tuple[str, str]] = set()
    bad_dates = 0
    for r in sheets["Purchase_History"].itertuples(index=False):
        if r.Retailer_ID not in retailers or r.SKU_ID not in products:
            issues.append(f"{r.Transaction_ID}: unknown retailer/SKU; skipped")
            continue
        key = (r.Retailer_ID, r.SKU_ID)
        if key in seen:
            issues.append(f"{r.Transaction_ID}: duplicate retailer-SKU row; kept first")
            continue
        seen.add(key)
        row = HistoryRow(
            sku=r.SKU_ID, order_date=_to_date(r.Order_Date),
            last_qty=int(r.Last_Order_Quantity_Units), prev_qty=int(r.Previous_Order_Quantity_Units),
            avg_monthly=int(r.Average_Monthly_Quantity_Units), days_since=int(r.Days_Since_Last_Order),
        )
        if row.order_date + timedelta(days=row.days_since) != config.REF_DATE:
            bad_dates += 1
        history.setdefault(r.Retailer_ID, []).append(row)
    if bad_dates:
        issues.append(f"Purchase_History: {bad_dates} rows where Order_Date + Days_Since != REF_DATE")

    stock: dict[tuple[str, str], Stock] = {}
    for r in sheets["Distributor_Inventory"].itertuples(index=False):
        s = Stock(int(r.Available_Stock_Units), str(r.Stock_Status), _to_date(r.Last_Updated))
        if (s.available == 0) != (s.status == "Out of stock"):
            issues.append(f"{r.Distributor_ID}/{r.SKU_ID}: status {s.status!r} vs {s.available} units")
        stock[(r.Distributor_ID, r.SKU_ID)] = s
    for rt in retailers.values():
        missing = [sku for sku in products if (rt.distributor_id, sku) not in stock]
        if missing:
            issues.append(f"{rt.distributor_id}: no inventory row for {missing}")
            break

    scenarios = [
        Scenario(r.Scenario_ID, r.Scenario_Name, r.Retailer_Statement_or_Setup,
                 r.Expected_Agent_Behaviour, r.Pass_Criteria)
        for r in sheets["Call_Scenarios"].itertuples(index=False)
    ]

    # README claims vs reality: surfaced, not silently trusted.
    if len(sheets["Distributor_Inventory"]) != 100:
        issues.append(f"README says 100 inventory rows; workbook has {len(sheets['Distributor_Inventory'])}")
    if len(scenarios) != 20:
        issues.append(f"README says 20 scenarios; workbook has {len(scenarios)}")

    return DataStore(products, retailers, history, stock, scenarios, issues)


if __name__ == "__main__":
    store = load()
    print(f"{len(store.retailers)} retailers, {len(store.products)} SKUs, "
          f"{sum(map(len, store.history.values()))} history rows, {len(store.stock)} stock rows")
    print("Data-quality issues:")
    for i in store.issues:
        print(" -", i)
