"""Misc tab: a picture of your hive, keep/replace advice for amulets, the gifted Basic Bee hatcher, the Wind
Shrine donation, and answering the game's amulet keep/replace prompt with "keep old".

Item-using parts (hatcher, Wind Shrine) are built but not tested in game yet (user's call: don't spend items)."""
import json
import re
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import ocr, win

BEES = Path(__file__).resolve().parent / "data" / "bees"

# ------------------------------------------------------------------ hive cells
# Where the 50 cells are on screen right after a reset (camera behind you, facing your hive), measured at
# 1920x1009: 5 columns, 10 cells each, alternate columns half a cell higher, columns lean in toward the middle
# a little lower down (perspective). Scaled from the window's centre by its height for other sizes.
_COL_X = (856, 900, 944, 987, 1030)
_TOP_Y = (138, 115, 138, 115, 138)
_PITCH = 38.4


def hive_cells(g):
    """[(slot, x, y)] for the 50 cells, slot 1 = bottom of the left column, counting up each column."""
    k = g.h / 1009
    out = []
    for c in range(5):
        for r in range(10):  # r = 0 is the top cell
            x = _COL_X[c] + (944 - _COL_X[c]) * 0.0177 * r
            y = _TOP_Y[c] + _PITCH * r
            slot = c * 10 + (10 - r)
            out.append((slot, int(g.w / 2 + (x - 960) * k), int(g.h / 2 + (y - 504.5) * k)))
    return sorted(out)


# The hive seen from the side (owner's idea, 2026-12-07): after a reset, zoom all the way OUT (key held to the camera's
# limit: the same every time, unlike tapping) and step sideways. The hive then sits beside where the bee card opens
# (screen middle), so cells are clicked one after another while the card stays open and just switches bee.
# Slots 1-5 step LEFT (hive on the right of the screen); slot 6 has obstacles to its left, so it steps RIGHT (hive on
# the left), owner 2026-12-08. The walk doesn't end in exactly the same spot, so the hive is found each time: its
# orange cell rims are matched against a saved reference for that side (data/hive_side_ref*.npy, half-size, cut from
# its box) and the measured cell spots (tables below, middle of each bee icon at 1920x1009) are moved by that shift.
SIDE_WALK = 8
_SIDE = {  # side: (walk key, reference file, reference box y1 y2 x1 x2 half-size, search dx range half-size)
    "left": ("a", "hive_side_ref.npy", (40, 260, 590, 730), (-120, 300)),
    "right": ("d", "hive_side_ref_right.npy", (40, 260, 190, 400), (-180, 260)),
}


def hive_side(g):
    """Which side of the hive to read it from: right for slot 6 (obstacles to its left), else left."""
    return "right" if g.route_slot() == 6 else "left"


def side_view(g, side="left"):
    """From the hive pad: zoom out to the limit (key held), step to that side until the hive is in place."""
    key = _SIDE[side][0]
    win.key_down("o")
    try:
        g.ctl.sleep(3.5)
    finally:
        win.key_up("o")
    g.ctl.sleep(0.2)
    g.walk(SIDE_WALK - 2, [key])
    g.ctl.sleep(0.5)
    # Then step by what's seen, not by distance: speed buffs (Haste, bear morph...) change how far a timed walk
    # goes, and the hive must sit where the reference cells were measured. Walking left moves the hive right on
    # screen and walking right moves it left, on either side.
    for _ in range(10):
        s = hive_shift(g, side)
        if s is None:
            g.walk(0.5, [key])  # not in view yet
        elif abs(s[0]) <= 12:
            return
        else:
            win.tap("a" if s[0] < 0 else "d", min(0.25, 0.03 + abs(s[0]) / 1200))
        g.ctl.sleep(0.35)


def hive_shift(g, side="left"):
    """(dx, dy) in client px between where the hive is now and the reference view, or None if not found."""
    _, ref_file, box, (dx0, dx1) = _SIDE[side]
    ref = np.load(Path(__file__).resolve().parent / "data" / ref_file).astype(np.float32)
    k = g.h / 1009
    m = _border_mask(g.shot(0, 0, g.w, g.h)[::2, ::2])
    if abs(k - 1) > 0.02:  # other window size: bring the mask to the reference's scale first
        im = Image.fromarray(m.astype(np.uint8) * 255).resize((int(m.shape[1] / k), int(m.shape[0] / k)))
        m = np.asarray(im) > 127
    # ... and to its width, around the middle of the screen: the view is centred, and hive_cells_side() counts from the
    # centre too. Without this, any window that isn't 1920:1009 (16:10 laptops, ultrawide, 1366x768) looked for the hive
    # in the wrong place: it stepped too far sideways and clicked every slot off, by up to 7 columns (a friend's PC,
    # 2026-12-15).
    pad = 480 - m.shape[1] // 2
    m = np.pad(m, ((0, 0), (pad, pad))) if pad > 0 else m[:, -pad:m.shape[1] + pad] if pad < 0 else m
    m = m.astype(np.float32)
    y1, y2, x1, x2 = box
    best = (0.0, 0, 0)
    # coarse (every 4 px) over a wide range: where the walk ends varies by up to a few hundred px; then fine
    for dy in range(-40, 41, 4):
        for dx in range(dx0, dx1, 4):
            if y1 + dy < 0 or x1 + dx < 0:
                continue
            sub = m[y1 + dy:y2 + dy, x1 + dx:x2 + dx]
            if sub.shape != ref.shape:
                continue
            s = float((sub * ref).sum())
            if s > best[0]:
                best = (s, dx, dy)
    _, bx, by = best
    for dy in range(by - 3, by + 4):
        for dx in range(bx - 3, bx + 4):
            if y1 + dy < 0 or x1 + dx < 0:
                continue
            sub = m[y1 + dy:y2 + dy, x1 + dx:x2 + dx]
            if sub.shape != ref.shape:
                continue
            s = float((sub * ref).sum())
            if s > best[0]:
                best = (s, dx, dy)
    if best[0] < ref.sum() * 0.2:  # under a fifth of the rims line up: the hive isn't in view
        return None
    return best[1] * 2 * k, best[2] * 2 * k


