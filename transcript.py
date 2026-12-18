"""The conversation as the manager should see it: only the client's and Хайбі's lines."""
import re

from . import config
from .http import request

_SITE_CONTEXT = re.compile(r"^\s*\[(?:Контекст|Context)[^\]]*\]\s*", re.I)
_MARKERS = re.compile(r"\[\[[a-z_]+:.*?\]\]", re.S)


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # OpenAI content parts
        parts = []
        for p in content:
            if p.get("type") == "text":
                parts.append(p.get("text", ""))
            elif p.get("type") in ("image_url", "input_image"):
                parts.append("[фото]")
        return "\n".join(x for x in parts if x)
    return ""


def clean(role, text):
    text = _MARKERS.sub("", text or "")
    text = text.replace("[screenshot]", "[фото]")
    if role == "user":
        text = _SITE_CONTEXT.sub("", text)
    return text.strip()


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
