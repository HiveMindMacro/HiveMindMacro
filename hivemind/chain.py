"""Chain events (owner, 2026-12-28): go straight from one job to the next when that's quicker than resetting first.

The map: every step with a walking key down is counted (Game._count), so `g.at` is where you stand in the world, in studs,
from the moment a trip ends somewhere known. LINKS are the ways between places that were walked in the game; the quickest
way over them is worked out each time, and taken when it beats a reset plus the usual way. In a field the look-down
picture is matched with the field's outline (where()), which puts the count right again to about a tile.
Anything that doesn't add up (no outline, no prompt, died) means "not known", and the usual reset does the job."""
import functools
import heapq
import itertools
import json
import math
import re
import time
from pathlib import Path

import numpy as np

from . import game, vicious
from .game import FOV, HORIZON, PLAYER_SPOT, TILE_SLOPE, world

RESET = 9.0  # seconds a reset takes until the way starts (9.3 and 8.1 measured)
LOOK = 2.0  # and the look from above at the end of a straight way into a field (34 walks: 2.2 s longer; a flight's secs have it)
DATA = json.loads((Path(__file__).resolve().parent / "data" / "map.json").read_text(encoding="utf8"))
FIELDS = DATA["fields"]    # name: [x, z, size x, size z] in studs
PLACES = DATA["places"]    # name: [x, z, camera turns]: where the usual way there ends
POINTS = DATA["points"]    # name: [x, z]: corners of the ways between them
LINKS = DATA["links"]      # [from, to, how]: see _edges
LOOK_FROM = DATA.get("look_from", {})
COLOURS = DATA["colours"]  # field: how much each colour group (bins) speaks for that field
FLOWERS = DATA.get("flowers", {})  # field: [red, blue, white] shares of its flowers


# ---------------------------------------------------------------- where am I? (the look-down picture)
X, Y, S = (-24, 24), (-26, 5), 4  # tiles right and down from your feet that are looked at, samples per tile


@functools.lru_cache(16)
def _grid(w, h, near=1.0):
    """The picture's pixel for every sample of the ground (game.ground the other way round), and which ones can be seen.
    near: the camera is that many times lower over the ground than usual (pushed up to you by a wall)."""
    yh, f = HORIZON * h, h / 2 / math.tan(math.radians(FOV / 2))
    tilt, slope = math.atan((h / 2 - yh) / f), TILE_SLOPE * near
    a = f / (slope * math.cos(tilt))
    px, py = PLAYER_SPOT[0] * w, PLAYER_SPOT[1] * h
    if near != 1:  # the camera looks at your head: the nearer it is, the lower on the screen your feet are
        up = lambda k: f * math.cos(tilt) / ((k - 1) / math.sin(tilt) + math.sin(tilt))  # (k: its height, in heads)
        head = (f * math.cos(tilt) / (py - h / 2) - math.sin(tilt)) * math.sin(tilt) + 1
        py = h / 2 + up(max(1.2, head / near))
    tx, ty = np.meshgrid(np.arange(*X, 1 / S), np.arange(*Y, 1 / S))
    sy = yh + 1 / (1 / (py - yh) - ty / a)
    sx = w / 2 + slope * (sy - yh) * (tx + (px - w / 2) / (slope * (py - yh)))
    ix, iy = np.round(sx).astype(int), np.round(sy).astype(int)
    seen = (ix >= 3) & (ix < w - 3) & (iy >= h * 0.15) & (iy < h * 0.86)
    seen &= ~((ix > w * 0.86) & (iy > h * 0.35) & (iy < h * 0.58))  # (the event timers)
    seen &= (np.abs(tx) > 1.5) | (ty < -3) | (ty > 1)  # yourself
    return ix, iy, seen


def flat(img, near=1.0):
    """The look-down picture as if seen from straight above: rows down, columns right, S samples a tile; NaN = not seen."""
    h, w = img.shape[:2]
    ix, iy, seen = _grid(w, h, near)
    out = np.full(ix.shape + (3,), np.nan, np.float32)
    x, y = ix[seen], iy[seen]
    out[seen] = sum(img[y + j, x + i, :3].astype(np.float32) for i in (-3, 0, 3) for j in (-3, 0, 3)) / 9
    return out


