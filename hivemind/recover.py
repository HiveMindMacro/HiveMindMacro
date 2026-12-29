"""Starting again by itself after an error or a crash (owner, 2026-12-29): the macro ended with an error, or Hive Mind itself
closed while the macro ran -> Hive Mind opens again, rejoins Roblox if that's needed and starts the macro. The third time
within 10 minutes it stays stopped. F5, Stop, ?stop, closing the window and updating are not errors.

settings/recover.json: {"pid": Hive Mind's process while its macro runs, else null, "crashes": [when], "why", "rejoin", "last"}
A crash can't be noticed by the program that crashed: `main.py --watch <pid>` waits beside it for its process to end (no
window; it ends with it)."""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = BASE / "settings" / "recover.json"
WITHIN, MOST = 600, 3  # the third within 10 minutes is the last


def read():
    try:
        d = json.loads(FILE.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write(**new):
    d = {**read(), **new}
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps(d), "utf-8")
    except OSError:
        pass
    return d


def end():
    """The macro isn't running (any more): Hive Mind closing now is no crash."""
    if read().get("pid"):
        write(pid=None)


def failed(why, rejoin=False, last=None, now=None):
    """Note an error or crash. True: start again; False: that was the third within 10 minutes."""
    now = now or time.time()
    times = [t for t in read().get("crashes") or [] if 0 <= now - t < WITHIN] + [now]
    write(pid=None, crashes=times, why=str(why)[:500], rejoin=bool(rejoin), last=last)
    return len(times) < MOST


def open_again(*args):
    subprocess.Popen([sys.executable, str(BASE / "main.py"), *args], cwd=str(BASE),
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def watch(pid):
    """main.py --watch: wait for Hive Mind's process to end; if its macro was still running, that was a crash."""
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x100000, False, int(pid))  # SYNCHRONIZE
    if h:
        k.WaitForSingleObject(ctypes.c_void_p(h), 0xFFFFFFFF)
    if read().get("pid") == int(pid):
        open_again("--recover" if failed("Hive Mind closed unexpectedly", rejoin=False) else "--gave-up")


class Recovery:
    def __init__(self, app):
        self.app, self.watcher = app, None

    def on(self):
        return self.app.macro.cfg("settings.recover", True)

    def begin(self, fresh):
        """The macro starts. fresh: by you, so earlier errors don't count any more."""
        if not self.on():
            return end()
        write(pid=os.getpid(), **({"crashes": []} if fresh else {}))
        if self.watcher is None or self.watcher.poll() is not None:
            self.watcher = subprocess.Popen([sys.executable, str(BASE / "main.py"), "--watch", str(os.getpid())], cwd=str(BASE),
                                            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)

    def after(self, why, rejoin):
        """The macro ended with an error: open Hive Mind again, which starts it (carry_on)."""
        m = self.app.macro
        if not self.on() or rejoin and not m.cfg("settings.autoReconnect", True):
            return
        if not failed(why, rejoin, self.app.bot.last):
            return self.gave_up()
        m.log(f"Restarting Hive Mind to carry on ({m.cfg('hotkeys.stop', 'F5')} stops that)", "warn")

        def go():
            if m.cancel_ev.wait(3):
                m.log("Not started again: you stopped it", "warn")
            else:
                self.app.restart("--recover")
        threading.Thread(target=go, daemon=True).start()

    def gave_up(self):
        why = f"Stopped with an error {MOST} times in 10 minutes, so it stays stopped now. The last one: {read().get('why', '?')}"
        self.app.macro.log(why, "err")
        self.app.macro.notify("disconnects", "Stopped for good", why, "err", shot=True)
        self.app.js("showError", "Hive Mind stopped", why)

    def carry_on(self):
        """Opened again after an error: the macro starts by itself in 10 s, unless you stop it."""
        m, d = self.app.macro, read()
        text = f"Back after an error ({d.get('why', '?')})"
        m.log(f"{text}: the macro starts in 10 s ({m.cfg('hotkeys.stop', 'F5')} stops that)", "warn")
        m.notify("disconnects", "Starting again", f"{text}. Error {len(d.get('crashes') or [])} of {MOST} in 10 minutes.", "warn")
        if m.cancel_ev.wait(10):
            m.log("Not started again: you stopped it", "warn")
            return
        if m.state in ("running", "paused"):  # you started it already
            return
        m.recovering = "rejoin" if d.get("rejoin") else "look"
        if not m.start():
            m.recovering = None
