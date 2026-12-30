"""?map (owner, 2026-12-29): a map in Discord that updates itself: where the macro is, the way it's on and where that goes.
Read only. The macro leaves a few notes (Game.trail, plan, goal); all the counting is done here, in ?map's own thread."""
import functools
import io
import json
import math
import random
import threading
import time
import urllib.error

from PIL import Image, ImageDraw

from . import chain, discord, meteor, misc, questbook, rbc, report, scan, shop, tasks
from .game import DIRS, GLIDE_HOME, HOME, SLOT_GAP, TO_FIELD, TO_FIELD_CANNON, TO_HIVE, world

EVERY, LAST = 4.5, 600  # seconds between two pictures, and until it stops by itself (Discord: about 5 changes per 5 s a channel)

# ---------------------------------------------------------------- where is it?
PAD, WALL, RAMP = (-187.0, 334.0), 348.0, -208.0  # hive 1's pad, the hives' wall, where every walk to the ramp ends (studs)
YELLOW = (-40.0, 250.0)  # where the Yellow Cannon drops you on the way home
# Routes that say themselves where they go: {text: (from, to)}. The others have Game.goal
ROUTES = {**{t: (None, f"field:{f}") for r in (TO_FIELD, TO_FIELD_CANNON) for f, t in r.items()},
          **{t: (f"field:{f}", "hive") for r in (TO_HIVE, GLIDE_HOME) for f, t in r.items()},
          **{t: (None, "giver:roboBear") for t in (rbc.TO_ROBO, rbc.TO_DRIVES)}, HOME: (None, "hive"),
          scan.TO_SPRINKLER_SHOP: (None, "shop:Sprinkler Shop"), misc.WIND_SHRINE: (None, "shop:Wind Shrine"),
          **{t: (None, "shop:Blender") for t in (shop.BLENDER, shop.BLENDER_WALK)}, tasks.COLLECT["antpass"][3]: (None, "antpass"),
          **{t + tasks._TB_END: (None, None) for t in (tasks._TB_WALK, tasks._TB_CANNON)}}


def pad(g):
    return PAD[0] + SLOT_GAP * 4 * (g.route_slot() - 1), PAD[1]


def name(place):
    kind, _, key = place.rpartition(":")
    return {"hive": "Your hive", "giver": questbook.NAMES.get(key, key), "planter": f"{key} planter"}.get(
        kind or key, tasks.COLLECT[key][0] if key in tasks.COLLECT else key)


