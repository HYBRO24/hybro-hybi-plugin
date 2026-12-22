"""check_stock: наявність на складі з приватного репозиторію HYBRO24/hybro-stock-data (stock.json).

Правило клієнта 21.12: що є у файлі з qty > 0 — у наявності; чого немає (або 0) — під замовлення,
виготовлення ORDER_LEAD_DAYS днів. Ключі файлу = назви з prices.json. Модель кількість не вигадує.
"""
import json
import logging
import threading
import time

from . import config, prices
from .http import HttpError, request

log = logging.getLogger("hybro_crm")

SCHEMA = {
    "name": "check_stock",
    "description": (
        "Перевірити наявність товарів на складі. Викликай, коли клієнт питає про наявність чи строк, "
        "і перед create_order. Повертає по кожній позиції: «в наявності» або «під замовлення» "
        "(виготовлення ~20 днів, оплата 50% + 50%). Якщо ok=false — наявність не називай, передай менеджеру."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "items": {"type": "array", "description": "Товари: code як у прайсі і qty",
                      "items": {"type": "object", "properties": {"code": {"type": "string"},
                                                                 "qty": {"type": "integer"}}}},
        },
        "required": ["items"],
    },
}

_lock = threading.Lock()
_cache = {"at": 0.0, "stock": None}


def _out(**kw):
    return json.dumps(kw, ensure_ascii=False)


def load():
    with _lock:
        if _cache["stock"] is not None and time.time() - _cache["at"] < config.STOCK_TTL:
            return _cache["stock"]
        token = config.env("HYBRO_STOCK_TOKEN")
        if not token:
            raise RuntimeError("no HYBRO_STOCK_TOKEN")
        url = f"https://api.github.com/repos/{config.STOCK_REPO}/contents/stock.json"
        text = request("GET", url, token=token, timeout=15,
                       headers={"Accept": "application/vnd.github.raw+json"})
        data = json.loads(text) if isinstance(text, str) else text
        stock = {prices._norm(k): int((v or {}).get("qty") or 0)
                 for k, v in (data.get("stock") or {}).items() if isinstance(v, dict)}
        _cache.update(at=time.time(), stock=stock)
        return stock


def check_stock(args, **kw):
    lines, unknown = prices.resolve(args.get("items") or [])
    if unknown or not lines:
        return _out(ok=False, ask="Невідома позиція: " + ", ".join(unknown or ["немає товарів"]) +
                    ". Звір назву з прайсу й перепитай клієнта.")
    try:
        stock = load()
    except Exception as e:
        log.warning("hybro-crm: stock unavailable: %s", e)
        return _out(ok=False, error="Залишки зараз недоступні. Наявність не називай, передай менеджеру.")
    res = []
    for ln in lines:
        have = stock.get(prices._norm(ln["name"]), 0)
        if have >= ln["quantity"]:
            res.append({"name": ln["name"], "qty": ln["quantity"], "status": "в наявності", "in_stock": have})
        else:
            res.append({"name": ln["name"], "qty": ln["quantity"], "status": "під замовлення",
                        "in_stock": have, "lead_days": config.ORDER_LEAD_DAYS})
    return _out(ok=True, items=res, all_in_stock=all(r["status"] == "в наявності" for r in res),
                note=f"Під замовлення: виготовлення ~{config.ORDER_LEAD_DAYS} днів, оплата 50% + 50% після готовності. "
                     "Менеджер уточнює точну дату.")
