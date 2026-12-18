"""create_order: validate → price → card → notify manager → (background) chat copy."""
import json
import logging
import os
import re
import threading
from pathlib import Path

from . import config, keycrm, prices, sync, transcript
from .http import request

log = logging.getLogger("hybro_crm")
_lock = threading.Lock()

PAYMENTS = {
    "privat": "ФОП, ПриватБанк",
    "pumb": "ФОП, ПУМБ",
    "ukrsib": "ФОП, Укрсиббанк",
    "tov": "ТОВ «Хайбро Технолоджіс» (з ПДВ)",
    "50_50": "50% передоплата + 50% перед відправкою",
    "installment": "розстрочка (оформлює менеджер)",
}

SCHEMA = {
    "name": "create_order",
    "description": (
        "Оформити замовлення HYBRO: створює картку в CRM, передає менеджеру всю розмову. "
        "Викликай ЛИШЕ після того, як клієнт підтвердив підсумок замовлення і дав ім'я та телефон. "
        "Ціни не передавай: їх бере система. Повертає номер замовлення або помилку."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Ім'я та прізвище клієнта"},
            "phone": {"type": "string", "description": "Телефон клієнта, напр. +380671234567"},
            "items": {
                "type": "array", "minItems": 1,
                "description": "Товари: код моделі як у прайсі (напр. «HYBRO S 3M BB», «Тримач HYBRO MB 450», «HYBRID C 600 B») і кількість",
                "items": {"type": "object",
                          "properties": {"code": {"type": "string"}, "qty": {"type": "integer"}},
                          "required": ["code"]},
            },
            "delivery": {"type": "string",
                         "description": "Нова Пошта: місто і № вантажного відділення або адреса для кур'єра; «уточнить менеджер», якщо ще немає"},
            "payment": {"type": "string", "enum": list(PAYMENTS),
                        "description": "Спосіб оплати"},
            "edrpou": {"type": "string", "description": "ЄДРПОУ, якщо оплата від ТОВ"},
            "connection": {"type": "string", "description": "Підключення: прихований монтаж / в розетку"},
            "comment": {"type": "string",
                        "description": "Що ще важливо менеджеру: питання клієнта, побажання, обставини (1–3 речення)"},
            "is_dealer": {"type": "boolean", "description": "Клієнт — дилер/магазин (оптове замовлення)"},
        },
        "required": ["name", "phone", "items"],
    },
}


def _fail(msg, **extra):
    return json.dumps({"ok": False, "error": msg, **extra}, ensure_ascii=False)


def _phone(p):
    d = re.sub(r"\D", "", p or "")
    if len(d) == 10 and d.startswith("0"):
        d = "38" + d
    if len(d) == 12 and d.startswith("380"):
        return "+" + d
    return None


def _state_file():
    home = Path(os.getenv("HERMES_HOME", Path.home() / ".hermes"))
    p = home / "plugin-data" / "hybro-crm" / "orders.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _seen(key):
    p = _state_file()
    try:
        return json.loads(p.read_text()).get(key)
    except Exception:
        return None


def _remember(key, value):
    p = _state_file()
    try:
        data = json.loads(p.read_text())
    except Exception:
        data = {}
    data[key] = value
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1))


def _channel(session_id):
    try:
        from gateway.session_context import get_session_env  # type: ignore
        plat = get_session_env("HERMES_SESSION_PLATFORM")
        if plat == "telegram":
            return "telegram"
        if plat:
            return "site"
    except Exception:
        pass
    try:
        if transcript.session_info(session_id).get("source") == "telegram":
            return "telegram"
    except Exception:
        pass
    return "site"


def _summary(a, lines, channel, total):
    goods = "; ".join(f"{l['name']} × {l['quantity']} — {l['price'] * l['quantity']:,} грн".replace(",", " ")
                      for l in lines)
    parts = [
        f"Хайбі · {config.CHANNELS[channel]['label']}",
        f"Товари: {goods}. Разом {total:,} грн".replace(",", " "),
        f"Доставка: {a.get('delivery') or 'уточнити'}",
        f"Оплата: {PAYMENTS.get(a.get('payment'), 'уточнити')}" + (f", ЄДРПОУ {a['edrpou']}" if a.get("edrpou") else ""),
    ]
    if a.get("connection"):
        parts.append(f"Підключення: {a['connection']}")
    if a.get("comment"):
        parts.append(f"Коментар: {a['comment']}")
    return "\n".join(parts)


def _notify_manager(text):
    token, chat = config.env("TELEGRAM_BOT_TOKEN"), config.env("HYBRO_MANAGER_TG_CHAT_ID")
    if not (token and chat):
        return False
    try:
        request("POST", f"https://api.telegram.org/bot{token}/sendMessage",
                data={"chat_id": chat, "text": text, "disable_web_page_preview": True})
        return True
    except Exception as e:
        log.warning("hybro-crm: manager notify failed: %s", e)
        return False


def create_order(args, **kw):
    session_id = kw.get("session_id") or ""
    key = kw.get("conversation_id") or session_id
    try:
        if not config.env("KEYCRM_API_KEY"):
            return _fail("CRM не налаштована. Скажи клієнту, що менеджер зв'яжеться, і на цьому зупинись.")
        name = (args.get("name") or "").strip()
        phone = _phone(args.get("phone"))
        if len(name) < 2:
            return _fail("Немає імені клієнта. Попроси ім'я.")
        if not phone:
            return _fail("Телефон не схожий на український номер. Попроси перевірити номер.")
        lines, unknown = prices.resolve(args.get("items"))
        if unknown:
            return _fail("Невідомі коди товарів: " + ", ".join(unknown) +
                         ". Візьми точні коди з прайсу і повтори.")
        if not lines:
            return _fail("Немає товарів.")
        with _lock:
            prev = key and _seen(key)
            if prev:
                return json.dumps({"ok": True, "order": prev["title"], "duplicate": True,
                                   "note": "Це замовлення вже передано менеджеру раніше."},
                                  ensure_ascii=False)
            channel = _channel(session_id)
            kind = prices.pipeline_kind(lines, bool(args.get("is_dealer")))
            total = sum(l["price"] * l["quantity"] for l in lines)
            comment = _summary(args, lines, channel, total)
            card = keycrm.create_card(
                title=f"Хайбі: {name}",
                source_id=config.CHANNELS[channel]["source_id"],
                contact={"full_name": name, "phone": phone},
                products=lines, comment=comment, **config.PIPELINES[kind])
            card_id = card["id"]
            title = f"№{card_id}"
            if key:
                _remember(key, {"card_id": card_id, "title": title})
        contact_id = card.get("contact_id")
        if not contact_id:
            try:
                contact_id = keycrm.card_contact_id(card_id)
            except Exception:
                contact_id = None
        _notify_manager(f"Нове замовлення від Хайбі ({config.CHANNELS[channel]['label']})\n"
                        f"{title} · {name}, {phone}\n{comment}")
        if session_id:
            threading.Thread(target=sync.run, daemon=True,
                             args=(session_id, card_id, contact_id, channel, name)).start()
        return json.dumps({"ok": True, "order": title, "total": total,
                           "items": [f"{l['name']} × {l['quantity']}" for l in lines]},
                          ensure_ascii=False)
    except Exception as e:
        log.exception("hybro-crm: create_order failed")
        return _fail("CRM тимчасово недоступна. Збери ім'я і телефон, скажи, що менеджер зв'яжеться "
                     "в робочий час, і не кажи, що замовлення оформлено.", detail=str(e)[:200])
