"""Main & alt link (owner, 2026-12-23): the main goes wherever the alt gathers, to put its sprinkler there and pollinate.

Two Hive Minds share one Discord channel through their bots. Each keeps ONE message there and edits it: what it's doing
now, readable, plus the same thing signed for the other one. Nothing is sent straight between the PCs.

The link code (made on the main, pasted on the alt) holds the channel and a secret. Only messages signed with that
secret count, and all they can say is "I'm in this field, with this sprinkler spot": every value is checked against
what this Hive Mind knows itself (read()), so nobody in the channel can make it do anything else.

The other way round (owner, 2026-12-24): with "Follow the main" on, the alt goes where the main gathers while its field
is boosted, and in a Robo Bear Challenge to the field the main needs next. The main then plays its own macro.

This file only talks to Discord. What they do with it: app.Macro.help_trip."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import urllib.error
import uuid
import zlib
from contextlib import contextmanager

from . import discord

POLL = 3         # seconds between looks at the channel
BEAT = 30        # the message is edited at least this often, so the other one knows it's still there
STALE = 120      # nothing new for this long: the other one is gone
AWAY = 600       # the alt hasn't been on a field trip for this long (Robo Bear, a long bug run): the main does its own thing
BOOST_MAX = 960  # a field boost lasts 15 minutes: an end further away than this isn't one
SHOWER_NEWS = 150  # a meteor shower this old isn't worth setting off for (it lasts 180 s)
HOLD_MAX = 600   # longest wait for the other one's server restart
ROLES = {"Main": "Alt", "Alt": "Main"}
MARK = re.compile(r"HM1\.([\w-]+)\.([\w-]+)")
# what the alt tells about its gather slot: enough for the main to stand at the same sprinkler spot
NUMBERS = {"width": (1, 9), "cameraTurns": (-4, 4), "sprinklerDist": (0, 10)}
SWITCHES = ("invertFB", "invertLR", "topDown", "shiftLock", "drift")
CORNERS = ("Center", "Upper Left", "Upper", "Upper Right", "Right", "Lower Right", "Lower", "Lower Left", "Left")


# ---- the link code
def make_code(channel):
    """A new link code for a Discord channel ID: the channel, a secret and a checksum (a typo is noticed)."""
    raw = int(channel).to_bytes(8, "big") + secrets.token_bytes(10)
    s = base64.b32encode(raw + (zlib.crc32(raw) & 0xFFFF).to_bytes(2, "big")).decode()
    return "HM-" + "-".join(s[i:i + 8] for i in range(0, 32, 8))


def read_code(code):
    """(channel ID, secret) of a link code, or None when it isn't one."""
    s = re.sub(r"[^A-Z2-7]", "", re.sub(r"^\s*HM[-\s]+", "", str(code or "").upper()))
    if len(s) != 32:
        return None
    raw = base64.b32decode(s)
    if (zlib.crc32(raw[:18]) & 0xFFFF).to_bytes(2, "big") != raw[18:]:
        return None
    return str(int.from_bytes(raw[:8], "big")), raw[8:18]


# ---- the signed part of a message
def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _sig(secret, body):
    return _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest()[:16])


def sign(secret, state):
    body = _b64(json.dumps(state, separators=(",", ":")).encode())
    return f"HM1.{body}.{_sig(secret, body)}"


