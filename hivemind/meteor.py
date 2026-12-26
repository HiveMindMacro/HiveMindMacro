"""Mythic Meteor Showers (owner, 2026-12-24): summon one on the roof of the Badge Bearer's Guild, then catch the meteors.

A shower lasts 3 minutes, on 3 random fields that change about every minute (wiki; seen 2026-12-24). A meteor's landing
spot shows as a purple circle ~4.5 s ahead; standing in it when it lands drops tokens in a line toward the next one.
Which fields it's on is seen from the air: the red cannon goes up, the camera looks all around, and every purple circle's
spot on the ground is worked out (where()), so it glides straight to a field that has some (owner: "detect and move to
it mid air").

Everything was measured on one recorded shower (research/frames/meteor_1224, scripts in research/meteor)."""
import math
import time

import numpy as np

from . import win

COOLDOWN = 79200   # the summoner's, 22 h
SHOWER = 180       # seconds a shower lasts
SUMMON = ("cannon\ndown e\nwait 0.1\nup e\ndown d s\nwait 0.925\nglide\nwait 0.4\nup s\nwait 5.4\nup d\ntap space\nwait 1.5\n"
          "w 20 d\nw 10 w\nw 7 a")  # onto the guild's roof, right to the wall (lines it up; owner), along it, left onto the pad
# The map, in studs: each field's middle (x, height, z) and its size (x, z). The camera looks at the hives (+z) after a
# reset, with +x on its left. Checked by drawing them over pictures taken in the air: within ~10 studs.
FIELDS = {"Sunflower": (-208, 4, 185, 80, 130), "Dandelion": (-30, 4, 225, 157, 71), "Mushroom": (-94, 4, 116, 130, 90),
          "Blue Flower": (113, 4, 101, 170, 70), "Clover": (174, 34, 189, 110, 130), "Strawberry": (-169, 20, -3, 90, 105),
          "Spider": (-57, 20, -5, 110, 100), "Bamboo": (93, 20, -25, 160, 75), "Pineapple": (262, 68, -201, 130, 90),
          "Stump": (420, 117, -178, 90, 90), "Cactus": (-194, 68, -107, 130, 70), "Pumpkin": (-194, 68, -182, 130, 70),
          "Pine Tree": (-318, 68, -150, 90, 125), "Rose": (-322, 20, 124, 75, 125), "Mountain Top": (76, 176, -181, 90, 110)}
# Where to land when it isn't the middle: Pumpkin's ended against the mountain, Pineapple's at the edge (2026-12-24)
LAND = {"Pumpkin": (-200, -158), "Pineapple": (270, -225), "Stump": (420, -190)}
# Past the mountain: straight to this x first, then in (cutting the corner ended against its cliff, 2026-12-24)
AROUND = {"Cactus": -190, "Pumpkin": -195, "Pine Tree": -150}
# The flight, from where the 12 cannon routes land (research/meteor/glide_fit.py): fired from CANNON it goes FLY studs/s
# until the glider opens, and then GLIDE studs/s wherever you steer it.
CANNON, FLY, GLIDE = (-240, 345), (162, -270), 66
UP = ((0.42, 0.67, 0.83, 1.0, 1.15), (123, 180, 210, 234, 240))  # studs up at these seconds after firing
LATE = {"Pineapple": 1.95, "Stump": 1.95}  # past the mountain first: the glider opens over its top (their cannon routes too)
PITCH, BACK = 0.52, 28        # the camera: tilted down this much (radians), this far behind you
# when it looks (seconds after firing, at the earliest) and at which camera turn (45 degrees each, from the hives): once
# early, before Mushroom is right under you, then all around
LOOKS = ((0.42, 4), (0.6, 4), (0, 6), (0, 0), (0, 2))