# Fitted to the hexagon outlines on two resets (2026-12-07): (slot: x, y) at 1920x1009 in the reference view.
# The rows bunch up toward the bottom (perspective), hence a table rather than an even grid.
_SIDE_CELLS = {
    10: (1229.5, 121.6), 9: (1224.3, 167.2), 8: (1220.0, 211.4), 7: (1216.4, 254.2), 6: (1213.6, 295.6),
    5: (1211.6, 335.6), 4: (1210.4, 374.2), 3: (1210.0, 411.4), 2: (1210.4, 447.2), 1: (1211.6, 481.6),
    20: (1278.7, 106.2), 19: (1271.9, 150.9), 18: (1265.9, 194.2), 17: (1260.7, 236.1), 16: (1256.3, 276.6),
    15: (1252.7, 315.7), 14: (1249.9, 353.4), 13: (1247.8, 389.7), 12: (1246.6, 424.7), 11: (1246.2, 458.2),
    30: (1328.0, 130.8), 29: (1319.6, 174.6), 28: (1312.0, 217.0), 27: (1305.2, 258.0), 26: (1299.1, 297.6),
    25: (1293.9, 335.8), 24: (1289.4, 372.7), 23: (1285.8, 408.1), 22: (1282.9, 442.1), 21: (1280.8, 474.7),
    40: (1377.2, 115.4), 39: (1367.2, 158.3), 38: (1357.9, 199.8), 37: (1349.5, 239.9), 36: (1341.8, 278.6),
    35: (1335.0, 316.0), 34: (1328.9, 351.9), 33: (1323.6, 386.4), 32: (1319.1, 419.5), 31: (1315.4, 451.2),
    50: (1426.5, 140.0), 49: (1414.9, 182.0), 48: (1404.0, 222.6), 47: (1393.9, 261.8), 46: (1384.6, 299.7),
    45: (1376.1, 336.1), 44: (1368.4, 371.1), 43: (1361.5, 404.7), 42: (1355.4, 436.9), 41: (1350.1, 467.8)}
# The same for the right-hand view (slot 6), fitted on two resets 2026-12-08.
_SIDE_CELLS_RIGHT = {
    1: (571.6, 487.7), 2: (564.1, 450.7), 3: (555.9, 413.4), 4: (546.9, 376.0), 5: (537.3, 338.2),
    6: (527.0, 300.3), 7: (515.9, 262.1), 8: (504.1, 223.7), 9: (491.7, 185.0), 10: (478.5, 146.2),
    11: (611.7, 458.4), 12: (605.4, 421.3), 13: (598.5, 384.1), 14: (590.9, 346.5), 15: (582.5, 308.8),
    16: (573.4, 270.8), 17: (563.7, 232.6), 18: (553.2, 194.2), 19: (542.0, 155.6), 20: (530.1, 116.7),
    21: (645.7, 485.6), 22: (640.7, 448.6), 23: (635.1, 411.3), 24: (628.7, 373.8), 25: (621.6, 336.0),
    26: (613.8, 298.0), 27: (605.3, 259.8), 28: (596.1, 221.4), 29: (586.2, 182.7), 30: (575.5, 143.8),
    31: (685.8, 456.3), 32: (682.1, 419.2), 33: (677.7, 381.9), 34: (672.6, 344.4), 35: (666.8, 306.6),
    36: (660.3, 268.6), 37: (653.1, 230.4), 38: (645.1, 191.9), 39: (636.5, 153.2), 40: (627.1, 114.2),
    41: (719.8, 483.5), 42: (717.4, 446.5), 43: (714.3, 409.1), 44: (710.5, 371.6), 45: (705.9, 333.8),
    46: (700.7, 295.8), 47: (694.7, 257.5), 48: (688.1, 219.0), 49: (680.7, 180.3), 50: (672.6, 141.4)}
_SIDE_NUDGE = {"left": (-4, 6), "right": (2, 5)}  # the fits sat a touch off the icon middles


def hive_cells_side(g, shift=(0, 0), side="left"):
    """[(slot, x, y)] client coords from the side view; slot 1 = bottom of the left column, up each column."""
    k = g.h / 1009
    table, (nx, ny) = (_SIDE_CELLS_RIGHT if side == "right" else _SIDE_CELLS), _SIDE_NUDGE[side]
    return sorted((s, int(g.w / 2 + (x + nx - 960) * k + shift[0]), int(g.h / 2 + (y + ny - 504.5) * k + shift[1]))
                  for s, (x, y) in table.items())


def _border_mask(img):
    """The hive cells' bright orange rims (the yellow hive walls are less red, so they don't count)."""
    a = img.astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    return (r > 190) & (g > 110) & (g < 175) & (b < 70) & (g < 0.78 * r)


