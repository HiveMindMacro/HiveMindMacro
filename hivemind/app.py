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

from . import discord, link, recover, vision as V, win
from .game import TO_FIELD, Broken, Game, Lost, NoRoblox, ResetFailed, Stop

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))  # bundled files (exe) or repo
DATA = Path(sys.executable).parent if getattr(sys, "frozen", False) else BASE  # writable folder next to the exe
SETTINGS = DATA / "settings"
PROFILES = SETTINGS / "profiles"
# log lines that count toward the hourly report's stats
COUNT_LOGS = (("Fought mobs", "Bug Runs"), ("Placed ", "Planters"), ("Disconnected", "Disconnects"),
              ("Talked to", "Quest Talks"), ("Balloon emptied", "Balloons"))
RECAPTURE_TO_TEMPLATE = {"eButton": "e_button", "convert": "makehoney"}


def read_json(p, default, keep=False):
    """keep: settings, which get written over when they can't be read: a file held open by another program (antivirus, a
    sync) is tried again, and a damaged one is kept beside it as .bad."""
    for i in range(20):
        try:
            return json.loads(Path(p).read_text("utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return default
        except OSError:
            if not keep or i == 19:
                return default
            time.sleep(0.25)
        except ValueError:
            if keep and Path(p).stat().st_size:
                bad = Path(p).with_name(Path(p).name + ".bad")
                bad.write_bytes(Path(p).read_bytes())
                DAMAGED.append(bad)
            return default


DAMAGED = []  # settings files that couldn't be read: shown once the window is there


def migrate_settings(s):
    """Hive slots used to be numbered 1-6 left to right in the GUI; they're Natro's 6-1 now (1 by the red
    cannon). Converts an older settings dict in place so it points at the same hive. Returns s."""
    if not isinstance(s, dict):
        return {}
    for k in [k for k in ("settings", "gather", "vision", "planters", "progress", "link", "quests", "boost", "collect", "kill", "misc",
                          "discord", "whatnext", "rbc", "hotkeys") if k in s and not isinstance(s[k], dict)]:
        del s[k]  # (a damaged or hand-made file: the page fills in its defaults)
    if s and s.get("hiveNumbering") != "natro":
        st = s.setdefault("settings", {})
        try:
            if "hiveSlot" in st:
                st["hiveSlot"] = 7 - max(1, min(6, int(st["hiveSlot"])))
        except (TypeError, ValueError):
            del st["hiveSlot"]
        s["hiveNumbering"] = "natro"
    link = s.get("link") if isinstance(s, dict) else None
    if link is None and isinstance(s, dict):
        s.pop("link", None)  # (null: nothing could be set in it)
    if isinstance(link, dict) and "on" not in link:  # its own switch since 1.0.21; "Off" used to be a role
        link["on"] = link.get("role") in ("Main", "Alt")
        if not link["on"]:
            link["role"] = "Main"
    for slot in ((s.get("gather") or {}).values() if isinstance(s, dict) else ()):
        if isinstance(slot, dict) and slot.get("returnMethod") == "Rejoin":
            slot["returnMethod"] = "Reset"  # the choice is gone: it only ever reset
    return s


_WRITING, _STARTING = threading.Lock(), threading.Lock()


def cant_start():
    """(what's wrong, what to do, "display" when Windows' display settings fix it) if Hive Mind can't work on this PC as it is
    now, else None. Start is refused until it's fixed (owner, 2026-12-25)."""
    import platform
    from . import paddle
    scale = win.display_scale(win.find_roblox())
    if scale != 100:  # (Natro asks for the same)
        return (f"Windows' display scale is {scale}%",
                "Hive Mind needs 100%: at any other scale the game's text, buttons and buffs have another size and it misreads "
                "them. Set Scale to 100% in Windows' display settings (on the screen Roblox is on), restart Roblox, then "
                "press Start again.", "display")
    # (the package doesn't exist for other processors: requirements.txt skips it there, and Windows reads the text)
    if platform.machine() == "AMD64" and not paddle.load():
        (BASE / ".venv" / "ai_ok.txt").unlink(missing_ok=True)  # HiveMind.bat looks again, and repairs it
        return ("The AI reader can't start",
                "Close Hive Mind and open it with HiveMind.bat: that finds what's missing and installs it. If it still doesn't "
                f"work after that, download Hive Mind again.\n\n({paddle._s.get('why')})", "")
    return None


def write_json(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with _WRITING:  # the page, the macro, the bot and the link all save, and shared one .tmp
        tmp.write_text(json.dumps(obj, indent=2), "utf-8")
        for left in range(9, -1, -1):
            try:
                return tmp.replace(p)  # atomic, so a crash never leaves half a settings file
            except PermissionError:  # someone is reading it right now
                if not left:
                    raise
                time.sleep(0.02)


# Dashboard "where the time goes": the first matching status start decides the kind (others: "Other")
SPLIT = [("Gathering", ("Gathering",)), ("Converting", ("Converting", "Emptying balloon")),
         ("Travel", ("Walking", "Cannon", "Resetting", "Reconnecting", "Flying")),
         ("Planters", ("Planter",)), ("Bugs & bosses", ("Bug run", "Fighting", "Looting", "Coconut Crab", "King Beetle",
                                                         "Tunnel Bear", "Stump Snail", "Commando", "Mondo")),
         ("Collecting", ("Collecting", "Waiting for"))]


def split_kind(text):
    return next((k for k, starts in SPLIT if text.startswith(starts)), "Other")



def _skipped():
    from . import planters
    try:
        return planters.skipped()
    except Exception:
        return []

class Macro:
    _menu_t = 0.0  # when to look for an open Windows menu again

    def __init__(self, app):
        self.app = app
        self.thread = None
        self.stop_ev = threading.Event()
        # Set by a real stop (F5, Stop, ?stop), never by a quiet one: Discord commands that run outside the macro
        # (?rejoin, ?players) watch it, so F5 stops them at once too (owner, 2026-12-09)
        self.cancel_ev = threading.Event()
        self.rec_stop = threading.Event()  # Vision > Record menus runs while this is clear; any stop sets it
        self.rec_stop.set()
        self.run_ev = threading.Event()
        self.run_ev.set()
        self.state = "idle"
        self.quiet = False
        self.recovering = None  # started by itself after an error (recover.py): "look" at the connection first, or "rejoin"
        self.beesmas_asked = {}  # {Beesmas machine: when it last stopped a gather}
        self._unfinished = False  # a quiet stop left the session open: start(resume=True) or finish() ends that
        self.paused_total = 0.0  # seconds spent paused so far (Game.clock leaves them out)
        self.last_status = ""
        self.problems = []  # [(time, text, warn|err)]: the last warnings and errors, for the Dashboard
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
        return default if cur is None else cur  # None: a number box was emptied, float(None) stopped the macro

    def set_setting(self, key, value):
        """Change one setting from the macro side (e.g. the hive slot it had to claim) and show it in the GUI."""
        self.set_settings({key: value})

    def set_settings(self, new):
        """Several at once ({key: value}, the Discord panel), saved as the page saves them."""
        for key, value in new.items():
            cur = self.app.settings
            *path, last = key.split(".")
            for part in path:
                if not isinstance(cur.get(part), dict):
                    cur[part] = {}
                cur = cur[part]
            cur[last] = value
        self.app.js("applySettings", self.app.settings)  # (first: a page that isn't told saves the old value again)
        write_json(SETTINGS / "settings.json", self.app.settings)
        if any(k.startswith("hotkeys.") for k in new):
            self.app.apply_hotkeys()
        if any(k.startswith("settings.window.") for k in new):
            self.app.apply_window()
        if any(k.startswith("settings.startup.") for k in new):
            self.app.sync_startup()

    def sleep(self, secs):
        end = time.time() + float(secs)  # (float: with a 32-bit number the sum is rounded to 128 s)
        while True:
            if self.stop_ev.is_set():
                raise Stop()
            if not self.run_ev.is_set():  # paused: let go of keys, press them again on resume
                was = win.release_all()
                paused_at = time.time()
                self.run_ev.wait()
                gone = time.time() - paused_at
                end += gone
                self.paused_total += gone
                self.game.moved = True  # you may have walked it somewhere
                if self.stop_ev.is_set():
                    raise Stop()
                if was:  # resumed from another window: the keys and the held click would go there
                    self.game.to_front()
                win.press_again(was)
            if time.time() >= self._menu_t:
                # only while the macro or one of the buttons drives the game: the monitor sleeps here too, also with the macro off
                t = getattr(self, "thread", None)
                if threading.current_thread() is t if t and t.is_alive() else _GAME_BUSY.locked():
                    self._menu_t = time.time() + 1
                    if win.windows_menu():
                        self.close_windows_menu()
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 0.02))

    def close_windows_menu(self):
        """The Windows menu opened over the game (owner, 2026-12-27): Roblox in front closes it, else Esc. Held keys are let
        go first and pressed again in the game."""
        was = win.release_all()
        win.let_go()
        self.game.to_front()
        if win.windows_menu():
            win.tap("esc")
            time.sleep(0.3)
            self.game.to_front()
        win.press_again(was)
        if win.windows_menu():
            self._menu_t = time.time() + 30
            self.log("The Windows menu is open over the game and doesn't close", "warn")
        else:
            self.log("Closed the Windows menu", "info")

    def countdown(self, what, secs=3):
        """A short countdown in the status bar before taking over the keyboard and mouse (owner, 2026-12-08):
        time to let go of the mouse. F5/Stop during it cancels."""
        for n in range(secs, 0, -1):
            self.app.js("setStatus", f"{what} in {n}…", "running")
            self.sleep(1)

    def log(self, text, kind="info"):
        self.last_log = text
        if kind in ("warn", "err") and not text.startswith(("Paused", "Resumed")):
            self.problems = (self.problems + [(time.time(), text, kind)])[-12:]
        for start, stat in COUNT_LOGS:
            if text.startswith(start):
                self.stats[stat] += 1
        if kind != "info":  # #main shows what it's doing; conversions come with the honey/pollen bar
            self.feed(text, kind, bar=text.startswith("Converted"), shot=text.startswith("Balloon emptied"))
        self.app.js("pushLog", {"text": text, "type": kind})
        with open(SETTINGS / "debug.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{kind}] {text}\n")

    def status(self, text, state=None):
        now = time.time()
        if self.state == "running":
            self._count_split()
        if self.state != "paused":  # (after F4 the macro goes on until its next sleep: that's still paused time)
            self._split_at = now
        self.last_status = text
        self.state = state or ("running" if self.state in ("running", "idle") else self.state)
        self.app.js("setStatus", text, self.state)
        phase = "convert" if text.startswith(("Converting", "Emptying balloon")) else \
            "gather" if text.startswith("Gathering") else "other"
        if self.state == "paused":
            self._paused_phase = phase
        elif not self.phases or self.phases[-1][1] != phase:
            self.phases.append((time.time(), phase))
        if text != getattr(self, "_last_feed", None):
            self._last_feed = text
            self.feed(text, "convert" if phase == "convert" else "info", bar=text.startswith("Converting"))

    def _count_split(self):
        """Count the time since the last status for what it was; nothing counts from here until _split_at is set."""
        if getattr(self, "_split_at", None):
            k = split_kind(self.last_status)
            self.split[k] = self.split.get(k, 0) + time.time() - self._split_at
        self._split_at = None

    # ---- Discord #main feed and the hourly report
    def _reset_report(self):
        self.phases = []      # [(time, gather|convert|other)]
        self.split, self._split_at = {}, None  # Dashboard time split, seconds by kind (split_kind)
        self.bag_hist = []    # [(time, backpack %)] from the monitor
        self.fills = []       # gather trips for the fill diagnosis (record_fill)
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
        if not end and not (self.thread and self.thread.is_alive()):
            now = getattr(self, "ended", None) or now  # stopped: the last run's end, not hours of "gathering" since
        stats = dict(self.stats, Conversions=self.conversions)
        hour = {k: v - self.stats_at_report.get(k, 0) for k, v in stats.items()}
        return report.render({"now": now, "start": min(self.started or now, now),
                              "honey": [p for p in self.honey_hist if p[0] <= now],
                              "bag": [p for p in self.bag_hist if now - 3600 <= p[0] <= now],
                              "phases": [p for p in self.phases if p[0] <= now],
                              "nectar": self.nectar, "planters": planters.status(), "stats": stats,
                              "stats_hour": hour})

    def record_fill(self, slot, field, t0, why, helped=None):
        """One gather trip for the fill diagnosis (optimize.fill_diagnosis): only trips that ended on a full bag
        or the time limit count (quests/interrupts don't). Kept in settings/fills.jsonl for What Next?."""
        full = str(why).startswith("Backpack")
        if not full and "minutes up" not in str(why):
            return
        t = {"time": round(time.time()), "profile": self.app.state.get("profile", "Default"), "field": field, "min": round((time.time() - t0) / 60, 2), "full": full,
             "until": int(self.cfg(f"gather.slot{slot}.untilBag", 95) or 95),
             "max": float(self.cfg(f"gather.slot{slot}.maxMinutes", 15) or 15)}
        if helped is not None:  # main & alt link: what the main did in the field meanwhile, "" = it wasn't there
            t["helped"] = helped
        self.fills.append(t)
        try:
            with (SETTINGS / "fills.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(t) + "\n")
        except OSError:
            pass

    def fill_text(self, a, b):
        """The fill diagnosis line and the convert share for the hour between times a and b ("" when unknown)."""
        from . import optimize, report
        d = optimize.fill_diagnosis([t for t in self.fills if a <= t["time"] <= b])
        out = ("\nFill: " + d["text"]) if d else ""
        tot = report.phase_totals(self.phases, a, b)
        busy = tot.get("gather", 0) + tot.get("convert", 0)
        if busy > 600 and tot.get("convert", 0) / busy > 0.33:
            out += (f"\nConverting took {tot['convert'] / busy:.0%} of gather+convert time (guides: under ~25-33%):"
                    " more convert (Diamond Bees, convert boosts) or fill less often.")
        return out

    def hourly_report(self, end):
        """Sent by the monitor on every clock hour (5:00-6:00 at 6:00) while the macro runs."""
        span = time.strftime("%H:%M", time.localtime(end - 3600)) + "-" + time.strftime("%H:%M", time.localtime(end))
        hour = [h for t, h in self.honey_hist if end - 3600 <= t <= end]
        earned = f" · {hour[-1] - hour[0]:,} honey" if len(hour) > 1 else ""
        from . import pickups
        got = pickups.summary(end - 3600, end)
        gain = sorted(((k, n) for k, n in got.items() if n > 0), key=lambda kv: -kv[1])[:12]
        used = sorted(((k, -n) for k, n in got.items() if n < 0), key=lambda kv: -kv[1])[:12]
        picked = (("\nPicked up: " + ", ".join(f"{n:,} {k}" for k, n in gain) if gain else "")
                  + ("\nUsed or lost: " + ", ".join(f"{n:,} {k}" for k, n in used) if used else ""))
        self.notify("hourly", f"Hourly report {span}",
                    f"Runtime {(end - self.started) / 3600:.1f}h · {self.conversions} conversions{earned}{picked}"
                    + self.fill_text(end - 3600, end),
                    png=self.report_png(end))
        self.stats_at_report = dict(self.stats, Conversions=self.conversions)

    # ---- control
    def start(self, resume=False):
        """resume: carry on the session a quiet stop paused (a Discord command that needed the macro stopped):
        same start time, honey readings and hourly-report data, so the report doesn't see a stop.
        False when it can't: something else (a button, a Discord command) is driving the game. (resume: the command
        that calls it still holds the lock.)"""
        with _STARTING:  # the link and a Discord command can both wait here for the same old thread
            return self._start(resume)

    def _start(self, resume):
        if self.thread and self.thread.is_alive():
            if not self.stop_ev.is_set() or self.thread is threading.current_thread():
                return True
            self.cancel_ev.clear()
            self.thread.join(10)  # stopped a moment ago and still ending: "?stop, ?start" left it stopped
            if self.cancel_ev.is_set():  # stopped once more while waiting
                return False
            if self.thread.is_alive():
                self.log("Still stopping; try again in a moment", "warn")
                return False
        if not resume and _GAME_BUSY.locked():
            msg = f"Hive Mind is busy {_GAME_DOING[0]}. Press Stop first to start the macro."
            self.log(msg, "warn")
            self.app.js("toast", msg, "err")
            return False
        why = None if resume else cant_start()
        if why:
            self.log(f"Not started: {why[0]}. {why[1]}", "err")
            self.app.js("showBlock", *why)
            me = win.own_window("Hive Mind")
            if me:  # F3 is pressed in the game: bring the reason to the front
                win.activate(me)
            return False
        self.quest_planters, self.progress_mobs = None, set()  # (another profile's, maybe: Auto Progress finds out again)
        self.rec_stop.set()  # a Record menus still running ends when the macro takes over
        self.stop_ev.clear()
        if not resume:
            self.cancel_ev.clear()
        elif self.cancel_ev.is_set():  # F5 or Stop just now, while a Discord command starts the macro again: it was wiped here
            self.stop_ev.set()
            return False
        self.run_ev.set()
        self.state = "running"
        self.quiet = self._unfinished = False
        self.resumed = bool(resume and self.started)
        if not self.resumed:
            lk = getattr(self.app, "link", None)
            if lk:  # the last run's field: the other one went there first
                lk.mine = {"phase": "home", "field": None, "slot": {}}
            self.told_idle = False
            self.started = time.time()
            self.conversions = 0
            self.quest_since = None
            self.honey_hist = []  # [(time, honey)] read by the monitor while running
            self._reset_report()
            # "every 45 min" / "every N min" count from Start; the toggle makes the first round empty it at once
            self.last_balloon = 0 if self.cfg("settings.balloonAtStart", False) else self.started
        rec = getattr(self.app, "recovery", None)
        if rec:
            rec.begin(fresh=not resume and not self.recovering)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        return True

    def pause(self):
        if self.state == "running":
            self.run_ev.clear()
            self._count_split()  # the pause itself counts for nothing
            self._paused_phase = self.phases[-1][1] if self.phases else "other"
            self.phases.append((time.time(), "other"))
            self.state = "paused"
            self.app.js("setStatus", "Paused", "paused")
            self.log("Paused", "warn")
        elif self.state == "paused":
            panel = getattr(getattr(self.app, "bot", None), "panel", None)
            if panel and panel.resumed():  # settings saved in the Discord panel meanwhile: it starts again with those
                return
            self._split_at = time.time()
            self.phases.append((self._split_at, getattr(self, "_paused_phase", "other")))
            self.state = "running"
            self.run_ev.set()
            self.app.js("setStatus", "Resumed", "running")
            self.log("Resumed", "ok")

    def stop(self, quiet=False, why="F5"):
        """quiet: a short stop for a Discord command (?players...), not a real one: no "Macro stopped" alert,
        no session line, and start(resume=True) carries on the same session and hourly report.
        why: what stopped it (the F5 hotkey calls this with no arguments), for "?rejoin cancelled with F5"."""
        self.quiet = quiet
        if not quiet:
            self.stop_why = why
            self.cancel_ev.set()  # (first: _start looks at it after it has cleared stop_ev)
        self.rec_stop.set()  # Record menus too: F5 stops everything
        self.stop_ev.set()
        self.run_ev.set()
        if not quiet:
            win.release_all()  # let go of every key now, not when the running step notices the stop

    def notify(self, event, title, text="", kind="info", shot=False, png=None):
        n = lambda k: self.cfg(f"discord.notify.{k}", False)
        if event and not n(event):
            return
        if png is None and shot and n("screenshots"):
            try:  # restore=False: popping a minimized Roblox up waits on a pause, on whatever thread asks
                g = self.game.refresh(restore=False)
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

    def dash(self, live=None):
        """Everything the Dashboard's cards show (sent every 5 s): planters out and nectar, this session's numbers
        and pickups, where the time went, and the last warnings and errors."""
        from . import planters, pickups
        now = time.time()
        live = self.state in ("running", "paused") if live is None else live  # True: this run's numbers as it ends
        icons = self._planter_icons()
        if not live:  # not running: the last run, as saved when it ended (also after Hive Mind restarts)
            saved = read_json(SETTINGS / "last_session.json", None)
            if saved:
                try:
                    saved["planters"] = planters.gui_list()  # planters keep growing: always current
                except Exception:
                    pass
                return dict(saved, live=False, icons=icons, nectar=getattr(self, "nectar", None) or saved.get("nectar", {}),
                            plSkip=_skipped(), problems=saved.get("problems", []) or
                            [{"t": t, "text": x, "kind": k} for t, x, k in self.problems][::-1])
        split = dict(getattr(self, "split", {}))
        if live and getattr(self, "_split_at", None):  # the task going on right now counts too
            k = split_kind(self.last_status)
            split[k] = split.get(k, 0) + now - self._split_at
        session, rate = self.honey_stats()
        try:
            plist = planters.gui_list()
        except Exception:
            plist = []
        try:
            picked = pickups.summary(self.started) if self.started else {}
        except Exception:
            picked = {}
        end = now if live else (getattr(self, "ended", None) or now)
        d = {"live": live, "runtime": (end - self.started) if self.started else 0, "ended": None if live else end,
                "conversions": self.conversions, "session": session, "rate": rate,
                "picked": picked, "planters": plist, "nectar": getattr(self, "nectar", {}) or {},
                "split": split, "problems": [{"t": t, "text": x, "kind": k} for t, x, k in self.problems][::-1],
                "icons": icons, "plSkip": _skipped()}
        if live and now - getattr(self, "_dash_saved", 0) > 30:  # kept every 30 s too, in case Hive Mind closes
            self._dash_saved = now
            self._keep_dash(d)
        return d

    def _planter_icons(self):
        """{planter type: picture data URL} for the Dashboard's planter cards (read once each)."""
        from . import planters, whatnext
        import base64
        cache = self.__dict__.setdefault("_pl_icons", {})
        try:
            for e in planters.status():
                t = e.get("type")
                if t and t not in cache:
                    f = whatnext._icon_file(f"{t} Planter")
                    cache[t] = "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode() if f else ""
        except Exception:
            pass
        return cache

    def _keep_dash(self, d=None):
        """Save the Dashboard's session numbers to settings/last_session.json (shown when nothing is running)."""
        try:
            d = d or self.dash(live=True)  # (the state is already idle or error then: it saved the run before again)
            d = dict(d, live=False, ended=d.get("ended") or getattr(self, "ended", None) or time.time(), icons={})
            (SETTINGS / "last_session.json").write_text(json.dumps(d), encoding="utf-8")
        except Exception:
            pass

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
               "honey": session, "honeyHr": rate and round(rate), "conversions": self.conversions,
               "profile": self.app.state.get("profile", "Default")}
        with open(SETTINGS / "sessions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def finish(self):
        """The session is over: its line in sessions.jsonl and the Dashboard's last run. Called when a run ends, or by a
        Discord command that had stopped the macro quietly and was then stopped itself (F5 during ?rejoin lost it)."""
        self._unfinished = False
        self.save_session()
        self.ended = time.time()
        self._keep_dash()  # the Dashboard shows this run until the next one (also after a restart)
        if self.honey_hist:
            from . import scan
            scan.last_honey(self.app, self.honey_hist[-1][1])

    def _claim(self, what):
        """In the server again: claim a hive. One walk along the hives can miss (still loading, a player in the way),
        and that ended the run: 3 walks, then one more rejoin, then it gives up."""
        from . import reconnect
        g = self.game
        g.at_home, g.at = False, None
        for again in (False, True):
            for n in range(3):
                if n:
                    g.respawn(wait=8)  # back at the spawn (not reset(): that waits for a hive pad)
                if reconnect.claim_hive(g, self):
                    return
            if again or not reconnect.rejoin(g, self):
                break
        raise NoHive(f"{what} but couldn't claim a hive")

    def daily_rejoin(self):
        """Settings > Reconnect > Daily rejoin: is it 24 hours since the last join Hive Mind did, and since Start (you
        may have joined by hand)?"""
        from . import tasks
        return (self.cfg("settings.rejoinDaily", False)
                and time.time() - max(tasks.last("rejoin"), self.started or time.time()) >= 86400)

    def check_connection(self):
        """If Roblox is gone or shows a disconnect dialog: rejoin (private server from settings) and claim
        the hive again. Returns True if it had to reconnect."""
        from . import reconnect
        if not reconnect.disconnected(self.game):
            if not self.daily_rejoin():
                return False
            self.log("Daily rejoin: leaving and joining again", "info")
            if not reconnect.rejoin(self.game, self):
                raise NoRoblox("Couldn't rejoin after 5 tries")
            self._claim("Rejoined")
            return True
        if not self.cfg("settings.autoReconnect", True):
            raise NoRoblox("Disconnected (auto reconnect is off)")
        lk = getattr(self.app, "link", None)
        if lk:  # kicked by the other account's ?lag: not back in before the old server has closed
            lk.wait_hold(self)
        self.log("Disconnected; reconnecting", "warn")
        self.notify("disconnects", "Disconnected", "Reconnecting to the server", "warn")
        if not reconnect.rejoin(self.game, self):
            raise NoRoblox("Couldn't reconnect after 5 tries")
        self._claim("Reconnected")
        self.notify("disconnects", "Reconnected", "Back in the server and hive claimed", "ok")
        return True

    def quest_field(self, own=""):
        from . import quests
        self.game.quest_goo = 0
        try:
            return quests.gather_field(self.game, self, own) if quests.enabled(self) else None
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # quest reading must never stop gathering
            self.log(f"Quest log: {e}", "warn")
            return None

    def quest_petals(self, field):
        from . import quests
        try:
            return quests.wants_petals(self.game, self, field)
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # quest reading must never stop gathering
            self.log(f"Quest log: {e}", "warn")
            return False

    def boosted_field(self, own):
        """Boost > "Gather in boosted field": the boosted field to gather in instead of `own`, or None."""
        if not self.cfg("boost.gatherBoosted", False):
            return None
        from . import optimize, tasks
        try:
            # by the timer for a booster it pressed itself (an icon can be missed), and any other boost by its icon
            fields = [f for b in tasks.BOOST_FIELDS.values() for f in b if tasks.boost_left(f)]
            fields += [f for f in tasks.boosted_now(self.game) if f not in fields]
            f = fields and tasks.pick_boosted(fields, own, optimize.hive_type(self)["type"],
                                              int(self.cfg("settings.beeCount", 50) or 0))
            return f or None
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # reading the buffs must never stop gathering
            self.log(f"Boosted field: {e}", "warn")
            return None

    def tell(self, phase, field=None, slot=None, boost=None):
        """Main & alt link: what we're doing now, for the other account."""
        lk = getattr(self.app, "link", None)
        if lk and (phase == "home" or self._linked()):  # (home always: else it says it's in a field it left long ago)
            lk.say(phase, field, slot, boost)

    def gather_in(self, n, field, minutes=None, petals=False):
        """Gather slot n's trip, in `field`. Not the slot's own field (a boosted one, or a quest's): with the settings
        of another enabled slot that has it, else that field's best known pattern and sprinkler spot (what Optimize
        picks), with slot n's bag and time limits. They used to keep slot n's, made for another field. minutes: go
        home by then (the boost runs out). petals: a quest wants bloom petals from here: Bloom training's sweep from
        the middle, going for every bloom in view (game.chase_bloom); Pine Tree keeps Zephyr."""
        from .rbc import _Ctl
        slot = self.trip_slot(n, field, petals)
        self.tell("gather", field)
        if slot is None:
            if not minutes:
                return self.game.gather(n)
            slot = dict(self.cfg(f"gather.slot{n}") or {})
        if minutes:
            slot["maxMinutes"] = round(min(float(slot.get("maxMinutes") or 15), minutes), 1)
        self.game.ctl = _Ctl(self, slot, self.gather_interrupt, name="field")
        try:
            return self.game.gather("field")
        finally:
            self.game.ctl = self

    def trip_slot(self, n, field, petals=False):
        """The gather settings for slot n's trip to `field` (see gather_in), None when they're slot n's own."""
        from . import optimize
        from .game import EDGE_ANCHOR
        from .textcap import bloom_slot
        own = self.cfg(f"gather.slot{n}") or {}
        if petals:
            slot = optimize.optimize_gather(field, self.cfg("settings.harvester", ""), optimize.hive_type(self)["type"]) \
                if field in EDGE_ANCHOR else bloom_slot(field)
            slot.update(field=field, chaseBlooms=True, topDown=True, untilBag=own.get("untilBag", 95),
                        maxMinutes=own.get("maxMinutes", 15))
        elif field != own.get("field"):
            same = next((s for k in (1, 2, 3) if (s := self.cfg(f"gather.slot{k}") or {}).get("enabled")
                         and s.get("field") == field), None)
            slot = dict(same) if same else dict(
                optimize.optimize_gather(field, self.cfg("settings.harvester", ""), optimize.hive_type(self)["type"]),
                field=field, untilBag=own.get("untilBag", 95), maxMinutes=own.get("maxMinutes", 15))
        else:
            return None
        return slot

    # ---- main & alt link: helping the other account (link.py; owner, 2026-12-23: the main helps the alt; 2026-12-24:
    # or the alt follows the main)
    def _other(self):
        lk = self.app.link
        p = lk.partner  # (once: the link's own thread can drop it any moment)
        return "leading alt" if p and p["lead"] else "main" if lk.role == "Alt" else "alt"

    def help_slot(self, want):
        """How the main gathers next to the alt (or the other way round): at its sprinkler spot with its pattern. Two sprinklers on
        different spots would pull both drift corrections to the wrong one (a Supreme Saturator looks like any other).
        It never goes for blooms or duped tokens: those are the alt's."""
        from . import optimize
        from .game import EDGE_ANCHOR
        from .textcap import bloom_slot
        field, theirs = want["field"], dict(want["slot"])
        if theirs.pop("petals", False) and field not in EDGE_ANCHOR:
            slot = bloom_slot(field)
        else:
            slot = optimize.optimize_gather(field, self.cfg("settings.harvester", ""), optimize.hive_type(self)["type"])
            slot.update(theirs)
        if str(slot["pattern"]).startswith("Zephyr"):
            slot["pattern"] = "Zephyr"
        if self.app.link.role == "Main" and self.cfg("link.mainDoes", "Gather") == "Stand still":
            slot.update(pattern="Stationary", ops=None)
            if field in EDGE_ANCHOR:  # the look-down view its start spot is found with; re-aligned every 20 s, not every 2
                slot.update(topDown=True, cameraTurns=0, ops=[("wait", 20, "")])
        slot.update(field=field, untilBag=self.cfg("gather.slot1.untilBag", 95) or 95, maxMinutes=60)
        return slot

    def help_check(self, field):
        """Between pattern loops while helping: a reason to go home, or None."""
        g, who = self.game, self._other()
        want = self.app.link.wanted() if self._linked() else None  # (switched off in the meantime)
        if want and self.app.link.shower() and self._shower_new():
            return "the main summoned a meteor shower"
        if not want:
            return f"the {who} doesn't need help any more, stopped, or is busy with something else"
        if want["field"] and want["field"] != field:
            return f"the {who} is off to {want['field']}"
        if want["phase"] == "home" and (g.backpack() or 0) >= 40:
            return f"the {who} is at the hive, so it's a good time to convert"
        key = str(self.cfg("link.item", "Off"))
        every = max(1.0, float(self.cfg("link.itemMinutes", 5) or 5)) * 60
        # (in Robo Bear the alt is in the main's next field before the main: "going" there counts too)
        if (key.isdigit() and (want["phase"] == "gather" or want["robo"] and want["phase"] == "going")
                and time.time() - getattr(self, "help_item", 0) >= every):
            self.help_item = time.time()
            g.tap(key)
            self.log(f"Used hotbar slot {key} for the {who}", "info")
        return None

    def stay_awake(self, every=600):
        """A main that only helps, with nobody to help: Roblox disconnects you after 20 minutes without any input, so the
        camera turns once and back now and then."""
        if time.time() - getattr(self, "awake_at", 0) >= every:
            self.awake_at = time.time()
            g = self.game.refresh()
            g.focus()
            g.tap(".")
            g.tap(",")

    def help_trip(self):
        """The main's round while the alt needs it (or the alt's while it follows the main): to its field, sprinkler
        down, gather until the bag is full or it goes elsewhere. False when there's nobody to help (then: a normal round).
        It walks home instead of resetting: dying takes your sprinkler away (wiki), walking leaves it there watering the
        alt's flowers. For the same reason no errands but planters."""
        lk = getattr(self.app, "link", None)
        want = lk.wanted() if lk else None
        was, self.helping = getattr(self, "helping", False), bool(want)
        who = self._other() if lk else ""
        if not want:
            if was:
                self.log(f"The {who} doesn't need help now; back to the normal macro", "info")
            return False
        g = self.game
        if not was:
            self.log(f"Helping the {who}{' ' + want['user'] if want['user'] else ''}", "ok")
        g.refresh()
        if not g.at_home:
            g.reset()
        self.convert_or_strike()
        self.maybe_empty_balloon(after_gather=False)  # not after every trip: that's 2-4 minutes away from the alt
        if self.cfg("link.planters", True) and not want["robo"]:  # (a round is 5 minutes: no time for planters)
            self.run_extras(planters_only=True)
        end = g.clock() + 45  # (longer: it's on a quest or a mob; it's helped as soon as it names a field, see gather_interrupt)
        while (want := lk.wanted()) and not want["field"]:  # it has only just started: it says where before it leaves
            if g.clock() > end:
                return False
            self.status(f"Waiting for the {who} to pick a field")
            self.sleep(1)
        if not want:
            return True  # (the next round finds out what to do)
        field = want["field"]
        self.tell("going", field, want["slot"])  # (with the leader's own slot: other alts may follow this one)
        try:
            g.goto_field(field)
            want = lk.wanted() or want  # the same field with other settings by now, maybe
            slot = self.help_slot(want if want["field"] == field else dict(want, field=field, slot={}))
            self.log(f"Helping the {who} in {field}", "info")
            self.tell("gather", field)
            from .rbc import _Ctl
            g.ctl = _Ctl(self, slot, lambda: self.help_check(field), name="help")
            try:
                why = g.gather("help")
            finally:
                g.ctl = self
        finally:
            self.tell("home")
        self.log(f"Done helping: {why}", "info")
        self.feed(f"Done helping: {why}", "ok", bar=True)
        if not g.walk_home(field):
            self.log("Didn't find the hive after walking back; resetting", "warn")
            g.reset()
        return True

    # ---- meteor showers (meteor.py; owner, 2026-12-24)
    def _shower_new(self):
        """The main's shower is one this alt hasn't been to."""
        return self.app.link.shower() != getattr(self, "shower_done", 0)

    def shower_trip(self):
        """The alt's round when the main has just summoned a meteor shower: catch meteors with it, in another field when
        there's one (what an alt catches also collects pollen for the summoner; wiki). False: there's none."""
        lk = getattr(self.app, "link", None)
        began = lk.shower() if lk else 0
        if not began or not self._shower_new() or not self._linked():
            return False
        self.shower_done = began
        if self.cfg("settings.glider", "Glider") == "None":
            self.log("Meteor shower: needs a Parachute or Glider to catch meteors", "warn")
            return False
        from . import meteor
        self.log("The main summoned a meteor shower: helping to catch the meteors", "ok")
        began += (lk.main() or {}).get("off", 0)  # (on our clock)
        self._chase_meteors(lambda: meteor.chase(self.game, self, began, other=lambda: (lk.main() or {}).get("field")))
        return True

    def summon_shower(self, field):
        """The main's field is boosted: summon the Mythic Meteor Shower if that's switched on, ready, and the alt is
        there; then catch meteors until it's over, in the boosted field when it's one of the shower's. True if it did."""
        from . import meteor, tasks
        lk = getattr(self.app, "link", None)
        if (not lk or lk.role != "Main" or not self.cfg("link.meteors", False) or not lk.alive()
                or not tasks.due("meteor", meteor.COOLDOWN) or 0 < tasks.boost_left(field) < meteor.SHOWER + 60):
            return False
        if self.cfg("settings.glider", "Glider") == "None":
            self.log("Meteor shower: needs a Parachute or Glider to get to the summoner", "warn")
            return False
        if not tasks.collect(self.game, self, "meteor"):
            return False
        lk.meteor = began = int(time.time())
        lk.say("going", field, boost=tasks.boost_left(field))  # sends it now
        self._chase_meteors(lambda: meteor.chase(self.game, self, began, first=field))
        return True

    def _chase_meteors(self, chase):
        g = self.game
        try:
            n = chase()
            self.log(f"Meteor shower over: caught {n}", "ok" if n else "info")
            self.feed(f"Meteor shower over: caught {n}", "ok", bar=True)
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # never the end of the macro
            self.log(f"Meteor shower: {e}", "warn")
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(traceback.format_exc())
        finally:
            win.release_all()
            self.tell("home")  # or the main stayed in the shower's last field during all our next errands
        g.reset()
        self.convert_or_strike()

    def hotbar(self, where, field=None):
        """Boosts > Hotbar and Glitter. Called while the game is being played: "Gather start" (once a trip, standing in the
        field), "Gathering" (every 5 s), "At hive" (making honey), "Attacking". Only from the thread that drives the
        game, so a key never lands in the middle of a menu or a chat message. As in Natro, slot 1 is the sprinkler's, and
        a trip for a quest uses nothing meant for gathering. Times are kept in timers.json: a restart uses nothing twice."""
        from . import tasks
        gathering = where in ("Gathering", "Gather start")
        for n in range(2, 8):
            want = self.cfg(f"boost.slot{n}.use", "Off")
            if want not in ("Always", where) or (want != "Always" and gathering and getattr(self, "on_quest", False)):
                continue
            if tasks.due(f"hotbar{n}", max(5.0, float(self.cfg(f"boost.slot{n}.cooldown", 30) or 0))):
                tasks.mark(f"hotbar{n}")
                self.game.tap(str(n))
                self.log(f"Used hotbar slot {n} ({want.lower()})", "info")
        key = str(self.cfg("boost.glitterSlot", "7"))
        if (gathering and field and self.cfg("boost.glitterField", False) and key in tuple("234567")
                and tasks.due("glitter", 905)  # its own cooldown is 15 minutes
                and (tasks.boost_left(field) or where == "Gather start" and field in tasks.boosted_now(self.game))):
            tasks.mark("glitter")
            self.game.tap(key)
            self.log(f"Used Glitter (hotbar slot {key}) in {field}, which is boosted", "ok")

    def _my_turn(self):
        """A main on Auto Progress takes turns: a trip to help the alt, then a job of its own (the alt nearly always needs it)."""
        return bool(self.cfg("progress.on", False)) and getattr(self, "helped", False)

    def _linked(self):
        """The link counts now: always, but with Auto Progress on only when that may use it."""
        return not self.cfg("progress.on", False) or bool(self.cfg("progress.useLink", False))

    def gather_interrupt(self):
        """Checked after each pattern loop: a reason to stop gathering early, or None. Quests with "Allow gather
        interrupt" stop it when a mob they still need has respawned (from the cached quest log only)."""
        from . import quests, tasks
        lk = getattr(self.app, "link", None)
        if lk and self._linked() and lk.shower() and self._shower_new():
            return "the main summoned a meteor shower"
        if lk and self._linked() and not self._my_turn() and (lk.wanted() or {}).get("field"):  # (not before it knows where: help_trip waits for that)
            return f"the {self._other()} needs the main in its field" if lk.role == "Main" else f"following the {self._other()} to its field"
        if tasks.mondo_due(self):
            return "Mondo Chick is up"
        if tasks.vicious_due(self.game, self):
            return tasks.NIGHT
        if self.cfg("collect.enabled", True):
            for name, key in tasks.COLLECT_KEY.items():  # Beesmas machines with "Allow gather interrupt"
                own = "collect.beesmasInterrupt." + key.rsplit(".", 1)[-1]
                # (once in 15 minutes each: a trip that never got to it mustn't stop every gather)
                if (self.cfg(own, False) and self.cfg(key, False) and tasks.due(name, tasks.COLLECT[name][1])
                        and time.time() - self.beesmas_asked.get(name, 0) >= 900):
                    self.beesmas_asked[name] = time.time()
                    return f"{tasks.COLLECT[name][0]} is ready"
        if getattr(self, "goo", None):  # a goo quest
            from . import autoplay
            autoplay.drop_goo(self)
        if self.cfg("progress.on", False):  # Auto Progress picks the mobs itself
            m = next((m for m in getattr(self, "progress_mobs", ()) if tasks.mob_due(m, self)), None)
            return f"{m.title()} respawned for a quest" if m else None
        cached = getattr(self.game, "_quests", None)  # quest mobs are killed even with the Kill tab off (Natro)
        if not cached:
            return None
        for k in quests.enabled(self):
            if not self.cfg(f"quests.{k}.interrupt", True):
                continue
            for o in cached[1].get(k, []):
                if not o["done"] and "mob" in o and o["mob"] in tasks.BUGS and tasks.mob_due(o["mob"], self):
                    return f"{o['mob'].title()} respawned for {quests.questbook.giver_name(k)}'s quest"
        return None

    def run_extras(self, planters_only=False):
        """Between gathering rounds: anything that's due (collectibles, bug runs, quests, planters)."""
        from . import planters, tasks
        try:
            (planters if planters_only else tasks).run_due(self.game, self)
        except (Stop, NoRoblox):
            raise
        except Exception as e:  # an extra going wrong mustn't stop the macro: log it, carry on gathering
            self.log(f"Extras: {e}", "warn")
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(traceback.format_exc())
            self.check_connection()  # often why it went wrong: rejoin now, not after 5 more failed resets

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
            self.rejoin_or_stop(g.diagnose_prompt())

    def rejoin_or_stop(self, why):
        """Something keeps going wrong at the hive (no Make Honey 3 times, no hive pad after 5 resets): rejoin the game and claim the hive again, then carry on (owner,
        2026-12-18: it used to stop, and nothing rejoined after the disconnect that followed). A third time within an
        hour it really stops: then it needs a look."""
        from . import reconnect
        now = time.time()
        self.rejoins = [t for t in getattr(self, "rejoins", []) if now - t < 3600] + [now]
        if len(self.rejoins) > 2 or not self.cfg("settings.autoReconnect", True):
            raise Broken(why)
        self.log(f"{why} Rejoining the game to fix it ({len(self.rejoins)} of 2 this hour)", "warn")
        self.notify("disconnects", "Rejoining", f"{why} Rejoining the game.", "warn", shot=True)
        if not reconnect.rejoin(self.game, self):
            raise NoRoblox("Couldn't rejoin after 5 tries")
        self._claim("Rejoined")
        self.game.refresh()
        self.notify("disconnects", "Rejoined", "Back in the server and hive claimed", "ok")

    # ---- the loop
    def _round(self, n, field):
        """One gather slot's round: reset, convert, errands, gather, back to the hive."""
        from . import chain, tasks
        g = self.game
        g.refresh()  # a resized window restarts the bar-height vote
        # just walked home: a cannon route goes from there (from_hive); or still on the pad since the last reset
        if not g.at_home and not (chain.on(g) and not g.moved and g.on_pad()):
            g.reset()
        self.convert_or_strike()
        self.maybe_empty_balloon(after_gather=False)
        self.run_extras()
        minutes, own = None, field
        bf = self.boosted_field(field)  # before quests, as Natro does: a boost only lasts 15 minutes
        if bf and self.summon_shower(bf):
            bf = self.boosted_field(field)  # 3-4 minutes later
        limit = float(self.cfg("quests.maxMinutes", 15) or 0) * 60
        since = getattr(self, "quest_since", None)  # start of the quest trips since the last normal one
        left = limit - (g.clock() - since) if limit and since is not None else limit
        if limit and since is not None and left < 60 and not bf:  # petals barely fill the bag or the balloon (owner 2026-12-23: 40 min of them)
            self.log(f"{(g.clock() - since) / 60:.0f} min on quests: one trip in {field} for the balloon, then back to the "
                     "quest", "info")
            qf = None
        else:
            qf = None if bf else self.quest_field(field)
        if bf and bf != field:
            left = tasks.boost_left(bf)
            minutes = max(1, left / 60) if left else None
            self.log(f"{bf} is boosted" + (f" for {left / 60:.0f} more min" if left else "")
                     + f"; gathering there instead of {field}", "info")
            field = bf
        elif qf and qf != field and qf in TO_FIELD:
            self.log(f"Quest needs pollen from {qf}; gathering there instead of {field}", "info")
            field = qf
        petals = bool(qf) and qf == field and self.quest_petals(field)
        on_quest = petals or bool(qf) and qf == field and field != own  # your own field's pollen fills the balloon too
        self.on_quest = on_quest  # (hotbar)
        if on_quest and since is None:
            self.quest_since = g.clock()
        if on_quest and limit and left < 60 * float(self.cfg(f"gather.slot{n}.maxMinutes", 15) or 15):
            minutes = left / 60
        # said before leaving, so a linked main gets there about as soon as you do
        self.tell("going", field, {"petals": True} if petals else self.trip_slot(n, field) or self.cfg(f"gather.slot{n}"),
                  (tasks.boost_left(field) or 300) if bf else 0)  # (300: boosted, but not by a booster Hive Mind pressed)
        if qf == field and getattr(g, "quest_goo", 0):  # (autoplay.drop_goo)
            self.goo = {"left": g.quest_goo, "t": 0}
        try:
            g.goto_field(field)
            self.log(f"Gathering {field}" + (" for bloom petals" if petals else ""), "info")
            t_gather = g.clock()
            why = self.gather_in(n, field, minutes, petals)
        finally:
            self.goo = None
            self.tell("home")
        if not minutes:  # a trip cut short by the end of a boost says nothing about your bag
            secs = g.clock() - t_gather
            self.record_fill(n, field, time.time() - secs, why, self.app.link.trip_help(secs) if hasattr(self.app, "link") else None)
        self.log(f"Done gathering: {why}", "info")
        if not on_quest:
            self.quest_since = None
        self.come_home(n, field, why)

    def come_home(self, n, field, why):
        """The end of a gathering trip that ended because of `why`: back to the hive, convert, balloon."""
        from . import tasks
        g = self.game
        self.feed(f"Done gathering: {why}", "ok", bar=True)
        night = why == tasks.NIGHT
        if night:  # straight from the field: it only lasts about 2.5 minutes
            try:
                tasks.vicious_hunt(g, self)
            except (Stop, NoRoblox):
                raise
            except Exception as e:
                self.log(f"Vicious Bee: {e}", "warn")
            g.reset()
        elif self.cfg(f"gather.slot{n}.returnMethod", "Walk") == "Walk":
            if not g.walk_home(field):
                self.log("Didn't find the hive after walking back; resetting", "warn")
                g.reset()
        else:
            g.reset()
        self.convert_or_strike()
        self.maybe_empty_balloon(after_gather=not night and not why.startswith("Mondo"))

    def run(self):
        g = self.game
        self.hive_misses = 0
        again, self.recovering = self.recovering, None
        going, failed = bool(again), None  # going: an error from here on starts it again (not what Start itself runs into)
        g.at_home, g.at, g.moved = False, None, True  # you may have moved since the last run: the first trip starts with a reset
        try:
            self.app.apply_pin()  # off the game before it's read
            self.countdown("Starting")
            if again and not self.check_connection() and again == "rejoin":
                self.rejoin_or_stop("It had stopped with an error.")
            g.refresh()
            g.oy, g._bar_t = None, 0  # measure the Pollen bar again: Stop and Start clears a wrong reading
            g.bar_votes.clear()
            g.check_layout()
            if getattr(self, "resumed", False):
                self.log("Back after the Discord command", "info")
            else:
                self.log("Macro started", "ok")
                self.log(f"Hive slot {self.cfg('settings.hiveSlot', 3)}, move speed {self.cfg('settings.moveSpeed', 28)}", "info")
                self.notify("startStop", "Macro started")
                from . import scan
                g.offset()
                # (no Pollen bar: disconnected or still loading, so there's no hotbar to look at)
                if g.oy is not None and scan.check_sprinkler_slot(g, self) != 1:
                    self.app.js("toast", self.last_log, "err")
            while True:
                going = False  # (no slot on, an unknown field: starting again doesn't help)
                slots = [n for n in (1, 2, 3) if self.cfg(f"gather.slot{n}.enabled")]
                lk = getattr(self.app, "link", None)
                helper = bool(lk and lk.role)  # (also an alt: who it follows can be stopped, or not heard yet)
                if self.cfg("progress.on", False):  # Auto Progress: its own jobs instead of the gather slots
                    slots, helper = [0], helper and self._linked()
                if not slots and not helper:
                    raise RuntimeError("No gather slots are enabled")
                for n in slots or [None]:  # (None: a main that only helps)
                    field = self.cfg(f"gather.slot{n}.field")
                    if n and field not in TO_FIELD:  # (0: Auto Progress)
                        raise RuntimeError(f"No walk path for {field} yet. Pick one of: {', '.join(TO_FIELD)}")
                    self.app.js("setActiveSlot", n or 1)
                    going = True
                    self.check_connection()
                    # A disconnect, a Roblox crash or a lost hive pad anywhere in the round (errands, walking, resetting)
                    # used to end the run for the night: only the round's first step and the gather were covered.
                    try:
                        turn = self._my_turn()
                        if self.shower_trip():
                            continue
                        if (n != 0 or helper) and not turn and self.help_trip():
                            self.helped = lk.role == "Main"
                            continue
                        if n == 0:
                            from . import autoplay
                            try:
                                autoplay.step(self)  # (its turn lasts until the job is done)
                            finally:
                                self.helped = False
                        elif n:
                            self._round(n, field)
                        else:
                            if not getattr(self, "told_idle", False):
                                self.told_idle = True
                                self.log("No gather slot is on: only gathering where another linked account needs it", "warn")
                            self.status(f"Waiting for the {self._other()}")
                            self.stay_awake()
                            self.sleep(5)
                    except Lost as e:  # the next round starts with a reset, which also converts
                        g.at_home, g.at, g.moved = False, None, True
                        if not self.check_connection():
                            self.log(f"{e}; resetting and walking back", "warn")
                            self.notify("disconnects", "Lost while gathering", str(e), "warn", shot=True)
                    except (NoRoblox, RuntimeError) as e:
                        win.release_all()
                        g.at_home, g.at, g.moved = False, None, True
                        if self.check_connection():
                            continue
                        if not isinstance(e, ResetFailed):
                            raise
                        self.rejoin_or_stop(f"{e}.")
        except Stop:
            if getattr(self, "quiet", False):
                self.log("Paused for a Discord command", "info")
            else:  # say what it was in the middle of (owner: report the most recent thing)
                doing = getattr(self, "last_status", "")
                self.log("Macro stopped" + (f" while: {doing}" if doing else ""), "warn")
                self.notify("startStop", "Macro stopped", f"It was: {doing}" if doing else "")
        except NoRoblox as e:
            failed = e
            self.log(str(e), "err")
            self.app.js("setStatus", str(e), "error")
            self.notify("disconnects", "Roblox not found", str(e), "err")
            self.state = "error"
        except Broken as e:
            failed = e
            self.log(f"Stopped: {e}", "err")
            self.notify("disconnects", "Macro stopped: needs a fix", str(e), "err", shot=True)
            self.app.js("setStatus", "Stopped: needs a fix", "error")
            self.app.js("showError", "Hive Mind stopped", str(e))
            self.state = "error"
        except Exception as e:
            failed = e
            self.log(f"Error: {e}", "err")
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(traceback.format_exc())
            self.notify("disconnects", "Macro error", str(e), "err", shot=True)
            self.app.js("setStatus", f"Error: {e}", "error")
            self.app.js("showError", "Hive Mind stopped because of an error",
                        f"{e}\n\nThe details are in settings/debug.log.")
            self.state = "error"
        finally:
            win.release_all()
            self._count_split()
            self.phases.append((time.time(), "other"))  # not "gathering" for as long as it stays stopped
            if self.quiet:
                self._unfinished = True
            else:
                self.finish()
            if self.state != "error":
                self.state = "idle"
                self.app.js("setStatus", "Stopped", "idle")
            rec = getattr(self.app, "recovery", None)
            if rec:
                recover.end()
                if failed and going and not self.quiet and not self.stop_ev.is_set():
                    rec.after(failed, rejoin=isinstance(failed, (NoRoblox, Broken, NoHive)))


class NoHive(RuntimeError):
    """In the server, but no hive could be claimed."""


_GAME_BUSY = threading.Lock()  # one game-driving button at a time (they all use the mouse and keys)
_GAME_DOING = [""]


def _one_at_a_time(what):
    """For the buttons that drive the game: if another one is already running, say so instead of starting."""
    def wrap(fn):
        def run(self, *a, **k):
            if not _GAME_BUSY.acquire(blocking=False):
                msg = f"Hive Mind is busy {_GAME_DOING[0]}; try again when it's done."
                return {"ok": False, "error": msg, "msg": msg, "text": msg}
            _GAME_DOING[0] = what
            try:
                return fn(self, *a, **k)
            finally:
                _GAME_BUSY.release()
        return run
    return wrap


class Api:
    """Every public method here is callable from the GUI as window.pywebview.api.<name>()."""

    def __init__(self, app):
        self._app = app

    def load_settings(self):
        return self._app.settings or None

    def save_settings(self, obj):
        if isinstance(obj, dict):
            obj["hiveNumbering"] = "natro"  # the GUI only ever saves the new numbering
            # no control on the page holds your username, so every save dropped it and ?kick could pick yourself
            me = (self._app.settings.get("settings") or {}).get("robloxUsername")
            if me:
                obj.setdefault("settings", {}).setdefault("robloxUsername", me)
            self._app.settings = obj
            write_json(SETTINGS / "settings.json", obj)
            self._app.apply_hotkeys()
            self._app.apply_window()
            self._app.sync_startup()

    def start(self):
        self._app.macro.start()

    def pause(self):
        self._app.macro.pause()

    def stop(self):
        self._app.macro.stop(why="the Stop button")

    def set_mini_mode(self, on, on_top=True, opacity=1.0):
        """Shrink to the mini panel (pinned on top if asked, see-through by `opacity`) or back to the full
        window at the size it had. Done through Win32 (win.place_window): pywebview's resize/on_top from this
        API thread froze and crashed Hive Mind."""
        hwnd = win.own_window("Hive Mind")
        if not hwnd:
            return False
        self._app.mini = bool(on)
        if on:
            self._full_size = getattr(self, "_full_size", None) or win.window_size(hwnd)
            win.place_window(hwnd, 380, 300, on_top=bool(on_top), anchor="topright")
            win.set_opacity(hwnd, float(opacity or 1))
        else:
            w, h = getattr(self, "_full_size", None) or (1200, 760)
            self._full_size = None
            win.place_window(hwnd, max(w, 900), max(h, 600), anchor="topright")
            self._app.apply_window()
        return True

    def send_discord_test(self):
        """{ok, failed: [names]}: everything that's filled in is tried, and one that fails isn't hidden by the others."""
        s, tried = self._app.settings.get("discord", {}), {}
        if s.get("webhookUrl"):
            tried["the webhook"] = discord.send(s["webhookUrl"], "Hive Mind test", "Webhook is working.", "ok")
        if s.get("botToken"):
            for k, c in dict(s.get("channels") or {}, commands=s.get("channelId")).items():
                if str(c or "").isdigit():
                    tried[f"#{k}"] = self._app.bot.post(c, "Hive Mind test", f"Bot can post in #{k}.", "ok")
        failed = [k for k, ok in tried.items() if not ok]
        # sending worked on the owner's laptop while no ?command ever arrived (2026-12-29): receiving is tried too
        why, listens = self._app.bot.check() if s.get("botToken") else (None, None)
        return {"ok": bool(tried) and not failed, "failed": failed, "commands": why, "listens": listens}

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
        """switch, new (starts as a copy of what's set now), dup, import, rename, export. {error} when it can't."""
        app = self._app
        m = app.macro
        if action in ("switch", "new", "dup", "import") and (m.thread and m.thread.is_alive() or _GAME_BUSY.locked()):
            # a planter round would save this account's planters into the other profile
            return {"error": "Stop the macro first, then change profile."}
        safe = lambda n: re.sub(r"[^\w .-]", "", str(n)).strip()[:40] or "Default"
        PROFILES.mkdir(parents=True, exist_ok=True)
        if action in ("new", "dup", "import", "rename"):  # Windows sees "Alt" and "alt" as the same file
            mine = app.state["profile"].casefold() if action == "rename" else None
            taken = {n.casefold() for n in self.profiles()["profiles"]} - {mine}
            if safe(name).casefold() in taken:
                return {"error": f"There's already a profile called {safe(name)}. Pick another name."}
        write_json(PROFILES / f"{app.state['profile']}.json", app.settings)  # keep the current one
        if action == "export":
            dest = app.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"hivemind-{app.state['profile']}.json")
            if dest:
                write_json(dest if isinstance(dest, str) else dest[0], app.settings)
            return None
        name = safe(name)
        if action == "rename":
            old = app.state["profile"]
            if name != old:
                (PROFILES / f"{old}.json").replace(PROFILES / f"{name}.json")
                if (PROFILES / old).is_dir():
                    (PROFILES / old).rename(PROFILES / name)  # its snapshot, log and planter state go with it
                for last in (app.state.get("lastHoney"), app.state.get("leadAt")):
                    if isinstance(last, dict) and old in last:
                        last[name] = last.pop(old)
        if action == "switch":
            fresh = read_json(PROFILES / f"{name}.json", None, keep=True)
            if not isinstance(fresh, dict) and (PROFILES / f"{name}.json").exists():  # (else this account's token and name go in there)
                return {"error": f"The settings of {name} can't be read. A copy was kept in settings\\profiles\\{name}.json.bad"}
            app.settings = migrate_settings(app.settings if fresh is None else fresh)
        elif action == "new":  # (it used to be blank here while the page went on showing the old settings)
            app.settings = json.loads(json.dumps(app.settings))
            app.settings.get("settings", {}).pop("robloxUsername", None)  # each profile is its own account
        elif action == "import" and isinstance(data, dict):
            app.settings = migrate_settings(data)
            (app.settings.get("settings") or {}).pop("robloxUsername", None)
        app.state["profile"] = name
        if action != "rename":
            m.honey_hist = []  # the other account's honey
        write_json(PROFILES / f"{name}.json", app.settings)
        write_json(SETTINGS / "settings.json", app.settings)
        write_json(SETTINGS / "state.json", app.state)
        app.js("setFooter", {"profile": name})
        app.apply_hotkeys()  # the page showed the new profile's keys while the old ones still worked
        app.apply_window()
        app.sync_startup()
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
        scale, why = win.display_scale(hwnd), cant_start()
        items.append({"label": "Display scale", "state": "ok" if scale == 100 else "warn", "detail": f"{scale}%" + ("" if scale == 100 else ": set it to 100% in Windows' display settings")})
        if why and not why[2]:
            items.append({"label": "AI reader", "state": "warn", "detail": why[1]})
        s = self._app.settings.get("settings", {})
        items.append({"label": "Move speed", "state": "ok" if s.get("moveSpeed") else "warn",
                      "detail": "Set your base speed (no Haste) in Settings > Movement"})
        items.append({"label": "Roblox settings", "state": "unknown",
                      "detail": "Use lowest graphics, smallest text, classic camera, keyboard movement"})
        self._app.js("setChecklist", items)

    def display_settings(self):
        os.startfile("ms-settings:display")

    def _cfg_from(self, settings):
        """A cfg() over a settings dict the GUI sent (unsaved edits included)."""
        def cfg(key, default=None):
            cur = settings if isinstance(settings, dict) else self._app.settings
            for part in key.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    return default
                cur = cur[part]
            return default if cur is None else cur
        return type("Cfg", (), {"cfg": staticmethod(cfg)})()

    def optimize_slot(self, slot, settings=None, field=None):
        """Gather > slot > Auto detect: the best field for that slot and the settings for it, filled in by the GUI.
        field (the Fill in button): the settings for this field, the one that's picked."""
        from . import optimize
        c = self._cfg_from(settings)
        hive = optimize.hive_type(c)["type"]
        bees = int(c.cfg("settings.beeCount", 50) or 0)
        if field:
            need = optimize.zone_bees(field)
            why = f"the field you picked (it needs {need} bees, you have {bees})" if need > bees else "the field you picked"
        else:
            field, why = optimize.pick_field(slot, hive, bees)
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

    def planter_add(self, ptype, field, hours, minutes):
        """Planted now > Add: {"error": why or "", "list": what's planted}."""
        from . import planters
        try:
            left = float(hours or 0) * 3600 + float(minutes or 0) * 60
        except (TypeError, ValueError):
            left = None
        return {"error": planters.add(ptype, field, left, self._app.macro.cfg), "list": planters.gui_list()}

    def planter_clear_all(self):
        from . import planters
        planters.clear_all()
        return planters.gui_list()

    def planter_skip_clear(self, ptype=None):
        """Planters page: clear the skip list (or one planter on it). Returns the list left."""
        from . import planters
        planters.clear_skip(ptype or None)
        return planters.skipped()

    def owned_planters(self):
        """For "Use what I own": the snapshot's planters and those out in a field when it ran. [] without a snapshot."""
        from . import planters
        return sorted(planters.owned_types()) if planters.owned_planters() else []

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
        # Out of the way while the game is read (it may sit over Roblox), back afterwards. Through pywebview, not
        # ShowWindow: minimizing the window behind WebView2's back left the page blank after restoring.
        try:
            m.countdown("Starting")
            try:
                w.minimize()
            except Exception:
                pass
            win.activate(g.hwnd)
            m.sleep(0.5)
            return fn(g)
        finally:
            # Its progress lines (ctl.status) turn "idle" into "running", which disabled Start and left Stop with
            # nothing to stop after Make hive picture until a relaunch (owner, 2026-12-11): back to idle.
            # Whatever the state was: F5 in the countdown, or while paused (F4), left it stuck too.
            if not (m.thread and m.thread.is_alive()):
                m.state = "idle"
                self._app.js("setStatus", "Ready · press F3 to start", "idle")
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

    @_one_at_a_time("reading your amulets")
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

    @_one_at_a_time("making a hive picture")
    def hive_picture(self):
        return self._hive_picture()

    def _hive_picture(self):
        from . import misc
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first (it uses the mouse)."}
        try:
            return self._on_roblox(lambda g: misc.hive_picture(g, m))
        except Exception as e:
            win.release_all()
            return {"msg": f"Failed: {e}"}

    @_one_at_a_time("reading your discovered combos")
    def read_combos(self):
        """Hive Combos tab > Read discovered: the game's own list (Bees menu > Hive Combos)."""
        from . import scan
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first (it uses the mouse)."}
        try:
            return self._on_roblox(lambda g: scan.read_combos(g, m))
        except Exception as e:
            win.release_all()
            return {"msg": f"Failed: {e}"}

    def link_code(self, channel):
        """Discord > Main & alt link > Make a code. {code} or {error}."""
        c = str(channel or "").strip()
        if not re.fullmatch(r"\d{15,20}", c) or int(c) >= 2 ** 64:
            return {"error": "Fill in the link channel ID first (right-click the channel in Discord, Copy ID)."}
        return {"code": link.make_code(c)}

    @_one_at_a_time("restarting the server")
    def restart_server(self):
        """Settings > Reconnect > New server: kick everyone else, leave, rejoin a fresh server (as ?lag)."""
        from . import players
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first (it uses the mouse)."}
        try:
            with self._app.link.holding():
                ok, msg = self._on_roblox(lambda g: players.restart_server(g, m))
            m.log(f"Server restart: {msg}", "ok" if ok else "err")
            return {"msg": msg, "ok": ok}
        except Exception as e:
            win.release_all()
            return {"msg": f"Stopped: {e}" if str(e) else "Stopped."}

    @_one_at_a_time("joining the game")
    def join_game(self):
        """Settings > Reconnect > Join: open your private server (a public one without a link) through the deeplink, whatever
        "Join with" says (owner, 2026-12-31). Not _on_roblox: that needs Roblox open already."""
        from . import fastflags, reconnect
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first."}
        m.stop_ev.clear()
        m.run_ev.set()
        try:
            server = m.cfg("settings.privateServer", "") or ""
            kind = "your private server" if reconnect.server_code(server)[0] else "a public server"
            if win.find_roblox():
                reconnect.close_roblox(m)
            fastflags.again(m)
            m.sleep(0)  # stopped meanwhile: don't open it
            reconnect.launch(reconnect.deeplink(server))
            m.log(f"Joining {kind} (Join button)", "ok")
            return {"msg": f"Joining {kind}…", "ok": True}
        except Exception as e:
            win.release_all()
            return {"msg": f"Couldn't join: {e}" if str(e) else "Stopped."}

    def fast_flags(self):
        """Settings > FastFlags: which set is on, and what's in each."""
        from . import fastflags
        return {"on": fastflags.read()["which"], "sets": fastflags.SETS}

    def use_fast_flags(self, which):
        """Settings > FastFlags: turn a set on ("all", "pick") or off (""). Roblox reads them when it starts: the page says to
        rejoin (owner, 2026-12-30: not by itself)."""
        from . import fastflags
        try:
            fastflags.use(which)
        except (OSError, ValueError) as e:
            return {"msg": f"Couldn't change the FastFlags: {e}"}
        self._app.macro.log("FastFlags: " + {"all": "all on", "pick": "recommended on"}.get(which, "off") + ". Rejoin Roblox for this to take effect", "ok")
        return {"ok": True}

    @_one_at_a_time("playing the Robo Bear Challenge")
    def rbc_play(self):
        """Robo Bear > Play now."""
        from . import rbc
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first (it uses the mouse)."}
        try:
            return self._on_roblox(lambda g: rbc.run_all(g, m))
        except Exception as e:
            win.release_all()
            return {"msg": f"Stopped: {e}" if str(e) else "Stopped."}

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

    def hatcher_hive(self):
        """Misc > hatcher: your bees from the latest hive picture, with each type's face, for the bee picker.
        The hatcher needs one (owner, 2026-12-08): you pick the bee to hatch over from it."""
        import base64
        from . import scan
        cells = read_json(scan.folder() / "hive.json", None)
        if not cells:
            return {"error": "Make a hive picture first (Misc > Hive picture). The hatcher shows your bees from it "
                             "so you can pick which one to hatch over."}
        faces = {}
        for c in cells.values():
            name = c.get("name") or ""
            f = scan.FACES / f"{name.replace(' Bee', '')}.png"
            if name not in faces and f.exists():
                faces[name] = "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode()
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime((scan.folder() / "hive.json").stat().st_mtime))
        return {"cells": cells, "faces": faces, "time": when}

    @_one_at_a_time("hatching eggs")
    def start_hatcher(self, settings=None, slot=None, expect=None):
        from . import misc
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"ok": False, "msg": "Stop the macro first."}
        if not slot or not expect:
            return {"ok": False, "msg": "Pick the bee to hatch over first."}
        try:
            return self._on_roblox(lambda g: misc.hatch(g, m, slot, expect))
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
        name = re.sub(r"[^\w .-]", "", src.stem)
        if name.casefold() in {n.casefold() for n in patterns.BUILTIN}:
            name += " (mine)"  # the built-in one stays, and an update can't put it back over yours
        dest = patterns.DIR / f"{name}.ahk"
        dest.write_text(src.read_text(encoding="utf-8-sig"), encoding="utf-8")
        return {"name": dest.stem, "path": patterns.preview(dest.stem)}

    def record_menus(self):
        """Vision / AI > Record menus: a screenshot of Roblox every second (Record every) while the owner opens menus by hand,
        for training Hive Mind's text reader (the macro rarely has bee cards, the shop... on screen). Only pictures
        that changed are kept. F5 / Stop / ?stop end it (Macro.stop). Saved to settings/captures/<date>/menus."""
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first: this is for opening menus yourself."}
        if not m.rec_stop.is_set():
            return {"msg": "Already recording. F5 stops it."}
        m.rec_stop.clear()
        threading.Thread(target=self._record_menus, daemon=True).start()
        return {"msg": "Recording: open your menus in Roblox. F5 stops."}

    def _record_menus(self):
        from . import textcap
        m = self._app.macro
        out = SETTINGS / "captures" / time.strftime("%Y-%m-%d") / "menus"
        m.log(f"Recording screenshots for text training (F5 stops) → {out}", "ok")
        self._app.js("setStatus", "Recording menus · F5 stops", "running")
        n = 0
        try:
            every = lambda: float(str(m.cfg("vision.recordEvery", "1s")).rstrip("s") or 1)  # Record every (GUI)
            n = textcap.record(m.game, m.rec_stop, out, every)
            m.log(f"Stopped recording: {n} screenshots saved", "ok")
        except Exception as e:
            m.log(f"Recording stopped by an error: {e}", "err")
        finally:
            m.rec_stop.set()
            self._app.js("setStatus", "Ready · press F3 to start", "idle")

    @_one_at_a_time("running Text training")
    def text_training(self):
        """Vision / AI > Text training: Hive Mind loops through menus, the People list, hive prompts, bee cards, a
        field and a shop while every changed screenshot is saved to settings/captures/<date>/train (textcap.py).
        Runs until F5 / Stop / ?stop."""
        return self._training("Text training", "train", None)

    @_one_at_a_time("running Bloom training")
    def bloom_training(self):
        """Vision / AI > Bloom training: gathers a minute in every field, round after round, while every changed
        screenshot is saved to settings/captures/<date>/blooms (for a bloom + petal model). Until F5 / Stop / ?stop."""
        from . import textcap
        return self._training("Bloom training", "blooms", textcap.bloom_run)

    def _training(self, name, folder, loop):
        from . import textcap
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"msg": "Stop the macro first."}
        m.stop_ev.clear()
        m.run_ev.set()
        out = SETTINGS / "captures" / time.strftime("%Y-%m-%d") / folder
        try:
            m.countdown(name)
            m.log(f"{name} started (F5 stops) → {out}", "ok")
            n = textcap.start(m.game.refresh(), m, out, loop)
        except Stop:
            n = 0
        except Exception as e:
            win.release_all()
            m.log(f"{name} stopped by an error: {type(e).__name__}: {e}", "err")
            return {"msg": f"{name} stopped: {e}"}
        finally:
            m.status("Ready · press F3 to start", "idle")
        m.log(f"{name} stopped: {n} screenshots saved", "ok")
        return {"msg": f"{name} stopped: {n} screenshots saved."}

    def open_dataset_folder(self):
        d = SETTINGS / "captures"  # where "Capture training frames" and Record menus save
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(d)

    @_one_at_a_time("taking a Player Snapshot")
    def scan_account(self, only=None):
        return self._scan_account(only)

    def _scan_account(self, only=None):
        """Settings > Player Snapshot: read items, bees and quests from the game (macro must be stopped).
        only: run just these steps (scan.STEPS keys, from "Only some steps"); the rest keep their old values."""
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"error": "Stop the macro before scanning (they'd both use the keyboard)."}
        from . import scan
        if only and not read_json(scan.account_file(), {}).get("complete"):
            return {"error": "Take one full snapshot first (and let it finish): the steps you don't pick keep its values."}
        m.stop_ev.clear()
        m.run_ev.set()
        try:
            m.countdown("Player Snapshot")
            scan.scan(m.game.refresh(), m, only=only or None)
        except Exception as e:
            win.release_all()
            m.status("Player Snapshot stopped" if isinstance(e, Stop) else "Player Snapshot failed", "idle")
            # A snapshot saves only when it finishes, so a stopped one left the last snapshot as it was. (It used to
            # mark that one incomplete too, which locked out Auto-fill and "only some steps", owner 2026-12-09.)
            if isinstance(e, Stop):
                return {"error": "Snapshot stopped; your last snapshot is unchanged."}
            import traceback
            (SETTINGS / "debug.log").open("a", encoding="utf-8").write(
                time.strftime("%Y-%m-%d %H:%M:%S ") + "Player Snapshot failed:\n" + traceback.format_exc())
            if isinstance(e, Broken):  # already a plain explanation (e.g. the mobile layout)
                return {"error": str(e)}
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
        put("settings.sprinkler", det.get("sprinkler"), "Sprinkler", det.get("sprinklerWhy"))
        colour = optimize.detect_hive(acc)  # from your bees, gear and amulets
        put("settings.hiveType", colour["type"], "Hive type", colour["why"])
        if "monsterRespawn" in det:
            old = m.cfg("settings.monsterRespawn")
            val = det["monsterRespawn"]
            out.append(f"Monster respawn time: -{val:g}% ({det.get('monsterRespawnWhy')})"
                       + (" (already set)" if old == val else f", was -{old or 0}%"))
            # part of it wasn't read: never lower what's set for that
            partial = "not read" in str(det.get("monsterRespawnWhy")) and val < (old or 0)
            if apply and old != val and not partial:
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
        from . import planters
        owned = planters.owned_types(acc)
        fields = [f for f, on in (m.cfg("planters.fields") or {}).items() if on]
        allow, beaten = optimize.pick_planters(owned, fields, planters.most(m.cfg))
        old = m.cfg("planters.allow") or {}
        # Not seen as yours: left as you set it (a planter out in a field when the snapshot ran isn't in the
        # Inventory; switching it off would lose a planter you have)
        allow = {p: v if p in owned or p in beaten else bool(old.get(p)) for p, v in allow.items()}
        changed = {p: v for p, v in allow.items() if bool(old.get(p)) != v}
        on = [p for p, v in allow.items() if v]
        out.append("Planters: " + (", ".join(on) or "none of the reusable ones found")
                   + "".join(f"; {p} off ({why})" for p, why in beaten.items())
                   + ("" if changed else " (already set)"))
        if apply:
            for p, v in changed.items():
                m.set_setting(f"planters.allow.{p}", v)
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
                "types": len(a.get("bees") or set(a.get("beesSeen", []))), "quests": len(a.get("quests", {})),
                "planters": a.get("planters", {}), "craftable": a.get("craftable", {}),
                "amulets": [e["name"] for e in a.get("amulets", []) if isinstance(e, dict)],
                "gear": [e["name"] for e in a.get("gear", [])], "problems": a.get("problems", []),
                "complete": bool(a.get("complete")),
                "proposed": self._auto_plan(a) if a.get("complete") else []}

    @_one_at_a_time("reading your nectar")
    def redetect_nectar(self):
        return self._redetect_nectar()

    def _redetect_nectar(self):
        """Dashboard › Redetect: read your nectar from the buff icons now. A nectar whose icon isn't showing is 0%.
        Without Roblox open nothing changes and it says so."""
        from . import planters
        if not win.find_roblox():
            return {"error": "Roblox isn't open, so the nectar couldn't be read. Nothing was changed."}
        m = self._app.macro
        if m.thread and m.thread.is_alive():
            return {"error": "The macro is running: it reads your nectar itself before placing planters."}
        try:  # like the hive picture: Hive Mind minimized the safe way, Roblox in front; F5 / Stop end it (Stop)
            levels = self._on_roblox(lambda g: planters.nectar_by_hover(g, m))
        except Stop:
            win.release_all()
            return {"error": f"Stopped with {getattr(m, 'stop_why', 'F5')}. Nothing was changed."}
        except Exception as e:
            return {"error": f"Couldn't read the nectar icons ({e}). Nothing was changed."}
        old = getattr(m, "nectar", {}) or {}
        m.nectar = {k: (v if v is not None else old.get(k, 0)) for k, v in levels.items()}  # unreadable: keep old
        return m.dash()

    def objectives(self):
        """Quests tab: the objectives from your last Player Snapshot's quest log, with progress (a live read during
        a run replaces them)."""
        from . import quests, scan
        return quests.for_gui((read_json(scan.account_file(), {}) or {}).get("quests"))

    def recent_log(self, n=80):
        """The last n log lines from settings/debug.log for the Activity log when the window opens (it only
        received new lines before, so it started empty, or with the demo lines still showing)."""
        try:
            with open(SETTINGS / "debug.log", "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 200_000))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return []
        out = []
        for ln in lines:
            m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \[(\w+)\] (.*)", ln)
            if m:
                t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
                out.append({"time": t * 1000, "type": m.group(2), "text": m.group(3)})
        return out[-n:]

    def inventory(self):
        """Inventory tab: everything the last Player Snapshot saw (item counts plus pickups since), gear and
        amulets with their stats, and beequips, each with a picture where there is one."""
        from . import scan, pickups, whatnext
        import base64
        a = read_json(scan.account_file(), None)
        if not a:
            return {"error": "Take a Player Snapshot first (Settings › Player Snapshot)."}
        rows = []
        for name, n in pickups.live_items(a).items():
            if "." in name or len(name.split()) > 4 or name[:1].islower():
                continue  # a description line the reader took for a name ("Summons nighttime. A Moon")
            rows.append({"name": name, "count": n, "kind": "Planter" if name.endswith("Planter") else
                         "Egg" if "Egg" in name else "Jelly" if "Jelly" in name else "Item"})
        for e in a.get("equipment", []):
            # a tooltip read as a jumble ("+99% +84% King Bam Clm Bl") isn't a name worth listing
            if isinstance(e, dict) and "%" not in e["name"] and "+" not in e["name"] and len(e["name"].split()) <= 5:
                rows.append({"name": e["name"], "kind": "Amulet" if "Amulet" in e["name"] else
                             "Voucher" if "Voucher" in e["name"] else "Gear", "lines": e.get("lines", [])})
        # The Beequip Case read also picks up description and stat lines: keep only real beequip names (wiki
        # list). The same name more than once means you own more than one: one row with the count (owner).
        from difflib import get_close_matches
        known = read_json(BASE / "hivemind" / "data" / "beequips.json", [])
        bq = {}
        for name in a.get("beequips", []):
            m = get_close_matches(name.title(), known, 1, 0.8)
            if m:
                bq[m[0]] = bq.get(m[0], 0) + 1
        rows += [{"name": k, "count": n, "kind": "Beequip"} for k, n in bq.items()]
        # Sticker Book (matched by picture, so a name can be off): stickers, vouchers, hive and cub skins
        from . import stickers
        kind = {"Hive": "Hive Skin", "Cub": "Cub Skin"}
        sk = stickers.kinds()
        for name, e in (a.get("stickers") or {}).items():
            rows.append({"name": name, "count": e["count"], "onHive": e.get("onHive", 0),
                         "kind": kind.get(sk.get(name), sk.get(name, "Sticker")), "sticker": True})
        for r in rows:  # a permanent event-bee jelly whose bee is in your hive: shown as "1 (0)"
            if r["name"] in a.get("inUse", []):
                r["inUse"] = True
        icons = {}
        for r in rows:
            p = (stickers.DATA / "stickers" / f"{r['name']}.png") if r.get("sticker") else whatnext._icon_file(r["name"])
            p = p if p and p.exists() else None
            if p and r["name"] not in icons:
                icons[r["name"]] = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()
        return {"time": a.get("time"), "rows": rows, "icons": icons, "beequipsRead": "beequips" in a,
                "stickersRead": "stickers" in a}

    def beequips(self, colour="Auto", slots=13):
        """Beequips tab: your bees from the hive picture, the best beequip for each, and the odds. Reads files only."""
        import base64
        from . import beequips as B, optimize, scan
        hive = self.hatcher_hive()
        if hive.get("error"):
            return {"error": "Read your hive first, so Hive Mind knows each bee's type, mutation and beequip."}
        cells = {int(k): v for k, v in hive["cells"].items()}
        acc = read_json(scan.account_file(), None) or {}
        why = "picked by you"
        if colour not in ("Blue", "Red", "White"):
            colour, why = self._hive_colour(cells, acc)
        out = B.page(cells, colour, int(slots), acc.get("beequips", []))
        icons = {}
        for n in [*B.stats(), "Hard Wax", "Caustic Wax", "Swirled Wax"]:
            f = B.DATA / "icons" / f"{n}.png"
            if f.exists():
                icons[n] = "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode()
        return {**out, "why": why, "icons": icons, "caseRead": "beequips" in acc, **hive}

    def _hive_colour(self, cells, acc):
        from . import beequips, optimize
        found = optimize.hive_type(self._app.macro, acc)
        return (found["type"], found["why"]) if found["type"] in ("Blue", "Red", "White") else (beequips.colour_of(cells), "most of your bees")

    def best_combos(self, colour=""):
        """Hive Combos tab, For my bees: the combos that together are worth the most with the bees you have, then the bees worth
        swapping in for more (a few seconds). colour: the one picked on the page, "" = what your hive is."""
        from . import combos, scan
        cells = combos.trust({int(k): v for k, v in (read_json(scan.folder() / "hive.json", None) or {}).items()})
        colour, why = (colour, "picked by you") if colour in combos.COLOURS else self._hive_colour(cells, read_json(scan.account_file(), None) or {})
        col = combos.column(cells, colour)
        found = combos.best(cells, col, 3) or {"ids": [], "slots": {}, "swaps": [], "sure": True}
        for a, b in found["swaps"]:  # the page lists these first: the slots of the advice are those after them
            cells[a], cells[b] = cells[b], cells[a]
        return {**found, "advice": combos.advice(cells, colour, found["ids"], seconds=3), "colour": colour, "column": col, "why": why}

    def hive_comps(self):
        """Hive Comps tab: Hive Mind's comps and the ones players run, with your own hive to compare. Reads files only."""
        import base64
        from . import combos, scan
        d, hive = combos.comps(), self.hatcher_hive()
        hive = {"cells": {}, "faces": {}, "time": ""} if hive.get("error") else hive
        for bee in {b for c in d["ours"] + d["common"] for b in c["bees"]}:
            f = scan.FACES / f"{bee}.png"
            if f.exists():
                hive["faces"].setdefault(f"{bee} Bee", "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode())
        cells = {int(k): v for k, v in hive["cells"].items()}
        colour = self._hive_colour(cells, read_json(scan.account_file(), None) or {})[0] if cells else ""
        L = {c["name"]: c for c in combos.combos()}
        used = {n for c in d["ours"] + d["common"] for n in c["combos"]}
        return {"ours": d["ours"], "common": d["common"], "combos": {n: {k: L[n][k] for k in ("id", "bonus", "bees", "mutation")} for n in used},
                "untested": combos.untested(), "colour": colour, **hive}

    def hive_combos(self):
        """Hive Combos tab: all 204, which ones your hive has, could have by moving bees, or misses a bee for. Reads files only."""
        import base64
        from . import combos, scan
        hive = self.hatcher_hive()
        if hive.get("error"):  # no hive picture yet: the whole list, without what's yours (owner, 2026-12-25)
            hive = {"cells": {}, "faces": {}, "time": ""}
        rows = combos.look({int(k): v for k, v in hive["cells"].items()})
        sets = combos.top_sets()
        for bee in {b[0] for c in rows for b in c["bees"]} | {b[0] for t in sets.values() for b in t["cells"].values()}:
            f = scan.FACES / f"{bee}.png"
            if f.exists():
                hive["faces"].setdefault(f"{bee} Bee", "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode())
        found = (read_json(scan.folder() / "combos.json", None) or {}).get("found")  # None: the game's list was never read
        if found is not None:  # one that's active now is discovered too
            found = sorted({*found, *(c["id"] for c in rows if c["state"] == "active")})
        return {"combos": rows, "untested": combos.untested(), "sets": sets, "found": found, **hive}

    def what_next(self, settings=None):
        """What Next? tab: ranked advice from the snapshot, hive picture and honey (read off the screen if Roblox
        is open; else the last reading). Reads only: no keys or clicks."""
        from . import scan, whatnext
        acc = read_json(scan.account_file(), None)
        if not acc:
            return {"error": "Take a Player Snapshot first (Settings › Player Snapshot). What Next? works from it."}
        cells = read_json(scan.folder() / "hive.json", None)
        honey, m = None, self._app.macro
        try:
            h1, h2 = m.game.refresh(restore=False).honey(), m.game.honey()
            honey = h1 if h1 and h1 == h2 else None
        except Exception:
            pass
        st = self._app.state
        prof = st.get("profile", "Default")
        older = prof if scan.alone() else None
        mine = lambda r: r.get("profile", older) == prof  # each profile is its own account (older lines don't say)
        honey = scan.last_honey(self._app, honey)
        rate = m.honey_stats()[1] if m.honey_hist else None
        if not rate:  # not running now: the last session long enough to have a rate
            try:
                for line in reversed((SETTINGS / "sessions.jsonl").read_text(encoding="utf-8").splitlines()):
                    r = json.loads(line)
                    if r.get("honeyHr") and r.get("minutes", 0) >= 5 and mine(r):
                        rate = r["honeyHr"]
                        break
            except (OSError, ValueError):
                pass
        ignored = read_json(scan.folder() / "whatnext.json", {}).get("ignored", [])
        fills = []
        try:  # the fill diagnosis: your last 30 macro trips from the past 3 days
            lines = (SETTINGS / "fills.jsonl").read_text(encoding="utf-8").splitlines()[-300:]
            fills = [t for t in map(json.loads, lines) if time.time() - t.get("time", 0) < 3 * 86400 and mine(t)][-30:]
        except (OSError, ValueError):
            pass
        settings = settings or self._app.settings
        from . import autoplay
        ap, wn = autoplay.load(), settings.get("whatnext")
        settings = {**settings, "whatnext": {**(wn if isinstance(wn, dict) else {}), "altSwapped": ap.get("altHive"), "altReady": ap.get("altReady"),
                                             "altSkip": [i[5:] for i in ignored if str(i).startswith("gear:")]}}
        acc = dict(acc, bought=autoplay.progress.bought(acc, ap))
        r = whatnext.recommend(acc, cells, settings, honey, rate, ignored, fills)
        ready = (r.get("grow") or {}).get("ready") if (r.get("grow") or {}).get("phase") == "ready" else None
        if ready and ap.get("altReady") != ready:  # (spending that honey on the new hive doesn't take the advice back)
            autoplay.change(lambda st: st.update(altReady=ready))
        return r

    def progress_plan(self):
        """Auto Progress tab: what it would do now, from the snapshot and the last quest log. Reads files only."""
        from . import autoplay
        return autoplay.page(self._app)

    def progress_set(self, what, key, value=None):
        """Auto Progress tab: lock a bee, queue a badge, keep/never use an item, skip, pin or answer a job."""
        from . import autoplay
        autoplay.edit(what, key, value)
        return autoplay.page(self._app)

    def whatnext_ignore(self, item_id, on=True):
        """What Next? › Ignore / Bring back a step. Kept per profile (settings/profiles/<name>/whatnext.json)."""
        from . import scan
        f = scan.folder() / "whatnext.json"
        st = read_json(f, {})
        ign = [i for i in st.get("ignored", []) if i != item_id] + ([item_id] if on else [])
        st["ignored"] = ign
        write_json(f, st)
        return ign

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

    def version(self):
        """The installed version, for the top left corner."""
        return (read_json(Path(__file__).resolve().parent / "version.json", {}) or {}).get("version", "?")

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
        recover.end()
        win.release_all()
        # "cmd /c" inside start: a .bat started directly keeps its window open after it finishes. By its short name (cwd
        # is its folder): a folder with "&" or brackets in its name broke the full path inside cmd
        subprocess.Popen(["cmd", "/c", "start", "Hive Mind update", "cmd", "/c", r".\Update.bat", "--restart"],
                         cwd=str(BASE), creationflags=subprocess.CREATE_NO_WINDOW)
        self._app.window.destroy()

    def restart(self):
        self._app.restart()


class App:
    def restart(self, *args):
        """Start a fresh copy (which loads any code changes) and close this one: the top-bar button and ?restart."""
        self.macro.stop()
        recover.end()
        win.release_all()
        self.bot.panel.bye("Hive Mind is restarting. This panel comes back by itself in a moment.")
        recover.open_again(*args)
        self.window.destroy()

    def __init__(self):
        SETTINGS.mkdir(parents=True, exist_ok=True)
        self.settings = migrate_settings(read_json(SETTINGS / "settings.json", {}, keep=True))
        from . import ocr
        ocr.MODE = lambda: "Hive Mind"  # (an older settings file may still name another one)
        ocr.LOG_DIR = SETTINGS / "ocr_compare"
        self.state = read_json(SETTINGS / "state.json", {"profile": "Default"})
        self.window = None
        self.last_capture = None
        self.last_frame = None  # the game, every 3 s while Roblox is open: for YOLO / Vision (not shown in the GUI)
        self.macro = Macro(self)
        self.recovery = recover.Recovery(self)
        self.bot = discord.Bot(self, last=recover.read().get("last") if "--recover" in sys.argv else None)  # (a ?stop sent meanwhile)
        self.link = link.Link(self)
        self.hotkeys = win.Hotkeys(log=self.macro.log)  # says so when a key is taken by another program
        self.hotkeys.start()

    def setting_info(self, key):
        """What the page's control for a setting takes: {"options": [...]} or {"min", "max"}; None when it has none."""
        try:
            return self.window.evaluate_js(f"window.settingInfo({json.dumps(str(key))})")
        except Exception:
            return None

    def catalog(self):
        """Every setting on the page with its label, choices and limits (for the Discord panel), or [] while it's still opening."""
        try:
            return self.window.evaluate_js("window.settingsCatalog()") or []
        except Exception:
            return []

    def js(self, fn, *args):
        if self.window:
            try:
                self.window.evaluate_js(f"window.{fn} && window.{fn}({', '.join(json.dumps(a) for a in args)})")
            except Exception:
                pass

    STARTUP_LNK = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / \
        "Startup" / "Hive Mind.lnk"

    def sync_startup(self):
        """Settings > Windows: "Open when Windows starts" keeps a shortcut in the user's Startup folder (removed when
        it's turned off, and by Uninstall.bat); "Start minimized" makes that shortcut start Hive Mind minimized to
        the taskbar, so it tracks the pickup feed in the background (owner, 2026-12-10). No admin rights needed."""
        cfg = (self.settings.get("settings") or {}).get("startup") or {}
        want, mini = bool(cfg.get("withWindows")), bool(cfg.get("minimized"))
        if getattr(self, "_startup_state", None) == (want, mini):
            return
        self._startup_state = (want, mini)
        lnk = self.STARTUP_LNK
        try:
            if not want:
                lnk.unlink(missing_ok=True)
                return
            exe = Path(sys.executable).with_name("pythonw.exe")
            q = lambda v: str(v).replace("'", "''")
            ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
                  f"$s.TargetPath='{q(exe)}';$s.Arguments='main.py{' --minimized' if mini else ''}';"
                  f"$s.WorkingDirectory='{q(BASE)}';$s.IconLocation='{q(BASE / 'gui' / 'hivemind.ico')}';$s.Save()")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=0x08000000, timeout=20,
                           check=True)
        except Exception as e:
            self.macro.log(f"Couldn't update the Windows startup shortcut: {e}", "warn")

    mini = False  # the window is the mini panel now, which has its own pin and opacity (Api.set_mini_mode)

    def apply_window(self):
        """Preferences > Appearance > Main window: always on top, and how see-through (owner, 2026-12-24)."""
        hwnd = self.apply_pin()
        if hwnd:
            cfg = (self.settings.get("settings") or {}).get("window") or {}
            win.set_opacity(hwnd, float(cfg.get("opacity") or 100) / 100)

    def apply_pin(self):
        """Always on top, except over Roblox while the macro (or a button that plays the game) runs: it would read and
        click Hive Mind instead of the game. Then the window waits behind Roblox and is pinned again once that's over
        (owner, 2026-12-24). The monitor calls this every second, so moving the window counts too."""
        hwnd = None if self.mini else win.own_window("Hive Mind")
        if not hwnd:
            return None
        want = bool(((self.settings.get("settings") or {}).get("window") or {}).get("onTop"))
        playing = self.macro.state in ("running", "paused") or _GAME_BUSY.locked()
        roblox = win.find_roblox() if want and playing else None
        over = bool(roblox and win.covers(hwnd, roblox))
        if win.is_on_top(hwnd) != (want and not over):
            win.set_on_top(hwnd, want and not over, under=roblox if over else None)
        return hwnd

    def apply_hotkeys(self):
        hk = self.settings.get("hotkeys", {})
        self.hotkeys.set({hk.get("start", "F3"): self.macro.start, hk.get("pause", "F4"): self.macro.pause,
                          hk.get("stop", "F5"): lambda: self.macro.stop(why=hk.get("stop", "F5"))})

    def uac_prompt(self):
        """True when a Windows permission prompt ("Do you want to allow this app to make changes to your device?")
        is up. Hive Mind can't click it (Windows blocks input to it) and the game behind gets no keys, so runs
        failed behind one (the Epic Games launcher's, 2026-12-09). Read from the middle of each screen."""
        import mss
        from . import ocr
        try:
            with (mss.MSS if hasattr(mss, "MSS") else mss.mss)() as sct:
                mons = sct.monitors[1:]
            for m in mons:
                w, h = min(900, m["width"]), min(600, m["height"])
                img = V.grab(m["left"] + (m["width"] - w) // 2, m["top"] + (m["height"] - h) // 2, w, h)
                # always Windows' reader: it's Windows' own dialog in Windows' own font, and the AI readers took 0.75 s a
                # look here, over half of all reading time in the Compare logs (2026-12-18)
                text = " ".join(t for t, _ in ocr._windows(np.asarray(img).astype(np.uint8), 1, False)).lower()
                if "changes to your device" in text or "user account control" in text:
                    return True
        except Exception:
            pass
        return False

    def watch_uac(self):
        """Pause while a permission prompt is up (one Discord alert with a picture), carry on once it's gone.
        It's never answered for you: Yes or No is yours to choose."""
        up = self.uac_prompt()
        m = self.macro
        if up and not getattr(self, "_uac", False):
            self._uac, self._uac_paused = True, False
            if m.state == "running":
                self._uac_paused = True
                m.pause()
            m.log("A Windows permission prompt is covering the game: answer it on the PC", "warn")
            # (never the prompt's own words, which uac_prompt looks for: this alert, open in Discord, read as a prompt)
            m.notify(None, "Windows permission prompt", "Windows is asking for permission on the PC. Hive Mind "
                     "can't click it" + (", so the macro is paused until it's answered." if self._uac_paused else "."),
                     "err", shot=True)
        elif not up and getattr(self, "_uac", False):
            self._uac = False
            if getattr(self, "_uac_paused", False) and m.state == "paused":
                m.log("The permission prompt is gone: carrying on", "ok")
                m.pause()  # toggles back to running
            self._uac_paused = False

    def link_status(self):
        """The main & alt link's line on the Discord page and for ?link, with what the main's help does for the alt."""
        s = self.link.status()
        if self.link.role == "Alt":
            f = SETTINGS / "fills.jsonl"
            now = (f.stat().st_mtime if f.exists() else None, self.state.get("profile"))
            if now != getattr(self, "_gain_at", 0):
                trips = []
                for line in f.read_text(encoding="utf-8").splitlines()[-400:] if now[0] else ():
                    try:
                        t = json.loads(line)
                    except ValueError:
                        continue
                    if t.get("profile") == self.state.get("profile", "Default"):
                        trips.append(t)
                self._gain = link.gain(trips)
                self._gain_at = now  # (last: ?link asks for this from another thread)
            s["gain"] = getattr(self, "_gain", "")
        return s

    def watch_combos(self, g):
        """A Hive Combo you just discovered is marked in the Hive Combos tab at once (owner, 2026-12-27): from what the game
        says, and from its own list while you have that open. While the macro runs only the message feed is looked at."""
        from . import combos, scan
        if win.user32.GetForegroundWindow() != g.hwnd or _GAME_BUSY.locked():
            return
        try:
            off = self.macro.state not in ("running", "paused")
            ids = scan.combos_said(g, everywhere=off) | (scan.combos_in_list(g) if off else set())
            new, found = scan.add_combos(ids) if ids else ([], [])
        except Exception as e:
            if not getattr(self, "_combos_failed", False):  # (once, not every second)
                self._combos_failed = True
                self.macro.log(f"Couldn't look for new Hive Combos: {e}", "info")
            return
        if new:
            names = [c["name"] for c in combos.combos() if c["id"] in new]
            self.macro.log(f"New Hive Combo{'s' * (len(new) > 1)} discovered: {', '.join(names)} ({len(found)} of 204)", "ok")
            self.js("combosFound", found, names)

    def monitor(self):
        """Pushes live data to the GUI once a second."""
        tick, awake = 0, None
        while True:
            time.sleep(1)
            tick += 1
            try:
                self.apply_pin()
            except Exception:
                pass
            on = self.macro.state in ("running", "paused")
            if on != awake:  # Windows keeps the screen and the PC on while the macro runs (a screen that's off can't be read)
                awake = on
                win.keep_awake(on)
            if tick % 2 == 0:
                self.watch_uac()
            if tick % 5 == 0:  # planters grow only while you're in the game (or with the Offline Voucher)
                try:
                    from . import planters
                    planters.tick(5, bool(win.find_roblox()), self.macro)
                except Exception:
                    pass
            hwnd = win.find_roblox()
            foot = {"roblox": "connected" if hwnd else "disconnected", "profile": self.state.get("profile", "Default"),
                    "discord": "error" if self.bot.state == "error" else "online"
                    if self.bot.state == "online" or self.settings.get("discord", {}).get("webhookUrl") else "off"}
            stats = {}
            if self.macro.started and self.macro.state in ("running", "paused"):
                stats["runtime"] = time.time() - self.macro.started
            if hwnd:
                try:
                    g = Game(self.macro).refresh(restore=False)  # never un-minimize Roblox for the status
                    g.oy = self.macro.game.oy
                    if g.oy is None:
                        g.vote_bar()
                        g.oy = g.oy or 21  # (not offset(): its waits end with the macro's Stop)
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
                    self.watch_combos(g)
                    if self.macro.state in ("running", "paused") and self.macro.started:
                        lt = time.localtime()
                        if getattr(self, "_report_hour", None) is None:
                            self._report_hour = lt.tm_hour
                        elif lt.tm_hour != self._report_hour:  # a new clock hour: report the one that just ended
                            self._report_hour = lt.tm_hour
                            end = time.time() - lt.tm_min * 60 - lt.tm_sec
                            threading.Thread(target=self.macro.hourly_report, args=(end,), daemon=True).start()
                    elif not self.macro.quiet:  # (a Discord command over the full hour: that hour's report still comes)
                        self._report_hour = None
                    if self.macro.state == "running":
                        try:  # what you pick up, from the game's message feed (pickups.py)
                            from . import pickups, scan
                            if not hasattr(self, "_pickups"):
                                self._pickups = pickups.Tracker()
                            f = scan.account_file()
                            now = str(f), f.stat().st_mtime if f.exists() else None
                            if now != getattr(self, "_known_from", None):  # a new snapshot, or another profile
                                self._known_from = now
                                acc = read_json(f, {})
                                self._known = set(acc.get("items") or {})
                                self._owned = pickups.owned_from(acc)
                            self._pickups.update(g, self._known, self.macro.log, self._owned)
                        except Exception:
                            pass
                        if tick % 120 == 0 and self.macro.phases and self.macro.phases[-1][1] == "gather":
                            self.macro.feed("Current Honey/Pollen", bar=True)
                    if tick % 3 == 0:  # kept for YOLO / Vision; no longer sent to the GUI (owner, 2026-12-09)
                        self.last_frame = g.shot(0, 0, g.w, g.h)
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
            if tick % 3 == 0:
                try:
                    self.js("setLink", self.link_status())
                except Exception:
                    pass
            if tick % 5 == 2:
                try:
                    self.js("setDash", self.macro.dash())
                except Exception:
                    pass

    def run(self):
        api = Api(self)
        # 1200x760, shrunk to fit the screen's free area (minus the taskbar): it ran off a laptop screen (owner,
        # 2026-12-08). The work area is in real pixels when the process is DPI-aware; window sizes are not.
        import ctypes.wintypes
        r = ctypes.wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
        scale = ctypes.windll.user32.GetDpiForSystem() / 96
        width = min(1200, int((r.right - r.left) / scale) - 40)
        height = min(760, int((r.bottom - r.top) / scale) - 40)
        self.window = webview.create_window("Hive Mind", str(BASE / "gui" / "index.html"), js_api=api,
                                            width=width, height=height, min_size=(360, 200),
                                            background_color="#120D05",
                                            minimized="--minimized" in sys.argv)  # see sync_startup
        self.apply_hotkeys()

        def ready():
            hwnd = win.own_window("Hive Mind")
            if hwnd:
                win.set_window_icon(hwnd, BASE / "gui" / "hivemind.ico")
                self.apply_window()
            threading.Thread(target=self.monitor, daemon=True).start()
            self.js("setStatus", "Ready · press F3 to start", "idle")
            self.js("setFooter", {"profile": self.state.get("profile", "Default")})
            api.run_checklist()
            if not getattr(self, "_opened", False):  # (once: a page that loads again isn't a new start)
                self._opened = True
                if "--recover" in sys.argv:
                    threading.Thread(target=self.recovery.carry_on, daemon=True).start()
                elif "--gave-up" in sys.argv:
                    self.recovery.gave_up()
            why = cant_start()
            if why:
                self.js("showBlock", *why)
            while DAMAGED:
                bad = DAMAGED.pop()
                self.js("showError", "Your settings couldn't be read",
                        f"The file was damaged, so Hive Mind started with its standard settings. Your old file is kept as {bad.name} in {bad.parent}.")

        self.window.events.loaded += lambda: threading.Thread(target=ready, daemon=True).start()
        # The page cache kept serving an old index.html after an update (the Inventory tab didn't show,
        # 2026-12-09): clear it each start. Local Storage (GUI settings) is kept.
        # Also what the restart button relies on: the old window may still hold the files for a moment, so retry.
        import shutil
        for _ in range(10):
            for d in ("Cache", "Code Cache"):
                shutil.rmtree(SETTINGS / "webview" / "EBWebView" / "Default" / d, ignore_errors=True)
            if not any((SETTINGS / "webview" / "EBWebView" / "Default" / d).exists() for d in ("Cache", "Code Cache")):
                break
            time.sleep(0.5)
        webview.start(private_mode=False, storage_path=str(SETTINGS / "webview"), http_port=page_port())
        self.macro.stop()
        recover.end()
        win.release_all()
        self.bot.panel.bye("Hive Mind is closed. This panel works again once it's opened on the PC.")


def page_port():
    """pywebview serves the page on a fixed port 42001. With two Hive Minds on one PC (the RDP one), the second
    one's server couldn't start and its window quietly showed the FIRST copy's older page (2026-12-11). So: one
    port per install folder, the same every start (the page's theme/profile storage is tied to it), or any free
    port if that one's taken."""
    import socket
    import zlib
    for port in (42002 + zlib.crc32(str(BASE).lower().encode()) % 2000, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue


def close_previous():
    """Only one Hive Mind at a time: end every other Python process showing a "Hive Mind" window."""
    killed = [pid for pid in win.window_pids("Hive Mind") if pid != os.getpid() and win.kill_if_python(pid)]
    if killed:
        win.release_every_key()  # an old copy may have been holding keys mid-walk


def main():
    win.set_app_id("HiveMind.BeeSwarmMacro")  # before any window exists
    recover.end()  # (an older copy closed by this one didn't crash)
    close_previous()
    App().run()
