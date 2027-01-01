"""The wild (Rogue) Vicious Bee by sight: is it night, where is its thorn, where do its thorns come up next.

From the owner's recording of 2026-12-28 (research/frames_vicious) and the wiki (Rogue Vicious Bee): it hides under a small
thorn in Clover, Spider, Cactus, Rose, Mountain Top or Pepper, grey, or golden for a gifted one (1 in 30-40; faster, 50
instead of 40 damage, 6-15 Stingers instead of 1-4), and comes out when you touch it. A red circle shows where a thorn comes
up; the thorn is smaller than its circle. First 3 (gifted 4) follow you, then many come up at random places."""
import math
import re
import time

import numpy as np

from . import field, game, ocr
from .game import DIRS, FOV, HORIZON, PLAYER_SPOT, TILE_SLOPE
from .vision import HP_GREEN, HP_RED

SPIKE_H = 2.1  # tiles from its foot to its tip
# Where you really stand, in game.ground's tiles from PLAYER_SPOT (that one is the bottom of your character's picture, for
# tokens). Measured 2026-12-28 on the red circles that came up right under the owner standing still: they missed by 1.7
# tiles, more than a circle's radius (1.16), so half the steps aside went the wrong way or didn't happen.
FEET = 0.4, -1.6
# The game's light is the same every night: these exact colours of grass and snow only exist then, and the DAY ones only by
# day. (A lawn at night looks just like the shade on a step by Clover at noon: that one needs a dark picture as well.)
NIGHT = ((26, 74, 34), (18, 74, 30))
NIGHT_LAWN = ((30, 66, 6),)
NIGHT_SNOW = ((118, 126, 128), (86, 102, 108))  # Beesmas: in the open, in the shade
DAY = ((62, 154, 74), (74, 138, 44), (46, 94, 14))


def ground(sx, sy, w, h):
    """game.ground from where you really stand."""
    p = game.ground(sx, sy, w, h)
    return p and (p[0] - FEET[0], p[1] - FEET[1])


def night(img):
    """True: night. False: day. None: can't tell from here (indoors, a menu, everything hidden)."""
    h, w = img.shape[:2]
    a = img[h // 8:int(h * 0.84):4, :int(w * 0.86):4, :3].astype(np.int16)
    near = lambda c, tol: [np.abs(a[..., i] - c[i]) <= tol for i in range(3)]  # (.max(-1) took 8 times as long)
    share = lambda cols, tol: sum(float((r & g & b).mean()) for r, g, b in (near(c, tol) for c in cols))
    grass, lawn, snow, day = share(NIGHT, 4), share(NIGHT_LAWN, 4), share(NIGHT_SNOW, 4), share(DAY, 7)
    dark = grass + lawn + snow
    if day >= 0.01 and day > dark:
        return False
    if dark <= 4 * day:
        return None
    top = np.percentile(a.max(-1), 90)  # nothing white is brighter than 127 at night, only lamps are
    if grass >= 0.03 or snow >= 0.05 or dark >= 0.01 and 85 <= top <= 150:
        return True
    return None


def _parts(mask, step=2):
    """Connected parts of a mask: [(xs, ys)] in pixels, in blocks of `step`."""
    h, w = mask.shape
    m = mask[:h // step * step, :w // step * step].reshape(h // step, step, w // step, step).mean((1, 3)) >= 0.5
    todo, out = set(zip(*(a.tolist() for a in np.nonzero(m)))), []
    while todo:
        stack, part = [todo.pop()], []
        while stack:
            y, x = p = stack.pop()
            part.append(p)
            for q in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1), (y + 1, x + 1), (y + 1, x - 1), (y - 1, x + 1), (y - 1, x - 1)):
                if q in todo:
                    todo.remove(q)
                    stack.append(q)
        a = np.array(part, float)
        out.append(((a[:, 1] + 0.5) * step, (a[:, 0] + 0.5) * step))
    return out


def _runs(m, axis):
    """For every pixel of a mask: how long the unbroken line of it along the axis is (0 outside)."""
    m = m if axis else np.ascontiguousarray(m.T)
    i = np.arange(m.shape[1], dtype=np.int16)
    before = np.maximum.accumulate(np.where(m, np.int16(-1), i), 1)
    after = np.minimum.accumulate(np.where(m, np.int16(m.shape[1]), i)[:, ::-1], 1)[:, ::-1]
    n = np.where(m, after - before - 1, 0)
    return n if axis else n.T


