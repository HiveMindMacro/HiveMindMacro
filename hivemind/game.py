"""Bee Swarm actions: reset, travel, gather, convert. Coordinates are relative to the Roblox client area."""
import time
from collections import Counter

import numpy as np

from . import vision as V
from . import win

# ------------------------------------------------------------------ paths
# One step per line (all distances in tiles, 1 tile = 4 studs, all speed-compensated):
#   w <tiles> <keys...>   hold keys, walk, release            go <tiles>      walk with whatever is held
#   down <keys...>        press and keep holding              up <keys...>    release
#   rot <l|r> <n>         rotate camera                       jump [seconds]  tap space (held that long)
#   glide                 Natro's {space 2}: double space in one go (opens the glider without delay)
#   seek <n> <key> <word> walk up to n tiles, stopping as soon as an E prompt naming <word> shows
#   tap <key>             press a key                         wait <seconds>  plain wait (not distance)
#   ramp                  hive pad -> ramp for your hive slot
#   cannon                ramp, then up to the red cannon (stops when its E prompt shows)
# Prefixes: "slot3:" / "!slot3:" run only when the hive slot is / isn't 3;
#           "bees<12:" / "bees>=12:" depend on Settings > Hive > Bee count.
# Routes taken from Natro Macro's paths (GPL-3.0); see NOTICE.md.
# Last stretch to the hive: from the back wall, walk along it to the red-cannon (ramp) end, then
# find_hive_slot() works left along the row until the Make Honey prompt shows.
# Off the back wall, along the row to the red-cannon end, then find_hive_slot() takes over. Natro steps off
# only 1.5 tiles, but hive stands with skins stick out further and catch you on their side: step out 3.
HOME = "w 3 s\nw 35 d\nw 1.2 s"
SLOT_GAP = 9.2  # tiles between neighbouring hive pads. Facing the hives, slot 1 is on the right (by the ramp).
_RED_SIDE = "ramp\nw 67.5 s a\nrot r 4\nw 31 w\nw 7.8 a\nw 10 s\nw 5 d\nw 1.5 w\nw 60 a"  # shared start
_COCONUT = ("ramp\ndown space d\nwait 0.1\nup space\ngo 2\ndown w\ngo 1.8\nup w\ngo 30\nup d\njump 0.3\n"
            "w 4 d\nw 5 w\nw 3 d\njump 0.3\nw 6 w\nw 2 a w\nw 8 w\ndown w d\ngo 11\ndown space\nup d\n"
            "wait 0.2\nup space\nwait 1.1\njump 0.2\ngo 18")
_YELLOW_CANNON = ("bees<12: w 12 w\nbees<12: w 8 d\nbees<12: rot r 2\nbees<12: down w space\nbees<12: wait 0.2\n"
                  "bees<12: up space w\nbees<12: w 30 w\nbees<12: w 3 s\nbees<12: rot l 2\nbees<12: w 30 w\n"
                  "bees<12: w 4.5 s\nbees<12: w 40.5 d\nbees<12: w 40.5 w\nbees<12: w 34.5 d\nbees<12: w 27 w\n"
                  "bees>=12: jump 0.05\nbees>=12: w 4 d\nbees>=12: wait 1.1\nbees>=12: fire yellow\nbees>=12: wait 3\n"
                  "bees>=12: w 34 w")
