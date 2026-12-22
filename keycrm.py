"""KeyCRM: the official API (cards, files) and the web app's internal API (chats)."""
import threading
import time
import uuid

from . import config
from .http import request, unwrap


# ---------- official API (KEYCRM_API_KEY) ----------

def _api(method, path, **kw):
    return request(method, config.KEYCRM_API + path, token=config.env("KEYCRM_API_KEY"), **kw)


def create_card(*, title, source_id, pipeline_id, status_id, contact, products, comment):
    card = _api("POST", "/pipelines/cards", data={
        "title": title,
        "source_id": source_id,
        "pipeline_id": pipeline_id,
        "status_id": status_id,
        "manager_comment": comment,
        "contact": contact,
        "products": [{k: p[k] for k in ("sku", "name", "price", "quantity")} for p in products],
    })
    card = unwrap(card)
    if status_id and card.get("status_id") != status_id:  # create ignores the stage: move it
        try:
            _api("PUT", f"/pipelines/cards/{card['id']}", data={"status_id": status_id})  # → {"status": true}
            card["status_id"] = status_id
        except Exception:
            pass  # the card exists; a wrong stage is not worth failing the order
    return card


def promote_card(card_id, pipeline_id, status_id, products, comment):
    """A lead card becomes the order: new stage, the goods and the order summary on the same card.
    Checked live 22.12: the API takes «products» and a new «pipeline_id» (other pipeline) on PUT. Reads lag behind writes (see append_comment),
    so the answer of the PUT is trusted, not an immediate re-read. False only if KeyCRM refused."""
    r = _api("PUT", f"/pipelines/cards/{card_id}", data={
        "pipeline_id": pipeline_id, "status_id": status_id, "note": comment,   # «Замітка»: written as note, read as manager_comment
        "products": [{k: p[k] for k in ("sku", "name", "price", "quantity")} for p in products]})
    return not (isinstance(r, dict) and r.get("status") is False)


def card_contact_id(card_id):
    card = unwrap(_api("GET", f"/pipelines/cards/{card_id}?include=contact"))
    return card.get("contact_id") or (card.get("contact") or {}).get("id")


def get_card(card_id):
    return unwrap(_api("GET", f"/pipelines/cards/{card_id}?include=products,contact"))


def cards_in(status_ids, pages=3):
    """Cards on these stages (newest first), up to pages × 50."""
    out = []
    for page in range(1, pages + 1):
        r = _api("GET", "/pipelines/cards?limit=50&page=%d&filter%%5Bstatus_id%%5D=%s"
                 % (page, ",".join(map(str, status_ids))))
        out += (r or {}).get("data") or []
        if not r or (r.get("current_page") or page) >= (r.get("last_page") or page):
            break
    return out


_written = {}   # card id → [older texts of the comment …, the text we wrote last]


def append_comment(card_id, text):
    """Add a paragraph to the card's «Замітка», keeping what is there. The API reads it as
    manager_comment but writes it as note; reads lag a few minutes behind writes, so the answer
    of the PUT is trusted. If KeyCRM refuses, the text goes to the card as a file.
    Returns "comment" or "file"."""
    cur = (get_card(card_id).get("manager_comment") or "").rstrip()
    hist = _written.get(card_id) or []
    if cur in hist[:-1]:                       # stale read: our last write is not visible yet
        cur = hist[-1]
    new = f"{cur}\n\n{text}" if cur else text
    try:
        r = _api("PUT", f"/pipelines/cards/{card_id}", data={"note": new})
        if isinstance(r, dict) and r.get("status") is True:
            _written[card_id] = [t for t in hist if t != cur] + [cur, new.rstrip()]
            return "comment"
    except Exception:
        pass
    attach_text(card_id, f"hybi-{card_id}-{time.strftime('%m%d-%H%M%S')}.txt", text)
    return "file"


def attach_text(card_id, filename, text):
    """Upload a .txt and attach it to the card (fallback when the chat cannot be written)."""
    return attach_file(card_id, filename, text.encode(), "text/plain; charset=utf-8")


def attach_file(card_id, filename, data, ctype):
    """Upload bytes (a client's photo, a transcript) and attach them to the card."""
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + data + \
        f"\r\n--{boundary}--\r\n".encode()
    up = unwrap(_api("POST", "/storage/upload", raw=body,
                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}))
    _api("POST", f"/pipelines/cards/{card_id}/attachment/{up['id']}")
    return up["id"]


# ---------- internal API (the «Хайбі» KeyCRM user) ----------

class Internal:
    """Session of the «Хайбі» user in the KeyCRM web API. Undocumented: may change without notice."""
    _lock = threading.Lock()
    _token = None
    _until = 0.0

    def token(self):
        with self._lock:
            if self._token and time.time() < self._until:
                return self._token
            r = request("POST", config.KEYCRM_INTERNAL + "/auth/login", data={
                "username": config.env("KEYCRM_HAIBI_LOGIN"),
                "password": config.env("KEYCRM_HAIBI_PASSWORD"),
            })
            r = unwrap(r)
            Internal._token = r.get("access_token") or r.get("token")
            if not Internal._token:
                raise RuntimeError("KeyCRM login: no access_token in answer")
            Internal._until = time.time() + 20 * 3600  # token lives 24 h
            return Internal._token

    def call(self, method, path, **kw):
        return request(method, config.KEYCRM_INTERNAL + path, token=self.token(), **kw)

    def find_conversation(self, external_id, tries=20, pause=1.0):
        """KeyCRM conversation created by the widget; its external_id is the widget conversation id."""
        for _ in range(tries):
            for c in unwrap(self.call("GET", "/conversations?per_page=30")) or []:
                if str(c.get("external_id")) == str(external_id):
                    return c
            time.sleep(pause)
        return None

    def messages(self, conv_id):
        return unwrap(self.call("GET", f"/conversations/{conv_id}/messages?per_page=100")) or []

    def wait_incoming(self, conv_id, text, tries=25, pause=0.8):
        for _ in range(tries):
            if any(m.get("type") == "incoming" and (m.get("message_body") or "").strip() == text.strip()
                   for m in self.messages(conv_id)):
                return True
            time.sleep(pause)
        return False

    def reply(self, conv_id, text):
        return self.call("POST", f"/conversations/{conv_id}/messages", data={"message_body": text})

    def link_contact(self, conv_id, contact_id):
        return self.call("PUT", f"/conversations/{conv_id}", data={"contact_id": contact_id})
