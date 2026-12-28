"""Misc tab: a picture of your hive, keep/replace advice for amulets, the gifted Basic Bee hatcher, the Wind
Shrine donation, and answering the game's amulet keep/replace prompt with "keep old".

Item-using parts (hatcher, Wind Shrine) are only tested by the owner (don't spend their items)."""
import json
import re
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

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
# the left), owner 2026-12-08.
# The columns LEAN, and by how much depends on where the character stopped: sliding one fixed set of spots sideways was
# right at the bottom and up to 25 px off at the top, onto the neighbour's cell (owner, 2026-12-24: a bee logged
# twice). So the whole honeycomb is fitted in perspective: its four corners (one cell outside the outer cells' middles)
# are moved until the 50 outlines lie on the cells' rims.
_SIDE = {"left": ("a", 350), "right": ("d", -400)}  # side: (walk key, where the hive's foot should come to rest: px right
# of the screen's middle at 1009 tall). Further out on the left of the screen: the open card's tags hang out to its left.
_STEP = 39  # px the hive moves per unit walked


def _corners(x, front=False):
    """The honeycomb's corners at 1920x1009 (clockwise from the top left) with its foot x px right of the middle."""
    if front:  # right after a reset, not zoomed out
        return np.array([(834, 93), (1052, 93), (1047, 501), (839, 501)], float) + [x, 0]
    top, tilt = 960 + 1.24 * x, x / 55  # (measured on four accounts' hives; the other side is its mirror image)
    return np.array([(top - 118, 90 - tilt), (top + 118, 90 + tilt), (960 + x + 97, 498 - tilt), (960 + x - 97, 498 + tilt)])


# The honeycomb itself: columns 1.5 apart, rows sqrt(3), every second column half a cell higher (y down)
_SLOTS = [c * 10 + 10 - r for c in range(5) for r in range(10)]
_COMB = np.array([(c * 1.5, r * 1.732 - c % 2 * 0.866) for c in range(5) for r in range(10)])
# ... and where cells would be just outside it: a column on either side, a row below
_AROUND = np.array([(c * 1.5, r * 1.732 - c % 2 * 0.866) for c in (-1, 5) for r in range(10)] +
                   [(c * 1.5, 17.32 - c % 2 * 0.866) for c in range(5)])
_COMB_BOX = np.array([(-1, -1.8), (7, -1.8), (7, 16.6), (-1, 16.6)])
# Points on a flat-top hexagon's outline (corner radius 1; the edges are 0.866 out, not 1)
_RIM = np.array([(np.cos(np.radians(a)), np.sin(np.radians(a))) for a in range(0, 360, 18)]) * \
    np.array([0.866 / np.cos(np.radians((a % 60) - 30)) for a in range(0, 360, 18)])[:, None]
# Ways to move the four corners: all of them, the top two, the right two, one at a time; sideways and up/down
_MOVES = np.array([[[on * (ax == 0), on * (ax == 1)] for on in who] for who in
                   ((1, 1, 1, 1), (1, 1, 0, 0), (0, 1, 1, 0), (1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))
                   for ax in (0, 1)], float)
_MOVES = np.concatenate([_MOVES, -_MOVES])


def front_cell(g, slot):
    """Client (x, y) of a hive slot right after a reset: lined up with what's on screen, else where it usually is."""
    usual = next(((x, y) for s, x, y in hive_cells(g) if s == slot), None)
    aim = usual and hive_aim(g, 0, span=24, front=True)
    seen = aim and aim["cells"][slot]
    return seen if seen and max(abs(seen[0] - usual[0]), abs(seen[1] - usual[1])) < 22 * g.h / 1009 else usual


def hive_side(g):
    """Which side of the hive to read it from: right for slot 6 (obstacles to its left), else left."""
    return "right" if g.route_slot() == 6 else "left"


def side_view(g, side="left", rows=10):
    """From the hive pad: zoom out to the limit (key held), step to that side until the hive is in place.
    Returns hive_aim's answer there, or None when the hive isn't found."""
    key, rest = _SIDE[side]
    win.key_down("o")
    try:
        g.ctl.sleep(3.5)
    finally:
        win.key_up("o")
    g.ctl.sleep(0.2)
    # Your hive starts in the middle of the screen and is followed from there, a few steps at a time: the hives beside it
    # look just the same, 356 px over. Steps go by what's seen: speed buffs (Haste, bear morph...) change how far a
    # timed walk goes.
    x, per, aim = 0.0, _STEP, None
    for _ in range(10):
        todo = rest - x
        if abs(todo) <= 40:
            break
        steps = min(3.0 if aim else 2.0, abs(todo) / per)
        back = (todo > 0) != (rest > 0)  # walked too far
        g.walk(steps, [("d" if key == "a" else "a") if back else key])
        g.ctl.sleep(0.5)
        way = 1 if todo > 0 else -1
        guess = x + way * steps * per
        # It moved between not at all (a wall) and twice as far as planned, always less than to the next hive
        far = min(270, 2 * steps * per)
        aim = hive_aim(g, x + way * far / 2, rows, far / 2 + 30)
        if aim:
            moved, x = abs(aim["x"] - x), aim["x"]
            if steps > 1:
                if moved < 10:  # something is in the way (the ramp, right of hive 1): the hive reads fine from here too
                    break
                per = min(80.0, max(20.0, moved / steps))
        else:
            x = guess
    if not aim:
        return None
    g.ctl.sleep(0.4)  # the camera glides on for a moment
    return hive_aim(g, x, rows, 60) or aim


def _bend(corners):
    """The 3x3 matrices that take _COMB_BOX to each set of four corners (n, 4, 2)."""
    n, x, y = len(corners), _COMB_BOX[:, 0], _COMB_BOX[:, 1]
    A, b = np.zeros((n, 8, 8)), corners.reshape(n, 8, 1)
    A[:, 0::2, 0] = A[:, 1::2, 3] = x
    A[:, 0::2, 1] = A[:, 1::2, 4] = y
    A[:, 0::2, 2] = A[:, 1::2, 5] = 1
    A[:, :, 6] = -b[..., 0] * np.repeat(x, 2)
    A[:, :, 7] = -b[..., 0] * np.repeat(y, 2)
    return np.concatenate([np.linalg.solve(A, b)[..., 0], np.ones((n, 1))], 1).reshape(n, 3, 3)


def _on_screen(corners, pts):
    """Where the honeycomb's points (m, 2) are for each set of corners: (n, m, 2)."""
    z = np.einsum("nij,mj->nmi", _bend(corners), np.column_stack([pts, np.ones(len(pts))]))
    return z[..., :2] / z[..., 2:]


def _blur(m, n):
    c = np.pad(m, ((n + 1, n), (n + 1, n))).cumsum(0).cumsum(1)
    w = 2 * n + 1
    return (c[w:, w:] - c[:-w, w:] - c[w:, :-w] + c[:-w, :-w]) / w / w


