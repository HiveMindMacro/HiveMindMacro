"""Player Snapshot: read your inventory (items, planters, amulets...), your bees and your quests from the game's
menus with OCR, and save them per profile to settings/profiles/<profile>/account.json plus a readable
account_log.txt there (one block per
scan, so changes over time can be compared). Planters/quests/crafting use this to know what you have.

Read only: it opens menus, scrolls and closes them. It never clicks an item."""
import json
from collections import Counter
import re
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import ocr, vision as V, win

SETTINGS = Path(__file__).resolve().parent.parent / "settings"


def profile():
    """The GUI's active profile (each profile is its own Roblox account/setup)."""
    try:
        return json.loads((SETTINGS / "state.json").read_text("utf-8")).get("profile") or "Default"
    except (OSError, ValueError):
        return "Default"


def folder():
    """settings/profiles/<active profile>/ : this profile's snapshot, log and planter state."""
    d = SETTINGS / "profiles" / profile()
    d.mkdir(parents=True, exist_ok=True)
    old = SETTINGS / "account.json"  # snapshots from before profiles: hand them to the first profile used
    if old.exists() and not (d / "account.json").exists():
        old.replace(d / "account.json")
        if (SETTINGS / "account_log.txt").exists():
            (SETTINGS / "account_log.txt").replace(d / "account_log.txt")
    return d


def account_file():
    return folder() / "account.json"


def log_file():
    return folder() / "account_log.txt"
PANEL_W = 306  # the menu panel's width (its scroll bar starts at x 306)