def _box(a, n=9):
    """The sum over the n x n samples around each one."""
    p = np.pad(a, n // 2 + 1)[:-1, :-1].cumsum(0, dtype=np.float64).cumsum(1)
    return p[n:, n:] - p[:-n, n:] - p[n:, :-n] + p[:-n, :-n]


def _grain(m):
    """How much brighter each sample is than the ground around it; NaN where too little is seen."""
    g = m.mean(-1)
    ok = ~np.isnan(g)
    n = _box(ok)
    return np.where(ok & (n > 50), g - _box(np.where(ok, g, 0)) / np.maximum(n, 1), np.nan)


def bare(m):
    """Where the ground is one plain colour: a wall or a path. Fields have flowers all over."""
    g = _grain(m)
    ok = ~np.isnan(g)
    rough = np.sqrt(np.maximum(_box(np.where(ok, g, 0) ** 2), 0) / np.maximum(_box(ok), 1))
    return ok & (rough < 0.05 * np.nan_to_num(m.mean(-1), nan=1))


def nearness(m):
    """How many times nearer than usual the camera is, from the flowers' spacing (one a tile); 1.0 when that can't be seen."""
    g = np.clip(np.nan_to_num(_grain(m)), -40, 40)
    same = lambda v: np.fft.irfft2(abs(np.fft.rfft2(v, (256, 512))) ** 2)  # how alike it is to itself, moved
    a = same(g) / np.maximum(same((g != 0).astype(float)), 200)
    near, k, at = np.arange(0.75, 3.6, 0.02)[:, None], np.arange(1, 5), np.arange(60)
    score = sum(np.interp(k * near * S, at, line) - np.interp((k - 0.5) * near * S, at, line) for line in (a[0, :60], a[:60, 0])).sum(1)
    best = int(np.argmax(score))
    return round(float(near[best, 0]), 2) if score[best] > a[0, 0] else 1.0


def bins(m):
    """The colour group of every sample: its hue and how much of it, whatever the light; -1 = not seen."""
    t = m.sum(-1) + 1e-3
    with np.errstate(invalid="ignore"):
        r, g = (np.clip((m[..., i] / t - 0.1) / 0.5 * 10, 0, 9) for i in (0, 1))
        seen = ~np.isnan(t)
    return np.where(seen, np.where(seen, r, 0).astype(int) * 10 + np.where(seen, g, 0).astype(int), -1)


def seen_at(p, at, yaw):
    """A point of the map -> tiles (right, down) from where you stand."""
    dx, dz = (p[0] - at[0]) / 4, (p[1] - at[1]) / 4
    rx, rz = (v / 4 for v in world(1, 0, yaw))
    ux, uz = (v / 4 for v in world(0, 1, yaw))
    return dx * rx + dz * rz, dx * ux + dz * uz


def flowers(m):
    """[red, blue, white] shares of the flowers in a piece of ground, whatever the light; None when there are too few."""
    if m.ndim == 3 and min(m.shape[:2]) > 12:  # blue balloons aren't blue flowers: leave out what's blue all over
        core = _box((m[..., 2] > 1.3 * m[..., 0]) & (m[..., 2] > 1.2 * m[..., 1]), 9) > 0.8 * _box(np.ones(m.shape[:2], bool), 9)
        m = m[_box(core, 11) == 0]
    p = m.reshape(-1, 3)
    p = p[~np.isnan(p[:, 0])]
    if len(p) < 400:
        return None
    r, g, b = p.T
    hi, lo = p.max(1), p.min(1)
    grass = np.median(hi)
    n = np.array([((r > 1.5 * g) & (r > 1.4 * b) & (r > 0.8 * grass)).sum(),
                  ((b > 1.4 * r) & (b > 1.3 * g) & (b > 0.9 * grass)).sum(),
                  ((lo > 0.7 * hi) & (lo > 1.15 * grass)).sum()])
    return n / n.sum() if n.sum() > 0.04 * len(p) else None


# What the game's night makes of each brightness, turned round: grass 71 -> 156, snow 101 -> 220, a red wall's green 5 -> 56
DAYLIGHT = np.interp(np.arange(256), (0, 5, 18, 29, 70, 86, 108, 118), (48, 56, 64, 78, 154, 189, 236, 255)).astype(np.uint8)


def where(img, field, at, yaw, reach=12):
    """(x, z) on the map from a look-down picture taken in `field`, thought to be at `at`; None when its outline isn't
    within `reach` tiles of where it should be. x or z alone is None when neither end of the field shows that way (a long
    field looks the same all along it). Also how well it fits (0.5 = not at all, 1 = perfectly)."""
    if vicious.night(img):
        img = DAYLIGHT[img]
    m = flat(img)
    near = nearness(m)
    m = m if abs(near - 1) < 0.05 else flat(img, near)
    b = bins(m)
    weight = np.append(np.array(COLOURS[field], np.float32), 0)[b]  # (-1, not seen: 0)
    weight = np.where(bare(m), np.minimum(weight, -0.7), weight)
    if field == "Clover":  # Blue Flower, right under its ledge, looks the same from above, but it has no red flowers
        r = m[..., 0]
        red = (r > 1.15 * m[..., 1]) & (r > 1.15 * m[..., 2])
        weight = np.where((weight > 0) & (_box(red, 25) < 0.02 * _box(~np.isnan(r), 25)), -0.7, weight)
    cx, cz, sx, sz = FIELDS[field]
    c = [seen_at((cx + i * sx / 2, cz + j * sz / 2), at, yaw) for i in (-1, 1) for j in (-1, 1)]
    H, W = b.shape
    sums = lambda m: np.pad(m.cumsum(0, dtype=np.float64).cumsum(1), ((1, 0), (1, 0)))
    total, good, bad, there = sums(weight), sums(weight > 0), sums(weight < 0), sums(b >= 0)

    def box(ox, oy):
        i = lambda v, o, a0, top: np.clip(np.round((v - a0 + o) * S).astype(int), 0, top)
        return (i(min(p[1] for p in c), oy, Y[0], H), i(max(p[1] for p in c), oy, Y[0], H),
                i(min(p[0] for p in c), ox, X[0], W), i(max(p[0] for p in c), ox, X[0], W))

    def look(ox, oy):
        y0, y1, x0, x1 = box(ox, oy)
        part = lambda t: t[y1, x1] - t[y0, x1] - t[y1, x0] + t[y0, x0]
        return 2 * part(total) - total[-1, -1], part
    o = np.arange(-reach, reach + 0.01, 0.25)
    ox, oy = np.meshgrid(o, o)
    score, part = look(ox, oy)
    score = score - 0.002 * np.abs(score).max() * np.hypot(ox, oy)  # (as good: the nearest)
    k = np.unravel_index(np.argmax(score), score.shape)
    inside = [t[k] for t in (part(good), part(bad), part(there))]
    off = [t[-1, -1] - v for t, v in zip((good, bad, there), inside)]
    fits = lambda yes, n: yes / n if n > 40 else 0.5
    fit = (fits(inside[0], inside[0] + inside[1]) + fits(off[1], off[0] + off[1])) / 2
    dx, dz = world(-ox[k], -oy[k], yaw)
    edge = max(abs(ox[k]), abs(oy[k])) >= reach
    if edge or fit < FIT or inside[2] < 400:
        return None, round(float(fit), 2)
    # Another field of about that size fits as well: are these its flowers?
    y0, y1, x0, x1 = (int(v) for v in box(ox[k], oy[k]))
    mix = flowers(m[y0:y1, x0:x1])
    if mix is not None and field in FLOWERS and np.abs(mix - FLOWERS[field]).sum() / 2 > OTHER:
        return None, round(float(fit), 2)
    # Would it fit as well 3 tiles or more further along? Then that way isn't known.
    loose = lambda line, i: max(line[:max(0, i - 12)].max(initial=-1e9), line[i + 12:].max(initial=-1e9)) > 0.97 * line[i]
    across, along = loose(score[k[0]], k[1]), loose(score[:, k[1]], k[0])
    x, z = (along, across) if yaw % 4 else (across, along)
    return (None if x else at[0] + dx, None if z else at[1] + dz), round(float(fit), 2)


OTHER = 0.35  # so much of the flowers' mix may be another one (bubbles, tokens and flames lie over them)
FIT = 0.68  # below it's nothing; see look() for how much one picture alone needs


# ---------------------------------------------------------------- the ways between places
def in_field(at, place=None):
    """The field you stand in (or within 3 tiles of), or None. place: where you were last, for sure (some fields lie above
    or beside each other)."""
    if place:
        return place.split(":")[1] if place.startswith(("field:", "planter:")) else None
    return min((f for f, (x, z, a, b) in FIELDS.items() if abs(at[0] - x) <= a / 2 + 12 and abs(at[1] - z) <= b / 2 + 12),
               key=lambda f: math.dist(at, FIELDS[f][:2]), default=None)


def _spot(name):
    return (PLACES.get(name) or POINTS[name])[:2]


@functools.cache
def _graph():
    """{place or point: [(the next one, the link, True when walked backwards)]}, and which of them are in each field."""
    out, fields = {}, {}
    for link in LINKS:
        out.setdefault(link["a"], []).append((link["b"], link, False))
        if link.get("back"):
            out.setdefault(link["b"], []).append((link["a"], link, True))
    for name in {n for link in LINKS for n in (link["a"], link["b"])}:
        f = name.split(":")[1] if name.startswith(("field:", "planter:")) else None
        if f:
            fields.setdefault(f, []).append(name)
    return out, fields


def _length(*points):
    """Tiles to walk from point to point, going slantwise as far as that helps."""
    return sum((max(a, b) + 0.414 * min(a, b)) / 4 for p, q in zip(points, points[1:])
               for a, b in [(abs(p[0] - q[0]), abs(p[1] - q[1]))])


def link_secs(link, v):
    """How long a link takes at v studs a second."""
    if link.get("path"):
        return link.get("secs") or path_secs(link["path"], v)
    p = [_spot(link["a"]), *link.get("pts", ()), _spot(link["b"])]
    return _length(*p) * 4 / v + 0.15 * len(p)


def path_secs(route, v, slot=3, hops=True):
    """About how long a route's text takes."""
    t = 0.0
    for line in route.splitlines():
        op, *a = line.split(":")[-1].split() or [""]
        if op in ("w", "go"):
            n = float(a[0])
            t += n * 4 / v / (1.2 if hops and op == "w" and n >= 14 and len(a) == 2 else 1) + 0.05
        elif op in ("ramp", "cannon"):
            t += (9.2 * slot + 1) * 4 / v + (3.0 if op == "cannon" else 0)
        elif op in ("wait", "jump"):
            t += float(a[0]) if a else 0.1
        elif op == "hop":
            t += 31 / v + 0.4
        elif op == "again":
            t += 0.4
        elif op == "rot":
            t += 0.1 * int(a[1])
        elif op == "seek":
            t += float(a[0]) * 0.3
        elif op in ("door", "shopdoor", "fire"):
            t += 2.0
    return t


def flies(g):
    """How many bees you have, for the links that are flights: each says how many it needs (the number on the Yellow and the
    Blue Cannon's pad, 1 for a glide off Mountain Top). 0: no flights, they are flown with the Glider."""
    cfg = g.ctl.cfg
    able = cfg("settings.moveMethod", "Cannon") == "Cannon" and cfg("settings.glider", "Glider") == "Glider"
    return int(cfg("settings.beeCount", 40)) if able else 0


def way(at, goal, v, place=None, fly=0):
    """(seconds, [(link, backwards)]) from a point of the map to a place, or None. In a field you can walk anywhere.
    fly: how many bees there are for the links that are flights (flies())."""
    out, fields = _graph()
    out_of_use = {k for k, (n, t) in _misses().items() if n >= MISSES and time.time() - t < 3 * 86400}
    f = in_field(at, place)
    start = {n: math.dist(_spot(n), at) for n in fields.get(f, ())}
    if not start:
        start = {n: math.dist(_spot(n), at) for n in out if math.dist(_spot(n), at) <= (40 if n == place else 14)}
    todo = [(d / v, n, ()) for n, d in start.items()]
    if f and goal in fields.get(f, ()):
        todo.append((_length(at, _spot(goal)) * 4 / v, goal, ()))
    heapq.heapify(todo)
    seen = set()
    while todo:
        t, n, done = heapq.heappop(todo)
        if n == goal:
            return t, done
        if n in seen:
            continue
        seen.add(n)
        for m, link, back in out.get(n, ()):
            if m not in seen and f"{n}>{m}" not in out_of_use and fly >= link.get("fly", 0):
                heapq.heappush(todo, (t + link_secs(link, v), m, (*done, (link, back))))
    return None


# ---------------------------------------------------------------- walking them
def on(g):
    return bool(g.ctl.cfg("settings.chainEvents", True))


def reset(g, convert=True):
    """The reset every trip used to begin with. With Chain events on, goto_field and co. do it when it's needed."""
    if not on(g):
        g.reset(**({} if convert else {"convert": False}))


def arrive(g, place):
    """The usual way to `place` just ended there."""
    judge(g, True)
    p = PLACES.get(place)
    g.walked, g.goal = 0.0, None
    if not p:
        g.at = None
        return
    from . import win
    win.moving = g._count
    g.at, g.place, g.known = tuple(p[:2]), place, paused(g)


def lost(g):
    g.at, g.links = None, ()


# What the macro learns by itself: a link that didn't bring it there MISSES times in a row (another glider, something new in
# the way) is left out for three days, so a bad one costs a walk or two.
MISSES = 2


def _file():
    from . import tasks
    return tasks._file().with_name("chain.json")


def _misses():
    """{"from>to": [misses in a row, when]}"""
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def judge(g, ok):
    """The links walked since the last sure place (g.links) did or didn't bring you there."""
    links, g.links = getattr(g, "links", ()), ()
    old = _misses()
    new = {k: v for k, v in old.items() if not (ok and k in links)}
    if not ok:
        new.update({k: [old.get(k, [0])[0] + 1, time.time()] for k in links})
    if new != old:
        _file().write_text(json.dumps(new, indent=1), encoding="utf-8")


def missed(g):
    """What should be here isn't: the last link was wrong (or it's just not there, so not the whole way's fault). From the
    hive next."""
    g.links = getattr(g, "links", ())[-1:]
    judge(g, False)
    lost(g)


def paused(g):
    """Seconds spent paused so far: when it's more than when your place was last known, you may have walked it anywhere."""
    return getattr(g.ctl, "paused_total", 0)


def look(g, field, reach=12):
    """Put the count right from the field's outline, seen from above. False (and the place isn't known any more) when it
    isn't where it should be."""
    if g.yaw % 2:
        g.tap(".")
    tilt = 2 - g.tilted
    if tilt:
        g.tap("pgup", tilt)
        g.ctl.sleep(0.35)
    try:
        seen, sure, at = [], [None, None], None
        full = lambda p: tuple(b if a is None else a for a, b in zip(p, g.at))
        for n in range(6):  # (against a wall the camera is pushed up to you: turn it until it has room)
            if n > 1 or sure != [None, None]:
                g.tap(".", 2)
                g.ctl.sleep(0.25)
            p, fit = where(g.shot(0, 0, g.w, g.h), field, g.at, g.yaw, reach)
            if p and fit < 0.76 + 0.014 * max(0, math.dist(full(p), g.at) / 4 - 3):
                # (more the further off: other fields look a bit like it too) Not enough alone, but two sides may agree
                weak, p = p, None
                for q, yaw in seen:
                    both = [(a, b) for a, b in zip(weak, q) if a is not None and b is not None]
                    if yaw != g.yaw and both and all(abs(a - b) <= 12 for a, b in both):
                        p = tuple(None if None in (a, b) else (a + b) / 2 for a, b in zip(weak, q))
                seen.append((weak, g.yaw))
            sure = [b if a is None else a for a, b in zip(sure, p or (None, None))]
            if None not in sure:
                break
            g.ctl.sleep(0.2)
        if sure != [None, None]:  # (under Mushroom's big ones some way never shows: that one stays as counted)
            at = full(sure)
            if None in sure and math.dist(at, g.at) > 32:  # (that far off one way: then the way that can't be seen isn't as
                at = None  # counted either: on top of the Stinger Shop beside Strawberry, 2026-12-28)
    finally:
        if tilt:
            g.tap("pgdn", tilt)
    off = math.dist(at, g.at) / 4 if at else 0
    judge(g, bool(at))
    if at:
        note(g, f"{field}: {off:.1f} tiles off the count ({at[0] - g.at[0]:+.0f}, {at[1] - g.at[1]:+.0f} studs, fit {fit})")
    else:
        note(g, f"{field}: its outline isn't where it should be (fit {fit})")
        g.save_miss(f"chain {field}")
    g.at, g.walked, g.place, g.known = at, 0.0, f"field:{field}", paused(g)
    return bool(at)


def note(g, text):
    g.ctl.log(f"Chain: {text}", "info")


def turn(g, yaw):
    n = (yaw - g.yaw) % 8
    if n:
        g.tap("." if n <= 4 else ",", n if n <= 4 else 8 - n)


def leg(g, p, close=0.6, glide=True):
    """Walk to a point of the map from where you stand, slantwise first."""
    for _ in range(2):
        r, d = seen_at(p, g.at, g.yaw)
        a, b, kr, kd = abs(r), abs(d), "d" if r > 0 else "a", "s" if d > 0 else "w"
        both = min(a, b)
        if g.yaw % 2 == 0 and both >= 0.75:
            g.walk(both * 1.414, [kd, kr])
        elif max(a, b) > close:
            g.walk(max(a, b), [kr if a > b else kd], glide=glide)
        else:
            return


# A straight way has to save this many seconds. 27 of 99 failed (2026-12-28 to 31), each ~20 s lost and then a reset after all: those
# that saved less than 10 s lost 211 s together, the others won 786 s. ponytail: one number for all ways; per way from _misses() if needed
WORTH = 8


def go(g, place, route="", turned=None):
    """From where you stand straight to `place`, when that's quicker than a reset and `route` (its usual way from the
    hive). True: you're there, the camera turned as after `turned` (or `route`). False: take the usual way."""
    g.goal = place
    if not (on(g) and g.at and getattr(g, "moved", True)) or g.at_home:
        return False
    if paused(g) != getattr(g, "known", 0):
        lost(g)
        return False
    v = g.speed()
    judge(g, True)  # (nobody said that the last way was wrong)
    usual = RESET + path_secs(route, v, g.route_slot(), g.glides())
    foot = _on_foot(g, route, v)
    if foot:
        usual = min(usual, foot[0] + path_secs(route, v, 1, g.glides()))
    straight = way(g.at, place, v, g.place, flies(g))
    if not straight:
        return False
    secs = straight[0] + (LOOK if place.startswith("field:") and not (straight[1] and straight[1][-1][0].get("fly")) else 0)
    if secs > usual - WORTH:
        return False
    note(g, f"to {label(place)}: about {secs:.0f} s instead of {usual:.0f} s by the usual way")
    if not _set_off(g, straight[1], place):
        return False
    turn(g, path_turns(turned or route) % 8)
    g.moved, g.at_home, g.place, g.goal = True, False, place, None
    return True


CANNON = "by hive 1"  # the place from which every cannon route goes as from hive slot 1


def _on_foot(g, route, v):
    """(seconds, links) to the Red Cannon from where you stand, for a route that starts there, when that's quicker than a
    reset and the walk from your own hive."""
    foot = way(g.at, CANNON, v, g.place, flies(g)) if route.startswith("cannon") else None
    return foot if foot and foot[0] < RESET + (g.route_slot() - 1) * game.SLOT_GAP * 4 / v - 1 else None


def to_cannon(g, route):
    """Instead of a reset: walk to the hive by the Red Cannon, for a route that starts there. False: reset."""
    if not (on(g) and g.at and getattr(g, "moved", True)) or g.at_home:
        return False
    if paused(g) != getattr(g, "known", 0):
        return False
    judge(g, True)
    foot = _on_foot(g, route, g.speed())
    if not foot:
        return False
    note(g, f"to the Red Cannon on foot: about {foot[0]:.0f} s")
    if not _set_off(g, foot[1], CANNON):
        return False
    turn(g, 0)
    g.moved, g.at_home, g.by_cannon = True, False, True
    return True


def _set_off(g, plan, place):
    """Leave where you stand and walk a plan of way(). False (and the place isn't known any more): reset."""
    if g.on_pad():  # died meanwhile
        lost(g)
        return False
    bag = g.backpack()
    if bag is not None and bag >= FULL:  # a reset empties it as well
        return False
    start = in_field(g.at, g.place)
    g.ctl.status(f"Going straight on to {label(place)}")
    g.focus()
    if (g.place or "").startswith("giver:"):
        from .quests import talk
        talk(g, g.ctl, press=False)  # (a dialogue left open was taken for the next giver's)
    g.leave_shop()
    g.close_menus()
    g.close_chat()
    g.shift_lock(False)
    beside = plan and g.walked < 40 and plan[0][0]["a" if plan[0][1] else "b"].startswith("field:")  # (looked at there: _follow)
    if g.walked > 15 and not (look(g, start) if start else beside):
        lost(g)
        return False
    if g.tilted:
        g.tap("pgdn", g.tilted)
        g.tilted = 0
    try:
        died = lambda: not place.startswith("field:") and g.on_pad() and (place != CANNON or g.route_slot() != 1)
        if not _follow(g, plan, place) or paused(g) != g.known or died():
            lost(g)
            return False
    except game.PathFailed as e:
        note(g, f"{e}")
        g.save_miss(f"chain {e}")
        missed(g)
        return False
    except BaseException:
        lost(g)
        raise
    if not place.startswith("field:"):
        g.walked = 0.0  # (its prompt says whether it's right: missed())
    return True


def nearest(g, jobs, place):
    """The jobs one after the other, each time the one with the quickest way from where you are (all as far: in their order)."""
    jobs = list(jobs)
    while jobs:
        far = lambda job: min(25.0, (way(g.at, place(job), g._v, g.place, flies(g)) or (25.0,))[0])
        job = min(jobs, key=far) if on(g) and g.at else jobs[0]
        jobs.remove(job)
        yield job


def round_trip(g, fields):
    """Fields to look over, in the order that gets you to each the soonest (the sum of the times you're there), counting the
    ways from one straight to the next: at most six, so all orders are tried."""
    fields = list(fields)
    if not on(g) or not 1 < len(fields) < 7:
        return fields
    v, fly = g.speed(), flies(g)

    def secs(at, place, f):
        cannon = flies(g) and f in game.TO_FIELD_CANNON
        usual = RESET + path_secs((game.TO_FIELD_CANNON if cannon else game.TO_FIELD)[f], v, g.route_slot(), g.glides())
        straight = at and way(at, f"field:{f}", v, place, fly)
        return min(usual, straight[0] + LOOK + 1) if straight else usual
    first = {f: secs(g.at, g.place if g.at else None, f) for f in fields}
    then = {(a, b): secs(tuple(PLACES[f"field:{a}"][:2]), f"field:{a}", b) for a in fields for b in fields if a != b}

    def total(order):
        t = out = first[order[0]]
        for a, b in zip(order, order[1:]):
            t += then[a, b]
            out += t
        return out
    return list(min(itertools.permutations(fields), key=total))


FULL = 60  # % of the backpack from which a reset (which converts it) is the better way


def label(place):
    return place.split(":")[-1]


def _follow(g, plan, goal):
    """Walk the links of a plan, then to the goal's own spot. In a field at the end: checked from above."""
    if g.yaw % 2:  # (half a turn between: a leg could only go slantwise, far beside the way)
        g.tap(".")
    g.plan = plan, g.at, goal, g.clock()
    for n, (link, back) in enumerate(plan):
        end = _spot(link["a"] if back else link["b"])
        g.links = (*g.links, f"{link['b']}>{link['a']}" if back else f"{link['a']}>{link['b']}")
        if link.get("path"):
            leg(g, _spot(link["a"]))
            turn(g, link.get("yaw", 0))
            g.run_path(link["path"], glide=link.get("glide", True))
            g.at = tuple(link.get("down") or end)
            if link.get("fly"):
                g.walked = 99.0  # (never exactly there: looked at before going on)
        else:
            pts = [*link.get("pts", ())]
            for p in [*(pts[::-1] if back else pts), end]:
                # On foot up to a spot with a prompt: the glider came down behind the Honeystorm's pad (2026-12-31)
                leg(g, p[:2], glide=p is not end or n < len(plan) - 1 or goal.startswith("field:"))
                if p[2:]:  # a corner: lean into its walls (that many tiles too far), and you're exactly there
                    for x, z in ((p[2], 0), (0, p[3])):
                        leg(g, (g.at[0] + x * 4, g.at[1] + z * 4), glide=False)
                    g.at = tuple(p[:2])
        through = link["a"] if back else link["b"]
        if n < len(plan) - 1 and g.walked > 20 and through.startswith("field:") and not look(g, through[6:]):
            return False
    f = goal.split(":")[1] if goal.startswith("field:") else None
    if f:
        turn(g, PLACES[goal][2])  # (where the camera has room)
        if goal in LOOK_FROM:  # the way there ends too close to a wall
            leg(g, LOOK_FROM[goal])
        if not look(g, f):
            return False
    leg(g, _spot(goal))
    return True  # (the camera may have been turned: go() turns it back)


def path_turns(route):
    return sum(int(a[2]) * (1 if a[1] == "r" else -1) for a in (s.split(":")[-1].split() for s in route.splitlines())
               if a and a[0] == "rot")
