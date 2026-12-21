"""Messages from the company Telegram account (MTProto), by phone: the client's waybill and the
manager's notices. The plugin has no Telethon of its own: it runs tg_send.py with the bridge's venv.
If the client cannot be reached, the same text goes to the manager to forward."""
import json
import logging
import os
import subprocess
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
    api_id, api_hash = config.env("TG_API_ID"), config.env("TG_API_HASH")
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
    """Company account → manager's phone; if that fails, the bot → manager's chat id (if set)."""
    phone = config.manager_phone()
    if phone and send(phone, text, "Менеджер HYBRO").get("ok"):
        return True
    token, chat = config.env("TELEGRAM_BOT_TOKEN"), config.env("HYBRO_MANAGER_TG_CHAT_ID")
    if token and chat:
        try:
            from .http import request
            request("POST", f"https://api.telegram.org/bot{token}/sendMessage",
                    data={"chat_id": chat, "text": text, "disable_web_page_preview": True})
            return True
        except Exception as e:
            log.warning("hybro-crm: manager notify by bot failed: %s", e)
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
    r = send(rec.get("phone"), text, rec.get("name") or "")
    if r.get("ok"):
        return "client"
    card = rec.get("card_id")
    if to_manager(f"Не вдалося надіслати клієнту ТТН ({r.get('error')}). Перешліть, будь ласка.\n"
                  f"Картка №{card} · {rec.get('name')}, {rec.get('phone')}\n\n{text}"):
        return "manager"
    return "none"