def corners(g, text, start, yaw=0, end=None):
    """A route's text -> [[line, x, z, seconds, in the air]], counted as if nothing stood in the way. That ends 5 to 25 tiles off
    (walls, slides), so it's stretched to end at `end`, where the way was measured to end."""
    (x, z), v, slot, hops = start, g._v or 32.0, g.route_slot(), g.glides()
    out, held, last, fixed, portal = [[-1, x, z, 0.0, False]], [], (0.0, 0.0), 1, False
    air, spaces = None, 0  # seconds since the cannon fired (None: on the ground), presses of space since (2: the glider is open)

    def to(dx, dz, secs, fly=False):
        nonlocal x, z
        x, z = x + dx, z + dz
        out.append([n, x, z, secs, fly])

    def go(keys, studs):
        nonlocal last
        r, d = (sum(DIRS[k][i] for k in keys if k in DIRS) for i in (0, 1))
        if not (r or d):
            return 0.0, 0.0
        last = tuple(c / 4 / math.hypot(r, d) for c in world(r, d, yaw))
        return last[0] * studs, last[1] * studs

    for n, line in enumerate(text.splitlines()):
        line, run = g._skip(line.strip())
        if not line or not run:
            continue
        op, *a = line.split()
        secs = chain.path_secs(line, v, slot, hops)
        if op in ("ramp", "cannon"):
            to(0, WALL - z, 20 / v)
            to(RAMP - x, 0, abs(RAMP - x) / v)
            if op == "cannon":
                to(meteor.CANNON[0] - x, meteor.CANNON[1] - z, 3.0)
            fixed = len(out)
        elif op in ("w", "go"):
            to(*go(a[1:] if op == "w" else held, float(a[0]) * 4), secs)
        elif op == "down":
            held += a
            if "e" in a and (x, z) == meteor.CANNON:
                air, spaces = 0.0, 0
        elif op == "up":
            held = [k for k in held if k not in a]
        elif op == "glide" or line == "tap space":
            spaces = spaces + (2 if op == "glide" else 1) if air is not None else 2
            air = None if spaces > 2 else 2.0 if air is None else air  # (once more: it lets go; from the ground: off a ledge)
        elif op == "fire":
            to(YELLOW[0] - x, YELLOW[1] - z, secs, True)
        elif op == "wait" and air is not None:
            if spaces < 2:  # no glider: down on Mountain Top after 1.95 s
                t = min(secs, max(0.0, 1.95 - air))
                to(meteor.FLY[0] * t, meteor.FLY[1] * t, secs, True)
            else:
                go(held, 0)
                to(last[0] * meteor.GLIDE * secs, last[1] * meteor.GLIDE * secs, secs, True)
            air += secs
        elif op == "wait":
            to(*go(held, secs * v), secs)
        else:
            if op == "rot":
                yaw += int(a[1]) * (1 if a[0] == "r" else -1)
            elif line == "tap e":
                portal, fixed = True, len(out)
            to(0, 0, secs)
    if end:
        dx, dz = end[0] - x, end[1] - z
        far = [math.dist(p[1:3], q[1:3]) for p, q in zip(out[fixed - 1:], out[fixed:])]
        done, all_ = 0.0, sum(far)
        for c, d in zip(out[fixed:], far):
            done += d
            share = 1 if portal or not all_ else done / all_
            c[1], c[2] = c[1] + dx * share, c[2] + dz * share
    return out


def along(way, n, secs):
    """(the corner ahead, (x, z)) after `secs` on line n of a route."""
    at = way[0][1:3]
    for i, (line, x, z, s, _) in enumerate(way):
        if line > n:
            return i, tuple(at)
        if line == n:
            if secs < s:
                return i, (at[0] + (x - at[0]) * secs / s, at[1] + (z - at[1]) * secs / s)
            secs -= s
        at = x, z
    return len(way), tuple(at)


def straight(g, plan, at, trail):
    """A plan of chain.way() -> (its corners [(x, z, in the air)], the corner ahead, where it is, how that is known)."""
    way, ahead, flying = [(*plan[1], False)], 1, None
    for link, back in plan[0]:
        path, a, b = link.get("path"), chain._spot(link["a"]), link.get("down") or chain._spot(link["b"])
        if link.get("fly") and trail and trail[0] == path:  # (steps don't count in the air) How much of its time is over?
            v = g._v or 32.0
            over = g.clock() - trail[5] + chain.path_secs("\n".join(path.splitlines()[:trail[4]]), v)
            if over < chain.link_secs(link, v) or not at:
                f = min(1.0, over / chain.link_secs(link, v))
                flying, ahead = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f), len(way) + 1
        if link.get("fly"):
            way += [(*a, False), (*b, True)]
        elif path:
            way += [(x, z, False) for _, x, z, *_ in corners(g, path, a, link.get("yaw", 0), b)]
        else:
            p = [a, *(q[:2] for q in link.get("pts", ())), b]
            way += [(*q, False) for q in (p[::-1] if back else p)]
    if plan[2] in chain.PLACES:
        way.append((*chain._spot(plan[2]), False))
    if flying or not at:
        return way, ahead, flying or plan[1], ESTIMATED

    def off(i):  # how far from the stretch that ends at corner i
        (x, z, _), (u, w, _) = way[i - 1], way[i]
        size = (u - x) ** 2 + (w - z) ** 2
        f = max(0.0, min(1.0, ((at[0] - x) * (u - x) + (at[1] - z) * (w - z)) / size)) if size else 0
        return math.dist(at, (x + (u - x) * f, z + (w - z) * f))
    return way, min(range(1, len(way)), key=lambda i: (round(off(i)), -i)), at, COUNTED


