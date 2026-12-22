"""The client's waybill goes from the company Telegram account, by phone, through the queue of the
MTProto bridge; the manager's notices go from the bot.
If the client cannot be reached, the same text goes to the manager to forward."""
import json
import logging
import os
import time
from pathlib import Path

from . import config

log = logging.getLogger("hybro_crm")

VIDEOS = {
    "hybro": ["Складання та монтаж: https://www.youtube.com/watch?v=2jVK9yHACBw",
              "Підключення через кабельний вивід (прихований монтаж): https://www.youtube.com/watch?v=fIwoFFRW2IY",
              "Підключення в розетку: https://www.youtube.com/watch?v=WSKCtTL5yWU",
              "Налаштування та керування: https://www.youtube.com/watch?v=89dOc3vG9PQ"],
    "hybrid": ["Монтаж і встановлення панелі на стіну: https://www.youtube.com/watch?v=V5pS87CSikc",
               "Підключення до терморегулятора: https://www.youtube.com/watch?v=WaD0VO4tDgI"],
}


def _outbox():
    return Path(config.env("HYBRO_TG_DIR") or Path.home() / "tg-mtproto") / "outbox"


def send(job_id, phone, text, name="", wait=60):
    """Ask the bridge (hybro-tg-bridge, the only holder of the company account) to write to a phone.
    Job: outbox/<id>.json; answer: outbox/done/<id>.json. The bridge never sends one id twice.
    → {"ok": bool, "error"?}. Never raises."""
    box = _outbox()
    if not box.is_dir():
        return {"ok": False, "error": "NO_QUEUE"}          # the bridge has no queue yet
    job, done = box / f"{job_id}.json", box / "done" / f"{job_id}.json"
    out = None
    try:
        if not done.exists() and not job.exists():
            tmp = box / f"{job_id}.tmp"
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump({"id": job_id, "phone": phone, "name": name, "text": text}, f, ensure_ascii=False)
            os.replace(tmp, job)
        end = time.time() + wait
        while out is None:
            try:
                out = json.loads(done.read_text(encoding="utf-8"))
            except (OSError, ValueError):                  # not there yet, or half-written
                if time.time() >= end:
                    # taken back in time → surely not sent by us; otherwise nobody knows
                    try:
                        job.unlink()
                    except OSError:
                        pass
                    out = {"ok": False, "error": "TIMEOUT"}
                else:
                    time.sleep(1)
    except Exception as e:
        out = {"ok": False, "error": type(e).__name__}
    if not isinstance(out, dict):
        out = {"ok": False, "error": "UNKNOWN"}
    if not out.get("ok"):
        log.warning("hybro-crm: message to the client not sent: %s", out.get("error"))
    return out


def to_manager(text):
    """The bot → manager's chat id."""
    token, chat = config.env("TELEGRAM_BOT_TOKEN"), config.env("HYBRO_MANAGER_TG_CHAT_ID")
    if not (token and chat):
        log.error("hybro-crm: MANAGER NOT NOTIFIED, not set in Keys: %s", ", ".join(
            n for n, v in (("TELEGRAM_BOT_TOKEN", token), ("HYBRO_MANAGER_TG_CHAT_ID", chat)) if not v))
        return False
    from .http import request
    for attempt in range(3):
        try:
            request("POST", f"https://api.telegram.org/bot{token}/sendMessage",
                    data={"chat_id": chat, "text": text, "disable_web_page_preview": True})
            log.info("hybro-crm: manager notified by bot")
            return True
        except Exception as e:   # the error text may carry the URL with the token: hide it
            log.warning("hybro-crm: manager notify by bot failed (%d/3): %s", attempt + 1,
                        str(e).replace(token, "***")[:200])
            time.sleep(3 * attempt)
    log.error("hybro-crm: MANAGER NOT NOTIFIED")
    return False


def ttn_text(ttn, kinds):
    vids = [v for k in ("hybro", "hybrid") if k in kinds for v in VIDEOS[k]] or VIDEOS["hybro"]
    return ("Дякуємо за замовлення. Номер ТТН Нової Пошти: " + ttn + ".\n\n"
            "Щоб встановлення й налаштування були простими й швидкими, ось короткі відеоінструкції:\n"
            + "\n".join("— " + v for v in vids) +
            "\n\nКоли все буде встановлено, будемо вдячні, якщо поділитеся фото у вашому інтер'єрі. "
            "Якщо виникнуть питання щодо монтажу чи роботи, ми на зв'язку.")


def ttn_to_client(rec, ttn, kinds):
    """Client first; if not reachable, the manager gets the text to forward.
    Returns "client" | "manager" | "none"."""
    text = ttn_text(ttn, kinds)
    card = rec.get("card_id")
    who = f"Картка №{card} · {rec.get('name')}, {rec.get('phone')}"
    r = send(f"{card}-{ttn}", rec.get("phone"), text, rec.get("name") or "")
    if r.get("ok") is True:
        to_manager(f"ТТН {ttn} створено, клієнту надіслано в Telegram разом із відео.\n{who}")
        return "client"
    err = r.get("error")
    if err in ("UNKNOWN", "TIMEOUT"):
        head = ("ТТН створено, але невідомо, чи клієнт отримав її в Telegram. Перевірте чат з акаунта "
                "компанії; якщо повідомлення там немає, перешліть текст нижче.")
    else:                       # no queue at the bridge is the normal mode, not a failure
        why = {"NO_QUEUE": "", "NO_TELEGRAM": "Клієнта не знайдено в Telegram за цим номером.\n"}.get(
            err, f"Сам написати клієнту не зміг ({err}).\n")
        head = f"{why}ТТН створено. Перешліть клієнту, будь ласка, текст нижче."
    return "manager" if to_manager(f"{head}\n{who}\n\n{text}") else "none"


def half_text(days):
    return ("Дякуємо, оплату 50% отримали! Замовлення передано у виготовлення, це орієнтовно "
            f"{days} днів. Коли воно буде готове, напишемо й попросимо доплатити решту 50%, "
            "після цього відправимо Новою Поштою й надішлемо номер ТТН.")


def half_to_client(rec):
    """«Оплачено 50%»: tell the client it is in production. Client first, else the manager forwards.
    Returns "client" | "manager" | "none"."""
    text = half_text(config.ORDER_LEAD_DAYS)
    card = rec.get("card_id")
    who = f"Картка №{card} · {rec.get('name')}, {rec.get('phone')}"
    r = send(f"{card}-half", rec.get("phone"), text, rec.get("name") or "")
    if r.get("ok") is True:
        to_manager(f"Оплата 50%: клієнту надіслано повідомлення «у виготовленні».\n{who}")
        return "client"
    head = ("Оплата 50%. Сам написати клієнту не зміг, перешліть, будь ласка, текст нижче."
            if r.get("error") not in ("UNKNOWN", "TIMEOUT") else
            "Оплата 50%. Невідомо, чи клієнт отримав повідомлення; перевірте чат з акаунта компанії, "
            "інакше перешліть текст нижче.")
    return "manager" if to_manager(f"{head}\n{who}\n\n{text}") else "none"