TO_FIELD = {
    "Sunflower": "ramp\nw 9 s\nw 6.75 s d\nrot r 2\nw 29 d",
    "Dandelion": "ramp\nw 39 s a\nw 14 a\nrot l 2",
    "Mushroom": "ramp\nw 36 s a\nrot r 4\nw 31.5 w",
    "Blue Flower": "ramp\nw 86.875 s a\nw 28 a\nrot l 2",
    "Clover": "ramp\nw 44.75 s a\nw 52.5 a\nw 2.8 s d\nw 7.7 s\nw 20.5 a\nw 5.5 w",
    "Bamboo": "ramp\nw 67.5 s a\nrot r 4\nw 23.5 w\nw 31.5 w d\nw 10 d\nrot r 2",
    "Spider": "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 13 a w",
    "Strawberry": "ramp\nw 67.5 s a\nrot r 4\nw 31 w\nw 7 w a\nw 33.25 a\nw 6.75 w a\nrot l 2",
    # Natro: "w 18 d" up the first part of the blue ramp; it turned onto the second part too early and
    # fell back into Bamboo (frames 2026-12-06), so the first part is walked a bit further.
    "Pineapple": "ramp\nw 67.5 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 20.5 d\nw 6 w\nrot l 2\nw 65.5 w\nw 1.5 d",
    "Stump": "ramp\nw 67.5 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 20.5 d\nw 6 w\nrot l 2\nw 43 w\nw 30 w d\nw 24 d\nw 10 s\nrot r 2",
    "Cactus": _RED_SIDE + "\nw 49.5 w\nrot r 4\nw 13.5 a",
    "Pine Tree": _RED_SIDE + "\nw 3.75 d\nw 38 w\nw 33 a w",
    "Pumpkin": _RED_SIDE + "\nw 3.75 d\nw 38 w\nw 18 d w\nw 10 w",
    "Rose": _RED_SIDE + "\nw 3.75 d\nw 38 w\nrot l 4\nw 14 d\nw 15 w a\nw 1 s\nwait 0.2\nw 16 d\nw 49 w\nrot r 2",
    "Mountain Top": _RED_SIDE + "\nw 3.75 d\nw 85 w\nw 45 d\nw 50 s\nw 60 d\nw 15.75 w a\nw 13.5 w\nrot r 4",
    "Coconut": _COCONUT + "\nup w\nw 13.5 a",
    "Pepper": _COCONUT + "\njump 0.2\ngo 20\ndown d\ngo 9\njump 0.3\ngo 1\nup w\ngo 33\njump 0.3\ngo 4\nup d\nrot r 2\nw 9 w\nw 1.5 d",
}
TO_HIVE = {
    "Sunflower": "rot l 2\nw 13.5 d\nw 45 w\nw 2.25 s\nw 25 w a\nw 13.5 w\nw 3 s\nw 10 d\nw 1.2 s",
    "Dandelion": "rot r 2\nw 13.5 w\nw 42 d\nw 28 w\nw 3 s\nw 35 d\nw 1.2 s",
    "Mushroom": "w 13.5 w\nw 27 a\nrot l 4\nw 11.5 a\nw 72 w\n" + HOME,
    "Blue Flower": "w 18 d\nw 8 a\nw 65 w\nw 10 d\nw 4 s\nw 3 a\nrot r 2\nwait 0.2\ntap e\nwait 1.5\nw 5 d\nw 2 a\nw 5 s a\nw 22 a\nw 3 d\nw 8 s\nw 10 a\nw 10 d\nw 5 w\nw 4 s",
    "Clover": "w 18 w\nw 36 d\nw 4.5 s\nw 50.5 d\nw 36 w\n" + HOME,
    "Bamboo": "w 15 a\nw 25 w\nw 7 d\nw 5 s\nw 15 d\nw 3 w\nw 17 d\nw 8 a\nw 8 d\nw 45 w\nw 10 d\nw 4 s\nw 3 a\nrot r 2\nwait 0.2\ntap e\nwait 1.5\nw 5 d\nw 2 a\nw 5 s a\nw 22 a\nw 3 d\nw 8 s\nw 10 a\nw 10 d\nw 5 w\nw 4 s",
    "Spider": "w 22.5 w\nw 27 a\nrot l 4\nw 64 w\nw 5.5 w d\nw 36 w\n" + HOME,
    "Strawberry": "rot l 2\nw 12 s\nw 15 s a\nw 18 a\nw 15 w\nw 6 a\nw 95 w\n" + HOME,
    "Pineapple": "w 18 w\nw 31.5 d\nw 4 a\nw 10 s\nw 4 d\nrot l 4\nw 60 w\nw 5.5 s\nw 10 d\n" + _YELLOW_CANNON + "\n" + HOME,
    "Stump": "w 40.5 d\nrot r 2\nw 22.5 d\nw 22.5 s\nw 13 d\nw 40.5 w\nw 5.5 s\nw 10 d\n" + _YELLOW_CANNON + "\n" + HOME,
    "Cactus": "w 8 s\nw 10 a s\nw 14.5 s\nw 28 a\nw 36 w\nw 3 d\nw 4 w\nw 4 a\nw 27 w\nw 2.75 w a\nw 90 w\n" + HOME,
    "Pine Tree": "w 31 w\nw 75 d\nrot l 4\nwait 0.05\nw 20 w\nw 3 w a\nw 18 w\nw 6 w d\nw 10 d\nw 2 a\ndown w\ngo 6\njump 0.2\ngo 108\nup w\n" + HOME,
    "Pumpkin": "w 9 d\nrot l 4\nw 9 s\ndown s a\nwait 2\njump 0.2\nwait 2\nup s a\nw 36 w\nw 4.5 w d\nw 4.5 w a\nw 27 w\nw 3 w a\nw 85.5 w\n" + HOME,
    "Rose": "w 12 w\nw 20 a\nw 8 d\nrot l 2\nw 35 a\nw 41 w\nw 9 a\nw 28 w\nw 8 a\nw 6 w a\nw 6 w\nw 3 s\nw 35 d\nw 1.2 s",
    "Mountain Top": "w 3 s\nw 1 a\n" * 15 + "w 36 w d\nw 100 w\nw 32 d\nw 37 w\n" + HOME,
    "Coconut": "w 20.25 d\ndown s\ngo 22.5\njump 0.05\ngo 31.5\nup s\nw 33.75 a\nw 13.5 w\nw 3 s\nw 10 d\nw 1.2 s",
    "Pepper": "w 42 d\nrot l 4\nw 45 w\nw 50 a\nw 49 w\nrot r 2\nw 13.5 w\nw 3 s\nw 10 d\nw 1.2 s",
}
# Natro's planter spots (gtp paths, walking versions): each runs into a wall or corner of the field and steps
# out from it, so planting and harvesting both end on the same spot. Pineapple/Stump keep our 20.5 fix.
TO_PLANTER = {
    "Sunflower": "ramp\nw 14 s\nrot r 1\nw 25 d\nw 15 w\nw 9 s\nrot r 1",
    # Natro steps 6 d off the far wall; in today's map that ends on the fence (not "in a field"), so go into
    # the corner and step out of it instead.
    # 4 a (+2 step-out = 6): 8 tiles left walks onto the green ledge, out of the field
    "Dandelion": "ramp\nrot r 1\nw 39 s\nrot l 3\nw 51 w\nw 10 d\nw 4 a\nw 9 s",
    "Mushroom": "ramp\nw 36 s a\nrot r 4\nw 47 w\nw 23 d\nw 3 s a",
    # + "w 4 d": Natro only steps back from the far wall, leaving the planter against the yellow side wall
    "Blue Flower": "ramp\nw 88.875 s a\nw 27 a\nwait 0.05\nrot l 2\nw 15 w\nw 20 a\nw 20 w\nw 10 s\nw 4 d",
    "Clover": "ramp\nw 44.75 s a\nw 52.5 a\nw 2.8 s d\nw 7.7 s\nw 20.5 a\nw 6.5 w\nw 20 w a\nw 3 w\nw 3 a\nw 5 d\nw 10 d w\nw 3 s",
    "Bamboo": "ramp\nw 67.5 s a\nrot r 4\nw 23.5 w\nw 31.5 w d\nw 10 d\nrot r 2\nw 30 w\nw 15 a\nw 3 w\nw 1 d\nw 3 s",
    "Spider": "ramp\nw 67.5 s a\nrot r 4\nw 37.5 w\nw 38 a w\nw 9 s d",
    "Strawberry": "ramp\nw 67.5 s a\nrot r 4\nw 31 w\nw 7 w a\nw 30.25 a\nw 35 w a\nw 3 s d",
    "Pineapple": "ramp\nw 67.5 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 20.5 d\nw 6 w\nrot l 2\nw 66 w\nw 19 w a\nw 7 s d",
    "Stump": "ramp\nw 67.5 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 20.5 d\nw 6 w\nrot l 2\nw 43 w\nw 30 w d\nw 50 d\nw 14 s a\nw 10 a\nrot r 2",
    "Cactus": _RED_SIDE + "\nw 49.5 w\nw 40 d\nw 5 s\nw 3 a",
    "Pine Tree": _RED_SIDE + "\nw 45 w\nw 3 s\nw 3 a\nw 47 a w\nrot l 2\nw 9 d\nw 9 w\nw 3 a\nw 3 s",
    "Pumpkin": _RED_SIDE + "\nw 3.75 d\nw 45 w\nw 40 d w\nw 10 d\nw 3 a\nw 3 s",
    "Rose": _RED_SIDE + "\nw 3.75 d\nw 38 w\nrot l 4\nw 14 d\nw 15 w a\nw 1 s\nwait 0.2\nw 16 d\nw 49 w\nrot l 4\nw 10 d\nw 12 d w\nw 7 s a\nrot l 2",
    "Mountain Top": _RED_SIDE + "\nw 3.75 d\nw 85 w\nw 45 d\nw 50 s\nw 60 d\nw 5 a\nw 7 w\nw 9 w a\nw 16.5 w\nrot r 4",
    "Coconut": _COCONUT + "\nup w\nw 7 a",
    "Pepper": _COCONUT + "\njump 0.2\ngo 20\ndown d\ngo 9\njump 0.3\ngo 1\nup w\ngo 33\njump 0.3\ngo 6\nup d\nrot r 2\nw 30 w d\nw 10 w\nw 10 s a\nw 4 s",
}
# Trips home that glide (user: "way faster"). Pine Tree's route jumps off the Polar Bear ledge: open the glider,
# let go of W (it flies forward by itself), it lands by the hive-row fence after ~5 s (tested 2026-12-06: 6.6 s from
# the jump to the hive wall vs 11.6 s walking), then 16 tiles (a little past the wall) to the back wall.
GLIDE_HOME = {
    "Pine Tree": TO_HIVE["Pine Tree"].replace("jump 0.2\ngo 108\nup w\n",
                                              "jump 0.2\nwait 0.3\nup w\ntap space\nwait 5\nw 16 w\n"),
}
# Cannon flights: fire, then timed steering; "tap space" twice in the air opens the glider/parachute.
_FIRE = "cannon\ndown e\nwait 0.1\nup e"
TO_FIELD_CANNON = {
    "Blue Flower": _FIRE + "\ndown a\nwait 0.675\ntap space\ntap space\nwait 2\nup a\nwait 1.25\ntap space\nrot l 2\nwait 1",
    "Bamboo": _FIRE + "\ndown a\nwait 1.25\ntap space\ntap space\nwait 1\nup a\nwait 1.2\ntap space\nrot l 2\nwait 2",
    "Cactus": "cannon\nrot r 3\ndown e w\nwait 0.1\nup e\nwait 0.967\ntap space\ntap space\nup w\nwait 2.6\ntap space\nwait 1.5\nrot l 3",
    "Clover": "cannon\nrot l 1\ndown e w\nwait 0.1\nup e\nwait 1.1\ntap space\ntap space\nup w\nwait 3.767\ntap space\nrot r 1\nwait 1.5",
    "Mountain Top": _FIRE + "\nwait 2.8\nw 6 w\nw 1 d",
    "Pine Tree": _FIRE + "\ndown d s\nwait 0.925\ntap space\ntap space\nwait 4.5\nup s\nwait 0.5\nup d\ntap space\nrot l 4\nwait 2",
    "Pineapple": _FIRE + "\ndown a\nwait 1.85\ntap space\ntap space\nwait 2.75\nup a\ndown s\nwait 1.15\nup s\ntap space\nrot r 4\nwait 2",
    "Pumpkin": _FIRE + "\ndown d s\nwait 0.95\ntap space\ntap space\nwait 2.7\nup d\nwait 0.5\nup s\nwait 0.6\ntap space\nrot l 4\nwait 1.5",
    "Rose": "cannon\nrot r 2\ndown e w\nwait 0.1\nup e\nwait 0.58\ntap space\ntap space\nup w\nwait 3.05\ntap space\nwait 2",
    "Spider": "cannon\ndown e s\nwait 0.1\nup e\nwait 1.075\ntap space\ntap space\nup s\nwait 0.3\ntap space\nrot r 4\nwait 2",
    "Strawberry": _FIRE + "\ndown d s\nwait 0.7\ntap space\ntap space\nwait 1.7\nup d s\ntap space\nrot r 2\nwait 2",
    "Stump": _FIRE + "\ndown a\nwait 1.85\ntap space\ntap space\nwait 2.75\nup a\nrot l 2\ndown w a\nwait 0.9\nup a\nwait 1.65\nup w\ntap space\nwait 1",
}
# Planter spots by cannon. Natro's own planter flights differ from the field flights we tuned and missed
# (Blue Flower landed in Bamboo, Bamboo walked into a bamboo stalk). Our field flights land where the walking
# field route ends, facing the same way, so: tuned flight + the end of Natro's walking planter route (run into
# a corner, step out), converted to start from that landing spot and camera.
_PLANTER_TAIL = {
    "Blue Flower": "w 15 w\nw 20 a\nw 20 w\nw 10 s\nw 4 d",  # 4 d: off the yellow side wall
    "Bamboo": "w 30 w\nw 15 a\nw 3 w\nw 1 d\nw 3 s",
    "Cactus": "w 30 a\nw 5 w\nw 3 d",
    "Clover": "w 1 w\nw 20 w a\nw 3 w\nw 3 a\nw 5 d\nw 10 d w\nw 3 s",
    "Mountain Top": "",
    "Pine Tree": "w 20 a w\nrot l 2\nw 9 d\nw 9 w\nw 3 a\nw 3 s",
    "Pineapple": "w 19 w a\nw 7 s d",
    "Pumpkin": "w 30 d w\nw 15 d\nw 3 a\nw 3 s",
    "Rose": "rot r 2\nw 10 d\nw 12 d w\nw 7 s a",
    "Spider": "w 30 a w\nw 9 s d",
    "Strawberry": "rot r 2\nw 30 w a\nw 3 s d",
    "Stump": "rot l 2\nw 10 w\nw 26 d\nw 14 s a\nw 10 a",
}
TO_PLANTER_CANNON = {f: TO_FIELD_CANNON[f] + ("\n" + t if t else "") for f, t in _PLANTER_TAIL.items()}
SIZE = {"XS": 0.25, "S": 0.5, "M": 1, "L": 1.5, "XL": 2}


