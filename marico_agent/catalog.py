"""Product resolution and unit conversion: turning what the retailer *said* into a SKU and a unit count.

Division of labour with the LLM:
- The LLM turns speech in any language into a short English query
  ("parachute coconut oil 500 ml", "parachute small bottle"). It is good at that.
- This module decides deterministically which SKU(s) that query can mean. It never
  guesses: if more than one SKU fits, it returns them all as `ambiguous` and the agent
  must ask (CS12). This is the "don't guess" rule from the scenarios, enforced in code.

Unit rule (CS07 / surprise "10 boxes instead of 10 pieces"):
- Exact conversions are maths, not guesses: dozen = 12, litres or grams that divide
  exactly into the pack size (10 L of Saffola Gold 1 L = 10 packs).
- Box/case/carton/peti have no conversion in the master data, so we refuse and the
  agent asks for pieces. We never invent a case size.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .data import DataStore, Product

# ---- vocabulary --------------------------------------------------------------
BRAND_ALIASES = {
    "parachute": "Parachute", "saffola": "Saffola", "safola": "Saffola", "livon": "Livon",
    "setwet": "Set Wet", "nihar": "Nihar",
}
# If the retailer names only the brand (+ size), the trade means the flagship line.
# Used only to *narrow* candidates; it is flagged as an assumption and read back explicitly.
DEFAULT_LINE = {
    "Parachute": "Parachute Coconut Oil",
    "Nihar": "Nihar Naturals Coconut Oil",
    "Livon": "Livon Serum",
}
WORD_ALIASES = {  # common spoken or Hindi/Telugu romanised forms -> catalogue words
    "nariyal": "coconut", "kobbari": "coconut", "tel": "oil", "tél": "oil", "nune": "oil",
    "advanced": "advansed", "deo": "deodorant", "shahad": "honey", "aloevera": "aloe",
    "masala": "masala", "peanut": "peanut", "gel": "gel",
}
SMALL_WORDS = {"small", "smaller", "smallest", "chhota", "chota", "chhoti", "choti", "chinna", "little", "mini"}
BIG_WORDS = {"big", "bigger", "biggest", "large", "bada", "badi", "bara", "pedda", "family"}
STOPWORDS = {"the", "a", "of", "bottle", "pack", "packet", "wala", "wali", "vala", "ka", "ki", "ke", "and"}

SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(ml|millilitre|milliliter|l|lt|ltr|litre|liter|litres|liters|"
    r"g|gm|gms|gram|grams|kg|kgs|kilo)\b"
)
HALF_RE = re.compile(r"\b(half|aadha|adha)\s*(l|ltr|litre|liter|kg|kilo)\b")


def parse_size(text: str) -> tuple[float, str] | None:
    """'500 ml' -> (500, 'ml'); '1 litre' -> (1000, 'ml'); '1 kg' -> (1000, 'g')."""
    text = text.lower()
    m = HALF_RE.search(text)
    if m:
        return (500.0, "ml") if m.group(2).startswith(("l", "lt")) else (500.0, "g")
    m = SIZE_RE.search(text)
    if not m:
        return None
    amount, unit = float(m.group(1)), m.group(2)
    if unit.startswith("m"):
        return amount, "ml"
    if unit.startswith("l"):
        return amount * 1000, "ml"
    if unit.startswith("k"):
        return amount * 1000, "g"
    return amount, "g"


def _tokens(text: str) -> list[str]:
    text = text.lower().replace("set wet", "setwet").replace("set-wet", "setwet").replace("aloe vera", "aloevera")
    text = SIZE_RE.sub(" ", text)
    toks = re.findall(r"[a-zA-ZÀ-ɏ]+", text)
    return [WORD_ALIASES.get(t, t) for t in toks if t not in STOPWORDS]


def _name_tokens(p: Product) -> set[str]:
    return set(_tokens(p.name.replace("Aloe Vera", "aloevera")))


@dataclass
class Resolution:
    status: str                       # matched | ambiguous | not_found | size_not_available
    candidates: list[Product] = field(default_factory=list)
    assumed_default_line: bool = False
    note: str = ""


def resolve_product(store: DataStore, query: str, retailer_id: str | None = None) -> Resolution:
    toks = _tokens(query)
    size = parse_size(query)
    brands = {BRAND_ALIASES[t] for t in toks if t in BRAND_ALIASES}
    wants_small = any(t in SMALL_WORDS for t in toks)
    wants_big = any(t in BIG_WORDS for t in toks)
    variant_words = {t for t in toks if t not in BRAND_ALIASES and t not in SMALL_WORDS | BIG_WORDS}

    cands = list(store.products.values())
    if brands:
        cands = [p for p in cands if p.brand in brands]

    # Keep the products whose names share the most variant words with the query.
    scored = [(len(variant_words & _name_tokens(p)), p) for p in cands]
    best = max((s for s, _ in scored), default=0)
    assumed = False
    if best > 0:
        cands = [p for s, p in scored if s == best]
    elif not brands:
        return Resolution("not_found", note=f"No product matches '{query}'.")
    elif len(brands) == 1 and (line := DEFAULT_LINE.get(next(iter(brands)))):
        cands = [p for p in cands if p.name == line]
        assumed = True

    if size:
        sized = [p for p in cands if parse_size(p.pack_size) == size]
        if not sized:
            return Resolution(
                "size_not_available", candidates=cands, assumed_default_line=assumed,
                note=(f"No {size[0]:g} {size[1]} pack in this line; available packs listed. "
                      f"If '{query}' contained a total quantity (e.g. '10 litre'), search without it "
                      f"and pass it as quantity + unit instead."),
            )
        cands = sized

    # Order: products this retailer already buys first, so the agent can ask
    # "the 200 ml one you usually take?" instead of reading out a list.
    bought = {h.sku for h in store.history_for(retailer_id)} if retailer_id else set()
    cands.sort(key=lambda p: (p.sku not in bought, p.sku))

    note = ""
    if (wants_small or wants_big) and not size and len(cands) > 1:
        note = "Size words like small/big are relative: confirm the exact pack size."
    if len(cands) == 1:
        return Resolution("matched", cands, assumed, note)
    return Resolution("ambiguous", cands, assumed, note or "More than one product fits: ask which one.")


# ---- quantity / units ---------------------------------------------------------
PIECE_UNITS = {"", "piece", "pieces", "pc", "pcs", "unit", "units", "nos", "no", "number", "bottle",
               "bottles", "pack", "packs", "packet", "packets", "sachet", "sachets", "jar", "jars",
               "tin", "tins", "tube", "tubes", "can", "cans", "pouch", "pouches", "dabba"}
DOZEN_UNITS = {"dozen", "dozens", "darjan", "dazan", "doz"}
CASE_UNITS = {"box", "boxes", "case", "cases", "carton", "cartons", "peti", "petti", "crate", "crates",
              "outer", "outers", "strip", "strips", "bundle", "bundles", "packet-box"}
VOLUME_UNITS = {"ml": 1, "l": 1000, "ltr": 1000, "litre": 1000, "litres": 1000, "liter": 1000, "liters": 1000}
WEIGHT_UNITS = {"g": 1, "gm": 1, "gram": 1, "grams": 1, "kg": 1000, "kgs": 1000, "kilo": 1000}


@dataclass
class Quantity:
    ok: bool
    units: int = 0
    code: str = ""        # error code when not ok
    message: str = ""


def to_selling_units(product: Product, quantity: float, unit: str = "piece") -> Quantity:
    u = (unit or "").strip().lower()
    if quantity is None or quantity <= 0:
        return Quantity(False, code="INVALID_QUANTITY", message="Quantity must be positive.")

    if u in CASE_UNITS:
        return Quantity(False, code="UNIT_NEEDS_CLARIFICATION",
                        message=f"No {u}-to-piece conversion exists in master data for {product.label}. "
                                f"Ask for the TOTAL number of {product.selling_unit}s. Do not ask how many are in "
                                f"a {u} and do not multiply.")
    if u in DOZEN_UNITS:
        units = quantity * 12
    elif u in PIECE_UNITS or u == product.selling_unit.lower():
        units = quantity
    elif u in VOLUME_UNITS or u in WEIGHT_UNITS:
        size = parse_size(product.pack_size)
        per_unit = VOLUME_UNITS.get(u) or WEIGHT_UNITS.get(u)
        dim = "ml" if u in VOLUME_UNITS else "g"
        if size is None or size[1] != dim:
            return Quantity(False, code="UNIT_MISMATCH",
                            message=f"{product.label} is not sold by {'volume' if dim == 'ml' else 'weight'}.")
        packs = quantity * per_unit / size[0]
        if abs(packs - round(packs)) > 1e-9:
            return Quantity(False, code="UNIT_NOT_DIVISIBLE",
                            message=f"{quantity:g} {u} is not a whole number of {product.pack_size} packs. "
                                    f"Ask for the number of packs.")
        units = packs
    else:
        return Quantity(False, code="UNKNOWN_UNIT", message=f"Unit '{unit}' not understood. Ask for pieces.")

    if abs(units - round(units)) > 1e-9:
        return Quantity(False, code="FRACTIONAL_QUANTITY", message="Quantity must be whole units.")
    units = int(round(units))
    if units < product.moq:
        return Quantity(False, code="BELOW_MOQ", message=f"Minimum order is {product.moq}.")
    return Quantity(True, units=units)
