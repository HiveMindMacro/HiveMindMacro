"""Windows plumbing: find the Roblox window, send scancode keys and mouse input, global hotkeys."""
import ctypes
import ctypes.wintypes as W
import os
import threading
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Physical pixels everywhere, so window coordinates match screenshots.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

# ---------------------------------------------------------------- window
def _exe_name(hwnd):
    pid = W.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    buf, n = ctypes.create_unicode_buffer(520), W.DWORD(520)
    kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
    kernel32.CloseHandle(h)
    return os.path.basename(buf.value).lower()


_ENUM = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)


def find_roblox():
    """Handle of the visible Roblox player window, or None."""
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and _exe_name(hwnd) == "robloxplayerbeta.exe":
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(_ENUM(cb), 0)
    return found[0] if found else None


def windows_menu():
    """The Windows Start menu or its search is open: keys and clicks go there instead of to Roblox."""
    return _exe_name(user32.GetForegroundWindow()) in ("startmenuexperiencehost.exe", "searchhost.exe", "searchapp.exe")


def client_rect(hwnd):
    """(x, y, width, height) of the window's client area in screen pixels."""
    r, p = W.RECT(), W.POINT(0, 0)
    user32.GetClientRect(hwnd, ctypes.byref(r))
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


def activate(hwnd):
    if user32.GetForegroundWindow() == hwnd:
        return
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE: back at its own size (only a rejoin maximizes, owner 2026-12-11)
    # Windows only lets the foreground process change focus; a synthetic Alt tap lifts that lock.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    if user32.GetForegroundWindow() == hwnd:
        return
    # Still refused (e.g. a freshly launched Roblox): share input with the foreground window's thread.
    fg = user32.GetForegroundWindow()
    ours, theirs = kernel32.GetCurrentThreadId(), user32.GetWindowThreadProcessId(fg, None)
    user32.AttachThreadInput(ours, theirs, True)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.AttachThreadInput(ours, theirs, False)
    time.sleep(0.15)
    if user32.GetForegroundWindow() != hwnd:
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE, then restore: Windows lets a restored window come forward
        time.sleep(0.2)
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.4)


# ---------------------------------------------------------------- input
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD), ("time", W.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", W.DWORD), ("u", _U)]


# name -> (scancode, extended). Roblox reads scancodes, which is why these are not virtual keys.
SC = {
    "w": (0x11, 0), "a": (0x1E, 0), "s": (0x1F, 0), "d": (0x20, 0),
    ",": (0x33, 0), ".": (0x34, 0), "pgup": (0x49, 1), "pgdn": (0x51, 1),
    "i": (0x17, 0), "o": (0x18, 0), "e": (0x12, 0), "r": (0x13, 0),
    "/": (0x35, 0), "backspace": (0x0E, 0), "esc": (0x01, 0), "enter": (0x1C, 0), "end": (0x4F, 1), "lshift": (0x2A, 0), "space": (0x39, 0), "l": (0x26, 0),
    **{str(n): (0x01 + n, 0) for n in range(1, 10)},
}
held = set()
_lock = threading.Lock()


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _key(name, up):
    sc, ext = SC[name]
    flags = 0x0008 | (0x0002 if up else 0) | (0x0001 if ext else 0)  # SCANCODE | KEYUP | EXTENDED
    _send(INPUT(1, _U(ki=KEYBDINPUT(0, sc, flags, 0, 0))))


moving = None  # called right before a walking key goes down or up: the game's map keeps count of your steps (chain.py)


def key_down(name):
    with _lock:
        if moving and name in "wasd" and name not in held:
            moving()
        _key(name, False)
        held.add(name)


def key_up(name):
    with _lock:
        if moving and name in "wasd" and name in held:
            moving()
        _key(name, True)
        held.discard(name)


def tap(name, hold=0.05):
    key_down(name)
    time.sleep(hold)
    key_up(name)


def type_text(text, delay=0.02):
    """Type text as Unicode characters (for chat boxes), not as game keys."""
    for ch in text:
        for up in (False, True):
            _send(INPUT(1, _U(ki=KEYBDINPUT(0, ord(ch), 0x0004 | (0x0002 if up else 0), 0, 0))))  # UNICODE
        time.sleep(delay)


def mouse_move(x, y):
    """Move the pointer with real mouse-move input (absolute, across all monitors). Roblox reads raw
    mouse input, so a SetCursorPos teleport can leave its buttons unaware the pointer arrived."""
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)  # virtual screen origin
    vw, vh = max(1, user32.GetSystemMetrics(78) - 1), max(1, user32.GetSystemMetrics(79) - 1)
    ax, ay = round((int(x) - vx) * 65535 / vw), round((int(y) - vy) * 65535 / vh)
    _send(INPUT(0, _U(mi=MOUSEINPUT(ax, ay, 0, 0x0001 | 0x8000 | 0x4000, 0, 0))))  # MOVE|ABSOLUTE|VIRTUALDESK


