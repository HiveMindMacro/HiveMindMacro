"""Hive Mind desktop app: pywebview window, Python<->GUI bridge, macro thread, hotkeys, Discord."""
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import webview
from PIL import Image

from . import discord, vision as V, win
from .game import TO_FIELD, Broken, Game, Lost, NoRoblox, Stop

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))  # bundled files (exe) or repo
DATA = Path(sys.executable).parent if getattr(sys, "frozen", False) else BASE  # writable folder next to the exe
SETTINGS = DATA / "settings"
PROFILES = SETTINGS / "profiles"
# log lines that count toward the hourly report's stats
COUNT_LOGS = (("Fought mobs", "Bug Runs"), ("Placed ", "Planters"), ("Disconnected", "Disconnects"),
              ("Talked to", "Quest Talks"), ("Balloon emptied", "Balloons"))
RECAPTURE_TO_TEMPLATE = {"eButton": "e_button", "convert": "makehoney"}


def read_json(p, default):
    try:
        return json.loads(Path(p).read_text("utf-8"))
    except Exception:
        return default


def migrate_settings(s):
    """Hive slots used to be numbered 1-6 left to right in the GUI; they're Natro's 6-1 now (1 by the red
    cannon). Converts an older settings dict in place so it points at the same hive. Returns s."""
    if isinstance(s, dict) and s and s.get("hiveNumbering") != "natro":
        st = s.setdefault("settings", {})
        if "hiveSlot" in st:
            st["hiveSlot"] = 7 - max(1, min(6, int(st["hiveSlot"])))
        s["hiveNumbering"] = "natro"
    return s


def write_json(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2), "utf-8")
    tmp.replace(p)  # atomic, so a crash never leaves half a settings file


