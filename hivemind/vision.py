"""Screen reading: capture, colour checks and template search. No OCR, no exact-text matching."""
import io
import base64
import functools
import threading
from pathlib import Path

import mss
import time

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
BUILTIN = ROOT / "templates"
USER = ROOT.parent / "settings" / "templates"  # recaptured templates override the built-in ones
_tls = threading.local()


class _Sct:
    """A thread's own screen grabber, closed when the thread ends: every gather starts new threads, and each left 8 MB behind
    (0.3-1 GB a night, 2026-12-31)."""
    def __init__(self):
        self.s = (mss.MSS if hasattr(mss, "MSS") else mss.mss)()  # mss 10 renamed mss() to MSS()
        self.grab = self.s.grab

    def __del__(self):
        self.s.close()


def grab(x, y, w, h, size=None):
    """RGB int16 array of a screen region (int16 so colour differences can go negative). size (w, h): shrunk to that
    by picking pixels, before the slow part (for the field model: 28 ms instead of 60, 2026-12-24)."""
    s = getattr(_tls, "sct", None)
    if s is None:
        s = _tls.sct = _Sct()
    a = np.asarray(s.grab({"left": int(x), "top": int(y), "width": int(w), "height": int(h)}))
    if size:
        a = pick(a, *size)
    return a[:, :, 2::-1].astype(np.int16)


def pick(a, w, h):
    """The picture at w x h, taking the nearest pixel (no blending)."""
    ys, xs = ((np.arange(n) + 0.5) * m / n for n, m in ((h, a.shape[0]), (w, a.shape[1])))
    return a[ys.astype(int)[:, None], xs.astype(int)]


def to_jpeg_b64(img, width=640, quality=70):
    im = Image.fromarray(img.astype(np.uint8))
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode()


def to_png(img):
    buf = io.BytesIO()
    Image.fromarray(img.astype(np.uint8)).save(buf, "PNG")
    return buf.getvalue()


class Template:
    """Opaque pixels must match; transparent pixels are ignored (same idea as Natro's 1-bit needles)."""

    def __init__(self, path):
        a = np.asarray(Image.open(path).convert("RGBA")).astype(np.int16)
        self.h, self.w = a.shape[:2]
        ys, xs = np.nonzero(a[:, :, 3] > 0)
        self.points = [(int(y), int(x), a[y, x, :3]) for y, x in zip(ys, xs)]


_cache = {}


def save_user_template(name, crop, trim=False):
    """Save crop as settings/templates/<name>.png, which overrides the built-in one from then on. Only the
    bright (white lettering) pixels must match; the rest is see-through. With trim, the picture is cut down
    to those pixels (fine for lettering scored by match_score; not for templates whose top-left is used as
    a position, like e_button). Returns the path, or None if there's nothing bright enough to keep."""
    crop = np.asarray(crop)
    bright = (crop >= 200).all(2)
    if trim:
        if bright.sum() < 30:
            return None
        ys, xs = np.nonzero(bright)
        crop, bright = (a[ys.min():ys.max() + 1, xs.min():xs.max() + 1] for a in (crop, bright))
    alpha = np.where(bright, 255, 0) if bright.sum() >= 10 else np.full(bright.shape, 255)
    if crop.size == 0:
        return None
    out = USER / f"{name}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.dstack([crop.astype(np.uint8), alpha.astype(np.uint8)]), "RGBA").save(out)
    return out


def template(name):
    path = USER / f"{name}.png"
    if not path.exists():
        path = BUILTIN / f"{name}.png"
    key = (str(path), path.stat().st_mtime)
    if key not in _cache:
        _cache[key] = Template(path)
    return _cache[key]


def _colour_masks(img, points, tol):
    """Whole-image 'within tol of this colour' masks, one per distinct template colour. Template
    pixels mostly share a few colours, so this is far cheaper than comparing per pixel."""
    masks = {}
    for _, _, c in points:
        k = tuple(int(v) for v in c)
        if k not in masks:
            masks[k] = (np.abs(img - c) <= tol).all(2)
    return masks


def find(img, name, tol):
    """Top-left (x, y) of the first match of template `name` in img, or None."""
    t = template(name)
    H, Wd = img.shape[:2]
    h, w = H - t.h + 1, Wd - t.w + 1
    if h <= 0 or w <= 0:
        return None
    # masks made only when a point needs them: with no match the search usually ends within a few points, and
    # making all of a big template's colour masks up front cost ~0.6 s (the bee card X has 68 colours), which
    # froze the character for that long every 5 s while gathering (owner, 2026-12-08)
    masks = {}
    m = np.ones((h, w), bool)
    for y, x, c in t.points:
        k = tuple(int(v) for v in c)
        if k not in masks:
            masks[k] = (np.abs(img - c) <= tol).all(2)
        m &= masks[k][y:y + h, x:x + w]
        if not m.any():
            return None
    ys, xs = np.nonzero(m)
    return int(xs[0]), int(ys[0])


