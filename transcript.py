"""The conversation as the manager should see it: only the client's and Хайбі's lines."""
import re

from . import config
from .http import request

_SITE_CONTEXT = re.compile(r"^\s*\[(?:Контекст|Context)[^\]]*\]\s*", re.I)
_MARKERS = re.compile(r"\[\[[a-z_]+:.*?\]\]", re.S)


# What Hermes adds to a client's message that the client did not write
_SYSTEM_NOTE = re.compile(r"\[System note:[^\]]*\]\s*(?:\[Now:[^\]]*\])?|\[Now:[^\]]*\]", re.S)
# Telegram photos arrive as a vision description plus a hint with the cached file's path
_VISION = re.compile(r"\[The user sent an? (?:image|photo)[^\]]*\]\s*(?:\[If you need a closer look[^\]]*\])?"
                     r"|\[If you need a closer look[^\]]*\]", re.S | re.I)
_WIDGET_PHOTO = re.compile(r"\[Відвідувач надіслав фото без підпису\]\s*")
PHOTO = "[фото]"


def _text(content):
    """Text of a message; images become [фото]. Accepts a string or OpenAI/Anthropic content parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict):
                if p.get("type") in ("text", "input_text"):
                    parts.append(p.get("text", ""))
                elif p.get("type") in ("image_url", "input_image", "image"):
                    parts.append(PHOTO)
        return "\n".join(x for x in parts if x)
    return ""


def clean(role, text):
    text = _text(text)
    text = _MARKERS.sub("", text or "")
    text = text.replace("[screenshot]", PHOTO)
    if role == "user":
        text = _SITE_CONTEXT.sub("", text)
        text = _SYSTEM_NOTE.sub("", text)
        text = _VISION.sub(PHOTO, text)
        text = _WIDGET_PHOTO.sub("", text)
        text = re.sub(r"(\[фото\]\s*)+", PHOTO + "\n", text)   # one mark per run of photos
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def session_info(session_id):
    base, key = config.hermes_api()
    s = request("GET", f"{base}/api/sessions/{session_id}", token=key)
    return s.get("session", s)


def fetch(session_id):
    """[{role: 'client'|'bot', text, ts}] in chronological order."""
    base, key = config.hermes_api()
    page = request("GET", f"{base}/api/sessions/{session_id}/messages?limit=500", token=key)
    rows = sorted(page.get("data", []), key=lambda m: (m.get("timestamp") or 0, m.get("id") or 0))
    out = []
    for m in rows:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue  # tool results and system lines are not for the manager
        text = clean(role, _text(m.get("content")))
        if text:  # an assistant turn that only calls tools has no text
            out.append({"role": "client" if role == "user" else "bot", "text": text,
                        "ts": m.get("timestamp")})
    return out


def as_text(lines, title=""):
    head = [title, ""] if title else []
    body = [("Клієнт: " if l["role"] == "client" else "Хайбі: ") + l["text"] for l in lines]
    return "\n\n".join(head + body) + "\n"