def step_out(route, extra):
    """Natro's planter routes end by stepping a few tiles out of a wall/corner; the user wants the planter a bit
    further from the wall. Lengthen the last short step-out legs (up to two, <= 10 tiles) by `extra` tiles.
    Turns after them stay last (they'd change which way the keys go)."""
    lines = route.split("\n")
    end = len(lines)
    while end and not lines[end - 1].startswith("w "):
        end -= 1
    i, done = end - 1, 0
    while i >= 0 and done < 2 and lines[i].startswith("w "):
        parts = lines[i].split()
        if float(parts[1]) > 10:
            break
        lines[i] = " ".join(["w", f"{float(parts[1]) + extra:g}"] + parts[2:])
        i, done = i - 1, done + 1
    return "\n".join(lines)


class Stop(Exception):
    """Raised inside the macro thread when the user stops it."""


class NoRoblox(Exception):
    pass


class Broken(Exception):
    """Something the macro relies on stopped working (prompt never seen, picture no longer matches). The
    macro stops and the GUI shows the message, which says what to do."""


class Lost(Exception):
    """Gathering isn't adding pollen, so the character isn't where it should be."""


class PathFailed(Exception):
    """A route went wrong partway (e.g. its E press opened a shop instead of using a portal)."""


_FIELD_DATA = None


def field_data():
    """Natro's per-field gather defaults and field sizes (data/field_defaults.json)."""
    global _FIELD_DATA
    if _FIELD_DATA is None:
        import json
        from pathlib import Path
        _FIELD_DATA = json.loads((Path(__file__).resolve().parent / "data" / "field_defaults.json").read_text("utf-8"))
    return _FIELD_DATA


def sprinkler_legs(field, loc, dist):
    """Walk legs from the landing spot to a sprinkler spot like "Upper Left" at distance 1-10 (Natro: the
    field's length/width in ms at speed 18, times distance/10; 1 tile = 4 studs)."""
    size = field_data()["sizes"].get(field)
    if not size or not loc or loc == "Center" or not dist:
        return []
    tiles = lambda ms: 18 * ms * dist / 10 / 4000
    legs = []
    if "Upper" in loc:
        legs.append((["w"], tiles(size["len_ms"])))
    elif "Lower" in loc:
        legs.append((["s"], tiles(size["len_ms"])))
    if "Left" in loc:
        legs.append((["a"], tiles(size["wid_ms"])))
    elif "Right" in loc:
        legs.append((["d"], tiles(size["wid_ms"])))
    return legs


def pattern(name, size, width, fb, lr):
    """Yield (keys, tiles) legs. fb/lr are (towards, away) keys for forward-back and left-right."""
    s, (tfb, afb), (tlr, alr) = SIZE.get(size, 1), fb, lr
    if name == "Lines":
        for _ in range(width):
            yield from [(tfb, 11 * s), (tlr, 1), (afb, 11 * s), (tlr, 1)]
        for _ in range(width):
            yield from [(tfb, 11 * s), (alr, 1), (afb, 11 * s), (alr, 1)]
    elif name == "Squares":
        for i in range(1, width + 1):
            yield from [(tfb, 5 * s + i), (tlr, 5 * s + i), (afb, 5 * s + i), (alr, 5 * s + i)]
    elif name == "Stationary":
        yield ("", 2)
    else:  # Snake, and the fallback for patterns not ported yet
        for _ in range(width):
            yield from [(tlr, 11 * s), (tfb, 1), (alr, 11 * s), (tfb, 1)]
        for _ in range(width):
            yield from [(tlr, 11 * s), (afb, 1), (alr, 11 * s), (afb, 1)]


