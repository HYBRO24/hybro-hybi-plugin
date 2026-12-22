"""Retail prices from prices.json. The model never sets a price: only the code and quantity."""
import re
import threading
import time

from . import config
from .http import request

_lock = threading.Lock()
_cache = {"at": 0.0, "items": None}


def _norm(code):
    return re.sub(r"\s+", " ", str(code or "")).strip().upper()


def load(force=False):
    with _lock:
        if not force and _cache["items"] and time.time() - _cache["at"] < config.PRICES_TTL:
            return _cache["items"]
        data = request("GET", config.PRICES_URL, timeout=15)
        items = {}
        for sec in data["sections"]:
            for it in sec["items"]:
                items[_norm(it["name"])] = {"name": it["name"], "price": it["price"],
                                            "section": sec["key"], "title": sec["title"]}
        _cache.update(at=time.time(), items=items)
        return items


def resolve(lines):
    """[{code, qty}] → (priced lines, unknown codes). Unknown codes are reported, not guessed."""
    items = load()
    out, unknown = [], []
    for ln in lines or []:
        code = _norm(ln.get("code"))
        qty = int(ln.get("qty") or 1)
        if qty < 1 or qty > 50:
            unknown.append(f"{ln.get('code')} (кількість {qty})")
            continue
        it = items.get(code)
        if not it:
            unknown.append(str(ln.get("code")))
            continue
        out.append({"sku": it["name"], "name": it["name"], "price": it["price"], "quantity": qty,
                    "section": it["section"]})
    return out, unknown


def pipeline_kind(lines, is_dealer=False):
    if is_dealer:
        return "dealer"
    secs = {ln["section"] for ln in lines} - config.ACCESSORY_SECTIONS
    if secs and secs <= config.HYBRID_SECTIONS:
        return "hybrid"
    return "hybro"