def _rows(img):
    """Item rows in a menu panel screenshot: the spans between the gaps. A gap is a line of plain, even
    grey (text lines are uneven, row backgrounds are lighter)."""
    band = img[:, 100:300].astype(int)
    px = band.min(-1)
    med, spread = np.median(px, axis=1), px.std(axis=1)
    colour = np.median(band, axis=1)
    sat = colour.max(-1) - colour.min(-1)
    # gaps are see-through, so the scene tints them a little; a hovered row is flat too but saturated blue
    gap = (med > 100) & (med < 215) & (spread < 25) & (sat < 70)
    rows, start = [], None
    for y, on in enumerate(list(~gap) + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            if y - start >= 55:
                rows.append((start, y))
            start = None
    return rows


_COUNT = re.compile(r"x?\s*([\d][\d,\.]*)(?:\s*/\s*([\d,\.]+))?", re.I)


def _count(img):
    """The count printed on an item icon ("x62", "223/500"): white digits with a dark outline."""
    g = img.astype(int).min(-1)
    b = np.where(g >= 225, 0, 255).astype(np.uint8)
    rgb = np.pad(np.dstack([b] * 3), ((8, 8), (8, 8), (0, 0)), constant_values=255)
    for t, _ in ocr.read(rgb, scale=3):
        t = t.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1").replace(" ", "")
        m = _COUNT.search(t)
        if m:
            return int(re.sub(r"\D", "", m.group(1)) or 0)
    return None


def _page(img):
    """[(title, count)] for the rows on one page of a list menu."""
    out = []
    for y0, y1 in _rows(img):
        row = img[y0:y1, :PANEL_W]
        lines = ocr.read(row[:, 96:], scale=1.5)
        if not lines:
            continue
        title = min(lines, key=lambda l: l[1][1])[0].strip()  # topmost line in the row
        count = _count(row[max(0, y1 - y0 - 45):, 0:96])
        out.append((title, count))
    return out


BEE_TYPES = ("Basic", "Bomber", "Brave", "Bumble", "Cool", "Hasty", "Looker", "Rad", "Rascal", "Stubborn",
             "Bubble", "Bucko", "Commander", "Demo", "Exhausted", "Fire", "Frosty", "Honey", "Rage", "Riley",
             "Shocked", "Baby", "Carpenter", "Demon", "Diamond", "Lion", "Music", "Ninja", "Shy", "Buoyant",
             "Fuzzy", "Precise", "Spicy", "Tadpole", "Vector", "Bear", "Cobalt", "Crimson", "Digital", "Festive",
             "Gummy", "Photon", "Puppy", "Tabby", "Vicious", "Windy")


def bee_name(text):
    """Snap OCR of a bee title to a real bee type ("Bunb0eBee" -> "Bumble Bee"); rare bees use an outlined
    font that OCR mangles. None if it doesn't look like a bee."""
    from difflib import get_close_matches
    t = re.sub(r"[^a-z]", "", text.lower().replace("0", "o"))
    if not t.endswith(("bee", "be", "ee")):
        return None
    t = re.sub(r"b?e+e?$", "", t)
    m = get_close_matches(t, [b.lower() for b in BEE_TYPES], n=1, cutoff=0.6)
    return f"{BEE_TYPES[[b.lower() for b in BEE_TYPES].index(m[0])]} Bee" if m else None


FACES = Path(__file__).resolve().parent / "data" / "bees" / "faces"


def read_bee_faces(g, ctl, pages=40):
    """Bees menu: save each bee type's face (the square icon on its row) to data/bees/faces/<Type>.png and
    read the star by its name (filled = you own the gifted version). Returns {"Basic Bee": True/False, ...}."""
    oy = g.offset()
    g.open_menu("Bees")
    top, bottom = oy + 140, g.h - 120
    FACES.mkdir(parents=True, exist_ok=True)
    try:
        known = json.loads((FACES / "gifted.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    gifted, stale = {}, 0
    try:
        to_top(g, ctl, top, bottom)
        for _ in range(pages):
            img = g.shot(0, top, PANEL_W, bottom - top)
            new = 0
            full = [(y0, y1) for y0, y1 in _rows(img) if y1 - y0 >= 110 and y0 >= 2 and y1 <= img.shape[0] - 2]
            names = []
            for y0, y1 in full:
                lines = ocr.read(img[y0:y1, 96:PANEL_W - 40], scale=1.5)
                names.append(bee_name(min(lines, key=lambda l: l[1][1])[0]) if lines else None)
            # The menu lists every type in BEE_TYPES order, one row each, so a row OCR can't read (rare bees use an
            # outlined font: "Fj7@Bee") is named from a readable row on the same page and how far it is from it.
            anchor = next(((i, BEE_TYPES.index(n.replace(" Bee", ""))) for i, n in enumerate(names) if n), None)
            for i, (y0, y1) in enumerate(full):
                name = names[i]
                if not name and anchor:
                    k = anchor[1] + i - anchor[0]
                    name = f"{BEE_TYPES[k]} Bee" if 0 <= k < len(BEE_TYPES) else None
                row = img[y0:y1]
                if not name or name in gifted:
                    continue
                # the face: the square left of the text, minus its frame; the "x2" count in its corner is
                # painted over with the face's own background
                face = row[12:96, 7:91].astype(np.uint8).copy()
                bg = face[6, 6].copy()
                face[56:, 46:] = np.where((face[56:, 46:].min(-1, keepdims=True) > 200), bg, face[56:, 46:])
                Image.fromarray(face[..., :3]).save(FACES / f"{name.replace(' Bee', '')}.png")
                star = row[8:42, 262:300].astype(int)
                gifted[name] = int((star.max(-1) < 70).sum()) > 60  # filled star = dark pixels
                new += 1
            stale = stale + 1 if new == 0 else 0
            if stale >= 3:
                break
            scroll(g, -2, top, bottom)  # small steps: a row across the panel edge is skipped, the next page has it
            ctl.sleep(0.45)
    finally:
        g.close_menus()
    known.update(gifted)
    (FACES / "gifted.json").write_text(json.dumps(known, indent=1), encoding="utf-8")
    return known


def read_list(g, ctl, tab, pages=60):
    """Open menu `tab`, read every row while scrolling down, close it. {title: count or None}."""
    oy = g.offset()
    g.open_menu(tab)
    top, bottom = oy + 140, g.h - 120
    items, stale = {}, 0
    try:
        to_top(g, ctl, top, bottom)  # menus remember where they were scrolled to
        if tab == "Bees":  # "You Have 50 Bees" sits above the rows
            for t, _ in ocr.read(g.shot(0, top, PANEL_W, 60), scale=1.5):
                items[t] = None
        for _ in range(pages):
            img = g.shot(0, top, PANEL_W, bottom - top)
            new = 0
            for title, count in _page(img):
                if title and title not in items:
                    items[title] = count
                    new += 1
            stale = stale + 1 if new == 0 else 0
            if stale >= 3:  # three pages with nothing new: the end of the list
                # In a small window the panel runs further down than `bottom`, so at the end of the list its last
                # rows sit below what was read (5 jellies missed at 960x540, 2026-12-08): read down to the edge.
                for title, count in _page(g.shot(0, top, PANEL_W, g.h - 10 - top)):
                    if title and title not in items:
                        items[title] = count
                break
            scroll(g, -5, top, bottom)
            ctl.sleep(0.45)
    finally:
        g.close_menus()
    return items


def drag_item(g, ctl, y, tx, ty):
    """Drag the Inventory row at client y onto the game world at (tx, ty) (Natro's MouseClickDrag): how items
    are used on something (planters on a field, Gumdrops on the Gummy Bear statue)."""
    win.mouse_move(g.x + 30, g.y + y)
    ctl.sleep(0.2)
    win.mouse_button(True)
    for i in range(1, 11):
        win.mouse_move(g.x + 30 + (tx - 30) * i // 10, g.y + y + (ty - y) * i // 10)
        ctl.sleep(0.03)
    ctl.sleep(0.2)
    win.mouse_button(False)
    ctl.sleep(0.5)


_found_at = {}  # (item, from_bottom) -> notches scrolled when it was last found, to jump near it next time


def find_item(g, ctl, name, pages=40, from_bottom=False):
    """With the Inventory open: scroll from the top (or from the bottom, upwards: planters sit near the end of
    the list) until a row titled like `name` is on screen. Returns that row's centre y (client coords), or None.
    3 notches a step: bigger steps sometimes skip a row that sits across the panel edge on both pages. Where an
    item was found last time is remembered, and the search jumps to just before it (then checks normally)."""
    top, bottom = g.offset() + 140, g.h - 120
    step = 3 if from_bottom else -3
    key = (name, from_bottom)
    for attempt in (0, 1):
        to_top(g, ctl, top, bottom, down=from_bottom)
        moved = 0
        if attempt == 0 and _found_at.get(key, 0) > 6:
            moved = _found_at[key] - 6  # just before where it was
            scroll(g, moved if from_bottom else -moved, top, bottom)
            ctl.sleep(0.45)
        prev, still = None, 0
        for _ in range(pages):
            img = g.shot(0, top, PANEL_W, bottom - top)
            if prev is not None and np.abs(img.astype(np.int16) - prev).mean() < 1.5:
                still += 1  # a scroll can get lost: only three in a row that don't move mean the end
                if still >= 3:
                    break
            else:
                still = 0
                for y0, y1 in _rows(img):
                    if y1 - y0 < 60 or y0 < 2 or y1 > img.shape[0] - 2:
                        continue  # half a row at an edge: scroll it fully into view first
                    for t, _ in ocr.read(img[y0:y1, 96:PANEL_W], scale=1.5):
                        if ocr.similar(t, name, 0.85):
                            _found_at[key] = moved
                            return top + (y0 + y1) // 2
                prev = img.astype(np.int16)
            scroll(g, step, top, bottom)
            moved += abs(step)
            ctl.sleep(0.45)
        if not _found_at.pop(key, None):
            return None  # searched the whole list from the start
    return None


FULL_PANEL = 720  # menu panel height (px) at 1920x1009, where every step size here was tuned


def scroll(g, notches, top, bottom):
    # Park in the middle of the menu panel and stay there (user: the thin scroll bar at its edge was often
    # missed, and moving away and back can miss too). The row under the cursor turns blue; reads don't mind.
    # A notch moves a fixed ~100 px whatever the window size, so in a smaller window the panel is shorter and
    # the tuned steps jumped past whole rows (owner, 2026-12-08): shrink the steps with the panel.
    # A step is "notches" of 100 px (one notch at 1920x1009 here), shrunk with the panel; how many wheel units
    # that takes on this PC comes from the scroll-speed check (_PX_PER_UNIT, measured in to_top).
    k = min(1.0, (bottom - top) / FULL_PANEL)
    px = notches * 100 * k
    win.wheel_at(g.x + PANEL_W // 2, g.y + (top + bottom) // 2, 0, units=px / _PX_PER_UNIT.get((g.w, g.h), 100 / 120))


_PX_PER_UNIT = {}  # (window w, h) -> menu pixels moved per wheel unit (120 units = 1 notch), measured once


def _text_mask(g, top, bottom):
    # only the white text: the panels are see-through, so the game moving behind them changes everything else
    return g.shot(0, top, PANEL_W, bottom - top).min(-1) >= 200


def _shift(a, b):
    """How many px the list moved up between masks a and b (and how well it matched: share of differing px)."""
    H = a.shape[0]
    d = min(range(0, H - 30), key=lambda d: (a[d:] != b[:H - d]).mean())
    return d, float((a[d:] != b[:H - d]).mean())


def measure_scroll(g, ctl, top, bottom):
    """Scroll-speed check (owner's idea, 2026-12-08): on the owner's laptop one notch moved a whole page, so rows
    were skipped and Movespeed was missed. With the list at the top, scroll down a quarter notch, see how far it
    moved, scroll back. Once per window size."""
    if (g.w, g.h) in _PX_PER_UNIT:
        return
    x, y = g.x + PANEL_W // 2, g.y + (top + bottom) // 2
    a = _text_mask(g, top, bottom)
    win.wheel_at(x, y, 0, units=-30)
    ctl.sleep(0.4)
    d, diff = _shift(a, _text_mask(g, top, bottom))
    win.wheel_at(x, y, 0, units=60)  # back to the top (extra is harmless there)
    ctl.sleep(0.3)
    if d >= 4 and diff < 0.03:  # a clean match; a list too short to scroll moves 0: keep the default
        _PX_PER_UNIT[(g.w, g.h)] = d / 30
        ctl.log(f"Menu scroll speed: {d / 30 * 120:.0f} px per wheel notch", "info")


def to_top(g, ctl, top, bottom, down=False):
    """Scroll a menu list up (or down, to the bottom) until it stops moving."""
    prev = None
    for _ in range(15):
        win.wheel_at(g.x + PANEL_W // 2, g.y + (top + bottom) // 2, -25 if down else 25)  # whole notches: far
        ctl.sleep(0.3)
        # (10 s in the Quests menu when the whole picture was compared, 2026-12-08)
        img = _text_mask(g, top, bottom)
        if prev is not None and (img != prev).mean() < 0.002:
            if not down:
                measure_scroll(g, ctl, top, bottom)
            return
        prev = img


RINGS = {"grey": (177, 187, 180), "orange": (221, 137, 12), "green": (50, 215, 49)}


def _ring_score(Fm, h, w, r0, r1):
    """Share of ring-coloured pixels on the annulus r0..r1 around every pixel (FFT convolution)."""
    yy, xx = np.mgrid[-int(r1) - 1:int(r1) + 2, -int(r1) - 1:int(r1) + 2]
    d = np.hypot(yy, xx)
    k = ((d >= r0) & (d <= r1)).astype(float)
    k /= k.sum()
    K = np.zeros((h, w))
    kh, kw = k.shape
    K[:kh, :kw] = k[::-1, ::-1]
    K = np.roll(K, (-(kh // 2), -(kw // 2)), (0, 1))
    return np.fft.irfft2(Fm * np.fft.rfft2(K), s=(h, w))


def _equip_slots(img):
    """Every equipped-item circle right of the hotbar, however many there are and however they're laid out
    (it varies by player, and the size by window). Each circle has a thin coloured ring (grey amulet, orange
    gear, green voucher): look for ring colour on a circle with no ring colour just inside or outside it, so
    flowers and other blobs of the same colours don't count. Returns [(x, y, ring)] bottom row first."""
    H, W = img.shape[:2]
    x0, y0 = W // 2 + 180, max(0, H - 320)
    a = img[y0:, x0:, :3].astype(int)
    h, w = a.shape[:2]
    m = np.zeros((h, w))
    for c in RINGS.values():
        m = np.maximum(m, np.abs(a - c).sum(-1) < 60)
    Fm = np.fft.rfft2(m)
    best = None
    for R in range(8, 22):  # ring radius (12 at 1920x1009)
        s = _ring_score(Fm, h, w, R - 0.7, R + 0.7) - np.maximum(_ring_score(Fm, h, w, R - 3.7, R - 2.3),
                                                                  _ring_score(Fm, h, w, R + 2.3, R + 3.7))
        if best is None or s.max() > best[0]:
            best = (s.max(), R, s)
    _, R, s = best
    out = []
    for idx in np.argsort(s.ravel())[::-1]:
        y, x = divmod(int(idx), w)
        if s[y, x] < 0.4:
            break
        if any(abs(x - px) < R and abs(y - py) < R for px, py, _ in out):
            continue
        ring = Counter(min(RINGS, key=lambda k: np.abs(a[yy, xx] - RINGS[k]).sum())
                       for t in np.linspace(0, 2 * np.pi, 24, endpoint=False)
                       for yy, xx in [(int(round(y + R * np.sin(t))), int(round(x + R * np.cos(t))))]
                       if 0 <= yy < h and 0 <= xx < w).most_common(1)[0][0]
        out.append((x, y, ring))
    rows = []  # bottom row first, left to right (centres in a row differ by a pixel or so)
    for x, y, r in sorted(out, key=lambda p: -p[1]):
        if not rows or rows[-1][0][1] - y > R:
            rows.append([])
        rows[-1].append((x0 + x, y0 + y, r))
    return [p for row in rows for p in sorted(row)]


def _tooltip_box(img, before=None):
    """The dark hover tooltip in img, cropped, or None. With `before` (the same area with nothing hovered),
    only dark pixels that appeared count, so dark scenery can't join the box."""
    # It's see-through: dark green (13,31,15) over grass, near-black (20,20,20) over the grey road (2026-12-08;
    # only accepting the green cut tooltips over the road short or missed them).
    dark = img.max(-1) < 60
    if before is not None:
        dark &= np.abs(img.astype(int) - before.astype(int)).max(-1) > 25
    rows = np.where(dark.sum(1) > 60)[0]
    if len(rows) < 20:
        return None
    cols = np.where(dark[rows].sum(0) > len(rows) * 0.6)[0]
    if len(cols) < 60:
        return None
    return img[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


# Glyph advances of the tooltip font in px (measured on the game's tooltips): used to tell "+27%" from "+2700".
_ADV = {"+": 9, "x": 8, "1": 5, ".": 4, ",": 4, "%": 8}


def _width(s):
    return sum(_ADV.get(c, 9) for c in s) - 2


def _bands(box):
    """Row ranges of the tooltip's text lines."""
    on = (box.min(-1) >= 150).any(1)
    out, y = [], 0
    while y < len(on):
        if on[y]:
            y0 = y
            while y < len(on) and on[y]:
                y += 1
            out.append((y0, y))
        y += 1
    return out


# Stats the game shows as flat numbers ("+9 Player Movespeed"); "%" and a digit are the same width, so for
# these the width can't decide and "%" is never assumed.
FLAT = ("convert amount", "movespeed", "jump power", "movement collection")  # flat Capacity is "250,000"
# Words of stat names, to snap OCR slips ("Pdllen", "Stunhp") back to the real word.
VOCAB = ("Pollen Bee Bees Attack Capacity Convert Rate Amount Red Blue White Colorless Bomb Buzz Bubble Flame "
         "Field Stump Spider Clover Pumpkin Patch Bamboo Pineapple Sunflower Dandelion Mushroom Strawberry Cactus "
         "Rose Pine Tree Mountain Top Coconut Pepper Honey From Tokens Critical Chance Power Defense Instant "
         "Conversion Ability Token Lifespan Loot Luck Goo Bond Treats Player Movespeed Jump Movement Collection "
         "Gather Honeymaking Speed Precision Duration Haste Focus Pulser Passive Needs Mask Diamond Drain Storm "
         "Petal Trail Star Guiding Pop Bombs").split()


def _fix_number(word, px, rest=""):
    """Windows OCR reads this tiny font's "%" as "0", "00", "1" or ".". Pick the reading of the first word
    whose width in the font matches the `px` it takes on screen: "+2700" is 44 px wide, "+27%" 33."""
    if not re.match(r"^[+x*]?[\dl]", word):
        return word
    sign = word[0].replace("*", "+") if word[0] in "+x*" else ""
    body = word[len(sign):].replace("l", "1")
    if sign == "x":  # multipliers never have "%"
        return "x" + re.sub(r"[^\d.]", "", body)
    if re.match(r"^\d{1,3}([.,]\d{3})+$", body):  # 250,000 (often read 250.000)
        return sign + re.sub(r"\D", "", body)
    d = re.sub(r"[^\d.]", "", body)
    whole = d.rstrip(".")
    pct = [sign + d[:k].rstrip(".") + "%" for k in range(1, len(d) + 1) if d[:k].rstrip(".")]
    flat = any(f in rest.lower() for f in FLAT)
    if flat or not pct:
        return sign + whole
    options = pct if "%" in word else [sign + whole] + pct
    return min(options, key=lambda o: (abs(_width(o) - px), not o.endswith("%")))


def _snap(word):
    from difflib import get_close_matches
    core = re.sub(r"[^A-Za-z?]", "", re.sub(r"[^\x20-\x7e]", "?", word))
    if "?" in core:  # an unreadable letter: "B?e" -> Bee
        hits = [v for v in VOCAB if re.fullmatch(core.replace("?", "."), v)]
        if len(hits) == 1:
            return hits[0]
    if len(core) < 3 or core in VOCAB:
        return word
    m = get_close_matches(core, VOCAB, n=1, cutoff=0.7)
    return m[0] if m else word


def _tooltip(box):
    """Tooltip lines, OCR'd one line at a time (dark padding, inverted, scaled 4x reads best)."""
    out, pad, sc = [], 12, 4
    for y0, y1 in _bands(box):
        line = box[max(0, y0 - 2):y1 + 2]
        g = np.pad(line.min(-1), pad)
        im = Image.fromarray((255 - g).astype(np.uint8))
        im = np.asarray(im.resize((im.width * sc, im.height * sc), Image.LANCZOS))
        words = ocr.read(np.dstack([im] * 3), scale=1, words=True)
        if not words:
            continue
        words.sort(key=lambda w: w[1][0])
        if len(words) > 1 and len(words[0][0]) <= 2 and not re.match(r"^[+x*]", words[0][0]) \
                and re.match(r"^[+x*]", words[1][0]):
            words = words[1:]  # a stray mark left of "+9 ..."
        first, (_, _, ww, _) = words[0]
        rest = " ".join(_snap(t) for t, _ in words[1:])
        text = f"{_fix_number(first, ww / sc, rest)} {rest}".strip()
        out.append(text.replace("*Passive", "+Passive"))
    return out


_STAT = re.compile(r"^([+x-])([\d.]+)(%?)\s+(.+)$")  # "-2% Monster Respawn Time" is a minus stat


def parse_stats(lines):
    """Tooltip stat lines -> ([[stat, kind, value]], [passives]); kind is "%", "x" or "+"
    (an item can have "+250000 Capacity" and "+50% Capacity" both)."""
    stats, passives = [], []
    for t in lines:
        if t.lower().startswith("+passive:"):
            passives.append(t.split(":", 1)[1].strip())
            continue
        m = _STAT.match(t)
        if m:
            op, val, pct, name = m.groups()
            try:
                stats.append([name.strip(" -.:;'"), "x" if op == "x" else "%" if pct else "+", float(val)])
            except ValueError:
                pass
    return stats, passives


def read_equipment(g, ctl):
    """Hover each amulet/gear circle right of the hotbar and read its tooltip.
    Returns [{"name", "stats": [...], "ring": grey|orange|green}]."""
    g.refresh()
    img = g.shot(0, 0, g.w, g.h)
    slots = _equip_slots(img)
    out = []
    x0, y0 = max(0, slots[0][0] - 420) if slots else 0, max(0, g.h - 500)
    win.mouse_move(g.x + 600, g.y + 300)  # off the circles: no tooltip in the "before" picture
    ctl.sleep(0.3)
    before = g.shot(x0, y0, g.w - x0, g.h - y0)
    for x, y, ring in slots:
        # Jump next to the circle, then slide onto it like a hand would: Roblox shows the tooltip on real
        # mouse movement over the icon, not on a cursor that just appears there.
        win.mouse_move(g.x + x - 9, g.y + y - 6)
        ctl.sleep(0.05)
        win.mouse_glide(g.x + x, g.y + y)
        box = None
        for i in range(8):  # the tooltip shows a moment after the cursor moves onto the circle
            win.mouse_glide(g.x + x + (2 if i % 2 else -2), g.y + y + (1 if i % 2 else -1), steps=3, secs=0.04)
            ctl.sleep(0.2)
            box = _tooltip_box(g.shot(x0, y0, g.w - x0, g.h - y0), before)
            if box is not None:
                ctl.sleep(0.15)  # let it finish drawing
                box = _tooltip_box(g.shot(x0, y0, g.w - x0, g.h - y0), before)
                break
        lines = _tooltip(box) if box is not None else []
        if lines:
            stats, passives = parse_stats(lines[1:])
            out.append({"name": lines[0], "ring": ring, "lines": lines[1:], "stats": stats, "passives": passives})
        else:
            ctl.log(f"No tooltip for the item at {x},{y}", "warn")
    win.mouse_move(g.x + 600, g.y + 300)
    return out


def _speed_buffs(g):
    """The speed buffs showing now, in words ("" if none)."""
    g._buff_t = 0  # read the icons fresh, not the 0.25 s cache
    haste, bear, others = g._buffs()
    return ", ".join(([f"Haste x{haste}"] if haste else []) + ([f"{bear} Bear Morph"] if bear else [])
                     + sorted(others))


class _Runner(threading.Thread):
    """Keeps the character running in a loop (forward, left, back, right, with diagonals in between, 0.35 s
    each, a tight loop) until stop(): out-running your bees so no new Haste tokens are picked up, also while a menu is read
    (owner, 2026-12-08: keep running, don't reset, after the buffs run out)."""
    KEYS = (("w",), ("w", "a"), ("a",), ("a", "s"), ("s",), ("s", "d"), ("d",), ("d", "w"))

    def __init__(self):
        super().__init__(daemon=True)
        self._stop_ev = threading.Event()

    def run(self):
        i = 0
        while not self._stop_ev.is_set():
            keys = self.KEYS[i % len(self.KEYS)]
            for k in keys:
                win.key_down(k)
            self._stop_ev.wait(0.35)  # small loop: 1 s legs ran off Mountain Top after the cannon (owner)
            for k in keys:
                win.key_up(k)
            i += 1

    def stop(self):
        self._stop_ev.set()
        self.join(2)


def read_movespeed(g, ctl):
    """Your base move speed from the game's Settings menu (Character Stats > "Movespeed"), which includes gear.
    Only read when no speed buff is up (Haste, a bear morph, Gummy morph, Oil, Super Smoothie...): the stat
    includes them and the macro adds those itself. Returns (speed, None) or (None, why).
    With a buff up (owner's way, 2026-12-08): fire the red cannon to get away from your bees and keep running
    in a loop until the buffs run out, and keep running while the menu is read. The buffs are checked again
    after reading and a read with a buff showing is thrown away (standing still in a field picked up a new
    Haste token once and 41.6 = 32 x Haste 3 was read as the base speed)."""
    g.refresh()
    runner = None
    try:
        for _ in range(3):
            what = _speed_buffs(g)
            v = None
            if what:
                ctl.log(f"Waiting for speed buffs to run out before reading Movespeed ({what})", "info")
                if runner is None:
                    g.reset()
                    # Owner's idea: scroll the Settings menu to Movespeed now, so the number can be read the
                    # moment the buffs end; the menu stays open through the cannon flight and the running.
                    _goto_movespeed(g, ctl)
                    g.run_path("cannon\ndown e\nwait 0.1\nup e\nwait 3")
                    runner = _Runner()
                    runner.start()
                t0 = time.time()
                while what and time.time() - t0 < 90:
                    ctl.sleep(0.3)
                    what = _speed_buffs(g)
                if what:
                    return None, f"a speed buff didn't run out within 90 s ({what})"
                v = _movespeed_on_page(g) if g.open_tab() == V.MENU_TABS.index("Settings") else None
                g.close_menus()
            if not v:
                v = _read_movespeed_stat(g, ctl)
            after = _speed_buffs(g)
            if not after:
                return (v, None) if v else (None, "couldn't find Movespeed in the Settings menu's stats")
            ctl.log(f"A speed buff showed up while reading Movespeed ({after}); reading again", "info")
        return None, "speed buffs kept coming back"
    finally:
        g.close_menus()
        if runner:
            runner.stop()
            g.reset()  # back home from wherever the running ended

def _movespeed_on_page(g):
    """The Movespeed value if its row is on screen in the open Settings menu, else None."""
    top, bottom = g.offset() + 140, g.h - 120
    lines = ocr.read(g.shot(0, top, PANEL_W, bottom - top), scale=1.5)
    label = next((b for t, b in lines if ocr.similar(t.split(":")[0], "Movespeed", 0.85)), None)
    if label:  # its value is on the same row, in the right-hand column
        cy = label[1] + label[3] / 2
        for t, b in lines:
            m = re.fullmatch(r"\s*(\d{1,3}(?:[.,]\d+)?)\s*", t)
            if m and b[0] > 150 and abs(b[1] + b[3] / 2 - cy) < 10:
                v = float(m.group(1).replace(",", "."))
                if 10 <= v <= 120:
                    return v
    return None


def _goto_movespeed(g, ctl):
    """Open the Settings menu and scroll until the Movespeed row shows; the menu is left open. Returns the
    value read there (None if it wasn't found). One notch moves the list ~100 px of a ~730 px panel and Movespeed
    is ~15 notches down (2026-12-08): jump close (or to where it was last found), step 6; else a full pass."""
    g.open_menu("Settings")
    top, bottom = g.offset() + 140, g.h - 120
    v = _movespeed_on_page(g)
    if v:
        return v
    for start in (_MOVESPEED_AT.get("n", 12), 0):
        to_top(g, ctl, top, bottom)
        done = start
        if start:
            scroll(g, -start, top, bottom)
            ctl.sleep(0.35)
        for _ in range(4 if start else 14):
            v = _movespeed_on_page(g)
            if v:
                _MOVESPEED_AT["n"] = max(0, done - 2)
                return v
            scroll(g, -6, top, bottom)
            done += 6
            ctl.sleep(0.35)
    return None


def _read_movespeed_stat(g, ctl):
    """The Movespeed number from the Settings menu's Character Stats (menu closed afterwards), or None."""
    try:
        return _goto_movespeed(g, ctl)
    finally:
        g.close_menus()

_MOVESPEED_AT = {}  # notches down the Settings menu where Movespeed was last found


CASE_X = (284, 190)  # the Beequip Case's red X (also the X of a beequip's details), client px at 1920x1009


def _case_title(g):
    return " ".join(t for t, _ in ocr.read(g.shot(0, 150, 320, 80), scale=1.5))


def _details_open(g):
    """A beequip's details are showing (they have Unequip/Discard buttons; the list doesn't)."""
    text = " ".join(t for t, _ in ocr.read(g.shot(0, 150, 320, 700), scale=1)).lower()
    return any(w in text for w in ("unequip", "discard", "waxes used"))


def read_icicles(g, ctl):
    """Monster Respawn Time from Icicles beequips: Inventory > Beequip Case lists your beequips; hovering an
    item's icon and clicking it shows its stats (owner, 2026-12-08). Only reads: before every icon click the
    window must say "Beequip Case" (a beequip's details have Unequip and Discard buttons where icons are).
    Returns (total % reduction, [one line per Icicles])."""
    total, found = 0.0, []
    _close_case(g, ctl)  # left open earlier: clicking Inventory over it closes everything
    g.open_menu("Inventory")
    oy = g.offset()
    btn = None
    for _ in range(3):
        # the button scrolls with the list, and the snapshot just read the whole Inventory (left at the bottom:
        # menus remember their scroll), so it was never on screen in real snapshots (2026-12-08)
        to_top(g, ctl, oy + 140, g.h - 120)
        btn = next((b for t, b in ocr.read(g.shot(0, oy + 60, PANEL_W, 200), scale=1.5) if "beequip" in t.lower()),
                   None)
        if btn:
            break
        ctl.sleep(0.4)
    if not btn:
        g.close_menus()
        raise RuntimeError("didn't find the Beequip Case button in the Inventory")
    g.click_at(btn[0] + btn[2] // 2, oy + 60 + btn[1] + 10)
    ctl.sleep(1.0)
    if "beequip case" not in _case_title(g).lower():
        g.close_menus()
        raise RuntimeError("the Beequip Case didn't open")
    seen, stale = [], 0
    try:
        for _ in range(20):
            img = g.shot(90, 250, 220, g.h - 380)
            rows = [(t, b[1] + 250) for t, b in ocr.read(img, scale=1.5) if b[3] >= 14 and len(t) <= 22
                    and not t[:1].islower()]  # titles only (descriptions are smaller/longer lines)
            names = [t for t, _ in rows]
            k = max((n for n in range(min(len(seen), len(names)), 0, -1) if seen[-n:] == names[:n]), default=0)
            new = rows[k:]
            seen += [t for t, _ in new]
            stale = stale + 1 if not new else 0
            for name, y in new:
                if not ocr.similar(name, "Icicles", 0.75):
                    continue
                if _details_open(g):  # never click an icon spot while Unequip/Discard could be there
                    raise RuntimeError("a beequip's details were open instead of the list")
                x, iy = g.x + 40, g.y + y + 27  # the icon left of the title
                win.mouse_move(x - 9, iy - 6)
                ctl.sleep(0.05)
                win.mouse_glide(x, iy)
                for i in range(3):
                    win.mouse_glide(x + (2 if i % 2 else -2), iy, steps=3, secs=0.04)
                    ctl.sleep(0.25)
                win.click()
                ctl.sleep(1.0)
                lines = [t for t, _ in ocr.read(g.shot(0, 150, 320, 700), scale=1.5)]
                for t in lines:
                    m = re.search(r"(\d+(?:\.\d+)?)\s*%.*respawn", t, re.I)
                    if m:
                        total += float(m.group(1))
                        found.append(t)
                if not any("respawn" in t.lower() for t in lines):
                    found.append("Icicles: no Monster Respawn line read")
                g.click_at(*CASE_X)  # back to the list
                ctl.sleep(0.8)
            if stale >= 2:
                break
            scroll(g, -3, 250, g.h - 130)
            ctl.sleep(0.5)
    finally:
        _close_case(g, ctl)
        g.close_menus()
    return round(total, 1), found


def _close_case(g, ctl):
    """Close a beequip's details and the Beequip Case if they're open (its title and X scroll with the list)."""
    if _details_open(g):
        g.click_at(*CASE_X)  # details -> list
        ctl.sleep(0.8)
    text = " ".join(t for t, _ in ocr.read(g.shot(0, 150, 320, 700), scale=1)).lower()
    if "equipped" not in text and "beequip case" not in text:
        return
    for _ in range(3):
        scroll(g, 25, 250, g.h - 130)
        ctl.sleep(0.2)
    if "beequip case" in _case_title(g).lower():
        g.click_at(*CASE_X)
        ctl.sleep(0.6)


def write_log(acc):
    """settings/profiles/<profile>/account_log.txt: the latest snapshot only (replaced each time), in sections."""
    det = acc.get("detected", {})
    out = [f"PLAYER SNAPSHOT  {acc['time']}  (profile {profile()})",
           "Complete" if acc.get("complete") else "NOT complete (stopped early): Auto-fill is off", ""]

    def section(title, lines):
        out.extend([f"== {title} ==", *(lines or ["(nothing read)"]), ""])

    section("Problems", [f"- {p}" for p in acc.get("problems", [])] or ["none"])
    section("Detected for Auto-fill", [
        f"Bee count: {acc.get('beeTotal')}",
        f"Move speed: {det.get('moveSpeed') or '-'}" + (f"  ({det['moveSpeedWhy']})" if det.get("moveSpeedWhy") else ""),
        f"Hive slot: {det.get('hiveSlot') or '-'}" + (f"  ({det['hiveSlotWhy']})" if det.get("hiveSlotWhy") else ""),
        f"Monster respawn time: -{det.get('monsterRespawn', 0):g}%  ({det.get('monsterRespawnWhy', '-')})"])
    counts = acc.get("bees", {})
    section("Bees", [f"{acc.get('beeTotal')} bees, {len(set(acc.get('beesSeen', [])))} types"] +
            [f"  {b}" + (f" x{counts[b]}" if counts.get(b) else "") + (" (gifted)" if b in acc.get("gifted", []) else "")
             for b in sorted(set(acc.get("beesSeen", [])))])
    section("Amulets", [f"{e['name']}: " + ", ".join(e["lines"]) for e in acc.get("amulets", [])])
    section("Gear", [f"{e['name']}: " + ", ".join(e["lines"]) for e in acc.get("equipment", [])
                     if e.get("ring") == "orange"])
    section("Gamepass buffs", [e["name"] for e in acc.get("equipment", []) if e.get("ring") == "green"])
    section("Planters", [f"{k} x{v}" for k, v in acc.get("planters", {}).items()])
    section("Quests", [f"{k}: " + "; ".join(o["text"] + (" (done)" if o["done"] else "") for o in objs)
                       for k, objs in acc.get("quests", {}).items()])
    section("Blender recipes you can make now", [f"{k} x{v}" for k, v in acc.get("craftable", {}).items()])
    section("Inventory", [f"{k}: {v}" for k, v in sorted(acc.get("items", {}).items())])
    log_file().write_text("\n".join(out), encoding="utf-8")


def mark_incomplete():
    """A snapshot was stopped part-way: keep the last one's data but don't let it fill in settings."""
    try:
        acc = json.loads(account_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    acc["complete"] = False
    account_file().write_text(json.dumps(acc, indent=1), encoding="utf-8")


def scan(g, ctl):
    """Read inventory, bees and quests; save and return the result."""
    from . import quests
    ctl.status("Taking a Player Snapshot")
    g.refresh()
    g.focus()
    acc = {"time": time.strftime("%Y-%m-%d %H:%M:%S")}
    problems = []  # one plain reason per part that failed or read nothing (shown in the GUI)

    def part(what, fn, empty):
        """Run one part of the snapshot; on an error or an empty result note why and carry on."""
        from .game import NoRoblox, Stop
        try:
            got = fn()
        except (Stop, NoRoblox):
            raise  # stopped (F5/Stop) or Roblox gone: the whole snapshot ends, unfinished
        except Exception as e:
            import traceback
            with open(SETTINGS / "debug.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Player Snapshot, {what}:\n{traceback.format_exc()}")
            problems.append(f"{what}: error ({type(e).__name__}: {e}); details in settings/debug.log")
            ctl.log(f"Player Snapshot · {what} failed: {e}", "warn")
            g.close_menus()
            return empty
        return got

    acc["items"] = part("Inventory", lambda: read_list(g, ctl, "Inventory"), {})
    if not acc["items"]:
        problems.append("Inventory: no items read. The Inventory menu didn't open or its text couldn't be read "
                        "(is something covering the game, or is Roblox minimised?)")
    bees = part("Bees", lambda: read_list(g, ctl, "Bees"), {})
    total = next((int(m.group(1)) for k in bees for m in [re.search(r"have\s+(\d+)\s+bee", k, re.I)] if m), None)
    if total is None:
        problems.append("Bees: couldn't read how many bees you have (the Bees menu header wasn't found)")
    acc["beeTotal"] = total
    acc["bees"], acc["beesSeen"] = {}, []
    for title, count in bees.items():
        name = bee_name(title)
        if name:
            acc["beesSeen"].append(name)
            if count:
                acc["bees"][name] = count
    acc["quests"] = part("Quests", lambda: quests.parse(quests.read_log(g, ctl)), {})
    if not acc["quests"]:
        problems.append("Quests: no quests read (the Quests menu didn't open, or you have none)")
    acc["planters"] = {k: v for k, v in acc["items"].items() if "planter" in k.lower()}
    acc["equipment"] = part("Amulets and gear", lambda: read_equipment(g, ctl), [])
    if not acc["equipment"]:
        problems.append("Amulets and gear: no tooltips read (the circles right of the hotbar weren't found)")
    acc["problems"] = problems
    acc["amulets"] = [e for e in acc["equipment"] if "amulet" in e["name"].lower()]
    acc["gear"] = [e for e in acc["equipment"] if e["ring"] == "orange"]
    from .crafting import craftable
    acc["craftable"] = craftable(acc["items"])
    # What settings can be filled in from the game (applied only when you press Auto-fill settings).
    from . import players
    det = {}

    def detect_speed():
        det["moveSpeed"], det["moveSpeedWhy"] = read_movespeed(g, ctl)

    def detect_gifted():
        acc["gifted"] = [k for k, v in read_bee_faces(g, ctl).items() if v]

    def detect_mrt():
        """Monster Respawn Time reduction: Gifted Vicious Bee hive bonus -15%, plus any "Monster Respawn Time"
        stat on your amulets (Stick Bug Amulets roll it), plus Icicles beequips (Beequip Case)."""
        parts, total = [], 0.0
        ice, lines = read_icicles(g, ctl)
        if ice:
            total += ice
            parts.append(f"Icicles {ice:g}%")
        parts += [l for l in lines if "no Monster" in l]
        if "Vicious Bee" in acc.get("gifted", []):
            total += 15
            parts.append("Gifted Vicious Bee 15%")
        for e in acc.get("equipment", []):
            for stat, kind, val in e.get("stats", []):
                if "respawn" in stat.lower():
                    total += val
                    parts.append(f"{e['name']} {val:g}%")
        det["monsterRespawn"] = round(total, 1)
        det["monsterRespawnWhy"] = ", ".join(parts) or "no reductions found"

    part("Gifted bees", detect_gifted, None)
    part("Monster respawn time", detect_mrt, None)

    def detect_slot():
        det["hiveSlot"], det["hiveSlotWhy"] = players.detect_hive_slot(g, ctl)
        g.reset()

    part("Hive slot", detect_slot, None)  # first (owner): the speed check may end up far from the hive
    part("Move speed", detect_speed, None)
    acc["detected"] = det
    acc["complete"] = True  # ran to the end (a stopped snapshot never gets here; see mark_incomplete)
    account_file().write_text(json.dumps(acc, indent=1), encoding="utf-8")
    write_log(acc)
    ctl.log(f"Player Snapshot: {len(acc['items'])} items, {acc['beeTotal']} bees, "
            f"{len(acc['planters'])} planter types, {len(acc['quests'])} quests, "
            f"{len(acc['amulets'])} amulets, {len(acc['gear'])} gear", "warn" if problems else "ok")
    for p in problems:
        ctl.log(f"Player Snapshot · {p}", "warn")
    return acc
