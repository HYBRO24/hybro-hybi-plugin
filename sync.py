"""Keep the «Спілкування» tab of a KeyCRM card in step with the Hermes conversation.

After create_order the whole conversation so far is copied once; from then on every turn
(the client's message and Хайбі's reply) is appended to the same KeyCRM chat, and photos the
client sends go to the card's files. The post_llm_call hook drives it (on_turn); a timer in
create_order does the first copy if the hook never fires.
"""
import base64
import json
import logging
import os
import re
import shutil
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
    photos = _attach_pending(rec)  # photos the client sent before the order
    try:
        lines = transcript.fetch(rec["session_id"])
        mark = "[фото — у файлах картки]" if photos else "[фото]"
        for l in lines:
            if l["role"] == "client":   # no server paths in KeyCRM
                l["text"] = _PATH.sub("[фото]", l["text"]).replace("[фото]", mark)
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
# Telegram photos reach the agent as files in Hermes' cache; the message carries their path
_PATH = re.compile(r"(/[^\s\"'<>()\[\]]+\.(jpe?g|png|webp|gif))", re.I)
_MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}
MAX_PHOTO = 10 * 1024 * 1024
KEEP_PENDING_DAYS = 3             # photos of chats without an order are deleted after this


def _parts(content):
    if isinstance(content, list):
        return content
    return [content] if content else []


def _image_of(p):
    """(mime, ext, bytes) for one content part, or a file path (str), or None."""
    if isinstance(p, str):
        return None
    if not isinstance(p, dict):
        return None
    src = p.get("source") if isinstance(p.get("source"), dict) else None   # Anthropic style
    if src and src.get("type") == "base64" and src.get("data"):
        mime = src.get("media_type") or "image/jpeg"
        return (mime, mime.split("/")[-1].replace("jpeg", "jpg"), base64.b64decode(src["data"]))
    img = p.get("image_url")
    url = img.get("url") if isinstance(img, dict) else (img if isinstance(img, str) else p.get("url") or "")
    hit = _DATA_URL.match(url or "")
    if hit:
        return (hit.group(1), hit.group(2).replace("jpeg", "jpg"), base64.b64decode(hit.group(3)))
    if url and url.startswith("/"):
        return url
    return None


def _photos(history, user_message=""):
    """Images the client sent this turn, as (mime, ext, bytes). Site: inline in the message;
    Telegram: a file in Hermes' cache named in the text. Never raises."""
    out, paths, texts = [], set(), []
    last = next((m for m in reversed(history or []) if isinstance(m, dict) and m.get("role") == "user"), None)
    for content in ((last or {}).get("content"), user_message):
        for p in _parts(content):
            try:
                got = _image_of(p)
            except Exception:
                got = None
            if isinstance(got, tuple):
                out.append(got)
            elif isinstance(got, str):
                paths.add(got)
            if isinstance(p, str):
                texts.append(p)
            elif isinstance(p, dict) and isinstance(p.get("text"), str):
                texts.append(p["text"])
    for text in texts:
        paths.update(m.group(1) for m in _PATH.finditer(text))
    for path in sorted(paths):
        try:
            if os.path.isfile(path) and 0 < os.path.getsize(path) <= MAX_PHOTO:
                ext = path.rsplit(".", 1)[1].lower()
                out.append((_MIME[ext], ext.replace("jpeg", "jpg"), open(path, "rb").read()))
        except Exception:
            pass
    uniq, seen = [], set()      # the same picture may sit in history and in user_message
    for ph in out:
        key = (len(ph[2]), ph[2][:64])
        if key not in seen:
            seen.add(key)
            uniq.append(ph)
    return uniq


def _shape(x, depth=0):
    """Structure of a hook argument without its content, for debugging formats."""
    if depth > 3:
        return "…"
    if isinstance(x, dict):
        return {k: _shape(v, depth + 1) for k, v in list(x.items())[:12]}
    if isinstance(x, list):
        return [_shape(v, depth + 1) for v in x[:6]]
    if isinstance(x, str):
        return f"str[{len(x)}]" + (":" + x[:22] if x.startswith(("data:", "/", "[")) else "")
    return type(x).__name__


