"""Write the client's lines into KeyCRM the way its online-chat widget does.

The widget backend (chat.key.live) takes visitor messages over socket.io v4. Its nodes are
not sticky, so long-polling breaks ("Session ID unknown"); we use the websocket transport,
with a minimal RFC 6455 client on the stdlib (no extra packages inside Hermes).
"""
import base64
import json
import os
import secrets
import socket
import ssl
import struct
import time
import urllib.parse
from datetime import datetime, timezone

from . import config
from .http import request


class _WS:
    def __init__(self, url, timeout=15):
        u = urllib.parse.urlparse(url)
        raw = socket.create_connection((u.hostname, u.port or 443), timeout=timeout)
        self.s = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + ("?" + u.query if u.query else "")
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                        f"Sec-WebSocket-Version: 13\r\nOrigin: https://hybro.ua\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake: connection closed")
            head += chunk
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            raise ConnectionError(f"websocket handshake: {status[:80]!r}")
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text, opcode=0x1):
        data = text.encode() if isinstance(text, str) else text
        n = len(data)
        hdr = bytes([0x80 | opcode])
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        while True:
            b1, b2 = self._read(2)
            op, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            data = self._read(n)
            if op == 0x8:
                raise ConnectionError("websocket closed by server")
            if op == 0x9:          # ping → pong
                self.send(data, 0xA)
                continue
            if op in (0x1, 0x0):
                return data.decode("utf-8", "replace")

    def close(self):
        try:
            self.send(b"", 0x8)
            self.s.close()
        except Exception:
            pass


class WidgetChat:
    def __init__(self, widget_token):
        w = request("GET", f"{config.WIDGET_HOST}/api/widget/{widget_token}")
        w = w.get("data", w)
        self.widget_id = w["id"]
        self.customer_id = self.conversation_id = None
        self.ws = None

    def start(self, name):
        """A new visitor and conversation; returns the widget conversation id
        (KeyCRM shows it as conversation.external_id)."""
        c = request("POST", f"{config.WIDGET_HOST}/api/customers",
                    data={"widget_id": self.widget_id, "metadata": {"name": name}})
        self.customer_id = c.get("data", c)["id"]
        v = request("POST", f"{config.WIDGET_HOST}/api/conversations",
                    data={"customer_id": self.customer_id, "widget_id": self.widget_id})
        self.conversation_id = v.get("data", v)["id"]
        self._connect()
        self._emit("join-conversation", {"conversation_id": self.conversation_id,
                                         "customer_id": self.customer_id})
        self._expect("joined-room")
        return self.conversation_id

    def resume(self, customer_id, conversation_id):
        """Reconnect to a conversation made earlier by start()."""
        self.customer_id, self.conversation_id = customer_id, conversation_id
        self._connect()
        self._emit("join-conversation", {"conversation_id": conversation_id,
                                         "customer_id": customer_id})
        self._expect("joined-room")
        return conversation_id

    def _connect(self):
        q = urllib.parse.urlencode({"EIO": "4", "transport": "websocket",
                                    "customer_id": self.customer_id})
        self.ws = _WS(f"wss://{urllib.parse.urlparse(config.WIDGET_HOST).hostname}/socket/?{q}")
        if not self.ws.recv().startswith("0"):           # engine.io open
            raise ConnectionError("widget socket: no open packet")
        self.ws.send("40" + json.dumps({"widget_id": self.widget_id}))
        self._expect(None)                                  # namespace connect ack '40…'

    def _next(self):
        while True:
            pkt = self.ws.recv()
            if pkt == "2":                                  # engine.io ping
                self.ws.send("3")
                continue
            if pkt.startswith("44"):
                raise ConnectionError(f"widget socket refused: {pkt[:200]}")
            return pkt

    def _expect(self, event, timeout=10):
        """Wait for '40' (event None) or '42["event", …]'."""
        end = time.time() + timeout
        self.ws.s.settimeout(timeout)
        while time.time() < end:
            pkt = self._next()
            if event is None and pkt.startswith("40"):
                return pkt
            if event and pkt.startswith("42") and json.loads(pkt[2:])[0] == event:
                return json.loads(pkt[2:])
        raise TimeoutError(f"widget socket: no {event or 'connect ack'}")

    def _emit(self, event, payload):
        self.ws.send("42" + json.dumps([event, payload], ensure_ascii=False))

    def send(self, text):
        self._emit("message", {
            "body": text, "watermark": secrets.token_hex(5), "metadata": {},
            "sent_at": datetime.now(timezone.utc).isoformat(), "widget_id": self.widget_id,
            "customer_id": self.customer_id, "conversation_id": self.conversation_id,
        })
        try:
            self._expect("delivery", timeout=8)
        except TimeoutError:
            pass  # KeyCRM still gets it; delivery ack is best-effort

    def close(self):
        if self.ws:
            self.ws.close()