def cursor_at(x, y, tol=3):
    """True if the pointer is already within tol px of screen (x, y)."""
    p = W.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return abs(p.x - x) <= tol and abs(p.y - y) <= tol


def mouse_glide(x, y, steps=8, secs=0.08):
    """Move the pointer to (x, y) in small steps along a slight curve, easing in and out, like a hand moving
    a mouse (owner's idea): Roblox reliably sees the pointer arrive, where a single jump is sometimes missed."""
    p = W.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    x0, y0 = p.x, p.y
    bend = (y - y0) * 0.08, -(x - x0) * 0.08  # a little sideways bow, like a wrist turning
    for i in range(1, steps + 1):
        t = i / steps
        e = t * t * (3 - 2 * t)  # ease in/out
        arc = 4 * t * (1 - t)
        mouse_move(x0 + (x - x0) * e + bend[0] * arc, y0 + (y - y0) * e + bend[1] * arc)
        time.sleep(secs / steps)


def mouse_nudge(dx=1, dy=0):
    """A small relative move: the kind of movement Roblox's raw input reliably notices."""
    _send(INPUT(0, _U(mi=MOUSEINPUT(dx, dy, 0, 0x0001, 0, 0))))


def mouse_button(down):
    with _lock:
        _send(INPUT(0, _U(mi=MOUSEINPUT(0, 0, 0, 0x0002 if down else 0x0004, 0, 0))))
        (held.add if down else held.discard)("mouse")


def mouse_wheel(notches):
    """Scroll the wheel: positive = up, negative = down (120 per notch, one event per notch)."""
    for _ in range(abs(int(notches))):
        delta = (120 if notches > 0 else -120) & 0xFFFFFFFF  # mouseData is a DWORD: -120 as two's complement
        _send(INPUT(0, _U(mi=MOUSEINPUT(0, 0, delta, 0x0800, 0, 0))))
        time.sleep(0.012)


def wheel_units(units):
    """Scroll by `units` wheel units (120 = one notch; Roblox also takes parts of a notch and scrolls in
    proportion: 30 units moved a menu 25 px where 120 moved 100, 2026-12-08). Sent in pieces of at most 120."""
    while abs(units) >= 1:
        d = max(-120, min(120, int(units)))
        _send(INPUT(0, _U(mi=MOUSEINPUT(0, 0, d & 0xFFFFFFFF, 0x0800, 0, 0))))
        units -= d
        time.sleep(0.012)


def wheel_at(x, y, notches, units=None):
    """Scroll at screen (x, y): jump next to it, slide onto it and wiggle a little first, so Roblox knows the
    pointer is really over that menu (a cursor that just appears there sometimes doesn't get the scroll).
    Only once at the start: when the pointer is still there from the last scroll, it just scrolls."""
    p = W.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    if not (abs(p.x - x) <= 3 and abs(p.y - y) <= 3):
        mouse_move(x - 9, y - 6)
        time.sleep(0.03)
        mouse_glide(x, y)
        mouse_glide(x + 2, y + 1, steps=3, secs=0.04)
        mouse_glide(x, y, steps=3, secs=0.04)
        time.sleep(0.05)
    if units is None:
        mouse_wheel(notches)
    else:
        wheel_units(units)


def click(hold=0.08):
    mouse_button(True)
    time.sleep(hold)
    mouse_button(False)


