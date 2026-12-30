"""The Discord control panel (?panel): one message with buttons and menus that shows what's going on, plays the remote control
and changes any setting (owner, 2026-12-24). Its menus come from the page itself (window.settingsCatalog), so a new setting
shows up here by itself. Changes wait until they're saved; "Save & apply" also restarts the macro with them, which begins with
a reset. The rules it goes by: research/notes/panel/spec.md."""
import json
import math
import re
import threading
import time
import traceback
import urllib.error
import zlib
from collections import Counter

from . import discord, gateway

NEW_STYLE, ONLY_YOU = 1 << 15, 64  # message flags: made of components / only the one who clicked sees it
IDLE = 180  # seconds without a tap until the panel closes by itself (owner, 2026-12-25)
GREY, BLUE, GREEN, RED = 2, 1, 3, 4
# Never shown or changed from Discord: secrets, and what the panel itself hangs on
PC_ONLY = ("discord.botToken", "discord.webhookUrl", "discord.userId", "discord.channelId", "discord.channels.", "link.code",
           "link.channel", "settings.privateServer")
# Nothing the macro does in the game changes with these: no restart for them
LOOKS = ("settings.theme", "settings.decor", "settings.reduceMotion", "settings.window.", "settings.mini.", "settings.startup.", "discord.notify.",
         "hotkeys.", "beequips.", "vision.", "progress.tellMe")
FKEYS = [f"F{i}" for i in range(1, 13)]
MORE = [("report", "📊 Report", "The last 60 minutes, right now"), ("timers", "⏱ Timers", "What's ready when"),
        ("hive", "🐝 Last hive picture", "The newest one that was made"), ("newhive", "🖼 Make a hive picture", "Reads your hive in the game"),
        ("snapshot", "🎒 Player Snapshot", "Reads your items, bees and quests in the game"),
        ("autofill", "✨ Auto-fill settings", "From your last Player Snapshot. You see what changes first"),
        ("players", "👥 Players", "Who's in the server, with their hives. The macro waits a minute"),
        ("kick", "👢 Kick a player", "Lists who's here: answer with the number"), ("ban", "🚫 Ban a player", "Lists who's here: answer with the number"), ("claim", "🏠 Claim a hive slot", "Reset, then walk to the slot you pick"),
        ("rejoin", "🔁 Rejoin", "Leave and join again; the macro carries on after"), ("lag", "🌐 New server", "Kicks everyone else, then a fresh server"),
        ("rbc", "🤖 Play Robo Bear now", "The Robo Bear Challenge"), ("restart", "♻️ Restart Hive Mind", "Closes it and opens it again")]
SURE = {"rejoin": ("Leave the server and join again?", "The macro carries on after, if it was running."),
        "lag": ("Kick everyone else and get a fresh server?", "Everyone else in your private server is kicked first. The macro carries on after, if it was running."),
        "rbc": ("Play the Robo Bear Challenge now?", ""), "newhive": ("Make a hive picture now?", ""), "snapshot": ("Take a Player Snapshot now?", ""),
        "restart": ("Close Hive Mind and open it again?", "The macro is stopped and stays stopped. This panel comes back by itself.")}
TAKES = ("newhive", "snapshot", "rbc")  # these drive the game themselves: a running macro stops for them and carries on after
# What's on each page of the settings
ABOUT = {"Gather": "Fields, patterns, when to go home", "Collect": "Dispensers, passes, Beesmas", "Combat": "Bugs, bosses, Vicious Bee",
         "Boosts": "Hotbar items, field boosters, Wind Shrine", "Planters": "Which ones, where, when to harvest", "Quests": "Whose quests to do",
         "Auto Progress": "Plays the game forward by itself", "Robo Bear": "The Robo Bear Challenge", "Discord": "Messages, main & alt link",
         "Preferences": "Hive, movement, reconnect, keys, theme", "What Next": "Your account and backpack, for its advice",
         "Beequips": "How that page looks on the PC", "Vision Lab": "Text reading and training pictures"}
LAST = ("What Next", "Beequips", "Vision Lab")  # nothing you'd change on the way: at the end of the list
# Better names for what's only clear beside the rest of its page. {}: what the brackets caught; {l} the page's name, {s} its card
SAY = [(re.compile(k), v) for k, v in (
    (r"gather\.slot(\d)\.enabled", "Use slot {}"), (r"gather\.slot\d\.size", "Pattern size"), (r"gather\.slot\d\.width", "Pattern width"),
    (r"gather\.slot\d\.untilBag", "Go home when the bag is at (%)"), (r"gather\.slot\d\.maxMinutes", "Go home after (minutes)"),
    (r"gather\.slot\d\.returnMethod", "Way back to the hive"), (r"gather\.slot\d\.sprinkler", "Where the sprinkler goes"),
    (r"gather\.slot\d\.sprinklerDist", "How far to that side (0-10)"), (r"kill\.vicious\.fields\..*", "Look in {l}"),
    (r"kill\.babyLove\.kingBeetle", "King Beetle: Baby Love"), (r"kill\.babyLove\.tunnelBear", "Tunnel Bear: Baby Love"),
    (r"boost\.slot(\d)\.use", "Slot {}, when to use it"), (r"boost\.slot(\d)\.cooldown", "Slot {}, wait between uses (seconds)"),
    (r"boost\.windShrineItem", "What to donate"), (r"boost\.windShrineAmount", "How many to donate"), (r"boost\.windShrineHours", "Donate every (hours)"),
    (r"planters\.p(\d)\.enabled", "Use slot {}"), (r"planters\.(?:p\d\.harvest|harvestRule)", "When to harvest"), (r"planters\.harvestHours", "Harvest every (hours)"),
    (r"planters\.min\.(\w+)", "{}, keep above (%)"), (r"quests\.\w+\.enabled", "{s}"), (r"quests\.\w+\.interrupt", "{s}: stop for its mobs"),
    (r"link\.quests\.(?:\w+\.enabled|beesmas)", "While linked: {l}"),
    (r"progress\.ticket\..*", "Buy {l}"), (r"progress\.petals", "What to do with Spirit Petals"), (r"progress\.starRolls", "Star Amulet, what to roll for"),
    (r"progress\.starMax", "Star Amulet, most rolls a day"), (r"rbc\.everyHours", "Play every (hours)"), (r"rbc\.minBloat", "Bubble Bloat, at least (x)"),
    (r"rbc\.minBlessing", "Balloon blessing, at least (x)"), (r"link\.role", "This account"), (r"link\.itemMinutes", "Use it every (minutes)"),
    (r"settings\.balloonMinutes", "Empty it every (minutes)"), (r"settings\.lostCheckSecs", "Reset when no pollen for (seconds)"),
    (r"settings\.keyDelay", "Pause between keys (ms)"), (r"settings\.publicFallback", "Join a public server if yours fails"),
    (r"settings\.monsterRespawn", "Monster respawn bonus (%)"), (r"hotkeys\.(\w+)", "{l} key"))]
# What the page shows in another way (a card's own text, a greyed out row): only counts when
NEEDS = [(re.compile(k), v) for k, v in (
    (r"planters\.(?!enabled$).*", "planters.enabled"), (r"(?:gather\.slot|quests\.).*", "progress.on=false"), (r"progress\.(?!on$).*", "progress.on"),
    (r"kill\.vicious\.fields\..*", "kill.vicious.hunt"), (r"rbc\.(?:everyHours|waitBloat|minBloat|waitBlessing|minBlessing)", "rbc.auto"),
    (r"settings\.balloonMinutes", "settings.balloon=Every N min"), (r"settings\.startup\.minimized", "settings.startup.withWindows"),
    (r"vision\.captureEvery", "vision.capture"), (r"(quests\.\w+)\.interrupt", "{}.enabled"),
    (r"(boost\.slot\d)\.cooldown", "{}.use=Always|Gather start|Gathering|At hive|Attacking"))]
HOTBAR = ("This uses up what's in that slot. Gather start: once each trip. Gathering: again and again while gathering. At hive: while making honey. "
          "Attacking: while fighting. Always: in all of those.")


# ------------------------------------------------------------------ Discord's building blocks
def text(s):
    return {"type": 10, "content": s[:3500] or "-"}


def row(*parts):
    return {"type": 1, "components": [p for p in parts if p]}


LINE = {"type": 14}


def esc(s):
    return re.sub(r"([\\*_~`|>#\[\]])", r"\\\1", str(s))


def cut(lines, most):
    """As many of the lines as fit in that many characters."""
    out, n = [], 0
    for i, s in enumerate(lines):
        n += len(s) + 1
        if n > most:
            return out + [f"…and {len(lines) - i} more"]
        out.append(s)
    return out


def many(n, one):
    return f"{n} {one}{'' if n == 1 else 's'}"


def chunks(items, size=25):
    return [items[i:i + size] for i in range(0, len(items), size)]


# ------------------------------------------------------------------ the settings, from the page
def tidy(raw):
    """{key: setting} in page order, without what belongs on the PC, isn't built yet or has nothing to choose. Rows that hold
    several controls ("Ladybugs", then "Loot") get the first one's name in front, so every label says what it is; a page or tab
    with a few small cards is one section."""
    raw = [dict(s, was=s["l"]) for s in raw or () if not s.get("off") and not s["k"].startswith(PC_ONLY)
           and s.get("t") in ("on", "pick", "num", "text", "list", "key") and (s["t"] != "pick" or len(s["o"]) > 1)]
    cards = {}
    for s in raw:
        cards.setdefault((s["p"], s["sub"]), Counter())[s["s"]] += 1
    for s in raw:
        its = cards[s["p"], s["sub"]]
        if len(its) > 1 and sum(its.values()) <= 16:
            s["sec"], s["g"] = f"{s['p']}/{s['sub']}/", s["g"] or s["s"]
        else:
            s["sec"] = "/".join((s["p"], s["sub"] if s["sub"] != s["s"] else "", s["s"] or "General"))
    same, first = Counter((s["sec"], s["g"], s["l"]) for s in raw), {}
    for s in raw:
        at = (s["sec"], s["g"])
        if same[(*at, s["l"])] == 1:
            first[at] = s["l"]
        elif first.get(at):
            s["l"] = f"{first[at]}: {s['l'][0].lower()}{s['l'][1:]}"
    for s in raw:
        hit = next(((m, v) for k, v in SAY if (m := k.fullmatch(s["k"]))), None)
        if hit:
            s["l"] = hit[1].format(*hit[0].groups(), l=s["was"], s=s["s"])
        s["n"] = [*(s.get("n") or ()), *(v.format(*m.groups()) for k, v in NEEDS if (m := k.fullmatch(s["k"])))]
        if s["k"].startswith("boost.slot") and s["t"] == "pick":
            s.setdefault("d", HOTBAR)
    same = Counter((s["sec"], s["l"]) for s in raw)
    for s in raw:  # its group only where the name alone could be two of them (Cycle 1: Field, Cycle 2: Field)
        s["name"] = f"{s['g']}: {s['l']}" if s["g"] and same[(s["sec"], s["l"])] > 1 else s["l"]
    return {s["k"]: s for s in raw}