def _blobs(free):
    """4-connected regions of True in a small bool array: [(area, mean_y, mean_x, touches_edge)]."""
    h, w = free.shape
    seen = np.zeros_like(free)
    out = []
    for y0 in range(h):
        for x0 in range(w):
            if not free[y0, x0] or seen[y0, x0]:
                continue
            stack, ys, xs, edge = [(y0, x0)], [], [], False
            seen[y0, x0] = True
            while stack:
                y, x = stack.pop()
                ys.append(y); xs.append(x)
                edge = edge or y in (0, h - 1) or x in (0, w - 1)
                for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                    if 0 <= ny < h and 0 <= nx < w and free[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
            out.append((len(ys), sum(ys) / len(ys), sum(xs) / len(xs), edge))
    return out


def _lattice(x0, y0, R, lean, sq):
    """Centres (50, 2) of the hive's 5x10 flat-top hexagons: column c, row r (0 = top); odd columns sit half a
    cell higher; each row down shifts x by `lean` (the wall leans away); columns are 1.5 R apart (times `sq`,
    the sideways squash of seeing the wall at an angle) and rows sqrt(3) R apart."""
    c = np.repeat(np.arange(5), 10)
    r = np.tile(np.arange(10), 5)
    py = 1.732 * R
    return np.stack([x0 + c * 1.5 * R * sq + r * lean, y0 + r * py - (c % 2) * py / 2], 1)


# Points on a flat-top hexagon's outline (corner radius 1; the edges are 0.866 out, not 1)
_RIM = np.array([(np.cos(np.radians(a)), np.sin(np.radians(a))) for a in range(0, 360, 6)]) * \
    np.array([0.866 / np.cos(np.radians((a % 60) - 30)) for a in range(0, 360, 6)])[:, None]


def find_cells(g, debug=None):
    """[(slot, x, y)] client coords of the 50 cells, found on screen: the hive's orange cell rims are masked
    and a 5x10 hexagon grid is fitted to them (size, slant, squash and position: whichever puts the most
    hexagon outlines on rim pixels). Bees flying in front hide a few rims; the grid as a whole still fits.
    Centres are the middle of each bee icon. Slot 1 = bottom of the left column. None if no hive is found."""
    S = 2  # half size: plenty for ~40 px cells
    m = _border_mask(g.shot(0, 0, g.w, g.h)[::S, ::S])
    d = m.copy()  # one pixel thicker: outlines don't have to hit the 1-2 px rims exactly
    d[1:] |= m[:-1]; d[:-1] |= m[1:]; d[:, 1:] |= m[:, :-1]; d[:, :-1] |= m[:, 1:]
    H, W = d.shape
    ys, xs = np.nonzero(m)
    if len(xs) < 500:
        return None
    # rough area: the busiest 160 px-wide band of rim pixels (the hive), then its vertical extent
    hist = np.bincount(xs, minlength=W).astype(float)
    band = np.convolve(hist, np.ones(80), "same")
    cx = int(np.argmax(band))
    sel = np.abs(xs - cx) < 80
    # cell size: the flat tops/bottoms of the hexagons repeat down the hive every sqrt(3) R; that repeat is the
    # strongest lag of the row profile of rim pixels in the band (the bounding box alone also caught the name
    # and stickers around the hive and guessed cells twice too big)
    rowp = np.bincount(ys[sel], minlength=H).astype(float)
    rowp -= rowp.mean()
    # lags from 14 (half size): neighbouring columns sit half a cell apart, so flat edges also repeat every half
    # cell; at the fixed zoom a cell is ~20 px tall here, so the half repeat (~10) is ruled out
    ac = [float((rowp[:-L] * rowp[L:]).sum()) for L in range(14, 45)]
    pitch = 14 + int(np.argmax(ac))
    Rg = pitch / 1.732
    dense = np.nonzero(np.convolve(rowp + rowp.mean() > 2, np.ones(pitch), "same") > pitch * 0.3)[0]
    top = float(dense.min()) if len(dense) else float(np.percentile(ys[sel], 2))
    best = (-1, None)

    def score(p):
        pts = _lattice(*p)[:, None, :] + _RIM[None] * p[2] * np.array([p[4], 1])
        px, py = pts[..., 0].round().astype(int), pts[..., 1].round().astype(int)
        ok = (px >= 0) & (px < W) & (py >= 0) & (py < H)
        return d[py.clip(0, H - 1), px.clip(0, W - 1)][ok].sum() / pts[..., 0].size

    # coarse search, then a finer one around the best
    for R in np.linspace(Rg * 0.92, Rg * 1.08, 3):
        for lean in np.linspace(-0.4 * R, 0.1 * R, 6):
            for sq in (0.8, 0.9, 1.0):
                w5 = 6 * R * sq
                for x0 in np.arange(cx - w5 / 2 - 20, cx - w5 / 2 + 21 + R, 2):
                    for y0 in np.arange(top - R, top + R * 2.5, 2):
                        s = score((x0, y0, R, lean, sq))
                        if s > best[0]:
                            best = (s, (x0, y0, R, lean, sq))
    s, p = best
    for it in range(2):
        x0, y0, R, lean, sq = p
        for dR in (-0.6, 0, 0.6):
            for dl in (-1, 0, 1):
                for dsq in (-0.04, 0, 0.04):
                    for dx in (-2, -1, 0, 1, 2):
                        for dy in (-2, -1, 0, 1, 2):
                            q = (x0 + dx, y0 + dy, R + dR, lean + dl, sq + dsq)
                            sc = score(q)
                            if sc > s:
                                s, p = sc, q
    if debug is not None:
        debug.append(('best', round(float(s), 3), p, (cx, top, Rg)))
    if s < 0.35:  # under a third of the outlines on rims: not a hive (or something covers it)
        return None
    cen = _lattice(*p)
    if debug is not None:
        debug.append((s, p))
    out = []
    for i, (x, y) in enumerate(cen):
        c, r = divmod(i, 10)
        out.append((c * 10 + (10 - r), int(x * S), int(y * S)))
    return sorted(out)


def _card_text(g, at, paddle=False):
    """OCR of the open card from its X button down (name, rarity, bond, energy...). ~0.2 s with Windows OCR;
    paddle=True (~1.4 s on a busy PC) is for a card Windows' reading couldn't be parsed from."""
    k = g.h / 1009
    return [t for t, _ in ocr.read(g.shot(max(0, at[0] - 10), max(0, at[1] - 10), int(320 * k), int(340 * k)),
                                   scale=2.5, paddle=paddle)]


def _card_lines(g, at):
    """_card_text, read again when the first reading isn't a card: with Paddle (Text reading: Optimized), or with
    Windows OCR (Text reading: Hive Mind; its own reader missed 2 of 50 bees in a hive picture, 2026-12-14)."""
    lines = _card_text(g, at)
    if read_bee_card(g, lines=lines):
        return lines
    if ocr.MODE() == "Optimized":
        return _card_text(g, at, paddle=True)
    if ocr.MODE() == "Hive Mind":
        k = g.h / 1009
        return [t for t, _ in ocr._windows(np.clip(g.shot(max(0, at[0] - 10), max(0, at[1] - 10), int(320 * k),
                                                          int(340 * k)), 0, 255).astype(np.uint8), 2.5, False)]
    return lines


def _bond(lines):
    """The bee's bond number ("26879366 / 475000000000"): different for every bee, even two of the same type
    and level, so an unchanged bond means the click didn't switch the card."""
    m = re.search(r"(\d{4,})\s*/\s*\d{6,}", " ".join(lines).replace(",", ""))
    return m.group(1) if m else None


def _card_x(g, near=None):
    """Client (x, y) of an open bee card's red X button, or None. A template match, no OCR. Searching the
    whole middle took over a second; with `near` (where it was last time: the card always opens in the same
    place) only a small patch around it is searched."""
    from . import vision as V
    if near:
        x0, y0 = max(0, near[0] - 40), max(0, near[1] - 40)
        hit = V.find(g.shot(x0, y0, 120, 120), "beecard_x", 30)
        if hit:
            return x0 + hit[0], y0 + hit[1]
    top = g.offset() + 80
    hit = V.find(g.shot(g.w // 2 - 300, top, 600, int(g.h * 0.5)), "beecard_x", 30)
    return None if not hit else (g.w // 2 - 300 + hit[0], top + hit[1])


_LEVEL_LOOKALIKE = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})  # level digits misread as letters


def read_bee_card(g, at=None, lines=None):
    """The bee info card (after clicking a hive cell): {name, level, rarity, gifted} or None. With `at` (the
    card's X button), only the card's top strip is read: far faster than OCR over most of the screen. With
    `lines`, those OCR lines are parsed instead of reading again."""
    if lines is None:
        if at:
            lines = _card_lines(g, at)
        else:
            lines = [t for t, _ in ocr.read(g.shot(g.w // 2 - 260, 0, 520, int(g.h * 0.65)), scale=1.5)]
    text = " | ".join(lines)
    # The title is "Buoyant Bee (Lvl 20)", but OCR drops the ")" ("(Lvi 20"), splits "Fuzzy" / "Bee" over two
    # lines, or turns letters into symbols ("Nin•a"): match loosely (any non-space name, line breaks allowed,
    # bracket optional) and let bee_name() snap the name to a real bee type.
    # The level's digits come out as look-alike letters at times: "(LVI IO)" for 10, "(Lvi II)" for 11 (a level-10/11
    # hive read 10 of 45 bees, 2026-12-11), so I/l/| count as 1 and O/o as 0 there.
    # A stray short line can sit between the name and "Bee" too: "x Rile | Speed: | Bee (Lvi IO)" (Riley Bee read as
    # empty in every run, 2026-12-11), so one short "| word |" chunk in between is allowed.
    # The plain "Name Bee (Lvl" first: with the stray-chunk allowance first, a close button read as its own line
    # ate the name ("X | Commander Bee (LVI 20)" -> "X Bee", slot 5 missed in every hive picture, 2026-12-14)
    m = (re.search(r"([^\s|]*[A-Za-z][^\s|]*)\s*Bee\s*\(\s*L\w{0,2}\s*([0-9IlOo|]{1,3})", text)
         or re.search(r"(\S+)\s*(?:\|\s*[^|]{1,12}?\s*)?(?:\|\s*)?Bee\s*\(\s*L\w{0,2}\s*([0-9IlOo|]{1,3})", text))
    if not m or not re.fullmatch(r"\d+", m.group(2).translate(_LEVEL_LOOKALIKE)):
        return None
    from .scan import bee_name
    # rarity line, matched on word endings too (OCR read "Mythic" as "ythic"), named in full
    rar = {"ommon": "Common", "are": "Rare", "pic": "Epic", "egendary": "Legendary", "ythic": "Mythic", "vent": "Event"}
    rarity = next((("Blue " if "blue" in l.lower() else "Red " if "red" in l.lower() else "") + full
                   for l in lines[1:3] for end, full in rar.items() if re.search(end + r"\b", l, re.I)), "")
    name = bee_name(m.group(1) + " Bee", rarity or None)  # the rarity narrows the name (a gifted Fuzzy read as Lion)
    if not name:  # misread ("a Bee"): treat as a miss so the cell is clicked again on the next pass
        return None
    return {"name": name, "level": int(m.group(2).translate(_LEVEL_LOOKALIKE)), "rarity": rarity.strip(),
            "gifted": "gifted" in text.lower()}


# Click spots tried per cell, in order: the middle, then a little off it (a bee flying past blocks the click,
# the balloon doesn't). The top cell of columns 2 and 4 sits half under the Make Honey banner: its lower half.


DRIVES = ("Red", "White", "Blue", "Glitched")  # the drive icons beside the Digital Bee's card, top to bottom


def drive_counts(img):
    """{Red, White, Blue, Glitched: count} from the column of drive icons right of the Digital Bee's card, or {}
    when any of the four wasn't read. The counts are YELLOW with a dark outline ("x3"), at the bottom right of each
    icon (51 px apart at 1009 px tall). The line finders miss numbers this short in the whole column, so each one is
    cut out, only its yellow kept (black on white), and read on its own in a few ways; the most-read number wins.
    The mix was picked on 2026-12-14 from what read the game's own digits best."""
    from collections import Counter
    from . import paddle
    try:
        paddle.load()
    except Exception:
        return {}
    a = np.clip(np.asarray(img)[..., :3], 0, 255).astype(np.uint8)
    n = a.astype(int)
    yellow = np.clip((n[..., :2].min(-1) - 140) / 90, 0, 1) * np.clip((170 - n[..., 2]) / 60, 0, 1)
    clean = np.dstack([(255 - yellow * 255).astype(np.uint8)] * 3)
    k, out = a.shape[0] / 280, {}
    for i, drive in enumerate(DRIVES):
        votes, yc = Counter(), 83.5 + 51.2 * i

        def cut(src, half, zoom):
            c = src[int((yc - half) * k):int((yc + half) * k), int(34 * k):int(88 * k)]
            return np.asarray(Image.fromarray(c).resize((54 * zoom, 2 * half * zoom), Image.LANCZOS))
        reads = [paddle.read(cut(clean, 11, z), 1) for z in (2, 3, 4)]
        reads += [paddle.read(cut(a, 11, z), 1) for z in (3, 4)]
        reads += [paddle.read(cut(clean, 11, 2), 1, own=True), paddle.read(cut(a, 11, 3), 1, own=True)]
        reads += [paddle.read_whole(cut(clean, 14, z)) for z in (2, 3)]
        for t, _ in (r for rs in reads for r in rs):
            m = re.fullmatch(r"([xX×]?)\s*([0-9OoIl|]{1,3})", t.strip())
            if m:  # with its x it's surely the whole number: counts double
                votes[int(m.group(2).translate(str.maketrans("OoIl|", "00111")))] += 2 if m.group(1) else 1
        if not votes:
            return {}
        out[drive] = votes.most_common(1)[0][0]
    return out


def read_drives(g, at):
    """The Digital Bee's drive counts beside its open card (at = the card's X button), {} if unreadable."""
    k = g.h / 1009
    img = g.shot(int(at[0] + 290 * k), int(at[1] + 130 * k), int(115 * k), int(280 * k))
    try:  # the last crop, to check where the icons sat if a reading is off
        from .scan import folder
        Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)[..., :3]).save(folder() / "digital_drives.png")
    except Exception:
        pass
    return drive_counts(img)


_tag_icons = {}


def _tag_icon(name, size):
    """A beequip's picture the way the card's tag shows it (tilted 5 degrees): (colours, mask)."""
    if (name, size) not in _tag_icons:
        from . import beequips
        ic = Image.open(beequips.DATA / "icons" / f"{name}.png").convert("RGBA")
        a = np.asarray(ic.resize((size, round(size * ic.height / ic.width)), Image.BICUBIC)
                       .rotate(5, Image.BICUBIC, expand=True)).astype(np.float32)
        _tag_icons[name, size] = a[..., :3], a[..., 3] > 200
    return _tag_icons[name, size]


def read_worn(g, at):
    """The tags left of an open bee card (at = the card's X button): {"beequip": name, "" for none, or None if it
    wasn't recognized; "mutation": "+25% Convert Amount" or ""}. Measured on the owner's cards (2026-12-24)."""
    k = g.h / 1009
    x0, y0 = int(at[0] - 160 * k), int(at[1] + 60 * k)
    img = np.asarray(g.shot(x0, y0, int(220 * k), int(310 * k))).astype(np.float32)[..., :3]
    dab = lambda x, y: img[int((y - 60) * k):, int((x + 160) * k):][:5, :10].reshape(-1, 3).mean(0)
    near = lambda c, want: np.abs(c - want).max() < 30
    out = {"beequip": "", "mutation": ""}
    if near(dab(-140, 228), (223, 193, 133)):  # the tag's tan "Beequip" bar
        from . import beequips
        best = []
        cx, cy = 95 * k, 227 * k
        for name in beequips.stats():
            a, m = _tag_icon(name, round(78 * k))
            h, w = m.shape
            best.append((min(np.abs(img[y:y + h, x:x + w] - a)[m].mean()
                             for y in range(int(cy - h / 2) - 3, int(cy - h / 2) + 5, 2)
                             for x in range(int(cx - w / 2) - 3, int(cx - w / 2) + 5, 2)), name))
        best.sort()
        # (right ones differ by 9-25, the next best by 45+)
        out["beequip"] = best[0][1] if best[0][0] < 40 and best[1][0] > best[0][0] * 1.25 else None
    if near(dab(-60, 97), (67, 255, 88)):  # the green MUTATION bar
        crop = np.clip(img[int(48 * k):int(130 * k)], 0, 255).astype(np.uint8)
        words = np.where(crop[..., 1:2] > 150, 0, 255).astype(np.uint8).repeat(3, 2)  # just the bright letters
        m = None  # (the tag's tilt changes: no one way read all of them)
        for read in (lambda: ocr.read(crop, scale=2), lambda: ocr.read(words, scale=2), lambda: ocr.read_other(crop, scale=2),
                     lambda: ocr.read(crop[int(27 * k):], scale=2), lambda: ocr.read_other(words, scale=2)):
            text = " ".join(t for t, _ in read())
            m = re.search(r"(\d+)\s*(%?)\s*(Convert|Gather|Ability|Move|Attack|Energy|Critical|Instant)", text, re.I)
            if m:
                break
        full = {"convert": "Convert Amount", "gather": "Gather Amount", "ability": "Ability Rate", "move": "Movespeed",
                "critical": "Critical Chance", "instant": "Instant Conversion"}
        out["mutation"] = (f"+{m.group(1)}{m.group(2)} {full.get(m.group(3).lower(), m.group(3).title())}" if m else None)
    return out


def hive_picture(g, ctl, bees_total=None):
    """Reset to your hive, click each cell, read its bee card, close it, and save hive.json + hive.png in your
    profile folder. Missed cells are retried at other spots in the cell over a few passes. Gifted comes from
    the Bees menu (filled star = you own the gifted version of that type)."""
    from .scan import folder, read_bee_faces
    try:
        gifted_types = json.loads((folder() / "gifted.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        gifted_types = read_bee_faces(g, ctl)  # first time: faces + gifted stars from the Bees menu
    g.reset()
    if not g.at_hive():
        return {"msg": "Couldn't get to your hive."}
    g.shift_lock(False)  # once here, so the quick clicks below can reach the cells
    side = hive_side(g)
    side_view(g, side)  # zoomed out to the limit, a few steps to the side: see _SIDE
    shift = hive_shift(g, side)
    if shift is None:
        return {"msg": "Couldn't see your hive from the side (something in the way?). Try again."}
    k = g.h / 1009
    # How many bees you have: unbought slots are empty, and clicking them never opens a card, so without this
    # the reader kept retrying them until its time limit (owner, 2026-12-08)
    # bees_total: the count the Player Snapshot just read (owner, 2026-12-11: the saved snapshot still said 50 after
    # going to 45, so it kept clicking the 5 empty top slots); otherwise the last saved snapshot
    try:
        want = int(bees_total or json.loads((folder() / "account.json").read_text(encoding="utf-8")).get("beeTotal") or 0)
    except (OSError, ValueError, TypeError):
        want = 0
    want = want or int(ctl.cfg("settings.beeCount", 0) or 0)
    want = want if 0 < want <= 50 else 50
    cells, t0, last, near = {}, time.time(), None, None
    # ONE pass over the slots and ONE click per slot, never more (owner, 2026-12-11: going back over them re-clicked
    # the empty top slots and broke). No new bee card after the click = an empty or unbought slot: on to the next.
    bees = lambda: sum(1 for c in cells.values() if c.get("name"))
    # Unbought slots are whole rows at the TOP (the hive grows a row of 5 at a time from the bottom; owner,
    # 2026-12-11: with 45 bees the top cell of every column is empty): never clicked. Row from the top r = 10 - (slot
    # - 1) % 10 - 1, so with 45 bees row 0 (slots 10, 20, 30, 40, 50) is skipped.
    top_rows = (50 - want) // 5
    unbought = {c * 10 + 10 - r for c in range(5) for r in range(top_rows)}
    for slot, x, y in hive_cells_side(g, shift, side):
        if bees() >= want:
            break  # every bee you own is read: the rest are empty (below)
        if slot in unbought:
            continue
        ctl.status(f"Reading your hive · {bees()}/{want} bees · slot {slot}")
        cells[slot] = {"empty": True}
        g.quick_click(int(x), int(y))
        ctl.sleep(0.25)  # the card opens or switches to this bee
        at = _card_x(g, near) or (ctl.sleep(0.2) or _card_x(g, near))
        near = at or near
        if not at:
            continue  # no card: an empty or unbought slot
        # Did the card switch to this bee? Its bond number says (names alone skipped every second Buoyant
        # Bee: same type and level read the same; the card's picture changes anyway as its bars animate).
        lines = _card_lines(g, at)
        bond = _bond(lines)
        if bond is not None and bond == last:
            # Still the last bee: a late card, or an empty slot. One more look before deciding: a late card read
            # as empty here put the next slot's click onto this bee and shifted the rest (2026-12-11).
            ctl.sleep(0.3)
            lines = _card_lines(g, at)
            bond = _bond(lines)
        if bond is not None and bond == last:
            ctl.log(f"Hive picture: slot {slot} still showed the last bee's card (bond {bond}): counted empty")
            continue  # unchanged: the click missed this cell, or it's empty
        card = read_bee_card(g, lines=lines)
        if not card:
            ctl.log(f"Hive picture: slot {slot}'s card wasn't readable: {' | '.join(lines)[:160]!r}")
        if card:
            card["gifted"] = card["gifted"] or bool(gifted_types.get(card["name"]))
            if card["name"] == "Digital Bee":
                card["drives"] = read_drives(g, at)
                ctl.log("Digital Bee drives: " + (", ".join(f"{k} {v}" for k, v in card["drives"].items())
                                                  if card["drives"] else "couldn't read them"))
            try:
                card.update(read_worn(g, at))  # its beequip and mutation (Beequips tab)
                if None in (card["beequip"], card["mutation"]):  # still sliding in (4 of 14 the first time)
                    ctl.sleep(0.3)
                    card.update(read_worn(g, at))
                if None in (card["beequip"], card["mutation"]):
                    ctl.log(f"Hive picture: slot {slot}'s beequip or mutation tag wasn't readable", "info")
            except Exception as e:  # never costs the picture itself
                ctl.log(f"Hive picture: slot {slot}'s tags: {e}", "warn")
            cells[slot] = card
            last = bond

    at = _card_x(g)
    if at:  # close the card at the end
        g.quick_click(at[0] + 22, at[1] + 20)
    for slot in range(1, 51):  # slots after the last bee read: unbought (empty)
        cells.setdefault(slot, {"empty": True})
    cells = dict(sorted(cells.items()))
    out = folder()
    (out / "hive.json").write_text(json.dumps(cells, indent=1), encoding="utf-8")
    path = out / "hive.png"
    render_hive(cells).save(path)
    gifted = sum(1 for c in cells.values() if c.get("gifted"))
    bees = sum(1 for c in cells.values() if c.get("name"))
    secs = int(time.time() - t0)
    return {"msg": f"Read {bees}/{want} bees ({gifted} gifted) in {secs // 60}m {secs % 60}s. Saved {path}",
            "path": str(path)}


RARITY = {"common": (235, 225, 205), "rare": (205, 212, 222), "epic": (255, 205, 60), "legendary": (90, 220, 255),
          "mythic": (190, 120, 255), "event": (110, 230, 120)}


def _font(size, bold=False):
    try:
        return ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _star(d, sx, sy, R, fill, outline):
    """A drawn 5-point star (fonts may lack the glyph)."""
    pts = [(sx + (R if i % 2 == 0 else R * 0.45) * np.cos(np.radians(-90 + 36 * i)),
            sy + (R if i % 2 == 0 else R * 0.45) * np.sin(np.radians(-90 + 36 * i))) for i in range(10)]
    d.polygon(pts, fill=fill, outline=outline)


DRIVE_COL = {"Red": (229, 60, 60), "White": (238, 238, 238), "Blue": (74, 110, 255), "Glitched": (180, 140, 255)}


def _drive(d, x, y, R, drive):
    """A drive's disc, like its game icon: a coloured disc with a hole (the Glitched one in several colours)."""
    box = [x - R, y - R, x + R, y + R]
    d.ellipse(box, fill=DRIVE_COL[drive] + (255,))
    if drive == "Glitched":
        for a, c in ((-60, (235, 225, 40)), (60, (240, 110, 235)), (180, (130, 225, 235))):
            d.pieslice(box, a, a + 120, fill=c + (255,))
    d.ellipse([x - R * 0.3, y - R * 0.3, x + R * 0.3, y + R * 0.3], fill=(40, 26, 6, 255))


def render_hive(cells):
    """The hive as a honeycomb (5 columns x 10, like the game): bee face, a rim in its rarity colour, a level
    badge and a star for gifted; a title bar with the counts and a Hive Mind watermark. Drawn at 2x and
    scaled down for smooth edges."""
    S = 2
    r = 46 * S  # hex radius
    head, foot = 64 * S, 36 * S
    comb_w = int(5 * 1.5 * r + r * 1.2)
    side_w = 250 * S  # the list of bee types and counts, right of the comb
    w = comb_w + side_w
    h = int(10.5 * r * 1.732) + head + foot
    img = Image.new("RGBA", (w, h), (24, 16, 5, 255))
    d = ImageDraw.Draw(img)
    big, mid, small, tiny = (_font(n * S, True) for n in (22, 14, 11, 9))
    bees = [cells.get(s) or cells.get(str(s)) for s in range(1, 51)]
    bees = [b if b and b.get("name") else None for b in bees]  # {"empty": True} = an unbought slot
    n, gifted_n = sum(1 for b in bees if b), sum(1 for b in bees if b and b.get("gifted"))
    levels = [b["level"] for b in bees if b and b.get("level")]
    d.rectangle([0, 0, w, head], fill=(34, 23, 7, 255))
    d.text((16 * S, head / 2), "Hive", fill=(255, 196, 40, 255), font=big, anchor="lm")
    avg = f" · avg Lv {sum(levels) / len(levels):.1f}" if levels else ""
    d.text((w - 16 * S, head / 2), f"{n}/50 bees · {gifted_n} gifted{avg}", fill=(230, 215, 180, 255), font=mid,
           anchor="rm")
    icons = {}
    for slot in range(1, 51):
        c, row = (slot - 1) // 10, (slot - 1) % 10  # row 0 = bottom
        cx = r + 10 * S + c * 1.5 * r
        cy = h - foot - r * 0.9 - row * r * 1.732 - (r * 0.866 if c % 2 else 0)
        hexp = lambda rr: [(cx + rr * np.cos(np.radians(a)), cy + rr * np.sin(np.radians(a))) for a in range(0, 360, 60)]
        bee = bees[slot - 1]
        if not bee:
            d.polygon(hexp(r - 2 * S), fill=(70, 52, 18, 255), outline=(40, 28, 8, 255))
            d.text((cx, cy), "?", fill=(150, 115, 50, 255), font=big, anchor="mm")
            continue
        rim = next((v for k, v in RARITY.items() if k in str(bee.get("rarity", "")).lower()), (150, 110, 40))
        d.polygon(hexp(r - 2 * S), fill=rim + (255,))
        d.polygon(hexp(r - 7 * S), fill=(255, 200, 60, 255) if bee.get("gifted") else (214, 162, 42, 255))
        key = bee["name"].replace(" Bee", "")
        if key not in icons:  # the bee's face from the Bees menu (wiki picture if not captured yet)
            p = BEES / "faces" / f"{key}.png"
            p = p if p.exists() else BEES / f"{key}.png"
            icons[key] = Image.open(p).convert("RGBA").resize((46 * S, 46 * S), Image.LANCZOS) if p.exists() else None
        drives = bee.get("drives")  # the Digital Bee's: a smaller face, its four drive counts under it
        if icons[key] and drives:
            img.alpha_composite(icons[key].resize((28 * S, 28 * S), Image.LANCZOS), (int(cx - 14 * S), int(cy - 34 * S)))
        elif icons[key]:
            img.alpha_composite(icons[key], (int(cx - 23 * S), int(cy - 31 * S)))
        else:  # no picture for this bee: its name's initials instead of an empty cell
            d.text((cx, cy - 8 * S), "".join(p[0] for p in key.split())[:2].upper(), fill=(60, 38, 6, 255), font=big,
                   anchor="mm")
        if drives:
            d.rounded_rectangle([cx - 31 * S, cy - 5 * S, cx + 31 * S, cy + 17 * S], 5 * S, fill=(40, 26, 6, 235))
            for j, k in enumerate(DRIVES):
                x, y = cx + (-24 if j % 2 == 0 else 6) * S, cy + (0.5 + 11 * (j // 2)) * S
                _drive(d, x, y, 4 * S, k)
                d.text((x + 6 * S, y), str(drives.get(k, "?")), fill=(255, 235, 190, 255), font=tiny, anchor="lm")
        bx, by = cx, cy + (27 if drives else 25) * S  # level badge
        d.rounded_rectangle([bx - 21 * S, by - 9 * S, bx + 21 * S, by + 9 * S], 8 * S, fill=(40, 26, 6, 235))
        d.text((bx, by), f"Lv {bee['level']}", fill=(255, 235, 190, 255), font=small, anchor="mm")
        if bee.get("gifted"):
            _star(d, cx + 26 * S, cy - 28 * S, 10 * S, (255, 255, 255, 255), (130, 90, 0, 255))
    # side list: each bee type with its face, name, how many (and how many gifted), most first
    from collections import Counter
    counts = Counter(b["name"] for b in bees if b)
    gifted = Counter(b["name"] for b in bees if b and b.get("gifted"))
    sx, top = comb_w + 6 * S, head + 14 * S
    d.rounded_rectangle([sx, top - 6 * S, w - 12 * S, h - foot - 6 * S], 12 * S, fill=(34, 23, 7, 255))
    rows = counts.most_common()
    drives = next((b["drives"] for b in bees if b and b.get("drives")), None)
    if drives:  # a line of drive counts right under the Digital Bee
        rows.insert(next(i for i, (nm, _) in enumerate(rows) if nm == "Digital Bee") + 1, ("drives", 0))
    row_h = min(34 * S, (h - foot - top - 20 * S) / max(1, len(rows)))
    ic = int(min(26 * S, row_h - 4 * S))
    name_f = _font(int(min(14, row_h / S * 0.45)) * S, True)
    for i, (name, n_) in enumerate(rows):
        y = top + 6 * S + i * row_h + row_h / 2
        if name == "drives":
            for j, k in enumerate(DRIVES):
                x = sx + 24 * S + ic + j * 46 * S
                _drive(d, x, y - 3 * S, 6 * S, k)
                d.text((x + 9 * S, y - 3 * S), str(drives.get(k, "?")), fill=(240, 225, 190, 255), font=small, anchor="lm")
            continue
        key = name.replace(" Bee", "")
        if key not in icons:
            p = BEES / "faces" / f"{key}.png"
            p = p if p.exists() else BEES / f"{key}.png"
            icons[key] = Image.open(p).convert("RGBA").resize((46 * S, 46 * S), Image.LANCZOS) if p.exists() else None
        if icons[key]:
            img.alpha_composite(icons[key].resize((ic, ic), Image.LANCZOS), (int(sx + 10 * S), int(y - ic / 2)))
        d.text((sx + 16 * S + ic, y), name, fill=(240, 225, 190, 255), font=name_f, anchor="lm")
        d.text((w - 24 * S, y), f"×{n_}", fill=(255, 196, 40, 255), font=name_f, anchor="rm")
        if gifted[name]:  # a small star with the gifted count, left of the total
            gx = w - 24 * S - d.textlength(f"×{n_}", font=name_f) - 14 * S
            _star(d, gx, y, 6 * S, (255, 255, 255, 255), (130, 90, 0, 255))
            if gifted[name] != n_:
                d.text((gx - 9 * S, y), str(gifted[name]), fill=(200, 190, 160, 255), font=small, anchor="rm")
    # watermark, bottom right: a small honeycomb mark + the name
    wx, wy = w - 14 * S, h - foot / 2
    d.text((wx, wy), "Hive Mind", fill=(255, 196, 40, 200), font=mid, anchor="rm")
    tw = d.textlength("Hive Mind", font=mid)
    hx, hy, hr = wx - tw - 14 * S, wy, 8 * S
    d.polygon([(hx + hr * np.cos(np.radians(a)), hy + hr * np.sin(np.radians(a))) for a in range(30, 390, 60)],
              fill=(255, 196, 40, 200))
    d.text((14 * S, wy), "Hive Mind · Bee Swarm macro", fill=(120, 95, 50, 255), font=small, anchor="lm")
    return img.resize((w // S, h // S), Image.LANCZOS)


# ------------------------------------------------------------------ amulets
def _find_choice(g):
    """Where the game's amulet keep/replace card is: a yellow card titled "You created a..." (or the drop
    message), the amulet's name, an "Old:" and a "New:" header over two columns of stats, then Keep Old / Replace
    buttons. Returns {name, old_x, new_x, top, bottom, keep (x, y)} in client coords, or None."""
    x0, y0 = max(0, g.w // 2 - 500), int(g.h * 0.1)
    lines = ocr.read(g.shot(x0, y0, min(1000, g.w - x0), int(g.h * 0.8)), scale=1.5)
    find = lambda *ws: next(((t, b) for t, b in lines if any(ocr.similar(t, w, 0.8) for w in ws)), None)
    old, new = find("Old:", "Old"), find("New:", "New")
    keep = find("Keep Old")
    name = next(((t, b) for t, b in lines if "amulet" in t.lower()), None)
    if not (old and new and keep and name):
        return None
    cx = lambda b: x0 + b[0] + b[2] // 2
    return {"name": name[0].strip(), "old_x": cx(old[1]), "new_x": cx(new[1]),
            "top": y0 + old[1][1] + old[1][3] + 4, "bottom": y0 + keep[1][1] - 4,
            "keep": (cx(keep[1]), y0 + keep[1][1] + keep[1][3] // 2)}


def _read_choice(g):
    """The two stat columns of the keep/replace card. Dark text on the yellow card reads well with plain OCR at
    3x (tested on a real Supreme Star choice). Returns (old, new) as {"name", "stats", "passives"}."""
    from .scan import _snap, parse_stats
    c = _find_choice(g)
    if not c:
        return None, None
    half = max(40, (c["new_x"] - c["old_x"]) // 2)
    out = []
    for cx in (c["old_x"], c["new_x"]):
        col = g.shot(cx - half, c["top"], 2 * half, max(10, c["bottom"] - c["top"]))
        lines = [t.strip().replace("*Passive", "+Passive") for t, _ in ocr.read(col, scale=3)]
        fixed = []
        for l in lines:
            first, _, rest = l.partition(" ")
            fixed.append(f"{first} {' '.join(_snap(w) for w in rest.split())}".strip())
        st, passives = parse_stats(fixed)
        out.append({"name": c["name"], "stats": st, "passives": passives, "lines": fixed})
    return out[0], out[1]


def amulet_advice(g, ctl):
    from . import optimize
    old, new = _read_choice(g)
    if not old:
        return {"text": "No amulet keep/replace screen found. Open it in game first (it shows after an amulet "
                        "is made or dropped)."}
    hive = optimize.hive_type(ctl)["type"]
    farm = [ctl.cfg(f"gather.slot{n}.field", "") for n in (1, 2, 3) if ctl.cfg(f"gather.slot{n}.enabled", n == 1)]
    return optimize.compare_amulets(old, new, hive, farm)


def answer_amulet_prompt(g, ctl):
    """If the game is asking keep old / replace and "keep old" is on, click Keep. Returns True if it did."""
    c = _find_choice(g)
    if c and not ctl.cfg("settings.amuletKeepOld", True):
        from . import pickups  # you choose: the next snapshot (or What Next?) should know your amulets may change
        if getattr(g, "_amulet_seen", None) != c.get("name"):
            g._amulet_seen = c.get("name")
            pickups.event(f"New {c['name']} offered (you choose keep or replace)")
            ctl.log(f"A new {c['name']} is waiting for keep/replace", "warn")
        return False
    if not c:
        return False
    g.click_at(*c["keep"])
    ctl.log(f"Amulet prompt ({c['name']}): kept the old one (Settings > Player)", "info")
    from . import pickups
    pickups.event(f"New {c['name']} offered; kept the old one")
    return True


# ------------------------------------------------------------------ gifted Basic Bee hatcher (untested)
def _hatched_name(g, ctl, secs=2.5):
    """The bee the game says just hatched, read a few times while the hatch plays (the middle of the screen and
    the message feed: where the name shows hasn't been seen in game yet, 2026-12-08), or None."""
    from .scan import bee_name
    end = time.time() + secs
    while time.time() < end:
        for box in ((g.w // 4, g.h // 6, g.w // 2, g.h * 2 // 3), (g.w - 560, g.h - 260, 560, 220)):
            for t, _ in ocr.read(g.shot(*box), scale=1.5):
                name = bee_name(t)
                if name:
                    ctl.sleep(max(0.0, end - time.time()))  # still let the hatch finish
                    return name
        ctl.sleep(0.4)
    return None


def hatch(g, ctl, slot, expect):
    """Use Basic Eggs on one hive slot until a gifted Basic Bee hatches. The slot and the bee in it are picked
    from your hive picture in the GUI and confirmed there (owner, 2026-12-08). Safety: before the first egg the
    slot must still hold the bee you picked (`expect`, its name), so an old hive picture can't make it replace a
    different bee; stops at Max eggs or the first gifted."""
    from . import scan, vision as V
    slot = int(slot)
    max_eggs = int(ctl.cfg("misc.hatcher.maxEggs", 50))
    g.reset()
    cell = next(((x, y) for s, x, y in hive_cells(g) if s == slot), None)
    if cell is None:
        return {"ok": False, "msg": f"There's no hive slot {slot}."}
    g.click_at(*cell)
    ctl.sleep(0.6)
    card = read_bee_card(g)
    g.close_bee_card()
    if not card or card["name"] != expect:
        return {"ok": False, "msg": f"Slot {slot} holds {card['name'] if card else 'nothing I can read'} now, but your "
                                    f"hive picture says {expect}. Nothing was hatched: make a new hive picture and "
                                    "pick again."}
    if card["name"] == "Basic Bee" and card["gifted"]:
        return {"ok": True, "msg": f"Slot {slot} is already a gifted Basic Bee."}
    for n in range(1, max_eggs + 1):
        oy = g.offset()
        g.open_menu("Inventory")
        y = scan.find_item(g, ctl, "Basic Egg", from_bottom=True)
        if y is None:
            g.close_menus()
            return {"ok": False, "msg": f"Out of Basic Eggs after {n - 1}."}
        win.mouse_move(g.x + 30, g.y + y)  # drag the egg onto the cell, as with planters
        ctl.sleep(0.2)
        win.mouse_button(True)
        for i in range(1, 11):
            win.mouse_move(g.x + 30 + (cell[0] - 30) * i // 10, g.y + y + (cell[1] - y) * i // 10)
            ctl.sleep(0.03)
        win.mouse_button(False)
        ctl.sleep(0.6)
        from .planters import _click_word
        if not _click_word(g, ctl, ("yes",), (g.w // 2 - 250, g.h // 2 - 80, 500, 200)):
            g.close_menus()  # don't drag another egg on top of a box that's still open
            return {"ok": False, "msg": f"The game didn't ask to hatch on slot {slot} (egg {n}); stopped. "
                                        f"{n - 1} eggs used."}
        from . import pickups
        pickups.record("Basic Egg", -1, "hatcher")
        hatched = _hatched_name(g, ctl)  # also the wait for the hatch to finish
        g.close_menus()
        for _ in range(3):  # a bee flying past can block the click
            g.click_at(*cell)
            ctl.sleep(0.6)
            card = read_bee_card(g)
            g.close_bee_card()
            if card:
                break
        else:  # it could be the gifted one: another egg would replace it
            return {"ok": False, "msg": f"Couldn't read slot {slot} after egg {n}; stopped, check your hive."}
        # A Basic Egg can (rarely) hatch other low bees (owner): keep rolling whatever it gave, as long as the cell
        # shows the bee the game said hatched; if not, the egg went on another cell. Name not read: only a Basic
        # Bee in the cell is safe to carry on with.
        if card["name"] != (hatched or "Basic Bee"):
            return {"ok": False, "msg": f"Slot {slot} shows {card['name']} after egg {n}, but "
                                        + (f"the game said {hatched} hatched" if hatched else "the hatch couldn't be read")
                                        + ": the egg may have gone on another cell. Stopped; check your hive."}
        if card["name"] == "Basic Bee" and card["gifted"] and ctl.cfg("misc.hatcher.stopGifted", True):
            return {"ok": True, "msg": f"Gifted Basic Bee after {n} eggs!"}
    return {"ok": True, "msg": f"Used {max_eggs} eggs, no gifted yet."}


# ------------------------------------------------------------------ Wind Shrine (untested)
# Natro's gtc-WindShrine: the Coconut route's start, then on to the shrine.
WIND_SHRINE = ("ramp\ndown space d\nwait 0.1\nup space\ngo 2\ndown w\ngo 1.8\nup w\ngo 30\nup d\njump 0.3\n"
               "w 4 d\nw 5 w\nw 3 d\njump 0.3\nw 6 w\nw 2 a w\nw 8 w\ndown w d\ngo 11\ndown space\nup d\n"
               "wait 0.2\nup space\nwait 1.1\njump 0.2\ngo 18\njump 0.2\nwait 0.2\nup w\nw 21 w d\njump 0.3\n"
               "w 3 w\nw 19.5 d\njump 0.3\nw 3 d\nrot r 2\nwait 0.2\nw 13 w d\nw 10 d\ntap lshift\ndown space\n"
               "wait 2\nup space\ntap lshift\nwait 1\ndown space\nwait 0.12\ndown d\nwait 0.13\nup space\nup d\n"
               "w 13 d\nwait 0.75")


def wind_shrine(g, ctl):
    """Walk to the Wind Shrine, open it and donate the chosen item (Natro's click offsets)."""
    from .tasks import _look
    item = ctl.cfg("boost.windShrineItem", "Treat")
    amount = int(ctl.cfg("boost.windShrineAmount", 1))
    g.reset()
    g.run_path(WIND_SHRINE)
    if not _look(g, ctl, ("wind", "shrine", "donate")):
        ctl.log("Wind Shrine: no prompt", "warn")
        return False
    g.tap("e")
    ctl.sleep(2)
    g.click_at(g.w // 2, int(0.74 * g.h) - 5)  # past the dialog
    ctl.sleep(0.5)
    cx, cy = int(0.515 * g.w), int(0.535 * g.h)
    seen = " ".join(t for t, _ in ocr.read(g.shot(cx - 250, cy - 100, 500, 300), scale=1.5))
    if not ocr.similar(seen, item, 0.8):
        ctl.log(f"Wind Shrine: {item} isn't the item shown ({seen[:60]}); not donating", "warn")
        g.close_menus()
        return False
    for _ in range(max(0, amount - 1)):
        g.click_at(cx + 157, cy + 40)  # + one more
    g.click_at(cx - 72, cy + 116)      # Donate
    ctl.log(f"Wind Shrine: donated {amount} {item}", "ok")
    from . import pickups
    pickups.record(item, -amount, "Wind Shrine")
    return True
