"""Sticker Book reader (Player Snapshot step, owner 2026-12-09). The book shows only pictures: clicking a sticker
would show its name but also a Discard button, so stickers are never clicked. Instead each slot is matched against
the wiki's pictures (hivemind/data/stickers/, from tools/fetch_stickers.py): every picture is placed in the cell at
a few sizes and small shifts, and scored with a correlation that ignores brightness and contrast, so a faded slot
(that sticker is stuck on your hive) matches the same picture as a bright one."""
import json
from pathlib import Path

import numpy as np
from PIL import Image

from . import ocr, win

DATA = Path(__file__).resolve().parent / "data"
PANEL = np.array([217, 205, 67])  # the book's yellow, between the cells
SLOT = np.array([180, 171, 56])   # a slot's olive background
SCROLL_X = 292                    # scroll here: inside the book but right of the last column, so the cursor
                                  # never sits on a sticker while it is read (it made slots "Unknown", owner)
R = 30                            # cells are compared at 30 x 30 (60 px at 1920x1009)
MIN_SCORE = 0.38                  # below this a slot is "Unknown sticker" rather than a guess
FADED = 0.4                       # blend below this: a faded slot (that sticker is on your hive)
_V = None


def _variants():
    """Every picture at 6 sizes x 9 shifts, as alpha and alpha x colour over the slot's pixels (the white peel
    badge in the bottom-left corner left out)."""
    global _V
    if _V is None:
        badge = np.zeros((R, R), bool)
        badge[17:, :12] = True
        keep = ~badge.ravel()
        names, A, AT = [], [], []
        # Cub skins aren't kept in the Sticker Book (they show in the Settings menu, owner 2026-12-09): a slot
        # matching one was always a wrong match, so they're left out here (their pictures stay for later)
        cubs = {k for k, v in kinds().items() if v == "Cub"}
        for p in sorted((DATA / "stickers").glob("*.png")):
            if p.stem in cubs:
                continue
            im = Image.open(p).convert("RGBA")
            im = im.crop(im.getbbox())
            for size in (19, 21, 23, 25, 27, 29):
                t = im.copy()
                t.thumbnail((size, size), Image.LANCZOS)
                for dx in (-2, 0, 2):
                    for dy in (-2, 0, 2):
                        c = Image.new("RGBA", (R, R))
                        c.paste(t, ((R - t.width) // 2 + dx, (R - t.height) // 2 + dy), t)
                        a = np.asarray(c).astype(np.float32).reshape(-1, 4)[keep]
                        names.append(p.stem)
                        A.append(a[:, 3] / 255)
                        AT.append(a[:, :3] * (a[:, 3:] / 255))
        A, AT = np.array(A, np.float32), np.array(AT, np.float32)
        _V = (names, keep, A, AT, (A ** 2).sum(1), np.einsum("vp,vpk->vk", A, AT), (AT ** 2).sum((1, 2)))
    return _V


def match(cell):
    """(name or None, score, faded) for one slot (any size; scaled to R x R). Each picture is fitted as
    slot = olive + blend x (picture - olive), olive being the slot's own background: blend ~1 for a bright
    sticker, ~0.15 for a faded one. The score is the share of the slot's difference from olive the best blend
    explains, so colour, shape and size all count, faded or not."""
    names, keep, A, AT, A2, A2T, A2T2 = _variants()
    c = np.asarray(Image.fromarray(cell.astype(np.uint8)).resize((R, R), Image.BILINEAR)).astype(np.float32)
    B = np.median(np.concatenate([c[0], c[-1], c[:, 0], c[:, -1]]), 0)
    cb = c.reshape(-1, 3)[keep] - B
    num = np.einsum("vpk,pk->v", AT, cb) - A @ (cb @ B)
    den = np.maximum(A2T2 - 2 * A2T @ B + A2 * (B @ B), 1e-6)
    blend = num / den
    score = np.where(blend > 0, num ** 2 / den / max(float((cb ** 2).sum()), 1e-6), 0)
    i = int(np.argmax(score))
    return (names[i] if score[i] >= MIN_SCORE else None), float(score[i]), float(blend[i]) < FADED


def _runs(on, min_len):
    """[(start, end)] of the False runs between True lines, at least min_len long."""
    out, start = [], None
    for i, v in enumerate(list(on) + [True]):
        if not v and start is None:
            start = i
        elif v and start is not None:
            if i - start >= min_len:
                out.append((start, i))
            start = None
    return out


def cells(img):
    """[(y0, y1, x0, x1)] of the whole slots in a picture of the book's grid area."""
    panel = np.abs(img[..., :3].astype(int) - PANEL).sum(-1) < 60
    cols = _runs(panel.mean(0) > 0.8, 30)
    cols = [c for c in cols if c[1] - c[0] < 120]
    rows = _runs(panel.mean(1) > 0.8, 30)
    rows = [r for r in rows if r[1] - r[0] < 120 and r[0] > 0 and r[1] < img.shape[0]]
    out = []
    for r0, r1 in rows:
        for c0, c1 in cols:
            edge = np.concatenate([img[r0 + 2, c0:c1], img[r1 - 3, c0:c1], img[r0:r1, c0 + 2], img[r0:r1, c1 - 3]])
            if np.abs(np.median(edge[:, :3], 0) - SLOT).sum() < 70:  # a slot's olive, not a header button
                out.append((r0, r1, c0, c1))
    return out


def _shift(a, b):
    """How far the grid moved up from picture a to b (dark outlines compared)."""
    da, db = a.min(-1) < 90, b.min(-1) < 90
    H = da.shape[0]
    best = min(range(0, H // 2), key=lambda d: (da[d:] != db[:H - d]).mean())
    return best


def read_book(g, ctl, open_book):
    """Open the Sticker Book (open_book(g, ctl) clicks its button in the Inventory), read every slot while
    scrolling down, close it. Returns {name: {"count": n, "onHive": k}} ("Unknown sticker" for slots no picture
    matched well)."""
    clear_popups(g, ctl)
    if not is_open(g):  # its button toggles: clicking it with the book already open closed it (2026-12-09)
        open_book(g, ctl)
    if not is_open(g):
        raise RuntimeError("the Sticker Book didn't open")
    from .scan import _PX_PER_UNIT
    top, bottom = g.offset() + 215, g.h - 120  # below the title; the buttons under it scroll away
    width = 300
    seen, found, prev, pos = set(), {}, None, 0
    try:
        to_top(g, ctl)  # the book remembers where it was scrolled (it opened partway down, missed 16 slots)
        for _ in range(60):
            clear_popups(g, ctl)
            if not is_open(g):
                raise RuntimeError("the Sticker Book closed while it was being read")
            img = g.shot(0, top, width, bottom - top)
            if prev is not None:
                d = _shift(prev, img)
                if d == 0 and np.abs(img.astype(int) - prev.astype(int)).mean() < 1:
                    break  # the end of the list
                pos += d
            for y0, y1, x0, x1 in cells(img):
                key = (round((pos + y0) / 16), x0 // 16)  # the same slot seen again on the next page
                if any(abs(key[0] - k[0]) <= 1 and key[1] == k[1] for k in seen):
                    continue
                seen.add(key)
                name, score, faded = match(img[y0:y1, x0:x1])
                e = found.setdefault(name or "Unknown sticker", {"count": 0, "onHive": 0})
                e["count"] += 1
                e["onHive"] += faded
            prev = img
            # 300 px a page, less in a smaller window: _shift only measures moves up to half the panel, and with
            # longer ones new rows were taken for rows already read (panel 653 px tall at 1920x1009)
            px = 300 * min(1.0, (bottom - top) / 653)
            win.wheel_at(g.x + SCROLL_X, g.y + (top + bottom) // 2, 0,
                         units=-px / _PX_PER_UNIT.get((g.w, g.h), 100 / 120))
            ctl.sleep(0.5)
    finally:
        close_book(g, ctl)
    return found


def is_open(g):
    """The book itself is showing: its yellow panel fills the menu area. (The Inventory has a "Sticker Book"
    button right where the book's title goes, so reading the title alone said "open" when it wasn't.)"""
    img = g.shot(0, g.offset() + 215, 300, 300)[..., :3].astype(int)
    share = lambda c: float((np.abs(img - c).sum(-1) < 60).mean())
    # both its yellow and the slots' olive: a yellow field (Sunflower) behind the screen's left side has no olive.
    # And its grid of slots: yellow balloons in a field passed the colour test, so closing "the book" scrolled
    # the 3D view and zoomed the camera all the way in mid-gather (2026-12-09).
    return share(PANEL) > 0.12 and share(SLOT) > 0.08 and len(cells(img)) >= 4


def _glide_click(g, ctl, x, y):
    """Click client (x, y) by sliding onto it like a hand (a jump-and-click was ignored)."""
    win.mouse_move(g.x + x - 9, g.y + y - 6)
    ctl.sleep(0.05)
    win.mouse_glide(g.x + x, g.y + y)
    ctl.sleep(0.15)
    win.click()


def discard_no(img):
    """(x, y) in img of the "No" button when the "Permanently discard ... Sticker?" question shows, else None.
    (The owner showed it, 2026-12-09: screen darkened, blue box mid-screen, green Yes, red No.)"""
    lines = ocr.read(img, scale=1)
    if "discard" not in " ".join(t for t, _ in lines).lower():
        return None
    b = next((b for t, b in lines if t.strip().lower() == "no"), None)
    return (b[0] + b[2] // 2, b[1] + b[3] // 2) if b else None


def details_x(img):
    """(x, y) in img of the red X closing a sticker's details panel (it shows right of the book when a sticker is
    clicked, with a Discard button), else None: the book's yellow where nothing yellow normally is, with a red
    square in its top band."""
    a = img[..., :3].astype(int)
    if float((np.abs(a - PANEL).sum(-1) < 60).mean()) < 0.2:  # the book's yellow, right of the book
        return None
    band = a[:70]
    red = (band[..., 0] > 170) & (band[..., 1] < 90) & (band[..., 2] < 90)
    ys, xs = np.nonzero(red)
    if len(xs) < 40:
        return None
    return int(np.median(xs)), int(np.median(ys))


def clear_popups(g, ctl):
    """Answer No to a discard question and close a sticker's details panel if either is showing. Never clicks
    Yes, Discard or a sticker. Returns True if it closed something."""
    did = False
    x0, y0 = g.w // 2 - 300, g.h // 2 - 200
    hit = discard_no(g.shot(x0, y0, 600, 400))
    if hit:
        ctl.log("A sticker discard question showed: answering No", "warn")
        _glide_click(g, ctl, x0 + hit[0], y0 + hit[1])
        ctl.sleep(0.6)
        did = True
    px0, py0 = 330, g.offset() + 60  # right of the book
    hit = details_x(g.shot(px0, py0, 320, 400))
    # only beside the open book: gold bubbles and a red fence passed for the panel, and the click let go of the
    # mouse button that swings the tool
    if hit and is_open(g):
        ctl.log("A sticker's details panel was open: closing it", "warn")
        _glide_click(g, ctl, px0 + hit[0], py0 + hit[1])
        ctl.sleep(0.6)
        did = True
    return did


def to_top(g, ctl):
    """Scroll the book to its top (until the picture stops changing). Its title and red X scroll with it."""
    top, bottom = g.offset() + 215, g.h - 120
    last = None
    for _ in range(30):
        win.wheel_at(g.x + SCROLL_X, g.y + (top + bottom) // 2, 10)
        ctl.sleep(0.35)
        now = g.shot(0, top, 300, bottom - top).astype(int)
        if last is not None and np.abs(now - last).mean() < 1:
            return
        last = now


def _x_showing(g):
    """The book's red X is where it gets clicked (not a sticker slot: those can be selected and discarded)."""
    a = g.shot(284 - 12, 190 - 12, 24, 24)[..., :3].astype(int)
    return float(((a[..., 0] > 170) & (a[..., 1] < 90) & (a[..., 2] < 90)).mean()) > 0.25


def close_window(g, ctl):
    """If the book is open, close just the book (slide onto its red X like a hand; a jump-and-click was
    ignored). Returns True if it was open. Game.open_menu / close_menus call this first: with the book open,
    clicking the Inventory tab closed the book but the menu was still taken for open (owner, 2026-12-09)."""
    clear_popups(g, ctl)
    if not is_open(g):
        return False
    # The X scrolls with the book: with it scrolled down, that spot is a sticker slot (owner, 2026-12-09)
    to_top(g, ctl)
    if not _x_showing(g):
        raise RuntimeError("the Sticker Book's X wasn't where it should be; not clicking there")
    x, y = g.x + 284, g.y + 190
    for _ in range(2):  # a click can be missed: make sure it's gone (it once stayed open, 2026-12-09)
        win.mouse_move(x - 9, y - 6)
        ctl.sleep(0.05)
        win.mouse_glide(x, y)
        ctl.sleep(0.15)
        win.click()
        for _ in range(10):
            ctl.sleep(0.15)
            if not is_open(g):
                ctl.sleep(0.3)  # the Inventory list it goes back to finishes drawing
                return True
    return True


def close_book(g, ctl):
    """Close the book and the Inventory."""
    close_window(g, ctl)
    g.close_menus()


def kinds():
    """{name: "Sticker" | "Voucher" | "Hive" | "Cub"} from the wiki list."""
    try:
        return {e["name"]: e["kind"] for e in json.loads((DATA / "stickers.json").read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return {}