# ---- the purple circles
def _parts(mask, step, share):
    """Connected parts of a mask, in blocks of `step` pixels: [(blocks, x0, x1, y0, y1)] in pixels."""
    h, w = mask.shape
    m = mask[:h // step * step, :w // step * step].reshape(h // step, step, w // step, step).mean((1, 3)) > share
    todo, out = set(zip(*(a.tolist() for a in np.nonzero(m)))), []
    while todo:
        stack, part = [todo.pop()], []
        while stack:
            y, x = p = stack.pop()
            part.append(p)
            for q in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if q in todo:
                    todo.remove(q)
                    stack.append(q)
        ys, xs = zip(*part)
        out.append((len(part), min(xs) * step, (max(xs) + 1) * step, min(ys) * step, (max(ys) + 1) * step))
    return out


def _rgb(img):
    return (img[..., i].astype(np.int16) for i in range(3))


def _no_hud(mask):
    """Without the top bar and buffs, the hotbar and the bottom edge: they have purple in them too."""
    h, w = mask.shape
    mask[:int(0.13 * h)] = False
    mask[int(0.85 * h):, int(0.36 * w):int(0.71 * w)] = False
    mask[int(0.95 * h):] = False
    return mask


def circles_in_view(img):
    """From the air: [(x, y)] of purple circles, through the shower's fog (it turns everything purple, but never this
    blue with this little green)."""
    # Every second pixel: it's flying on meanwhile, and deciding 0.7 s after the last look was past Mountain Top's wall,
    # so the glide back ended against it (2026-12-25).
    img = img[::2, ::2]
    h, w = img.shape[:2]
    r, g, b = _rgb(img)
    sky = np.median(img[h // 7:h // 5, w // 3:w * 2 // 3], (0, 1))
    if sky[0] >= sky[1]:
        fill, m = 0, _no_hud((b >= 240) & (b - g >= 125) & (r - g >= 18) & (r > 110) & (r < 185))
    else:  # a Honeystorm took the shower's fog away: over Beesmas snow they are a pale lilac, ~(190, 200, 255), like
        # its blue sparkles, but those fill 0.38 of their box at most (every one was missed on 2026-12-25)
        fill, m = 0.42, _no_hud((b >= 250) & (b - g >= 30) & (r - g >= -14) & (r - g <= 40) & (r >= 150))
    if m.mean() > 0.02:
        return []  # a meteor's flash fills the screen
    return [(x0 + x1, y0 + y1) for n, x0, x1, y0, y1 in _parts(m, 2, 0.6)
            if n >= 30 and n * 4 / ((x1 - x0) * (y1 - y0)) >= fill]


def circles_here(img):
    """In a field, looking down (game.ground's camera): [(tiles right, tiles down, radius in tiles)], nearest first."""
    from .game import ground
    h, w = img.shape[:2]
    r, g, b = _rgb(img)
    m = _no_hud((b > 225) & (r > 95) & (r < 185) & (g < 125) & (r - g > 25) & (b - r > 70)
                | (b >= 247) & (r >= 140) & (r <= 225) & (r - g >= 25) & (b - g >= 80) & (b - r >= 32))  # over white tiles
    out = []
    for n, x0, x1, y0, y1 in _parts(m, 8, 0.5):
        if n < 25 or n * 64 / ((x1 - x0) * (y1 - y0)) < 0.45:  # a circle fills 0.78 of its box, less with bees in front
            continue
        cy = (y0 + y1) / 2
        (left, dy), (right, _) = ground(x0, cy, w, h), ground(x1, cy, w, h)
        x, rad = (left + right) / 2, (right - left) / 2
        if 1.5 <= rad <= 9 and abs(x) <= 18 and -20 <= dy <= 10:
            out.append((x, dy, rad))
    return sorted(out, key=lambda c: math.hypot(c[0], c[1]))


def tokens_here(img, reach=9):
    """Where the most token colours (honey gold, bright green) lie within `reach` tiles: (right, down), or None.
    ponytail: colours in 2-tile squares, no model; a trained one if it runs after the wrong things."""
    from .game import ground
    h, w = img.shape[:2]
    r, g, b = _rgb(img)
    m = _no_hud(((r > 185) & (g > 125) & (g < 215) & (b < 110) & (r - g > 25) & (r - g < 90)) | ((g > 215) & (r < 110) & (b < 120)))
    m = m[:h // 4 * 4, :w // 4 * 4].reshape(h // 4, 4, w // 4, 4).mean((1, 3)) > 0.3
    sums = {}
    for y, x in np.argwhere(m).tolist():
        p = ground(x * 4 + 2, y * 4 + 2, w, h)
        if p and 1.5 < math.hypot(*p) <= reach:
            k = round(p[0] / 2), round(p[1] / 2)
            sums[k] = sums.get(k, 0) + 1
    best = max(sums, key=lambda k: sums[k] / (3 + 2 * math.hypot(*k)), default=None)
    return (best[0] * 2, best[1] * 2) if best and sums[best] >= 5 else None


# ---- where a point on the screen is on the map
def where(sx, sy, w, h, at, turns):
    """The field at a screen point, seen from `at` (x, height, z) with the camera `turns` x 45 degrees from the hives.
    None when it's no field."""
    a = -math.pi / 4 * turns
    f = h / 2 / math.tan(math.radians(35))
    look = np.array([math.sin(a) * math.cos(PITCH), -math.sin(PITCH), math.cos(a) * math.cos(PITCH)])
    right = np.array([-math.cos(a), 0, math.sin(a)])
    up = np.cross(right, look)
    ray = look + right * ((sx - w / 2) / f) - up * ((sy - h / 2) / f)
    eye = np.asarray(at, float) - BACK * look
    if ray[1] >= -0.02:
        return None
    hits = []
    for name, (x, y, z, a, b) in FIELDS.items():
        s = (y - eye[1]) / ray[1]
        p = eye + s * ray
        off = max(abs(p[0] - x) - a / 2, abs(p[2] - z) - b / 2)  # studs outside its edge
        if s > 0 and off < 25:
            hits.append((max(off, 0), s, name))
    return min(hits)[2] if hits else None


def spot(t):
    """Where the cannon has you t seconds after firing: (x, height, z)."""
    return CANNON[0] + FLY[0] * t, float(np.interp(t, *UP)), CANNON[1] + FLY[1] * t


def glide_plan(field, t, turns):
    """How to steer to a field from the flight at `t`: [(keys, seconds)], each stretch in the two of the eight directions
    nearest to it, for a camera `turns` x 45 degrees from the hives."""
    x, _, z = spot(t)
    keys = (("w",), ("w", "d"), ("d",), ("s", "d"), ("s",), ("s", "a"), ("a",), ("w", "a"))
    plan = []
    for x2, z2 in ([(AROUND[field], z)] if field in AROUND else []) + [LAND.get(field) or FIELDS[field][0:3:2]]:
        a = -math.atan2(x2 - x, z2 - z) / (math.pi / 4)  # in turns: 0 = toward the hives, 2 = -x
        lo, far = math.floor(a), math.hypot(x2 - x, z2 - z) / GLIDE
        part = (a - lo) * math.pi / 4
        second = math.sin(part) / math.sin(math.pi / 4)
        first = math.cos(part) - second * math.cos(math.pi / 4)
        legs = [(keys[(lo - turns) % 8], first * far), (keys[(lo + 1 - turns) % 8], second * far)]
        plan += sorted((leg for leg in legs if leg[1] > 0.05), key=lambda leg: -leg[1])
        x, z = x2, z2
    return plan


# ---- playing it
def fly(g, ctl, choose, keep=None):
    """Fire the red cannon, look all around from the air and glide to the field choose(seen) says ({field: circles}).
    None from choose: on to Mountain Top. Returns the field it's in now. keep: a list that gets the pictures (tests)."""
    g.from_hive("cannon")
    ctl.status("Meteor shower: looking for it from the air")
    g.leave_shop()
    g.close_menus()
    g.shift_lock(False)
    g.run_path("cannon")
    turns = LOOKS[0][1]
    g.tap(".", turns)
    ctl.sleep(0.2)
    g.moved, seen, shots = True, {}, []
    t0 = time.perf_counter()
    until = lambda t: ctl.sleep(max(0.0, t0 + t - time.perf_counter()))
    try:
        win.key_down("e")
        until(0.1)
        win.key_up("e")
        for at, look in LOOKS:
            until(at)
            while turns != look:
                win.tap(".", 0.02)
                turns = (turns + 1) % 8
            ctl.sleep(0.07)  # the turned view is on the screen
            shots.append((time.perf_counter() - t0, look, g.shot(0, 0, g.w, g.h)))
        for t, look, img in shots:
            for sx, sy in circles_in_view(img):
                f = where(sx, sy, g.w, g.h, spot(t), look)
                if f:
                    seen[f] = seen.get(f, 0) + 1
        if keep is not None:
            keep.extend(shots)
        field = choose(seen)
        if field in (None, "Mountain Top"):
            until(2.9)
            return "Mountain Top"
        t = max(time.perf_counter() - t0 + 0.05, LATE.get(field, 0))
        until(t - 0.05)
        for _ in range(2):  # opens the glider
            win.tap("space", 0.02)
            time.sleep(0.02)
        for keys, secs in glide_plan(field, t, turns):
            for k in keys:
                win.key_down(k)
            ctl.sleep(secs)
            for k in keys:
                win.key_up(k)
        g.tap("space")  # let go of it
        ctl.sleep(1.3)
        return field
    finally:
        win.release_all()
        ctl.log("Meteor shower: from the air: " + (", ".join(f"{f} ({n})" for f, n in seen.items()) or "no circles"), "info")


QUIET = 5        # seconds without a circle: the shower went on to other fields
FLIGHT = 22      # seconds a flight takes (reset, cannon, look, glide): with less than this left there's no point


def catch(g, ctl, end):
    """In a field of the shower: into the nearest purple circle, wait there until its meteor lands, on to the next; with
    no circle around, to where the most tokens lie. Until no circle has shown for QUIET s or it's `end`. Returns how many
    it was standing in when they landed."""
    g.tilted = 2
    g.tap("pgup", g.tilted)
    ctl.sleep(0.3)
    ctl.status("Meteor shower: catching meteors")
    tps = g.speed() / 4
    caught, seen_at, since, last_in, held = 0, time.time(), None, 0.0, set()
    best, best_at = 99.0, time.time()  # closest so far to where it's going, and when

    def steer(x=0.0, y=0.0):
        """Walk toward (x, y) tiles right and down of here; nothing = stand still."""
        nonlocal held
        want = ({"d" if x > 0 else "a"} if abs(x) > 0.5 else set()) | ({"s" if y > 0 else "w"} if abs(y) > 0.5 else set())
        for k in held - want:
            win.key_up(k)
        for k in want - held:
            win.key_down(k)
        held = want
    frames = g._start_capture()  # "Capture training frames"
    try:
        while time.time() < end and time.time() - seen_at < QUIET:
            img, now = g.shot(0, 0, g.w, g.h), time.time()
            circles = circles_here(img)
            if circles:
                seen_at = now
            inside = [c for c in circles if math.hypot(c[0], c[1]) < c[2]]
            if inside:
                since, last_in = since or now, now
                x, y, r = inside[0]
                steer(*(() if math.hypot(x, y) < 0.6 * r else (x, y)))  # on to its middle
            elif since and now - last_in < 0.4:
                steer()  # you and your bees can cover it for a look
            else:
                if since:  # it was under you and now it's gone: that one landed
                    caught += last_in - since > 0.2
                    since, best = None, 99.0
                near = [c for c in circles if math.hypot(c[0], c[1]) < 5 * tps]  # there before it lands
                to = near[0][:2] if near else tokens_here(img)
                if not to:
                    steer()
                    best = 99.0
                else:
                    d = math.hypot(*to)
                    if d < best - 0.5 or d > best + 3:  # getting closer, or going for another one
                        best, best_at = d, now
                    elif now - best_at > 1.2:  # something in the way: over it
                        g.tap("space")
                        best_at = now
                    steer(*to)
            ctl.sleep(0.02)
    finally:
        frames.clear()
        for k in held:
            win.key_up(k)
    return caught


def chase(g, ctl, began, first=None, other=None):
    """Catch meteors until the shower that began at `began` is over: look for its fields from the air, glide to one, and
    again when it moves on. first: the field to go to when it's one of them (the boosted one). other(): the field the
    linked account is in; this one takes another when it can. Returns how many it caught."""
    from .optimize import zone_bees
    bees, end, caught = int(ctl.cfg("settings.beeCount", 50) or 0), began + SHOWER, 0

    def choose(seen):
        taken = other() if other else None
        ok = [f for f in seen if zone_bees(f) <= bees]
        return min(ok, key=lambda f: (f != first, f == taken, -seen[f]), default=None)
    while end - time.time() > FLIGHT:
        field = fly(g, ctl, choose)
        ctl.tell("going", field)
        n = catch(g, ctl, end)
        ctl.log(f"Meteor shower in {field}: caught {n}", "info")
        caught += n
    return caught