def read(secret, text):
    """The state in a message, with only values this Hive Mind knows, or None: not signed with this code."""
    m = MARK.search(text or "")
    if not m or not hmac.compare_digest(_sig(secret, m[1]).encode(), m[2].encode()):
        return None
    try:
        s = json.loads(base64.urlsafe_b64decode(m[1] + "=" * (-len(m[1]) % 4)))
        if s.get("role") not in ROLES:
            return None
        from .game import TO_FIELD
        return {"role": s["role"], "id": str(s.get("id"))[:12], "seq": int(s["seq"]), "on": bool(s.get("on")),
                "phase": str(s.get("phase"))[:10], "field": s.get("field") if s.get("field") in TO_FIELD else None,
                "slot": clean_slot(s.get("slot")), "user": re.sub(r"\W", "", str(s.get("user") or ""))[:20],
                "server": str(s.get("server") or "")[:16], "hold": bool(s.get("hold")),
                "how": "Stand still" if s.get("how") == "Stand still" else "Gather",
                # (since 1.0.20; an older one doesn't send these)
                "follow": s.get("follow") is True, "robo": s.get("robo") is True,
                "boost": _when(s.get("boost")), "meteor": _when(s.get("meteor"))}
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _when(v):
    """A clock time from the other one (Unix seconds), 0 when it isn't one."""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e11 else 0


def clean_slot(slot):
    """The parts of a gather slot the other one may set, each within its limits."""
    from . import patterns
    slot, out = slot if isinstance(slot, dict) else {}, {}
    if slot.get("pattern") in patterns.names():
        out["pattern"] = slot["pattern"]
    if slot.get("size") in ("XS", "S", "M", "L", "XL"):
        out["size"] = slot["size"]
    if slot.get("sprinkler") in CORNERS:
        out["sprinkler"] = slot["sprinkler"]
    for k, (lo, hi) in NUMBERS.items():
        v = slot.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:  # (also drops NaN)
            out[k] = v
    out.update({k: slot[k] for k in SWITCHES if isinstance(slot.get(k), bool)})
    if slot.get("petals") is True:
        out["petals"] = True
    return out


def gain(trips):
    """What the main's help does, from the alt's fill log (app.record_fill): for each field with 3 or more full bags
    both ways, how long the bag took. "" until there's enough."""
    from statistics import median
    by = {}
    for t in trips:
        if t.get("full") and "helped" in t:
            by.setdefault(t["field"], {}).setdefault(t["helped"], []).append(t["min"] * 100 / max(50, t.get("until") or 100))
    out = []
    for field, kinds in by.items():
        kinds = {k: v for k, v in kinds.items() if len(v) >= 3}
        if len(kinds) < 2:
            continue
        name = {"": "alone", "Gather": "with the main gathering", "Stand still": "with the main standing still"}
        out.append(f"{field}: bag full in " + ", ".join(
            f"{median(kinds[k]):.1f} min {name[k]} ({len(kinds[k])} trips)" for k in name if k in kinds))
    return ". ".join(out)