def hive_aim(g, x=0, rows=10, span=170, front=False):
    """Finds your hive's honeycomb on screen, in perspective (~0.5 s), zoomed out, or (front) right after a reset.
    x: where its foot should be, px right of the middle (at 1009 tall), give or take span. rows: how many rows of 5
    you're sure to have (from the bottom).
    {"cells": {slot: (x, y) client px, the middle of each cell}, "rows": how many rows are really there,
     "x": where the foot is, "score"}, or None when it isn't in view."""
    rows = min(10, max(5, rows))  # a new player's hive has 25 slots
    # Half of 1920x1009 for every window: the view is scaled by the window's height, around its middle
    s = 504.5 / g.h
    im = Image.fromarray(np.clip(np.asarray(g.shot(0, 0, g.w, g.h))[..., :3], 0, 255).astype(np.uint8))
    a = np.asarray(im.resize((round(g.w * s), 504), Image.BILINEAR)).astype(np.float32)
    red, green, blue = a[..., 0], a[..., 1], a[..., 2]
    # the rims, orange or (low graphics) bright yellow; a hive's yellow wall counts too, but is the same all over
    m = np.clip((red - blue - 60) / 100, 0, 1) * ((green > 0.45 * red) & (green < 0.97 * red))
    if m.mean() < 0.002:
        return None  # (a loading screen: nothing has a honeycomb's colour)
    maps = _blur(m, 2), _blur(m, 1)
    lum, edges = a.mean(2), np.zeros(m.shape, np.float32)
    edges[1:, 1:] = np.abs(np.diff(lum, axis=0))[:, 1:] + np.abs(np.diff(lum, axis=1))[1:]
    edges = _blur(edges, 4)
    H, W = m.shape
    base = lambda x: _corners(x, front) / 2 + [W / 2 - 480, 0]
    use = np.isin(_SLOTS, [c * 10 + r + 1 for c in range(5) for r in range(rows)])
    around = _AROUND[np.concatenate([np.tile(np.arange(10) >= 10 - rows, 2), np.ones(5, bool)])]

    def look(C, m, comb):  # rim minus inside, for each set of corners and each cell
        out = []
        for pts in (comb[:, None] + _RIM * 0.93, comb[:, None] + _RIM[::2] * 0.5):
            x, y = np.rint(_on_screen(C, pts.reshape(-1, 2))).astype(int).transpose(2, 0, 1)
            v = m[y.clip(0, H - 1), x.clip(0, W - 1)] * ((x >= 0) & (x < W) & (y >= 0) & (y < H))
            out.append(v.reshape(len(C), len(pts), -1).mean(2))
        return out[0] - out[1]

    def score(C, m):
        # One column over and half a cell up, the honeycomb nearly fits itself again. So cells just outside it count
        # against it (an edge shared with a real cell gives up to 0.4), and so does a foot at the wrong height: it's
        # the same everywhere (+-3 here), but 8 higher while you stand on the pad's ring. That tells the column when a
        # balloon hides one (2026-12-24: half a cell is 8 too, and it had slid one over)
        off, side = lambda y: np.abs(C[:, 2:, 1] - y).max(1), np.abs(C[:, 2:, 0].mean(1) - W / 2) * 2
        off = np.where((side > 110) & (side < 245), np.minimum(off(249), off(241)), off(249))
        # A cell behind a balloon still has edges, bare wall has none: two columns over, the honeycomb fits itself exactly
        x, y = np.rint(_on_screen(C, (_COMB[use][:, None] + _RIM[::4] * 0.4).reshape(-1, 2))).astype(int).transpose(2, 0, 1)
        e = edges[y.clip(0, H - 1), x.clip(0, W - 1)].reshape(len(C), -1, 5).mean(2)
        bare = (e < 0.3 * np.median(e, 1, keepdims=True)).mean(1)
        return (look(C, m, _COMB[use]).mean(1) - np.clip(look(C, m, around) - 0.4, 0, None).mean(1) - bare * 0.4
                - (0 if front else np.clip(off - 4, 0, None) * 0.05))  # (that height is the zoomed out view's)

    # A rough look over the whole range, then the best few exactly
    start = np.array([base(at) + [[lean, 0], [lean, 0], [0, 0], [0, 0]]
                      for at in np.arange(x - span, x + span + 1, 8) for lean in (-8, -4, 0, 4, 8)])
    v = np.concatenate([score(part, maps[0]) for part in np.array_split(start, 8)])
    pick = []
    for i in np.argsort(-v):
        if all(abs(start[i][3, 0] - p[3, 0]) > 7 for p in pick):
            pick.append(start[i])
        if len(pick) == 2:
            break

    def settle(C, m, steps):
        now = score(C[None], m)[0]
        for step in steps:
            for _ in range(25):
                v = score(C + _MOVES * step, m)
                j = int(v.argmax())
                if v[j] <= now + 1e-6:
                    break
                now, C = v[j], C + _MOVES[j] * step
        return float(now), C

    foot = lambda C: float((C[2:, 0].mean() - W / 2) * 2)

    def rank(t):  # (never the hive next to where yours can be)
        return t[0] if abs(foot(t[1]) - x) <= span + 30 else -1.0

    best = max((settle(C, maps[0], (4, 2)) for C in pick), key=rank)
    for _ in range(3):  # one column over, half a cell up or down: does it fit better there?
        there = [_on_screen(best[1][None], _COMB_BOX + (dx, dy))[0] for dx in (-1.5, 1.5) for dy in (-0.866, 0.866)]
        other = max((settle(C, maps[0], (4, 2)) for C in there), key=rank)
        if rank(other) <= rank(best) + 0.005:
            break
        best = other
    best = settle(best[1], maps[1], (2, 1, 0.5))
    now, C = best
    if now < 0.12 or rank(best) < 0:  # (0.18-0.68 on real hives, balloons and all; 0.06 at most without one)
        return None
    # Rows that are there: an unbought row has no cells at all
    each = look(C[None], maps[1], _COMB)[0].reshape(5, 10)[:, ::-1]  # [column][row from the bottom]
    there = (each > 0.6 * np.median(each[:, :rows])).sum(0) >= 2  # (a missing row's cells share an edge with the next: 0.4)
    while rows < 10 and there[rows]:
        rows += 1
    xy = (_on_screen(C[None], _COMB)[0] - [W / 2, 252]) / s + [g.w / 2, g.h / 2]
    return {"cells": {slot: (int(x), int(y)) for slot, (x, y) in sorted(zip(_SLOTS, xy))}, "rows": rows,
            "x": foot(C), "score": now}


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


PLAIN_WINGS = np.array([(152, 181, 191), (172, 191, 191), (89, 106, 117)])  # most bees; Music + Commander; Carpenter


def read_gifted(g, at):
    """Is this very bee gifted? From its picture on the open card (at = the card's X button); the card's text never says.
    True / False, None when its wing isn't in the picture. A gifted bee has a star instead of a stripe, and its wings take
    the star's colour with a pattern in it; a normal bee's wing is one flat colour, nearly always the same pale blue. The
    card's picture has its own light, so the colours are the same day and night. On 87 cards of two accounts (2026-12-24)
    normal wings were pale blue or 62-83% one colour, gifted ones never pale blue and 17-43%."""
    k = g.h / 1009
    a = np.asarray(g.shot(int(at[0] + 70 * k), int(at[1] + 45 * k), int(48 * k), int(95 * k)))[..., :3].astype(int).reshape(-1, 3)
    a = a[np.abs(a - (42, 40, 35)).max(1) > 20]  # (the picture's dark background)
    if len(a) < 120 * k * k:
        return None
    colours, n = np.unique(a, axis=0, return_counts=True)
    main = colours[n.argmax()]
    flat = (np.abs(a - main).max(1) <= 2).mean()
    if np.abs(PLAIN_WINGS - main).max(1).min() <= 4 or flat >= 0.56:
        return False
    return True if flat <= 0.49 else None