COUNTED, ESTIMATED = "Position counted from its steps", "Position is estimated"


def scene(mac):
    """What the map shows: at (None: never seen), known (False: only the last place that was), how (that is known),
    way [(x, z, in the air)], ahead (the corner it walks to), goal (a place)."""
    g, live, now = mac.game, mac.state in ("running", "paused"), mac.last_status
    s = {"state": mac.state, "status": now if live else "", "at": None, "known": live and not now.startswith(
        ("Resetting", "Reconnecting", "Waiting for the new server")), "how": COUNTED, "way": [], "ahead": 0, "goal": None, "slot": g.route_slot()}
    trail, plan, goal, here, home = g.trail, g.plan, g.goal, g.at, pad(g)
    paths = {link.get("path") for link, _ in plan[0]} if plan else ()
    if plan and goal and plan[2] in (goal, chain.CANNON) and (trail is None or trail[5] <= plan[3] or trail[0] in paths) and (
            here or trail and trail[0] in paths):
        s["way"], s["ahead"], s["at"], s["how"] = straight(g, plan, here, trail)
    elif g.at_home or not getattr(g, "moved", True):
        s["at"], s["how"] = home, "At your hive"
    elif trail:
        text, start, yaw, fresh, n, t = trail
        a, b = ROUTES.get(text, (None, goal))
        hive = text.startswith(("ramp", "cannon")) or fresh
        if start and not a and not hive:
            b = None  # a few steps from where it was (loot, the planter's corner): not to the goal
        start = start or (home if hive else chain._spot(a) if a else None)
        end = chain._spot(chain.CANNON if b == "hive" else b) if b == "hive" or b in chain.PLACES else None
        s["how"] = ESTIMATED
        going = False
        if start:
            way, last = corners(g, text, start, yaw, end), len(text.splitlines()) - 1
            if b == "hive":  # that ends at the hive by the ramp, then along the row to yours
                way.append([last, *home, math.dist(way[-1][1:3], home) / (g._v or 32.0), False])
            secs = max(0.0, g.clock() - t)
            going = n < last or secs < 1 + sum(c[3] for c in way if c[0] == last)
            s["ahead"], s["at"] = along(way, n, secs)
            if going:
                s["way"], goal = [(x, z, fly) for _, x, z, _, fly in way], b
        elif end:
            s["at"] = end
        if here and not (going and end):
            s["at"], s["how"] = here, COUNTED
    elif here:
        s["at"] = here
    elif mac.started:  # walked off the pad by hand
        s["at"], s["known"] = home, False
    if s["at"] and live:
        s["goal"] = goal or None
        f = (g.place or "").split(":")[-1]
        if now.startswith("Gathering") and f in chain.FIELDS and not s["way"]:  # (leans into the walls: those steps count too)
            x, z, w, h = chain.FIELDS[f]
            s["at"] = max(x - w / 2, min(x + w / 2, s["at"][0])), max(z - h / 2, min(z + h / 2, s["at"][1]))
    ahead = [p for p in s["way"][s["ahead"]:] if math.dist(p[:2], s["at"]) > 2]
    s["dir"] = (ahead[0][0] - s["at"][0], ahead[0][1] - s["at"][1]) if ahead else world(*(g._dir if any(g._dir) else (0, -1)), g.yaw)
    if not live:
        s["way"] = []
    honey, rate = mac.honey_stats() if live else (None, None)
    s["honey"] = "" if honey is None else f"{report.fmt(honey)} honey" + (f" · {report.fmt(rate)}/h" if rate else "")
    return s


