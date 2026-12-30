"""Discord: webhook notifications and a ?command bot (stdlib only). The bot polls the command channel over
Discord's REST API every few seconds, and it only obeys the user ID set in the GUI. The buttons of ?panel come in over
the live connection (gateway.py) and are handled in panel.py."""
import json
import math
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

API = "https://discord.com/api/v10"
COLOURS = {"info": 0xFFB627, "ok": 0x8FCF7A, "warn": 0xF2C14E, "err": 0xE8664F, "convert": 0xB8860B}
UA = "DiscordBot (https://github.com/hivemind-macro, 0.1)"  # Discord wants this form for bot requests


def _request(url, payload, png=None, headers=None, method="POST"):
    """JSON (or multipart with one PNG) request. Returns the parsed reply ({} if empty), or raises."""
    h = {"User-Agent": UA, **(headers or {})}
    if png:
        b = uuid.uuid4().hex
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n"
                f"{json.dumps(payload)}\r\n--{b}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"screen.png\"\r\n"
                f"Content-Type: image/png\r\n\r\n").encode() + png + f"\r\n--{b}--\r\n".encode()
        h["Content-Type"] = f"multipart/form-data; boundary={b}"
    elif payload is not None:
        body, h["Content-Type"] = json.dumps(payload).encode(), "application/json"
    else:
        body = None
    with urllib.request.urlopen(urllib.request.Request(url, body, h, method=method), timeout=10) as r:
        data = r.read()
        return json.loads(data) if data else {}


def _embed(title, text, kind, png):
    e = {"title": title, "color": COLOURS.get(kind, COLOURS["info"])}
    if isinstance(text, list):  # [(heading, text)]
        e["fields"] = [{"name": n[:256], "value": t[:1024]} for n, t in text[:25]]
    else:
        e["description"] = text[:4000]
    if png:
        e["image"] = {"url": "attachment://screen.png"}
    return e


def send(url, title, text="", kind="info", png=None, ping_user=None):
    """Post an embed (and optional PNG screenshot) to a webhook. Returns True on success."""
    if not url or not url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        return False
    payload = {"username": "Hive Mind", "embeds": [_embed(title, text, kind, png)]}
    if ping_user:
        payload["content"] = f"<@{ping_user}>"
    try:
        _request(url, payload, png)
        return True
    except Exception:
        return False


def send_async(*a, **k):
    threading.Thread(target=send, args=a, kwargs=k, daemon=True).start()


def _is_stop(e):
    from .game import Stop
    return isinstance(e, Stop)


INTENT_OFF = ("Message Content Intent is off for your bot, so Discord hides the text of your messages from it. Turn it on: "
              "discord.com/developers, your application, Bot, Message Content Intent, Save Changes. Commands work right after.")

# ?help, in groups (the page's Bot commands list has the same ones). Short lines: they have to fit a phone.
HELP = [("🎛️ Control panel", [("?panel", "buttons and menus: settings, start and stop, planters, Auto Progress")]),
        ("▶️ Macro", [("?start", "start it"), ("?pause", "pause, or carry on"), ("?stop", "stop everything at once"),
                      ("?status", "what it's doing now"), ("?map", "live map: where it is and where it goes"),
                      ("?ss", "screenshot of the game")]),
        ("📊 Reports", [("?report", "the last 60 minutes"), ("?timers", "what's ready when"),
                        ("?planters", "planters out; tries skipped ones again"), ("?hive", "your last hive picture")]),
        ("⚙️ Settings", [("?field rose", "change gather slot 1's field"),
                         ("?set gather.slot1.maxMinutes 15", "change one setting by its key (`?panel` is easier)")]),
        ("🧭 Auto Progress", [("?progress", "what it's doing and what comes next"), ("?yes 1", "say yes to its question 1"),
                              ("?no 1", "say no to its question 1")]),
        ("🌐 Server and players", [("?rejoin", "leave and rejoin; the macro carries on"), ("?lag", "fresh server: kicks everyone else first"),
                                  ("?claim s4", "claim hive slot 4 (1 is by the red cannon)"), ("?players", "who's here, with their hives"),
                                  ("?kick", "kick a player, picked from a list"), ("?ban", "ban a player, picked from a list")]),
        ("🔗 Main & alt", [("?link", "is the other account there? Also `?link on`, `off`, `main`, `alt`"),
                          ("?linkstart", "start every linked account"), ("?linkstop", "stop every linked account")]),
        ("♻️ Hive Mind", [("?restart", "close it and open it again (the macro stays stopped)"), ("?help", "this list")])]