def read_bee_card(g, at=None, lines=None):
    """The bee info card (after clicking a hive cell): {name, level, rarity, gifted, gifted_card} or None. With `at` (the
    card's X button), only the card's top strip is read: far faster than OCR over most of the screen. With
    `lines`, those OCR lines are parsed instead of reading again. gifted_card: None = its star couldn't be seen."""
    if lines is None:
        at = at or _card_x(g)
        if at:
            lines = _card_lines(g, at)
        else:
            lines = [t for t, _ in ocr.read(g.shot(g.w // 2 - 260, 0, 520, int(g.h * 0.65)), scale=1.5)]
    star = read_gifted(g, at) if at else None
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
    # (\w{2} or a space after it: "(LVI" with its number missing was level 1, 2026-12-25)
    lvl = r"Bee\s*\(\s*L(?:\w{2}|\w?(?=\s))\s*([0-9IlOo|]{1,3})"
    m = (re.search(r"([^\s|]*[A-Za-z][^\s|]*)\s*" + lvl, text)
         or re.search(r"(\S+)\s*(?:\|\s*[^|]{1,12}?\s*)?(?:\|\s*)?" + lvl, text))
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
            "gifted": bool(star), "gifted_card": star}


# Click spots tried per cell, in order: the middle, then a little off it (a bee flying past blocks the click,
# the balloon doesn't). The top cell of columns 2 and 4 sits half under the Make Honey banner: its lower half.


DRIVES = ("Red", "White", "Blue", "Glitched")  # the drive icons beside the Digital Bee's card, top to bottom


def _no_reader():
    """Why the AI text reader isn't there (for the log), "" when it is."""
    from . import paddle
    return "" if paddle.load() else f". The AI text reader can't start here ({paddle._s.get('why')}): run Python_Fix.bat"


def drive_counts(img):
    """{Red, White, Blue, Glitched: count} from the column of drive icons right of the Digital Bee's card, or {}
    when any of the four wasn't read. The counts are YELLOW with a dark outline ("x3"), at the bottom right of each
    icon (51 px apart at 1009 px tall). The line finders miss numbers this short in the whole column, so each one is
    cut out, only its yellow kept (black on white), and read on its own in a few ways; the most-read number wins.
    The mix was picked on 2026-12-14 from what read the game's own digits best."""
    from collections import Counter
    from . import paddle
    if not paddle.load():  # False, it doesn't raise: the owner's laptop stopped at the Digital Bee with 'rec' (2026-12-25)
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
            m = _mutation(text)
            if m:
                break
        out["mutation"] = m
    return out


def _mutation(text):
    """"+25% Convert Amount" from a mutation's text, None if it isn't one."""
    m = re.search(r"(\d+)\s*(%?)\s*(Convert|Gather|Ability|Move|Attack|Energy|Critical|Instant)", text, re.I)
    full = {"convert": "Convert Amount", "gather": "Gather Amount", "ability": "Ability Rate", "move": "Movespeed",
            "critical": "Critical Chance", "instant": "Instant Conversion"}
    return f"+{m.group(1)}{m.group(2)} {full.get(m.group(3).lower(), m.group(3).title())}" if m else None


# View Hive (new in the Beesmas 2026 update): on your hive pad, R puts the camera straight in front of the hive, always in
# the same place and with no bees flying in front. Pointing at a cell (no click) opens a small box beside the hive: a gold
# star if gifted, the name and level, then a green row for a mutation and a brown one for a beequip. Seen 2026-12-25.
# A bee in an active Hive Combo gets the combo's own box under that, and all of it then stands beside the middle of the COMBO:
# far above or below the bee, on either side of the hive (owner, 2026-12-25: 48 of 50 read with two combos).
_VIEW = (959.5, 949, 87.3, 82)  # the middle column's x, its bottom cell's y, the columns' width and the rows' height at 1920x1009


def _view_grid(img):
    """Where the honeycomb really is on this picture, as _VIEW but in its own pixels, or None. A friend's window showed it
    elsewhere, and the mouse missed every few slots (owner, 2026-12-26). A cell has an orange rim and none inside."""
    H0, W0 = img.shape[:2]
    s = 504 / H0
    r, g, b = np.moveaxis(np.asarray(Image.fromarray(np.asarray(img)[..., :3].astype(np.uint8)).resize((round(W0 * s), 504), Image.BILINEAR)).astype(np.float32), 2, 0)
    rim = np.clip((r - b - 60) / 100, 0, 1) * ((g > 0.45 * r) & (g < 0.97 * r))
    H, W = rim.shape
    cells = np.array([(c - 2, -(n + c % 2 * .5)) for n in range(10) for c in range(5)])
    around = np.array([(c - 2, -(n + .5)) for c in (-1, 5) for n in range(10)] + [(c - 2, 1 - c % 2 * .5) for c in range(5)])

    def rims(P, m, at, on=_RIM[::2]):  # how much each of these cells looks like one, for every try in P
        def ring(size):
            x, y = (np.rint(P[:, i, None, None] + P[:, i + 2, None, None] * (at[None, :, None, i] + size * on[None, None, :, i] / d)).astype(int)
                    for i, d in ((0, 1.5), (1, 1.732)))
            return (m[y.clip(0, H - 1), x.clip(0, W - 1)] * ((x >= 0) & (x < W) & (y >= 0) & (y < H))).mean(2)
        return ring(.93) - ring(.5)

    def score(P, m):
        return rims(P, m, cells).mean(1) - np.clip(rims(P, m, around) - .4, 0, None).mean(1)

    def settle(p, m, steps):
        now = score(p[None], m)[0]
        for step in steps:
            for _ in range(40):
                near = p + moves * step
                v = score(near, m)
                if v.max() <= now + 1e-6:
                    break
                now, p = v.max(), near[v.argmax()]
        return now, p
    moves = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, .25, 0], [0, 0, 0, .25], [0, 1, 0, .12], [0, 1, .12, .12]])
    moves = np.concatenate([moves, -moves])
    soft = _blur(rim, 2)
    tries = np.array([(W / 2 + dx, 473 + dy, 43.6 * z, 41 * z) for z in np.arange(.8, 1.21, .04)
                      for dx in range(-48, 49, 6) for dy in range(-72, 73, 6)])
    v = np.concatenate([score(p, soft) for p in np.array_split(tries, 20)])
    best = []
    for i in np.argsort(-v)[:200]:
        if len(best) < 4 and all(np.abs(tries[i][:2] - q[:2]).max() > 8 for q in best):
            best.append(tries[i])
    p = max((settle(p, soft, (4, 2)) for p in best), key=lambda t: t[0])[1]
    # A hive with fewer rows fits a few rows too low just as well. The camera always stands in the same place, so it's the row
    # nearest to where the lowest one belongs. (Never by whether that row shows: with something in front of it the grid went
    # five rows up, and the upper half of the picture came twice; owner, 2026-12-26)
    p = p - (0, p[3] * round((p[1] - H / 2) / p[3] - (_VIEW[1] - 504.5) / _VIEW[3]), 0, 0)
    now, p = settle(p, _blur(rim, 1), (2, 1, .5))
    # With fewer slots the hive stands higher: half a row for 45, and the nearest row was then the one under it, by the taskbar
    # (owner, 2026-12-27). So rows without cells at the bottom are left out, but only if the hive is higher or also ends lower
    # at the top: something in front of a full one is neither.
    # (By the outer half of the cells: a row without any still shares its other edges with the next one. Without: 0.00, the faintest real one 0.12.)
    under, above = (rims(p[None], soft, cells, _RIM[half])[0].reshape(10, 5).mean(1) > .06 for half in (_RIM[:, 1] > .3, _RIM[:, 1] < -.3))
    if under.any() and above.any():
        low, top = int(under.argmax()), int(above[::-1].argmax())
        off = (p[1] - H / 2) / p[3] - (_VIEW[1] - 504.5) / _VIEW[3]
        if low and low <= top + 1 and (top or off > .35):
            p = p - (0, p[3] * low, 0, 0)
    return tuple(p / s) if now > .2 else None


