"""Disconnect detection and rejoining (Natro's DisconnectCheck/CloseRoblox/claimHiveSlot, simplified).

Rejoin = close Roblox, open the private server through the roblox:// deeplink, wait for the window and then
for the game to finish loading (the Honey number on the top bar becomes readable), then claim a hive."""
import os
import re
import subprocess
import time

from . import ocr, win
from .game import SLOT_GAP

PLACE_ID = 1537690962  # Bee Swarm Simulator
_DISCONNECT_WORDS = ("disconnected", "lost connection", "error code", "you were kicked", "reconnect",
                     "same account launched", "server is shutting down")


def server_code(link):
    """("LinkCode" | "ShareCode" | None, code) from a private server or share link."""
    link = link or ""
    m = re.search(r"privateServerLinkCode=([A-Za-z0-9]+)", link)
    if m:
        return "LinkCode", m.group(1)
    m = re.search(r"share\?code=([A-Za-z0-9]+).*type=Server", link)
    if m:
        return "ShareCode", m.group(1)
    return None, None


def deeplink(link):
    kind, code = server_code(link)
    if kind == "LinkCode":
        return f"roblox://placeID={PLACE_ID}&linkcode={code}"
    if kind == "ShareCode":
        return f"roblox://navigation/share_links?code={code}&type=Server"
    return f"roblox://placeID={PLACE_ID}"  # public server


def launch(url):
    """Open a roblox:// link with whatever is registered for it (Roblox, Bloxstrap, Fishstrap...). Run
    directly from the registry's command line: os.startfile() on the link silently did nothing here."""
    import shlex
    import winreg
    for root, key in ((winreg.HKEY_CURRENT_USER, r"Software\Classes\roblox\shell\open\command"),
                      (winreg.HKEY_CLASSES_ROOT, r"roblox\shell\open\command")):
        try:
            with winreg.OpenKey(root, key) as k:
                cmd = winreg.QueryValueEx(k, "")[0]
        except OSError:
            continue
        args = [a.replace("%1", url) for a in shlex.split(cmd, posix=False)]
        args = [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a for a in args]
        subprocess.Popen(args, creationflags=subprocess.DETACHED_PROCESS)
        return
    os.startfile(url)