def title(sec):
    return " › ".join(x for x in sec.split("/") if x) or "General"


def full(s):
    """Where a setting is and what it's called."""
    return f"{title(s['sec'])} › {s['name']}"


def plain(s, v):
    """A value as you'd say it."""
    if s["t"] == "on":
        return "On" if v else "Off"
    if isinstance(v, (list, tuple)):
        return ", ".join(map(str, v))
    if s["t"] == "pick" and s.get("ol") and str(v) in s["o"]:
        return s["ol"][s["o"].index(str(v))]
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f"{v:,.10g}" if abs(v) >= 10000 else f"{v:g}"
    if v in (None, ""):
        return "nothing" if s["k"] == "progress.keepHoney" else "no limit" if s["k"].startswith("progress.max") else "empty"
    return str(v)


def hint(s):
    """The page's short hint in words: "8h, 25M" is every 8 hours, costs 25M honey."""
    h = re.sub(r"\b(\d+)h\b", lambda m: "every hour" if m[1] == "1" else f"every {m[1]} hours", s.get("h") or "")
    return re.sub(r", (\d+[KMB])\b", r", costs \1 honey", h).replace("hourly", "every hour").replace(", 25+ bees", ", needs 25 bees")


def about(s):
    """One line about a switch, for a list."""
    return " · ".join(x for x in (hint(s), re.split(r"(?<=[.?!])\s", s.get("d") or "")[0]) if x)


def take(s, v, others=()):
    """(value, "") as the page would save it, or (None, why not). others: the keys the other hotkeys use."""
    kind = s["t"]
    if kind == "on":
        return (v, "") if isinstance(v, bool) else (None, "it's on or off")
    if kind == "pick":
        hit = next((o for o in s["o"] if o == str(v)), None)
        return (None, "that isn't one of its choices") if hit is None else (int(hit) if s.get("r") and hit.isdecimal() else hit, "")
    if kind == "list":
        ok = isinstance(v, list) and sorted(map(str, v)) == sorted(s["o"])
        return (v, "") if ok else (None, "the order has to hold every one of them once")
    if kind == "key":
        from . import win  # (the page takes more keys than the menus here offer: a preset or an undo can hold one)
        ok = isinstance(v, str) and win.parse_hotkey(v)
        return (None, f"{v} is already another button's key") if v in others else (v, "") if ok else (None, "pick F1 to F12")
    if kind == "text":
        v = " ".join(str(v if v is not None else "").split())[:200]
        from . import progress
        bad = s["k"].startswith("progress.") and progress.money(v) is False
        return (None, "write it like 5B or 250M, or leave it empty") if bad else (v, "")
    t = str(v).strip().replace(" ", "")
    t = t.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", t) else t.replace(",", ".")
    try:
        n = float(t)
    except ValueError:
        n = math.nan
    low, high, step = s.get("min", -math.inf), s.get("max", math.inf), s.get("step") or 1
    if isinstance(v, bool) or not math.isfinite(n):
        return None, "it needs a number"
    if not low <= n <= high:
        return None, f"it goes from {low:,.10g} to {high:,.10g}"
    base = low if math.isfinite(low) else 0
    if isinstance(v, str):  # typed: as the page's own control, no 12.3 where it counts by 5. (A saved one stays what it was)
        n = min(high, base + round((n - base) / step) * step)
    n = round(n, 6)
    return int(n) if n == int(n) else n, ""


# ------------------------------------------------------------------ one click and its answer
class Reply:
    """The answer to one click. Discord wants it within 3 seconds: after 1.5 it's told to wait by itself."""

    def __init__(self, i):
        self.i, self.sent, self.lock = i, "", threading.Lock()
        self.timer = threading.Timer(1.5, self._later)
        self.timer.daemon = True
        self.timer.start()

    def _answer(self, kind, data=None):
        self.sent = "yes"
        discord._request(f"{discord.API}/interactions/{self.i['id']}/{self.i['token']}/callback",
                         {"type": kind, **({"data": data} if data else {})})

    def _later(self):
        with self.lock:
            if not self.sent:
                try:
                    self._answer(6)
                except Exception:
                    pass  # show() finds out

    def _hook(self, path=""):
        return f"{discord.API}/webhooks/{self.i['application_id']}/{self.i['token']}{path}"

    def show(self, body):
        """Turns the message that was clicked into this."""
        self.timer.cancel()
        with self.lock:
            if not self.sent:
                return self._answer(7, body)
            discord._request(self._hook("/messages/@original"), body, method="PATCH")

    def ask(self, form):
        """Opens a form. (Only as the first answer.)"""
        self.timer.cancel()
        with self.lock:
            if not self.sent:
                self._answer(9, form)

    def ok(self):
        """Nothing to show."""
        self.timer.cancel()
        self._later()

    def private(self, title, body, kind="info", png=None):
        """A message only the one who clicked sees."""
        self.timer.cancel()
        data = {"embeds": [discord._embed(title, body, kind, png)], "flags": ONLY_YOU, "allowed_mentions": {"parse": []}}
        with self.lock:
            if not self.sent and not png:
                return self._answer(4, data)
        if not self.sent:
            self._later()
        discord._request(self._hook(), data, png)