def keep_awake(on):
    """While on, Windows doesn't turn the screen off or go to sleep by itself. Belongs to the thread that calls it and
    ends with Hive Mind; no power setting is changed."""
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (3 if on else 0))


def release_all():
    """Let go of everything; returns what was held so it can be pressed again after a pause."""
    was = set(held)
    for k in was:
        mouse_button(False) if k == "mouse" else key_up(k)
    return was


def let_go():
    """Key-up for Ctrl, Alt, Shift and the Windows key if Windows thinks they're down. Switching desktops (Ctrl+Win+arrow,
    Win+Tab) left Ctrl down in a remote desktop session, and the reset's Esc became Ctrl+Esc: the Start menu (12 times in a
    row on the owner's main, 2026-12-30)."""
    down = [vk for vk in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C) if user32.GetAsyncKeyState(vk) & 0x8000]
    if set(down) - {0xA0, 0xA1, 0xA2, 0xA3}:  # Alt or Windows let go alone opens a menu: a key that does nothing in between
        user32.keybd_event(0xE8, 0, 0, 0)
        user32.keybd_event(0xE8, 0, 2, 0)
    for vk in down:
        user32.keybd_event(vk, user32.MapVirtualKeyW(vk, 0), 2 | (vk in (0xA3, 0xA5, 0x5B, 0x5C)), 0)
    held.discard("lshift")
    return down


def release_every_key():
    """Key-up for every key the macro could have held: used after killing an old instance mid-walk."""
    for name in SC:
        _key(name, True)
    _send(INPUT(0, _U(mi=MOUSEINPUT(0, 0, 0, 0x0004, 0, 0))))
    held.clear()


def set_app_id(app_id):
    """Own taskbar group, so Windows shows our icon instead of python.exe's."""
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))