def _debug(session_id, user_message, history):
    try:
        (state.data_dir() / "last_turn.json").write_text(json.dumps(
            {"session": session_id[:12], "at": time.strftime("%Y-%m-%d %H:%M:%S"),
             "user_message": _shape(user_message), "last": _shape((history or [])[-2:])},
            ensure_ascii=False, indent=1))
    except Exception:
        pass


def _pending_dir(session_id):
    return state.data_dir() / "photos" / re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)


def _stash(session_id, photos):
    """Photos sent before the order: kept until create_order puts them on the card."""
    root = state.data_dir() / "photos"
    cutoff = time.time() - KEEP_PENDING_DAYS * 86400
    for d in root.glob("*") if root.exists() else []:
        try:
            if d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass
    d = _pending_dir(session_id)
    d.mkdir(parents=True, exist_ok=True)
    for i, (_, ext, data) in enumerate(photos, 1):
        if len(list(d.iterdir())) >= 20:
            break
        (d / f"{time.strftime('%m%d-%H%M%S')}-{i}.{ext}").write_bytes(data)


def _attach_pending(rec):
    """Photos stashed before the order → card files. Returns how many."""
    d = _pending_dir(rec["session_id"])
    if not d.exists():
        return 0
    n = 0
    for f in sorted(d.iterdir()):
        ext = f.suffix.lstrip(".").lower()
        try:
            keycrm.attach_file(rec["card_id"], f"foto-{rec['card_id']}-{f.name}", f.read_bytes(),
                               _MIME.get(ext, "image/jpeg"))
            n += 1
        except Exception as e:
            log.warning("hybro-crm: photo upload failed for card %s: %s", rec["card_id"], e)
    shutil.rmtree(d, ignore_errors=True)
    return n


def _upload(rec, photos):
    n = 0
    for i, (mime, ext, data) in enumerate(photos, 1):
        try:
            keycrm.attach_file(rec["card_id"], f"foto-{rec['card_id']}-{time.strftime('%m%d-%H%M%S')}-{i}.{ext}",
                               data, mime)
            n += 1
        except Exception as e:
            log.warning("hybro-crm: photo upload failed for card %s: %s", rec["card_id"], e)
    return n


def _turn(rec, user_message, reply, photos):
    n = _upload(rec, photos)
    text = _PATH.sub("", transcript.clean("user", user_message or "")).strip()
    if photos:
        note = f"[фото: {n} у файлах картки]" if n else "[фото не вдалося зберегти]"
        text = text.replace(transcript.PHOTO, "").strip()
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
    """post_llm_call hook, after every reply of every session. Without an order it only keeps
    the turn's photos (if any) for a possible order; with one it syncs the chat."""
    if not session_id:
        return
    history = list(conversation_history or [])[-4:]
    _debug(session_id, user_message, history)
    if not state.get(session_id):
        photos = _photos(history, user_message)
        if photos:
            try:
                _stash(session_id, photos)
            except Exception:
                log.exception("hybro-crm: could not keep photos of session %s", session_id)
        return
    threading.Thread(target=_sync, daemon=True, name="hybro-crm-sync",
                     args=(session_id, user_message, assistant_response, history)).start()


def _sync(session_id, user_message, reply, history):
    with _lock:
        rec = state.get(session_id)
        if not rec:
            return
        try:
            if "chat" not in rec:          # the create_order turn: copy everything so far
                _first_copy(rec, reply)
            elif rec["chat"].get("crm"):   # later turns: append
                _turn(rec, user_message, reply, _photos(history, user_message))
            elif rec["chat"].get("failed"):  # no chat: at least the photos
                _upload(rec, _photos(history, user_message))
        except Exception:
            log.exception("hybro-crm: sync failed for session %s", session_id)


def fallback(session_id):
    """Timer from create_order: the first copy, if the turn hook has not done it."""
    time.sleep(FALLBACK_SECONDS)
    with _lock:
        rec = state.get(session_id)
        if rec and "chat" not in rec:
            _first_copy(rec)