class Link:
    def __init__(self, app, start=True):
        self.app = app
        self.partner, self.seen_at = None, 0.0     # the other one's last state, and when it last changed (our clock)
        self.trip_at = 0.0                         # when the alt was last on its way to a field or in one
        self.error = ""
        self.mine = {"phase": "home", "field": None, "slot": {}}
        self.robo = False                          # in a Robo Bear Challenge
        self.meteor = 0                            # when our last meteor shower began (Unix seconds)
        self._holds = 0
        self._blind = False                        # messages come without their text: the bot's intent is off
        self._wake = threading.Event()
        self._msg = self._sent = self._code = None
        self._sent_at, self._seq, self._strays = 0.0, 0, {}
        self._helped = {}                          # this trip: seconds with the main in the field, by what it did there
        self._t = None
        self._gap = False                          # Discord didn't answer during this trip: its help can't be counted
        if start:
            threading.Thread(target=self._loop, daemon=True).start()

    # ---- settings
    def cfg(self, key, default=None):
        return self.app.macro.cfg(f"link.{key}", default)

    @property
    def role(self):
        r = self.cfg("role", "Off")
        return r if r in ROLES and read_code(self.cfg("code", "")) else None

    # ---- what the macro says and asks (any thread)
    def say(self, phase, field=None, slot=None, boost=None):
        """What we're doing: going (to a field), gather (in it) or home. The field stays known while at home.
        boost: seconds its field boost still lasts, said when leaving for it."""
        if phase == "going":
            self._helped, self._t, self._gap = {}, None, False
        self.mine = {"phase": phase, "field": field or self.mine["field"],
                     "slot": clean_slot(slot) if slot is not None else self.mine["slot"],
                     "boost": int(time.time() + (boost or 0)) if phase == "going" else self.mine.get("boost", 0)}
        self._wake.set()

    def alive(self):
        """The other Hive Mind is there and its macro is running."""
        p = self.partner
        return bool(self.role and p and p["on"] and time.time() - self.seen_at < STALE)

    def follows(self):
        """This is an alt that follows the main (for its boosts, its Robo Bear Challenges, or both)."""
        return self.role == "Alt" and bool(self.cfg("followBoost", False) or self.cfg("followRobo", False))

    def wanted(self):
        """The other one's state when it should be helped, else None (then this one does its own macro). For the main:
        the alt, unless that follows the main itself. Its field is None when the alt has only just started: it'll say
        so soon. For an alt that follows: the main, while its field is boosted or it's in a Robo Bear Challenge."""
        if not self.alive():
            return None
        p = self.partner
        if self.role == "Main":
            return None if p["follow"] or time.time() - self.trip_at > AWAY else p
        if not self.follows() or not p["field"]:
            return None
        from .optimize import zone_bees
        if zone_bees(p["field"]) > int(self.app.macro.cfg("settings.beeCount", 50) or 0):
            return None  # the alt can't get in there
        if p["robo"]:
            return p if self.cfg("followRobo", False) else None
        left = p["boost"] - time.time()
        return p if self.cfg("followBoost", False) and 30 < left < BOOST_MAX else None

    def shower(self):
        """When the main's meteor shower began, for an alt that joins in (link.meteors); 0 when there's none on."""
        if self.role != "Alt" or not self.cfg("meteors", False) or not self.alive():
            return 0
        began = self.partner["meteor"]
        return began if -30 < time.time() - began < SHOWER_NEWS else 0

    @contextmanager
    def holding(self):
        """While this one restarts the server (?lag): the other one is kicked too and must not rejoin before the old
        server is empty and closed (it reconnects by itself within seconds, which kept the old server open)."""
        self._holds += 1
        self._wake.set()
        try:
            yield
        finally:
            self._holds -= 1
            self._wake.set()

    def held(self):
        p = self.partner
        return bool(self.role and p and p["hold"] and time.time() - self.seen_at < STALE)

    def wait_hold(self, ctl):
        """Disconnected: is that the other one restarting the server? Then wait until it's back in the new one."""
        if not self.held():
            return
        ctl.log("Your linked account is restarting the server; waiting for it before rejoining", "info")
        end = time.time() + HOLD_MAX
        while self.held() and time.time() < end:
            ctl.status("Waiting for the new server")
            ctl.sleep(1)

    def trip_help(self, secs):
        """For the alt, after a trip of `secs` in the field: "Gather" or "Stand still" when the main was there for most of
        it (and what it did), "" when it was there for next to none of it, None when it can't be counted for either."""
        if self.role != "Alt" or self._gap or secs < 60:
            return None
        got = self._helped
        there = sum(got.values())
        if there >= 0.7 * secs:
            return max(got, key=got.get)
        return "" if there <= 0.1 * secs else None

    # ---- for the page and ?link
    def status(self):
        """{state: off|wait|ok|warn|err, text} for the page."""
        role, code = self.cfg("role", "Off"), self.cfg("code", "")
        if role not in ROLES:
            return {"state": "off", "text": "Off"}
        if not code:
            return {"state": "warn", "text": "Make a link code first." if role == "Main" else "Paste the main's link code."}
        if not read_code(code):
            return {"state": "err", "text": "That link code isn't right. Copy it again from the main."}
        if not self._token():
            return {"state": "err", "text": "Needs a bot token (Connection, above)."}
        if self.error:
            return {"state": "err", "text": self.error}
        p, other = self.partner, ROLES[role].lower()
        if self._blind and not p:
            return {"state": "err", "text": "The bot can't read the messages: turn on Message Content Intent for it "
                                            "(discord.com/developers, Bot)."}
        if not p or time.time() - self.seen_at > STALE:
            return {"state": "wait", "text": f"Waiting for the {other}. Is its Hive Mind open, with the same code?"}
        who = f"{other} {p['user']}".strip()
        mine = self._server()
        if p["server"] and mine and p["server"] != mine:
            return {"state": "warn", "text": f"Connected to the {who}, but the two private server links are different: "
                                            "they'd play in different servers."}
        if not p["on"]:
            return {"state": "ok", "text": f"Connected to the {who}. Its macro is stopped."}
        where = {"going": "on its way to", "gather": "in"}.get(p["phase"])
        doing = f"It's {where} {p['field']}." if where and p["field"] else "It's at the hive or busy."
        if p["robo"]:
            doing = "It's playing the Robo Bear Challenge" + (f"; next field: {p['field']}." if p["field"] else ".")
        elif p["follow"]:
            doing += " It follows this one."
        return {"state": "ok", "text": f"Connected to the {who}. {doing}"}

    # ---- Discord
    def _token(self):
        return str(self.app.macro.cfg("discord.botToken", "") or "").strip()

    def _server(self):
        """A fingerprint of the private server link, to notice two different ones. Never the link itself."""
        from .reconnect import server_code
        code, c = read_code(self.cfg("code", "")), server_code(self.app.macro.cfg("settings.privateServer", ""))[1]
        return hmac.new(code[1], c.encode(), hashlib.sha256).hexdigest()[:12] if code and c else ""

    def _id(self):
        """This install's own name in the channel, kept over restarts so it goes on editing the same message."""
        s = self.app.state
        if not s.get("linkId"):
            s["linkId"] = uuid.uuid4().hex[:12]
            from . import app
            app.write_json(app.SETTINGS / "state.json", s)
        return s["linkId"]

    def _state(self):
        mac = self.app.macro
        on = bool(mac.thread and mac.thread.is_alive()) or getattr(mac, "_unfinished", False) or self.robo  # (?players: a short stop; Robo Bear: its Play button)
        mine = dict(self.mine, phase="home") if mac.state == "paused" else self.mine  # not in a field all night long
        return {"role": self.role, "id": self._id(), "on": on, "user": mac.cfg("settings.robloxUsername", ""),
                "server": self._server(), "hold": self._holds > 0, "how": self.cfg("mainDoes", "Gather"),
                "follow": self.follows(), "robo": self.robo, "meteor": self.meteor, **mine}

    def _say_text(self, s):
        if s["robo"] and s["on"] and s["field"]:
            return f"**{s['role']}** {s['user']}: in the Robo Bear Challenge, next field {s['field']}"
        what = {"going": f"going to {s['field']}", "gather": f"in {s['field']}"}.get(s["phase"], "at the hive or busy")
        return f"**{s['role']}** {s['user']}: " + ("restarting the server" if s["hold"] else what if s["on"] else "macro stopped")

    def _request(self, path, payload=None, method="GET"):
        return discord._request(f"{discord.API}/channels/{path}", payload,
                                headers={"Authorization": f"Bot {self._token()}"}, method=method)

    def _loop(self):
        while True:
            wait = 0
            try:
                self.step()
            except urllib.error.HTTPError as e:
                self.error = {401: "Discord doesn't accept the bot token.",
                              403: "The bot can't use the link channel. It needs View Channel, Send Messages and Read "
                                   "Message History there.",
                              404: "The bot can't find the link channel. Is it in that server?"}.get(e.code, self.error)
                wait = 15
                if e.code == 429:
                    try:
                        wait = min(60.0, float(json.loads(e.read()).get("retry_after", 5)) + 0.5)
                    except Exception:
                        pass
            except Exception as e:  # no internet...: the other one goes stale by itself
                self.error = f"Can't reach Discord ({type(e).__name__})."
                wait = 10
            if wait:
                self._gap = True
                time.sleep(wait)
            elif self._wake.wait(POLL):
                self._wake.clear()
                time.sleep(0.5)  # several changes in a row go out as one edit

    def step(self):
        """One look at the channel, and an edit of our own message when there's something new to say."""
        code = self.cfg("code", "")
        if not (self.role and self._token()):
            self.partner, self.error, self._code = None, "", None
            return
        channel, secret = read_code(code)
        if self._code != (code, self.role):  # another code or role: start over
            self._code = code, self.role
            self.partner, self._msg, self._sent, self._strays, self.seen_at = None, None, None, {}, 0.0
        msgs = self._request(f"{channel}/messages?limit=50")
        self._take(msgs, secret)
        now, state = time.time(), self._state()
        if self._msg and self._msg not in {m.get("id") for m in msgs}:
            old, self._msg = self._msg, None  # deleted, or too far up for the other one to see: a new one
            try:
                self._request(f"{channel}/messages/{old}", method="DELETE")
            except urllib.error.HTTPError:
                pass
        beat = BEAT if self.partner and now - self.seen_at < STALE else 10  # sooner until they've found each other
        if self._msg and state == self._sent and now - self._sent_at < beat:
            self.error = ""
            return
        # always counting up, also after a restart: an old message copied into the channel again doesn't count
        self._seq = max(self._seq + 1, int(now * 1000))
        body = {"content": f"{self._say_text(state)}\n||{sign(secret, dict(state, seq=self._seq))}||",
                "allowed_mentions": {"parse": []}}
        if self._msg:
            try:
                self._request(f"{channel}/messages/{self._msg}", body, "PATCH")
            except urllib.error.HTTPError as e:
                if e.code not in (403, 404):
                    raise
                self._msg = None  # another bot's message (the token was changed), or gone
        if not self._msg:
            self._msg = self._request(f"{channel}/messages", body, "POST").get("id")
        self._sent, self._sent_at, self.error = state, now, ""

    def _take(self, msgs, secret):
        """Read everyone's messages: ours (to go on editing it) and the other one's."""
        me, other, found = self._id(), ROLES[self.role], []
        for m in msgs:
            s = read(secret, m.get("content"))
            if not s:
                continue
            if s["role"] == self.role and s["id"] == me:
                self._seq = max(self._seq, s["seq"])
                self._msg = self._msg or m.get("id")
            elif s["role"] == other:
                found.append(s)
        self._blind = any(not (m.get("content") or m.get("embeds") or m.get("attachments") or m.get("type"))
                          for m in msgs)
        now, p = time.time(), self.partner
        self._count_help(now)
        for s in sorted(found, key=lambda s: -s["seq"]):  # the newest first: an old copy above it isn't "before" it
            last = self._strays.get(s["id"])
            self._strays[s["id"]] = max(s["seq"], last or 0)
            if last is None or s["seq"] <= last:
                continue  # seen for the first time (it can be from last week), or nothing new
            if p and p["id"] != s["id"] and p["on"] and now - self.seen_at < STALE:
                continue  # ponytail: one alt at a time, the first one stays while it's there; more alts need a pick list
            if s["phase"] in ("going", "gather") or not (p and p["on"]) and s["on"]:  # a trip, or it just started
                self.trip_at = now
            if now - self.seen_at >= STALE:
                self._sent = None  # just found each other: answer now, so it finds us as fast
            self.partner, self.seen_at = s, now
            p = s

    def _count_help(self, now):
        """While we gather: how long the main has been in the same field."""
        last, self._t = self._t, now
        p = self.partner
        if (last and self.mine["phase"] == "gather" and self.alive() and p["phase"] == "gather"
                and p["field"] == self.mine["field"]):
            self._helped[p["how"]] = self._helped.get(p["how"], 0) + min(now - last, 20)