def disconnected(g):
    """True if Roblox is gone or shows a disconnect/error dialog (read with OCR in the middle of the screen)."""
    hwnd = win.find_roblox()
    if not hwnd:
        return True
    try:
        g.refresh()
        mid = g.shot(g.w // 2 - 300, g.h // 2 - 200, 600, 400)
        text = ocr.text(mid, scale=1.5).lower()
    except Exception:
        return False
    return any(w in text for w in _DISCONNECT_WORDS)


def close_roblox(ctl):
    """Leave politely (Esc, L, Enter, as Natro does), then end every Roblox player process."""
    hwnd = win.find_roblox()
    if hwnd:
        try:
            win.activate(hwnd)
            for k in ("esc", "l", "enter"):
                if k in win.SC:
                    win.tap(k)
                    ctl.sleep(0.3)
        except Exception:
            pass
    subprocess.run(["taskkill", "/F", "/IM", "RobloxPlayerBeta.exe"], capture_output=True)
    ctl.sleep(5)  # Natro waits too: relaunching straight away can hit error 264


def loaded(g):
    """The game is in: the top bar's Honey number reads."""
    try:
        g.refresh()
        return g.honey() is not None
    except Exception:
        return False


def claim_hive(g, ctl):
    """After joining: claim your hive slot (settings.hiveSlot), or the first free one if
    it's taken, as Natro does. From spawn (in front of the hives, facing them): up to the row, into the
    lane 4.2 tiles off the hives, to the red-cannon end, then sweep left reading each E prompt with OCR.
    Unclaimed hives say "Claim Hive"; they're counted from the red-cannon end (route slot 1, 2, ...)."""
    g.refresh()
    g.focus()  # a freshly launched Roblox window doesn't have keyboard focus
    want = 7 - g.route_slot()  # left-to-right position: facing the hives, 1 = left ... 6 = right by the red cannon
    order = sorted(range(1, 7), key=lambda s: (abs(s - want), s))  # wanted slot first, then the nearest
    for slot in order:  # left-to-right positions; hive slot numbers are 7 - this
        r = _try_slot(g, ctl, slot)
        if r == "mine":
            ctl.log("Already have a hive", "ok")
            return True
        if r == "claimed":
            if slot != want:
                ctl.log(f"Hive slot {7 - want} was taken; claimed slot {7 - slot}", "warn")
                set_setting = getattr(ctl, "set_setting", None)
                if set_setting:
                    set_setting("settings.hiveSlot", 7 - slot)
                notify = getattr(ctl, "notify", None)
                if notify:
                    notify("disconnects", "Hive slot changed", f"Slot {7 - want} was taken, so it claimed slot {7 - slot} "
                           "and switched Hive Mind's hive slot to match.", "warn")
            else:
                ctl.log(f"Claimed hive slot {7 - slot}", "ok")
            return True
    ctl.log("No free hive found", "err")
    return False


def _to_spawn(g, ctl):
    """Without a hive, resetting puts you back on the spawn point, camera square to the hive row."""
    for k in ("esc", "r", "enter"):
        win.tap(k)
        ctl.sleep(0.3)
    ctl.sleep(7)


def _try_slot(g, ctl, slot):
    """From spawn (lined up with left-to-right pad 3, hive slot 4: measured 2026-12-06, the Claim Hive prompt is 12-13
    tiles straight ahead there and at whole slot widths either side), step sideways to `slot`, then walk
    up to its hive a tile at a time reading the E prompt. "claimed" / "mine" / None."""
    _to_spawn(g, ctl)
    side = (slot - 3) * SLOT_GAP
    if side:
        g.walk(abs(side), ["d" if side > 0 else "a"])
    seen = []
    for step in range(18):
        g.walk(1, ["w"])
        ctl.sleep(0.25)
        if not g.e_key():
            continue
        text = g.prompt_text()
        seen.append(text)
        if ocr.similar(text, "Make Honey"):
            return "mine"
        if ocr.similar(text, "Claim Hive"):
            win.tap("e")
            ctl.sleep(1.5)
            return "claimed"
    ctl.log(f"Hive slot {slot}: no Claim Hive prompt (saw {seen or 'no prompts'})", "info")
    return None


def join_url(link, attempt, ctl):
    """What to open for this try. The private server first; after 3 failed tries, a public server if
    "Public fallback" is on. "Browser" opens the https link in the web browser instead of the deeplink."""
    private = bool(server_code(link)[0])
    if private and attempt > 3 and ctl.cfg("settings.publicFallback", True):
        private = False
    if not private:
        return f"roblox://placeID={PLACE_ID}", "public"
    if ctl.cfg("settings.joinMethod", "Deeplink") == "Browser" and link.startswith("http"):
        return link, "private (browser)"
    return deeplink(link), "private"


def rejoin(g, ctl, attempts=5):
    """Close Roblox and join the private server from settings (or a public server). True once loaded."""
    link = ctl.cfg("settings.privateServer", "") or ""
    for attempt in range(1, attempts + 1):
        url, kind = join_url(link, attempt, ctl)
        ctl.status(f"Reconnecting (try {attempt})")
        ctl.log(f"Reconnecting to a {kind} server (try {attempt})", "warn")
        close_roblox(ctl)
        if url.startswith("http"):
            os.startfile(url)  # the browser hands it to Roblox
        else:
            launch(url)
        t0 = time.time()
        while not win.find_roblox() and time.time() - t0 < 240:  # Roblox may update first
            ctl.sleep(1)
        if not win.find_roblox():
            continue
        t0 = time.time()
        while time.time() - t0 < 180:
            ctl.sleep(2)
            if loaded(g):
                ctl.sleep(3)  # let the character finish spawning
                win.activate(win.find_roblox())
                ctl.log(f"Rejoined after {attempt} {'try' if attempt == 1 else 'tries'}", "ok")
                return True
            if not win.find_roblox():
                break
    return False
