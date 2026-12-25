"""Main & alt link (owner, 2026-12-23): the main goes wherever the alt gathers, to put its sprinkler there and pollinate.

Two Hive Minds share one Discord channel through their bots. Each keeps ONE message there and edits it: what it's doing
now, readable, plus the same thing signed for the other one. Nothing is sent straight between the PCs.

The link code (made on the main, pasted on the alt) holds the channel and a secret. Only messages signed with that
secret count, and all they can say is "I'm in this field, with this sprinkler spot", plus "start" or "stop" (?linkstart
and ?linkstop): every value is checked against what this Hive Mind knows itself (read()), so nobody in the channel can
make it do anything else.

The other way round (owner, 2026-12-24): with a follow switch on, the alt goes where the main gathers while its field
is boosted (or, with followField, wherever the main gathers), and in a Robo Bear Challenge to the field the main needs
next. The main then plays its own macro.

More than two accounts (owner, 2026-12-24): the alt with "Leading account" on is the one everybody goes to, the main and
the other alts. One leader instead of taking turns: a quest only counts what that account collects itself, so whoever
helps isn't getting its own quest done, and every change of field costs all of them a walk and a sprinkler. There's
only ever one: turning it on for an alt turns it off on the others (_one_lead).

This file only talks to Discord. What they do with it: app.Macro.help_trip."""
import base64
import hashlib
import hmac
import json
import os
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
AWAY = 600       # the helped one hasn't been on a field trip for this long (Robo Bear, a long bug run): the helper does its own thing
BOOST_MAX = 960  # a field boost lasts 15 minutes: an end further away than this isn't one
SHOWER_NEWS = 150  # a meteor shower this old isn't worth setting off for (it lasts 180 s)
ORDER = 90       # ?linkstart / ?linkstop goes along with our state for this long; later it's too old to act on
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
                "follow": s.get("follow") is True, "lead": _when(s.get("lead")) if s["role"] == "Alt" else 0,
                "robo": s.get("robo") is True,
                "boost": _when(s.get("boost")), "meteor": _when(s.get("meteor")), "order": _order(s.get("order")),
                "panel": str(s.get("panel") or "")[:48],  # its bot and command channel: one ?panel for both accounts
                "always": s.get("always") is True,  # follows the main to every field, not only for its boosts
                "orders": "order" in s}  # (1.0.20 doesn't know ?linkstart and ?linkstop)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _when(v):
    """A clock time from the other one (Unix seconds), 0 when it isn't one."""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e11 else 0


