"""Tiny stdlib HTTP helper (no extra dependencies inside Hermes)."""
import json
import urllib.error
import urllib.request

UA = "hybro-crm/0.1 (+Hermes plugin)"


class HttpError(Exception):
    def __init__(self, status, body, url):
        super().__init__(f"HTTP {status} {url}: {body[:300]}")
        self.status, self.body, self.url = status, body, url


def request(method, url, *, token=None, data=None, raw=None, headers=None, timeout=20):
    h = {"Accept": "application/json", "User-Agent": UA}
    if token:
        h["Authorization"] = f"Bearer {token}"
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode()
        h["Content-Type"] = "application/json"
    elif raw is not None:
        body = raw
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
            ctype = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", "replace"), url) from None
    if "json" in ctype and text:
        return json.loads(text)
    return text


def unwrap(obj):
    """KeyCRM answers either {data: …} or the object itself."""
    if isinstance(obj, dict) and "data" in obj and (isinstance(obj["data"], list) or len(obj) <= 3):
        return obj["data"]  # lists come with pagination keys next to "data"
    return obj
