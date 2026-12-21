"""check_delivery / update_delivery: the client's Nova Poshta choice, checked against NP's directory.

The last good check of a session is kept in orders.json under "d:<session>"; create_order and
update_delivery take it from there, so the model never passes NP refs itself.
"""
import json
import logging
import re

from . import config, keycrm, novaposhta as np, prices, state

log = logging.getLogger("hybro_crm")

CHECK_SCHEMA = {
    "name": "check_delivery",
    "description": (
        "Перевірити доставку Новою Поштою за довідником НП: населений пункт, вантажне відділення або адресу. "
        "Викликай, коли клієнт назвав місто й відділення/адресу, і ще раз — для остаточного вибору перед create_order. "
        "Скло їде лише у вантажне відділення або на адресу. Повертає перевірену доставку, варіанти або що перепитати."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "Населений пункт, як назвав клієнт"},
            "region": {"type": "string", "description": "Область, якщо клієнт назвав або ти перепитала"},
            "warehouse": {"type": "string", "description": "Номер відділення, напр. «12»"},
            "street": {"type": "string", "description": "Вулиця — для доставки на адресу"},
            "house": {"type": "string"},
            "flat": {"type": "string"},
            "items": {"type": "array", "description": "Товари (code, qty) — щоб оцінити ціну доставки",
                      "items": {"type": "object", "properties": {"code": {"type": "string"},
                                                                 "qty": {"type": "integer"}}}},
        },
        "required": ["city"],
    },
}

UPDATE_SCHEMA = {
    "name": "update_delivery",
    "description": (
        "Змінити доставку у вже оформленому замовленні, поки ТТН ще не створена. Спершу перевір нову доставку "
        "через check_delivery і отримай «так» клієнта. Якщо ТТН уже є — передай зміну менеджеру."
    ),
    "parameters": {"type": "object", "properties": {}},
}


def _out(**kw):
    return json.dumps(kw, ensure_ascii=False)


def _num(s):
    m = re.search(r"\d+", s or "")
    return m.group(0).lstrip("0") or "0" if m else ""


def _estimate(city_ref, items, to_door):
    if not items:
        return None
    try:
        lines, unknown = prices.resolve(items)
        if unknown or not lines:
            return None
        kg, _ = config.weight_of(lines)
        cost = sum(l["price"] * l["quantity"] for l in lines)
        est = {"price_uah": np.price(city_ref, kg, cost, to_door), "weight_kg": kg}
        try:
            est["date"] = np.delivery_date(city_ref, to_door)
        except Exception:
            pass
        est["note"] = "орієнтовно, за тарифом НП; точну суму рахує НП при відправці"
        return est
    except Exception as e:
        log.info("hybro-crm: NP estimate failed: %s", e)
        return None


def check_delivery(args, **kw):
    session_id = kw.get("session_id") or ""
    city = (args.get("city") or "").strip()
    if len(city) < 2:
        return _out(ok=False, ask="Назва населеного пункту?")
    try:
        found = np.settlements(city, args.get("region") or "")
        if not found:
            return _out(ok=False, ask=f"НП не знає населеного пункту «{city}». Перепитай назву й область.")
        if len(found) > 1 and not args.get("region") and len({f["area"] for f in found}) > 1:
            return _out(ok=False, ask="Є кілька населених пунктів з такою назвою. Перепитай область.",
                        options=[f["title"] for f in found[:6]])
        s = found[0]
        d = {"city": s["title"], "city_ref": s["city_ref"], "settlement_ref": s["settlement_ref"]}
        if args.get("street"):
            if not s["address_ok"]:
                return _out(ok=False, ask=f"У {s['title']} НП не возить на адресу. Запропонуй вантажне відділення.")
            st = np.streets(s["settlement_ref"], args["street"])
            if not st:
                return _out(ok=False, ask=f"Вулицю «{args['street']}» у {s['title']} не знайдено. Перепитай назву.")
            if not (args.get("house") or "").strip():
                return _out(ok=False, ask="Номер будинку (і квартири, якщо є)?")
            d.update(kind="address", street=st[0]["title"], street_ref=st[0]["ref"],
                     house=args["house"].strip(), flat=(args.get("flat") or "").strip())
            d["text"] = (f"Нова Пошта, адресна доставка: {s['title']}, {d['street']}, буд. {d['house']}"
                         + (f", кв. {d['flat']}" if d["flat"] else ""))
        else:
            ws = np.warehouses(s["city_ref"], cargo_only=False)
            cargo = [w for w in ws if w["cargo"]]
            want = _num(args.get("warehouse"))
            hit = next((w for w in ws if w["number"] == want), None) if want else None
            if hit and hit["cargo"]:
                d.update(kind="warehouse", warehouse=hit["title"], warehouse_ref=hit["ref"],
                         warehouse_number=hit["number"])
                d["text"] = f"Нова Пошта, {s['title']}, вантажне {hit['title']}"
            else:
                if not cargo:
                    why = "У цьому населеному пункті немає вантажних відділень. Запропонуй доставку на адресу."
                elif hit:
                    why = f"Відділення №{want} не вантажне, скло туди не приймуть. Запропонуй вантажне або адресу."
                elif want:
                    why = f"Відділення №{want} у {s['title']} немає. Запропонуй вантажне."
                else:
                    why = "Запропонуй клієнту вантажне відділення або доставку на адресу."
                return _out(ok=False, ask=why, city=s["title"],
                            cargo_warehouses=[w["title"] for w in cargo[:10]],
                            address_ok=s["address_ok"])
    except Exception as e:
        log.warning("hybro-crm: NP check failed: %s", e)
        return _out(ok=False, np_down=True,
                    ask="Довідник НП зараз не відповідає. Запиши місто й відділення/адресу текстом: "
                        "у замовленні буде позначка «перевірити доставку».")
    est = _estimate(d["city_ref"], args.get("items"), d["kind"] == "address")
    if session_id:
        state.remember("d:" + session_id, d)
    return _out(ok=True, delivery=d["text"], estimate=est,
                note="Покажи клієнту й попроси підтвердити. Безкоштовну доставку не обіцяй.")


def checked(session_id):
    return state.seen("d:" + session_id) if session_id else None


def update_delivery(args, **kw):
    session_id = kw.get("session_id") or ""
    rec = state.get(session_id)
    if not rec:
        return _out(ok=False, error="У цій розмові ще немає замовлення. Онови доставку в підсумку й виклич create_order.")
    if rec.get("ttn"):
        return _out(ok=False, error="ТТН уже створена. Скажи клієнту, що зміну передаси менеджеру.")
    d = checked(session_id)
    if not d:
        return _out(ok=False, error="Спершу перевір нову доставку через check_delivery.")
    if (rec.get("delivery") or {}).get("text") == d["text"]:
        return _out(ok=True, delivery=d["text"], note="Ця доставка вже в замовленні.")
    try:
        keycrm.append_comment(rec["card_id"], f"Хайбі: клієнт змінив доставку → {d['text']}")
    except Exception as e:
        log.warning("hybro-crm: delivery change note failed for card %s: %s", rec["card_id"], e)
        return _out(ok=False, error="CRM не прийняла зміну. Скажи клієнту, що передаси менеджеру.")
    state.update(session_id, delivery=d)
    return _out(ok=True, delivery=d["text"])