def _order(v):
    """(the command's Discord message ID, "start" or "stop"), or None. Message IDs only go up, on everyone's PC alike."""
    ok = isinstance(v, list) and len(v) == 2 and type(v[0]) is int and 0 < v[0] < 2 ** 63 and v[1] in ("start", "stop")
    return tuple(v) if ok else None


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
        self.others = {}                           # everyone else in the link: ID -> (state, seen_at, trip_at)
        self.partner, self.seen_at = None, 0.0     # the one we go by (_pick): its last state, and when it last changed (our clock)
        self.trip_at = 0.0                         # when the other one was last on its way to a field or in one
        self.error = ""
        self.mine = {"phase": "home", "field": None, "slot": {}}
        self.robo = False                          # in a Robo Bear Challenge
        self.meteor = 0                            # when our last meteor shower began (Unix seconds)
        self._now = 0.0
        self._top = 0                              # the latest "Leading account" switch-on in any message
        self._order = None                         # our last ?linkstart / ?linkstop: ((message ID, what), when)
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
        r = self.cfg("role", "Main")
        return r if self.cfg("on", False) and r in ROLES and read_code(self.cfg("code", "")) else None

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
        return bool(self._alive())

    def _alive(self):
        """The one we go by, or None. (Read once: the link's own thread can drop it any moment.)"""
        p = self.partner
        return p if self.role and p and p["on"] and time.time() - self.seen_at < STALE else None

    def leads(self):
        """This is the alt the other accounts go to."""
        return self.role == "Alt" and bool(self.cfg("lead", False))

    def _one_lead(self):
        """Only one leading account: the one switched on last. That moment goes out with our state (kept over restarts,
        and always later than the leaders we know, whatever the PCs' clocks say); a later one turns ours off."""
        on, at = bool(self.cfg("lead", False)), self._lead_at()
        if on != bool(at):
            at = self._lead_at(max(int(time.time()), self._top + 1) if on else 0)
        new = max(((o["lead"], o["id"], o["user"]) for o in self.here("Alt") if o["lead"]), default=None)
        if on and self.role == "Alt" and new and new[:2] > (at, self._id()):
            self.app.macro.set_setting("link.lead", False)
            self._lead_at(0)
            text = f"{new[2] or 'Another alt'} is the leading account now, so it's turned off here"
            self.app.macro.log(text, "info")
            self.app.js("toast", text, "info")

    def _lead_at(self, new=None):
        """When this profile was made the leader, 0 when it isn't; new: set it. Per profile: the other account's switch
        being off said this one was just turned on, when you came back to it."""
        s = self.app.state
        at, name = s.setdefault("leadAt", {}), s.get("profile", "Default")
        if new is not None:
            at[name] = new
            self._save_state()
        return at.get(name, 0)

    def _save_state(self):
        from . import app
        try:
            app.write_json(app.SETTINGS / "state.json", self.app.state)
        except OSError:
            pass  # it's in memory; an order that isn't carried out is worse than one that isn't remembered

    def order(self, do, mid):
        """?linkstart / ?linkstop came in here (Discord message `mid`): pass it on. Returns who's there to hear it, or
        None when this one or a newer one was carried out already (it came over the link first)."""
        if not self._done(mid):
            return None
        self._order = (mid, do), time.time()
        self._wake.set()
        return [(s["user"] or s["role"].lower()) + ("" if s["orders"] else " (needs a Hive Mind update for this)")
                for s in self.here()]

    def _done(self, mid):
        """Each order counts once, also after a restart and when several of us read the same command channel."""
        s = self.app.state
        if mid > s.get("linkDone", 0):
            s["linkDone"] = mid
            self._save_state()
            return True
        return False

    def _obey(self):
        """Another account got ?linkstart or ?linkstop: do it here too (only the newest one)."""
        new = max(((s["order"], s["user"]) for s in self.here() if s["order"]), default=None)
        if not new or not self._done(new[0][0]):
            return
        mac, (_, do), who = self.app.macro, *new
        why = f"?link{do}" + (f" on {who}" if who else "")
        if do == "stop":
            mac.log(f"Stopping: {why}", "warn")
            mac.stop(why=why)
        elif mac.state not in ("running", "paused") or mac.stop_ev.is_set():  # (still stopping: start() waits for that)
            mac.log(f"Starting: {why}", "info")
            mac.start()
        elif mac.state == "paused":
            mac.log(f"Going on: {why}", "info")
            mac.pause()

    def follows(self):
        """This is an alt that follows the leading alt, or the main (to every field, for its boosts, or in its Robo Bear
        Challenges)."""
        p = self.partner
        return self.role == "Alt" and (bool(p and p["lead"]) or any(
            self.cfg(k, False) for k in ("followField", "followBoost", "followRobo")))

    def here(self, role=None):
        """The states of the other accounts whose Hive Mind is there, the last heard first."""
        now = time.time()
        return [o[0] for o in sorted(list(self.others.values()), key=lambda o: -o[1])
                if now - o[1] < STALE and role in (None, o[0]["role"])]

    def main(self):
        """The main's state while its macro runs, for an alt (its partner can be the leading alt), else None."""
        return next((s for s in self.here("Main") if s["on"]), None)

    def _pick(self):
        """Who we go by: the leading alt while its macro runs and it goes to fields. Else, as with two accounts: an alt
        goes by the main, and the main by one alt that can use its help, the same one for as long as it can."""
        now, old, there = time.time(), self.partner and self.partner["id"], self.others
        running = {i for i, o in there.items() if o[0]["on"] and now - o[1] < STALE}
        busy = {i for i in running if now - there[i][2] <= AWAY}  # on field trips
        lead = max(((there[i][0]["lead"], i) for i in busy if there[i][0]["lead"]), default=(0, None))[1] \
            if not self.leads() else None
        pool = [i for i, o in there.items() if o[0]["role"] == ROLES.get(self.role)]
        i = lead or max(pool, key=lambda i: (i in busy and not self._comes(there[i][0]) and self._fits(there[i][0]), i in running, i == old, there[i][1]),
                        default=None)
        self.partner, self.seen_at, self.trip_at = self.others[i] if i else (None, 0.0, 0.0)

    def _comes(self, alt):
        """For the main: this alt comes to us, so we don't go to it. With no gather slot on here there's nothing to come
        to: then an alt that only comes for a boost or Robo Bear gets help like any other (both waited for ever)."""
        return alt["follow"] and (alt["always"] or self.slots())

    def _fits(self, s):
        """This account has the bees for the field that one is in."""
        from .optimize import zone_bees
        return not s["field"] or zone_bees(s["field"]) <= int(self.app.macro.cfg("settings.beeCount", 50) or 0)

    def slots(self):
        """It gathers for itself, with boosts. Auto Progress doesn't use the slots: nothing to come to then either."""
        return not self.app.macro.cfg("progress.on", False) and any(self.app.macro.cfg(f"gather.slot{n}.enabled", False) for n in (1, 2, 3))

    def wanted(self):
        """The other one's state when it should be helped, else None (then this one does its own macro). For the main:
        the alt, unless that follows the main itself. Its field is None when the alt has only just started: it'll say
        so soon. For an alt that follows: the main, while its field is boosted or it's in a Robo Bear Challenge; with
        followField in any field, also while the main converts between two trips. The leading alt the same way."""
        p = self._alive()
        if not p:
            return None
        if not self._fits(p):
            return None  # this account can't get in there
        mine = self._server()
        if p["server"] and mine and p["server"] != mine:
            return None  # two private servers: nobody to meet there (the status says so)
        if self.role == "Main":
            return None if self._comes(p) or time.time() - self.trip_at > AWAY else p
        if not self.follows() or not p["field"]:
            return None
        if p["robo"]:
            return p if self.cfg("followRobo", False) else None
        if (p["lead"] or self.cfg("followField", False)) and time.time() - self.trip_at <= AWAY:
            return p
        left = p["boost"] + p["off"] - time.time()
        return p if self.cfg("followBoost", False) and 30 < left < BOOST_MAX else None

    def shower(self):
        """When the main's meteor shower began, for an alt that joins in (link.meteors); 0 when there's none on."""
        main = self.main() if self.role == "Alt" and self.cfg("meteors", False) else None
        if not main:
            return 0
        began = main["meteor"]
        return began if -30 < time.time() - began - main["off"] < SHOWER_NEWS else 0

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
        return bool(self.role and any(s["hold"] for s in self.here()))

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
        role, code = self.cfg("role", "Main"), self.cfg("code", "")
        if not self.cfg("on", False) or role not in ROLES:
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
        alts, led = [s for s in self.here("Alt") if s["on"]], ""
        if self.leads():
            led = f"Leading: {len(alts)} other alt{'s follow' if len(alts) != 1 else ' follows'} this one. " if alts else ""
        if self._blind and not p:
            return {"state": "err", "text": "The bot can't read the messages: turn on Message Content Intent for it "
                                            "(discord.com/developers, Bot)."}
        if not p or time.time() - self.seen_at > STALE:
            if led:
                return {"state": "ok", "text": led + "The main isn't there."}
            twin = self.here("Main") if role == "Main" else None
            if twin:
                return {"state": "warn", "text": f"{twin[0]['user'] or 'The other account'} is set to Main too. Pick Alt on "
                                                "one of them."}
            return {"state": "wait", "text": f"Waiting for the {other}. Is its Hive Mind open, with the same code?"}
        who = f"{'leading alt' if p['lead'] else other} {p['user']}".strip()
        mine = self._server()
        if p["server"] and mine and p["server"] != mine:
            return {"state": "warn", "text": f"Connected to the {who}, but the two private server links are different: "
                                            "they'd play in different servers."}
        if not p["on"]:
            return {"state": "ok", "text": f"{led}Connected to the {who}. Its macro is stopped, or it's on Auto Progress without the link."}
        where = {"going": "on its way to", "gather": "in"}.get(p["phase"])
        doing = f"It's {where} {p['field']}." if where and p["field"] else "It's at the hive or busy."
        if p["robo"]:
            doing = "It's playing the Robo Bear Challenge" + (f"; next field: {p['field']}." if p["field"] else ".")
        elif role == "Main" and p["follow"] and p["always"] and not self.slots() and not self.app.macro.cfg("progress.on", False):
            return {"state": "warn", "text": f"The {who} gathers in this account's field, but no gather slot is on here. "
                                             "Turn one on."}
        elif role == "Main" and self._comes(p):
            doing += " It follows this one."
        return {"state": "ok", "text": f"{led}Connected to the {who}. {doing}"}

    # ---- Discord
    def _token(self):
        return str(self.app.macro.cfg("discord.botToken", "") or "").strip()

    def _server(self):
        """A fingerprint of the private server link, to notice two different ones. Never the link itself."""
        from .reconnect import server_code
        code, c = read_code(self.cfg("code", "")), server_code(self.app.macro.cfg("settings.privateServer", ""))[1]
        return hmac.new(code[1], c.encode(), hashlib.sha256).hexdigest()[:12] if code and c else ""

    def _id(self):
        """This install's own name in the channel, kept over restarts so it goes on editing the same message. A copy of
        the folder (on another PC, or beside it) gets its own: with one name, two alts edited one message in turns."""
        from . import app
        s, here = self.app.state, hashlib.sha256(f"{os.environ.get('COMPUTERNAME')}|{app.BASE}".encode()).hexdigest()[:12]
        if not s.get("linkId") or s.get("linkPC") != here:
            s["linkId"], s["linkPC"] = uuid.uuid4().hex[:12], here
            self._save_state()
        return s["linkId"]

    def _state(self):
        mac = self.app.macro
        # (Auto Progress without the link: it gathers for itself, so the other account shouldn't wait for it or come over)
        on = mac._linked() and (bool(mac.thread and mac.thread.is_alive()) or getattr(mac, "_unfinished", False)) or self.robo  # (?players: a short stop; Robo Bear: its Play button)
        mine = dict(self.mine, phase="home") if mac.state == "paused" else self.mine  # not in a field all night long
        return {"role": self.role, "id": self._id(), "on": on, "user": mac.cfg("settings.robloxUsername", ""),
                "server": self._server(), "hold": self._holds > 0, "how": self.cfg("mainDoes", "Gather"),
                "follow": self.follows(),
                "always": bool(self.cfg("followField", False)), "lead": self._lead_at() if self.leads() else 0, "robo": self.robo,
                "meteor": self.meteor, "panel": p.where() if (p := getattr(getattr(self.app, "bot", None), "panel", None)) else "",
                "order": self._order[0] if self._order and time.time() - self._order[1] < ORDER else None, **mine}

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
        if self._code and self._code != (code, self.role):
            self._bye()
        if not (self.role and self._token()):
            self.partner, self.others, self.error, self._code = None, {}, "", None
            return
        channel, secret = read_code(code)
        if time.time() < self._now - 60:  # Windows set the clock back: everything we heard looks like it's still to come
            self._code = None
        self._now = time.time()
        if self._code != (code, self.role):  # another code or role: start over
            self._code = code, self.role
            self.partner, self.others, self._msg, self._sent, self._strays, self.seen_at = None, {}, None, None, {}, 0.0
        msgs = self._request(f"{channel}/messages?limit=50")
        self._take(msgs, secret)
        self._obey()
        if self._code != (self.cfg("code", ""), self.role):
            return  # changed while Discord answered: the next look starts over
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

    def _bye(self):
        """The link was turned off here, or gets another code or role: say so, or they'd come to our field for two more
        minutes."""
        old, code = self._sent, read_code(self._code[0])
        if old and self._msg and code:
            self._seq = max(self._seq + 1, int(time.time() * 1000))
            state = dict(old, on=False, hold=False, order=None, lead=0, panel="", seq=self._seq)
            try:
                self._request(f"{code[0]}/messages/{self._msg}", {"allowed_mentions": {"parse": []}, "content":
                              f"{self._say_text(state)}\n||{sign(code[1], state)}||"}, "PATCH")
            except Exception:
                pass  # they notice by themselves
        self._sent = None

    def _take(self, msgs, secret):
        """Read everyone's messages: ours (to go on editing it) and the others'."""
        me, role, found = self._id(), self.role, []
        for m in msgs:
            s = read(secret, m.get("content"))
            if not s:
                continue
            self._top = max(self._top, s["lead"])
            if s["role"] == role and s["id"] == me:
                self._seq = max(self._seq, s["seq"])
                self._msg = self._msg or m.get("id")
            elif s["id"] != me:
                found.append(s)
        self._blind = any(not (m.get("content") or m.get("embeds") or m.get("attachments") or m.get("type"))
                          for m in msgs)
        now = time.time()
        self._count_help(now)
        for s in sorted(found, key=lambda s: -s["seq"]):  # the newest first: an old copy above it isn't "before" it
            last = self._strays.get(s["id"])
            self._strays[s["id"]] = max(s["seq"], last or 0)
            if last is None or s["seq"] <= last:
                continue  # seen for the first time (it can be from last week), or nothing new
            old, seen, trip = self.others.get(s["id"], (None, 0.0, 0.0))
            if s["phase"] in ("going", "gather") or not (old and old["on"]) and s["on"]:  # a trip, or it just started
                trip = now
            if now - seen >= STALE:
                self._sent = None  # just found each other: answer now, so it finds us as fast
            off = now - s["seq"] / 1000  # their clock against ours (seq is their time); a few seconds is just the way here
            s["off"] = off if abs(off) > 10 else 0
            self.others[s["id"]] = (s, now, trip)
        self._one_lead()
        self._pick()

    def _count_help(self, now):
        """While we gather: how long the main has been in the same field."""
        last, self._t = self._t, now
        if not last or self.role != "Alt" or self.mine["phase"] != "gather":
            return
        near = [s for s in self.here() if s["on"] and s["phase"] == "gather" and s["field"] == self.mine["field"]]
        if any(s["role"] == "Alt" for s in near):
            self._gap = True  # another alt helps too: that's not what the main's help alone does
        p = next((s for s in near if s["role"] == "Main"), None)
        if p:
            self._helped[p["how"]] = self._helped.get(p["how"], 0) + min(now - last, 20)
