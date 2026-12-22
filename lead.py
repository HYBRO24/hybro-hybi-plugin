"""request_manager: the client only asks for a manager (no order) → a card in «Заявка на менеджера».
If an order follows in the same conversation, create_order moves this same card (see order.py)."""
import json
import logging
import threading

from . import config, keycrm, prices, state, sync
from .order import _channel, _fail, _lock, _notify_manager, _phone

log = logging.getLogger("hybro_crm")

SCHEMA = {
    "name": "request_manager",
    "description": (
        "Передати заявку менеджеру БЕЗ замовлення: клієнт просто просить зв'язатися, проконсультувати, "
        "порахувати. Створює картку «Заявка на менеджера». Викликай після того, як клієнт дав ім'я і "
        "телефон. Якщо клієнт вже вибрав товар і оформлює покупку, використовуй create_order."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Ім'я клієнта"},
            "phone": {"type": "string", "description": "Телефон клієнта, напр. +380671234567"},
            "comment": {"type": "string", "description": "З чим звертається клієнт, що цікавить (1–3 речення)"},
            "items": {"type": "array", "description": "Товари, що цікавлять (коди з прайсу), якщо вже відомі",
                      "items": {"type": "object",
                                "properties": {"code": {"type": "string"}, "qty": {"type": "integer"}},
                                "required": ["code"]}},
        },
        "required": ["name", "phone"],
    },
}


def lead_status(kind):
    return {"pipeline_id": config.PIPELINES[kind]["pipeline_id"], "status_id": config.LEAD_STATUSES[kind]}


def request_manager(args, **kw):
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
            return _fail("Невідомі коди товарів: " + ", ".join(unknown) + ". Візьми точні коди з прайсу.")
        with _lock:
            prev = key and state.seen("lead:" + key)
            if prev:
                return json.dumps({"ok": True, "duplicate": True, "note": "Заявку вже передано менеджеру."},
                                  ensure_ascii=False)
            channel = _channel(session_id)
            kind = prices.pipeline_kind(lines) if lines else "hybro"
            comment = "\n".join(filter(None, [
                f"Хайбі · {config.CHANNELS[channel]['label']} · заявка менеджеру (без замовлення)",
                "Цікавить: " + "; ".join(f"{l['name']} × {l['quantity']}" for l in lines) if lines else "",
                f"Коментар: {args['comment']}" if args.get("comment") else ""]))
            card = keycrm.create_card(
                title=f"Хайбі: {name}", source_id=config.source_id(channel),
                contact={"full_name": name, "phone": phone},
                products=lines, comment=comment, **lead_status(kind))
            if key:
                state.remember("lead:" + key, {"card_id": card["id"], "kind": kind, "contact_id": card.get("contact_id")})
        contact_id = card.get("contact_id")
        threading.Thread(target=_notify_manager, daemon=True,
                         args=(f"Заявка менеджеру від Хайбі ({config.CHANNELS[channel]['label']})\n"
                               f"№{card['id']} · {name}, {phone}\n{comment}",)).start()
        if session_id:      # the conversation is copied to the card's chat, as for orders
            state.put({"session_id": session_id, "card_id": card["id"], "contact_id": contact_id,
                       "channel": channel, "name": name, "phone": phone, "pipeline": kind, "lead": True})
            threading.Thread(target=sync.fallback, args=(session_id,), daemon=True).start()
        return json.dumps({"ok": True, "request": f"№{card['id']}",
                           "note": "Заявку передано менеджеру. Не кажи, що замовлення оформлено."},
                          ensure_ascii=False)
    except Exception as e:
        log.exception("hybro-crm: request_manager failed")
        return _fail("CRM тимчасово недоступна. Скажи, що менеджер зв'яжеться в робочий час.", detail=str(e)[:200])