def view_cells(g):
    """{slot: (x, y)} of the 50 cells in View Hive: where they are on the screen, or where they should be if that isn't clear."""
    k = g.h / 1009
    x, y, wide, high = getattr(g, "shot", None) and _view_grid(g.shot(0, 0, g.w, g.h)) or \
        (g.w / 2 + (_VIEW[0] - 960) * k, g.h / 2 + (_VIEW[1] - 504.5) * k, _VIEW[2] * k, _VIEW[3] * k)
    return {c * 10 + r + 1: (round(x + (c - 2) * wide), round(y - (r + c % 2 * .5) * high)) for c in range(5) for r in range(10)}


def hovered(g, spots, want=None):
    """While an item is carried in View Hive: the slot the game has it over, 0 for none, None if nothing is carried. The slots that take the item are green
    then, and that one is white (seen 2026-12-27). want: the slot it should be over. An egg hides most of its white (0.10-0.21 is
    left, 0.48 with a jelly), while a flying bee can make another slot look white for a moment: so it's looked at first."""
    k = (spots[11][0] - spots[1][0]) / 96
    yy, xx = np.mgrid[-34:35, -44:45]
    ring = [(np.rint(d[(np.hypot(xx / 1.2, yy) > 26) & (np.hypot(xx / 1.2, yy) < 34)] * k).astype(int)) for d in (xx, yy)]
    img = np.asarray(g.shot(0, 0, g.w, g.h))[..., :3].astype(int)
    green, white = {}, {}
    for s, (x, y) in spots.items():
        p = img[(y + ring[1]).clip(0, img.shape[0] - 1), (x + ring[0]).clip(0, img.shape[1] - 1)]
        green[s] = ((p[:, 1] > 170) & (p[:, 0] < 90) & (p[:, 2] < 130)).mean()
        white[s] = (p.min(1) > 205).mean()
    if sum(v > 0.2 for v in green.values()) < 3:
        return None  # nothing is carried
    if green.get(want, 1) < 0.1 and white[want] > 0.06:
        return want
    s = max(white, key=white.get)
    return s if white[s] > 0.2 and green[s] < 0.1 else 0


def in_view(g):
    """In View Hive: the R banner right of the middle is red ("Exit Hive View"), on the pad it's blue ("View Hive")."""
    k = g.h / 1009
    a = np.asarray(g.shot(int(g.w / 2 + 230 * k), int(76 * k), int(164 * k), int(30 * k)))[..., :3].astype(int)
    return ((a[..., 0] > 150) & (a[..., 1:].max(-1) < 100)).mean() > 0.4


def find_tip(img):
    """(x0, y0, x1, y1) of the box's yellow title bar in this picture, or None: a line of 60 yellow pixels above the name, and
    how far down its left edge goes."""
    a, n = np.abs(np.asarray(img)[..., :3].astype(int) - (255, 232, 93)).max(-1) < 8, 60
    sums = np.cumsum(np.pad(a, ((0, 0), (1, 0))), 1, dtype=np.int32)
    ys, xs = np.nonzero(sums[:, n:] - sums[:, :-n] == n)
    for y0 in np.unique(ys):
        x0, x1 = xs[ys == y0].min(), xs[ys == y0].max() + n
        edge = a[y0:, x0 + 1:x0 + 5].all(1)
        high = len(edge) if edge.all() else int(edge.argmin())
        if 12 < high < (x1 - x0) / 2.5:
            return int(x0), int(y0), int(x1), int(y0) + high
    return None