def _spikes(img):
    """Where the colours of the thorn are: {"grey" or "gold" (at night), "day" (light blue, its foot no lighter; seen in
    Spider, 2026-12-28), "daygold" (only worked out from the other three)}: mask. (Grey up to 1.2 green: the yellow lights
    that fly about at night tint it; missed in Cactus, 2026-12-28.)"""
    r, g, b = (img[..., i].astype(np.float32) for i in range(3))
    rb, gb, gr, br = r / (b + 1), g / (b + 1), g / (r + 1), b / (r + 1)
    out = {"grey": (b >= 95) & (b <= 215) & (rb <= 0.945) & (rb >= 0.73) & (g - r >= 2) & (gb >= 0.87) & (gb <= 1.2),
           "day": (b >= 165) & (rb <= 0.9) & (rb >= 0.66) & (gb >= 0.86) & (gb <= 1.07)}
    gold = (np.abs(gr - 1) <= 0.05) & (br >= 0.34) & (br <= 0.56)
    return {**out, "gold": gold & (r >= 85) & (r <= 190), "daygold": gold & (r >= 200)}


def _shape(xs, ys, step=1):
    """Of one part: (length, width low, width high, foot x, foot y, tip x, tip y, share of its box it fills)."""
    c = np.array([xs.mean(), ys.mean()])
    d = np.stack([xs, ys], 1) - c
    ax = np.linalg.eigh(d.T @ d)[1][:, 1]
    ax = ax if ax[1] > 0 else -ax  # down
    along, across = d @ ax, d @ np.array([-ax[1], ax[0]])
    lo, n = along.min(), np.ptp(along) + step

    def wide(a, z):
        q = across[(along >= lo + a * n) & (along <= lo + z * n)]
        return float(np.ptp(q)) + step if len(q) else 0.0
    return n, wide(0.7, 0.97), wide(0.03, 0.3), *(c + ax * along.max()), *(c + ax * lo), len(xs) * step * step / (n * (np.ptp(across) + step))


CONE = 0.2


def _cone(xs, ys):
    """How far one part is from an even cone: its width along its length against the best straight line, as a share of the
    width at the foot (a thorn: 0.05-0.15), 9 when it doesn't get thinner evenly or has gaps."""
    c = np.array([xs.mean(), ys.mean()])
    d = np.stack([xs, ys], 1) - c
    ax = np.linalg.eigh(d.T @ d)[1][:, 1]
    ax = ax if ax[1] > 0 else -ax  # down
    along, across = d @ ax, d @ np.array([-ax[1], ax[0]])
    n = min(10, int(np.ptp(along) / 3))
    i = np.minimum((along - along.min()) / (np.ptp(along) + 1e-6) * n, n - 1).astype(int)
    count = np.bincount(i, minlength=n).astype(float)
    if n < 5 or not count.all():
        return 9.0
    mid = np.bincount(i, across, n) / count
    wide = count / (np.ptp(along) / n)  # (pixels in a slice / its height)
    t = np.arange(n) + 0.5
    k, b = np.polyfit(t, wide, 1)
    foot, tip = k * n + b, b
    if foot < 3 or not -0.15 <= tip / foot <= 0.75:
        return 9.0
    bend = mid - np.polyval(np.polyfit(t, mid, 1), t)
    return float(max(np.abs(wide - k * t - b)[:-1].mean(), 2 * np.abs(bend).mean()) / foot)


# Real thorns: 0.54-0.69; light rays, bees, pads and edges in the macro's pictures of three nights: 0-0.29 (2026-12-29).
# (That the foot is lighter than the tip isn't true for a leaning one.)
GRASS = 0.42


def _grass(img, x, y, n):
    """How much of the ground around something of length n with its foot at (x, y) is the green between the flowers."""
    x, y, n = int(x), int(y), int(n)
    a = img[max(0, y - n - 8):y + 9, max(0, x - n):x + n + 1, :3].astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    return float(((g >= 40) & (g > 1.4 * r) & (g > 1.35 * b)).mean()) if a.size else 0.0


def thorn_px(y, h, tall=SPIKE_H, high=12.6):
    """How many pixels tall something upright with its foot at row y looks, in game.ground's camera (`high` tiles up)."""
    f = 0.5 / math.tan(math.radians(FOV / 2))
    pitch = math.atan((0.5 - HORIZON) / f)
    away = high / math.tan(min(1.5, pitch + math.atan((y / h - 0.5) / f)))
    return y - h * (0.5 + f * math.tan(math.atan2(high - tall, away) - pitch))