user32.SetWindowPos.argtypes = [W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
user32.MonitorFromWindow.argtypes = [W.HWND, W.DWORD]
user32.SetTimer.argtypes, user32.SetTimer.restype = [W.HWND, ctypes.c_size_t, W.UINT, ctypes.c_void_p], ctypes.c_size_t
user32.KillTimer.argtypes = [W.HWND, ctypes.c_size_t]
user32.MonitorFromWindow.restype = W.HANDLE
user32.GetMonitorInfoW.argtypes = [W.HANDLE, ctypes.c_void_p]


def set_opacity(hwnd, alpha):
    """Whole-window see-through (0..1) via a layered window; 1 turns it back off."""
    GWL_EXSTYLE, WS_EX_LAYERED = -20, 0x80000
    style = user32.GetWindowLongW(W.HWND(hwnd), GWL_EXSTYLE)
    if alpha >= 0.999:
        user32.SetWindowLongW(W.HWND(hwnd), GWL_EXSTYLE, style & ~WS_EX_LAYERED)
        return
    user32.SetWindowLongW(W.HWND(hwnd), GWL_EXSTYLE, style | WS_EX_LAYERED)
    user32.SetLayeredWindowAttributes(W.HWND(hwnd), 0, int(255 * max(0.3, alpha)), 2)  # LWA_ALPHA


def copy_image(path):
    """Put a picture on the clipboard as a bitmap (CF_DIB), so it pastes into Discord, Paint etc."""
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.open(path).convert("RGB").save(buf, "BMP")
    data = buf.getvalue()[14:]  # a DIB is the BMP without its 14-byte file header
    k32 = ctypes.windll.kernel32
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    h = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    ptr = k32.GlobalLock(h)
    ctypes.memmove(ptr, data, len(data))
    k32.GlobalUnlock(h)
    for _ in range(10):  # another app can hold the clipboard for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("The clipboard is busy")
    try:
        user32.EmptyClipboard()
        user32.SetClipboardData(8, h)  # CF_DIB; the clipboard owns h now
    finally:
        user32.CloseClipboard()


def place_window(hwnd, w, h, on_top=None, anchor=None):
    """Size (logical px, scaled for the window's DPI) and optionally pin a window, straight through Win32.
    pywebview's resize/on_top touch the WinForms window from the API thread, which froze and crashed Hive Mind
    when leaving mini mode (2026-12-07); SetWindowPos is safe from any thread. anchor="topright" keeps the
    window's top-right corner where it was (mini mode sits in the corner it was opened from)."""
    try:
        scale = user32.GetDpiForWindow(hwnd) / 96 or 1
    except Exception:
        scale = 1
    pw, ph = int(w * scale), int(h * scale)
    r = W.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    x, y = (r.right - pw, r.top) if anchor == "topright" else (r.left, r.top)
    # Keep it on the monitor it's on (a big window shrunk from the right edge must not go off-screen).
    mon = user32.MonitorFromWindow(hwnd, 2)
    info = (ctypes.c_long * 10)()
    info[0] = 40
    if user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        wl, wt, wr, wb = info[5], info[6], info[7], info[8]  # work area
        x = max(wl, min(x, wr - pw))
        y = max(wt, min(y, wb - ph))
    after = W.HWND(-1 if on_top else -2) if on_top is not None else None  # TOPMOST / NOTOPMOST
    flags = 0x0010 | (0 if on_top is not None else 0x0004)  # NOACTIVATE (+ NOZORDER when not changing it)
    user32.SetWindowPos(hwnd, after, x, y, pw, ph, flags)


def set_on_top(hwnd, on, under=None):
    """Keep a window above the others, or not, where it is (safe from any thread, see place_window).
    under: when letting go, slide it behind this window; otherwise it stays in front of it until that one is clicked."""
    # "Not on top" first: Windows says yes to a fresh window's first "on top" but does nothing (2026-12-24)
    for after in (-2, -1) if on else (under or -2,):
        user32.SetWindowPos(hwnd, W.HWND(after), 0, 0, 0, 0, 0x0013)  # NOSIZE | NOMOVE | NOACTIVATE


def is_on_top(hwnd):
    return bool(user32.GetWindowLongW(W.HWND(hwnd), -20) & 8)  # GWL_EXSTYLE, WS_EX_TOPMOST


def covers(hwnd, other):
    """True if the window lies over part of the other window's inside (not when minimized)."""
    r = W.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    x, y, w, h = client_rect(other)
    return min(r.right, x + w) - max(r.left, x) > 20 and min(r.bottom, y + h) - max(r.top, y) > 20


def display_scale(hwnd=None):
    """Windows' display scale in % on the monitor this window is on (None: the main one), as it's set right now."""
    try:
        user32.MonitorFromWindow.restype = W.HMONITOR
        x, y = W.UINT(), W.UINT()
        mon = W.HMONITOR(user32.MonitorFromWindow(W.HWND(hwnd or 0), 2 if hwnd else 1))
        if ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(x), ctypes.byref(y)) == 0:
            return round(x.value / 96 * 100)
    except Exception:
        pass
    return 100  # can't tell: don't keep anyone out


def window_size(hwnd):
    """(width, height) in logical px (DPI-scaled back), so place_window can put it back the same."""
    r = W.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    try:
        scale = user32.GetDpiForWindow(hwnd) / 96 or 1
    except Exception:
        scale = 1
    return int((r.right - r.left) / scale), int((r.bottom - r.top) / scale)


def own_window(title):
    """Handle of this process's top-level window with this title, or None."""
    found, me = [], os.getpid()

    def cb(hwnd, _):
        pid = W.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        n = user32.GetWindowTextLengthW(hwnd)
        if pid.value == me and n == len(title):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == title:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(_ENUM(cb), 0)
    return found[0] if found else None