class Game:
    def __init__(self, ctl):
        self.ctl = ctl  # Macro: .cfg(key, default), .sleep(s), .log(text, type), .status(text)
        self.hwnd = None
        self.oy = None
        self.size = None
        self.bar_votes = Counter()  # bar height readings for this window size; the most common one wins
        self._bag_watch = None  # while gathering: the "until bag %" limit; walks then sample the bag (bag_sample)
        self._bag, self._bag_t, self._bag_full, self._bag_since = [], 0.0, None, None

    # ---------------------------------------------------------- window and screen
    def refresh(self):
        self.hwnd = win.find_roblox()
        if not self.hwnd:
            raise NoRoblox("Roblox window not found")
        self.x, self.y, self.w, self.h = win.client_rect(self.hwnd)
        if self.size != (self.w, self.h):  # resized: the bar may have moved, start the vote again
            self.size, self.oy = (self.w, self.h), None
            self.bar_votes.clear()
        return self

    def shot(self, x, y, w, h):
        return V.grab(self.x + x, self.y + y, w, h)

    def vote_bar(self):
        """Add one reading of the bar's height (the bar is see-through, so a light background can fool a
        single reading; readings from different views outvote it)."""
        y = V.bar_top(self.shot(self.w // 2 + 30, 0, 1, 140)[:, 0])
        if y is not None:
            self.bar_votes[y] += 1
            self.oy = self.bar_votes.most_common(1)[0][0]

    def offset(self):
        """Top of the Honey/Pollen bar, found by colour (no text reading, so font changes don't matter)."""
        if self.oy is None:
            for _ in range(5):
                self.vote_bar()
                self.ctl.sleep(0.05)
            if self.oy is None:
                self.oy = 21
                self.ctl.log("Could not find the Pollen bar at the top of the screen; guessing its position.", "warn")
        return self.oy

    def focus(self):
        self.refresh()
        win.activate(self.hwnd)
        win.mouse_move(self.x + 350, self.y + self.offset() + 100)

    def _pollen_row(self):
        # Row 31 below the bar's top edge: inside the Pollen box, under the digits.
        return self.shot(self.w // 2 + 40, self.offset() + 31, 260, 1)[0]

    def bar_png(self):
        """PNG of the Honey box over the Pollen box (stacked like Natro's #main pictures, so Discord shows
        them big), at 2x."""
        import numpy as np
        from PIL import Image
        oy = self.offset()
        img = self.shot(self.w // 2 - 300, max(0, oy - 2), 625, 42).astype(np.uint8)
        honey, pollen = img[:, :296], img[:, 296:]
        honey = np.hstack([honey, np.repeat(honey[:, -1:], pollen.shape[1] - honey.shape[1], 1)])  # same width
        stacked = np.vstack([honey, pollen])
        im = Image.fromarray(stacked)
        return V.to_png(np.asarray(im.resize((im.width * 2, im.height * 2), Image.LANCZOS)))

    def backpack(self):
        return V.pollen_percent(self._pollen_row())

    def bag_sample(self):
        """While gathering: one bag reading a second. Full (limit - 2, as Natro) has to hold for 3 s before
        _bag_full is set (see below). (Reading the pollen numbers with OCR was tried as a check: Windows OCR doesn't
        read "9,812/129,090,000" reliably, 2026-12-07.)"""
        now = time.time()
        if self._bag_watch is None or self._bag_full or now - self._bag_t < 1:
            return
        self._bag_t = now
        b = self.backpack()
        if b is None:
            return
        self._bag = (self._bag + [b])[-4:]  # recent readings, for logs/tests
        # Owner's rule: when it reads full (limit - 2, Natro), keep gathering and check again every second for 3 s;
        # still full every time = really full, go convert. One reading under = a false flash (stepping out of the
        # field etc.), forget it.
        if b >= self._bag_watch - 2:
            if self._bag_since is None:
                self._bag_since = now
            elif now - self._bag_since >= 3:
                self._bag_full = b
        else:
            self._bag_since = None

    def pollen_px(self):
        """Filled pixels of the Pollen box (finer than %), or None."""
        f = V.pollen_fill(self._pollen_row())
        return None if f is None else f[0]

    def pollen_text(self):
        """The white digits of the pollen number as a pixel mask (not read, just compared). If it changes,
        pollen is changing: gathering, even when a big bag or instant conversion keeps the fill flat."""
        oy = self.offset()
        box = self.shot(self.w // 2 + 60, oy + 5, 220, 27)  # inside the box (bar top +4..+32), clear of its light edges
        return V.first_word(box.min(-1) >= 200)

    def honey(self):
        """Your honey, read from the top bar's Honey box with Windows OCR (None if it can't be read)."""
        from . import ocr
        # The whole top band rather than the box at offset(): a wrong bar-height guess can't shift it away.
        return ocr.bar_number(self.shot(self.w // 2 - 242, 0, 222, 80))

    def prompt_text(self):
        """What the E prompt says ("Make Honey", "Claim Hive", "Fire the Red Cannon"...), read with OCR;
        "" if there's no E prompt. The banner sits under the top bar, so the band below it is read."""
        from . import ocr
        img = self.shot(self.w // 2 - 250, 0, 500, 200)
        hit = V.find(img, "e_button", 2)
        if not hit:
            return ""
        x, y = hit
        # Lettering starts ~84px right of the key. 75px tall: long prompts wrap onto a 2nd line ("Use the Blue
        # Field" / "Booster"), which a 50px band cut off, so the booster was never recognised (2026-12-07).
        lines = ocr.read(img[max(0, y - 4):y + 75, x + 74:], scale=2)
        return " ".join(t for t, _ in lines).strip()

    def banner_text(self):
        """OCR of the prompt banner area under the top bar, E key or not. A machine on cooldown shows its
        banner in red with the time left and no E key, e.g. "Use the Wealth Clock (53:41)"."""
        from . import ocr
        img = self.shot(self.w // 2 - 300, self.offset() + 28, 600, 70)
        return " ".join(t for t, _ in ocr.read(img, scale=2)).strip()

    def prompt_is(self, *targets):
        """True if the E prompt reads like one of targets (loose match: OCR may get a letter wrong)."""
        from . import ocr
        t = self.prompt_text()
        return bool(t) and any(ocr.similar(t, x) for x in targets)

    def prompt(self):
        """Colour of the E-prompt banner under the top bar (see vision.prompt_colour), or None."""
        return V.prompt_colour(self.shot(self.w // 2 - 250, self.offset() + 30, 500, 120))

    # ---------------------------------------------------------- movement
    def keydelay(self):
        return max(0, self.ctl.cfg("settings.keyDelay", 20)) / 1000

    def tap(self, key, n=1):
        for _ in range(n):
            win.tap(key)
            self.ctl.sleep(0.05 + self.keydelay())

    def _buffs(self):
        """(Haste stacks, Bear Morph name or None), re-read from the buff icons at most 4 times a second."""
        now = time.time()
        if now - getattr(self, "_buff_t", 0) >= 0.25:
            self._buff_t = now
            try:
                row = self.shot(0, self.offset() + V.ICON_ROW, self.w // 2, V.ICON)
                self._buff = (V.haste_stacks(row), V.bear_morph(row), V.speed_buffs(row))
            except Exception:
                pass
        return getattr(self, "_buff", (0, None, set()))

    def other_speed_buffs(self):
        return self._buffs()[2]

    def haste(self):
        return self._buffs()[0]

    def bear(self):
        return self._buffs()[1]

    def speed(self):
        """Studs per second. A Bear Morph sets the player's BASE speed (normally 20) to 24, so gear bonuses still
        stack on top: +4, as in Natro dev's Walk.ahk (setting the whole speed to 24 overwalked every leg by ~50%
        while morphed, 2026-12-07). Gummy Bear Morph adds +24. Haste multiplies by 1 + 10% per stack. Always
        used, for every walk: to fields, home, and gather patterns."""
        add, mult = self._buff_effect()
        return (max(1.0, float(self.ctl.cfg("settings.moveSpeed", 28))) + add) * mult

    def _buff_effect(self):
        """(studs added to the base speed, multiplier) from the speed buffs showing now."""
        bear = self.bear()
        others = self.other_speed_buffs()
        add = 24 if bear == "Gummy" or "gummy_bear_morph" in others else 4 if bear else 0
        mult = 1 + 0.1 * self.haste()
        for name in others:
            kind, value = V.SPEED_BUFFS[name]
            if kind == "x":
                mult *= value
        return add, mult

    def unbuffed(self, shown):
        """The base speed behind a Movespeed stat read with the current buffs up (speed() backwards)."""
        add, mult = self._buff_effect()
        return round(shown / mult - add, 1)

    def _ground(self):
        """Small grey copy of the ground in front of/around the character, for spotting 'not moving'."""
        img = self.shot(0, int(self.h * 0.55), self.w, int(self.h * 0.25))
        return img[::8, ::8].mean(-1)

    def travel(self, tiles, may_skip=False):
        """Keep whatever keys are held down until `tiles` (1 tile = 4 studs) are covered, re-checking
        speed as it goes so Haste gained or lost mid-walk is accounted for.
        With may_skip (straight one-key legs only: diagonal legs slide along walls on purpose to line
        up), if the ground in view stops changing for 2.5s the character is pushed flat against a wall,
        so the rest of the leg is skipped."""
        self.moved = True  # off the hive pad since the last reset (see from_hive)
        need, done, last = tiles * 4, 0.0, time.time()
        watch = may_skip and self.ctl.cfg("settings.skipWhenBlocked", True) and tiles >= 3
        prev, still, next_look = None, 0.0, last + 0.5
        while done < need:
            v = self.speed()
            self.ctl.sleep(max(0.005, min(0.05, (need - done) / v)))
            now = time.time()
            done += v * (now - last)
            last = now
            self.bag_sample()
            # Backpack full while gathering: stop mid-pattern (Natro checks every second). Only while gathering
            # (_bag_watch set): the flag stays set after it, and checking it then cut every walk home to nothing.
            if self._bag_watch is not None and self._bag_full:
                return done / 4
            if watch and now >= next_look:
                next_look = now + 0.25
                try:
                    g = self._ground()
                except Exception:
                    g = None
                if g is not None and prev is not None and g.shape == prev.shape:
                    still = still + 0.25 if float(np.abs(g - prev).mean()) < 2.0 else 0.0
                    if still >= 2.5 and need - done > v * 0.5:
                        self.ctl.log(f"Blocked by a wall; skipped the last {(need - done) / 4:.1f} tiles of this leg", "info")
                        return tiles  # pressed against the wall: as far as this leg can go
                prev = g
        return tiles

    def walk(self, tiles, keys):
        """Walk `tiles` holding `keys`; returns the tiles actually covered (less if gathering stopped for a full
        bag partway)."""
        keys = [k for k in keys if k]
        for k in keys:
            win.key_down(k)
        try:
            return self.travel(tiles, may_skip=len(keys) == 1)
        finally:
            for k in keys:
                win.key_up(k)

    def _skip(self, line):
        """Strip a condition prefix; returns (line, run?)."""
        if not line:
            return line, False
        if ":" not in line.split()[0]:
            return line, True
        cond, rest = line.split(":", 1)
        slot = self.route_slot()
        bees = int(self.ctl.cfg("settings.beeCount", 40))
        ok = {"slot3": slot == 3, "!slot3": slot != 3}.get(cond)
        if ok is None and cond.startswith("bees<"):
            ok = bees < int(cond[5:])
        elif ok is None and cond.startswith("bees>="):
            ok = bees >= int(cond[6:])
        if ok is None:
            raise ValueError(f"Unknown path condition: {cond}")
        return rest.strip(), ok

    def route_slot(self):
        """Hive slot (Natro's numbering, the same in the GUI: facing the hives with the fields behind you,
        6 5 4 3 2 1 from left to right, 1 = the hive next to the ramp and red cannon)."""
        return max(1, min(6, int(self.ctl.cfg("settings.hiveSlot", 3))))

    def run_path(self, text):
        self.moved = True  # routes also move by held keys and jumps, not only walk legs
        slot = self.route_slot()
        held = []
        # Natro sends taps instantly ({space 2}); ours take ~0.1s each while steering keys stay held, which
        # stretches cannon flights (Pumpkin landed on the ramp). Time spent tapping comes off the next wait.
        debt = 0.0
        try:
            for line in text.splitlines():
                line, run = self._skip(line.strip())
                if not line or not run:
                    continue
                op, *a = line.split()
                if op not in ("tap", "rot", "wait", "down", "up"):
                    debt = 0.0  # walks are measured in distance, not time
                if op == "w":
                    self.walk(float(a[0]), a[1:])
                elif op == "go":
                    self.travel(float(a[0]))
                elif op == "down":
                    for k in a:
                        win.key_down(k)
                        held.append(k)
                elif op == "up":
                    for k in a:
                        win.key_up(k)
                        held = [h for h in held if h != k]
                elif op == "jump":
                    win.key_down("space")
                    try:
                        self.ctl.sleep(float(a[0]) if a else 0.1)
                    finally:
                        win.key_up("space")
                elif op == "seek":  # seek <tiles> <key> <word>: walk until a prompt or banner naming <word> shows
                    for _ in range(int(float(a[0]))):
                        # On cooldown a machine shows a red banner with no E key: that counts as arrived too.
                        text = self.prompt_text() if self.e_key() else self.banner_text()
                        if a[2] in text.lower():
                            break
                        self.walk(1, [a[1]])
                elif op == "glide":  # Natro's {space 2}: two presses back to back (the 2nd opens the glider)
                    t = time.time()
                    for _ in range(2):
                        win.tap("space", 0.02)
                        time.sleep(0.02)
                    debt += time.time() - t
                elif op == "rot":
                    t = time.time()
                    self.tap("," if a[0] == "l" else ".", int(a[1]))
                    debt += time.time() - t
                elif op == "ramp":
                    self.walk(5, ["w"])
                    self.walk(SLOT_GAP * slot - 4, ["d"])
                elif op == "cannon":
                    self.walk(5, ["w"])
                    self.walk(SLOT_GAP * slot - 4, ["d"])
                    self.goto_cannon()
                elif op == "tap":
                    t = time.time()
                    self.tap(a[0])
                    debt += time.time() - t
                    if a[0] == "e":  # meant for a portal/cannon; if it opened a shop, the route is off
                        self.ctl.sleep(0.8)
                        if self.leave_shop():
                            raise PathFailed("Pressed E next to a shop instead of the portal")
                elif op == "fire":  # press E only at that cannon ("Spend 25,000 Honey to Play Memory Match" is nearby)
                    if not self.find_prompt(f"fire_{a[0]}"):
                        raise PathFailed(f"Not at the {a[0]} cannon")
                    self.tap("e")
                elif op == "wait":
                    self.ctl.sleep(max(0.0, float(a[0]) - debt))
                    debt = 0.0
                else:
                    raise ValueError(f"Unknown path step: {line}")
        finally:
            for k in held:  # never leave a key stuck down if a path ends early or is stopped
                win.key_up(k)

    def shift_locked(self):
        """True when the blue shift-lock icon is lit (bottom-left corner)."""
        return V.find(self.shot(5, self.h - 54, 50, 50), "shiftlock", 2) is not None

    def shift_lock(self, on):
        if self.shift_locked() != bool(on):
            self.tap("lshift")
            self.ctl.sleep(0.15)

    # ---------------------------------------------------------- hive
    def make_honey(self):
        """True if the blue prompt actually says "Make Honey". Cannons and shop entrances use the same blue
        E banner; their lettering scores ~0.4-0.56 against it, Make Honey scores 1.0."""
        return self.prompt_says("makehoney")

    def find_prompt(self, lettering):
        """Look for a prompt with this lettering where we stand, then in short steps right (up to 4.5
        tiles) and back left past the start (up to 4.5 tiles the other way). Never presses E."""
        for key, steps in ((None, 1), ("d", 3), ("a", 6)):
            for _ in range(steps):
                if key:
                    self.walk(1.5, [key])
                if any(self.prompt_says(lettering) or self.ctl.sleep(0.15) for _ in range(3)):
                    return True
        return False

    def prompt_says(self, lettering):
        """True if an E prompt is showing and its lettering matches templates/<lettering>.png."""
        img = self.shot(self.w // 2 - 250, self.offset() + 30, 500, 120)
        hit = V.find(img, "e_button", 2)
        if not hit:
            return False
        # The lettering starts ~84px right of and ~10px below the E key's top-left: search just there.
        x, y = hit[0] + 70, max(0, hit[1])
        crop = img[y:y + 75, x:x + 300]
        score = V.match_score(crop, lettering, 40)
        return score >= 0.8 or (score < 0.6 and self._relearn_lettering(lettering, crop, score))

    # What OCR must read in a prompt before its lettering template may be re-learned from the screen.
    LETTERING_WORDS = {"makehoney": "Make Honey", "fire_yellow": "Yellow Cannon"}

    def _relearn_lettering(self, lettering, crop, old):
        """The lettering doesn't match its template at all, but if OCR (which doesn't care about the font)
        reads the right words, the game's font changed: save the lettering on screen as the new template so
        detection keeps working. A bee flying over the text only lowers the score a little (kept >= 0.6),
        a cannon's or shop's prompt is caught by the OCR check."""
        from . import ocr
        words = self.LETTERING_WORDS.get(lettering)
        if not words or not ocr.similar(" ".join(t for t, _ in ocr.read(crop, scale=2)), words):
            return False
        # only the lettering's own height: below it a balloon's "Blessing" text or bees got saved into the
        # template once (2026-12-09), which then matched the real prompt worse
        crop = crop[:max(20, int(56 * self.h / 1009))]
        if not V.save_user_template(lettering, crop, trim=True) or V.match_score(crop, lettering, 40) < 0.8:
            return False
        msg = (f"The \"{words}\" prompt looks different (font change?). Re-learned it from the screen "
               f"(old match {old:.0%}); saved in settings/templates/{lettering}.png")
        self.ctl.log(msg, "warn")
        if hasattr(self.ctl, "notify"):
            self.ctl.notify("disconnects", "Font change detected", msg, "warn", shot=True)
        return True

    def diagnose_prompt(self):
        """Why the hive's prompt keeps failing, in words for the owner (used when the macro gives up)."""
        text = self.banner_text()
        e = V.find(self.shot(self.w // 2 - 250, self.offset() + 30, 500, 120), "e_button", 2)
        if "honey" in text.lower() and not e:
            return ("Hive Mind can read \"Make Honey\" on screen but can't find the E key next to it: the key "
                    "probably looks different after a Roblox or BSS update. Stand at your hive, then recapture "
                    "\"E button\" (AI tab > Recapture templates) and start again.")
        return ("Hive Mind went home 3 times in a row and never saw your hive's Make Honey prompt, so it stopped "
                "instead of gathering for nothing. Check the hive slot in Settings, that nothing covers the game, "
                "and that Roblox is in its normal window size."
                + (f" Text under the top bar: \"{text[:80]}\"." if text else ""))

    def at_hive(self):
        # "Make Honey" (blue, checked by its lettering), red = converting (not a shop's red "Leave Shop"),
        # info = the empty-backpack banner you only get on your own hive.
        p = self.prompt()
        return (p == "blue" and self.make_honey()) or p == "info" or (p == "red" and not self.in_shop())

    def check_layout(self):
        """Stop with an explanation if Roblox switched BSS to its mobile (touch) layout (owner, 2026-12-08)."""
        from . import scan
        if scan.mobile_layout(self.shot(0, 0, self.w, self.h)):
            raise Broken("Roblox is showing Bee Swarm's MOBILE layout (the gear and amulet circles are in the top "
                         "left instead of next to the hotbar, and menus are short). Hive Mind can't read that "
                         "layout. Get the normal PC layout back (rejoining the game usually does it), then start "
                         "again.")

    def on_pad(self):
        """Standing on your hive pad right after a respawn: Make Honey (blue, by its lettering) or the empty-backpack
        banner. Not red: at_hive() takes red as "converting", but a respawn empties the bag, and a machine or planter
        on cooldown shows a red banner too. Counting that let reset() trust a respawn that never happened (after the
        Glue Dispenser, and after the 3rd planter in Pineapple), and the next route walked from the wrong place
        (owner, 2026-12-08)."""
        p = self.prompt()
        return p == "info" or (p == "blue" and self.make_honey())

    def facing_away(self):
        """The camera is pointing away from your hive (or into a wall): straight after a respawn the camera sits
        close behind you, so facing away puts it inside the hive and the middle of the screen goes dark, or it
        shows open grass/sky. Facing the hive, the middle is the hive itself. Measured 2026-12-07 in a full
        server on all 8 directions: straight on 22% dark / 4% grass; facing away 97% dark."""
        img = self.shot(int(self.w * 0.35), self.offset() + 80, int(self.w * 0.3), int(self.h * 0.45) - self.offset() - 80).astype(int)
        r, g, b = img[..., 0], img[..., 1], img[..., 2]
        dark = (img.max(-1) < 60).mean()
        grass = ((g > r + 25) & (g > b + 25)).mean()
        return dark > 0.5 or grass > 0.45

    def line_up_camera(self):
        """After a reset: make sure the camera faces your hive, the view every walk path starts from. Like
        Natro's nm_HiveCameraDirection: first trust the view the game gives on respawn (it faces the hive);
        if that's facing away, turn 180° and check again; only then search all 8 directions.
        (The old way searched first and scored yellow, which in a full server of skinned hives picked a
        neighbour's wall 45-90° off.)"""
        self.ctl.sleep(0.4)  # let the camera settle after the respawn
        if not self.facing_away():
            return True
        self.tap(",", 4)
        self.ctl.sleep(0.4)
        if not self.facing_away():
            self.ctl.log("Camera was facing away from the hive after the reset; turned it round", "info")
            return True
        scores = self.face_hive()
        if max(scores) < 0.2:
            self.ctl.log(f"Couldn't clearly see the hive while lining up the camera {[round(s, 2) for s in scores]}", "warn")
        return False

    def face_hive(self, debug_dir=None):
        """Point the camera at your hive, which is the view every walk path starts from (it's also where
        the game leaves the camera after a reset; runs starting from it reach their fields).
        Looks in all 8 directions (45° each) and faces the most-yellow one: facing your hive fills the
        upper screen with yellow honeycomb. Straight on, hive walls fill both sides of the view; a view
        45° off shows them on one side only (and can still have more yellow overall when your own hive
        has a skin), so the score is yellow x how evenly it's spread left/right. Returns the 8 scores."""
        scores = []
        self.ctl.sleep(0.4)  # let the camera settle after a respawn before the first look
        for i in range(8):
            self.ctl.sleep(0.3 + self.keydelay())
            self.vote_bar()  # 8 different backgrounds behind the bar: a good vote on its height
            img = self.shot(0, self.offset() + 80, self.w, int(self.h * 0.55) - self.offset() - 80)
            third = img.shape[1] // 3
            left, right = V.yellow_share(img[:, :third]), V.yellow_share(img[:, -third:])
            even = min(left, right) / max(left, right, 1e-6)
            scores.append(V.yellow_share(img) * (0.5 + 0.5 * even))
            if debug_dir:
                V.Image.fromarray(img.astype("uint8")).save(f"{debug_dir}/dir{i}.png")
            self.tap(".")
        best = max(range(8), key=scores.__getitem__)
        if best:
            self.tap(".", best)
        self.ctl.sleep(0.2)
        return scores

    def _confirm_respawn(self):
        """If the "Are you sure you want to respawn?" box is still up (it ignored Enter for 11-13 s at times,
        2026-12-07), click its blue Respawn button. Found by OCR: the button's word is "Respawn" with a capital
        R, below the question (which has "respawn" in lower case)."""
        from . import ocr
        x0, y0 = self.w // 4, self.h // 4
        for _ in range(3):
            words = ocr.read(self.shot(x0, y0, self.w // 2, self.h // 2), scale=1.5, words=True)
            if not any("respawn" in t.lower() for t, _ in words):
                return
            q = [b for t, b in words if t.lower().startswith("respawn") and not t.startswith("Respawn")]
            btn = [b for t, b in words if t.startswith("Respawn") and (not q or b[1] > q[0][1] + 5)]
            if btn:
                bx, by, bw, bh = btn[0]
                self.click_at(x0 + bx + bw // 2, y0 + by + bh // 2)
                self.ctl.log("The respawn box ignored Enter; clicked its Respawn button", "info")
            else:
                win.tap("enter", 0.15)
            self.ctl.sleep(0.5)

    def reset(self):
        """Respawn on the hive pad and point the camera away from the hive, ready for any walk path."""
        for attempt in range(1, 6):
            self.ctl.status(f"Resetting character ({attempt})")
            self.focus()
            self.leave_shop()
            self.close_menus()
            self.shift_lock(False)
            for k in ("esc", "r", "enter"):
                # Enter held 0.15 s: like the chat box, the respawn box sometimes ignores a 0.05 s tap (it sat
                # open for 11 s, 2026-12-07).
                win.tap(k, 0.15 if k == "enter" else 0.05)
                self.ctl.sleep(0.25 + self.keydelay())
            self._confirm_respawn()
            # Wait for the respawn by watching the hive prompt instead of a fixed delay: it goes away
            # when the character dies (up to 4s), then comes back on the pad (up to 10s more).
            t0 = time.time()
            while time.time() - t0 < 4 and self.on_pad():
                self.ctl.sleep(0.2)
            # Back on the pad = the hive prompt seen twice in a row: after dying the screen has a red tint
            # for a few seconds that makes the (blue) prompt flicker in and out of view.
            t0, seen = time.time(), 0
            while time.time() - t0 < 10 and seen < 2:
                seen = seen + 1 if self.on_pad() else 0
                self.ctl.sleep(0.3)
            self.ctl.sleep(0.5)  # let the camera settle before lining it up
            if seen >= 2:
                # Zoom out BEFORE judging the view: zoom carries over a respawn, and zoomed all the way in (BSS's
                # closest view, after a stray mouse wheel) facing away showed plain sand, which passed as "facing
                # the hive" and the route left backwards (2026-12-07). Zoomed out, facing away puts the
                # camera inside the hive (dark), which facing_away() catches.
                self.tap("o", 10)
                self.line_up_camera()
                self.tap("o", 5)  # and end zoomed out, as Natro does
                self.moved = False
                return True
        raise RuntimeError("Not on the hive pad after 5 resets")

    def in_shop(self):
        """Inside a shop (its blue Buy/Equip panel is on screen and the Leave Shop E prompt shows)."""
        img = self.shot(self.w // 2 - 200, int(self.h * 0.76), 400, int(self.h * 0.12))
        return V.shop_panel(img) and self.e_key()

    def leave_shop(self):
        """If a walk accidentally pressed E next to a shop, press E again to leave it (as Natro does)."""
        left = False
        for _ in range(3):
            if not self.in_shop():
                break
            self.tap("e")
            self.ctl.sleep(1.2)
            left = True
        if left:
            self.ctl.log("Left a shop the character had walked into", "warn")
        return left

    def open_tab(self):
        """Index (into V.MENU_TABS) of the game menu that's open now, or None."""
        oy = self.offset()
        y = oy + V.MENU_TAB_Y
        strip = self.shot(V.MENU_STRIP_X, oy + V.MENU_STRIP_Y[0], 1, V.MENU_STRIP_Y[1] - V.MENU_STRIP_Y[0])[:, 0]
        return V.menu_vote(strip, self.shot(0, y - 22, 360, 44))  # panel colour + tab icons combined

    def open_menu(self, name):
        """Open the game menu `name` (Inventory, Quests, Bees, Badges, Settings, Shop). Its tab toggles, so
        if that menu is already open it's left open (clicking would close it); another open menu is closed
        first."""
        want = V.MENU_TABS.index(name)
        from . import stickers
        stickers.close_window(self, self.ctl)  # an open Sticker Book sits over the Inventory
        tab = self.open_tab()
        if tab == want:
            return
        if tab is not None:
            self.close_menus()
        self.click_at(V.MENU_TAB_X[want], self.offset() + V.MENU_TAB_Y)
        for _ in range(8):  # on as soon as it shows (was a fixed 0.8 s)
            if self.open_tab() == want:
                self.ctl.sleep(0.15)  # let its rows finish drawing
                return
            self.ctl.sleep(0.1)

    def close_menus(self):
        """If one of the game's menu tabs (Inventory, Quests, Bees, Badges, Settings, Shop) is open,
        click its tab to close it. Returns True if something was closed."""
        closed = self.close_bee_card()
        from . import stickers
        closed = stickers.close_window(self, self.ctl) or closed
        for attempt in range(3):
            tab = self.open_tab()
            if tab is None:
                break
            self.click_at(V.MENU_TAB_X[tab], self.offset() + V.MENU_TAB_Y)
            self.ctl.log(f"Closing the {V.MENU_TABS[tab]} menu" + (f" (try {attempt + 1})" if attempt else ""), "info")
            closed = True
        return closed

    def close_bee_card(self):
        """Clicking a bee in a hive opens its info card (red X, yellow title, stats) over the middle of the
        screen, hiding the view. Spot its X button (scores 1.0; the red cannon, also red, ~0.66) and click it."""
        top = self.offset() + 80
        for _ in range(2):
            img = self.shot(self.w // 2 - 300, top, 600, int(self.h * 0.5))
            hit = V.find(img, "beecard_x", 30)
            if not hit:
                return _ > 0
            self.click_at(self.w // 2 - 300 + hit[0] + 22, top + hit[1] + 20)
            self.ctl.log("Closed a bee info card", "info")
        return True

    def quick_click(self, x, y):
        """A fast click at client coords for repeated in-world clicks (hive cells, a bee card's X): move, a
        1 px nudge so Roblox sees the pointer arrive, click. ~0.15 s; click_at's checks and pauses took ~0.75 s
        and made the hive picture crawl."""
        win.mouse_glide(self.x + x, self.y + y)  # moves there like a hand would, so Roblox sees it arrive
        self.ctl.sleep(0.04)
        win.mouse_nudge(1, 0)
        self.ctl.sleep(0.03)
        win.click()
        self.ctl.sleep(0.05)

    def click_at(self, x, y, stay=False):
        """Click a Roblox GUI button at client coords (x, y), then park the mouse off the buttons.
        stay: the next click is on this same spot (a shop's arrow pressed again and again): leave the mouse on
        it, and when it's already there just click, with no move-off and move-back each time (owner, 2026-12-09)."""
        if stay and win.cursor_at(self.x + x, self.y + y) and not self.shift_locked():
            win.click()
            self.ctl.sleep(0.1)
            return
        held_mouse = "mouse" in win.held
        win.mouse_button(False)
        # Shift-lock pins the mouse to the screen centre, so a click can't reach the button (Natro also
        # turns shift-lock off before touching menus). Put it back afterwards if gathering had it on.
        was_locked = self.shift_locked()
        if was_locked:
            self.shift_lock(False)
        # Roblox buttons only react once they've seen the pointer arrive: move, pause, nudge, click.
        win.mouse_move(self.x + x, self.y + y)
        self.ctl.sleep(0.15)
        win.mouse_nudge(1, 0)
        self.ctl.sleep(0.05)
        win.mouse_nudge(-1, 0)
        self.ctl.sleep(0.05)
        win.click()
        self.ctl.sleep(0.1)
        if not stay:
            win.mouse_move(self.x + 350, self.y + self.offset() + 100)  # off the button: hovering lights tabs up
            self.ctl.sleep(0.4)
        if was_locked:
            self.shift_lock(True)
        if held_mouse:
            win.mouse_button(True)

    def e_key(self):
        """True when an E-key prompt is showing under the top bar (any banner colour)."""
        return V.find(self.shot(self.w // 2 - 250, self.offset() + 30, 500, 120), "e_button", 2) is not None

    def goto_cannon(self):
        """From the bottom of the ramp, hop up and walk right until the red cannon's E prompt shows,
        then back up if we ran past it (Natro's approach). Up to 3 tries, resetting in between."""
        self.moved = True
        slot = self.route_slot()
        for attempt in range(3):
            win.key_down("d")
            try:
                win.key_down("space")
                self.ctl.sleep(0.1)
                win.key_up("space")
                self.travel(2)
                self.walk(1.5, ["w"])
                t0 = time.time()
                while time.time() - t0 < 10 and not self.at_cannon():
                    self.ctl.sleep(0.05)
            finally:
                win.key_up("d")
            for _ in range(9):  # ran past it? step back left until the prompt is there
                self.ctl.sleep(0.5)
                if self.at_cannon():
                    return True
                self.walk(1.5, ["a"])
            self.ctl.log(f"Didn't reach the cannon (try {attempt + 1}); resetting", "warn")
            self.reset()
            self.walk(5, ["w"])
            self.walk(SLOT_GAP * slot - 4, ["d"])
        raise RuntimeError("Couldn't reach the red cannon after 3 tries")

    def at_cannon(self):
        """The red cannon's "Fire the Red Cannon" prompt is up. Any E prompt isn't enough: the Black Bear
        stands right by the cannon and his "Talk to Black Bear" prompt also shows there."""
        return self.e_key() and "cannon" in self.prompt_text().lower()

    def find_hive_slot(self):
        """Natro's nm_findHiveSlot, run from the red-cannon end of the hive row (where HOME leaves you):
        hold left, checking for a prompt the whole way, but only as far as your slot can be (so a miss
        stays within reach of the overshoot check). The moment any E key shows, let go and check it
        says Make Honey; if not, keep walking. Then Natro's overshoot check: wait 0.5s, look,
        otherwise step 1.5 tiles back right (up to 9 times). If that all fails, line up against the
        red-cannon end wall again and search once more."""
        for attempt in range(2):
            if attempt:
                self.ctl.log("Didn't find the hive; lining up at the red cannon end and searching again", "info")
                self.walk(1.2, ["w"])  # back to HOME's lane (3 tiles off the wall, clear of hive stands)
                self.walk(60, ["d"])  # the wall at the ramp end stops this early
                self.walk(1.2, ["s"])
            if self._sweep_left(self.route_slot() * SLOT_GAP + 4) or self._overshoot():
                return True
        return False

    def _sweep_left(self, tiles):
        if self.at_hive():
            return True
        self.moved = True
        done, last = 0.0, time.time()
        win.key_down("a")
        try:
            while done < tiles * 4:
                self.ctl.sleep(0.02)
                now = time.time()
                done += self.speed() * (now - last)
                last = now
                if self.e_key():
                    win.key_up("a")
                    self.ctl.sleep(0.3)
                    if self.at_hive():
                        return True
                    win.key_down("a")
                    last = time.time()
        finally:
            win.key_up("a")
        return False

    def _overshoot(self):
        for _ in range(9):
            self.ctl.sleep(0.5)
            if self.at_hive():
                return True
            self.walk(1.5, ["d"])
        return False

    def convert(self):
        self.leave_shop()
        self.close_menus()
        p = self.prompt()
        if p not in ("blue", "red") or not self.backpack() or not self.at_hive():
            return False
        if p == "blue":  # at_hive() above already confirmed it says Make Honey
            self.tap("e")
        self.ctl.status("Converting at hive")
        t0, zeros = time.time(), 0
        while time.time() - t0 < 300:
            self.ctl.sleep(0.5)
            zeros = zeros + 1 if self.backpack() == 0 else 0
            if zeros >= 2:  # empty on two checks in a row (was 3 checks 1s apart)
                break
        self.ctl.log(f"Converted in {int(time.time() - t0)}s", "ok")
        return True

    def empty_balloon(self, limit=600):
        """Stay at the hive while the balloon converts. With an empty backpack the prompt stays red
        ("Stop Making Honey") until the balloon is done; press E again if Make Honey comes back.
        Finished when the prompt hasn't been red for 3 checks in a row. Returns seconds spent."""
        self.ctl.status("Emptying balloon")
        t0, quiet = time.time(), 0
        while time.time() - t0 < limit:
            p = self.prompt()
            if p == "blue" and self.make_honey():
                self.tap("e")
                quiet = 0
            elif p == "red":
                quiet = 0
            else:
                quiet += 1
                if quiet >= 3:
                    break
            self.ctl.sleep(1)
        secs = int(time.time() - t0)
        self.ctl.log(f"Balloon emptied in {secs}s", "ok")
        return secs

    # ---------------------------------------------------------- field
    def goto_field(self, field):
        if field not in TO_FIELD:
            raise RuntimeError(f"No route to {field} yet. Routes exist for: {', '.join(TO_FIELD)}")
        # Cannon flights glide (double-jump in the air), so they need a Parachute or Glider.
        cannon = (self.ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and field in TO_FIELD_CANNON
                  and self.ctl.cfg("settings.glider", "Glider") != "None")
        self.from_hive()
        self.ctl.status(f"{'Cannon' if cannon else 'Walking'} to {field}")
        self.leave_shop()
        self.close_menus()
        self.shift_lock(False)
        self.run_path(TO_FIELD_CANNON[field] if cannon else TO_FIELD[field])

    def from_hive(self):
        """Field and planter routes start on your hive pad: if the character has walked anywhere since the last
        reset, reset first. The main loop resets, then runs the extras (Glue, planters, ...), each resetting at
        its start, so the last one left you where it ended and the field route ran from there (owner,
        2026-12-08: after the Glue Dispenser, and after the 3rd planter in Pineapple)."""
        if getattr(self, "moved", True):
            self.reset()

    def goto_planter(self, field):
        """Go to Natro's planter spot in a field: by cannon when that's your move method and Natro has a cannon
        version, else walking. Both end by walking into a wall/corner, so planting and harvesting match."""
        cannon = (self.ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and field in TO_PLANTER_CANNON
                  and self.ctl.cfg("settings.glider", "Glider") != "None")
        self.from_hive()
        self.ctl.status(f"{'Cannon' if cannon else 'Walking'} to the planter spot in {field}")
        self.leave_shop()
        self.close_menus()
        self.shift_lock(False)
        route = TO_PLANTER_CANNON[field] if cannon else TO_PLANTER[field]
        self.run_path(step_out(route, self.ctl.cfg("planters.stepOut", 2)))

    def walk_home(self, field):
        self.ctl.status("Walking back to hive")
        self.shift_lock(False)
        route = TO_HIVE[field]
        if self.ctl.cfg("settings.glider", "Glider") != "None" and field in GLIDE_HOME:
            route = GLIDE_HOME[field]
        try:
            self.run_path(route)
        except PathFailed as e:
            self.ctl.log(f"{e}; giving up on this trip home", "warn")
            return False
        if self.leave_shop():  # ended up in a shop anyway: this trip is lost
            return False
        return self.at_hive() or self.find_hive_slot()

    def _walk_back(self, done):
        """Undo the part of a pattern loop walked so far: the same steps in reverse order, each with the opposite
        keys and each camera turn undone, so it ends where the loop began (exact by construction; adding the legs
        up as vectors could come out mirrored when the camera turns inside the loop, like Kettle's)."""
        self._bag_watch = None  # these walks must not stop for the (full) bag
        opposite = {"w": "s", "s": "w", "a": "d", "d": "a"}
        for op in reversed(done):
            if op[0] == "rot":
                self.tap("," if op[1] > 0 else ".", abs(op[1]))
            elif op[0] == "walk" and op[1] >= 0.3:
                self.walk(op[1], [opposite.get(k, k) for k in op[2]])

    def gather(self, slot):
        c = lambda k, d=None: self.ctl.cfg(f"gather.slot{slot}.{k}", d)
        field, pat, size = c("field"), c("pattern", "Snake"), c("size", "M")
        width, until, max_min = int(c("width", 3)), int(c("untilBag", 95)), float(c("maxMinutes", 15))
        inv_fb, inv_lr = c("invertFB"), c("invertLR")
        turns, loc, dist = int(c("cameraTurns", 0)), c("sprinkler", "Center"), float(c("sprinklerDist", 0) or 0)
        shift = c("shiftLock", True)
        fb = ("s", "w") if inv_fb else ("w", "s")
        lr = ("d", "a") if inv_lr else ("a", "d")
        from . import patterns
        if pat in patterns.names():
            ops = patterns.run(pat, size, width, fb, lr)
        else:
            self.ctl.log(f"No pattern file for {pat}; using Snake.", "warn")
            ops = [("walk", t, list(k)) for k, t in pattern("Snake", size, width, fb, lr)]
        to_spot = sprinkler_legs(field, loc, dist)
        if not to_spot:
            # Started in the open (no sprinkler corner): walk an unclosed pattern's leftover back so it can't wander
            # off. From a corner, Natro's patterns lean into the walls on purpose and the walls re-align them each
            # loop; walking the leftover back there pushed the player out of the field (Pine Tree -> Cactus).
            ex, ey = patterns.trace(ops)[-1]
            back = [("walk", abs(ex), ["a" if ex > 0 else "d"]), ("walk", abs(ey), ["w" if ey > 0 else "s"])]
            ops = ops + [o for o in back if o[1] >= 0.5]
        self.ctl.sleep(1)  # let the character land/settle first, or the sprinkler fails with "You must be
        # standing in a field to build a Sprinkler". Natro's order: walk to the sprinkler spot (e.g. Upper
        # Left, distance 7) with the arrival camera, place the sprinkler, THEN turn the camera for the pattern.
        for keys, tiles in to_spot:
            self.walk(tiles, keys)
        self.tap("1")
        if turns:
            self.tap("." if turns > 0 else ",", abs(turns))
        self.shift_lock(shift)
        self.ctl.status(f"Gathering · {field} · {pat} {size}×{width}")
        # what every pattern leg is timed with: too high and the legs fall short of the walls that re-align
        # patterns like Kettle (owner's alt, 2026-12-08)
        self.ctl.log(f"Gather speed {self.speed():.1f} (setting {self.ctl.cfg('settings.moveSpeed', 28)}, "
                     f"Haste x{self.haste()}, bear {self.bear() or 'none'}, "
                     f"other {', '.join(sorted(self.other_speed_buffs())) or 'none'})", "info")
        t0 = time.time()
        stall = float(self.ctl.cfg("settings.lostCheckSecs", 60) or 0)
        best, last_gain, last_text, last_check = -1, t0, None, 0.0
        win.mouse_move(self.x + 350, self.y + self.offset() + 100)
        win.mouse_button(True)
        # Like Natro, the backpack is watched every second mid-pattern (see bag_sample) and gathering stops as soon
        # as it's full. The routes home start from where a pattern loop begins, though: stopping mid-loop and
        # heading straight home went into Pumpkin (live tests 2026-12-07). Getting back to the loop's start:
        # - from a sprinkler corner (to_spot): walk into that corner again after the camera is back (below, after
        #   `finally`). Walking the loop's steps backwards can't work there: patterns like Kettle lean into the
        #   walls on purpose, the walls cut legs short, and replaying them in reverse overshot every time.
        # - in the open: the loop's steps replayed backwards (`done` = this loop so far, the last one as far as it
        #   got), which is exact when nothing cut the legs short.
        self._bag_watch, self._bag, self._bag_full, self._bag_since = until, [], None, None
        done, back_to_corner = [], False
        try:
            while True:
                if self._bag_full:
                    if to_spot:
                        self._walk_back([op for op in done if op[0] == "rot"])  # camera only
                        back_to_corner = True
                    else:
                        self._walk_back(done)
                    return f"Backpack {self._bag_full}%"
                done = []
                if time.time() - t0 >= max_min * 60:
                    return f"{max_min:g} minutes up"
                stop = getattr(self.ctl, "gather_interrupt", None)
                why = stop() if callable(stop) and time.time() - t0 > 20 else None
                if why:
                    return why
                for op in ops:
                    if op[0] == "rot":
                        self.tap("." if op[1] > 0 else ",", abs(op[1]))
                        done.append(op)
                        continue
                    if op[0] == "tap":  # camera tilt (Skillet's PgUp) only changes the view: skipped
                        if op[1] in win.SC and op[1] not in ("pgup", "pgdn"):
                            self.tap(op[1], op[2])
                        continue
                    if op[0] == "wait":
                        self.ctl.sleep(op[1])
                        continue
                    done.append(("walk", self.walk(op[1], op[2]) or 0, op[2]))
                    if self._bag_full:
                        break  # the loop top returns "Backpack N%"
                    now = time.time()
                    if now - last_check < 5:
                        continue  # keep moving: the checks below cost screenshots, so run them every 5 s at most
                    last_check = now
                    self.close_menus()
                    # Lost check: in a field the pollen fill rises or the pollen number keeps changing.
                    # Neither for `stall` seconds = not gathering, so not in the field.
                    px = self.pollen_px()
                    if px is not None and px > best:
                        best, last_gain = px, now
                    text = self.pollen_text()
                    # Pollen also changes at the hive (bees unloading), so that never counts as gathering.
                    if last_text is not None and (text != last_text).sum() >= 15 and not self.at_hive():
                        last_gain = now
                    last_text = text
                    if stall and now - last_gain > stall:
                        raise Lost(f"No pollen gained in {stall:g}s, probably not in {field}")
        finally:
            self._bag_watch = None  # stop sampling: walks outside gathering never stop for the bag
            win.mouse_button(False)
            self.shift_lock(False)
            if turns:
                self.tap("," if turns > 0 else ".", abs(turns))
            if back_to_corner:  # arrival camera again: the same legs into the same corner (half again, to be sure)
                for keys, tiles in to_spot:
                    self.walk(tiles * 1.5, keys)
            # Like Natro (nm_walkFrom), head home from where the pattern loop starts (the corner).
