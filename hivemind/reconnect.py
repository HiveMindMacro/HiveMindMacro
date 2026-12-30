"""Disconnect detection and rejoining (Natro's DisconnectCheck/CloseRoblox/claimHiveSlot, simplified).

Rejoin = close Roblox, open the private server through the roblox:// deeplink, wait for the window and then
for the game to finish loading (the Honey number on the top bar becomes readable), then claim a hive."""
import ctypes
import os
import re
import subprocess
import time

import numpy as np

from . import fastflags, ocr, tasks, win
from .game import SLOT_GAP, Stop

PLACE_ID = 1537690962  # Bee Swarm Simulator
# Not "reconnect" on its own: the dialog's title says "Disconnected" anyway, and Hive Mind's own window over Roblox
# (its Settings say "Auto reconnect") read as a disconnect on a small screen (owner, 2026-12-18)
_DISCONNECT_WORDS = ("disconnected", "lost connection", "error code", "you were kicked", "been kicked",
                     "same account launched", "server is shutting down")


def server_code(link):
    """("LinkCode" | "ShareCode" | None, code) from a private server or share link."""
    link = link or ""
    m = re.search(r"privateServerLinkCode=([\w-]+)", link)
    if m:
        return "LinkCode", m.group(1)
    # "share?code=..&type=Server" and the address bar's "share-links?code=..", in either order
    m = re.search(r"share(?:-links)?\?(?:.*&)?code=([\w-]+)", link)
    if m and re.search(r"[?&]type=Server\b", link):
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