def set_window_icon(hwnd, ico_path):
    """Title-bar and taskbar icon from a .ico file (WM_SETICON with small and large sizes)."""
    user32.LoadImageW.restype = W.HANDLE
    user32.SendMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    for which, metric in ((1, 11), (0, 49)):  # ICON_BIG / SM_CXICON, ICON_SMALL / SM_CXSMICON
        size = user32.GetSystemMetrics(metric)
        h = user32.LoadImageW(None, str(ico_path), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if h:
            user32.SendMessageW(hwnd, 0x0080, which, h)  # WM_SETICON


def window_pids(title):
    """PIDs of Python processes that own a top-level window with exactly this title."""
    pids = set()

    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n == len(title):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == title and _exe_name(hwnd).startswith("python"):
                pid = W.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pids.add(pid.value)
        return True

    user32.EnumWindows(_ENUM(cb), 0)
    return pids


def kill_if_python(pid):
    """Terminate process `pid` only if it's a Python interpreter (so a reused PID can't hit something else)."""
    h = kernel32.OpenProcess(0x1001, False, int(pid))  # TERMINATE | QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        buf, n = ctypes.create_unicode_buffer(520), W.DWORD(520)
        kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        if not os.path.basename(buf.value).lower().startswith("python"):
            return False
        ok = bool(kernel32.TerminateProcess(h, 0))
        kernel32.WaitForSingleObject(h, 3000)
        return ok
    finally:
        kernel32.CloseHandle(h)


def press_again(keys):
    for k in keys:
        mouse_button(True) if k == "mouse" else key_down(k)


# ---------------------------------------------------------------- global hotkeys
_VK_NAMES = {"Insert": 0x2D, "Delete": 0x2E, "Home": 0x24, "End": 0x23, "PageUp": 0x21, "PageDown": 0x22,
             "Pause": 0x13, "ScrollLock": 0x91, "Backspace": 0x08, "Enter": 0x0D, " ": 0x20,
             "ArrowLeft": 0x25, "ArrowUp": 0x26, "ArrowRight": 0x27, "ArrowDown": 0x28, "CapsLock": 0x14,
             "NumLock": 0x90}


def parse_hotkey(text):
    """'Ctrl+Shift+F1' -> (modifiers, vk) or None."""
    mods, *_, key = [""] + str(text).split("+")
    m = 0x4000  # MOD_NOREPEAT
    for part in str(text).split("+")[:-1]:
        m |= {"Alt": 1, "Ctrl": 2, "Shift": 4}.get(part, 0)
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return m, 0x6F + int(key[1:])
    if key in _VK_NAMES:
        return m, _VK_NAMES[key]
    if len(key) == 1:
        vk = user32.VkKeyScanW(ord(key)) & 0xFF
        return (m, vk) if vk != 0xFF else None
    return None


class Hotkeys(threading.Thread):
    """RegisterHotKey must happen on the thread that pumps messages, so this thread owns them. log(text, "warn"),
    if given, is told about a key that can't be used (called on a thread of its own). A key somebody else holds is tried again
    every second: after Hive Mind's own restart button the old copy still had F3, F4 and F5 (2026-12-26, no stop key at all)."""

    def __init__(self, log=None):
        super().__init__(daemon=True)
        self.log = log
        self.tid = None
        self.pending = {}
        self.ready = threading.Event()

    def set(self, mapping):  # {"F1": callback}
        self.pending = dict(mapping)
        self.ready.wait(2)
        user32.PostThreadMessageW(self.tid, 0x0400 + 1, 0, 0)

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        msg, active, taken, tries, timer = W.MSG(), {}, {}, 0, 0  # taken = {id: (hotkey, its text, callback)} still to get

        def warn(text, why):
            if self.log:
                threading.Thread(target=self.log, daemon=True, args=(f"The hotkey {text} doesn't work: {why}. Pick another one in the settings", "warn")).start()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create the queue
        self.ready.set()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0400 + 1:
                for i in active:
                    user32.UnregisterHotKey(None, i)
                active, taken, tries = {}, {}, 0
                for i, (text, cb) in enumerate(self.pending.items(), 1):
                    hk = parse_hotkey(text)
                    if hk and user32.RegisterHotKey(None, i, hk[0], hk[1]):
                        active[i] = cb
                    elif hk:
                        taken[i] = hk, text, cb
                    elif text:
                        warn(text, "that key can't be a hotkey")
                if taken and not timer:
                    timer = user32.SetTimer(None, 0, 1000, None)
            elif msg.message == 0x0113 and timer:  # WM_TIMER
                tries += 1
                for i, (hk, text, cb) in list(taken.items()):
                    if user32.RegisterHotKey(None, i, hk[0], hk[1]):
                        active[i] = cb
                        del taken[i]
                    elif tries == 10:
                        warn(text, "another program is using it")
                if not taken:
                    user32.KillTimer(None, timer)
                    timer = 0
            elif msg.message == 0x0312 and msg.wParam in active:  # WM_HOTKEY
                threading.Thread(target=active[msg.wParam], daemon=True).start()