class Panel:
    def __init__(self, bot):
        self.bot, self.app = bot, bot.app
        self.lock = threading.RLock()     # one click at a time (Stop doesn't wait for it)
        self.draft, self.undo = {}, {}    # {key: value}: not saved yet / what the last save replaced
        self.undo_at, self.told = 0, ""   # when that was, and what it said
        self.prof = None                  # the profile they belong to
        self.ticks = {}                   # {id of a tick list: {key: how it was drawn}}, the last few
        self.cat, self.cat_at = {}, 0
        self.n = 0                        # in every id: a menu that's drawn again starts empty instead of keeping your last pick
        self.msg = None                   # [channel, message] of the panel
        self.at, self.sec = "home", ""    # what it shows now / the section looked at last
        self.note, self.note_until = "", 0
        self.used, self.sent = time.time(), 0
        self.shown = None
        self.soon = False                 # something was just started or stopped: draw home again as soon as it shows
        self.again = None                 # the macro run that has to start again at Resume, for changes saved while paused
        self.closed = False               # saying goodbye
        self.gate = gateway.Gateway(self._token, self.click, self._ready, lambda t: self.app.macro.log(t, "warn"))

    def start(self):
        where = self.app.state.get("panel")
        if isinstance(where, list) and len(where) == 2 and all(str(x).isdigit() for x in where):
            self.msg = where
        self.gate.start()
        threading.Thread(target=self._live, daemon=True).start()

    def _token(self):
        token, chan, user = self.bot._cfg()
        return token if chan.isdigit() and user.isdigit() else ""

    def _ready(self):
        self.sent = 0  # after Hive Mind (re)started, the panel in the channel wakes up at once

    def id(self):
        return self.app.link._id()

    def where(self):
        """For the link: the bot and channel this panel answers in ("" while its buttons don't work)."""
        return f"{self.gate.app_id}:{self.bot._cfg()[1]}" if self.gate.online and self.gate.app_id and not self.closed else ""

    # ---- parts of a message
    def cid(self, view, arg="", who=None):
        return f"hm|{who or self.id()}|{self.n}|{view}|{arg}"

    def button(self, label, view, arg="", style=GREY, off=False, who=None):
        return {"type": 2, "style": style, "label": label[:80], "custom_id": self.cid(view, arg, who), **({"disabled": True} if off else {})}

    def menu(self, view, arg, hint, options, low=1, high=1):
        """options: (value, label, description, picked now)."""
        return row({"type": 3, "custom_id": self.cid(view, arg), "placeholder": hint[:150], "min_values": low, "max_values": high,
                    "options": [{"value": v[:100], "label": lab[:100], **({"description": d[:100]} if d else {}), **({"default": True} if on else {})}
                                for v, lab, d, on in options[:25]]})

    def form(self, view, arg, head, label, value="", hint="", about="", need=True, most=100):
        box = {"type": 4, "custom_id": "x", "style": 1, "required": need, "max_length": most, **({"value": value[:most]} if value else {}),
               **({"placeholder": hint[:100]} if hint else {})}
        return {"custom_id": self.cid(view, arg), "title": head[:45],
                "components": [{"type": 18, "label": label[:45], **({"description": about[:100]} if about else {}), "component": box}]}

    def body(self, parts, colour="info"):
        note = [text(self.note)] if self.note and time.time() < self.note_until else []
        return {"flags": NEW_STYLE, "allowed_mentions": {"parse": []},
                "components": [{"type": 17, "accent_color": discord.COLOURS[colour], "components": note + parts}]}

    def say(self, s, secs=120):
        self.note, self.note_until = s[:600], time.time() + secs

    def nav(self, *more):
        return row(self.button("🏠 Home", "h"), *more)

    # ---- settings and unsaved changes
    def settings(self, fresh=False):
        if fresh or not self.cat or time.time() - self.cat_at > 300:
            got = tidy(self.app.catalog())
            if got:
                self.cat, self.cat_at = got, time.time()
        return self.cat

    def saved(self, key):
        v = self.app.macro.cfg(key)
        return self.cat.get(key, {}).get("v") if v is None else v

    def val(self, key):
        return self.draft[key] if key in self.draft else self.saved(key)

    def changes(self):
        """The unsaved changes that still change something. (They belong to one profile, and the PC can pick another.)"""
        prof = self.app.state.get("profile")
        if prof != self.prof:
            if self.draft:
                self.say(f"⚠️ The profile was changed to **{esc(prof)}** on the PC, so your unsaved changes are gone.")
            if self.prof is not None:
                self.draft, self.undo, self.cat_at = {}, {}, 0
            self.prof = prof
        same = lambda a, b: a == b and isinstance(a, bool) == isinstance(b, bool)
        self.draft = {k: v for k, v in self.draft.items() if k in self.cat and not same(v, self.saved(k))}
        return self.draft

    def put(self, key, v):
        s = self.settings().get(key)
        if not s:
            raise ValueError("That setting isn't there any more.")
        others = [self.val(k) for k in self.cat if k.startswith("hotkeys.") and k != key]
        v, why = take(s, v, others)
        if why:
            raise ValueError(f"{s['l']}: {why}.")
        self.draft[key] = v
        self.changes()

    def try_put(self, key, v):
        """put(), for one of many: [why not] instead of stopping there."""
        try:
            self.put(key, v)
            return []
        except ValueError as e:
            return [str(e)]

    def put_all(self, new):
        """Several at once: [why not] for what couldn't be set. (The hotkeys go in together: two can swap.)"""
        keys = {k: v for k, v in new.items() if k.startswith("hotkeys.") and k in self.cat}
        self.draft.update(keys)
        gone = []
        for k, v in new.items():
            no = self.try_put(k, v)
            if no and k in keys:
                self.draft.pop(k, None)
            gone += no
        return gone

    def met(self, need):
        k, _, want = need.partition("=")
        v = self.val(k)
        if k == "planters.enabled" and not v:  # Auto Progress plants for quests without it
            v = self.val("progress.on") and self.val("progress.planters")
        return bool(v) if not want else (str(v).lower() if isinstance(v, bool) else str(v)) in want.split("|")

    def need_text(self, need):
        """Why it isn't used now."""
        k, _, want = need.partition("=")
        s = self.cat.get(k) or {"l": k, "t": "on"}
        name, want = f"**{esc(s['l'])}**", want.split("|")
        if s["t"] == "on":
            return f"{name} is {'on' if want == ['false'] else 'off'}"
        other = [o for o in s.get("o") or () if o not in want]
        return f"{name} is {esc(plain(s, other[0]))}" if len(other) == 1 else f"{name} isn't {esc(' or '.join(plain(s, w) for w in want))}"

    def idle(self, s, all_=True):
        """Why a setting isn't used now, or "". all_=False: only what you can't see in its own section."""
        no = [n for n in dict.fromkeys(s["n"]) if not self.met(n)]
        if not all_:
            no = [n for n in no if (self.cat.get(n.partition("=")[0]) or s)["sec"] != s["sec"]] or no
        return " and ".join(map(self.need_text, no))

    def line(self, s):
        k, now = s["k"], self.val(s["k"])
        if k in self.draft:
            return f"✏️ {esc(s['l'])}: ~~{esc(plain(s, self.saved(k)))}~~ → **{esc(plain(s, now))}**"
        return f"{esc(s['l'])}: **{esc(plain(s, now))}**"

    def save_buttons(self):
        """With the macro stopped there's nothing to restart: one button."""
        return [self.button("💾 Save & apply", "sv", "apply", GREEN), self.button("Save, no restart", "sv", "only")] if self.bot._alive() else \
            [self.button("💾 Save", "sv", "apply", GREEN)]

    def save_bar(self):
        n = len(self.changes())
        return [LINE, text(f"✏️ **{many(n, 'unsaved change')}**"),
                row(*self.save_buttons(), self.button("👀 Review", "r"), self.button("Discard", "ds", "", RED))] if n else []

    # ---- the pages of the panel: each returns the parts to show
    def home(self, stamp=True):
        from . import app, planters, win
        self.at = "home"
        mac, now = self.app.macro, time.time()
        alive = self.bot._alive() and not mac.stop_ev.is_set()  # (a stopped one needs a moment to end)
        busy = app._GAME_DOING[0] if app._GAME_BUSY.locked() else ""
        paused = alive and mac.state == "paused"
        again = busy.startswith("restarting with")
        word = "🔄 Restarting" if again else "🟡 Paused" if paused else "🟢 Running" if alive else "🔵 Busy" if busy else "⚪ Stopped"
        who = mac.cfg("settings.robloxUsername", "") or self.app.state.get("profile", "Default")
        out = [f"## {word} · {esc(who)}"]
        if busy:
            out.append(f"Hive Mind is {esc(busy)}.")
        elif alive:
            out.append(f"**{esc(mac.last_status or 'Starting')}**"[:300])
        if not win.find_roblox():
            out.append("⚠️ Roblox isn't open on the PC.")
        if alive and mac.started:
            session, rate = mac.honey_stats()
            out.append(f"Started <t:{int(mac.started)}:R> · {many(mac.conversions, 'conversion')}")
            if session is not None:
                out.append(f"🍯 {session:,} honey" + (f" · {rate:,.0f} an hour" if rate else ""))
        grown = [f"{e['type']} in {e['field']} " + ("**ready**" if e["harvest_at"] <= now else f"<t:{int(e['harvest_at'] // 60 * 60)}:R>")
                 for e in planters.status()]  # (whole minutes: out of the game they stand still, and this moved every second)
        if grown:
            out.append("🌱 " + " · ".join(grown))
        if mac.cfg("progress.on", False):
            from . import autoplay
            p = autoplay.page(self.app)
            job = next((j["title"] for j in p["jobs"] if j["state"] in ("now", "next")), "") if p["ready"] else p["why"]
            out.append(f"🧭 Auto Progress: {esc(job or 'nothing to do right now')}"[:300])
            if p["asks"]:
                out.append(f"❓ **{many(len(p['asks']), 'question')} for you** (Auto Progress button)")
        last = getattr(mac, "last_log", "")
        if last:
            out.append(f"-# Last message: {esc(last)}"[:300])
        if stamp:
            out.append(f"-# Updated <t:{int(now)}:R>")
        parts = [text("\n".join(out)), LINE,
                 row(self.button("▶️ Resume", "do", "resume", GREEN) if paused else self.button("⏸️ Pause", "do", "pause", off=again) if alive or again else
                     self.button("▶️ Start", "do", "start", GREEN), self.button("⏹️ Stop", "do", "stop", RED),
                     self.button("📷 Screenshot", "do", "ss"), self.button("🔄 Refresh", "h"), self.button("✖️ Close", "off")),
                 row(self.button("⚙️ Settings", "s", "", BLUE), self.button("🔍 Find a setting", "f", "", BLUE), self.button("⭐ Presets", "p"),
                     self.button("🧭 Auto Progress", "au"), self.button("🌱 Planters", "pl"))]
        n = len(self.changes())
        if n:
            parts.append({"type": 9, "components": [text(f"✏️ **{many(n, 'unsaved change')}**")],
                          "accessory": self.button("Review & save", "r", "", GREEN)})
        elif self.undo and now - self.undo_at < 600:
            parts.append(row(self.button("↩️ Undo the last save", "un")))
        others = self.others()
        more = MORE + ([("link", "🔗 Main & alt link", "Is the other account there?"), ("linkstart", "🔗 Start every linked account", "Main and alt together"),
                        ("linkstop", "🔗 Stop every linked account", "Main and alt together")] if self.app.link.role else [])
        parts.append(self.menu("mo", "", "More: report, timers, players, rejoin…", [(*m, False) for m in more]))
        names, active = self.profiles()
        if len(names) > 1:
            parts.append(self.menu("pr", "", "Profile", [(f"p:{x}", f"Profile: {x}", "", x == active) for x in names]))
        if others:
            parts.append(row(self.button(f"✔️ {self.app.link.role} · {who}", "h", "me", BLUE, off=True),
                             *(self.button(f"{s['role']} · {s['user'] or 'other account'}", "h", "", who=s["id"]) for s in others[:4])))
        return parts

    def away(self, why):
        """The closed panel: one line and a button. Nothing is updated any more, unsaved changes wait here. It stays the
        panel's message, so ?panel still replaces it and closing Hive Mind still changes it."""
        self.at, n = "closed", len(self.changes())
        if "changes are gone" not in self.note:  # (the profile was changed: that one has to be said)
            self.note = ""
        return [text(f"## 💤 Control panel closed\n{why} Hive Mind goes on as it was." + (f" Your {many(n, 'unsaved change')} {'is' if n == 1 else 'are'} kept." if n else "")),
                row(self.button("🎛️ Open again", "h", "", BLUE))]

    def others(self):
        """The linked accounts whose Hive Mind hears this bot's buttons too."""
        me = self.gate.app_id
        return sorted((s for s in self.app.link.here() if me and str(s.get("panel") or "").split(":")[0] == me and s["id"] != self.id()),
                      key=lambda s: (s["role"], s["id"]))  # (here() has the last one heard first: the buttons kept swapping places)

    def section(self, sec=""):
        cat = self.settings()
        self.at = "settings"
        if not cat:
            return [text("⏳ Hive Mind's window is still opening. Try again in a few seconds."), self.nav(self.button("🔄 Try again", "s"))]
        secs = list(dict.fromkeys(s["sec"] for s in cat.values()))
        sec = next((x for x in (sec, self.sec) if x in secs), None) or next((x for x in secs if x.startswith("Gather/")), secs[0])
        self.sec, page = sec, sec.split("/")[0]
        here, new = [s for s in cat.values() if s["sec"] == sec], self.changes()
        count = Counter(cat[k]["sec"] for k in new)
        pages = sorted(dict.fromkeys(s["p"] for s in cat.values()), key=lambda p: p in LAST)
        mark = lambda n: f"✏️ {many(n, 'unsaved change')}" if n else ""
        out = [text(f"## ⚙️ {esc(title(sec))}"),
               self.menu("pg", "", "Page", [(p, p, mark(sum(n for x, n in count.items() if x.split("/")[0] == p)) or ABOUT.get(p, ""), p == page) for p in pages])]
        mine = [x for x in secs if x.split("/")[0] == page]
        if len(mine) > 1:
            out.append(self.menu("s", "pick", "Section", [
                (x, title(x.split("/", 1)[1]), mark(count[x]) or many(sum(s["sec"] == x for s in cat.values()), "setting"), x == sec) for x in mine]))
        out.append(LINE)
        ons, rest = [s for s in here if s["t"] == "on"], [s for s in here if s["t"] != "on"]
        lines, g = [], None
        for s in rest:
            if s["g"] != g and s["g"]:
                lines.append(f"-# {esc(s['g'])}")
            g = s["g"]
            lines.append(self.line(s))
        ticks = len(ons) > 7  # (more buttons than that are a wall on a phone)
        if ticks:
            for word, on in (("✅ **On:** ", True), ("⬜ **Off:** ", False)):
                them = [("✏️ " if s["k"] in new else "") + esc(s["name"]) for s in ons if bool(self.val(s["k"])) == on]
                if them:
                    lines.append(word + ", ".join(them))
        cost = [f"-# ⚠️ {esc(s['l'])}: {esc(s['x'][0].lower() + s['x'][1:])}" for s in here if s.get("x")]
        cost += [f"-# {esc(s['l'])}: {esc(hint(s))}" for s in ons if s.get("h") and not ticks]
        idle = {}
        for s in here:
            why = self.idle(s, False)
            if why:
                idle.setdefault(why, []).append(s)
        for why, them in idle.items():
            if len(them) == len(here) or len(them) == len(here) - 1 and any(self.cat.get(n.partition("=")[0]) in here for n in them[0]["n"]):
                cost.append(f"-# 💤 Nothing here is used now: {why}.")
            elif len(them) > 1 or not any(self.cat.get(k) in here and self.val(k) in (False, "Off") for k in (n.partition("=")[0] for n in them[0]["n"])):
                # (one beside its own switch says it itself)
                cost.append(f"-# 💤 {esc(', '.join(s['name'] for s in them)) if len(them) < 5 else f'{len(them)} settings here'}: not used now, {why}.")
        if lines or cost:
            out.append(text("\n".join(cut(lines + cost, 2600))))
        slot = re.fullmatch(r"gather\.slot(\d)\..*", here[0]["k"])
        if slot:
            f = cat[f"gather.slot{slot[1]}.field"]
            out.append(self.menu("v", f"{f['k']}|0", "Field", [(o, f"Field: {o}", "", o == self.val(f["k"])) for o in f["o"]]))
        if ticks:
            for j, part in enumerate(chunks(ons)):
                was = {s["k"]: bool(self.val(s["k"])) for s in part}
                self.ticks = dict([*self.ticks.items()][-7:] + [(self.cid("m", str(j)), was)])
                out.append(self.menu("m", str(j), "Switches: tick what should be on", [(s["k"], s["name"], about(s), was[s["k"]]) for s in part], 0, len(part)))
            if len(ons) == len(here):
                out.append(row(self.button("✅ All on", "al", f"1|{sec}"), self.button("⬜ All off", "al", f"0|{sec}")))
        else:
            for part in chunks(ons, 3):
                out.append(row(*(self.button(("✅ " if self.val(s["k"]) else "⬜ ") + s["name"] + (" ✏️" if s["k"] in new else ""), "t",
                                             f"{s['k']}|{int(not self.val(s['k']))}", GREEN if self.val(s["k"]) else GREY) for s in part)))
        for j, part in enumerate(chunks(here)):
            out.append(self.menu("c", str(j), "Change or read about a setting…", [(s["k"], s["name"], f"now: {plain(s, self.val(s['k']))}", False) for s in part]))
        if slot:
            out.append(row(self.button("✨ Best settings", "fl", f"{slot[1]}|keep"), self.button("🎯 Best field for my hive", "fl", f"{slot[1]}|pick")))
        return out + self.save_bar() + [self.nav(self.button("🔍 Find a setting", "f"), self.button("⭐ Keep as preset", "pn", "here"))]

    def edit(self, key):
        """One setting, with what it does and every way to change it."""
        s = self.settings().get(key)
        if not s:
            raise ValueError("That setting isn't there any more.")
        self.at, now, kind = "edit", self.val(key), s["t"]
        out = [f"## {esc(s['name'])}", f"-# {esc(title(s['sec']))}", f"✏️ ~~{esc(plain(s, self.saved(key)))}~~ → **{esc(plain(s, now))}**"
               if key in self.draft else f"Now: **{esc(plain(s, now))}**"]
        if s.get("d"):
            out.append(esc(s["d"])[:900])
        if s.get("x"):
            out.append(f"⚠️ {esc(s['x'])}")
        if s.get("h") and kind == "on":
            out.append(esc(hint(s)[0].upper() + hint(s)[1:]))
        if self.idle(s):
            out.append(f"-# 💤 Not used now: {self.idle(s)}.")
        parts = []
        if kind == "on":
            parts.append(row(self.button("On", "t", f"{key}|1", GREEN if now else GREY), self.button("Off", "t", f"{key}|0", GREY if now else RED)))
        elif kind in ("pick", "key"):
            used = [self.val(k) for k in self.cat if k.startswith("hotkeys.") and k != key]
            opts = s["o"] if kind == "pick" else [k for k in FKEYS if k not in used]
            for j, part in enumerate(chunks(opts)):
                parts.append(self.menu("v", f"{key}|{j}", f"Now: {plain(s, now)}", [(o or "~", plain(s, o), "", o == str(now)) for o in part]))
        elif kind == "list":
            out.append("Tap one to move it up a place. The first one goes first.")
            for part in chunks(list(enumerate(now or s["o"])), 5):
                parts.append(row(*(self.button(f"{i + 1}. {x}" + (" ⬆️" if i else ""), "o", f"{key}|{x}", off=not i) for i, x in part)))
        elif kind == "num":
            low, high, step = s.get("min"), s.get("max"), s.get("step") or 1
            if low is not None and high is not None:
                out.append(f"From {low:,.10g} to {high:,.10g}")
            n = round((high - low) / step) + 1 if None not in (low, high) else 999
            if n <= 25:
                vals = [round(low + i * step, 6) for i in range(n)]
                parts.append(self.menu("v", f"{key}|0", f"Now: {plain(s, now)}", [(f"{v:g}", f"{v:g}", s.get("h", ""), v == now) for v in vals]))
            else:
                parts.append(row(self.button(f"−{step * 10:g}", "a", f"{key}|{-step * 10:g}"), self.button(f"−{step:g}", "a", f"{key}|{-step:g}"),
                                 self.button("⌨️ Type it", "w", key, BLUE),
                                 self.button(f"+{step:g}", "a", f"{key}|{step:g}"), self.button(f"+{step * 10:g}", "a", f"{key}|{step * 10:g}")))
        else:
            parts.append(row(self.button("⌨️ Type it", "w", key, BLUE), self.button("Empty it" if plain(s, "") == "empty" else f"Set to {plain(s, '')}", "e0", key, off=not now)))
        std = s.get("v")
        back = row(self.button("⬅️ Back to the section", "s", s["sec"]),
                   self.button(f"Standard: {plain(s, std)}", "d", key) if std is not None and std != now and kind not in ("list", "key") else None)
        return [text("\n".join(out)), *parts, back] + self.save_bar() + [self.nav(self.button("🔍 Find a setting", "f"))]

    def review(self):
        self.at, new = "review", self.changes() if self.settings() else {}
        if not new:
            return [text("## ✏️ Unsaved changes\nNothing is changed right now."),
                    self.nav(self.button("⚙️ Settings", "s", "", BLUE), self.button("↩️ Undo the last save", "un") if self.undo else None)]
        them = [(k, self.cat[k]) for k in new]
        lines = [f"• {esc(full(s))}: ~~{esc(plain(s, self.saved(k)))}~~ → **{esc(plain(s, new[k]))}**" for k, s in them]
        out = [text(f"## ✏️ {many(len(new), 'unsaved change')}\n" + "\n".join(cut(lines, 3000)))]
        if not self.bot._alive():
            out.append(text("-# The macro is stopped: it counts when you press Start."))
        for j, part in enumerate(chunks(them)[:3]):
            out.append(self.menu("x", str(j), "Take one back…", [(k, s["name"], title(s["sec"]), False) for k, s in part]))
        out.append(row(*self.save_buttons(), self.button("⭐ Keep as preset", "pn", "draft"), self.button("Discard", "ds", "", RED)))
        if self.bot._alive():
            out.append(text("-# Save & apply also restarts the macro with them, and your character resets."))
        return out + [self.nav(self.button("⚙️ Settings", "s"))]

    def found(self, words):
        """Settings that hold every word, the best match first."""
        self.at, cat, ask = "find", self.settings(), words.lower().split()
        hits = []
        for i, s in enumerate(cat.values()):
            name = f"{s['l']} {s['was']}".lower()  # (also by what the page on the PC calls it)
            hay = f"{full(s)} {s['s']} {s['was']} {s.get('d', '')} {s.get('h', '')} {s['k']}".lower()
            if ask and all(w in hay for w in ask):
                hits.append((not name.startswith(ask[0]), not all(w in name for w in ask), not all(w in full(s).lower() for w in ask), i, s))
        hits = [h[-1] for h in sorted(hits, key=lambda h: h[:-1])]
        out = [text(f"## 🔍 {esc(words[:60])}\n" + ("\n".join(cut([
            f"{esc(full(s))}: **{esc(plain(s, self.val(s['k'])))}**" for s in hits[:25]], 3000)) if hits else
            "No setting has that. Try one word, like *sprinkler*, *bag* or *vicious*.\n-# The bot token, webhook, channel IDs, link code and private "
            "server link can only be changed on the PC.") + (
                f"\n-# The first 25 of {len(hits)}: add a word to narrow it down." if len(hits) > 25 else ""))]
        if hits:
            out.append(self.menu("c", "find", "Open one…", [(s["k"], s["name"], f"{title(s['sec'])} · {plain(s, self.val(s['k']))}", False) for s in hits[:25]]))
        return out + self.save_bar() + [self.nav(self.button("🔍 Search again", "f", "", BLUE), self.button("⚙️ Settings", "s"))]

    def presets(self):
        self.at, all_ = "presets", self.kept()
        lines = []
        for name, p in all_.items():
            its = [(s, v) for k, v in p.items() if (s := self.settings().get(k))]
            what, secs = [f"{s['l']} {plain(s, v)}" for s, v in its], {s["sec"] for s, _ in its}
            lines.append(f"**{esc(name)}** · " + (f"{esc(title(*secs))}: " if len(secs) == 1 else "") + esc(", ".join(what[:4])) + (
                f" and {len(what) - 4} more" if len(what) > 4 else ""))
        out = [text("## ⭐ Presets\n" + ("\n".join(cut(lines, 3000)) if lines else
                    "None yet. Change some settings and press **Keep as preset**, or press it in a section to keep that whole section "
                    "(like gather slot 1). Picking a preset later puts all of it back at once."))]
        if all_:
            opts = [(name, name, many(len(p), "setting"), False) for name, p in all_.items()]
            out += [self.menu("pu", "", "Use a preset…", opts), self.menu("pd", "", "Delete a preset…", opts)]
        return out + self.save_bar() + [self.nav(self.button("⚙️ Settings", "s"), self.button("↩️ Undo the last save", "un") if self.undo else None)]

    def kept(self):
        from . import app
        got = app.read_json(app.SETTINGS / "panel.json", {}, keep=True)
        got = got.get("presets") if isinstance(got, dict) else None
        return {str(k): v for k, v in got.items() if isinstance(v, dict) and k} if isinstance(got, dict) else {}

    def keep(self, all_):
        from . import app
        app.write_json(app.SETTINGS / "panel.json", {"presets": all_})

    def auto(self):
        from . import autoplay
        self.at, on = "auto", bool(self.app.macro.cfg("progress.on", False))
        self.settings()
        p = autoplay.page(self.app)
        head = f"## 🧭 Auto Progress: {'On' if on else 'Off'}" + (" (practice)" if on and self.app.macro.cfg("progress.dryRun", True) else "")
        out, jobs = [], [j for j in p["jobs"] if j["state"] in ("now", "next", "later")] if p["ready"] else []
        if not p["ready"]:
            out.append(text(f"{head}\n{esc(p['why'])}"[:1500]))
        else:
            lines = [f"{'**Now:** ' if j['state'] == 'now' else '• '}{esc(j['title'])}" for j in jobs[:8]] or ["Nothing to do right now."]
            out.append(text("\n".join(cut([head, *([f"-# {esc(p['stage'])}"] if p.get("stage") else []), *lines, *(f"⚠️ {esc(w)}" for w in p["warnings"][:3])], 1700))))
        for j in p["asks"][:3]:  # (a message holds 40 parts)
            out += [text(f"❓ **{esc(j['title'])}**\n{esc(j.get('why') or '')}"[:300]),
                    row(self.button("👍 Yes", "ay", self.ask_id(j), GREEN, off=not on), self.button("👎 Not now", "an", self.ask_id(j), off=not on))]
        if p["asks"] and (not on or len(p["asks"]) > 3):
            out.append(text("-# " + (f"{len(p['asks']) - 3} more after these. " if len(p["asks"]) > 3 else "") + ("" if on else "Turn Auto Progress on to answer.")))
        out.append(LINE)
        way = p.get("path") or {}
        ways = [c for c in way.get("choices") or () if 0 < len(c["id"]) <= 100][:25]
        if ways:
            out.append(self.menu("ap", "", "Your path", [(c["id"], f"Path: {c['name']}", c.get("desc") or "", c["id"] == way.get("id")) for c in ways]))
        pick = [(j["id"], j["title"], "", False) for j in jobs if len(j["id"]) <= 100][:25]
        if pick:
            out += [self.menu("aj", "", "Do this first…", pick), self.menu("ak", "", "Skip for 6 hours…", pick)]
        dry = bool(self.app.macro.cfg("progress.dryRun", True))
        if on and dry:
            out.append(text("-# Practice: it walks and reads, but never buys or uses anything."))
        return out + [row(self.button("Turn it off", "q", "auto 0") if on else self.button("Turn it on", "q", "auto 1", GREEN),
                          self.button("Turn practice off" if dry else "Turn practice on", "q", f"practice {int(not dry)}") if on else None,
                          self.button("🏅 Badges", "ab"), self.button("⚙️ Its settings", "pg", "Auto Progress"))] + self.save_bar() + [
                              self.nav(self.button("🔄 Refresh", "au"))]

    def ask_id(self, j):
        """Which question a Yes is for: its number, and what it asks. (A number can be another question's a day later, or in
        another profile, and that's how an old button would buy something you never saw.)"""
        return f"{j['n']}|{zlib.crc32(json.dumps([self.app.state.get('profile'), j['id'], j['title']]).encode()):x}"

    def badges(self):
        from . import autoplay
        self.at = "badges"
        p = autoplay.page(self.app)
        if not p["badges"]:
            return [text("## 🏅 Badges\n" + esc(p["why"] or "Nothing known yet.")), self.nav(self.button("🧭 Auto Progress", "au"))]
        due = [b for b in p["badges"] if b["queued"]]
        out = [text("## 🏅 Badges\n" + ("Working on: " + ", ".join(f"**{esc(b['name'])}** +{b['queued']}" for b in due) if due else
                    "None picked. Pick one to raise it a level; pick it again for another.") + "\n-# A pick counts at once: nothing to save.")]
        can = [b for b in p["badges"] if b["can"] and b["queued"] < 5 - b["tier"]]
        for j, part in enumerate(chunks(can)):
            out.append(self.menu("ba", str(j), "Raise a badge…", [
                (b["key"], b["name"], f"level {b['tier']} of 5" + (f", +{b['queued']} picked" if b["queued"] else "") + f" · {b['do']}", False) for b in part]))
        if due:
            out.append(self.menu("br", "", "Take one off…", [(b["key"], b["name"], f"+{b['queued']}", False) for b in due]))
        return out + [self.nav(self.button("🧭 Auto Progress", "au"))]

    def planters(self):
        from . import planters
        self.at, now = "planters", time.time()
        them, skip = planters.gui_list(), planters.skipped()
        cfg = self.app.macro.cfg
        off = not cfg("planters.enabled", False) or cfg("planters.mode", "Off") == "Off"
        out = [text(f"## 🌱 Planters: {len(them)} of {planters.most(cfg)} out" + ("" if them else "\nNothing is planted.")
                    + ("\n-# Planters are turned off: see Planter settings." if off else ""))]
        for e in them[:3]:
            slot, at = f"{e['slot']}|{int(e.get('planted') or 0)}", int(e["harvest_at"])
            due = "**ready**: harvested on the next round" if at <= now else f"ready <t:{at}:R> (<t:{at}:t>)"
            out += [text(f"**{e['slot']}. {esc(e['type'])}** in {esc(e['field'])}, {due}"),
                    row(self.button("−10 min", "pe", f"minus|{slot}"), self.button("+10 min", "pe", f"plus|{slot}"),
                        self.button("Harvest next", "pe", f"ready|{slot}", GREEN, off=at <= now), self.button("Forget it", "pf", slot, RED))]
        if skip:
            out.append(text("Skipped for an hour (they didn't work): " + ", ".join(esc(s["type"]) for s in skip)))
        return out + [LINE, row(self.button("Try skipped ones again", "pc") if skip else None, self.button("⚙️ Planter settings", "s", "Planters//General"),
                                self.button("Allowed planters", "s", "Planters//Allowed planters"), self.button("Allowed fields", "s", "Planters//Allowed fields")),
                      self.nav(self.button("🔄 Refresh", "pl"))]

    def planter(self, slot, born):
        """The planter a button was drawn for. (Another one can stand in that slot by now.)"""
        from . import planters
        e = next((e for e in planters.status() if str(e["slot"]) == slot and str(int(e.get("planted") or 0)) == born), None)
        if not e:
            self.at = "planters"
            raise ValueError("That planter isn't out any more. This is what's planted now.")
        return e

    def sure(self, what):
        """Yes or Cancel, for what can't be taken back or stops what's going on."""
        from . import app
        back, (kind, _, arg) = "h", what.partition(" ")
        alive = self.bot._alive()
        then = "The macro restarts with it, and your character resets." if alive else "It counts when you press Start."
        if kind == "claim":
            self.at = "sure"
            return [text("## 🏠 Claim a hive slot\nYour character resets, then walks to the slot you pick. Slot 1 is by the red cannon."),
                    self.menu("cl", "", "Which slot?", [(str(i), f"Slot {i}", "", False) for i in range(1, 7)]), row(self.button("Cancel", "h"))]
        if kind == "forget":
            e, back = self.planter(*arg.split("|")), "pl"
            head, said = f"Forget the {esc(e['type'])} in {esc(e['field'])}?", "It isn't harvested: Hive Mind only stops counting it, for one that's gone or " \
                "was picked up by hand. The macro then plants a new one in its place."
        elif kind == "auto":
            back, head = "au", f"Turn Auto Progress {'on' if arg == '1' else 'off'} now?"
            said = ("Your gather slots take over again. " if arg != "1" else "Practice is on: it walks and reads, but never buys or uses anything. "
                    if self.app.macro.cfg("progress.dryRun", True) else "It buys, crafts and uses what its settings allow. ") + then
        elif kind == "practice":
            back, head = "au", "Go back to practice?" if arg == "1" else "Let it really buy and use things?"
            said = ("It walks and reads, but never buys or uses anything. " if arg == "1" else "It buys, crafts and uses what its settings allow. ") + then
        elif kind == "autofill":
            got = app.Api(self.app).account_summary() or {}
            if not got.get("complete"):
                raise ValueError("Take a Player Snapshot first, and let it finish.")
            head, said = "Fill these in from your last Player Snapshot?", "\n".join(cut([f"• {esc(x)}" for x in got["proposed"]], 2800))
        else:
            head, said = SURE[what]
            if kind == "rbc":
                n = int(self.app.macro.cfg("rbc.passes", 1) or 0)
                said = f"It may use up to {many(n, 'Robo Pass').replace('Passs', 'Passes')} (your setting)." if n else \
                    "It only goes on with a challenge that's open already: your setting allows no Robo Passes."
            if what in TAKES and alive:
                said += " The macro stops for it and carries on after."
            if kind == "restart" and self.changes():
                said += "\n⚠️ Your unsaved changes are gone then: save them first."
        self.at = "sure"
        return [text(f"## {head}\n{said.strip() or '-'}"), row(self.button("Yes, do it", "ok", what, RED if back == "h" else GREEN), self.button("Cancel", back))]

    # ---- profiles
    def profiles(self):
        from . import app
        p = app.Api(self.app).profiles()
        return p["profiles"][:25], p["active"]

    def switch(self, name):
        from . import app
        names, active = self.profiles()
        if name not in names or name == active:
            return
        if self.bot._alive() or app._GAME_BUSY.locked():
            raise ValueError("Stop the macro first, then change profile.")
        if self.changes():
            raise ValueError("You have unsaved changes: save or discard them first, then change profile.")
        its = app.read_json(app.PROFILES / f"{name}.json", {})
        its, mine = (x.get("discord") if isinstance(x, dict) and isinstance(x.get("discord"), dict) else {} for x in (its, self.app.settings))
        if any(str(its.get(k) or "").strip() != str(mine.get(k) or "").strip() for k in ("botToken", "userId", "channelId")):
            raise ValueError(f"\"{name}\" doesn't use this same bot and channel, so you'd lose this panel. Change to it on the PC.")
        self.app.js("panelProfile", name)  # the page does it, as when you pick it there
        end = time.time() + 8
        while self.app.state.get("profile") != name and time.time() < end:
            time.sleep(0.1)
        if self.app.state.get("profile") != name:
            raise ValueError("The profile didn't change. Is Hive Mind's window open?")
        self.undo, self.cat_at = {}, 0
        self.say(f"✅ Profile **{esc(name)}** is on now.")

    # ---- saving
    def save(self, apply):
        if not self.settings(fresh=True):
            raise ValueError("Hive Mind's window is still opening. Try again in a few seconds.")
        new, bad = {}, []
        for k, v in list(self.changes().items()):
            v, why = take(self.cat[k], v, [self.val(x) for x in self.cat if x.startswith("hotkeys.") and x != k])
            if why:
                bad.append(f"{esc(self.cat[k]['l'])}: {esc(why)}")
            else:
                new[k] = v
        if not new:
            if not bad and time.time() - self.undo_at < 10:  # the second of two quick taps
                return self.say(self.told)
            raise ValueError("Nothing to save." if not bad else "Not saved. " + "; ".join(bad))
        was, disk = {k: self.saved(k) for k in new}, ""
        try:
            self.app.macro.set_settings(new)
        except OSError as e:  # (it counts already: only the file is missing)
            self.wrong(e)
            disk = f"\n⚠️ It couldn't be written to the PC's disk ({esc(e.strerror or 'no reason given')}), so it's gone once Hive Mind closes."
        self.undo, self.undo_at, self.draft = was, time.time(), {}
        self.app.macro.log(f"Discord panel: saved {many(len(new), 'change')} ({', '.join(self.cat[k]['l'] for k in list(new)[:4])}{'…' if len(new) > 4 else ''})", "ok")
        now = apply or not self.bot._alive() or all(k.startswith(LOOKS) for k in new)
        self.say(f"✅ Saved {many(len(new), 'change')}. " + (self.apply(new) if now else "The macro uses it from its next trip; a few settings only count after a restart.")
                 + ("\n⚠️ Left out: " + "; ".join(bad) if bad else "") + disk)
        self.told = self.note

    def one(self, key, v):
        """Changes just this and uses it at once. The unsaved changes stay unsaved."""
        self.settings()
        rest = {k: x for k, x in self.changes().items() if k != key}
        self.draft = {}
        try:
            self.put(key, v)
            self.save(True)
        finally:
            self.draft = rest

    def apply(self, keys):
        """Restarts the running macro with what was just saved. What it did, in words."""
        mac = self.app.macro
        if all(k.startswith(LOOKS) for k in keys):
            return "No restart needed for that."
        if not self.bot._alive() or mac.stop_ev.is_set():  # (stopped a moment ago: starting it again would undo that)
            return "The macro is stopped: it counts when you press Start."
        if self.app.link.robo or str(mac.last_status).startswith("Robo Bear"):
            return "A Robo Bear Challenge is running, so I didn't restart the macro: that would waste the Robo Pass. It counts after the challenge."
        if mac.state == "paused":
            self.again = mac.thread
            return "The macro is paused: it restarts with them when you resume."
        busy = self.restart()
        return f"Not restarted. {busy[1]}" if busy else "The macro restarts with them now, and your character resets."

    def restart(self):
        """None, or why not (the busy answer)."""
        self.again, self.soon = None, True
        return self.bot._drive("restarting with your new settings", self._restart)

    def resumed(self):
        """The paused macro is about to go on (F4, a button, a command): True if it starts again instead, for what was saved
        here meanwhile."""
        again, self.again = self.again, None
        return again is not None and again is self.app.macro.thread and not self.restart()

    def _restart(self):
        from . import win
        mac = self.app.macro
        if mac.stop_ev.is_set():
            return  # stopped just before this began
        mac.stop(quiet=True)  # the session and the hourly report carry on
        if mac.thread:
            mac.thread.join(30)
        win.release_all()
        self.bot._go_on(True)
        if not mac.cancel_ev.is_set() and not self.bot._alive():
            self.say(f"⚠️ Saved, but the macro didn't start again: {esc(getattr(mac, 'last_log', ''))}", 600)

    # ---- clicks. Each gets the id's argument, the picked values and the click; and returns the parts to show (None: answered already)
    def click(self, i):
        data = i.get("data") or {}
        got = str(data.get("custom_id") or "").split("|", 4)
        if len(got) < 5 or got[0] != "hm":
            return
        where = [str(i.get("channel_id")), str((i.get("message") or {}).get("id"))]
        yours = str(((i.get("member") or i).get("user") or {}).get("id")) == self.bot._cfg()[2]
        if got[1] != self.id():  # the other account's button on this message: it's that one's panel now
            if yours and self.msg == where and got[1] in [s["id"] for s in self.others()]:
                with self.lock:
                    self.remember(None)
            return
        _, _, _, view, arg = got
        reply = Reply(i)
        try:
            if not yours:
                return reply.private("This isn't your panel", "Only the account it was set up for can use it.", "warn")
            self.used = time.time()
            if view == "open":
                reply.ok()
                try:
                    return self.open(where[0])
                except Exception as e:  # (that message is the ?help list: it can't be turned into the panel)
                    self.wrong(e)
                    return reply.private("The panel can't be opened", f"Discord refused it: {e}. Can the bot write in this channel?", "err")
            if view in ("f", "w", "pn"):
                return reply.ask(getattr(self, "ask_" + view)(arg))
            if view == "do" and arg in ("stop", "pause"):  # at once, whatever else the panel is doing
                self.act(arg, i)
                arg = "done"
            with self.lock:
                left = self.msg if self.msg != where else None
                self.msg == where or self.remember(where)
                self.n = (self.n + 1) % 1000
                self.note = "" if arg != "done" else self.note
                self.changes()  # (the profile can be another one by now)
                said = next((c["value"] for c in walk(data.get("components")) if c.get("custom_id") == "x" and c.get("value")), "")
                try:
                    parts = getattr(self, "on_" + view)(arg, data.get("values") or [], i, said)
                except ValueError as e:  # said in plain words: shown on top of where you are
                    self.say(f"⚠️ {esc(e)}")
                    parts = self.edit(arg.split("|")[0]) if view in ("W", "a", "v") else {
                        "settings": self.section, "edit": self.section, "find": self.section, "review": self.review, "presets": self.presets,
                        "auto": self.auto, "badges": self.badges, "planters": self.planters}.get(self.at, self.home)()
                self.draw(reply, parts)
                if left:
                    self.drop(left)
            if view in ("do", "mo") and (cmd := (data.get("values") or [arg])[0]) in ("ss", "report", "timers", "hive", "link"):
                head, body, kind, png = self.bot.handle(f"?{cmd}")
                reply.private(head, body, kind, png)
        except Exception as e:
            self.wrong(e)
            try:
                with self.lock:
                    self.say(f"⚠️ That didn't work: {esc(e)}")
                    self.draw(reply, self.home())
            except Exception:
                pass

    def draw(self, reply, parts):
        body = self.body(parts, "ok" if self.at == "home" and self.bot._alive() else "info")
        try:
            reply.show(body)
        except urllib.error.HTTPError as e:
            self.wrong(e)
            self.patch(body)  # (too late for the click itself: the message can still be changed as the bot)
        if self.at == "home":
            self.shown, self.sent, self.soon = self.look(), 0 if self.soon else time.time(), False

    def wrong(self, e):
        """Into debug.log, with what Discord said."""
        from . import app
        said = e.read()[:1500].decode("utf-8", "replace") if isinstance(e, urllib.error.HTTPError) else ""
        try:
            with (app.SETTINGS / "debug.log").open("a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"Discord panel: {said}\n" + traceback.format_exc())
        except OSError:
            pass

    def on_h(self, arg, values, i, said):
        return self.home()

    def on_off(self, arg, values, i, said):
        return self.away("You closed it.")

    def on_s(self, arg, values, i, said):
        return self.section(values[0] if values else arg)

    def on_pg(self, arg, values, i, said):
        page = values[0] if values else arg
        same = self.sec if self.sec.split("/")[0] == page else ""
        return self.section(same or next((s["sec"] for s in self.settings().values() if s["p"] == page), ""))

    def on_t(self, arg, values, i, said):
        key, _, on = arg.partition("|")
        self.put(key, on == "1")
        return self.section(self.cat[key]["sec"])

    def on_m(self, arg, values, i, said):
        """The tick list. Only what differs from how it was drawn counts: a switch changed on the PC meanwhile stays as it is."""
        mine = str((i.get("data") or {}).get("custom_id"))
        was = self.ticks.get(mine)
        if not was:  # (Hive Mind was restarted since: the message itself still knows)
            drawn = next((c for c in walk((i.get("message") or {}).get("components")) if c.get("custom_id") == mine), {})
            was = {o["value"]: bool(o.get("default")) for o in drawn.get("options") or ()}
        if not was:
            raise ValueError("That list is too old. Here's a new one.")
        for k, old in was.items():
            if (k in values) != old:
                self.put(k, not old)
        return self.section(self.cat[next(iter(was))]["sec"])

    def on_al(self, arg, values, i, said):
        """Every switch of a section on or off."""
        on, _, sec = arg.partition("|")
        for s in self.settings().values():
            if s["sec"] == sec and s["t"] == "on":
                self.put(s["k"], on == "1")
        return self.section(sec)

    def on_c(self, arg, values, i, said):
        return self.edit(values[0])

    def on_v(self, arg, values, i, said):
        key = arg.split("|")[0]
        self.put(key, "" if values[0] == "~" else values[0])
        return self.section(self.cat[key]["sec"])

    def on_a(self, arg, values, i, said):
        key, _, by = arg.partition("|")
        s, now = self.settings()[key], self.val(key)
        now = now if isinstance(now, (int, float)) and not isinstance(now, bool) else s.get("v") or 0
        self.put(key, max(s.get("min", -math.inf), min(s.get("max", math.inf), now + float(by))))
        return self.edit(key)

    def on_o(self, arg, values, i, said):
        key, _, item = arg.partition("|")
        now = [x for x in self.val(key) or () if x in self.settings()[key]["o"]]
        now += [x for x in self.cat[key]["o"] if x not in now]  # (one that came with an update)
        at = now.index(item)
        if at:
            now[at - 1], now[at] = now[at], now[at - 1]
        self.put(key, now)
        return self.edit(key)

    def on_d(self, arg, values, i, said):
        self.put(arg, self.settings()[arg]["v"])
        return self.section(self.cat[arg]["sec"])

    def on_e0(self, arg, values, i, said):
        self.put(arg, "")
        return self.edit(arg)

    def ask_w(self, key):
        s = (self.cat or self.settings())[key]  # (a form has to come at once: no asking the page again)
        now = self.val(key)
        lim = f"From {s['min']:,.10g} to {s['max']:,.10g}" if s["t"] == "num" and "min" in s and "max" in s else s.get("ph", "")
        return self.form("W", key, s["l"], s["l"], "" if now is None else f"{now:.10g}" if isinstance(now, float) else str(now), lim, lim, need=s["t"] == "num")

    def on_W(self, arg, values, i, said):
        self.put(arg, said)
        return self.section(self.cat[arg]["sec"])

    def on_fl(self, arg, values, i, said):
        """Gather slots: what the page's Fill in and Auto detect buttons do."""
        from . import app
        n, _, how = arg.partition("|")
        at, gone = f"gather.slot{n}.", []
        now = json.loads(json.dumps(self.app.settings))
        for k, v in self.changes().items():
            cur = now
            *path, last = k.split(".")
            for p in path:
                cur = cur.setdefault(p, {})
            cur[last] = v
        o = app.Api(self.app).optimize_slot(int(n), now, self.val(at + "field") if how == "keep" else None)
        for k in ("field", "pattern", "size", "width", "untilBag", "maxMinutes", "invertFB", "invertLR", "cameraTurns", "sprinkler", "sprinklerDist", "shiftLock"):
            if o.get(k) is not None:
                gone += self.try_put(at + k, o[k])
        n = sum(k.startswith(at) for k in self.changes())
        self.say(f"✨ **{esc(self.val(at + 'field'))}** for your hive: " + (f"{many(n, 'change')} here. Save to use {'it' if n == 1 else 'them'}." if n else
                 "it's set like that already.") + (f"\n⚠️ Left out: {esc(' '.join(gone))}" if gone else ""))
        return self.section(self.cat[at + "field"]["sec"])

    def on_r(self, arg, values, i, said):
        return self.review()

    def on_x(self, arg, values, i, said):
        self.draft.pop(values[0], None)
        return self.review()

    def on_ds(self, arg, values, i, said):
        n = len(self.changes())
        self.draft = {}
        self.say(f"Discarded {many(n, 'change')}." if n else "Nothing was changed.")
        return self.section() if self.at in ("settings", "edit", "find") else self.home()

    def on_sv(self, arg, values, i, said):
        self.save(arg == "apply")
        return self.home() if arg == "apply" and self.bot._alive() or self.at not in ("settings", "edit", "find") else self.section()

    def on_un(self, arg, values, i, said):
        self.settings()
        for k, v in self.undo.items():
            if k in self.cat:
                self.draft[k] = v
        self.say("This puts it back how it was. Save to do it.")
        return self.review()

    def ask_f(self, arg):
        return self.form("F", "", "Find a setting", "What are you looking for?", hint="Like: sprinkler, bag, vicious, hourly")

    def on_F(self, arg, values, i, said):
        return self.found(" ".join(said.split()))

    def on_p(self, arg, values, i, said):
        return self.presets()

    def on_pu(self, arg, values, i, said):
        self.settings()
        gone = self.put_all(self.kept().get(values[0]) or {})
        n = len(self.changes())
        self.say((f"⭐ **{esc(values[0])}** is ready: save to use it." if n else f"⭐ **{esc(values[0])}** is how it's set already.")
                 + (f"\n⚠️ Left out: {esc(' '.join(gone[:3]))}" if gone else ""))
        return self.review() if n else self.presets()

    def on_pd(self, arg, values, i, said):
        all_ = self.kept()
        all_.pop(values[0], None)
        self.keep(all_)
        self.say(f"Deleted the preset **{esc(values[0])}**.")
        return self.presets()

    def ask_pn(self, arg):
        """Keep the unsaved changes ("draft"), or everything in the section you're looking at."""
        sec = "" if arg == "draft" else self.sec
        return self.form("N", sec, "Keep as preset", "Name", hint="Like: Night, Boost, Pine Tree", most=40,
                         about="Keeps " + (f"everything in {title(sec)}" if sec else "your unsaved changes"))

    def on_N(self, arg, values, i, said):
        self.settings()
        name, all_ = " ".join(said.split())[:40], self.kept()
        what = {s["k"]: self.val(s["k"]) for s in self.cat.values() if s["sec"] == arg} if arg else dict(self.changes())
        if not name or not what:
            raise ValueError("Give it a name." if what else "There's nothing to keep: change something first.")
        if name not in all_ and len(all_) >= 25:
            raise ValueError("There are 25 presets already: delete one first.")
        new = name not in all_
        all_[name] = what
        self.keep(all_)
        self.say(f"⭐ {'Kept' if new else 'Replaced'} **{esc(name)}** ({many(len(what), 'setting')}).")
        return self.section(arg) if arg else self.review()

    def on_au(self, arg, values, i, said):
        return self.auto()

    def on_q(self, arg, values, i, said):
        return self.sure(arg)

    def _yes(self, cmd, arg):
        from . import autoplay
        n = next((str(j["n"]) for j in autoplay.page(self.app)["asks"] if self.ask_id(j) == arg), None)
        if n is None:
            raise ValueError("That question isn't there any more, or it changed. This is what it asks now.")
        head, body, kind = autoplay.command(self.app, cmd, n)
        self.say(f"{'✅' if kind == 'ok' else '⚠️'} **{esc(head or 'That question is gone')}**\n{esc(body)}")
        return self.auto()

    def on_ay(self, arg, values, i, said):
        return self._yes("yes", arg)

    def on_an(self, arg, values, i, said):
        return self._yes("no", arg)

    def _progress(self, what, key, value):
        from . import autoplay
        autoplay.edit(what, key, value)

    def on_ap(self, arg, values, i, said):
        self._progress("path", values[0], True)
        self.say("✅ That's your path now. Nothing to save.")
        return self.auto()

    def on_aj(self, arg, values, i, said):
        self._progress("pin", values[0], True)
        self.say("✅ It does that first now.")
        return self.auto()

    def on_ak(self, arg, values, i, said):
        self._progress("skip", values[0], True)
        self.say("✅ Skipped for 6 hours.")
        return self.auto()

    def on_ab(self, arg, values, i, said):
        return self.badges()

    def on_ba(self, arg, values, i, said):
        from . import autoplay
        b = next((b for b in autoplay.page(self.app)["badges"] if b["key"] == values[0]), None)
        if b:
            self._progress("badge", b["key"], min(b["queued"] + 1, 5 - b["tier"]))
        return self.badges()

    def on_br(self, arg, values, i, said):
        self._progress("badge", values[0], 0)
        return self.badges()

    def on_pl(self, arg, values, i, said):
        return self.planters()

    def on_pe(self, arg, values, i, said):
        from . import planters
        what, slot, born = arg.split("|")
        self.planter(slot, born)
        planters.edit(slot, what)
        self.say({"minus": "✅ 10 minutes sooner.", "plus": "✅ 10 minutes later."}.get(what, "✅ It's harvested on the next round."))
        return self.planters()

    def on_pf(self, arg, values, i, said):
        return self.sure(f"forget {arg}")

    def on_pc(self, arg, values, i, said):
        from . import planters
        planters.clear_skip()
        self.say("✅ They're tried again on the next round.")
        return self.planters()

    def on_pr(self, arg, values, i, said):
        self.switch(values[0][2:])
        return self.home()

    def on_do(self, arg, values, i, said):
        if arg not in ("done", "ss"):
            self.act(arg, i)
        return self.home()

    def on_mo(self, arg, values, i, said):
        what = values[0]
        if what in SURE and (what not in TAKES or what == "rbc" or self.bot._alive()) or what in ("claim", "autofill"):
            return self.sure(what)
        if what not in ("report", "timers", "hive", "link"):
            self.act(what, i)
        return self.home()

    def on_cl(self, arg, values, i, said):
        self.act(f"claim {values[0]}", i)
        return self.home()

    def on_ok(self, arg, values, i, said):
        kind, _, what = arg.partition(" ")
        if kind == "forget":
            from . import planters
            planters.edit(self.planter(*what.split("|"))["slot"], "clear")
            self.say("✅ Forgotten.")
            return self.planters()
        if kind in ("auto", "practice"):
            self.at = "auto"
            self.one("progress.on" if kind == "auto" else "progress.dryRun", what == "1")
            return self.auto()
        if kind == "autofill":
            return self.autofill()
        self.act(arg, i)
        return self.home()

    def autofill(self):
        """What the page's Auto-fill settings button does. It can be undone here like a save."""
        from . import app
        self.settings()
        was = {k: self.saved(k) for k in self.cat}
        got = app.Api(self.app).auto_fill_settings()
        if got.get("error"):
            raise ValueError(got["error"])
        time.sleep(1.2)  # the page fills in the gather slots and saves them half a second later
        old = {k: v for k, v in was.items() if self.saved(k) != v}
        if old:
            self.undo, self.undo_at = old, time.time()
        self.say(f"✨ Filled in: {many(len(old), 'setting')} changed. The macro uses them from its next trip." if old else "✨ Everything was set like that already.")
        return self.home()

    def act(self, what, i):
        """Does one thing in the game (or with the macro) and says how it went."""
        from . import app
        mac, api, self.soon = self.app.macro, app.Api(self.app), True
        if what == "start" and self.bot._alive() and mac.state == "paused":
            what = "resume"
        if what in ("pause", "resume"):
            if not self.bot._alive() or mac.state != ("running" if what == "pause" else "paused"):  # (it says which: a late tap never flips it back)
                return self.say("The macro is " + (mac.state if self.bot._alive() else "stopped") + " already.")
            if what == "resume" and self.resumed():
                return self.say("🔄 The macro restarts with what you saved, and your character resets.")
            mac.pause()
            return self.say("⏸️ Paused." if what == "pause" else "▶️ Carrying on.", 20)
        if what == "newhive":
            return self.later("Hive picture", api.hive_picture, then="?hive")
        if what == "snapshot":
            return self.later("Player Snapshot", api.scan_account)
        if what == "rbc":
            return self.later("Robo Bear Challenge", api.rbc_play)
        if what == "stop":
            self.again = None
        if what in ("linkstart", "linkstop"):
            self.bot.msg = int(i["id"])  # orders go by Discord's own numbers, and a click has one too
        head, body, kind, _ = self.bot.handle(f"?{what}")
        icon = "⏹️" if what == "stop" else {"ok": "✅", "warn": "⚠️", "err": "⚠️"}.get(kind, "ℹ️")
        self.say(f"{icon} **{esc(head)}**" + (f"\n{body}" if body else ""), 60)

    def later(self, what, fn, then=None):
        """A button of the page that takes a while: it says in the channel how it went. A running macro stops for it and
        carries on after, as for ?players (not after F5 or Stop)."""
        from . import app
        if app._GAME_BUSY.locked():
            raise ValueError(f"Hive Mind is busy {app._GAME_DOING[0]}. Press Stop first.")
        mac = self.app.macro
        was = self.bot._alive() and not mac.stop_ev.is_set()

        def go():
            try:
                if was:
                    mac.stop(quiet=True)
                if mac.thread:
                    mac.thread.join(30)
                r = {"error": self.bot._why_stopped()} if was and mac.cancel_ev.is_set() else fn()
            except Exception as e:
                r = {"error": str(e)}
            r = r if isinstance(r, dict) else {}
            try:
                if then and r.get("path"):
                    self.bot._say(*self.bot.handle(then))
                elif r.get("error") or r.get("msg"):
                    self.bot._say(what, str(r.get("error") or r["msg"]), "warn" if r.get("error") or not r.get("ok", True) else "info")
                else:
                    self.bot._say(f"{what}: done", "", "ok")
            except Exception as e:
                self.wrong(e)
            finally:
                self.bot._go_on(was)
        threading.Thread(target=go, daemon=True).start()
        self.say(f"⏳ **{what}** started. I'll post here in the channel when it's done.", 60)

    # ---- the message itself
    def remember(self, where):
        """Which message is the panel, kept so it goes on working after a restart."""
        from . import app
        self.msg, self.shown = where, None
        if where:
            self.app.state["panel"] = where
        else:
            self.app.state.pop("panel", None)
        try:
            app.write_json(app.SETTINGS / "state.json", self.app.state)
        except OSError:
            pass

    def _bot(self, path, payload=None, method="GET"):
        return discord._request(f"{discord.API}/channels/{path}", payload, headers={"Authorization": f"Bot {self.bot._cfg()[0]}"}, method=method)

    def patch(self, body):
        if self.msg:
            self._bot(f"{self.msg[0]}/messages/{self.msg[1]}", body, "PATCH")

    def drop(self, where):
        """The panel is another message now: the one before goes, or it would stand there and never change."""
        try:
            self._bot(f"{where[0]}/messages/{where[1]}", method="DELETE")
        except Exception:
            pass  # gone already

    def command(self):
        """?panel. (None as the title: no other answer.)"""
        mine = self.where()
        if mine and self.app.link.role == "Alt" and any(s.get("panel") == mine for s in self.app.link.here("Main")):
            return None, "", "info", None  # the main answers in this channel, and its panel has a button for this account
        failed = []

        def go():
            end = time.time() + 6
            while not self.gate.online and time.time() < end:
                time.sleep(0.2)
            try:
                self.note = ""
                self.open(self.bot._cfg()[1])
            except Exception as e:
                failed.append(e)
                if late:
                    self.wrong(e)
        late, t = [], threading.Thread(target=go, daemon=True)
        t.start()
        t.join(2)  # (no longer: a ?stop typed right after it has to be read)
        late.append(1)
        if failed:
            raise failed[0]
        return None, "", "info", None

    def open(self, chan):
        """A new panel at the bottom of the channel. The old one goes."""
        with self.lock:
            self.changes()
            old, self.used = self.msg, time.time()
            self.n = (self.n + 1) % 1000
            if not self.gate.online:
                self.say(f"⚠️ The buttons don't work right now: {self.gate.why}. The ?commands do.", 60)
            new = self._bot(f"{chan}/messages", self.body(self.home(), "ok" if self.bot._alive() else "info"), "POST")
            self.remember([str(chan), str(new["id"])])
            self.shown, self.sent = self.look(), time.time()
            if old and old != self.msg:
                self.drop(old)

    def help_row(self):
        """For ?help: a button that opens the panel."""
        return [row(self.button("🎛️ Open the control panel", "open", "", BLUE))] if self.gate.online else []

    def look(self):
        """What the home page says, without the time it was checked: to see if anything changed."""
        return json.dumps([self.home(stamp=False), self.note if time.time() < self.note_until else ""])

    def _live(self):
        """Home shows what's going on now: drawn again when something changed, every 10 s at most. Discord limits how often a
        message over an hour old can be changed (it doesn't say how often): then every 30 s. IDLE s without a tap closes it."""
        wait = 0
        while True:
            time.sleep(2)
            now = time.time()
            if not self.msg or not self.gate.online or self.closed or self.at == "closed" or 0 < wait - now < 900:
                continue
            idle = now - self.used > IDLE
            if self.at != "home" and not idle:
                continue
            old = now - (int(self.msg[1]) >> 22) / 1000 - 1420070400 > 3600  # (a message's number holds when it was sent)
            if not idle and 0 <= now - self.sent < (30 if old else 10):
                continue
            if not self.lock.acquire(blocking=False):
                continue
            try:
                if not self.msg or self.closed or self.at == "closed" or idle and now < self.used or not idle and self.at != "home":
                    continue  # (tapped just now)
                if idle:
                    at = self.at
                    try:
                        self.patch(self.body(self.away("Nobody tapped anything for 3 minutes.")))
                    except Exception:
                        self.at = at  # not closed yet: again in a moment
                        raise
                    continue
                look = self.look()
                if look != self.shown:
                    self.patch(self.body(self.home(), "ok" if self.bot._alive() else "info"))
                    self.shown, self.sent = look, time.time()
            except urllib.error.HTTPError as e:
                try:
                    said = json.loads(e.read()) or {}
                except Exception:
                    said = {}
                if e.code in (403, 404):
                    self.remember(None)  # deleted, or another bot's
                elif said.get("code") == 30046:  # changed too often for its age: a new one (when it was closing: just gone)
                    try:
                        if idle:
                            self.drop(self.msg)
                            self.remember(None)
                        else:
                            self.open(self.msg[0])
                    except Exception:
                        wait = now + 60
                else:
                    wait = now + min(600, max(30, float(said.get("retry_after") or 0)))
            except Exception:
                wait = now + 30
            finally:
                self.lock.release()

    def bye(self, why):
        """Hive Mind is closing: say so instead of leaving buttons that do nothing."""
        if self.closed:
            return  # it said so already (a restart, then the window closing)
        self.closed = True
        if not self._token():
            return  # (without a panel too: the linked account has to hear it)
        t = threading.Thread(target=self._bye, args=(why,), daemon=True)
        t.start()
        if getattr(self.bot, "map", None):  # ?map: its message says that it stopped
            from . import livemap
            livemap.bye(self.bot)
        t.join(4)

    def _bye(self, why):
        got = self.lock.acquire(timeout=2)  # (one that's being drawn goes out first, not over this)
        try:
            self.patch({"flags": NEW_STYLE, "components": [{"type": 17, "accent_color": discord.COLOURS["warn"], "components": [text(f"## 💤 {why}")]}]})
        except Exception:
            pass
        finally:
            if got:
                self.lock.release()
        try:
            self.app.link._bye()  # the linked account's Hive Mind answers ?panel from now on
        except Exception:
            pass


def walk(parts):
    """Every component in a message, also the ones inside others."""
    for p in parts or ():
        yield p
        yield from walk(p.get("components"))
        yield from walk([p[k] for k in ("accessory", "component") if isinstance(p.get(k), dict)])