def stingers(img, px=None):
    """The dormant thorn: [(foot x, foot y, gifted, length)] in pixels, the likeliest first. A thin upright spike, twice as
    wide at the foot as at the tip, on the field's grass. px(foot y): how long it has to look there (a known camera: from
    above, one near the bottom of the screen looks stubby)."""
    h, w = img.shape[:2]
    top, img = h // 8, img[h // 8:int(h * 0.84), :int(w * 0.87), :3]  # (without the game's own buttons and messages)
    out = []
    for kind, m in _spikes(img).items():
        if np.count_nonzero(m) < 50:
            continue
        across, up, whole = _runs(m, 1), _runs(m, 0), m
        m = m & (np.minimum(across, up) <= 26) & (np.maximum(across, up) >= 4)  # thin
        for xs, ys in _parts(m, 1):
            if not 50 <= len(xs) <= 3000:
                continue
            n, low, high, fx, fy, tx, ty, full = _shape(xs, ys)
            # (it can lean: the one in Spider, 2026-12-28, by 64 degrees on the screen)
            if n < 22 or not (2.4 if px else 4) <= n / low <= 13 or high > low or abs(tx - fx) > 0.92 * n or full < 0.36:
                continue
            x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
            if np.count_nonzero(whole[max(0, y0 - 3):y1 + 4, max(0, x0 - 3):x1 + 4]) > 1.4 * len(xs):
                continue  # the edge of something bigger in that colour
            if _cone(xs, ys) > CONE:
                continue
            if px and not 0.4 <= n / px(fy + top) <= 1.35:
                continue
            if _grass(img, fx, fy, n) < GRASS:
                continue
            out.append((float(fx), float(fy) + top, "gold" in kind, float(n)))
    out.sort(key=lambda s: -s[3])  # (one in two of the colours counts once)
    return [s for i, s in enumerate(out) if all(math.dist(s[:2], u[:2]) > 12 for u in out[:i])]


