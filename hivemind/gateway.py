"""Discord's live connection (the gateway), for the control panel: clicks on buttons and menus only arrive here, reading the
channel doesn't show them. A small WebSocket client (RFC 6455) on the standard library, one thread for reading, heartbeats
and reconnecting. Every click is handed on in a thread of its own."""
import base64
import hashlib
import json
import os
import random
import socket
import ssl
import struct
import threading
import time

HOST = "gateway.discord.gg"
# Trying again with these never helps. (Discord allows 1000 sign-ins a day and resets the bot token past that.)
FATAL = {4004: "Discord doesn't accept the bot token", 4010: "Discord refused the connection (4010)",
         4011: "the bot is in too many servers", 4012: "Hive Mind is too old for Discord now: update it",
         4013: "Discord refused the connection (4013)", 4014: "Discord refused the connection (4014)"}


class Closed(Exception):
    def __init__(self, code, why=""):
        super().__init__(why or f"closed ({code})")
        self.code = code


class Socket:
    """The client side of a WebSocket."""

    def __init__(self, host, path, port=443, tls=True, timeout=10):
        self.s = socket.create_connection((host, port), timeout)
        try:
            if tls:
                self.s = ssl.create_default_context().wrap_socket(self.s, server_hostname=host)
            key = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            self.buf, end = b"", time.monotonic() + timeout
            while b"\r\n\r\n" not in self.buf:
                if len(self.buf) > 65536 or time.monotonic() > end:
                    raise Closed(0, "no WebSocket answer")
                self.buf += self._read()
            head, _, self.buf = self.buf.partition(b"\r\n\r\n")
            want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            if b" 101" not in head.split(b"\r\n")[0] or want not in head:
                raise Closed(0, "no WebSocket: " + head.split(b"\r\n")[0].decode("latin1")[:60])
        except BaseException:
            self.s.close()
            raise
        self.parts = b""

    def _read(self):
        data = self.s.recv(65536)
        if not data:
            raise Closed(1006, "the connection was lost")
        return data

    def _frame(self):
        """(last part, kind, data) of the next whole frame in what was read so far, or None."""
        b = self.buf
        if len(b) < 2:
            return None
        n, at = b[1] & 127, 2
        if n > 125:
            size = 2 if n == 126 else 8
            if len(b) < 2 + size:
                return None
            n, at = int.from_bytes(b[2:2 + size], "big"), 2 + size
        if n > 1 << 24:
            raise Closed(1009, "a message was too big")
        if len(b) < at + n:
            return None
        self.buf = b[at + n:]
        return b[0] & 128, b[0] & 15, b[at:at + n]

    def recv(self, timeout):
        """The next message, or None when there was none for that many seconds (nothing half read gets lost)."""
        end = time.monotonic() + timeout
        while True:
            f = self._frame()
            if f:
                last, kind, data = f
                if kind == 8:
                    raise Closed(struct.unpack("!H", data[:2])[0] if len(data) > 1 else 1005, data[2:].decode("utf-8", "replace"))
                if kind == 9:
                    self.send(data, 10)
                elif kind < 3:
                    self.parts += data
                    if last:
                        out, self.parts = self.parts, b""
                        return out.decode("utf-8")
                continue
            left = end - time.monotonic()
            if left <= 0:
                return None
            self.s.settimeout(left)
            try:
                self.buf += self._read()
            except TimeoutError:
                return None

    def send(self, data, kind=1):
        data = data.encode() if isinstance(data, str) else data
        n, mask = len(data), os.urandom(4)
        size = bytes([128 | n]) if n < 126 else bytes([128 | 126]) + struct.pack("!H", n) if n < 65536 else bytes([128 | 127]) + struct.pack("!Q", n)
        self.s.settimeout(10)
        self.s.sendall(bytes([128 | kind]) + size + mask + bytes(c ^ mask[i & 3] for i, c in enumerate(data)))

    def close(self):
        try:
            self.send(struct.pack("!H", 1000), 8)
        except (OSError, ValueError):
            pass
        self.s.close()


class Gateway:
    """Stays connected as the bot for as long as token() gives one. on_click(interaction) runs in its own thread.
    on_ready() after every sign-in."""

    def __init__(self, token, on_click, on_ready=lambda: None, log=lambda text: None, connect=None):
        self.token, self.on_click, self.on_ready, self.log = token, on_click, on_ready, log
        self.connect = connect or (lambda: Socket(HOST, "/?v=10&encoding=json"))
        self.online, self.why, self.app_id, self.signed = False, "it's still connecting", "", False

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        wait, bad = 5, None
        while True:
            token = self.token()
            if not token or token == bad:
                time.sleep(3)
                continue
            began, self.signed = time.monotonic(), False
            try:
                self._session(token)
            except Closed as e:
                self.why = FATAL.get(e.code) or "the connection was lost, it's connecting again"
                if e.code in FATAL:
                    bad = token
                    self.log(f"The Discord panel's connection stopped: {self.why}")
            except Exception:  # no internet, a certificate...: the same, wait and try again
                self.why = "Discord can't be reached, it's trying again"
            self.online = False
            # (only sign-ins count for Discord's daily limit: without internet it tries every half minute)
            wait = 5 if time.monotonic() - began > 600 else min(300 if self.signed else 30, wait * 2)
            end = time.monotonic() + wait * random.uniform(0.8, 1.2)
            while time.monotonic() < end and self.token() == token:
                time.sleep(1)

    def _session(self, token):
        """One connection, until it ends. It always signs in anew.
        ponytail: no resume, so a click in the few seconds of a reconnect is lost (Discord says it failed; click again)."""
        ws = self.connect()
        try:
            seq = every = beat = None
            answered, began = True, time.monotonic()
            while self.token() == token:
                now = time.monotonic()
                if not every and now - began > 20:
                    raise Closed(0, "Discord said nothing")
                if every and now >= beat:
                    if not answered:
                        raise Closed(0, "no answer to the heartbeat")
                    ws.send(json.dumps({"op": 1, "d": seq}))
                    answered, beat = False, now + every
                raw = ws.recv(max(0.05, min(3, beat - now if every else 3)))
                if raw is None:
                    continue
                m = json.loads(raw)
                op, d = m.get("op"), m.get("d")
                seq = m["s"] if m.get("s") is not None else seq
                if op == 10:
                    every = d["heartbeat_interval"] / 1000
                    beat = time.monotonic() + every * random.random()
                    self.signed = True
                    # intents 0: no messages, no members. Clicks come anyway
                    ws.send(json.dumps({"op": 2, "d": {"token": token, "intents": 0, "properties": {
                        "os": "windows", "browser": "hivemind", "device": "hivemind"}}}))
                elif op == 11:
                    answered = True
                elif op == 1:
                    ws.send(json.dumps({"op": 1, "d": seq}))
                elif op in (7, 9):
                    raise Closed(0, "Discord asked for a new connection")
                elif op == 0 and m.get("t") == "READY":
                    self.app_id = str((d.get("application") or {}).get("id") or "")
                    self.online, self.why = True, ""
                    threading.Thread(target=self.on_ready, daemon=True).start()
                elif op == 0 and m.get("t") == "INTERACTION_CREATE":
                    threading.Thread(target=self.on_click, args=(d,), daemon=True).start()
        finally:
            self.online = False
            ws.close()
