"""Waybill watcher: Хайбі's cards that the manager moved to «Оплачено» → a Nova Poshta waybill.

HYBRO_TTN_ENABLED=1: creates the waybill, writes its number into the card's «Замітка» and sends it with
the installation videos to the client from the company Telegram account (client unreachable → manager).
Otherwise it only decides and logs (plugin-data/hybro-crm/ttn.log).
One KeyCRM request per round, and none when there is no open order.

No duplicates: before the NP request the record is marked «creating»; if the answer is lost, the next
round first looks the waybill up in NP by its marker (InfoRegClientBarcodes = "KeyCRM <card>").
"""
import fcntl
import logging
import re
import threading
import time

from . import config, keycrm, notify, novaposhta as np, state

log = logging.getLogger("hybro_crm")
TTN_RE = re.compile(r"(?<!\d)(?:20|59)\d{12}(?!\d)")   # NP waybill: 14 digits
_started = False


def _log(text):
    try:
        with open(state.data_dir() / "ttn.log", "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except Exception:
        pass
    log.info("hybro-crm ttn: %s", text)


def decide(rec, card):
    """What to do with one paid card. Returns (action, detail): skip_manual / blocked / create."""
    manual = TTN_RE.search(card.get("manager_comment") or "")
    if manual:
        return "skip_manual", manual.group(0)
    d = rec.get("delivery") or {}
    if not d.get("city_ref") or not (d.get("warehouse_ref") or d.get("street_ref")):
        return "blocked", "доставку не перевірено в НП"
    lines = [{"name": p.get("name"), "quantity": p.get("quantity") or 1} for p in card.get("products") or []]
    if not lines:
        return "blocked", "у картці немає товарів"
    kg, assumed = config.weight_of(lines)
    cost = sum(float(p.get("price") or 0) * (p.get("quantity") or 1) for p in card.get("products") or [])
    return "create", {"weight_kg": kg, "cost": int(cost), "delivery": d.get("text"),
                      "weight_assumed": assumed, "lines": lines,
                      "recipient": rec.get("recipient") or {"name": rec.get("name"), "phone": rec.get("phone")}}


def marker(card_id):
    return f"KeyCRM {card_id}"


def _note(card_id, text):
    try:
        keycrm.append_comment(card_id, text)
    except Exception as e:
        log.warning("hybro-crm: card %s note failed: %s", card_id, e)


def _done(rec, number, by):
    state.update(rec["session_id"], ttn={"number": number, "by": by},
                 ttn_attempt={"status": "done", "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    _log(f"картка {rec['card_id']}: ТТН {number} ({by})")


def _send(rec, number, lines, again=False):
    kinds = {"hybrid" if str(l["name"]).upper().startswith("HYBRID") else "hybro" for l in lines}
    where = notify.ttn_to_client(rec, number, kinds)
    state.update(rec["session_id"], notified=where)
    if again and where == "none":
        return                                 # already said in the card
    _note(rec["card_id"], {"client": f"Хайбі: ТТН {number} і відео монтажу надіслано клієнту в Telegram.",
                           "manager": f"Хайбі: ТТН {number} передано менеджеру, щоб переслав клієнту.",
                           "none": f"Хайбі: ТТН {number} нікому не надіслано — передайте клієнту вручну."}[where])
    _log(f"картка {rec['card_id']}: ТТН надіслано → {where}")


def create(rec, card, plan):
    """Real waybill for one paid card. Called only with HYBRO_TTN_ENABLED=1."""
    cid = rec["card_id"]
    if (rec.get("ttn_attempt") or {}).get("status") == "creating":   # last answer was lost
        found = np.find(marker(cid))
        if found:
            _done(rec, found, "plugin")
            _note(cid, f"ТТН НП: {found} (створив Хайбі)")
            _send(rec, found, plan["lines"])
            return
    rcp = plan["recipient"]
    state.update(rec["session_id"], ttn_attempt={"status": "creating", "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    try:
        r = np.create(delivery=rec["delivery"], recipient_name=rcp["name"], recipient_phone=rcp["phone"],
                      seats=config.seats_of(plan["lines"]), cost=plan["cost"],
                      description=config.description_of(plan["lines"]), marker=marker(cid))
    except np.NPError as e:                    # NP said no: nothing was created
        if "many requests" in str(e).lower():  # NP rate limit: just try again next round
            state.update(rec["session_id"], ttn_attempt=None, ttn_plan=None)
            _log(f"картка {cid}: ліміт запитів НП, спробую в наступному колі")
            return
        state.update(rec["session_id"], ttn_attempt={"status": "failed", "error": str(e)[:200]})
        _log(f"картка {cid}: НП відмовила — {e}")
        _note(cid, f"Хайбі: ТТН не створено — {e}. Виправте й переведіть картку в «Оплачено» ще раз "
                   f"або створіть ТТН вручну і впишіть номер сюди.")
        return
    # any other error: the record stays «creating», the next round looks the waybill up first
    _done(rec, r["number"], "plugin")
    _note(cid, f"ТТН НП: {r['number']} (створив Хайбі). Доставка ≈ {r.get('delivery_cost')} грн, "
               f"платить отримувач; орієнтовно {r.get('date') or '—'}." +
          (f" Вага за замовчуванням ({config.DEFAULT_WEIGHT} кг) для: " + ", ".join(map(str, plan["weight_assumed"]))
           if plan["weight_assumed"] else ""))
    _send(rec, r["number"], plan["lines"])


def _resend():
    """Waybills nobody was told about: try again, unless the waybill is gone from NP."""
    for rec in state.sessions():
        if rec.get("notified") != "none" or (rec.get("ttn") or {}).get("by") != "plugin":
            continue
        number, tries = rec["ttn"]["number"], rec.get("notify_tries", 0) + 1
        if tries > 60:
            continue
        state.update(rec["session_id"], notify_tries=tries)
        try:
            if np.find(marker(rec["card_id"])) != number:
                state.update(rec["session_id"], notified="gone")
                continue
            lines = [{"name": p.get("name")} for p in keycrm.get_card(rec["card_id"]).get("products") or []]
        except Exception as e:
            log.warning("hybro-crm: resend for card %s postponed: %s", rec["card_id"], e)
            continue
        _send(rec, number, lines, again=True)


def _half(rec, card):
    """Half paid: one message «у виготовленні», no waybill. Once per order."""
    if rec.get("half") or not config.ttn_enabled():
        return
    state.update(rec["session_id"], half={"at": time.strftime("%Y-%m-%d %H:%M:%S")})   # first: never twice
    where = notify.half_to_client(rec)
    _note(rec["card_id"], {"client": "Хайбі: клієнту надіслано повідомлення, що замовлення у виготовленні (оплата 50%).",
                           "manager": "Хайбі: повідомлення про виготовлення передано менеджеру, щоб переслав клієнту.",
                           "none": "Хайбі: нікому не надіслано повідомлення про виготовлення, напишіть клієнту вручну."}[where])
    _log(f"картка {card['id']}: оплата 50%, повідомлення → {where}")


def tick():
    _resend()
    open_recs = {r["card_id"]: r for r in state.sessions() if r.get("card_id") and not r.get("ttn")}
    if not open_recs:
        return 0
    all_cards = keycrm.cards_in(list(config.PAID_STATUSES) + list(config.HALF_STATUSES))
    cards = [c for c in all_cards if c.get("status_id") not in config.HALF_STATUSES]
    paid = {c.get("id") for c in cards}
    for c in all_cards:
        if c.get("status_id") in config.HALF_STATUSES and open_recs.get(c.get("id")):
            _half(open_recs[c["id"]], c)
    for cid, rec in open_recs.items():        # left «Оплачено»: forget the last decision, so moving
        if cid not in paid and rec.get("ttn_plan"):   # it back to «Оплачено» tries again
            state.update(rec["session_id"], ttn_plan=None)
    n = 0
    for card in cards:
        rec = open_recs.get(card.get("id"))
        if not rec:
            continue                        # not Хайбі's card: never touched
        full = keycrm.get_card(card["id"])  # products and comment as the manager left them
        action, detail = decide(rec, full)
        sig = f"{action}:{detail}"
        creating = (rec.get("ttn_attempt") or {}).get("status") == "creating"
        if (rec.get("ttn_plan") or {}).get("sig") == sig and not (creating and config.ttn_enabled()):
            continue                        # nothing new since the last round
        n += 1
        if action == "skip_manual":
            _log(f"картка {card['id']}: менеджер уже вписав ТТН {detail}, свою не створюю")
            state.update(rec["session_id"], ttn={"number": detail, "by": "manager"}, ttn_plan={"sig": sig})
            continue
        live = config.ttn_enabled()
        shown = ({k: v for k, v in detail.items() if k not in ("recipient", "lines")}
                 if isinstance(detail, dict) else detail)
        _log(f"картка {card['id']} ({config.PAID_STATUSES.get(full.get('status_id'), '?')}): "
             f"{action} — {shown} [{'СТВОРЮЮ' if live else 'ПРОБНО'}]")   # no client name/phone in the log
        state.update(rec["session_id"], ttn_plan={"sig": sig, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        if not live:
            continue
        if action == "blocked":
            _note(card["id"], f"Хайбі: ТТН не створено — {detail}.")
        elif action == "create":
            create(state.get(rec["session_id"]), full, detail)
    return n


GEN = time.time()       # when this copy of the plugin was loaded
STEP = 10               # s between lock checks


def _wanted():
    """Load time of a newer copy that is alive and waiting for the lock, or 0."""
    try:
        gen, at = (state.data_dir() / "ttn.want").read_text().split()
        return float(gen) if time.time() - float(at) < 3 * STEP else 0
    except Exception:
        return 0


def _hold():
    """Work while holding the lock; return when a newer copy of the plugin asks for it."""
    while True:
        try:
            tick()
        except Exception:
            log.exception("hybro-crm: waybill round failed")
        for _ in range(config.TTN_POLL_SECONDS // STEP):
            time.sleep(STEP)
            if _wanted() > GEN:
                return


def _loop():
    """Only one copy works, the newest. The lock is held all the time, not per round: threads of
    older plugin versions stay in memory until Hermes restarts, and this keeps them idle."""
    while True:
        try:
            with open(state.data_dir() / "ttn.lock", "w") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    if _wanted() <= GEN:
                        (state.data_dir() / "ttn.want").write_text(f"{GEN} {time.time()}")
                else:
                    log.info("hybro-crm: waybill watcher is active")
                    _hold()
                    log.info("hybro-crm: waybill watcher handed over to a newer copy")
        except Exception:
            log.exception("hybro-crm: waybill loop failed")
        time.sleep(STEP if _wanted() <= GEN else 3 * STEP)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="hybro-crm-ttn").start()
