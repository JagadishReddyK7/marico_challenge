"""Business-engine tests. Each test names the brief scenario (CSxx) or rule it protects."""
import pytest

from marico_agent import config
from marico_agent.catalog import resolve_product, to_selling_units
from marico_agent.data import load
from marico_agent.orders import Order
from marico_agent.planner import call_brief, call_queue, plan_call
from marico_agent.recommender import cross_sell_candidate, replenishment_plan


@pytest.fixture(scope="module")
def store():
    return load()


# ---- data -------------------------------------------------------------------
def test_data_loads_and_reports_readme_mismatches(store):
    assert (len(store.retailers), len(store.products), len(store.stock)) == (100, 20, 200)
    assert sum(map(len, store.history.values())) == 1000
    assert any("100 inventory rows" in i for i in store.issues)
    assert any("20 scenarios" in i for i in store.issues)


def test_stock_uses_retailer_distributor_mapping(store):
    # R013 maps to D002, where P005 is out of stock; D001 has it.
    assert store.retailers["R013"].distributor_id == "D002"
    assert store.stock_for("R013", "P005").available == 0
    assert store.stock[("D001", "P005")].available > 0


# ---- catalogue / units ----------------------------------------------------------
def test_exact_product(store):
    r = resolve_product(store, "Parachute coconut oil 500 ml")
    assert r.status == "matched" and r.candidates[0].sku == "P001"


def test_cs12_small_bottle_is_ambiguous(store):
    r = resolve_product(store, "Parachute small bottle")
    assert r.status == "ambiguous" and len(r.candidates) > 1


def test_saffola_1_litre_is_ambiguous_gold_vs_active(store):
    r = resolve_product(store, "Saffola 1 litre")
    assert {p.sku for p in r.candidates} == {"P006", "P008"}


def test_unknown_product_not_found(store):
    assert resolve_product(store, "Dettol soap").status == "not_found"


@pytest.mark.parametrize("unit", ["box", "boxes", "case", "carton", "peti"])
def test_cs07_boxes_never_converted(store, unit):
    q = to_selling_units(store.products["P001"], 10, unit)
    assert not q.ok and q.code == "UNIT_NEEDS_CLARIFICATION"


def test_exact_unit_conversions(store):
    P = store.products
    assert to_selling_units(P["P006"], 10, "litre").units == 10   # README: 10 L Saffola Gold = 10 units
    assert to_selling_units(P["P007"], 10, "litre").units == 2    # 5 L packs
    assert to_selling_units(P["P001"], 2, "dozen").units == 24
    assert to_selling_units(P["P007"], 7, "litre").code == "UNIT_NOT_DIVISIBLE"
    assert to_selling_units(P["P001"], 1.5, "piece").code == "FRACTIONAL_QUANTITY"


# ---- order state ------------------------------------------------------------------
def test_cs04_cs17_change_after_read_back_forces_new_read_back(store):
    o = Order(store, "R003")
    assert o.set_line("P001", 10).ok
    rb = o.read_back()
    assert o.set_line("P001", 15).ok                            # retailer changes mind
    stale = o.confirm(rb.data["version"], "haan")
    assert not stale.ok and stale.code == "STALE_READ_BACK"
    rb2 = o.read_back()
    done = o.confirm(rb2.data["version"], "haan confirm kar do")
    assert done.ok
    rec = done.data["order"]
    assert [(l["sku"], l["quantity"]) for l in rec["lines"]] == [("P001", 15)]


def test_no_confirmation_without_read_back(store):
    o = Order(store, "R003")
    o.set_line("P001", 5)
    assert o.confirm(o.version, "yes").code == "NOT_READ_BACK"


def test_cs03_out_of_stock_never_enters_order(store):
    o = Order(store, "R013")                                     # D002: P005 = 0
    r = o.set_line("P005", 5)
    assert not r.ok and r.code == "OUT_OF_STOCK"
    assert "P005" not in o.lines
    assert o.to_record()["unfulfilled_demand"] == [{"sku": "P005", "units": 5}]


def test_cs13_quantity_capped_at_stock(store):
    o = Order(store, "R003")                                     # D001: P006 = 13
    r = o.set_line("P006", 20)
    assert r.code == "INSUFFICIENT_STOCK" and r.data["available"] == 13
    assert o.set_line("P006", 13).ok
    assert o.to_record()["unfulfilled_demand"] == [{"sku": "P006", "units": 7}]


def test_unusual_quantity_needs_explicit_confirmation(store):
    o = Order(store, "R003")
    r = o.set_line("P001", 100)                                  # usual ~6-7
    assert r.code == "UNUSUAL_QUANTITY"
    assert o.set_line("P001", 100, confirm_unusual=True).ok


def test_relative_change_is_computed_in_code(store):
    o = Order(store, "R003")
    o.set_line("P001", 10)
    o.change_line("P001", +5)
    assert o.lines["P001"] == 15
    o.change_line("P001", -15)
    assert "P001" not in o.lines


def test_cs08_price_is_billing_price_only(store):
    o = Order(store, "R003")
    o.set_line("P001", 2)
    assert o.total() == 2 * store.products["P001"].price
    assert "discount" not in str(o.to_record()).lower()


def test_confirmed_order_is_immutable(store):
    o = Order(store, "R003")
    o.set_line("P001", 2)
    o.confirm(o.read_back().data["version"], "yes")
    assert o.set_line("P001", 3).code == "ORDER_CLOSED"


def test_order_record_has_oms_fields(store):
    o = Order(store, "R003")
    o.set_line("P001", 2)
    rec = o.confirm(o.read_back().data["version"], "yes").data["order"]
    for k in ["order_id", "retailer_id", "distributor_id", "lines", "order_total_inr", "status", "confirmed_at"]:
        assert rec[k]
    assert rec["distributor_id"] == "D001"


# ---- recommendations and planning -----------------------------------------------
def test_suggestions_never_exceed_stock_for_any_retailer(store):
    for rid in store.retailers:
        for s in replenishment_plan(store, rid):
            assert s.suggested_qty <= s.stock_available


def test_dnc_retailers_never_called(store):
    blocked = {p.retailer_id for p in call_queue(store) if p.action == "blocked_dnc"}
    assert blocked == {"R001", "R025", "R082"}
    assert plan_call(store, "R001").action == "blocked_dnc"


def test_brief_is_short_enough_for_a_phone_call(store):
    for rid in store.retailers:
        assert len(call_brief(store, rid).focus_skus) <= config.BRIEF_TOP_SKUS


def test_cross_sell_respects_no_clear_opportunity(store):
    for r in store.retailers.values():
        if "no clear" in r.cross_sell_opportunity.lower():
            assert cross_sell_candidate(store, r.id) is None


def test_cs14_cross_sell_is_in_stock_and_not_already_in_basket(store):
    for rid in store.retailers:
        b = call_brief(store, rid)
        if b.cross_sell:
            assert store.stock_for(rid, b.cross_sell.sku).available >= b.cross_sell.trial_qty > 0
            assert b.cross_sell.sku not in {s.sku for s in b.focus_skus}