def _dur(s):
    s = int(max(0, s))
    return f"{s // 3600}h {s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m {s % 60:02d}s"


class Bot:
    """Polls settings.discord.channelId for messages from settings.discord.userId that start with "?"."""

    def __init__(self, app, last=None):
        self.app = app
        self.last = last   # newest message id seen; None = skip whatever was sent before we started
        self.state = "off"  # off / online / error (shown in the footer)
        self.trouble, self.told = None, False  # why ?commands can't arrive, when that's known; said so in the channel
        from .panel import Panel
        self.panel = Panel(self)
        self.panel.start()
        threading.Thread(target=self._loop, daemon=True).start()

    def post(self, chan, title, text="", kind="info", png=None, ping_user=None):
        """Post an embed to a channel as the bot. Returns True on success."""
        token = self._cfg()[0]
        if not (token and str(chan).isdigit()):
            return False
        payload = {"embeds": [_embed(title, text, kind, png)]}
        if ping_user:
            payload["content"] = f"<@{ping_user}>"
        try:
            _request(f"{API}/channels/{chan}/messages", payload, png, {"Authorization": f"Bot {token}"})
            return True
        except Exception:
            return False

    def post_async(self, *a, **k):
        threading.Thread(target=self.post, args=a, kwargs=k, daemon=True).start()

    def feed(self, chan, text, kind="info", png=None):
        """Queue a card for the #main feed. One sender thread keeps under Discord's rate limit: cards that
        pile up go out together (up to 10 per message), a card with a picture goes in its own message."""
        if not hasattr(self, "_q"):
            self._q = queue.Queue(maxsize=200)
            threading.Thread(target=self._feeder, daemon=True).start()
        try:
            self._q.put_nowait((chan, time.strftime("[%H:%M:%S] ") + text, kind, png))
        except queue.Full:
            pass

    def _feeder(self):
        while True:
            items = [self._q.get()]
            time.sleep(1.2)  # let a burst collect
            while not items[-1][3] and not self._q.empty() and len(items) < 10:
                items.append(self._q.get())
            png = items[-1][3]
            embeds = [{"description": t[:4000], "color": COLOURS.get(k, COLOURS["info"])} for _, t, k, _ in items]
            if png:
                embeds[-1]["image"] = {"url": "attachment://screen.png"}
            try:
                _request(f"{API}/channels/{items[0][0]}/messages", {"embeds": embeds}, png,
                         {"Authorization": f"Bot {self._cfg()[0]}"})
            except Exception:
                time.sleep(5)

    def _cfg(self):
        d = self.app.settings.get("discord", {})
        return d.get("botToken", "").strip(), str(d.get("channelId", "")).strip(), str(d.get("userId", "")).strip()

    def check(self):
        """Can ?commands arrive? (what's wrong or None, "who in #where" it listens to). Discord sends a bot's messages fine while
        it gets everyone's without their text, or none at all."""
        token, chan, user = self._cfg()
        get = lambda path: _request(f"{API}/{path}", None, headers={"Authorization": f"Bot {token}"}, method="GET")
        if not (chan.isdigit() and user.isdigit()):
            return "Fill in your Discord user ID and the command channel ID (numbers): without them it can't take commands.", None
        step = "token"
        try:
            if not int(get("applications/@me").get("flags") or 0) & (1 << 18 | 1 << 19):
                return INTENT_OFF, None
            step = "user"
            who = get(f"users/{user}")
            if who.get("bot"):
                return f"Your Discord user ID is the ID of a bot ({who.get('username')}), and only that ID can send commands. " \
                       "Right-click your own name in Discord, then Copy User ID.", None
            step = "channel"
            where = get(f"channels/{chan}")
            if not get(f"channels/{chan}/messages?limit=1") and where.get("last_message_id"):
                return f"The bot can't see the messages in #{where.get('name')}: give it Read Message History there " \
                       "(channel settings, Permissions).", None
            return None, f"{who.get('username')} in #{where.get('name')}"
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                return None, None  # Discord is busy: says nothing about the setup
            return {"token": "Discord doesn't accept the bot token: reset it on discord.com/developers (Bot) and paste the new one.",
                    "user": "There's no Discord user with your user ID. Right-click your own name in Discord, then Copy User ID.",
                    "channel": "The bot can't open the command channel: check the command channel ID, and give the bot View Channel and "
                               "Read Message History there."}[step], None
        except Exception:
            return None, None  # offline

    def _tell(self, why):
        """Say once why commands don't arrive (or that they do again)."""
        if why and why != self.trouble:
            self.app.macro.log(f"Discord commands don't work: {why}", "err")
        self.trouble = why

    def _loop(self):
        checked = None  # the settings the check was done with
        while True:
            token, chan, user = self._cfg()
            if token and (token, chan, user) != checked:
                checked = token, chan, user
                self._tell(self.check()[0])
            if not (token and chan.isdigit() and user.isdigit()):
                self.state, self.last = "off", None
                time.sleep(3)
                continue
            try:
                self._poll(token, chan, user)
                self.state = "error" if self.trouble else "online"
                time.sleep(3)
            except urllib.error.HTTPError as e:
                self.state = "error"
                wait = 10
                if e.code == 429:
                    try:
                        wait = float(json.loads(e.read()).get("retry_after", 10)) + 0.5
                    except Exception:
                        pass
                time.sleep(wait)
            except Exception:
                self.state = "error"
                time.sleep(10)

    def _poll(self, token, chan, user):
        auth = {"Authorization": f"Bot {token}"}
        url = f"{API}/channels/{chan}/messages?limit=" + (f"20&after={self.last}" if self.last else "1")
        msgs = _request(url, None, headers=auth, method="GET")
        if self.last is None:  # first poll: remember where the channel is, don't run old commands
            self.last = msgs[0]["id"] if msgs else "0"
            return
        for m in sorted(msgs, key=lambda m: int(m["id"])):
            self.last = m["id"]
            text = (m.get("content") or "").strip()
            pending = getattr(self, "pending", None)
            if (text.isdigit() or re.fullmatch(r"[sS]\d", text)) and pending and time.time() - pending[2] < 300:
                text = f"?{pending[0]} {text}"
            if m.get("author", {}).get("id") == user:
                if text:
                    self._tell(None)
                elif m.get("type", 0) in (0, 19) and not any(
                        m.get(k) for k in ("attachments", "embeds", "sticker_items", "poll", "message_snapshots", "components")):
                    if not self.told:  # (once: answered where you wrote it)
                        self.told = True
                        self.post_async(chan, "I can't read that", INTENT_OFF, "err")
                    self._tell(INTENT_OFF)
            if m.get("author", {}).get("id") != user or not text.startswith("?"):
                continue
            self.msg = int(m["id"])
            try:
                title, body, kind, png = self.handle(text)
            except Exception as e:
                title, body, kind, png = ("Cancelled", self._why_stopped(), "warn", None) if _is_stop(e) else                     ("Command failed", str(e), "err", None)
            if title is None:
                continue  # another account's question (?yes 101): that one answers
            payload = {"embeds": [_embed(title, body, kind, png)], "message_reference": {"message_id": m["id"]},
                       "allowed_mentions": {"parse": []}}
            if isinstance(body, list):  # ?help: the panel is one tap away
                payload["components"] = self.panel.help_row()
            _request(f"{API}/channels/{chan}/messages", payload, png, auth)

    # ---- commands: each returns (title, text, kind, png or None)
    def handle(self, text):
        from . import vision as V
        from .game import TO_FIELD, Game
        mac = self.app.macro
        cmd, _, arg = text[1:].partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        if cmd in ("help", "h", "commands"):
            return "Hive Mind commands", [(head, "\n".join(f"`{c}` {d}" for c, d in cmds)) for head, cmds in HELP], "info", None
        if cmd in ("panel", "menu", "gui", "settings"):
            return self.panel.command()
        if cmd in ("ss", "screenshot"):
            # not the macro's controller: its sleep waits for as long as it's paused, and nothing more was read
            g = Game(type("Ctl", (), {"sleep": staticmethod(time.sleep)})()).refresh()
            return "Screenshot", "", "info", V.to_png(g.shot(0, 0, g.w, g.h))
        if cmd == "start":
            if mac.state in ("running", "paused") and not mac.stop_ev.is_set():
                return "Already running", "", "info", None
            if mac.start() is False:
                why = getattr(mac, "last_log", "Hive Mind is busy.")
                return "Not started", why + " (`?stop`)" * ("busy" in why), "warn", None
            return "Started", "The macro is running.", "ok", None
        if cmd == "stop":
            doing = mac.last_status if mac.state in ("running", "paused") else ""
            mac.stop(why="?stop")  # also stops a ?rejoin / ?players in progress and lets go of every key at once
            return "Stopped", (f"It was: {doing}" if doing else "Everything stopped."), "warn", None
        if cmd in ("linkstart", "linkstop"):
            lk, do = self.app.link, cmd[4:]
            if not lk.role:  # off, or no good code: nobody else hears it, but a stop still stops this one
                if do == "stop":
                    self.handle("?stop")
                return ("Only stopped this one" if do == "stop" else "Not started"), \
                    f"The link isn't working here: {lk.status()['text']}" + ("" if do == "stop" else " Use `?start` for this account."), "warn", None
            told = lk.order(do, self.msg)
            if told is None:
                return "Already done", f"This came over the link first, or a newer command did. The macro is {self.app.macro.state}.", "info", None
            title, body, kind, png = self.handle("?pause" if do == "start" and self.app.macro.state == "paused" else f"?{do}")
            return title, body + ("\nAlso sent to: " + ", ".join(f"**{u}**" for u in told) if told else
                                  "\nI haven't heard from any other linked account lately. Is Hive Mind open on it?"), kind, png
        if cmd == "pause":
            if mac.state not in ("running", "paused"):
                return "Not running", "Start it with `?start`.", "info", None
            mac.pause()
            return ("Paused" if mac.state == "paused" else "Resumed"), "", "ok", None
        if cmd == "status":
            lines = [f"State: **{mac.state}**", f"Last: {getattr(mac, 'last_log', '-')}"]
            if mac.started and mac.state in ("running", "paused"):
                lines.append(f"Runtime: {_dur(time.time() - mac.started)} · {mac.conversions} conversions")
                session, rate = mac.honey_stats()
                if session is not None:
                    lines.append(f"Honey: {session:,} this session" + (f" · {rate:,.0f}/hr" if rate else ""))
            return "Status", "\n".join(lines), "info", None
        if cmd in ("progress", "yes", "no"):
            from . import autoplay
            return (*autoplay.command(self.app, cmd, arg), None)
        if cmd == "field":
            hit = [f for f in TO_FIELD if f.lower() == arg.lower()] or [f for f in TO_FIELD if f.lower().startswith(arg.lower())]
            if not arg or len(hit) != 1:
                return "Which field?", "Pick one of: " + ", ".join(hit if len(hit) > 1 else TO_FIELD), "warn", None
            mac.set_setting("gather.slot1.field", hit[0])
            return "Field changed", f"Gather slot 1 is now **{hit[0]}** " + (
                "(used when Auto Progress is off: it picks its own fields)." if mac.cfg("progress.on", False) else "(from its next round)."), "ok", None
        if cmd == "set":
            key, _, raw = arg.partition(" ")
            if key == "link.role" and raw:  # "alt" and off -> False were saved as they are, and no role is called that
                return self.handle(f"?link {raw}")
            if not raw or mac.cfg(key) is None or isinstance(mac.cfg(key), dict) or key.startswith(("discord.", "link.code")):
                return "Can't set that", "Use `?set <existing key> <value>`, e.g. `?set gather.slot1.maxMinutes 15`.", "warn", None
            old = mac.cfg(key)
            val, page = raw, self.app.setting_info(key) or {}  # its control on the page: the choices, or the lowest and highest
            if isinstance(old, bool):
                val = {"on": True, "off": False, "true": True, "false": False, "yes": True, "no": False}.get(raw.lower(), raw)
            elif isinstance(old, str):  # ("off" was saved as False, which no choice is called: planting went on by itself)
                if page.get("options"):
                    val = next((o for o in page["options"] if o.lower() == raw.strip().lower()), None)
                    if val is None:
                        return "Can't set that", f"`{key}` is one of: " + ", ".join(page["options"][:40]) + ".", "warn", None
            else:
                try:
                    val = json.loads(raw)
                except ValueError:
                    pass
                if isinstance(old, list) and (not isinstance(val, list) or sorted(map(str, val)) != sorted(map(str, old))):
                    return "Can't set that", f"`{key}` is an order: change it in `?panel`.", "warn", None
            if isinstance(old, bool) and not isinstance(val, bool):  # "nope" counted as on
                return "Needs on or off", f"`{key}` is {'on' if old else 'off'}.", "warn", None
            if isinstance(old, (int, float)) and not isinstance(old, bool) and (
                    isinstance(val, bool) or not isinstance(val, (int, float))):
                return "Needs a number", f"`{key}` is {old}.", "warn", None
            if isinstance(val, float) and not math.isfinite(val):
                return "Needs a number", f"`{key}` is {old}.", "warn", None
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                low, high = (page[k] if isinstance(page.get(k), (int, float)) else d for k, d in (("min", val), ("max", val)))
                if not low <= val <= high or page.get("options") and str(val) not in page["options"]:
                    return "Out of range", f"`{key}` goes from {low:g} to {high:g}." if not page.get("options") else \
                        f"`{key}` is one of: " + ", ".join(page["options"]) + ".", "warn", None
            if key.startswith("gather.") and key.endswith(".field"):  # the macro stopped on "pine tree"
                val = next((f for f in TO_FIELD if f.lower() == str(val).lower()), None)
                if not val:
                    return "Which field?", "Pick one of: " + ", ".join(TO_FIELD), "warn", None
            mac.set_setting(key, val)
            return "Setting changed", f"`{key}`: {old} → {val}", "ok", None
        if cmd == "link":
            role = arg.strip().capitalize()
            if role in ("On", "Off", "Main", "Alt"):
                mac.set_setting("link.on", role != "Off")
                if role in ("Main", "Alt"):
                    mac.set_setting("link.role", role)
                s = self.app.link.status()
                return "Main & alt link", {"On": "Turned on.", "Off": "Turned off.", "Main": "This is the main now.",
                                           "Alt": "This is an alt now."}[role] + (" " + s["text"] if role != "Off" else ""), \
                    "ok" if s["state"] not in ("err", "warn") else "warn", None
            s = self.app.link_status()
            return f"Main & alt link: {mac.cfg('link.role', 'Main') if mac.cfg('link.on', False) else 'Off'}", s["text"] + ("\n" + s["gain"] if s.get("gain") else ""), \
                {"ok": "ok", "warn": "warn", "err": "err"}.get(s["state"], "info"), None
        if cmd in ("hive", "hivelist"):
            from .scan import folder
            path = folder() / "hive.png"  # misc.hive_picture saves the latest export here
            if not path.exists():
                return "No hive list yet", "Make one: `?panel`, then More, then Make a hive picture.", "warn", None
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime))
            return "Hive list", f"Exported {when}.", "info", path.read_bytes()
        if cmd == "map":
            from . import livemap
            return livemap.command(self, arg)
        if cmd == "report":
            now = time.time()
            span = time.strftime("%H:%M", time.localtime(now - 3600)) + "-" + time.strftime("%H:%M", time.localtime(now))
            return f"Report {span}", "The last 60 minutes.", "info", mac.report_png(now)
        if cmd == "timers":
            from . import planters, tasks
            now = time.time()
            lines = [f"🌱 {e['type']} in {e['field']}: " + ("ready" if e["harvest_at"] <= now else _dur(e["harvest_at"] - now))
                     for e in planters.status()]
            lines += [f"{'⏱' if t['type'] == 'collect' else '⚔'} {t['name']}: " + ("ready" if t["eta"] <= 0 else _dur(t["eta"]))
                      for t in tasks.upcoming(mac)[:12]]
            return "Timers", "\n".join(lines) or "Nothing enabled.", "info", None
        if cmd in ("planters", "planter"):
            from . import planters
            now, most = time.time(), planters.most(mac.cfg)
            out = planters.status()
            lines = [f"🌱 {e['type']} in {e['field']}: " + ("ready" if e["harvest_at"] <= now else _dur(e["harvest_at"] - now))
                     for e in out]
            skip = planters.skipped()
            planters.clear_skip()
            if skip:
                lines.append("Cleared the skip list: " + ", ".join(s["type"] for s in skip))
            empty = most - len(out)
            if mac.cfg("progress.on", False) and getattr(mac, "quest_planters", None):
                lines.append("Auto Progress plants for a quest now.")
            elif not mac.cfg("planters.enabled", False) or mac.cfg("planters.mode", "Off") == "Off":
                lines.append("Planters are turned off in Hive Mind.")
            elif empty > 0:
                lines.append(f"{empty} empty slot{'s' if empty > 1 else ''}: "
                             + ("planting on the macro's next round." if mac.state == "running" else "planted when the macro starts."))
            else:
                lines.append(f"All {most} slots are planted.")
            return "Planters", "\n".join(lines), "info", None
        if cmd == "players":
            busy = self._drive("reading the players for Discord", self._players)
            if busy:
                return busy
            return "Checking players", "Reading the player list, then walking the hives for slots and pictures. Back in a minute.", \
                "info", None
        if cmd in ("kick", "ban"):
            return self._kick(cmd, arg)
        if cmd == "restart":
            def go():
                time.sleep(2)  # this reply goes out first
                self.app.restart()
            threading.Thread(target=go, daemon=True).start()
            return "Restarting Hive Mind", "Closing and opening it again. The macro stays stopped: send `?start` when it's back.", "info", None
        if cmd == "lag":
            was = self._alive()
            busy = self._drive("restarting the server for Discord", self._rejoin, was, None, True)
            if busy:
                return busy
            why = ("Stopping the macro first; it starts again after. " if was else "") + \
                "Kicking everyone else, then leaving and rejoining once you're the only one left. I'll post here when it's done."
            return "Restarting the server", why, "info", None
        if cmd == "claim":
            m = re.fullmatch(r"[sS]?([1-6])", arg.strip())
            if not m:
                return "Which slot?", "`?claim s4` (slots 1-6, 1 = by the red cannon).", "warn", None
            was = self._alive()
            busy = self._drive("claiming a hive for Discord", self._rejoin, was, int(m.group(1)))
            if busy:
                return busy
            why = ("Stopping the macro, claiming, then starting it again. " if was else "") + "I'll post here when it's done."
            return f"Claiming hive slot {m.group(1)}", why, "info", None
        if cmd == "rejoin":
            was = self._alive()
            busy = self._drive("rejoining for Discord", self._rejoin, was)
            if busy:
                return busy
            why = ("Stopping the macro, rejoining, then starting it again. " if was else "") + "I'll post here when it's done."
            return "Rejoining", why, "info", None
        return "Unknown command", "`?help` lists them all, and `?panel` has buttons instead.", "warn", None

    def _alive(self):
        """The macro itself is running or paused. Not its state: a snapshot or a training says "running" too, and the
        command then started a macro that was stopped."""
        t = self.app.macro.thread
        return bool(t and t.is_alive())

    def _drive(self, what, fn, *args):
        """Run a command that drives the game in its own thread (so ?stop is still read), if nothing else but the macro
        is driving it (app's one lock: two at once pressed each other's keys). None, or the busy answer."""
        from . import app
        if not app._GAME_BUSY.acquire(blocking=False):
            return "Busy", f"Hive Mind is busy {app._GAME_DOING[0]}. Send `?stop` first.", "warn", None
        app._GAME_DOING[0] = what
        # a new command: an older stop doesn't apply to it. Here, before the macro is stopped for it: an F5 pressed while
        # that winds down was wiped
        self.app.macro.cancel_ev.clear()

        def go():
            try:
                fn(*args)
            finally:
                app._GAME_BUSY.release()
        threading.Thread(target=go, daemon=True).start()

    def _go_on(self, was):
        """After a command that had stopped the macro: it carries on. Stopped with F5 / ?stop meanwhile: it stays
        stopped, and the session it was in is closed properly."""
        mac = self.app.macro
        if was and not mac.cancel_ev.is_set() and mac.start(resume=True) is not False:
            return
        if was and mac.cancel_ev.is_set() and getattr(mac, "_unfinished", False):
            mac.finish()
            mac.log("Macro stopped", "warn")
            mac.notify("startStop", "Macro stopped", self._why_stopped())

    def _game(self):
        """A Game for bot commands. Its own controller: the macro's sleep() blocks while it's paused."""
        from .game import Game
        mac = self.app.macro
        from .game import Stop

        def sleep(secs):  # stops at once on F5 / Stop / ?stop, like the macro's own sleep
            end = time.time() + secs
            while True:
                if mac.cancel_ev.is_set():
                    raise Stop()
                left = end - time.time()
                if left <= 0:
                    return
                time.sleep(min(left, 0.02))
        ctl = type("BotCtl", (), {"cfg": staticmethod(mac.cfg), "log": staticmethod(mac.log),
                                  "sleep": staticmethod(sleep), "status": staticmethod(lambda *a, **k: None),
                                  "set_setting": staticmethod(mac.set_setting), "notify": staticmethod(mac.notify)})()
        return Game(ctl), ctl

    def _paused(self, fn):
        """Run fn with the macro paused (keys let go), then resume it if it was running."""
        mac = self.app.macro
        was = mac.state == "running"
        if was:
            mac.pause()
            time.sleep(0.6)
        try:
            return fn()
        finally:
            if was and mac.state == "paused":  # (?linkstart may have done it already)
                mac.pause()  # toggles back to running

    def _why_stopped(self):
        """ "Stopped with F5." (or the Stop button, or ?stop): for a Discord command that got cancelled."""
        return f"Stopped with {getattr(self.app.macro, 'stop_why', 'F5')}."

    def _say(self, title, text="", kind="info", png=None):
        token, chan, _ = self._cfg()
        _request(f"{API}/channels/{chan}/messages", {"embeds": [_embed(title, text, kind, png)]}, png,
                 {"Authorization": f"Bot {token}"})

    def _players(self):
        """?players: the Roblox menu's People list, then the hive row. Walking to the hives needs the macro
        stopped; it's started again afterwards if it was running."""
        from . import players
        mac = self.app.macro
        was = self._alive()
        try:
            if was:
                mac.stop(quiet=True)  # not a real stop: the hourly report and session carry on
                if mac.thread:
                    mac.thread.join(30)
            g, ctl = self._game()
            pngs, names = players.player_list(g, ctl)
            self.players = names
            self._remember_me(names)
            for i, png in enumerate(pngs):
                self._say(f"Players ({len(names)})" if not i else "Players (more)", "", "info", png)
            # Roblox lists you first in the People list; your own pad says Make Honey
            shots = {}
            self.slots = players.hive_owners(g, ctl, [u for u, _ in names], own=names[0][0] if names else None,
                                             shots=shots)
            self.slots_at, self.pending = time.time(), None  # numbers mean these slots now
            known = {u for u, _ in names}
            self.players = names + [(u, "") for u in self.slots.values() if u not in known]  # read off a hive only
            self._say("Hive slots", self._listing(), "info", players.slot_diagram(self.slots))
            for slot in sorted(shots):
                self._say(f"Slot {slot}: {self.slots.get(slot, '?')}", "", "info", shots[slot])
        except Exception as e:
            if _is_stop(e):
                self._say("?players cancelled", self._why_stopped(), "warn")
            else:
                self._say("?players failed", str(e), "err")
        finally:
            from . import win
            win.release_all()
            self._go_on(was)

    def _slots(self):
        """The hive slots from the last ?players walk, or {} once they're over 5 minutes old: people leave and hives
        change hands, and ?ban 3 then hit whoever had slot 3 before."""
        return getattr(self, "slots", {}) if time.time() - getattr(self, "slots_at", 0) < 300 else {}

    def _remember_me(self, names):
        """Roblox lists you first in the People list: keep your username (in settings, so it survives a
        restart) so ?kick / ?ban never target you."""
        if names and names[0][0] != self.app.macro.cfg("settings.robloxUsername", ""):
            self.app.macro.set_setting("settings.robloxUsername", names[0][0])

    def _listing(self):
        """The players for picking. Once a ?players walk has read the hive slots, each is numbered by its hive
        slot (6 = left ... 1 = by the red cannon), in slot order; players with no hive found are listed last
        with a dash. Before that, they're numbered 1, 2, 3 in People-list order."""
        people = getattr(self, "players", [])
        slots = self._slots()
        if not slots:
            return "\n".join(f"{i}. **{u}**" + (f" ({d})" if d else "") for i, (u, d) in enumerate(people, 1))
        shown = dict(people)
        lines = [f"Slot {n} · **{u}**" + (f" ({shown[u]})" if shown.get(u) else "") for n, u in sorted(slots.items())]
        lines += [f"– **{u}**" + (f" ({d})" if d else "") + " · no hive found" for u, d in people if u not in slots.values()]
        return "\n".join(lines)

    def _kick(self, cmd, arg):
        """?kick / ?ban: with no name, list the players as numbers to pick from (answer with just the number);
        with a number or a username, type /kick or /ban in the game chat. The game part runs in its own thread and
        posts its own answer: ?stop wasn't read until it was done."""
        from . import players
        slots, pending = self._slots(), getattr(self, "pending", None)
        if not arg:
            def read():
                g, ctl = self._game()
                _, names = self._paused(lambda: players.player_list(g, ctl))
                self.players = names
                self._remember_me(names)
                slots = self._slots()
                self.pending = (cmd, names, time.time(), bool(slots))
                if not names:
                    return self._say("No players found", "Couldn't read the player list.", "warn")
                self._say(f"Who should I {cmd}?", self._listing() + "\n\nReply with the number" + (
                    " (their hive slot)" if slots else "") + ", or `?" + cmd + " username`." + (
                    "" if slots else " (Send `?players` first to number them by hive slot.)"), "warn")
            return self._drive("reading the player list for Discord", self._said, f"?{cmd}", read) or \
                ("Reading the player list", "I'll post it here.", "info", None)
        names = getattr(self, "players", [])
        if re.fullmatch(r"[sS]\d", arg):
            user = slots.get(int(arg[1]))
            if not user:
                return "Nobody known in that slot", "Send `?players` to read the hive slots.", "warn", None
        elif arg.isdigit() and slots:  # numbers are hive slots once they're known
            user = slots.get(int(arg))
            if not user:
                return "Nobody in that slot", f"Pick one of: {', '.join(map(str, sorted(slots)))}.", "warn", None
        elif arg.isdigit() and getattr(self, "slots", None) and not (pending and not pending[3]):
            # numbers meant hive slots when they were listed: not the same number in the People list now
            return "That slot list is too old", "Send `?players` again: people may have moved.", "warn", None
        elif arg.isdigit():
            if not 1 <= int(arg) <= len(names):
                return "Which one?", f"Pick 1-{len(names)}, or send `?{cmd}` for a fresh list.", "warn", None
            user = names[int(arg) - 1][0]
        else:
            user = arg.lstrip("@").split()[0]
        me = self.app.macro.cfg("settings.robloxUsername", "")
        if me and user.lower() == me.lower():
            return "That's you", f"**{user}** is your own account, so I won't {cmd} it.", "warn", None
        lk = getattr(self.app, "link", None)
        mine = next((o[0] for o in list(lk.others.values()) if o[0]["user"].lower() == user.lower()), None) if cmd == "ban" and lk else None
        if mine:
            return "That's your linked account", f"**{user}** is the {mine['role'].lower()} in your link, so I won't ban it.", "warn", None
        def type_it():
            g, ctl = self._game()
            self._paused(lambda: players.kick(g, ctl, user, ban=cmd == "ban"))
            self._say(f"{'Banned' if cmd == 'ban' else 'Kicked'} {user}",
                      f"Typed `/{cmd} {user}` in the game chat." + (" `/unban` lifts it." if cmd == "ban" else ""), "ok")
        busy = self._drive(f"typing /{cmd} for Discord", self._said, f"?{cmd}", type_it)
        if busy:
            return busy
        self.pending = None
        return f"{'Banning' if cmd == 'ban' else 'Kicking'} {user}", "I'll post here when it's typed.", "info", None

    def _said(self, cmd, fn):
        """fn(), with a stop or an error reported on Discord."""
        try:
            fn()
        except Exception as e:
            from . import win
            win.release_all()
            if _is_stop(e):
                self._say(f"{cmd} cancelled", self._why_stopped(), "warn")
            else:
                self._say(f"{cmd} failed", str(e), "err")

    def _rejoin(self, was=False, slot=None, server=False):
        """?rejoin: works while the macro runs too (owner, 2026-12-09): stopped quietly like ?players (same
        session and hourly report), rejoined, then started again. slot (?claim s4): no rejoin, a reset instead, then
        the same walk as after joining, to that slot (owner, 2026-12-20). server (?lag): kick everyone else,
        leave, wait 10 s, rejoin a fresh server (players.restart_server, owner 2026-12-21)."""
        from . import reconnect
        what = "Claim" if slot else "Server restart" if server else "Rejoin"
        cmd = "?claim" if slot else "?lag" if server else "?rejoin"
        msg = ""
        mac = self.app.macro
        if was:
            mac.stop(quiet=True)
            if mac.thread:
                mac.thread.join(30)
        if not slot:
            # another server, other hives and players: an old number must not pick anyone
            self.slots, self.players, self.pending = {}, [], None
        # The bot's own controller (as ?players): its status updates don't touch the macro's state, so a stopped
        # macro stays stopped and its hourly report doesn't carry on as if it ran (owner, 2026-12-09)
        g, ctl = self._game()
        try:
            ctl.sleep(1)  # a second's buffer between the command and the rejoin (owner, 2026-12-09); F5 still stops it
            if slot:
                g.respawn(wait=8)  # no hive yet: not reset(), which waits for your hive pad. Dying + respawn ~6 s
                ok = reconnect.claim_hive(g, ctl, want=slot, fallback=False)
            elif server:
                from . import players
                with self.app.link.holding():  # a linked account that gets kicked waits for the new server
                    ok, msg = players.restart_server(g, ctl)
                mac.log(f"Server restart: {msg}", "ok" if ok else "err")
            else:
                ok = reconnect.rejoin(g, ctl) and reconnect.claim_hive(g, ctl)
        except Exception as e:
            ok = False
            from .game import Stop
            if isinstance(e, Stop):  # F5 / Stop / ?stop
                mac.log(f"{what} stopped", "warn")
                self._say(f"{cmd} cancelled", self._why_stopped(), "warn")
                return
            msg = str(e)
            mac.log(f"{what} failed: {e}", "err")
        finally:
            from . import win
            win.release_all()
            self._go_on(was)
        token, chan, _ = self._cfg()
        _request(f"{API}/channels/{chan}/messages",
                 {"embeds": [_embed("New server" if ok else "Server restart failed", msg or "See the log.",
                                    "ok" if ok else "err", None) if server else
                             _embed(f"Hive slot {slot}" if slot else "Rejoined" if ok else "Rejoin failed",
                                    (("Claimed (or it was already yours)." if ok else "Taken, or not found: see the log.")
                                     if slot else "Hive claimed." if ok else "See the log."),
                                    "ok" if ok else "err", None)]}, None, {"Authorization": f"Bot {token}"})