# ---------------------------------------------------------------- the picture (north, the mountain, is up; the hives look like hive.png)
W, S, HEAD, FOOT = 1100, 2, 84, 34  # px wide, drawn this many times bigger, the bars above and below
CORE = (-500, -340, 505, 395)  # what's always on it, in studs: Coconut, Onett and co. only when it goes there
BG, BAR, GROUND, ROAD, GOLD, TXT, DIM = (24, 16, 5), (34, 23, 7), (30, 30, 14), (52, 48, 24), (255, 196, 40), (230, 215, 180), (150, 130, 95)
FLOWER = ((214, 66, 58), (72, 118, 232), (236, 232, 216))  # red, blue, white
CANNONS = {"Red": (*meteor.CANNON, FLOWER[0]), "Yellow": (*chain.POINTS["yellow cannon"], (240, 200, 50)), "Blue": (*chain.POINTS["blue cannon"], FLOWER[1])}


def mix(a, b, f):
    return tuple(int(v * (1 - f) + w * f) for v, w in zip(a, b))


class View:
    def __init__(self, box):
        self.box, self.k = box, W * S / (box[2] - box[0])
        self.size = W * S, int((box[3] - box[1]) * self.k) + (HEAD + FOOT) * S

    def __call__(self, x, z):
        return (x - self.box[0]) * self.k, (z - self.box[1]) * self.k + HEAD * S


def beside(d, taken, x, y, text, font, gap):
    """(box, where to write it) for a text beside a point, where nothing else is; None: no room."""
    w, h = d.im.size
    for dx, dy, anchor in ((0, gap, "mt"), (gap, 0, "lm"), (-gap, 0, "rm"), (0, -gap, "mb")):
        at = dict(xy=(x + dx, y + dy), text=text, font=font, anchor=anchor)
        b = d.textbbox(**at)
        b = b[0] - 4 * S, b[1] - 3 * S, b[2] + 4 * S, b[3] + 3 * S
        if b[0] > 0 and b[2] < w and b[1] > HEAD * S and b[3] < h - FOOT * S and not any(
                b[0] < t[2] and t[0] < b[2] and b[1] < t[3] and t[1] < b[3] for t in taken):
            taken.append(b)
            return b, at
    return None