def match_score(img, name, tol, step=3):
    """Best fraction (0..1) of a template's opaque pixels that match anywhere in img. Unlike find(),
    a few off pixels (anti-aliasing, a bee in front) don't fail the whole match."""
    t = template(name)
    H, Wd = img.shape[:2]
    h, w = H - t.h + 1, Wd - t.w + 1
    if h <= 0 or w <= 0:
        return 0.0
    pts = t.points[::step]
    masks = _colour_masks(img, pts, tol)
    acc = np.zeros((h, w), np.int32)
    for y, x, c in pts:
        acc += masks[tuple(int(v) for v in c)][y:y + h, x:x + w]
    return float(acc.max()) / len(pts)


def is_cream(px):
    """The see-through frame of the Honey/Pollen boxes (2026 UI). It's always very light but takes on
    the colour behind it: (232,227,209) normally, (255,252,215) by a glowing hive, (235,255,255) over cyan."""
    return px.min(-1) >= 195


def is_banner_blue(px):
    """The see-through blue of in-game info banners, e.g. (85,131,192) to (101,162,255)."""
    r, g, b = px[..., 0], px[..., 1], px[..., 2]
    return (r >= 40) & (r <= 115) & (g >= 95) & (g <= 175) & (b >= 185) & (b - r >= 80)


def pollen_fill(row):
    """(filled pixels, box width) of the Pollen box from one pixel row through it, or None.
    The row should start left of the box's grey value area."""
    cream = is_cream(row)
    xs = np.nonzero(cream)[0]
    if len(xs) == 0:
        return None
    start = xs[0] + np.argmax(~cream[xs[0]:])          # first non-cream pixel after the left frame
    rest = np.nonzero(cream[start + 20:])[0]
    if not len(rest):
        return None
    end = start + 20 + rest[0]                          # right frame
    box = row[start:end]
    colourful = (box.max(1) - box.min(1)) > 60          # the fill is colourful; the empty part is grey
    # The fill grows from the left, so measure that run and ignore stray colour further along.
    # A gap of 4+ grey pixels ends it (shorter gaps are anti-aliasing).
    grey_run = np.convolve(~colourful, np.ones(4, int), "valid") == 4
    filled = int(np.argmax(grey_run)) if grey_run.any() else len(box)
    return filled, int(end - start)


def first_word(mask, gap=6):
    """Keep only the first group of text in a white-text mask; anything after a gap of `gap`+ empty
    columns is blanked. In the Pollen box that keeps "pollen/capacity" and drops the "(+N/sec)" rate,
    which keeps ticking down even while standing still."""
    cols = mask.any(0)
    xs = np.nonzero(cols)[0]
    if not len(xs):
        return mask
    run, end = 0, len(cols)
    for x in range(xs[0], len(cols)):
        run = run + 1 if not cols[x] else 0
        if run >= gap:
            end = x - gap + 1
            break
    out = mask.copy()
    out[:, end:] = False
    return out


def pollen_percent(row):
    """Backpack % from one pixel row through the Pollen box, or None if the box isn't there."""
    f = pollen_fill(row)
    return None if f is None else int(round(100 * f[0] / max(1, f[1])))


