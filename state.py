"""Orders this plugin made, in $HERMES_HOME/plugin-data/hybro-crm/orders.json.

Two kinds of keys: the dedupe key of create_order (conversation or session id) → {card_id, title},
and "s:<session id>" → the record the chat sync needs (card, contact, channel, KeyCRM chat ids).
"""
import json
import os
import threading
from pathlib import Path

_lock = threading.RLock()


def data_dir():
    home = Path(os.getenv("HERMES_HOME", Path.home() / ".hermes"))
    d = home / "plugin-data" / "hybro-crm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file():
    return data_dir() / "orders.json"


def _load():
    try:
        return json.loads(_file().read_text())
    except Exception:
        return {}


def seen(key):
    with _lock:
        return _load().get(key)


def remember(key, value):
    with _lock:
        data = _load()
        data[key] = value
        _file().write_text(json.dumps(data, ensure_ascii=False, indent=1))


def get(session_id):
    return seen("s:" + session_id) if session_id else None


def put(rec):
    remember("s:" + rec["session_id"], rec)


def sessions():
    """All order records (the «s:» keys)."""
    with _lock:
        return [v for k, v in _load().items() if k.startswith("s:") and isinstance(v, dict)]


def update(session_id, **fields):
    """Read-modify-write of one order record under the lock. Returns the record or None."""
    with _lock:
        data = _load()
        rec = data.get("s:" + session_id)
        if not rec:
            return None
        rec.update(fields)
        data["s:" + session_id] = rec
        _file().write_text(json.dumps(data, ensure_ascii=False, indent=1))
        return rec
