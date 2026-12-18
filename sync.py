"""Keep the «Спілкування» tab of a KeyCRM card in step with the Hermes conversation.

After create_order the whole conversation so far is copied once; from then on every turn
(the client's message and Хайбі's reply) is appended to the same KeyCRM chat, and photos the
client sends go to the card's files. The post_llm_call hook drives it (on_turn); a timer in
create_order does the first copy if the hook never fires.
"""
import base64
import logging
import re
import threading
import time

from . import config, keycrm, state, transcript
from .widget import WidgetChat

log = logging.getLogger("hybro_crm")
_lock = threading.Lock()          # one sync at a time: keeps lines in order across turns
FALLBACK_SECONDS = 90             # first copy by timer if no turn hook has done it by then


def _write(chat, crm, conv, lines):
    """Client lines through the widget, Хайбі's as operator replies, in order. Returns conv."""
    for ln in lines:
        if ln["role"] == "client":
            chat.send(ln["text"])
            if conv is None:
                conv = crm.find_conversation(chat.conversation_id)
                if not conv:
                    raise RuntimeError("KeyCRM did not show the widget conversation")
            if not crm.wait_incoming(conv["id"], ln["text"]):
                log.warning("hybro-crm: incoming line not seen in time, order may shift")
        elif conv is not None:
            crm.reply(conv["id"], config.BOT_SIGNATURE + ln["text"])
    return conv


def to_chat(lines, *, widget_token, contact_id, visitor_name):
    """A new KeyCRM chat with these lines, linked to the card's contact.
    Returns {crm, customer_id, conversation_id}. Raises on failure."""
    crm = keycrm.Internal()
    crm.token()                                   # fail early if the login is wrong
    chat = WidgetChat(widget_token)
    try:
        lines = list(lines)
        if not lines or lines[0]["role"] != "client":   # a chat must start with the visitor
            lines.insert(0, {"role": "client", "text": "[початок розмови]"})
        chat.start(visitor_name)
        conv = _write(chat, crm, None, lines)
        if contact_id:
            crm.link_contact(conv["id"], contact_id)
        return {"crm": conv["id"], "customer_id": chat.customer_id,
                "conversation_id": chat.conversation_id}
    finally:
        chat.close()


def _append(rec, lines):
    crm = keycrm.Internal()
    chat = WidgetChat(_token(rec))
    try:
        chat.resume(rec["chat"]["customer_id"], rec["chat"]["conversation_id"])
        _write(chat, crm, {"id": rec["chat"]["crm"]}, lines)
    finally:
        chat.close()


def _token(rec):
    token = config.widget_token(rec["channel"])
    if not token or not config.env("KEYCRM_HAIBI_LOGIN"):
        raise RuntimeError("chat sync is not configured (widget token / Хайбі login)")
    return token


def _visitor(rec):
    name = rec.get("name") or "Клієнт Хайбі"
    return f"{name} (Telegram)" if rec.get("channel") == "telegram" else name


def _first_copy(rec, last_reply=""):
    """Whole conversation so far → new KeyCRM chat; on failure a file on the card."""
    lines = []
    try:
        lines = transcript.fetch(rec["session_id"])
        reply = transcript.clean("assistant", last_reply)
        if reply and not any(l["role"] == "bot" and l["text"] == reply for l in lines[-3:]):
            lines.append({"role": "bot", "text": reply})   # the turn may not be stored yet
        rec["chat"] = to_chat(lines, widget_token=_token(rec), contact_id=rec.get("contact_id"),
                              visitor_name=_visitor(rec))
        log.info("hybro-crm: card %s chat %s, %d lines", rec["card_id"], rec["chat"]["crm"], len(lines))
    except Exception as e:
        log.warning("hybro-crm: chat sync failed for card %s: %s", rec["card_id"], e)
        rec["chat"] = {"failed": str(e)[:200]}
        try:
            keycrm.attach_text(rec["card_id"], f"perepyska-{rec['card_id']}.txt",
                               transcript.as_text(lines or transcript.fetch(rec["session_id"]),
                                                  f"Переписка з Хайбі ({rec['channel']})"))
        except Exception as e2:
            log.error("hybro-crm: transcript file failed for card %s: %s", rec["card_id"], e2)
    state.put(rec)


_DATA_URL = re.compile(r"^data:(image/(jpeg|png|webp|gif));base64,(.+)$", re.S)


def _photos(history):
    """Images of the last user message, as (mime, ext, bytes)."""
    for m in reversed(history or []):
        if m.get("role") != "user":
            continue
        out = []
        content = m.get("content")
        for p in content if isinstance(content, list) else []:
            img = p.get("image_url")
            url = img.get("url") if isinstance(img, dict) else (img or p.get("url") or "")
            hit = _DATA_URL.match(url or "")
            if hit:
                try:
                    out.append((hit.group(1), hit.group(2).replace("jpeg", "jpg"),
                                base64.b64decode(hit.group(3))))
                except Exception:
                    pass
        return out
    return []


def _turn(rec, user_message, reply, history):
    photos = _photos(history)
    names = []
    for i, (mime, ext, data) in enumerate(photos, 1):
        name = f"foto-{rec['card_id']}-{time.strftime('%m%d-%H%M%S')}-{i}.{ext}"
        try:
            keycrm.attach_file(rec["card_id"], name, data, mime)
            names.append(name)
        except Exception as e:
            log.warning("hybro-crm: photo upload failed for card %s: %s", rec["card_id"], e)
    text = transcript.clean("user", user_message or "")
    if photos:
        note = f"[фото: {len(names)} у файлах картки]" if names else "[фото не вдалося зберегти]"
        text = f"{text}\n{note}" if text else note
    lines = [l for l in ({"role": "client", "text": text},
                         {"role": "bot", "text": transcript.clean("assistant", reply or "")}) if l["text"]]
    if not lines:
        return
    try:
        _append(rec, lines)
    except Exception as e:  # keep it on the card anyway
        log.warning("hybro-crm: append failed for card %s: %s", rec["card_id"], e)
        keycrm.attach_text(rec["card_id"], f"perepyska-{rec['card_id']}-{time.strftime('%m%d-%H%M%S')}.txt",
                           transcript.as_text(lines, "Продовження переписки з Хайбі"))


def on_turn(session_id=None, user_message="", assistant_response="", conversation_history=None, **_):
    """post_llm_call hook: runs after every reply of every session; cheap unless it has an order."""
    if not session_id or not state.get(session_id):
        return
    threading.Thread(target=_sync, daemon=True, name="hybro-crm-sync",
                     args=(session_id, user_message, assistant_response,
                           list(conversation_history or [])[-4:])).start()


def _sync(session_id, user_message, reply, history):
    with _lock:
        rec = state.get(session_id)
        if not rec:
            return
        try:
            if "chat" not in rec:          # the create_order turn: copy everything so far
                _first_copy(rec, reply)
            elif rec["chat"].get("crm"):   # later turns: append
                _turn(rec, user_message, reply, history)
        except Exception:
            log.exception("hybro-crm: sync failed for session %s", session_id)


def fallback(session_id):
    """Timer from create_order: the first copy, if the turn hook has not done it."""
    time.sleep(FALLBACK_SECONDS)
    with _lock:
        rec = state.get(session_id)
        if rec and "chat" not in rec:
            _first_copy(rec)