@functools.lru_cache(4)
def base(box, slot):
    """Everything that stands still: the picture, its texts (they go over the way), what's taken, {place: its text's box}."""
    v = View(box)
    img = Image.new("RGB", v.size, GROUND)
    words = Image.new("RGBA", v.size)
    d, w_, taken, names, rnd = ImageDraw.Draw(img), ImageDraw.Draw(words), [], {}, random.Random(7)
    for link in chain.LINKS:  # the ways it knows between the fields
        if not link.get("fly"):
            p = [v(*q[:2]) for q in (chain._spot(link["a"]), *link.get("pts", ()), chain._spot(link["b"]))]
            d.line(p, fill=ROAD, width=9 * S, joint="curve")
            for x, y in p:
                d.ellipse([x - 4.5 * S, y - 4.5 * S, x + 4.5 * S, y + 4.5 * S], fill=ROAD)
    for f, (x, z, w, h) in sorted(chain.FIELDS.items(), key=lambda f: f[1][1]):
        share = chain.FLOWERS.get(f, (0, 0, 1))
        colour = tuple(int(sum(s * c[i] for s, c in zip(share, FLOWER)) / sum(share)) for i in range(3))
        (x0, y0), (x1, y1), ground = v(x - w / 2, z - h / 2), v(x + w / 2, z + h / 2), mix((38, 62, 24), colour, 0.22)
        d.rounded_rectangle([x0, y0, x1, y1], 7 * S, fill=ground, outline=mix(ground, colour, 0.75), width=2 * S)
        step, r = 6.5 * v.k, 1.5 * v.k
        for i in range(1, int((x1 - x0) / step)):
            for j in range(1, int((y1 - y0) / step)):
                cx, cy, c = x0 + (i + 0.25) * step, y0 + (j + 0.25) * step, rnd.choices(FLOWER, share)[0]
                d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=mix(ground, c, 0.5))
        size = 20 * S
        while d.textlength(f, misc._font(size, True)) > (x1 - x0) * 0.88:
            size -= 1
        at = dict(xy=((x0 + x1) / 2, y0 + 17 * S), text=f, font=misc._font(size, True), anchor="mm")
        taken.append(d.textbbox(**at))
        w_.text(**at, fill=(255, 255, 255), stroke_width=3 * S, stroke_fill=BG)
    for n in range(1, 7):  # the hives, numbered like in the settings
        x, y = v(PAD[0] + SLOT_GAP * 4 * (n - 1), PAD[1] + 36)
        r, mine = 15 * v.k, n == slot
        d.polygon([(x + r * math.cos(math.radians(a)), y + r * math.sin(math.radians(a))) for a in range(0, 360, 60)],
                  fill=(214, 162, 42) if mine else (70, 52, 18), outline=GOLD if mine else (110, 84, 34), width=2 * S)
        d.text((x, y), str(n), fill=(40, 26, 6) if mine else DIM, font=misc._font(13 * S, True), anchor="mm")
        taken.append((x - r, y - r, x + r, y + r))
    taken.append((*v(-232, 325), *v(0, 352)))  # every trip sets off along here
    spots = []
    for place, (x, z, *_) in chain.PLACES.items():
        (px, py), kind = v(x, z), place.partition(":")[0]
        if kind in ("field", "planter", "cannon", "by hive 1") or not (0 < px < v.size[0] and HEAD * S < py < v.size[1] - FOOT * S):
            continue
        r, colour = (5 * S, GOLD) if kind == "giver" else (3 * S, (150, 160, 150))
        d.ellipse([px - r, py - r, px + r, py + r], fill=colour, outline=BG, width=S)
        spots.append((kind != "giver", px, py, r, colour, place))
        taken.append((px - r, py - r, px + r, py + r))
    for n, (x, z, colour) in CANNONS.items():
        x, y = v(x, z)
        d.ellipse([x - 8 * S, y - 8 * S, x + 8 * S, y + 8 * S], fill=BG, outline=colour, width=3 * S)
        d.ellipse([x - 3 * S, y - 3 * S, x + 3 * S, y + 3 * S], fill=colour)
        taken.append((x - 8 * S, y - 8 * S, x + 8 * S, y + 8 * S))
        spots.append((-1, x, y, 8 * S, colour, f":{n} Cannon"))
    for kind, x, y, r, colour, place in sorted(spots):
        text = name(place).removeprefix("Gifted ")
        if kind < 1 and (got := beside(d, taken, x, y, text, misc._font(13 * S, True), r + 5 * S)):  # (machines and shops: only dots)
            w_.text(**got[1], fill=mix(colour, TXT, 0.5), stroke_width=2 * S, stroke_fill=BG)
            names[place] = got[0]
    for box in ([0, 0, v.size[0], HEAD * S], [0, v.size[1] - FOOT * S, *v.size]):
        d.rectangle(box, fill=BAR)
    return img, words, taken, names


def line(d, p, fill, width, dashed=False):
    if not dashed:
        d.line(p, fill=fill, width=width)
        for x, y in p:
            d.ellipse([x - width / 2, y - width / 2, x + width / 2, y + width / 2], fill=fill)
        return
    (x, y), (u, w) = p
    far = math.hypot(u - x, w - y)
    for a in range(0, int(far), 16 * S):
        b = min(far, a + 9 * S)
        line(d, [(x + (u - x) * a / far, y + (w - y) * a / far), (x + (u - x) * b / far, y + (w - y) * b / far)], fill, width)