def is_info_banner(img):
    """A blue banner with white text centred under the top bar: blue in the middle, not at the 500px
    region's edges, with white lettering on it. Sky, blue flowers and plain blue objects don't count."""
    blue = is_banner_blue(img)
    w = blue.shape[1]
    mid = blue[:, w // 2 - 60:w // 2 + 60].mean(1)
    edges = np.maximum(blue[:, :40].mean(1), blue[:, -40:].mean(1))
    rows = (mid >= 0.6) & (edges <= 0.1)
    if w == 500:  # "R View Hive" beside it: only on your own hive. That button is blue at the edge too, and with cyan honeycomb
        # behind the other end the banner was missed 22 of 31 times: 10 s and one more reset each (2026-12-30)
        key = img[:, 441:474]
        light = ((key.min(-1) >= 195) & (key.max(-1) - key.min(-1) <= 25)).mean(1) >= 0.5
        hive = (mid >= 0.6) & light & (blue[:, 480:].mean(1) >= 0.5)
        rows = rows | hive if hive.sum() >= 15 else rows
    if rows.sum() < 15:
        return False
    white_text = (img[rows].min(-1) >= 235).sum()
    return int(white_text) >= 150


def is_red_banner(img):
    """The solid red banner with white text and no E key, in the same place: "<name> has Disabled Trade Requests"."""
    r, g, b = img[..., 0], img[..., 1], img[..., 2]
    # (200, 39, 27) with a quarter of what's behind it showing through: (170, 43, 46) over dark, (215, 92, 84) over a
    # white hive, where a tighter limit walked past it (owner, 2026-12-23)
    red = (r >= 135) & (r <= 228) & (g <= 108) & (b <= 108) & (r - np.maximum(g, b) >= 60)
    m = red.shape[1] // 2
    # it's 350 wide: just inside both ends, the colour must be what's just outside seen through the banner (brown wood
    # and orange hives next to it count as red too)
    left, right = (np.abs(img[:, i:i + 6].mean(1) - 0.25 * img[:, o:o + 6].mean(1) - (150, 29, 20)).max(-1) <= 45
                   for i, o in ((m - 173, m - 187), (m + 167, m + 181)))
    if min(left.sum(), right.sum()) < 20:
        return False
    # the solid rows above, between and below the lettering
    rows = np.flatnonzero(red[:, m - 120:m + 120].mean(1) >= 0.5)
    rows = rows[(left | right)[rows]]
    if len(rows) < 12 or not 25 <= rows[-1] - rows[0] <= 75:
        return False
    return int((img[rows[0]:rows[-1], m - 120:m + 120].min(-1) >= 170).sum()) >= 150


def prompt_colour(img):
    """Looks for the E-key prompt in img. Returns 'blue' (e.g. Make Honey), 'red' (Stop Making Honey),
    'other', 'info' for a blue banner with no E key (on your hive with an empty backpack: "To Make Honey,
    Collect Pollen From Flower Fields"), or None. Uses only colours, never the text."""
    hit = find(img, "e_button", 2)
    if not hit:
        return "info" if is_info_banner(img) else None
    y = min(img.shape[0] - 1, hit[1] + 15)
    seg = img[y, hit[0]:hit[0] + 160]
    sat = seg.max(1) - seg.min(1)
    if not (sat > 60).any():
        return "other"
    r, g, b = (int(v) for v in seg[np.argmax(sat > 60)])
    return "blue" if b > r + 60 else "red" if r > b + 100 else "other"


# ---------------------------------------------------------------- shops (2026 UI)
SHOP_PANEL = (50, 131, 255)  # the solid blue Buy/Equip box with the arrows, bottom centre of any shop


def shop_panel(img):
    """True if the bottom-centre strip (screen centre +-200px, 76-88% down) shows the shop's blue
    Buy/Equip panel. It's interface, not world, so lighting doesn't change it."""
    return int((np.abs(img - np.array(SHOP_PANEL)) <= 25).all(-1).sum()) >= 6000


# ---------------------------------------------------------------- game menu tabs (2026 UI)
MENU_TABS = ["Inventory", "Quests", "Bees", "Badges", "Settings", "Shop"]
MENU_TAB_X = [28, 83, 138, 193, 248, 303]  # icon centres, 55px apart from the left edge
MENU_TAB_Y = 109                            # icon centre, below the bar top


# Each menu panel has a solid strip of its own colour down its right side (x=306). It doesn't scroll,
# isn't see-through and isn't player-specific, so it says which menu is open more reliably than the icons.
MENU_STRIP_X = 306
MENU_STRIP_Y = (180, 830)  # below the bar top
MENU_COLOURS = [(150, 149, 156), (73, 111, 134), (154, 153, 125), (156, 106, 31), (100, 107, 118), (45, 137, 62)]


def open_menu(strip):
    """Which menu is open, from the strip at MENU_STRIP_X (rows MENU_STRIP_Y). Returns a tab index,
    -1 for "a menu is open but its colour is unknown", or None for no menu."""
    med = np.median(strip, 0)
    if (np.abs(strip - med).max(1) <= 12).mean() < 0.9:  # not a solid strip: no panel there
        return None
    dists = [float(np.abs(med - np.array(c)).sum()) for c in MENU_COLOURS]
    best = min(range(len(dists)), key=dists.__getitem__)
    return best if dists[best] <= 45 else -1


def tab_xs(k=1.0):
    """MENU_TAB_X for menus k times as big as on this PC (Game.ui)."""
    return [int(round(x * k)) for x in MENU_TAB_X]


def menu_vote(strip, row, k=1.0):
    """Which menu is open, or None. Two signals must agree before the macro acts on it:
    - The panel's colour strip (opaque, unaffected by what's behind the panel) must be one solid colour
      that matches a menu's colour by proportion (how red/green/blue, so a darkened/faded screen still
      matches): distance <= 20.
    - That tab's icon must be brighter than the median of the six (as a ratio, so lighting that shifts all
      six together cancels out), unless the colour match is near-exact (<= 5).
    A tinted frame (damage flash) or a plain object behind the panel spot fails one of these, and the
    macro does nothing: clicking a tab when no menu is open would OPEN one. The next check catches it."""
    med = np.median(strip, 0)
    if (np.abs(strip - med).max(1) <= 12).mean() < 0.9:
        return None
    chroma = lambda c: np.asarray(c, float) / max(1.0, float(np.sum(c)))
    d = np.array([np.abs(chroma(med) - chroma(c)).sum() * 1000 for c in MENU_COLOURS])
    t = int(np.argmin(d))
    r = max(8, int(22 * k))
    bright = np.array([np.percentile(row[:, max(0, cx - r):cx + r].min(-1), 95) for cx in tab_xs(k)], float)
    lift = bright / max(1.0, float(np.median(bright))) - 1
    return t if d[t] <= 5 or (d[t] <= 20 and lift[t] >= 0.05) else None


def combos_window(strip, row, k=1.0):
    """The Hive Combos window is open: its panel is one solid grey, and the Bees icon is the whitest of the six."""
    med = np.median(strip.astype(int), 0)
    if (np.abs(strip - med).max(1) <= 12).mean() < 0.8 or np.abs(med - (139, 142, 144)).max() > 8:
        return False
    r = max(8, int(22 * k))
    white = [np.percentile(row[:, max(0, cx - r):cx + r].min(-1), 95) for cx in tab_xs(k)]
    return int(np.argmax(white)) == MENU_TABS.index("Bees")


def open_menu_tab(row):
    """Index of the open menu tab, or None. `row` is a 44px-tall strip centred on the tab icons, from x=0.
    Closed tab icons are cream (~240,232,210); the open one turns pure white. The icons are slightly
    see-through, so a white object behind one can add some white: the whitest tab wins."""
    counts = [int((row[:, max(0, cx - 22):cx + 22].min(-1) >= 250).sum()) for cx in MENU_TAB_X]
    best = max(range(len(counts)), key=counts.__getitem__)
    return best if counts[best] >= 300 else None


# ---------------------------------------------------------------- buff icons (2026 UI)
ICON = 38          # buff icons are 38px squares in a row, starting at x=0, 37px below the bar top
ICON_ROW = 37


def is_haste(cell):
    """Haste icon: a mid-grey running figure that stands out from its see-through background, row by row: darker than the
    light part, often lighter than the part the timer has shaded, so either way counts. A weaker match still counts when
    the icon's lower left is plain light grey with a grey foot and no black (Melody's notes).
    On 1600 saved frames this finds ~200 Haste icons, shaded or over a dark scene, that the lower-left check alone missed
    (too slow = walks too far), and none of the "E" keys and white hives it took for Haste (2026-12-23)."""
    fig, rows, shape = _haste_shape()
    r = cell[2:26, 4:34].astype(float)
    if (r.max(2) - r.min(2))[fig].mean() >= 16:  # the figure is plain grey over any background
        return False
    v = r.mean(2)
    body = v[fig & (np.arange(24) < 20)[:, None]]  # above the stack number
    d = v - v.mean(1, keepdims=True)
    match = (np.abs((d * shape).sum(1)) / np.maximum(np.sqrt((d * d).sum(1)), 12))[rows].mean()
    if match >= 0.5 and 111 < body.mean() < 167 and body.std() < 33:
        return True
    reg = cell[14:38, 1:15]
    mn, mx = reg.min(2), reg.max(2)
    light = ((mn >= 220) & (mx - mn < 14)).sum()
    mid = ((mn >= 90) & (mx <= 205) & (mx - mn < 16)).sum()
    # not the right edge: a two-digit stack count's "x" reaches in there (Haste x10 was missed, 2026-12-09)
    dark = (mx[:, :9] < 70).sum()
    return bool(match >= 0.38 and light >= 180 and mid >= 60 and dark <= 12)


@functools.lru_cache(None)
def _haste_shape():
    """(the running figure in cell[2:26, 4:34], the rows used, each row's figure as a unit vector)"""
    fig = np.asarray(Image.open(BUILTIN / "haste.png")) > 0
    d = fig - fig.mean(1, keepdims=True)
    return fig, (fig.sum(1) >= 3) & (np.arange(24) < 20), d / (np.sqrt((d * d).sum(1, keepdims=True)) + 1e-6)


def digit_mask(cell):
    """Dark outline of the right-most stack-count digit in an icon's bottom-right corner."""
    return cell[22:38, 24:38].max(2) < 100  # dark in every channel (bright green isn't "dark")


@functools.lru_cache(None)
def _digit(d):
    p = BUILTIN / f"digit_{d}.png"
    return np.asarray(Image.open(p)) > 0 if p.exists() else None


def read_stack_digit(cell):
    """Last digit of an icon's stack count ('x6' -> 6, 'x10' -> 0), or None if there's no number."""
    m = digit_mask(cell)
    if m.sum() < 12:
        return None
    best, score = None, 0.0
    for d in range(10):
        t = _digit(d)
        if t is None:
            continue
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                s = np.roll(np.roll(m, dy, 0), dx, 1)
                iou = (s & t).sum() / max(1, (s | t).sum())
                if iou > score:
                    best, score = d, iou
    return best if score >= 0.45 else None


BEARS = ["bearbrown", "bearblack", "bearpanda", "bearpolar", "beargummy", "bearscience", "bearmother"]


def bear_morph(row):
    """Name of the Bear Morph active, or None. Natro's 1-pixel colour strips across each bear's buff icon
    still match the 2026 icons (checked on Brown and Black). They sit on the icons' bottom rows."""
    low = row[-6:]  # bottom rows of the 38px icon row
    for name in BEARS:
        if find(low, name, 8) is not None:
            return name[4:].capitalize()
    return None


# Speed buffs recognised from the Bee Swarm wiki's icons (templates/buffs/*.png), with their effect.
SPEED_BUFFS = {"haste_plus": ("x", 2.0), "super_smoothie": ("x", 1.25), "oil": ("x", 1.2),
               "mechsquito_toxin": ("x", 0.9)}
# (not the Gummy Bear Morph: its plain icon matched the scenery right after the last buff in 12 of 1,027 looks, +24 speed, so
# walks ended halfway (2026-12-31). bear_morph finds it by Natro's strip, like the other bears.)
_ICON_N = 20
_icon_feats = None


def _icon_feat(img):
    """Shape (zero-mean grey of the top-left 3/4, where stack digits and timer shading matter less) and
    overall colour mix of an icon, at 20x20."""
    a = np.asarray(img.convert("RGB").resize((_ICON_N, _ICON_N), Image.BILINEAR)).astype(float)
    g = a.mean(-1)[:15, :15]
    g = (g - g.mean()) / (g.std() + 1e-6)
    c = a.reshape(-1, 3).sum(0)
    return g, c / max(1.0, c.sum())


@functools.lru_cache(64)
def _cell_feat(pixels, shape):  # (each icon in the row is compared with every buff that's looked for)
    return _icon_feat(Image.fromarray(np.frombuffer(pixels, np.uint8).reshape(shape)))


def icon_score(cell, name):
    """0..1-ish similarity between an in-game buff icon cell and a wiki buff icon."""
    global _icon_feats
    if _icon_feats is None:
        _icon_feats = {}
        for p in (BUILTIN / "buffs").glob("*.png"):
            im = Image.open(p).convert("RGBA")
            _icon_feats[p.stem] = _icon_feat(Image.alpha_composite(Image.new("RGBA", im.size, (0, 0, 0, 255)), im))
    if name not in _icon_feats or cell.std() < 12:
        return 0.0
    g, c = _cell_feat(cell.astype("uint8").tobytes(), cell.shape)
    ig, ic = _icon_feats[name]
    return float((g * ig).mean()) * 0.6 + (1 - float(np.abs(c - ic).sum()) * 3) * 0.4


def is_icon(cell):
    """Real buff icons are full of sharp edges; the empty sky/background after the last icon is smooth."""
    g = cell.mean(-1)
    return float(np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean()) >= 6.0


def has_buff(row, name, threshold=0.75):
    """True if the buff with wiki icon templates/buffs/<name>.png is in the buff row (e.g. "baby_love")."""
    for i in range(row.shape[1] // ICON):
        cell = row[:, i * ICON:(i + 1) * ICON]
        if not is_icon(cell):
            return False
        if icon_score(cell, name) >= threshold:
            return True
    return False


def speed_buffs(row, threshold=0.75):
    """Names of the wiki-recognised speed buffs showing in the buff row (icons run left to right from x=0;
    the first empty cell ends the row)."""
    found = set()
    for i in range(row.shape[1] // ICON):
        cell = row[:, i * ICON:(i + 1) * ICON]
        if not is_icon(cell):
            break
        for name in SPEED_BUFFS:
            if name not in found and icon_score(cell, name) >= threshold:
                found.add(name)
    return found


def sprinkler_slot(img):
    """The hotbar slot (1-7) your sprinkler is in, 0 if it isn't in the hotbar. img = the whole window. Every sprinkler
    has the same icon there (seen on a Silver and a Supreme one). Looked for at several sizes, the usual one first, and
    only where a slot's middle can be (anywhere else, background passed for a tiny one now and then). On real frames
    it scores 26-28 (2026-12-15)."""
    h, w = img.shape[:2]
    k = max(1.0, h / 1009)
    half, deep = min(w // 2, int(330 * k)), min(h, int(140 * k))
    a = np.asarray(img)[h - deep:, w // 2 - half:w // 2 + half, :3].astype(np.int16)[::2, ::2]
    icon = Image.open(ROOT / "data" / "icons" / "Sprinkler Builder.png").convert("RGBA")
    best = (999.0, 0, 38)
    for px in [38] + [p for p in range(26, 68, 2) if p != 38]:
        t = np.asarray(icon.resize((px, px), Image.LANCZOS)).astype(np.int16)[::2, ::2]
        ys, xs = np.nonzero(t[..., 3] > 230)  # only the drawing: the slot behind it is see-through
        step = 3 if px >= 36 else 1
        ys, xs = ys[::step], xs[::step]
        H, W = a.shape[0] - t.shape[0] + 1, a.shape[1] - t.shape[1] + 1
        if H < 1 or W < 1:
            break
        off = sum(np.minimum(np.abs(a[y:y + H, x:x + W] - t[y, x, :3]).max(2), 120).astype(np.int32)
                  for y, x in zip(ys, xs)) / len(ys)
        pitch = 75 * px / 38  # slots are 75 px apart at the usual size, slot 4 in the middle, 69 px from the bottom
        at = (np.arange(W) * 2 + px / 2 - half + 2) / pitch
        up = (deep - np.arange(H) * 2 - px / 2) / pitch
        off[:, (np.abs(at - at.round()) > 0.12) | (np.abs(at) > 3.2)] = 999
        off[(up < 0.7) | (up > 1.2)] = 999
        i = int(off.argmin())
        best = min(best, (float(off.flat[i]), (i % W) * 2 + px / 2 - half, px))
        if best[0] < 31:
            break
    score, x, px = best
    if score > 35:
        return 0
    return 4 + round((x + 2) / (75 * px / 38))


_boost_icons = None


def guild_pad(img):
    """The screen row of the near edge of the ring on the "15" pad at the Badge Bearer's Guild's door, None when it isn't
    in view. The door's frame has the same colour but darker, so only the brightest of that colour counts (night too)."""
    h, w = img.shape[:2]
    y0, x0 = int(h * 0.35), int(w * 0.47)
    a = img[y0:int(h * 0.85), x0:].astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = (g > 80) & (r < 0.58 * g) & (b > 0.62 * g) & (b < 0.85 * g)
    if m.sum() < 1000 * (h / 1009) ** 2:
        return None
    ys, xs = np.nonzero(m & (g > 0.85 * np.percentile(g[m], 99)))
    if len(ys) < 250 * (h / 1009) ** 2:
        return None
    return float(np.percentile(ys, 98) + y0)


def green_door(img):
    """Dapper Bear's shop door from the plateau in front of it: (pixels right of the middle, row of its bottom edge), both
    as on a 1009 high window. None when it isn't in view. Good by day and by night (2026-12-25)."""
    h, w = img.shape[:2]
    k, y0 = h / 1009, int(h * 0.06)
    a = img[y0:int(h * 0.61)].astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = (g > 70) & (r < 0.62 * g) & (b < 0.72 * g)
    xs = np.nonzero(m.sum(0) > 60 * k)[0]
    if not len(xs):
        return None
    q = max(np.split(xs, np.nonzero(np.diff(xs) > 14 * k)[0] + 1), key=lambda q: m[:, q].sum())  # bees fly past: small gaps
    if len(q) < 60 * k:
        return None
    ys = np.nonzero(m[:, q[0]:q[-1] + 1].sum(1) > 0.4 * len(q))[0]
    return ((q[0] + q[-1] - w) / 2 / k, (ys[-1] + y0) / k) if len(ys) else None


def boosted_fields(row):
    """Fields with a field boost right now (a Field Booster, or Glitter), from the buff row: the field's picture on
    gold. The gold drains from the top as the 15 minutes run out, so it's checked along the icon's bottom edge (wind
    boosts are grey there, the Wealth Clock's and the cookie's gold is more orange, washed-out icons are paler). Natro's pictures; the score is
    the 65th percentile of the colour differences, so the "x3" written over Blue Flower doesn't matter. Checked on
    1,824 frames with 14 boosts (2026-12-15): found in 85% of the looks at a boost, wrong in 2, so look more than
    once (tasks.boosted_now)."""
    global _boost_icons
    if _boost_icons is None:
        _boost_icons = {}
        for p in (BUILTIN / "boost").glob("*.png"):
            a = np.asarray(Image.open(p).convert("RGBA")).astype(np.int16)
            _boost_icons[p.stem] = (a[..., :3].transpose(2, 0, 1), a[..., 3] > 0)
    out = []
    row = np.asarray(row)[..., :3].astype(np.int16)
    for i in range(row.shape[1] // ICON):
        cell = row[:ICON, i * ICON:(i + 1) * ICON]
        r, g, b = np.median(cell[-3:-1, :4].reshape(-1, 3), axis=0)
        if not (175 <= r <= 232 and 155 <= g <= 215 and b >= 45 and r - g < 34 and r - b > 105):
            continue
        scores = []
        for name, (pic, ink) in _boost_icons.items():
            spots = np.lib.stride_tricks.sliding_window_view(cell, ink.shape, axis=(0, 1))  # every place it fits
            diff = np.abs(spots - pic).max(2)[..., ink]
            scores.append((float(np.percentile(diff, 65, axis=-1).min()), name))
        (best, name), (second, _) = sorted(scores)[:2]
        if best <= 27 and second - best >= 6 and name not in out:
            out.append(name)
    return out


def _grey_figure(cell):
    """Where an icon's upper part is plain mid-grey. The see-through Haste icon takes the colour of whatever is
    behind it (balloons, sky), but its running figure stays plain grey."""
    r = cell[2:26, 4:34].astype(int)
    v = r.mean(2)
    return (r.max(2) - r.min(2) < 18) & (v >= 95) & (v <= 200)


def _stacks(cell):
    d = read_stack_digit(cell)
    return 1 if d is None else 10 if d == 0 else d


HASTE_MEMORY = 20.0  # seconds a clear sighting is trusted for (a Haste stack lasts 20 s)


def haste_stacks(row, seen=None, now=None):
    """Haste stacks from the buff row image (height ICON). 0 if there's no Haste icon.
    seen: a dict kept between calls. With balloons or the buff timer's shading behind the see-through icon it
    isn't light grey any more and is_haste() missed Haste x10 (read 0 = half speed: walks went far too far and
    missed the hive, 2026-12-11). So the last clear sighting's grey figure, place and count are kept for HASTE_MEMORY
    seconds; when is_haste() finds nothing, the figure is looked for around that place, pixel by pixel: the icons slide
    when a buff before it comes or goes. Over 3 recorded walks home it overlapped 0.28+ while Haste was on and at most
    0.15 once it was gone (2026-12-24)."""
    n = row.shape[1] // ICON
    # the row ends at the first empty cell: smooth grey wall after it passed for a Haste icon (2026-12-24)
    n = next((i for i in range(n) if not is_icon(row[:, i * ICON:(i + 1) * ICON])), n)
    now = time.time() if now is None else now
    # Coconut Haste Surge (Coconut Clogs / Gummy Boots) shows the very same icon with no number, next to the real
    # Haste: every Haste icon is read and the highest count wins (the first one alone read x1 next to Haste x10).
    found = [(_stacks(row[:, i * ICON:(i + 1) * ICON]), i) for i in range(n) if is_haste(row[:, i * ICON:(i + 1) * ICON])]
    if seen is not None:
        seen["icons"] = len(found)
    if found:
        stacks, i = max(found)
        if seen is not None:
            seen.update(fig=_grey_figure(row[:, i * ICON:(i + 1) * ICON]), at=i, t=now, last=now, n=stacks)
        return stacks
    if seen and now - seen.get("t", 0) <= HASTE_MEMORY:
        best, score, figure = None, 0.0, _haste_shape()[0]
        # (one cell past the row's end too: an icon just like the wall behind it looks empty)
        for x in range(max(0, (seen["at"] - 1) * ICON - 6), min(n * ICON, row.shape[1] - ICON, (seen["at"] + 1) * ICON + 6) + 1):
            cell = row[:, x:x + ICON]
            r = cell[2:26, 4:34].astype(int)
            if (r.max(2) - r.min(2))[figure].mean() >= 26:
                continue
            m = _grey_figure(cell)
            sc = (m & seen["fig"]).sum() / max(1, (m | seen["fig"]).sum())
            if sc > score:
                best, score = cell, sc
        # (a bear icon seconds later looks a bit like it: a weak match only counts soon after a clear sighting, and
        # not once it was gone for a second)
        just, number = now - seen["t"] < 3 and now - seen.get("last", seen["t"]) < 1, best is not None and read_stack_digit(best) is not None
        if score >= (0.22 if just else 0.35) and (just or number):
            seen["last"] = now
            return _stacks(best) if number else seen["n"]
    return 0


def bar_top(column):
    """y of the bar's top edge in one vertical strip: the first 5 light pixels in a row. Right on most
    screens, but a light sky or wall directly above the see-through bar blends into it, so callers take a
    vote over several different views (see Game.offset)."""
    ok = is_cream(column)
    for y in range(len(ok) - 5):
        if ok[y:y + 5].all():
            # The bar's light top edge is ~14 px thick with its dark inside right below. Something bright
            # above the see-through bar (a white balloon) makes the light run start higher, even at 0: then
            # the bag read empty and the macro skipped making honey after a reset (2026-12-10). So count back
            # from where the light meets the dark inside when the run is much longer than the edge.
            end = y
            while end < len(ok) and ok[end]:
                end += 1
            dark = column[end:end + 5, :3].astype(int).max(-1) < 170 if end + 5 <= len(ok) else None
            if dark is not None and dark.all() and end - y > 20:
                return end - 14
            return y
    return None


HP_GREEN, HP_RED = (31, 231, 68), (107, 19, 26)  # mob health bar: health left / damage taken (Natro)


def health_bars(img, tol=3):  # near-exact like Natro: looser tolerances matched green/red scenery
    """Number of mob health bars on screen (Natro's nm_HealthDetection colours). A bar is a run of
    health-green or damage-red pixels at least 4 rows tall and 6 wide; nearby hits count as one bar."""
    img = img.astype(np.int16)
    hit = np.zeros(img.shape[:2], bool)
    for c in (HP_GREEN, HP_RED):
        hit |= (np.abs(img - np.array(c)).max(-1) <= tol)
    tall = hit[:-3] & hit[1:-2] & hit[2:-1] & hit[3:]  # 4 rows in a row
    wide = tall[:, :-5] & tall[:, 1:-4] & tall[:, 2:-3] & tall[:, 3:-2] & tall[:, 4:-1] & tall[:, 5:]
    ys, xs = np.nonzero(wide)
    return len({(y // 40, x // 80) for y, x in zip(ys, xs)})


def yellow_share(img):
    """Share of pixels that are hive-wall yellow/gold, e.g. (195,161,38), (141,117,26), (218,181,43).
    Judged by colour proportions (green ~0.7-0.95 of red, little blue), not brightness, so the dimmer
    walls at night still count. Green grass, sky and grey paths don't."""
    r, g, b = img[..., 0], img[..., 1], img[..., 2]
    return float(((r >= 45) & (g >= 0.68 * r) & (g <= 0.95 * r) & (b <= 0.45 * g)).mean())


def hive_share(img):
    """yellow_share that also works in a snow storm's fog (0.01 there, and the walk home took its own hive for the wrong place,
    2027-01-01). Fog pulls red, green and blue together by the same amount: their differences keep their proportions. Looser than
    yellow_share, so only for "am I right in front of the hives" (game.up_to_hives)."""
    r, g, b = (img[..., i].astype(np.int16) for i in range(3))
    d = r - b
    return float(((d >= 30) & (g - b >= 0.5 * d) & (g - b <= 0.93 * d)).mean())


if __name__ == "__main__":
    # Self-check: template search, pollen fill, prompt colour, hive yellow.
    img = np.zeros((40, 60, 3), np.int16)
    t = template("e_button")
    img[10:10 + t.h, 5:5 + t.w] = t.points[0][2]
    assert find(img, "e_button", 2) == (5, 10), find(img, "e_button", 2)
    assert yellow_share(np.full((4, 4, 3), (195, 161, 38), np.int16)) == 1.0      # hive wall
    assert yellow_share(np.full((4, 4, 3), (83, 229, 123), np.int16)) == 0.0      # grass
    fog = np.full((4, 4, 3), (195, 161, 38), np.int16) // 2 + 90  # half fogged in
    assert hive_share(fog) == 1.0 and yellow_share(fog) == 0.0
    assert hive_share(np.full((4, 4, 3), (83, 229, 123), np.int16)) == 0.0 and hive_share(np.full((4, 4, 3), 180, np.uint8)) == 0.0
    cream, green, grey = (232, 227, 209), (83, 229, 123), (109, 107, 99)
    row = np.array([cream] * 10 + [green] * 30 + [grey] * 70 + [cream] * 10, np.int16)
    assert pollen_percent(row) == 30, pollen_percent(row)
    assert pollen_percent(np.array([grey] * 50, np.int16)) is None
    pimg = np.full((60, 260, 3), (200, 160, 40), np.int16)
    pimg[10:40, 20:80] = (238, 238, 242)   # E key
    pimg[10:40, 80:240] = (85, 131, 195)   # blue banner
    assert prompt_colour(pimg) == "blue", prompt_colour(pimg)
    pimg[10:40, 80:240] = (199, 62, 25)
    assert prompt_colour(pimg) == "red"
    print("vision self-check ok")
