"""create_order: validate → price → card → notify manager → (background) chat copy."""
import json
import logging
import os
import re
import threading
from pathlib import Path

from . import config, delivery as dlv, keycrm, notify, prices, state, sync, transcript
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
                         "description": "Нова Пошта: місто і № вантажного відділення або адреса. Перед цим перевір через "
                                        "check_delivery: перевірена доставка підставиться сама. «уточнить менеджер», якщо ще немає"},
            "recipient_name": {"type": "string", "description": "Отримувач посилки, якщо не сам клієнт"},
            "recipient_phone": {"type": "string", "description": "Телефон отримувача, якщо не клієнт"},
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


def _channel(session_id):
    if (session_id or "").startswith("tg-hybro-"):   # the MTProto bridge of the company account
        return "telegram"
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


def _summary(a, lines, channel, total, checked=None):
    goods = "; ".join(f"{l['name']} × {l['quantity']} — {l['price'] * l['quantity']:,} грн".replace(",", " ")
                      for l in lines)
    parts = [
        f"Хайбі · {config.CHANNELS[channel]['label']}",
        f"Товари: {goods}. Разом {total:,} грн".replace(",", " "),
        f"Доставка: {checked['text']} (перевірено НП)" if checked else
        f"Доставка: {a.get('delivery') or 'уточнити'}" + (" — ⚠️ не перевірено в НП" if a.get("delivery") else ""),
        f"Оплата: {PAYMENTS.get(a.get('payment'), 'уточнити')}" + (f", ЄДРПОУ {a['edrpou']}" if a.get("edrpou") else ""),
    ]
    if a.get("recipient_name") or a.get("recipient_phone"):
        parts.append(f"Отримувач: {a.get('recipient_name') or ''} {a.get('recipient_phone') or ''}".rstrip())
    if a.get("connection"):
        parts.append(f"Підключення: {a['connection']}")
    if a.get("comment"):
        parts.append(f"Коментар: {a['comment']}")
    return "\n".join(parts)


def _notify_manager(text):
    return notify.to_manager(text)


def _note_lead(lead_id, order_id):
    try:
        keycrm.append_comment(lead_id, f"Хайбі: клієнт оформив замовлення, воно в картці №{order_id}.")
    except Exception:
        log.warning("hybro-crm: lead card %s note failed", lead_id)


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
            prev = key and state.seen(key)
            if prev:
                return json.dumps({"ok": True, "order": prev["title"], "duplicate": True,
                                   "note": "Це замовлення вже передано менеджеру раніше."},
                                  ensure_ascii=False)
            channel = _channel(session_id)
            kind = prices.pipeline_kind(lines, bool(args.get("is_dealer")))
            total = sum(l["price"] * l["quantity"] for l in lines)
            checked = dlv.checked(session_id)
            comment = _summary(args, lines, channel, total, checked)
            lead = key and state.seen("lead:" + key)
            promoted = False
            if lead:                                   # the manager request becomes the order: same card,
                try:                                   # moved to the order's pipeline if that differs
                    promoted = keycrm.promote_card(lead["card_id"], config.PIPELINES[kind]["pipeline_id"],
                                                   config.PIPELINES[kind]["status_id"], lines, comment)
                except Exception:
                    log.exception("hybro-crm: lead card %s not promoted, making a new card", lead["card_id"])
            if promoted:
                card = {"id": lead["card_id"], "contact_id": lead.get("contact_id")}
            else:
                card = keycrm.create_card(
                    title=f"Хайбі: {name}",
                    source_id=config.source_id(channel),
                    contact={"full_name": name, "phone": phone},
                    products=lines, comment=comment, **config.PIPELINES[kind])
                if lead:
                    _note_lead(lead["card_id"], card["id"])
            card_id = card["id"]
            title = f"№{card_id}"
            if key:
                state.remember(key, {"card_id": card_id, "title": title})
            recipient = {"name": (args.get("recipient_name") or name).strip(),
                         "phone": _phone(args.get("recipient_phone")) or phone}
        contact_id = card.get("contact_id")
        if not contact_id:
            try:
                contact_id = keycrm.card_contact_id(card_id)
            except Exception:
                contact_id = None
        threading.Thread(target=_notify_manager, daemon=True,   # MTProto send may take a while
                         args=(f"Нове замовлення від Хайбі ({config.CHANNELS[channel]['label']})\n"
                               f"{title} · {name}, {phone}\n{comment}",)).start()
        if session_id:  # chat copy: the post_llm_call hook after this turn, or the timer
            rec = dict(state.get(session_id) or {}) if promoted else {}   # keeps the chat of the lead
            rec.pop("lead", None)
            rec.update({"session_id": session_id, "card_id": card_id, "contact_id": contact_id,
                        "channel": channel, "name": name, "phone": phone, "recipient": recipient,
                        "pipeline": kind, "delivery": checked})
            state.put(rec)
            threading.Thread(target=sync.fallback, args=(session_id,), daemon=True).start()
        return json.dumps({"ok": True, "order": title, "total": total,
                           "items": [f"{l['name']} × {l['quantity']}" for l in lines],
                           "delivery_checked": bool(checked)},
                          ensure_ascii=False)
    except Exception as e:
        log.exception("hybro-crm: create_order failed")
        return _fail("CRM тимчасово недоступна. Збери ім'я і телефон, скажи, що менеджер зв'яжеться "
                     "в робочий час, і не кажи, що замовлення оформлено.", detail=str(e)[:200])