def _runs(on, min_len):
    """[(start, end)] of the True stretches at least min_len long."""
    out, start = [], None
    for i, v in enumerate(list(on) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_len:
                out.append((start, i))
            start = None
    return out


def play_button(img):
    """(x, y) of the middle of a game page's big blue Play button (Roblox blue 51, 95, 255; at least 200 x 40 px)
    in a screenshot, or None."""
    a = img[..., :3].astype(int)
    m = (np.abs(a[..., 0] - 51) < 30) & (np.abs(a[..., 1] - 95) < 30) & (a[..., 2] > 220)
    for y0, y1 in _runs(m.sum(1) >= 200, 40):
        cols = _runs(m[y0:y1].sum(0) >= (y1 - y0) * 0.5, 40)  # the white triangle splits it in two
        if cols and cols[-1][1] - cols[0][0] >= 200:
            return (cols[0][0] + cols[-1][1]) // 2, (y0 + y1) // 2
    return None


def browser_play(ctl, url):
    """Open the game's web page in the browser and click its Play button (owner, 2026-12-18): the website starts
    Roblox with your login, where a bare roblox:// link opened a signed-out player. True once clicked."""
    from PIL import Image, ImageGrab
    os.startfile(url)
    vx, vy = win.user32.GetSystemMetrics(76), win.user32.GetSystemMetrics(77)  # the virtual screen's corner
    for _ in range(20):
        ctl.sleep(1)
        # only in the window in front, the page just opened: another browser window with an old Bee Swarm page got
        # its Play button clicked instead (owner, 2026-12-18)
        r = win.W.RECT()
        win.user32.GetWindowRect(win.user32.GetForegroundWindow(), ctypes.byref(r))
        img = np.asarray(ImageGrab.grab(all_screens=True).convert("RGB"))
        x0, y0 = max(0, r.left - vx), max(0, r.top - vy)
        hit = play_button(img[y0:max(y0, r.bottom - vy), x0:max(x0, r.right - vx)])
        if hit:
            win.mouse_move(vx + x0 + hit[0], vy + y0 + hit[1])
            ctl.sleep(0.3)
            win.click()
            return True
    try:  # what was there instead (only this window, only on this PC): it failed for 20 minutes once (2026-12-18)
        from .scan import SETTINGS
        Image.fromarray(img[y0:max(y0, r.bottom - vy), x0:max(x0, r.right - vx)]).save(SETTINGS / "no_play_button.jpg")
        ctl.log("Didn't find the Play button; what was on screen is in settings/no_play_button.jpg", "info")
    except Exception:
        pass
    return False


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


def close_roblox(ctl, ask=True):
    """Leave politely (Esc, L, Enter, as Natro does; ask=False: not at a kick's dialog, which takes no keys), then end every
    Roblox player process. A window that won't close is minimized: joining works beside it (owner, 2026-12-26)."""
    hwnd = win.find_roblox()
    if hwnd and ask:
        try:
            win.activate(hwnd)
            for k in ("esc", "l", "enter"):
                if k in win.SC:
                    win.tap(k)
                    ctl.sleep(0.3)
        except Stop:
            raise  # stopped: leave Roblox open
        except Exception:
            pass
    subprocess.run(["taskkill", "/F", "/IM", "RobloxPlayerBeta.exe"], capture_output=True)
    ctl.sleep(5)  # Natro waits too: relaunching straight away can hit error 264
    if win.find_roblox():
        win.user32.PostMessageW(win.find_roblox(), 0x10, 0, 0)  # WM_CLOSE
        ctl.sleep(3)
    if win.find_roblox():
        win.user32.ShowWindow(win.find_roblox(), 6)
        ctl.log("Roblox can't be closed from here (is it running as administrator?): minimized it, joining again anyway", "warn")


def signed_out(g):
    """Roblox's own Sign In / Create Account screen is showing (the player has no login)."""
    try:
        text = " ".join(t for t, _ in ocr._windows(np.clip(g.refresh(restore=False).shot(0, 0, g.w, g.h), 0, 255)
                                                   .astype(np.uint8), 1, False)).lower()
    except Exception:
        return False
    return "create account" in text and "sign in" in text


def loaded(g):
    """The game is in: the top bar's Honey number reads."""
    try:
        g.refresh()
        return g.honey() is not None
    except Exception:
        return False


def _line_up(g, ctl):
    """Run forward until stopped (the hive wall), then the same line-up every route home ends with (HOME): back off
    the wall, right into the red-cannon end wall, back a little more, which leaves you in the lane where each
    pad's E prompt shows as you walk left (owner, 2026-12-09: reuse what returning from Pine Tree does)."""
    from .game import HOME
    from .players import _sweep
    _sweep(g, "w", 30)
    g.run_path(HOME, glide=False)  # as in walk_home


def _read(g):
    """"mine" (Make Honey), "free" (Claim Hive) or "taken" (anything else: another player's trade prompt)."""
    text = g.prompt_text()
    return "mine" if ocr.similar(text, "Make Honey") else "free" if ocr.similar(text, "Claim Hive") else "taken"


def _pads(g, ctl, stop_at=None):
    """Hold left along the lane from the red-cannon end, pad by pad. At each pad (or only at pad `stop_at`) let go and
    yield (pad number, what it says). Hive slot numbers are these pad numbers: 1 = by the red cannon. A pad's number
    comes from how far along the lane its prompt showed (pad 1 is ~4 tiles from the end wall, then one every SLOT_GAP),
    not from counting prompts: over RDP the screen is read slowly and prompts were missed, so it claimed one hive and
    took it for another (owner, 2026-12-18)."""
    g.moved = True
    clock = getattr(g, "clock", time.time)  # (paused time isn't walking)
    pad, was_on, walked, last = 0, False, 0.0, clock()
    win.key_down("a")
    try:
        while pad < 6 and walked < (5 * SLOT_GAP + 8) * 4:  # as far as the row goes, whatever was missed
            ctl.sleep(0.02)
            now = clock()
            step = g.speed() * (now - last)
            walked, last = walked + step, now
            on = g.e_key()
            if on and not was_on:
                at = max(1, min(6, round((walked / 4 - 4.1) / SLOT_GAP) + 1))
                pad = max(pad + 1, at)
                if stop_at is None or pad == stop_at:
                    win.key_up("a")
                    ctl.sleep(0.3)
                    yield pad, _read(g) if g.e_key() else "taken"
                    win.key_down("a")
                    last = clock()
                elif pad > stop_at:
                    return
            was_on = on
    finally:
        win.key_up("a")


def claim_hive(g, ctl, want=None, fallback=True):
    """After joining (owner's route, 2026-12-09): forward to the hive wall, line up like a trip home ends, then
    left pad by pad to your hive slot (settings.hiveSlot, or `want`: ?claim s4). Free: claim it. Taken: back right to
    the end wall and left again pad by pad, claiming the first free one (the setting follows); without `fallback`
    (?claim) a taken slot is only reported."""
    g.refresh()
    g.focus()  # a freshly launched Roblox window doesn't have keyboard focus
    asked = want is not None
    want = max(1, min(6, int(want if asked else ctl.cfg("settings.hiveSlot", 1) or 1)))
    _line_up(g, ctl)
    for pad, r in _pads(g, ctl, stop_at=want):
        if r in ("mine", "free"):
            if r == "free":
                win.tap("e")
                ctl.sleep(1.5)
            ctl.log("Already have a hive" if r == "mine" else f"Claimed hive slot {want}", "ok")
            set_setting = getattr(ctl, "set_setting", None)
            if asked and set_setting:
                set_setting("settings.hiveSlot", want)  # ?claim: every route starts from the slot just claimed
            return True
    if not fallback:
        ctl.log(f"Hive slot {want} is taken", "warn")
        return False
    ctl.log(f"Hive slot {want} is taken: looking for the first free one", "warn")
    g.walk(60, ["d"])  # back to the red-cannon end wall, still in the lane
    for pad, r in _pads(g, ctl):
        if r in ("mine", "free"):
            if r == "free":
                win.tap("e")
                ctl.sleep(1.5)
            ctl.log(f"Hive slot {want} was taken; {'claimed' if r == 'free' else 'the server kept yours in'} "
                    f"slot {pad}", "warn")
            set_setting = getattr(ctl, "set_setting", None)
            if set_setting:
                set_setting("settings.hiveSlot", pad)  # every route starts from this slot
            notify = getattr(ctl, "notify", None)
            if notify:
                notify("disconnects", "Hive slot changed", f"Slot {want} was taken, so it claimed slot {pad} "
                       "and switched Hive Mind's hive slot to match.", "warn")
            return True
    ctl.log("No free hive found", "err")
    return False


def join_url(link, attempt, ctl):
    """What to open for this try. The private server first; after 3 failed tries, a public server if
    "Public fallback" is on. "Browser" opens the https link in the web browser instead of the deeplink."""
    private = bool(server_code(link)[0])
    if private and attempt > 3 and ctl.cfg("settings.publicFallback", True):
        private = False
    if not private:
        # the game's page and its Play button (owner, 2026-12-18): a bare roblox://placeID link, as Natro does it,
        # opened a signed-out player after a Roblox update; the website starts Roblox with your login
        return f"https://www.roblox.com/games/{PLACE_ID}/Bee-Swarm-Simulator", "public"
    if ctl.cfg("settings.joinMethod", "Deeplink") == "Browser" and link.startswith("http"):
        return link, "private (browser)"
    return deeplink(link), "private"


def rejoin(g, ctl, attempts=5, public=False):
    """Close Roblox and join the private server from settings (or a public server). True once loaded.
    public: a public server whatever the settings say (Text training's "New public server": new names)."""
    link = "" if public else ctl.cfg("settings.privateServer", "") or ""
    if link.strip() and not server_code(link)[0]:
        ctl.log("That private server link isn't one Hive Mind knows, so it joins a public server. Copy the link again "
                "from the game's Servers tab (Settings > Reconnect).", "warn")
    for attempt in range(1, attempts + 1):
        url, kind = join_url(link, attempt, ctl)
        ctl.status(f"Reconnecting (try {attempt})")
        ctl.log(f"Reconnecting to a {kind} server (try {attempt})", "warn")
        close_roblox(ctl, ask=not disconnected(g))
        old = win.find_roblox()  # None, unless it couldn't be closed
        fastflags.again(ctl)
        if kind == "public":
            if not browser_play(ctl, url):
                ctl.log("Didn't find the Play button on the game's page", "warn")
                continue
        elif url.startswith("http"):
            os.startfile(url)  # the browser hands it to Roblox
        else:
            launch(url)
        t0 = time.time()
        while (hwnd := win.find_roblox()) in (None, old) and time.time() - t0 < (60 if hwnd else 240):  # Roblox may update first
            ctl.sleep(1)
        if not hwnd or hwnd == old and disconnected(g):  # (the old window's honey still reads behind the dialog)
            continue
        # The new Roblox window is maximized (owner, 2026-12-10/11: only after a rejoin, never otherwise; a
        # rejoined Roblox could open minimized or small)
        win.user32.ShowWindow(win.find_roblox(), 3)
        t0 = time.time()
        while time.time() - t0 < 180:
            ctl.sleep(2)
            hwnd = win.find_roblox()
            if hwnd and not win.user32.IsZoomed(hwnd):
                win.user32.ShowWindow(hwnd, 3)  # maximized all the way in: Roblox resizes itself while starting (owner)
            if signed_out(g):
                # the player itself is signed out (after a Roblox update, 2026-12-18): every try lands here, and
                # only the owner can sign in
                ctl.log("Roblox opened on its sign-in screen: sign in to Roblox yourself, then try again", "err")
                return False
            if loaded(g):
                # let the character and the map finish loading: 3 s here, longer on a PC that took long to get this far (the
                # laptop looked for hives that weren't there yet, 2026-12-29)
                ctl.sleep(max(3, min(20, (time.time() - t0) / 5)))
                win.user32.ShowWindow(win.find_roblox(), 3)  # still maximized once loaded (Roblox can resize itself)
                win.activate(win.find_roblox())
                tasks.mark("rejoin")  # (Daily rejoin counts from here)
                ctl.log(f"Rejoined after {attempt} {'try' if attempt == 1 else 'tries'}", "ok")
                return True
            if not win.find_roblox():
                break
    return False