def draw(s, now=None):
    """The picture of a scene(), as a PNG."""
    goal = s["goal"]
    end = (PAD[0] + SLOT_GAP * 4 * (s["slot"] - 1), PAD[1]) if goal == "hive" else chain.PLACES[goal][:2] if goal in chain.PLACES else None
    pts = [p[:2] for p in s["way"]] + [p for p in (s["at"], end) if p]
    sides = [f([c, *(p[i] + m for p in pts)]) for c, i, f, m in zip(CORE, (0, 1, 0, 1), (min, min, max, max), (-45, -45, 45, 45))]
    for x, z, w, h in chain.FIELDS.values():  # (no field cut in half)
        if x + w / 2 > sides[0] and x - w / 2 < sides[2] and z + h / 2 > sides[1] and z - h / 2 < sides[3]:
            sides = [f(c, e) for f, c, e in zip((min, min, max, max), sides, (x - w / 2 - 9, z - h / 2 - 9, x + w / 2 + 9, z + h / 2 + 9))]
    v = View(tuple(math.floor(c / 20) * 20 if i < 2 else math.ceil(c / 20) * 20 for i, c in enumerate(sides)))
    still, words, taken, names = base(v.box, s["slot"])
    img, taken = still.copy(), list(taken)
    d = ImageDraw.Draw(img)
    if s["way"] and s["at"]:
        n, here = s["ahead"], (*s["at"], bool(s["way"][n][2]) if (n := s["ahead"]) < len(s["way"]) else False)
        for part, colour, wide in (([*s["way"][:n], here], (118, 98, 48), 3), ([here, *s["way"][n:]], GOLD, 5)):
            stretches = [([v(*p[:2]), v(*q[:2])], q[2]) for p, q in zip(part, part[1:]) if math.dist(p[:2], q[:2]) > 1]
            for w, fill in ((wide + 4, BG), (wide, colour)):
                for p, fly in stretches:
                    if not fly or fill == colour:
                        line(d, p, fill, w * S, fly)
    if end:
        x, y = v(*end)
        field = goal.startswith("field:")  # (its frame lights up and it has its name on it already)
        if field:
            fx, fz, w, h = chain.FIELDS[goal[6:]]
            d.rounded_rectangle([*v(fx - w / 2, fz - h / 2), *v(fx + w / 2, fz + h / 2)], 7 * S, outline=GOLD, width=4 * S)
        for r, fill in ((10, BG), (8, GOLD), (4, BG)) if field else ((14, BG), (12, GOLD), (8, BG), (4, GOLD)):
            d.ellipse([x - r * S, y - r * S, x + r * S, y + r * S], fill=fill)
    small = names.get(goal)
    if small and end:  # its name comes bigger: the small one goes
        words = words.copy()
        words.paste((0, 0, 0, 0), tuple(int(c) for c in small))
        taken.remove(small)
    img.paste(words, mask=words)
    if end and not field:
        text, font = name(goal), misc._font(16 * S, True)
        taken.append((x - 14 * S, y - 14 * S, x + 14 * S, y + 14 * S))
        if s["at"]:
            px, py = v(*s["at"])
            taken.append((px - 24 * S, py - 24 * S, px + 24 * S, py + 24 * S))
        at = (beside(d, taken, x, y, text, font, 19 * S) or beside(d, [], x, y, text, font, 19 * S) or (0, None))[1]
        if at:
            b = d.textbbox(**at)
            d.rounded_rectangle([b[0] - 7 * S, b[1] - 5 * S, b[2] + 7 * S, b[3] + 5 * S], 6 * S, fill=BG, outline=GOLD, width=S)
            d.text(**at, fill=GOLD)
    if s["at"]:
        x, y = v(*s["at"])
        a, known = math.atan2(s["dir"][1], s["dir"][0]), s["known"]
        spot = lambda turn, r: (x + r * S * math.cos(a + turn), y + r * S * math.sin(a + turn))
        glow = Image.new("L", (64 * S, 64 * S), 0)
        ImageDraw.Draw(glow).ellipse([0, 0, 64 * S - 1, 64 * S - 1], fill=50 if known else 25)
        img.paste((255, 255, 255), (int(x - 32 * S), int(y - 32 * S)), glow)
        body, rim = ((226, 60, 44), (255, 255, 255)) if known else ((92, 84, 70), (170, 160, 140))
        if known:
            d.polygon([spot(0, 29), spot(0.75, 15), spot(-0.75, 15)], fill=rim, outline=BG, width=S)
        for r, fill in ((17, BG), (15, rim), (11, body)):
            d.ellipse([x - r * S, y - r * S, x + r * S, y + r * S], fill=fill)
        if not known:
            d.text((x, y), "?", fill=rim, font=misc._font(15 * S, True), anchor="mm")
    how = "I don't know where it is yet: I will after its first reset" if not s["at"] else \
        s["how"] if s["known"] else "The last place I know it was"
    going = f"To {name(goal).replace('Your', 'your')}" if goal and s["known"] else ""
    big, mid, small = (misc._font(n * S, True) for n in (28, 18, 15))
    right = d.textlength(s["honey"], mid)
    head = s["status"] if s["state"] == "running" else "Paused · " + s["status"] if s["state"] == "paused" else "The macro is stopped"
    while d.textlength(head, big) > (W - 40) * S:
        head = head[:-2].rstrip("… ") + "…"
    d.text((20 * S, 28 * S), head, fill=GOLD if s["state"] == "running" else TXT, font=big, anchor="lm")
    d.text((20 * S, 62 * S), " · ".join(t for t in (going, how) if t), fill=TXT if s["known"] else DIM, font=mid, anchor="lm")
    d.text((W * S - 20 * S, 62 * S), s["honey"], fill=GOLD, font=mid, anchor="rm")
    y = v.size[1] - FOOT * S / 2
    d.text((20 * S, y), now or time.strftime("%H:%M:%S"), fill=TXT, font=small, anchor="lm")
    d.text((W * S - 20 * S, y), "Hive Mind", fill=DIM, font=small, anchor="rm")
    out = io.BytesIO()
    img.reduce(S).save(out, "PNG")
    return out.getvalue()