class Macro:
    def __init__(self, app):
        self.app = app
        self.thread = None
        self.stop_ev = threading.Event()
        self.run_ev = threading.Event()
        self.run_ev.set()
        self.state = "idle"
        self.started = None
        self.conversions = 0
        self.honey_hist = []
        self._reset_report()
        self.game = Game(self)

    # ---- helpers the Game uses
    def cfg(self, key, default=None):
        cur = self.app.settings
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def set_setting(self, key, value):
        """Change one setting from the macro side (e.g. the hive slot it had to claim) and show it in the GUI."""
        cur = self.app.settings
        *path, last = key.split(".")
        for part in path:
            cur = cur.setdefault(part, {})
        cur[last] = value
        write_json(SETTINGS / "settings.json", self.app.settings)
        self.app.js("applySettings", self.app.settings)

    def sleep(self, secs):
        end = time.time() + secs
        while True:
            if self.stop_ev.is_set():
                raise Stop()
            if not self.run_ev.is_set():  # paused: let go of keys, press them again on resume
                was = win.release_all()
                paused_at = time.time()
                self.run_ev.wait()
                end += time.time() - paused_at
                if self.stop_ev.is_set():
                    raise Stop()
                win.press_again(was)
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 0.02))

    def countdown(self, what, secs=3):
        """A short countdown in the status bar before taking over the keyboard and mouse (owner, 2026-12-08):
        time to let go of the mouse. F5/Stop during it cancels."""
        for n in range(secs, 0, -1):
            self.app.js("setStatus", f"{what} in {n}…", "running")
            self.sleep(1)

    def log(self, text, kind="info"):
        self.last_log = text
        for start, stat in COUNT_LOGS:
            if text.startswith(start):
                self.stats[stat] += 1
        if kind != "info":  # #main shows what it's doing; conversions come with the honey/pollen bar
            self.feed(text, kind, bar=text.startswith("Converted"), shot=text.startswith("Balloon emptied"))
        self.app.js("pushLog", {"text": text, "type": kind})
        with open(SETTINGS / "debug.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{kind}] {text}\n")

    def status(self, text, state=None):
        self.state = state or ("running" if self.state in ("running", "idle") else self.state)
        self.app.js("setStatus", text, self.state)
        phase = "convert" if text.startswith(("Converting", "Emptying balloon")) else \
            "gather" if text.startswith("Gathering") else "other"
        if not self.phases or self.phases[-1][1] != phase:
            self.phases.append((time.time(), phase))
        if text != getattr(self, "_last_feed", None):
            self._last_feed = text
            self.feed(text, "convert" if phase == "convert" else "info", bar=text.startswith("Converting"))

    # ---- Discord #main feed and the hourly report
    def _reset_report(self):
        self.phases = []      # [(time, gather|convert|other)]
        self.bag_hist = []    # [(time, backpack %)] from the monitor
        self.nectar = {}
        self.stats = {k: 0 for _, k in COUNT_LOGS}
        self.stats_at_report = dict(self.stats)

    def feed(self, text, kind="info", bar=False, shot=False):
        """One card in Discord #main (bot only), like Natro's main channel. bar: attach the Honey/Pollen bar;
        shot: attach a full screenshot."""
        chan = self.cfg("discord.channels.main", "")
        if not (self.cfg("discord.notify.main", True) and self.cfg("discord.botToken", "") and str(chan).isdigit()):
            return
        png = None
        try:
            if bar:
                png = self.game.bar_png()
            elif shot:
                g = self.game.refresh()
                png = V.to_png(g.shot(0, 0, g.w, g.h))
        except Exception:
            pass
        self.app.bot.feed(chan, text, kind, png)

    def report_png(self, end=None):
        """The report picture for the 60 minutes before end (default: now)."""
        from . import planters, report
        now = end or time.time()
        stats = dict(self.stats, Conversions=self.conversions)
        hour = {k: v - self.stats_at_report.get(k, 0) for k, v in stats.items()}
        return report.render({"now": now, "start": min(self.started or now, now),
                              "honey": [p for p in self.honey_hist if p[0] <= now],
                              "bag": [p for p in self.bag_hist if now - 3600 <= p[0] <= now],
                              "phases": [p for p in self.phases if p[0] <= now],
                              "nectar": self.nectar, "planters": planters.status(), "stats": stats,
                              "stats_hour": hour})

    def hourly_report(self, end):
        """Sent by the monitor on every clock hour (5:00-6:00 at 6:00) while the macro runs."""
        span = time.strftime("%H:%M", time.localtime(end - 3600)) + "-" + time.strftime("%H:%M", time.localtime(end))
        hour = [h for t, h in self.honey_hist if end - 3600 <= t <= end]
        earned = f" · {hour[-1] - hour[0]:,} honey" if len(hour) > 1 else ""
        self.notify("hourly", f"Hourly report {span}",
                    f"Runtime {(end - self.started) / 3600:.1f}h · {self.conversions} conversions{earned}",
                    png=self.report_png(end))
        self.stats_at_report = dict(self.stats, Conversions=self.conversions)

    # ---- control
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_ev.clear()
        self.run_ev.set()
        self.state = "running"
        self.started = time.time()
        self.honey_hist = []  # [(time, honey)] read by the monitor while running
        self._reset_report()
        # "every 45 min" / "every N min" count from Start; the toggle makes the first round empty it straight away
        self.last_balloon = 0 if self.cfg("settings.balloonAtStart", False) else self.started
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def pause(self):
        if self.state == "running":
            self.run_ev.clear()
            self.state = "paused"
            self.app.js("setStatus", "Paused", "paused")
            self.log("Paused", "warn")
        elif self.state == "paused":
            self.state = "running"
            self.run_ev.set()
            self.app.js("setStatus", "Resumed", "running")
            self.log("Resumed", "ok")

    def stop(self):
        self.stop_ev.set()
        self.run_ev.set()

    def notify(self, event, title, text="", kind="info", shot=False, png=None):
        n = lambda k: self.cfg(f"discord.notify.{k}", False)
        if event and not n(event):
            return
        if png is None and shot and n("screenshots"):
            try:
                g = self.game.refresh()
                png = V.to_png(g.shot(0, 0, g.w, g.h))
            except Exception:
                pass
        ping = self.cfg("discord.userId") if kind == "err" and n("pingCritical") else None
        # with a bot token: each kind of alert to its own channel; otherwise everything to the webhook
        chan = self.cfg(f"discord.channels.{ {'hourly': 'hourly', 'planters': 'planters'}.get(event, 'alerts') }", "")
        if self.cfg("discord.botToken", "") and str(chan).isdigit():
            self.app.bot.post_async(chan, title, text, kind, png, ping)
        else:
            discord.send_async(self.cfg("discord.webhookUrl", ""), title, text, kind, png, ping)

    def honey_stats(self):
        """(session honey, honey per hour) from the monitor's honey readings since Start. The rate is taken
        over the last hour (or the whole session if shorter), once there's at least a minute of data."""
        h = getattr(self, "honey_hist", [])
        if len(h) < 2:
            return None, None
        session = h[-1][1] - h[0][1]
        first = next(i for i, p in enumerate(h) if p[0] >= h[-1][0] - 3600)
        a, b = h[max(0, first - 1)], h[-1]  # the reading just before the hour window anchors it
        span = b[0] - a[0]
        rate = (b[1] - a[1]) / span * 3600 if span >= 60 else None
        return session, rate

    def save_session(self):
        """One line per session in settings/sessions.jsonl: start, end, honey gained, honey/hour, conversions."""
        session, rate = self.honey_stats()
        if not self.started:
            return
        rec = {"start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started)),
               "end": time.strftime("%Y-%m-%d %H:%M:%S"), "minutes": round((time.time() - self.started) / 60, 1),
               "honey": session, "honeyHr": rate and round(rate), "conversions": self.conversions}
        with open(SETTINGS / "sessions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def check_connection(self):
        """If Roblox is gone or shows a disconnect dialog: rejoin (private server from settings) and claim
        the hive again. Returns True if it had to reconnect."""
        from . import reconnect
        if not reconnect.disconnected(self.game):
            return False
        if not self.cfg("settings.autoReconnect", True):
            raise NoRoblox("Disconnected (auto reconnect is off)")
        self.log("Disconnected; reconnecting", "warn")
        self.notify("disconnects", "Disconnected", "Reconnecting to the server", "warn")
        if not reconnect.rejoin(self.game, self):
            raise NoRoblox("Couldn't reconnect after 5 tries")
        if not reconnect.claim_hive(self.game, self):
            raise RuntimeError("Reconnected but couldn't claim a hive")
        self.notify("disconnects", "Reconnected", "Back in the server and hive claimed", "ok")
        return True

    def quest_field(self):
        from . import quests
        try:
            return quests.gather_field(self.game, self) if quests.enabled(self) else None
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # quest reading must never stop gathering
            self.log(f"Quest log: {e}", "warn")
            return None

    def gather_interrupt(self):
        """Checked after each pattern loop: a reason to stop gathering early, or None. Quests with "Allow gather
        interrupt" stop it when a mob they still need has respawned (from the cached quest log only)."""
        from . import quests, tasks
        if not self.cfg("kill.enabled", True):
            return None
        cached = getattr(self.game, "_quests", None)
        if not cached:
            return None
        for k in quests.enabled(self):
            if not self.cfg(f"quests.{k}.interrupt", True):
                continue
            for o in cached[1].get(k, []):
                if not o["done"] and "mob" in o and o["mob"] in tasks.BUGS and tasks.mob_due(o["mob"], self):
                    return f"{o['mob'].title()} respawned for {quests.GIVERS[k][0]}'s quest"
        return None

    def run_extras(self):
        """Between gathering rounds: anything that's due (collectibles, bug runs, quests, planters)."""
        from . import tasks
        try:
            tasks.run_due(self.game, self)
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # an extra going wrong mustn't stop the macro: log it, carry on gathering
            self.log(f"Extras: {e}", "warn")
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(traceback.format_exc())

    def maybe_empty_balloon(self, after_gather):
        """Natro's balloon modes. "After gathering" also runs if it's been 45 minutes."""
        mode = self.cfg("settings.balloon", "After gathering")
        since = time.time() - getattr(self, "last_balloon", 0)
        due = (mode == "Always"
               or (mode == "After gathering" and (after_gather or since > 2700))
               or (mode == "Every N min" and since > float(self.cfg("settings.balloonMinutes", 30)) * 60))
        if due and self.game.at_hive():
            self.game.empty_balloon()
            self.last_balloon = time.time()

    def convert_or_strike(self):
        """Convert at the hive. Coming home with pollen and not getting to make honey 3 times in a row means
        detection broke (the prompt or E key looks different): stop with a message instead of gathering for
        nothing."""
        g = self.game
        bag = g.backpack()
        if g.convert():
            self.conversions += 1
            self.hive_misses = 0
            return
        if not bag:
            return
        self.hive_misses = getattr(self, "hive_misses", 0) + 1
        self.log(f"Couldn't make honey at the hive ({self.hive_misses}/3)", "warn")
        if self.hive_misses >= 3:
            self.hive_misses = 0
            raise Broken(g.diagnose_prompt())

    # ---- the loop
    def run(self):
        g = self.game
        self.hive_misses = 0
        try:
            self.countdown("Starting")
            self.log("Macro started", "ok")
            self.notify("startStop", "Macro started")
            while True:
                slots = [n for n in (1, 2, 3) if self.cfg(f"gather.slot{n}.enabled")]
                if not slots:
                    raise RuntimeError("No gather slots are enabled")
                for n in slots:
                    field = self.cfg(f"gather.slot{n}.field")
                    if field not in TO_FIELD:
                        raise RuntimeError(f"No walk path for {field} yet. Pick one of: {', '.join(TO_FIELD)}")
                    self.app.js("setActiveSlot", n)
                    try:
                        self.check_connection()
                        g.refresh()  # a resized window restarts the bar-height vote
                        g.reset()
                    except NoRoblox:
                        if self.check_connection():
                            continue
                        raise
                    self.convert_or_strike()
                    self.maybe_empty_balloon(after_gather=False)
                    self.run_extras()
                    qf = self.quest_field()
                    if qf and qf != field and qf in TO_FIELD:
                        self.log(f"Quest needs pollen from {qf}; gathering there instead of {field}", "info")
                        field = qf
                    g.goto_field(field)
                    self.log(f"Gathering {field}", "info")
                    try:
                        why = g.gather(n)
                    except Lost as e:  # the next round starts with a reset, which also converts
                        if self.check_connection():
                            continue
                        self.log(f"{e}; resetting and walking back", "warn")
                        self.notify("disconnects", "Lost while gathering", str(e), "warn", shot=True)
                        continue
                    self.log(f"Done gathering: {why}", "info")
                    self.feed(f"Done gathering: {why}", "ok", bar=True)
                    if self.cfg(f"gather.slot{n}.returnMethod", "Walk") == "Walk":
                        if not g.walk_home(field):
                            self.log("Didn't find the hive after walking back; resetting", "warn")
                            g.reset()
                    else:
                        g.reset()
                    self.convert_or_strike()
                    self.maybe_empty_balloon(after_gather=True)
        except Stop:
            self.log("Macro stopped", "warn")
            self.notify("startStop", "Macro stopped")
        except NoRoblox as e:
            self.log(str(e), "err")
            self.app.js("setStatus", str(e), "error")
            self.notify("disconnects", "Roblox not found", str(e), "err")
            self.state = "error"
        except Broken as e:
            self.log(f"Stopped: {e}", "err")
            self.notify("disconnects", "Macro stopped: needs a fix", str(e), "err", shot=True)
            self.app.js("setStatus", "Stopped: needs a fix", "error")
            self.app.js("showError", "Hive Mind stopped", str(e))
            self.state = "error"
        except Exception as e:
            self.log(f"Error: {e}", "err")
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(traceback.format_exc())
            self.notify("disconnects", "Macro error", str(e), "err", shot=True)
            self.app.js("setStatus", f"Error: {e}", "error")
            self.app.js("showError", "Hive Mind stopped because of an error",
                        f"{e}\n\nThe details are in settings/debug.log.")
            self.state = "error"
        finally:
            win.release_all()
            self.save_session()
            if self.state != "error":
                self.state = "idle"
                self.app.js("setStatus", "Stopped", "idle")


class Api:
    """Every public method here is callable from the GUI as window.pywebview.api.<name>()."""

    def __init__(self, app):
        self._app = app

    def load_settings(self):
        return self._app.settings or None

    def save_settings(self, obj):
        if isinstance(obj, dict):
            obj["hiveNumbering"] = "natro"  # the GUI only ever saves the new numbering
            self._app.settings = obj
            write_json(SETTINGS / "settings.json", obj)
            self._app.apply_hotkeys()

    def start(self):
        self._app.macro.start()

    def pause(self):
        self._app.macro.pause()

    def stop(self):
        self._app.macro.stop()

    def set_mini_mode(self, on, on_top=True, opacity=1.0):
        """Shrink to the mini panel (pinned on top if asked, see-through by `opacity`) or back to the full
        window at the size it had. Done through Win32 (win.place_window): pywebview's resize/on_top from this
        API thread froze and crashed Hive Mind."""
        hwnd = win.own_window("Hive Mind")
        if not hwnd:
            return False
        if on:
            self._full_size = getattr(self, "_full_size", None) or win.window_size(hwnd)
            win.place_window(hwnd, 380, 300, on_top=bool(on_top), anchor="topright")
            win.set_opacity(hwnd, float(opacity or 1))
        else:
            w, h = getattr(self, "_full_size", None) or (1200, 760)
            self._full_size = None
            win.set_opacity(hwnd, 1)
            win.place_window(hwnd, max(w, 900), max(h, 600), on_top=False, anchor="topright")
        return True

    def send_discord_test(self):
        s = self._app.settings.get("discord", {})
        hook = discord.send(s.get("webhookUrl", ""), "Hive Mind test", "Webhook is working.", "ok")
        bot = [self._app.bot.post(c, "Hive Mind test", f"Bot can post in #{k}.", "ok")
               for k, c in s.get("channels", {}).items() if str(c).isdigit()]
        return hook or (bool(bot) and all(bot))

    def start_recapture(self, name):
        try:
            g = Game(self._app.macro).refresh()
        except NoRoblox:
            self._app.js("pushLog", {"text": "Open Roblox first, then recapture.", "type": "err"})
            return False
        self._app.last_capture = g.shot(0, 0, g.w, g.h)
        self._app.js("showRecaptureFrame", name, V.to_jpeg_b64(self._app.last_capture, width=10 ** 6, quality=92))
        return True

    def save_template(self, name, rect):
        img = self._app.last_capture
        if img is None or not isinstance(rect, dict):
            return False
        x, y, w, h = (int(rect.get(k, 0)) for k in ("x", "y", "width", "height"))
        name = RECAPTURE_TO_TEMPLATE.get(name, name)
        # lettering is scored anywhere in a 300x75 band: trim it to the letters so a roomy box still fits
        out = V.save_user_template(name, img[y:y + h, x:x + w], trim=name in Game.LETTERING_WORDS)
        if not out:
            return False
        self._app.js("pushLog", {"text": f"Saved template {out.name}", "type": "ok"})
        return True

    def profiles(self):
        """The saved profiles and which one is active (the GUI asks on load: its own browser storage only knew
        "Default", so a new profile looked lost after a refresh)."""
        app = self._app
        PROFILES.mkdir(parents=True, exist_ok=True)
        names = {p.stem for p in PROFILES.glob("*.json")} | {app.state.get("profile", "Default")}
        return {"profiles": sorted(names), "active": app.state.get("profile", "Default")}

    def profile_action(self, action, name, data=None):
        app = self._app
        safe = lambda n: re.sub(r"[^\w .-]", "", str(n)).strip()[:40] or "Default"
        PROFILES.mkdir(parents=True, exist_ok=True)
        write_json(PROFILES / f"{app.state['profile']}.json", app.settings)  # keep the current one
        if action == "export":
            dest = app.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"hivemind-{app.state['profile']}.json")
            if dest:
                write_json(dest if isinstance(dest, str) else dest[0], app.settings)
            return None
        name = safe(name)
        if action == "rename":
            old = app.state["profile"]
            if name != old and not (PROFILES / f"{name}.json").exists():
                (PROFILES / f"{old}.json").replace(PROFILES / f"{name}.json")
                if (PROFILES / old).is_dir() and not (PROFILES / name).exists():
                    (PROFILES / old).rename(PROFILES / name)  # its snapshot, log and planter state go with it
        if action == "switch":
            app.settings = migrate_settings(read_json(PROFILES / f"{name}.json", app.settings))
        elif action == "new":
            app.settings = {}
        elif action == "import" and isinstance(data, dict):
            app.settings = migrate_settings(data)
        app.state["profile"] = name
        write_json(PROFILES / f"{name}.json", app.settings)
        write_json(SETTINGS / "settings.json", app.settings)
        write_json(SETTINGS / "state.json", app.state)
        app.js("setFooter", {"profile": name})
        return {"profiles": sorted(p.stem for p in PROFILES.glob("*.json")), "active": name,
                "settings": app.settings if action in ("switch", "import") else None}

    def run_checklist(self):
        items = []
        hwnd = win.find_roblox()
        items.append({"label": "Roblox window", "state": "ok" if hwnd else "warn",
                      "detail": "Found" if hwnd else "Open Roblox and join Bee Swarm Simulator"})
        if hwnd:
            _, _, w, h = win.client_rect(hwnd)
            items.append({"label": "Window size", "state": "ok" if w >= 800 and h >= 600 else "warn", "detail": f"{w}×{h}"})
        s = self._app.settings.get("settings", {})
        items.append({"label": "Move speed", "state": "ok" if s.get("moveSpeed") else "warn",
                      "detail": "Set your base speed (no Haste) in Settings > Movement"})
        items.append({"label": "Roblox settings", "state": "unknown",
                      "detail": "Use lowest graphics, smallest text, classic camera, keyboard movement"})
        self._app.js("setChecklist", items)

    def _cfg_from(self, settings):
        """A cfg() over a settings dict the GUI sent (unsaved edits included)."""
        def cfg(key, default=None):
            cur = settings if isinstance(settings, dict) else self._app.settings
            for part in key.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    return default
                cur = cur[part]
            return cur
        return type("Cfg", (), {"cfg": staticmethod(cfg)})()

    def optimize_slot(self, slot, settings=None):
        """Gather > slot > Optimize button: the settings for that slot's field, filled into the slot by the GUI."""
        from . import optimize
        c = self._cfg_from(settings)
        hive = optimize.hive_type(c)["type"]
        field, why = optimize.pick_field(slot, hive, int(c.cfg("settings.beeCount", 50) or 0))
        o = optimize.optimize_gather(field, c.cfg("settings.harvester", ""), hive)
        return dict(o, field=field, reason=f"{field}: {why}. {o['reason']}")

    def hive_type(self):
        from . import optimize
        return optimize.hive_type(self._app.macro)

    def planter_edit(self, slot, action):
        """Planted now buttons (clear, +10 / -10 min, ready). Returns the updated list for the cards."""
        from . import planters
        planters.edit(slot, action)
        return planters.gui_list()

    def owned_planters(self):
        from . import planters
        return sorted({k.replace(" Planter", "").replace("The ", "") for k in planters.owned_planters()})

    def _on_roblox(self, fn):
        """Run fn(game) with Roblox in front and Hive Mind minimized: screen reads are screenshots of where Roblox
        is, so a window on top of it would be read instead. Hive Mind is restored afterwards."""
        m = self._app.macro
        g = m.game.refresh()
        w = self._app.window
        # The macro's sleep() waits while it's paused. Stopped counts as paused (run_ev clear), so without this the
        # hive picture waited forever at its first sleep (2026-12-07). Stop still works: it sets stop_ev -> Stop.
        m.stop_ev.clear()
        m.run_ev.set()
        m.countdown("Starting")
        # Out of the way while the game is read (it may sit over Roblox), back afterwards. Through pywebview, not
        # ShowWindow: minimizing the window behind WebView2's back left the page blank after restoring.
        try:
            w.minimize()
        except Exception:
            pass
        win.activate(g.hwnd)
        time.sleep(0.5)
        try:
            return fn(g)
        finally:
            try:
                w.restore()
                time.sleep(0.3)
            except Exception:
                pass
            me = win.own_window("Hive Mind")
            if me:
                ww, hh = win.window_size(me)  # a tiny resize makes WebView2 repaint for sure (Win32: thread-safe)
                win.place_window(me, ww + 1, hh)
                win.place_window(me, ww, hh)
                win.activate(me)

    def amulet_advice(self):
        """Misc > Keep or replace: read the game's amulet choice screen and score both sides."""
        from . import misc
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"text": "Stop the macro first."}
        try:
            return self._on_roblox(lambda g: misc.amulet_advice(g, m))
        except Exception as e:
            return {"text": f"Couldn't read it: {e}"}

    def hive_picture(self):
        from . import misc
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first (it uses the mouse)."}
        try:
            return self._on_roblox(lambda g: misc.hive_picture(g, m))
        except Exception as e:
            win.release_all()
            return {"msg": f"Failed: {e}"}

    def hive_image(self):
        """The profile's latest hive picture as a data: URL (for the GUI), with when it was made, or None."""
        import base64
        from . import scan
        p = scan.folder() / "hive.png"
        if not p.exists():
            return None
        return {"src": "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode(),
                "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}

    def save_hive_image(self):
        """Save a copy of the hive picture where the user picks."""
        import shutil
        from . import scan
        p = scan.folder() / "hive.png"
        if not p.exists():
            return False
        dest = self._app.window.create_file_dialog(webview.FileDialog.SAVE,
                                                   save_filename=f"hive-{self._app.state.get('profile', 'Default')}.png")
        if not dest:
            return False
        shutil.copyfile(p, dest if isinstance(dest, str) else dest[0])
        return True

    def copy_hive_image(self):
        """Put the hive picture on the clipboard (paste it straight into Discord)."""
        from . import scan
        p = scan.folder() / "hive.png"
        if not p.exists():
            return False
        win.copy_image(p)
        return True

    def open_hive_folder(self):
        from . import scan
        os.startfile(scan.folder())

    def start_hatcher(self, settings=None):
        from . import misc
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"ok": False, "msg": "Stop the macro first."}
        try:
            return self._on_roblox(lambda g: misc.hatch(g, m))
        except Exception as e:
            win.release_all()
            return {"ok": False, "msg": f"Stopped: {e}"}

    def patterns(self):
        """Gather patterns (Natro .ahk files in hivemind/patterns) with a preview path for the picker."""
        from . import patterns
        return [{"name": n, "path": patterns.preview(n)} for n in patterns.names()]

    def import_pattern(self):
        """Pick a Natro pattern file (.ahk); it's test-run first, then copied in."""
        from . import patterns
        r = self._app.window.create_file_dialog(webview.FileDialog.OPEN,
                                                file_types=("Natro pattern (*.ahk)", "All files (*.*)"))
        if not r:
            return None
        src = Path(r[0] if isinstance(r, (list, tuple)) else r)
        try:
            ops = patterns.run(src.stem, "M", 3, src=src.read_text(encoding="utf-8-sig"))
            if not any(o[0] == "walk" for o in ops) and src.stem != "Stationary":
                raise ValueError("it doesn't walk anywhere")
        except Exception as e:
            self._app.js("pushLog", {"text": f"Couldn't use {src.name}: {e}", "type": "err"})
            return None
        dest = patterns.DIR / f"{re.sub(r'[^\w .-]', '', src.stem)}.ahk"
        dest.write_text(src.read_text(encoding="utf-8-sig"), encoding="utf-8")
        return {"name": dest.stem, "path": patterns.preview(dest.stem)}

    def pick_model(self):
        r = self._app.window.create_file_dialog(webview.FileDialog.OPEN, file_types=("ONNX model (*.onnx)",))
        return r[0] if r else None

    def open_dataset_folder(self):
        d = DATA / "dataset"
        d.mkdir(exist_ok=True)
        os.startfile(d)

    def scan_account(self):
        """Settings > Player Snapshot: read items, bees and quests from the game (macro must be stopped)."""
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"error": "Stop the macro before scanning (they'd both use the keyboard)."}
        from . import scan
        m.stop_ev.clear()
        m.run_ev.set()
        try:
            m.countdown("Player Snapshot")
            scan.scan(m.game.refresh(), m)
        except Exception as e:
            win.release_all()
            scan.mark_incomplete()  # stopped or failed part-way: no Auto-fill from it
            if isinstance(e, Stop):
                m.status("Player Snapshot stopped", "idle")
                return {"error": "Snapshot stopped before it finished, so it can't fill in settings. Take it again "
                                 "and let it finish."}
            import traceback
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(
                time.strftime("%Y-%m-%d %H:%M:%S ") + "Player Snapshot failed:\n" + traceback.format_exc())
            why = "Roblox isn't open (or its window wasn't found)" if "Roblox window not found" in str(e) \
                else f"{type(e).__name__}: {e}"
            return {"error": f"Snapshot failed: {why}. Details in settings/debug.log"}
        m.status("Player Snapshot done", "idle")
        summary = self.account_summary() or {}
        # Done: bring Hive Mind to the front (the popup offers to fill in settings), chime, and say so on Discord.
        hwnd = win.own_window("Hive Mind")
        if hwnd:
            win.activate(hwnd)
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        m.notify(None, "Player Snapshot done",
                 "Settings it can fill in (press Auto-fill settings in Hive Mind):\n" + "\n".join(summary.get("proposed", [])), "ok")
        return summary

    def _auto_plan(self, acc, apply=False):
        """What Auto-fill settings does with a complete snapshot: bee count, base move speed and hive slot as
        read from the game, and each enabled gather slot set up for its field, your hive colour and harvester.
        One line per setting; with apply, it's also done."""
        from . import optimize
        m, out = self._app.macro, []
        det = acc.get("detected", {})

        def put(key, val, label, why=None):
            if val in (None, 0):
                out.append(f"{label}: can't fill in ({why or 'not read'})")
                return
            old = m.cfg(key)
            if old == val:
                out.append(f"{label}: {val} (already set)")
                return
            out.append(f"{label}: {old} → {val}")
            if apply:
                m.set_setting(key, val)

        put("settings.beeCount", acc.get("beeTotal"), "Bee count")
        put("settings.moveSpeed", det.get("moveSpeed"), "Move speed", det.get("moveSpeedWhy"))
        put("settings.hiveSlot", det.get("hiveSlot"), "Hive slot", det.get("hiveSlotWhy"))
        colour = optimize.detect_hive(acc)  # from your bees, gear and amulets
        put("settings.hiveType", colour["type"], "Hive type", colour["why"])
        if "monsterRespawn" in det:
            old = m.cfg("settings.monsterRespawn")
            val = det["monsterRespawn"]
            out.append(f"Monster respawn time: -{val:g}% ({det.get('monsterRespawnWhy')})"
                       + (" (already set)" if old == val else f", was -{old or 0}%"))
            if apply and old != val:
                m.set_setting("settings.monsterRespawn", val)
        hive = colour["type"] or optimize.hive_type(m, acc)["type"]
        for n in (1, 2, 3):
            if m.cfg(f"gather.slot{n}.enabled"):
                bees = acc.get("beeTotal") or int(m.cfg("settings.beeCount", 50) or 0)
                field, _ = optimize.pick_field(n, hive, bees)
                o = dict(optimize.optimize_gather(field, m.cfg("settings.harvester", ""), hive, acc), field=field)
                out.append(f"Gather slot {n} ({field}): {o['pattern']} {o['size']}×{o['width']}, "
                           f"sprinkler {o['sprinkler']}, until {o['untilBag']}% or {o['maxMinutes']} min")
                if apply:
                    self._app.js("setOptimized", n, o)
        if apply:
            for line in out:
                m.log(f"Auto-fill settings · {line}", "info")
        return out

    def auto_fill_settings(self):
        """Settings > Player Snapshot > Auto-fill settings (also offered when a snapshot finishes)."""
        from . import scan
        acc = read_json(scan.account_file(), {})
        if not acc.get("complete"):
            return {"error": "Complete a Player Snapshot first (one that wasn't stopped early)."}
        return {"done": self._auto_plan(acc, apply=True)}

    def account_summary(self):
        from . import scan
        a = read_json(scan.account_file(), None)
        if not a:
            return None
        return {"time": a.get("time"), "items": len(a.get("items", {})), "bees": a.get("beeTotal"),
                "types": len(set(a.get("beesSeen", []))), "quests": len(a.get("quests", {})),
                "planters": a.get("planters", {}), "craftable": a.get("craftable", {}),
                "amulets": [e["name"] for e in a.get("amulets", []) if isinstance(e, dict)],
                "gear": [e["name"] for e in a.get("gear", [])], "problems": a.get("problems", []),
                "complete": bool(a.get("complete")),
                "proposed": self._auto_plan(a) if a.get("complete") else []}

    def first_run_prompt(self):
        """True once: on the first start with no complete snapshot, the GUI suggests taking one."""
        from . import scan
        st = self._app.state
        if st.get("snapshotPrompted") or read_json(scan.account_file(), {}).get("complete"):
            return False
        st["snapshotPrompted"] = True
        write_json(SETTINGS / "state.json", st)
        return True
    def open_account_log(self):
        from . import scan
        if scan.log_file().exists():
            os.startfile(scan.log_file())

    def check_update(self):
        """{installed, version, changes: [[version, notes]]} when a newer Hive Mind is out, else None."""
        import update
        try:
            installed, remote = update.check()
            return remote and {"installed": installed, "version": remote["version"],
                               "changes": update.changelog(installed, remote)}
        except Exception:
            return None  # offline or no update address: no popup

    def run_update(self):
        """Open Update.bat in its own window (it waits for this window to close, updates, starts Hive Mind
        again) and close Hive Mind."""
        self._app.macro.stop()
        win.release_all()
        # "cmd /c" inside start: a .bat started directly keeps its window open after it finishes
        subprocess.Popen(["cmd", "/c", "start", "Hive Mind update", "cmd", "/c", str(BASE / "Update.bat"), "--restart"],
                         cwd=str(BASE), creationflags=subprocess.CREATE_NO_WINDOW)
        self._app.window.destroy()

    def restart(self):
        """Start a fresh copy (which loads any code changes) and close this one."""
        self._app.macro.stop()
        win.release_all()
        subprocess.Popen([sys.executable, str(BASE / "main.py")], cwd=str(BASE),
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        self._app.window.destroy()


class App:
    def __init__(self):
        SETTINGS.mkdir(parents=True, exist_ok=True)
        self.settings = migrate_settings(read_json(SETTINGS / "settings.json", {}))
        self.state = read_json(SETTINGS / "state.json", {"profile": "Default"})
        self.window = None
        self.last_capture = None
        self.macro = Macro(self)
        self.bot = discord.Bot(self)
        self.hotkeys = win.Hotkeys()
        self.hotkeys.start()

    def js(self, fn, *args):
        if self.window:
            try:
                self.window.evaluate_js(f"window.{fn} && window.{fn}({', '.join(json.dumps(a) for a in args)})")
            except Exception:
                pass

    def apply_hotkeys(self):
        hk = self.settings.get("hotkeys", {})
        self.hotkeys.set({hk.get("start", "F3"): self.macro.start, hk.get("pause", "F4"): self.macro.pause,
                          hk.get("stop", "F5"): self.macro.stop})

    def monitor(self):
        """Pushes live data to the GUI once a second."""
        tick = 0
        while True:
            time.sleep(1)
            tick += 1
            hwnd = win.find_roblox()
            foot = {"roblox": "connected" if hwnd else "disconnected", "profile": self.state.get("profile", "Default"),
                    "discord": "error" if self.bot.state == "error" else "online"
                    if self.bot.state == "online" or self.settings.get("discord", {}).get("webhookUrl") else "off"}
            stats = {}
            if self.macro.started and self.macro.state in ("running", "paused"):
                stats["runtime"] = time.time() - self.macro.started
            if hwnd:
                try:
                    g = Game(self.macro).refresh()
                    g.oy = self.macro.game.oy
                    if g.oy is None:
                        g.oy = V.bar_top(g.shot(g.w // 2 + 30, 0, 1, 140)[:, 0]) or 21
                    foot["resolution"] = f"{g.w}×{g.h}"
                    bag = g.backpack()
                    if bag is not None:
                        stats["backpack"] = bag
                        if self.macro.state == "running":
                            # Natro's StatMonitor: the report plots the filtered bag, one point every 6 s (here the
                            # lower median of the last 6 readings), so one-off false "full" flashes stay off it.
                            win6 = getattr(self, "_bag_win", [])[-5:] + [bag]
                            self._bag_win = win6
                            if tick % 6 == 0:
                                self.macro.bag_hist.append((time.time(), sorted(win6)[(len(win6) - 1) // 2]))
                    if self.macro.state in ("running", "paused") and self.macro.started:
                        lt = time.localtime()
                        if getattr(self, "_report_hour", None) is None:
                            self._report_hour = lt.tm_hour
                        elif lt.tm_hour != self._report_hour:  # a new clock hour: report the one that just ended
                            self._report_hour = lt.tm_hour
                            end = time.time() - lt.tm_min * 60 - lt.tm_sec
                            threading.Thread(target=self.macro.hourly_report, args=(end,), daemon=True).start()
                    else:
                        self._report_hour = None
                    if self.macro.state == "running":
                        if tick % 60 == 0:
                            from . import planters
                            self.macro.nectar = planters.nectar_levels(g)
                        if tick % 120 == 0 and self.macro.phases and self.macro.phases[-1][1] == "gather":
                            self.macro.feed("Current Honey/Pollen", bar=True)
                    if tick % 3 == 0:
                        self.js("setPreviewFrame", V.to_jpeg_b64(g.shot(0, 0, g.w, g.h)), [], g.w, g.h)
                    if tick % 15 == 0 and self.macro.state in ("running", "paused"):
                        h1, h2 = g.honey(), g.honey()
                        if h1 and h1 == h2:  # two reads agree: one misread digit can't spike the stats
                            self.macro.honey_hist.append((time.time(), h1))
                            session, rate = self.macro.honey_stats()
                            stats.update(sessionHoney=session, honeyHr=rate)
                except Exception:
                    pass
            self.js("setFooter", foot)
            if tick % 30 == 1:
                try:
                    from . import tasks
                    self.js("setUpNext", tasks.upcoming(self.macro))
                    from . import planters
                    self.js("setPlanters", planters.gui_list())
                except Exception:
                    pass
            if stats:
                self.js("setStats", stats)

    def run(self):
        api = Api(self)
        self.window = webview.create_window("Hive Mind", str(BASE / "gui" / "index.html"), js_api=api,
                                            width=1200, height=760, min_size=(360, 200), background_color="#120D05")
        self.apply_hotkeys()

        def ready():
            hwnd = win.own_window("Hive Mind")
            if hwnd:
                win.set_window_icon(hwnd, BASE / "gui" / "hivemind.ico")
            threading.Thread(target=self.monitor, daemon=True).start()
            self.js("setStatus", "Ready · press F3 to start", "idle")
            self.js("setFooter", {"profile": self.state.get("profile", "Default")})
            api.run_checklist()

        self.window.events.loaded += lambda: threading.Thread(target=ready, daemon=True).start()
        webview.start(private_mode=False, storage_path=str(SETTINGS / "webview"))
        self.macro.stop()
        win.release_all()


def close_previous():
    """Only one Hive Mind at a time: end every other Python process showing a "Hive Mind" window."""
    killed = [pid for pid in win.window_pids("Hive Mind") if pid != os.getpid() and win.kill_if_python(pid)]
    if killed:
        win.release_every_key()  # an old copy may have been holding keys mid-walk


def main():
    win.set_app_id("HiveMind.BeeSwarmMacro")  # before any window exists
    close_previous()
    App().run()