def read_tip(img, box):
    """The bee in this box, the same way read_bee_card and read_worn give it, and "combo": the active Hive Combo it's in, ""
    for none; None if its name wasn't readable."""
    x0, y0, x1, y1 = box
    img = np.asarray(img)[..., :3].astype(np.uint8)
    readers = (lambda c: ocr.read(c, scale=2.5), lambda c: ocr.read_other(c, scale=2.5), lambda c: ocr.read(c, scale=4))
    first = lambda crop, use: next((v for r in readers if (v := use([t for t, _ in r(crop)]))), None)
    title = img[y0:y1, x0:x1]
    card = first(title, lambda lines: read_bee_card(None, lines=[" ".join(lines)]))
    if not card:
        return None
    from . import beerules, beequips
    from difflib import get_close_matches
    star = bool((np.abs(title.astype(int) - (255, 172, 51)).max(-1) < 12).sum() > (y1 - y0) ** 2 * 0.06)
    card.update(rarity=beerules.rarity(card["name"]) if card["name"] in beerules.BEES else "", gifted=star, gifted_card=star,
                beequip="", mutation="")
    high = y1 - y0
    dark = np.abs(img[y1:, x0 + 1:x0 + 1 + high // 5].astype(int) - (18, 17, 10)).max(-1).min(1) < 20  # the panel's edge (black in a small window); the ground behind can be brown too
    line = high // 4  # (under the title)
    dark[:line] = True
    below = img[y1:, x0:x1][:(len(dark) if dark.all() else int(dark.argmin())) if dark[line:line + 3].all() else 0]  # 0: no rows at all
    green = np.nonzero((np.abs(below[:, :high * 2].astype(int) - (67, 255, 87)).max(-1) < 12).sum(1) > high * 0.3)[0]
    green = green[green < high * 2]
    if len(green):
        card["mutation"] = first(below[max(0, green[0] - 3):green[-1] + 4, int(high * 1.35):], lambda lines: _mutation(" ".join(lines)))
    rest = below[green[-1] + 1 if len(green) else 0:][:int(high * 2.2)]
    brown = np.nonzero((np.abs(rest.astype(int) - (175, 137, 105)).max(-1) < 14).mean(1) > 0.4)[0]
    if len(brown) and brown[0] < high:
        names = {re.sub("[^a-z]", "", n.lower()): n for n in beequips.stats()}
        near = lambda lines: get_close_matches(re.sub("[^a-z]", "", "".join(lines).lower()), names, 1, 0.6)
        found = first(rest[brown[0]:brown[0] + int(high * 1.15), int(high * 1.35):], near)
        card["beequip"] = names[found[0]] if found else None
    # the combo's box starts right under it: its name on a slate bar, as wide as the box
    under = np.abs(img[y1 + len(below):][:int(high * 1.6)].astype(int) - (52, 62, 72)).max(-1) < 8
    slate = np.nonzero(under[:, x0:x1].mean(1) > 0.6)[0]
    card["combo"] = ""
    top = y1 + len(below) + int(slate[0]) if len(slate) else 0
    if top and (np.abs(img[top - high // 3:top, x0:x1].astype(int) - (210, 230, 243)).max(-1) < 20).mean(1).max() > 0.6:  # (the box's pale rim)
        from .combos import combos
        xs = np.nonzero(under[slate[0]])[0]
        names = {re.sub("[^a-z]", "", c["name"].lower()): c["name"] for c in combos()}
        near = lambda lines: get_close_matches(re.sub("[^a-z]", "", "".join(lines).lower()), names, 1, 0.7)
        found = first(img[top:top + int(high * 0.95), xs[0]:xs[-1] + 1], near)
        card["combo"] = names[found[0]] if found else None
    return card


def open_view(g, ctl):
    """Into View Hive, from the hive pad. False if it didn't open."""
    for _ in range(2):
        if in_view(g):
            return True
        g.tap("r")
        if any(in_view(g) or ctl.sleep(0.2) for _ in range(10)):
            ctl.sleep(0.8)  # the camera glides there
            return True
    return False


def view_hive(g, ctl, want=50):
    """Every bee by pointing at its cell in View Hive: {slot: bee or {"empty": True}}, or None if the view didn't open.
    Starts and ends on the hive pad. Only the Digital Bee is clicked, for its drives."""
    k, cells = g.h / 1009, {}
    if not open_view(g, ctl):
        return None
    spots = view_cells(g)

    last = {"box": None, "img": None}  # the box read last

    def point(slot, wait):
        x, y = spots[slot]
        sides = [int(g.w / 2 + (left - 960) * k) for left in ((400, 1190) if slot <= 30 else (1190, 400))]
        win.mouse_glide(g.x + x, g.y + y)
        win.mouse_nudge()
        start, before, late = time.time(), None, None
        stood = start  # since when the box is where it is
        while time.time() < start + wait:
            ctl.sleep(0.05)
            for left in sides:
                img = g.shot(left, 0, int(330 * k), g.h)
                tip = find_tip(img)
                if tip:
                    break
            box = tip and (left, *tip)
            if box != before:
                stood = time.time()
            # A combo's bee: the box comes where it would without one, jumps up up to 0.14 s later, and the combo's own box
            # shows 0.03-0.15 s after that (measured 2026-12-25). So it's read when it stood still for 0.2 s.
            elif box and time.time() - stood >= 0.2:
                own = np.asarray(img)[tip[1]:tip[1] + 4 * (tip[3] - tip[1]), tip[0]:tip[2], :3].astype(int)
                # The same box in the same place: still the last bee's, or the next bee of the same combo with the same rows
                same = box == last["box"] and own.shape == last["img"].shape and np.abs(own - last["img"]).max(-1).mean() < 6
                if not same or time.time() - start > 0.35:
                    card = read_tip(img, tip)
                    if card and not (same and not card["combo"]):  # (without a combo every slot has its own place for it)
                        last.update(box=box, img=own)
                        rows = (card["mutation"] != "") + (card["beequip"] != "")
                        if card["combo"] != "" or tip[1] > y - (27 + 19 * rows) * k:
                            return card
                        late = {**card, "combo": None}  # it stands higher than that only in a combo, whose box comes a moment later
            before = box
        # Not sure: point again later. It can be the box of the cell above, which the mouse came past (2026-12-26: slot 12's bee in 11)
        return late if wait > 1 else None

    bees = lambda: sum(1 for c in cells.values() if c.get("name"))
    for again in (False, True):  # the second time only what gave no box, in case the game hung
        if again and bees() < want:  # (the first look can have come while the camera still moved)
            win.mouse_glide(g.x + int(g.w / 2 - 270 * k), g.y + g.h // 2)  # beside the hive (under it is the taskbar)
            ctl.sleep(0.4)
            spots = view_cells(g)
        for slot in [s for s in spots if not again or not cells[s].get("name")]:
            if again and bees() >= want:
                break
            # (every slot, also when `want` bees are read: that count can be from before you got more)
            ctl.status(f"Reading your hive · {bees()}/{max(want, bees())} bees · slot {slot}")
            cells[slot] = point(slot, 1.4 if again else 0.6 if bees() >= want else 1) or {"empty": True}
            if cells[slot].get("name") == "Digital Bee":
                g.quick_click(*spots[slot])
                ctl.sleep(0.4)
                at = _card_x(g) or (ctl.sleep(0.4) or _card_x(g))
                cells[slot]["drives"] = read_drives(g, at) if at else {}
                if not cells[slot]["drives"]:
                    ctl.log("Digital Bee drives: couldn't read them" + _no_reader(), "warn")
                if at:
                    g.quick_click(at[0] + 22, at[1] + 20)
        if not bees():
            break  # the cells aren't where they should be: no use pointing again
    g.tap("r")
    any(not in_view(g) or ctl.sleep(0.2) for _ in range(10))
    return dict(sorted(cells.items()))


def hive_picture(g, ctl, bees_total=None):
    """Reset to your hive, read every bee (View Hive; from the side, card by card, if that doesn't work), and save hive.json
    + hive.png in your profile folder."""
    from .scan import folder, read_bee_faces
    try:
        gifted_types = json.loads((folder() / "gifted.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        gifted_types = read_bee_faces(g, ctl)  # first time: faces + gifted stars from the Bees menu
    g.reset()
    if not g.at_hive():
        return {"msg": "Couldn't get to your hive."}
    g.shift_lock(False)  # once here, so the quick clicks below can reach the cells
    # How many bees you have: unbought slots are empty, and clicking them never opens a card, so without this
    # the reader kept retrying them until its time limit (owner, 2026-12-08)
    # bees_total: the count the Player Snapshot just read (owner, 2026-12-11: the saved snapshot still said 50 after
    # going to 45, so it kept clicking the 5 empty top slots); otherwise the last saved snapshot
    try:
        want = int(bees_total or json.loads((folder() / "account.json").read_text(encoding="utf-8")).get("beeTotal") or 0)
    except (OSError, ValueError, TypeError):
        want = 0
    want = want or int(ctl.cfg("settings.beeCount", 0) or 0)
    known, want = 0 < want <= 50, want if 0 < want <= 50 else 50
    t0 = time.time()
    cells = view_hive(g, ctl, want)
    count = sum(1 for c in (cells or {}).values() if c.get("name"))
    if not count or (known and count < want):
        # What View Hive showed stays: its gold star is surer than the wings on a bee card (owner, 2026-12-25)
        ctl.log(f"Hive picture: View Hive showed {count} of {want} bees: reading {'the rest ' * bool(count)}from the side", "warn")
        seen = {s: c for s, c in (cells or {}).items() if c.get("name")}
        cells = side_hive(g, ctl, want, gifted_types)
        if not cells and not seen:
            return {"msg": "Couldn't see your hive from the side (something in the way?). Try again."}
        # (from the side it can aim a whole column off: 2026-12-25, with combos on the hive)
        both = [s for s in seen if (cells or {}).get(s, {}).get("name")]
        if sum(cells[s]["name"] == seen[s]["name"] for s in both) < 0.8 * len(both):
            ctl.log("Hive picture: the side view didn't match View Hive, so it wasn't used", "warn")
            cells = {}
        cells = dict(sorted({**{s: {"empty": True} for s in range(1, 51)}, **(cells or {}), **seen}.items()))
    out = folder()
    (out / "hive.json").write_text(json.dumps(cells, indent=1), encoding="utf-8")
    path = out / "hive.png"
    render_hive(cells).save(path)
    gifted = sum(1 for c in cells.values() if c.get("gifted"))
    bees = sum(1 for c in cells.values() if c.get("name"))
    secs = int(time.time() - t0)
    return {"msg": f"Read {bees}/{max(want, bees)} bees ({gifted} gifted) in {secs // 60}m {secs % 60}s. Saved {path}",
            "path": str(path)}


def side_hive(g, ctl, want, gifted_types):
    """Every bee by clicking its cell from the side and reading its card (how it was done before View Hive): {slot: bee or
    {"empty": True}}, None if the hive isn't in sight."""
    side = hive_side(g)
    aim = side_view(g, side, -(-want // 5))  # zoomed out to the limit, a few steps to the side: see _SIDE
    if not aim:
        return None
    cells, near = {}, None
    seen, last = {}, None  # {a bee's bond number: its slot}, the slot of the card that's open
    # ONE pass over the slots and ONE click per slot, never more (owner, 2026-12-11: going back over them re-clicked
    # the empty top slots and broke). No new bee card after the click = an empty or unbought slot: on to the next.
    bees = lambda: sum(1 for c in cells.values() if c.get("name"))
    # Unbought slots are whole rows at the TOP (the hive grows a row of 5 at a time from the bottom; owner,
    # 2026-12-11: with 45 bees the top cell of every column is empty): never clicked. The rows are seen in the picture
    # itself (fewer bees than slots: the empty slot can be in any row).
    rows = max(aim["rows"], -(-want // 5))

    def click(slot):
        """Click this slot: (the open card's place or None, its lines, its bee's bond number)."""
        nonlocal near
        g.quick_click(*aim["cells"][slot])
        ctl.sleep(0.25)  # the card opens or switches to this bee
        at = _card_x(g, near) or (ctl.sleep(0.2) or _card_x(g, near))
        near = at or near
        if not at:
            return None, [], None  # no card: an empty or unbought slot
        # Did the card switch to this bee? Its bond number says (names alone skipped every second Buoyant
        # Bee: same type and level read the same; the card's picture changes anyway as its bars animate).
        lines = _card_lines(g, at)
        if _bond(lines) in seen:
            # Still the last bee: a late card, or an empty slot. One more look before deciding: a late card read
            # as empty here put the next slot's click onto this bee and shifted the rest (2026-12-11).
            ctl.sleep(0.3)
            lines = _card_lines(g, at)
        return at, lines, _bond(lines)

    def read_all(slots=range(1, 51)):
        nonlocal aim, last
        for slot in slots:
            if bees() >= want:
                break  # every bee you own is read: the rest are empty (below)
            if (slot - 1) % 10 >= rows:
                continue
            ctl.status(f"Reading your hive · {bees()}/{want} bees · slot {slot}")
            cells[slot] = {"empty": True}
            at, lines, bond = click(slot)
            if not at:
                continue
            if bond in seen and seen[bond] == last:
                ctl.log(f"Hive picture: slot {slot} still showed the last bee's card (bond {bond}): counted empty")
                continue  # unchanged: the click missed this cell, or it's empty
            if bond in seen:
                # A bee that was read in another slot already: one of the two clicks was off its cell (owner, 2026-12-24:
                # a bee logged twice). Line up again and click this one more time; what shows now counts.
                other = seen[bond]
                aim = hive_aim(g, aim["x"], rows, 60) or aim
                at, lines, bond = click(slot)
                ctl.log(f"Hive picture: slot {slot} showed slot {other}'s bee; lined up again: " +
                        ("no card" if not at else "the same bee, so it's this slot's" if seen.get(bond) == other else "another bee"))
                if not at:
                    continue
                if bond in seen:
                    cells[seen[bond]] = {"empty": True}
            card = read_bee_card(g, at, lines)
            if not card:
                ctl.log(f"Hive picture: slot {slot}'s card wasn't readable: {' | '.join(lines)[:160]!r}")
            if card:
                if card["gifted_card"] is None:  # the next best: you have (or had) a gifted one of its type
                    card["gifted"] = bool(gifted_types.get(card["name"]))
                    ctl.log(f"Hive picture: couldn't see if slot {slot}'s {card['name']} is gifted, going by your Bees menu", "info")
                if card["name"] == "Digital Bee":
                    card["drives"] = read_drives(g, at)
                    ctl.log("Digital Bee drives: " + (", ".join(f"{k} {v}" for k, v in card["drives"].items())
                                                      if card["drives"] else "couldn't read them" + _no_reader()))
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
            last = slot
            if bond:
                seen[bond] = slot

    read_all()
    # A balloon can hide a column or two, and the honeycomb then fits itself one or two columns over: whole columns at one
    # side hold nothing although you own bees there. Then (only then) it moves over that far and reads once more.
    column = lambda c: any((cells.get(c * 10 + r + 1) or {}).get("name") for r in range(rows))
    left, right = next((c for c in range(5) if column(c)), 0), next((c for c in range(5) if column(4 - c)), 0)
    if bees() and want > 5 * (rows - 1) and max(left, right) and bees() <= want - (rows - 1) * max(left, right):
        wide = (aim["cells"][41][0] - aim["cells"][1][0]) / 4 * 1009 / g.h  # px between two columns
        again = hive_aim(g, aim["x"] + (left if left >= right else -right) * wide, rows, 15)
        if again and abs(again["x"] - aim["x"]) > wide / 2:
            ctl.log(f"Hive picture: {max(left, right)} column(s) at the side showed no bees: I was that far off, reading again", "warn")
            before, count = dict(cells), bees()
            aim, last = again, None
            cells.clear()
            seen.clear()
            read_all()
            if bees() < count:  # (it was right the first time)
                cells.clear()
                cells.update(before)
    # With as many bees as slots in those rows, one that gave no card can't be empty: a bee flew in front of it (2 of 45 on
    # 2026-12-24). Only those get a second click, never a slot that may be empty.
    missed = [s for s in range(1, 51) if (s - 1) % 10 < rows and not (cells.get(s) or {}).get("name")]
    if 0 < len(missed) <= 10 and len(missed) == want - bees():
        ctl.log(f"Hive picture: slot {', '.join(map(str, missed))} had something in front of it: once more", "info")
        read_all(missed)

    at = _card_x(g)
    if at:  # close the card at the end
        g.quick_click(at[0] + 22, at[1] + 20)
    for slot in range(1, 51):  # slots after the last bee read: unbought (empty)
        cells.setdefault(slot, {"empty": True})
    return dict(sorted(cells.items()))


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
    badge and a star for gifted; an outline round each active Hive Combo, named at the side; a title bar with the counts
    and a Hive Mind watermark. Drawn at 2x and scaled down for smooth edges."""
    from .combos import look, tint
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
    icons, stars = {}, []

    def middle(slot):
        c, row = (slot - 1) // 10, (slot - 1) % 10  # row 0 = bottom
        return r + 10 * S + c * 1.5 * r, h - foot - r * 0.9 - row * r * 1.732 - (r * 0.866 if c % 2 else 0)
    for slot in range(1, 51):
        cx, cy = middle(slot)
        hexp = lambda rr: [(cx + rr * np.cos(np.radians(a)), cy + rr * np.sin(np.radians(a))) for a in range(0, 360, 60)]
        bee = bees[slot - 1]
        if not bee:
            d.polygon(hexp(r - 2 * S), fill=(70, 52, 18, 255), outline=(40, 28, 8, 255))
            d.text((cx, cy), "?", fill=(150, 115, 50, 255), font=big, anchor="mm")
            continue
        rim = next((v for k, v in RARITY.items() if k in str(bee.get("rarity", "")).lower()), (150, 110, 40))
        # (faint and thin, so the combos' outlines stand out; owner, 2026-12-26)
        d.polygon(hexp(r - 2 * S), fill=tuple(int(0.4 * v + 0.6 * b) for v, b in zip(rim, (70, 52, 18))) + (255,))
        d.polygon(hexp(r - 5 * S), fill=(255, 200, 60, 255) if bee.get("gifted") else (214, 162, 42, 255))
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
            stars.append((cx + 26 * S, cy - 28 * S))
    # the colour the game gives the combo, between two dark lines like in the game
    active = [(c["name"], tint(c["id"]), c["slots"]) for c in look({int(s): b for s, b in cells.items()}) if c["state"] == "active"]
    for _, col, slots in active:
        spots = [middle(s) for s in slots]
        for grow, thick, fill in ((2.5, 9, tuple(v // 5 for v in col)), (0.5, 7, col)):
            whole, line = Image.new("L", img.size, 0), Image.new("L", img.size, 0)
            for cx, cy in spots:
                p = hexp(r)
                ImageDraw.Draw(whole).polygon(hexp(r + grow * S), fill=255)
                for a in range(6):  # the edges with no other bee of the combo behind them
                    nx, ny = (cx + 1.732 * r * np.cos(np.radians(60 * a + 30)), cy + 1.732 * r * np.sin(np.radians(60 * a + 30)))
                    if all(abs(nx - x) + abs(ny - y) > r / 2 for x, y in spots):
                        e = ImageDraw.Draw(line)
                        e.line([p[a], p[(a + 1) % 6]], fill=255, width=2 * thick * S)
                        for x, y in (p[a], p[(a + 1) % 6]):
                            e.ellipse([x - thick * S, y - thick * S, x + thick * S, y + thick * S], fill=255)
            img.paste(fill + (255,), mask=ImageChops.darker(whole, line))  # (only the inner half of the line)
    for x, y in stars:
        _star(d, x, y, 10 * S, (255, 255, 255, 255), (130, 90, 0, 255))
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
    rows += [("Hive Combos", len(active))] * bool(active) + [(c, 0) for c in active]
    row_h = min(34 * S, (h - foot - top - 20 * S) / max(1, len(rows)))
    ic = int(min(26 * S, row_h - 4 * S))
    name_f = _font(int(min(14, row_h / S * 0.45)) * S, True)
    for i, (name, n_) in enumerate(rows):
        y = top + 6 * S + i * row_h + row_h / 2
        if name == "Hive Combos":
            d.line([sx + 12 * S, y - row_h / 2, w - 24 * S, y - row_h / 2], fill=(90, 66, 24, 255), width=S)
            d.text((sx + 12 * S, y), name, fill=(255, 196, 40, 255), font=name_f, anchor="lm")
            d.text((w - 24 * S, y), str(n_), fill=(255, 196, 40, 255), font=name_f, anchor="rm")
            continue
        if isinstance(name, tuple):  # an active combo: its colour and its name, smaller if it's a long one
            size = int(min(14, row_h / S * 0.45)) * S
            while size > 8 * S and d.textlength(name[0], font=_font(size, True)) > w - 24 * S - sx - 32 * S:
                size -= S
            d.rounded_rectangle([sx + 12 * S, y - 5 * S, sx + 22 * S, y + 5 * S], 3 * S, fill=name[1] + (255,))
            d.text((sx + 30 * S, y), name[0], fill=name[1] + (255,), font=_font(size, True), anchor="lm")
            # its bees, if there's room: two combos can have the same colour
            faces, fs = [icons.get(bees[s - 1]["name"].replace(" Bee", "")) for s in name[2]], int(min(20 * S, ic))
            if all(faces) and sx + 36 * S + d.textlength(name[0], font=_font(size, True)) < w - 24 * S - len(faces) * (fs + S):
                for j, face in enumerate(faces):
                    img.alpha_composite(face.resize((fs, fs), Image.LANCZOS), (int(w - 24 * S - (len(faces) - j) * (fs + S)), int(y - fs / 2)))
            continue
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
    buttons. Returns {name, old_x, new_x, top, bottom, keep (x, y), replace (x, y) or None} in client coords, or None."""
    x0, y0 = max(0, g.w // 2 - 500), int(g.h * 0.1)
    lines = ocr.read(g.shot(x0, y0, min(1000, g.w - x0), int(g.h * 0.8)), scale=1.5)
    find = lambda *ws: next(((t, b) for t, b in lines if any(ocr.similar(t, w, 0.8) for w in ws)), None)
    old, new = find("Old:", "Old"), find("New:", "New")
    keep = find("Keep Old")
    name = next(((t, b) for t, b in lines if "amulet" in t.lower()), None)
    if not (old and new and keep and name):
        return None
    cx = lambda b: x0 + b[0] + b[2] // 2
    # (the button beside Keep Old, not the word in the text above)
    swap = next((b for t, b in lines if t.lower().strip(" .!").startswith("replace") and len(t) < 14
                 and abs(b[1] - keep[1][1]) < 0.03 * g.h and abs(cx(b) - cx(keep[1])) > 60), None)
    return {"name": name[0].strip(), "replace": swap and (cx(swap), y0 + swap[1] + swap[3] // 2), "old_x": cx(old[1]), "new_x": cx(new[1]),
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


# ------------------------------------------------------------------ gifted Basic Bee hatcher
def read_result(g):
    """The card that says what a bee turned into: {name, rarity, gifted, x, y} (x, y: its X button), None if it isn't open or its
    rarity can't be read. name is None when only that can't be read: its font is outlined."""
    from . import vision as V
    from .scan import bee_name
    from difflib import get_close_matches
    top = g.offset() + 80
    hit = V.find(g.shot(g.w // 2 - 300, top, 600, int(g.h * 0.5)), "result_x", 30)
    if not hit:
        return None
    x, y = g.w // 2 - 300 + hit[0] - 2, top + hit[1] - 2
    title, bar = (np.asarray(g.shot(x, y + a, 309, h))[..., :3].astype(np.uint8) for a, h in ((34, 58), (200, 36)))
    rarity = name = None
    gifted = int((np.abs(title.astype(int) - (255, 172, 51)).max(-1) < 12).sum()) > 60  # the stars beside its name
    for read, scale in ((ocr.read_other, 1.5), (ocr.read, 2.5), (ocr.read_other, 2.5)):
        rarity = rarity or next((m[0] for t, _ in read(bar, scale=scale) for w in t.title().split()
                                 if (m := get_close_matches(w, ("Common", "Rare", "Epic", "Legendary", "Mythic", "Event"), 1, 0.6))), None)
        text = " ".join(t for t, _ in read(title, scale=scale))
        gifted |= "gifted" in text.lower()
        m = re.search(r"([^\W\d_]+)\s+Bee", text)
        name = name or (m and rarity and bee_name(m[0], rarity))
        if rarity and name:
            break
    return rarity and {"name": "Basic Bee" if rarity == "Common" else name, "rarity": rarity, "gifted": gifted, "x": x + 21, "y": y + 17}


def hatch(g, ctl, slot, expect):
    """Basic Eggs on one hive slot until a gifted Basic Bee hatches, in View Hive (owner, 2026-12-27: no bees or walls in the
    way of the drag). The game takes no Basic Egg on a Basic Bee, so a Royal Jelly turns each one into something else first
    (as Natro's hatcher). The slot and its bee are picked from your hive picture and confirmed there (owner, 2026-12-08)."""
    g.reset()
    if not g.at_hive():
        return {"ok": False, "msg": "Couldn't get to your hive. Nothing was hatched."}
    g.shift_lock(False)
    if not open_view(g, ctl):
        return {"ok": False, "msg": "View Hive (R) didn't open. Nothing was hatched."}
    r = _hatch(g, ctl, int(slot), expect)
    ctl.log(f"Hatcher: {r['msg']}", "ok" if r["ok"] else "warn")
    g.close_menus()
    for _ in range(2):
        if not in_view(g):
            break
        g.tap("r")
        any(not in_view(g) or ctl.sleep(0.2) for _ in range(10))
    return r


def _egg_rows(g, ctl):
    """row(item) -> (count, y) of the Basic Egg or Royal Jelly row in the Inventory, None if you have none. Once the first is found the
    list is moved in small steps until both are on screen, and then never again (owner, 2026-12-27); with too many items between
    them it goes back and forth."""
    from . import rbc, scan, shop
    top, bottom = g.offset() + 140, g.h - 120
    pair, at, state = ("Basic Egg", "Royal Jelly"), {}, {"tried": False}

    def seen():
        at.clear()
        at.update({i: y for t, _, y in rbc._rows_now(g) for i in pair if shop.says(t, i)})
        return at

    def step(notches):
        scan.scroll(g, notches, top, bottom)
        ctl.sleep(0.3)
        return seen()

    def there(item):
        """Its count, if it's still where it was seen (one row read instead of the whole page)."""
        y = at.get(item)
        lines = ocr.read(g.shot(96, y - 45, scan.PANEL_W - 96, 90), scale=1.5) if y else ()
        if not lines or not shop.says(min(lines, key=lambda l: l[1][1])[0], item):
            return None
        return scan._count(g.shot(0, y, 96, 45)), y

    def row(item):
        g.open_menu("Inventory")
        if hit := there(item):
            return hit
        if not seen():
            if scan.find_item(g, ctl, item, from_bottom=True, exact=True) is None:
                return None
            seen()
        if not state["tried"]:
            state["tried"] = True
            while len(at) == 1:  # (the jelly is further down; when the first one goes off the screen they don't fit)
                here = dict(at)
                step(-0.5 if "Basic Egg" in here else 0.5)
                if at == here:
                    break  # the end of the list
        for _ in range(15):
            if item in at:
                return there(item) or (None, at[item])
            step(-2 if item == "Royal Jelly" else 2)
        if scan.find_item(g, ctl, item, from_bottom=True, exact=True) is None:
            return None
        seen()
        return there(item) or (item in at and (None, at[item])) or None
    return row


def _hatch(g, ctl, slot, expect):
    from . import beerules, pickups, scan, shop
    max_eggs = int(ctl.cfg("misc.hatcher.maxEggs", 50))
    spots = view_cells(g)
    cell = spots.get(slot)
    if cell is None:
        return {"ok": False, "msg": f"There's no hive slot {slot}."}
    used, left, row = {"Basic Egg": 0, "Royal Jelly": 0}, {}, _egg_rows(g, ctl)
    end = lambda ok, text: {"ok": ok, "msg": f"{text} Used {used['Basic Egg']} Basic Eggs and {used['Royal Jelly']} Royal Jelly."}
    box = (g.w // 2 - 250, g.h // 2 - 130, 500, 260)

    def look():
        """The bee in the slot now, by clicking it. Only at the start and when the game's own card can't be read. None: unreadable."""
        for _ in range(3):
            if not open_view(g, ctl):
                return None
            g.quick_click(*cell)
            ctl.sleep(0.6)
            card = read_bee_card(g)
            g.close_bee_card()
            if card and card["gifted_card"] is not None:
                return {**card, "rarity": beerules.rarity(card["name"]) if card["name"] in beerules.BEES else ""}
        return None

    def result():
        """What the item gave, from the card the game shows, which is closed again (it covers the middle of the hive)."""
        got, late = None, time.time() + 4
        while time.time() < late and not (got and (got["name"] or time.time() > late - 2)):
            ctl.sleep(0.1)
            got = read_result(g) or got
        if got:
            g.quick_click(got["x"], got["y"])
        else:
            g.close_bee_card()
        # (a gifted or mythic one whose name isn't readable: the bee's own card says it)
        return got if got and (got["name"] or not (got["gifted"] or got["rarity"] == "Mythic")) else look()

    bee = look()
    if not bee or bee["name"] != expect:  # an old hive picture: it would replace another bee
        return {"ok": False, "msg": f"Slot {slot} holds {bee['name'] if bee else 'nothing I can read'} now, but your hive picture says {expect}. "
                                    "Nothing was hatched: make a new hive picture and pick again."}
    if bee["name"] == "Basic Bee" and bee["gifted"]:
        return {"ok": True, "msg": f"Slot {slot} is already a gifted Basic Bee."}
    try:
        have = {c["name"] for s, c in json.loads((scan.folder() / "hive.json").read_text(encoding="utf-8")).items() if c.get("gifted") and int(s) != slot}
    except (OSError, ValueError):
        have = set()
    while used["Basic Egg"] < max_eggs:
        ctl.status(f"Hatching · egg {used['Basic Egg'] + 1} of {max_eggs}")
        if not open_view(g, ctl):
            return end(False, "View Hive closed and didn't open again; stopped.")
        item = "Royal Jelly" if bee["name"] == "Basic Bee" else "Basic Egg"
        at = row(item)
        if not at:
            return end(False, f"No {item} found in your Inventory; stopped.")
        if at[0] and left.get(item) and at[0] < left[item] - 1:  # one drop used many
            return end(False, f"{left[item] - at[0]} {item} went at once; stopped. Turn Auto-Jelly off in the game first.")
        left[item] = at[0]
        for _ in range(5):  # a drop doesn't always take, as with planters
            if scan.drag_item(g, ctl, at[1], *cell, over=lambda: hovered(g, spots, slot), want=slot) and \
                    any(shop.asked(g) or ctl.sleep(0.1) for _ in range(15)):
                break
        else:
            return end(False, f"The game didn't take the {item} on slot {slot}; stopped.")
        # "Transform Rad Bee? (Lvl 11)": it names the bee the item is over, so a drop on another slot is answered No
        lines = shop.texts(g, box)
        yes = next((t for t in lines if shop.says(t[0], "Yes")), None)
        asks = " ".join(t[0] for t in lines if t is not yes and not shop.says(t[0], "No"))
        over = (m := re.search(r"([^\W\d_]+)\s+Bee", asks)) and scan.bee_name(m[0])
        if not yes or not over or (bee["name"] and over != bee["name"]) or any(w in asks.lower() for w in ("ticket", "robux", "combo", "auto")):
            ctl.log(f"Hatcher: the game asked {asks[:120]!r} with {bee['name']} in slot {slot}: No", "warn")
            g.quick_click(*((yes[1] + 198, yes[2]) if yes else (g.w // 2 + 100, g.h // 2 + 49)))
            return end(False, f"The game asked something unexpected on slot {slot} (see the log), so I answered No and stopped.")
        g.quick_click(yes[1], yes[2])
        used[item] += 1
        pickups.record(item, -1, "hatcher")
        bee = result()
        if not bee:  # it could be the gifted one: the next one would replace it
            return end(False, f"Couldn't read slot {slot} after that; stopped, check your hive.")
        if bee["name"] == "Basic Bee":
            if bee["gifted"] and ctl.cfg("misc.hatcher.stopGifted", True):
                return end(True, "Gifted Basic Bee!")
        elif bee["rarity"] == "Mythic" or (bee["gifted"] and bee["name"] not in have):
            return end(True, f"Stopped so you can keep it: {'gifted ' if bee['gifted'] else ''}{bee['name']} in slot {slot}.")
    return end(True, "No gifted Basic Bee yet.")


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