# ---------------------------------------------------------------- the message
def command(bot, arg):
    """?map, ?map off. (None as the title: no other answer, the map is it.)"""
    old = getattr(bot, "map", None)
    if arg.lower() in ("off", "stop"):
        if not old or old.is_set():
            return "No map is on", "`?map` sends one.", "info", None
        old.set()
        return "Map stopped", "", "ok", None
    if old:
        old.new = True
        old.set()
    bot.map = off = threading.Event()
    off.thread = threading.Thread(target=live, args=(bot, off), daemon=True)
    off.thread.start()
    return None, "", "info", None


def bye(bot):
    """Hive Mind is closing: the last change says so."""
    off = getattr(bot, "map", None)
    if off and not off.is_set():
        off.set()
        off.thread.join(3)


def live(bot, off):
    """One message, sent once and then changed whenever the map did, until `off` is set or LAST seconds are over."""
    from .autoplay import _who
    chan, msg, shown, end = bot._cfg()[1], None, None, time.time() + LAST
    title, wait = "Map" + _who(bot.app), 0.0
    while True:
        over = off.is_set() or time.time() >= end
        if over:
            end = min(end, time.time())
        try:
            if over and (not msg or getattr(off, "new", False)):  # another ?map took over: this one goes
                return msg and bot.panel.drop([chan, msg])
            s = scene(bot.app.macro)
            look = json.dumps(dict(s, at=s["at"] and [round(c / 2) for c in s["at"]], dir=[round(c / 9) for c in s["dir"]], way=len(s["way"])))
            if look != shown or over:
                text = "Stopped updating. Send `?map` again for a new one." if over else \
                    f"Updates by itself until {time.strftime('%H:%M', time.localtime(end))}. `?map off` stops it."
                png = draw(s)
                body = {"embeds": [discord._embed(title, text, "warn" if over else "info", png)],
                        "attachments": [{"id": 0, "filename": "screen.png"}]}  # (only the new picture: the old one goes)
                got = discord._request(f"{discord.API}/channels/{chan}/messages" + (f"/{msg}" if msg else ""), body, png,
                                       {"Authorization": f"Bot {bot._cfg()[0]}"}, "PATCH" if msg else "POST")
                msg, shown, wait = msg or got["id"], look, 0.0
            if over:
                return
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):  # the message was deleted, or it may not write there
                return
            try:
                wait = float(json.loads(e.read()).get("retry_after", 5)) + 0.5
            except Exception:
                wait = 5.0
        except Exception as e:
            if not msg and not isinstance(e, OSError):
                bot.post(chan, "Map failed", str(e), "err")
                return
            wait = 5.0
        if over and time.time() > end + 60:
            return
        (time.sleep if over else off.wait)(max(EVERY, wait))
