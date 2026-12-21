"""The client's waybill goes from the company Telegram account (MTProto), by phone; the manager's
notices go from the bot. The plugin has no Telethon of its own: it runs tg_send.py with the bridge's venv.
If the client cannot be reached, the same text goes to the manager to forward."""
import json
import logging
import os
import subprocess
import time
from pathlib import Path

from . import config

log = logging.getLogger("hybro_crm")
HERE = Path(__file__).resolve().parent

VIDEOS = {
    "hybro": ["Складання та монтаж: https://www.youtube.com/watch?v=2jVK9yHACBw",
              "Підключення через кабельний вивід (прихований монтаж): https://www.youtube.com/watch?v=fIwoFFRW2IY",
              "Підключення в розетку: https://www.youtube.com/watch?v=WSKCtTL5yWU",
              "Налаштування та керування: https://www.youtube.com/watch?v=89dOc3vG9PQ"],
    "hybrid": ["Монтаж і встановлення панелі на стіну: https://www.youtube.com/watch?v=V5pS87CSikc",
               "Підключення до терморегулятора: https://www.youtube.com/watch?v=WaD0VO4tDgI"],
}


def _tg_dir():
    return Path(config.env("HYBRO_TG_DIR") or Path.home() / "tg-mtproto")


def send(phone, text, name=""):
    """→ {"ok": bool, "error"?}. Never raises."""
    py = _tg_dir() / ".venv" / "bin" / "python"
    if not py.exists():
        return {"ok": False, "error": "NO_TELETHON"}
    api_id, api_hash = config.tg_key("TG_API_ID"), config.tg_key("TG_API_HASH")
    if not (api_id and api_hash):
        return {"ok": False, "error": "NO_TG_KEYS"}
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
           "TG_API_ID": api_id, "TG_API_HASH": api_hash}
    try:
        p = subprocess.run([str(py), "-I", str(HERE / "tg_send.py")], env=env, timeout=90,
                           input=json.dumps({"phone": phone, "text": text, "name": name,
                                             "session": str(_tg_dir() / "hybi-notify")}),
                           capture_output=True, text=True)
        out = json.loads((p.stdout or "").strip().splitlines()[-1])
    except Exception as e:
        out = {"ok": False, "error": type(e).__name__}
    if not out.get("ok"):
        log.warning("hybro-crm: telegram send failed: %s", out.get("error"))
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
    r = send(rec.get("phone"), text, rec.get("name") or "")
    if r.get("ok"):
        to_manager(f"ТТН {ttn} створено, клієнту надіслано в Telegram разом із відео.\n"
                   f"Картка №{card} · {rec.get('name')}, {rec.get('phone')}")
        return "client"
    # no company account set up is the normal mode, not a failure; a real failure is worth naming
    why = "" if r.get("error") in ("NO_TG_KEYS", "NO_TELETHON") else \
        f"Сам написати клієнту не зміг ({r.get('error')}).\n"
    if to_manager(f"ТТН створено. Перешліть клієнту, будь ласка, текст нижче.\n{why}"
                  f"Картка №{card} · {rec.get('name')}, {rec.get('phone')}\n\n{text}"):
        return "manager"
    return "none"