def _solid(xs, ys):
    """Is a part of 8 px blocks (circles()) filled somewhere? Damage numbers are strokes, laser beams are lines."""
    m = np.zeros((int(np.ptp(ys)) // 8 + 1, int(np.ptp(xs)) // 8 + 1), bool)
    m[((ys - ys.min()) // 8).astype(int), ((xs - xs.min()) // 8).astype(int)] = True
    return min(m.shape) >= 3 and m.shape[1] >= 5 and np.lib.stride_tricks.sliding_window_view(m, (3, 5)).mean((2, 3)).max() >= 0.86


def circles(img):
    """The red circles thorns come up in, looking down (game.ground's camera): [array of (tiles right, tiles down) from your
    feet, one for each 8 px block of red]. Bees, tokens and you yourself hide parts of them, so it's the red itself that
    counts, not a fitted circle."""
    h, w = img.shape[:2]
    y0, y1, x0, x1 = h // 8, int(h * 0.84), int(w * 0.1), int(w * 0.87)
    r, g, b = (img[y0:y1:4, x0:x1:4, i].astype(np.int16) for i in range(3))  # (every 4th: this look has to be quick)
    # half see-through at first, then plain red; red petals are at most 127 bright at night, about 220 by day (2026-12-29:
    # Pepper's counted as 50 circles once the sun was up, and it fled from them out of the field)
    day = np.percentile(np.maximum(np.maximum(r, g), b), 90) > 160
    m = (r >= (225 if day else 140)) & (g <= 0.45 * r) & (b <= 0.45 * r)
    out, bits = [], []
    for xs, ys in _parts(m, 2):
        xs, ys = xs * 4, ys * 4
        p = np.array([ground(x + x0, y + y0, w, h) for x, y in zip(xs, ys)])
        # (not damage numbers, tokens; a whole one has about 175)
        if len(xs) >= 20 and np.ptp(xs) >= 32 and np.ptp(ys) >= 24 and _solid(xs, ys):
            out.append(p)
        elif len(xs) >= 6 and np.hypot(*p.T).max() < 1.6:
            bits.append(p)  # what your own head and arms leave of the one you're in the middle of
    if sum(map(len, bits)) >= 16:
        out.append(np.concatenate(bits))
    return out


OTHERS = re.compile(r"scorp|spid|were|wolf|rhino|beet|lady|mant|cric|mondo|chick")


def bee(img, last=None):
    """Where the Vicious Bee is, by the name over its health bar: (tiles right, tiles down), or None when it's off the screen.
    last: where it was a moment ago; damage numbers often hide its name, and a bar near there that isn't another's is its."""
    h, w = img.shape[:2]
    y0, n = h // 17, w // 48  # the top rows are the game's own; the bar is at least 120 px of 1920 wide
    a = img[y0::2, :int(w * 0.87):2, :3].astype(np.int16)
    hit = np.zeros(a.shape[:2], bool)
    for c in (HP_GREEN, HP_RED):
        hit |= np.abs(a - np.array(c, np.int16)).max(-1) <= 20
    s = np.pad(hit.cumsum(1, dtype=np.int16), ((0, 0), (1, 0)))
    ys, xs = np.nonzero(s[:, n:] - s[:, :-n] >= 0.85 * n)  # its top and bottom rows: the number is only in the middle ones
    maybe = None
    for _ in range(6):
        if not len(ys):
            break
        y = ys[0]
        x = xs[ys == y]
        x = x[x < x[0] + w // 14]
        x0, x1, sy = int(x[0]) * 2, (int(x[-1]) + n) * 2, int(y) * 2 + y0
        at = ground((x0 + x1) / 2, sy + 3 * TILE_SLOPE * (sy - HORIZON * h), w, h)  # (it hangs about 3 tiles up)
        for up, down in ((0.45, 0), (0.4, 0.25)):  # the name alone reads best, else with the health under it
            crop = img[max(0, sy - int((x1 - x0) * up)):sy + int((x1 - x0) * down) + 2, max(0, x0 - 30):x1 + 40]
            text = " ".join(t for t, _ in ocr.read(crop, scale=1.5)).lower()
            if not at or OTHERS.search(text):
                break
            if re.search(r"ious|bee", text):
                return at
            if last and not maybe and math.dist(at, last) < 8 and re.search(r"[hi]p|\d{3}", text):
                maybe = at
        rest = (ys > y + 25) | (xs * 2 < x0 - 10) | (xs * 2 > x1)
        ys, xs = ys[rest], xs[rest]
    return maybe


def on_screen(right, down, w, h):
    """The other way round from game.ground: tiles from your feet -> screen point (None: behind the camera)."""
    f, yh = h / 2 / math.tan(math.radians(FOV / 2)), HORIZON * h
    a = f / (TILE_SLOPE * math.cos(math.atan((h / 2 - yh) / f)))
    px, py = PLAYER_SPOT[0] * w, PLAYER_SPOT[1] * h
    k = a / (py - yh) - down - FEET[1]
    if k <= 0:
        return None
    sy = yh + a / k
    return w / 2 + TILE_SLOPE * (sy - yh) * (right + FEET[0] + (px - w / 2) / (TILE_SLOPE * (py - yh))), sy


TOUCH = 1.2  # tiles: red this near your feet means you're standing in it (you hide its middle yourself)
STAYS = 1.6  # s: a thorn is up about 1.2 s after its circle went (2026-12-29)
NEAR = 5.0  # tiles: further from the Vicious Bee than this and you go after it, so your bees keep hitting it
WAYS = {(1, 0): ["d"], (-1, 0): ["a"], (0, 1): ["s"], (0, -1): ["w"], (1, 1): ["d", "s"], (1, -1): ["d", "w"],
        (-1, 1): ["a", "s"], (-1, -1): ["a", "w"]}


def way_out(red, inside, home=(0.0, 0.0), old=()):
    """Where to go now: (keys, tiles), or None to stay. Out of the circle you're standing in; without one under you, back
    near `home` (tiles to the Vicious Bee) if that's far, and not through a circle. red: circles(); inside(x, y): may you
    stand there (the field); old: the spots of circles that went a moment ago (their thorns are still up)."""
    pts = np.concatenate([np.empty((0, 2)), *red, *([old] if len(old) else [])])
    far = lambda x, y: float(np.hypot(pts[:, 0] - x, pts[:, 1] - y).min()) if len(pts) else 99.0
    away = lambda x, y: math.hypot(x - home[0], y - home[1])
    hit = any(np.hypot(*p.T).min() <= TOUCH for p in red) or len(old) and np.hypot(*np.asarray(old).T).min() <= 0.6
    if not hit and away(0, 0) <= NEAR:
        return None
    best = None
    for (dx, dy), keys in WAYS.items():
        k = 0.5 / math.hypot(dx, dy)
        way = [far(dx * k * i, dy * k * i) for i in range(1, 13 if hit else 6)]  # every half tile of the way
        for i in (3, 4, 5, 6, 7, 8, 10, 12) if hit else (3, 5):  # (short: a new circle can come up any time)
            x, y, free = dx * k * i, dy * k * i, way[i - 1]
            if hit:  # inside the field, out of every circle, not through the next one; then the shortest way, a bit rather homeward
                cost = not inside(x, y), max(0.0, TOUCH + 0.2 - free), i / 2 + sum(d < TOUCH for d in way[:i]) + 0.2 * away(x, y)
            elif free < TOUCH + 0.2 or min(way[:i]) < TOUCH or away(x, y) > away(0, 0) - 0.5 or not inside(x, y):
                continue
            else:
                cost = away(x, y)
            if best is None or cost < best[0]:
                best = cost, keys, i / 2
    return best and best[1:]


class Walker:
    """You in a field during the hunt: at = tiles (right, down) from where the way there ended, box = the field from there
    (left, right, top, bottom). name: which field it is; then the map (chain.py) puts `at` right in the fight, as steps
    are only counted and a circle's way out may end at a wall."""

    def __init__(self, g, ctl, box, name=None):
        self.g, self.ctl, self.box, self.at, self.bad = g, ctl, box, [0.0, 0.0], []
        self.bee, self.seen, self.asked = None, 0.0, 0.0  # where the Vicious Bee was last, when, and the last look for it
        self.red = {}  # where red was, in half tiles: when last
        self.name, self.placed = name, 0.0
        if name:
            from . import chain
            (cx, cz, sx, sz), self.start = chain.FIELDS[name], chain.PLACES[f"field:{name}"][:2]
            c = [chain.seen_at((cx + i * sx / 2, cz + j * sz / 2), self.start, g.yaw) for i in (-1, 1) for j in (-1, 1)]
            self.field = min(p[0] for p in c), max(p[0] for p in c), min(p[1] for p in c), max(p[1] for p in c)

    def place(self, img):
        """Put the count right by the field's outline in a picture from above."""
        from . import chain
        x, z = game.world(*self.at, self.g.yaw)
        x, z = self.start[0] + x, self.start[1] + z
        p, fit = chain.where(img, self.name, (x, z), self.g.yaw)
        if not p:
            return
        new = chain.seen_at((x if p[0] is None else p[0], z if p[1] is None else p[1]), self.start, self.g.yaw)
        dx, dy = float(new[0] - self.at[0]), float(new[1] - self.at[1])
        if fit < 0.76 + 0.014 * max(0, math.hypot(dx, dy) - 3):  # (chain.look)
            return
        self.at = [self.at[0] + dx, self.at[1] + dy]
        self.bee = self.bee and (self.bee[0] + dx, self.bee[1] + dy)
        self.red = {(round(x + 2 * dx), round(y + 2 * dy)): t for (x, y), t in self.red.items()}

    def walk(self, n, keys, interruptible=False):
        n = self.g.walk(n, keys, interruptible=interruptible)
        k = n / math.sqrt(len(keys))
        for key in keys:
            self.at[0] += DIRS[key][0] * k
            self.at[1] += DIRS[key][1] * k
        return n

    def to(self, x, y):
        """Walk to tiles (right, down) from here: the diagonal part, then the rest."""
        a, b = "d" if x > 0 else "a", "s" if y > 0 else "w"
        both = min(abs(x), abs(y))
        if both > 0.3:
            self.walk(both * math.sqrt(2), [a, b])
        else:
            both = 0
        for n, key in ((abs(x) - both, a), (abs(y) - both, b)):
            if n > 0.3:
                self.walk(n, [key])

    def look(self):
        return self.g.shot(0, 0, self.g.w, self.g.h)

    def aside(self, follow=False):
        """Out of a red circle, before its thorn comes up; with `follow`, otherwise after the Vicious Bee when it's far off.
        True if there was a circle under you."""
        g, img, lab, now = self.g, self.look(), [], time.time()
        left, right, top, bottom = self.field if self.name else self.box
        red = [p for p in circles(img) if left - 3 <= self.at[0] + p[:, 0].mean() <= right + 3 and top - 3 <= self.at[1] + p[:, 1].mean() <= bottom + 3]
        self.red = {k: t for k, t in self.red.items() if now - t < STAYS}
        old = np.array(list(self.red), float).reshape(-1, 2) / 2 - self.at
        for p in red:
            self.red.update(dict.fromkeys(map(tuple, np.round((p + self.at) * 2).astype(int).tolist()), now))
        hit = any(np.hypot(*p.T).min() <= TOUCH for p in red)
        if not hit and not follow:
            return False
        if not hit and now - self.asked > 0.3:  # (it takes 60 ms: not with a circle under you)
            self.asked = now
            b = bee(img, self.bee and now - self.seen < 3 and (self.bee[0] - self.at[0], self.bee[1] - self.at[1]))
            if b:
                self.bee, self.seen = (self.at[0] + b[0], self.at[1] + b[1]), now
            elif self.bee and now - self.seen > 2 and math.dist(self.at, self.bee) < NEAR:
                self.bee = None  # not where it was, either
        if self.name and not hit and now - self.placed > 1.5:
            self.placed = now
            self.place(img)
        # from the field's middle you see the most of it; a bit below the bee, as the screen ends 6 tiles below you
        home = (self.bee[0], min(self.bee[1] + 2, bottom - 2)) if self.bee else ((left + right) / 2, (top + bottom) / 2)
        fm = g.field_model()

        def outside(x, y):
            """Tiles over the line a good step inside the field's edge."""
            x, y = self.at[0] + x, self.at[1] + y
            return math.hypot(max(left + 1.5 - x, x - right + 1.5, 0), max(top + 1.5 - y, y - bottom + 1.5, 0))

        def inside(x, y):
            if outside(x, y) > max(0.0, outside(0, 0) - 0.5):  # (out there already: any step back in)
                return False
            if not lab:
                lab.append(fm(img) if fm else None)
                if fm and (lab[0] == 1).mean() < 0.05:  # it doesn't know Pepper and Spider: nothing there was "inside"
                    lab[0] = None
            if lab[0] is None:
                return True
            p = on_screen(x, y, g.w, g.h)
            return p is not None and 0 <= p[0] < g.w and 0 <= p[1] < g.h and field.at(lab[0], *p, g.w, g.h) == 1
        out = way_out(red, inside, (home[0] - self.at[0], home[1] - self.at[1]) if follow else (0.0, 0.0), old)
        if out:
            self.walk(out[1], out[0])
            self.ctl.sleep(0.15)  # the camera comes after you
        return hit

    def thorns(self, looks=3):
        """Dormant thorns in sight that weren't tried yet: [(tiles right, tiles down, gifted)], the nearest first. In or
        by the field, and at the same spot in two looks: bees fly things like it about."""
        g, seen, out = self.g, [], []
        for i in range(looks):
            self.ctl.sleep(0.1 if i else 0)
            seen.append([(*ground(x, y, g.w, g.h), gifted) for x, y, gifted, _ in stingers(self.look(), lambda y: thorn_px(y, g.h))])
        for t in sum(seen, []):
            x, y = self.at[0] + t[0], self.at[1] + t[1]
            if (sum(any(math.dist(t[:2], u[:2]) < 0.4 for u in s) for s in seen) >= min(2, looks)
                    and self.box[0] - 4 <= x <= self.box[1] + 4 and self.box[2] - 4 <= y <= self.box[3] + 4
                    and all(math.hypot(x - a, y - b) > 2 for a, b in self.bad)):
                out.append(t)
        return sorted(out, key=lambda t: math.hypot(t[0], t[1]))

    def wake(self, there):
        """Onto the thorn in sight, until there() says it woke up. False: there was none, or it wasn't one."""
        seen, end = None, time.time() + 15
        while time.time() < end:
            self.ctl.sleep(0.25)  # the camera comes after you
            if there():
                return True
            near = self.thorns(1 if seen else 3)
            if near:
                right, down, gifted = near[0]
                if not seen:
                    self.ctl.log("Saw a Vicious Bee's thorn" + (": a gifted one!" if gifted else ""), "ok")
                seen = self.at[0] + right, self.at[1] + down
                if math.hypot(right, down) > 0.6:
                    self.to(right, down)
                    continue
            elif not seen:
                return False
            # on it (you hide it then), or it's gone because the bee came out: its message takes a moment
            for keys in (["d"], ["s"], ["a"], ["w"]):
                t = time.time() + 0.6
                while time.time() < t:
                    if there():
                        return True
                    self.aside()
                    self.ctl.sleep(0.05)
                self.walk(1, keys)
            self.bad.append(seen)
            seen = None
        return there()
