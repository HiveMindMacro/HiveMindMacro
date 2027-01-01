"""Things done between gathering rounds when they're due: collectibles (free dispensers and machines),
bug runs, quests and planters. Each has a cooldown kept in settings/timers.json so restarts remember them.

Collectible paths are Natro Macro's (GPL-3.0, see NOTICE.md), in our path language. Natro -> ours:
nm_Walk(n, K1, K2) = "w n k1 k2"; Walk(n) with keys already down = "go n"; {key down}/{key up} = down/up;
HyperSleep(ms) = wait; {space 2} = two taps; RotLeft/RotRight n = "rot l/r n"."""
import itertools
import json
import re
import time
from pathlib import Path

import numpy as np

from . import ocr

TIMERS = None  # a file to use instead of the profile's (tests)

# Never press E on a prompt that costs something (user: free things only).
PAID_WORDS = ("spend", "buy", "purchase", "cost", "ticket", "pay ", "donate", "trade")


def _file():
    """This profile's timers: each profile is its own account, and one shared file made the second account skip what
    the first had collected. The old shared one goes to the profile in use."""
    if TIMERS:
        return TIMERS
    from . import scan
    f, old = scan.folder() / "timers.json", scan.SETTINGS / "timers.json"
    if old.exists() and not f.exists():
        old.replace(f)
    return f


def _load():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def last(name):
    return float(_load().get(name, 0))


def mark(name, when=None):
    t = _load()
    t[name] = when if when is not None else time.time()
    _file().write_text(json.dumps(t, indent=1), encoding="utf-8")


def due(name, cooldown):
    return time.time() - last(name) >= cooldown


# ------------------------------------------------------------------ collectibles
def _honeydis(slot):
    # Natro: w 1 w, 9.2*(7-HiveSlot)+10 a, w 2 s d, w 2 s. Away from the hives' wall first: along it you go up the snow steps of the
    # Beesmas tree and end behind the dispenser (2026-12-31)
    return f"w 4 s\nw {9.2 * (7 - slot) + 10:.2f} a\nw 1 w\nw 2 d\nwait 0.4\nseek 5 d dispenser"  # (a: until the shop's wall)


def _snowmachine(slot):
    start = {2: "ramp\nw 41 s a\nw 48 a", 3: "w 36 s a\nw 22 a", 4: "w 9 a\nw 23 s\nw 30 a",
             5: "w 23 s\nw 30 a", 6: "w 8 d\nw 23 s\nw 30 a"}.get(slot, "ramp\nw 41 a s\nw 48 a")
    return (start + "\nw 10 w\nw 1 d\nw 6 s\nwait 0.8\ndown space a\nwait 0.25\nup space\ngo 17\nup a\nwait 0.8\n"
            "down space a\nwait 0.25\nup space\ngo 40\nup a\nw 8 w\nwait 0.25\ndown space a\nwait 0.15\nup space\n"
            "go 15\nup a\nw 16.5 s\nrot l 4\ndown w\nwait 0.15\ndown space\nwait 0.3\nup space\nwait 0.3\n"
            "down space\nwait 0.5\nup space\nwait 0.5\ngo 9\nup w\nrot l 2\nw 3 w")


_FIRE = "cannon\ndown e\nwait 0.1\nup e"
_BLUE_BOOST_END = "jump 0.1\nw 6 w\nw 5 d\nw 9 d s\nw 4 d\nw 2 a\nw 21 s\nw 3.4 w a\nw 16 a\nwait 0.4\nseek 2 s boost\nseek 14 a boost\nseek 4 s boost\nseek 14 a boost"
# inside Blue HQ; the seeks: 11 of 13 misses ended against the wall of the way down, a step short of its room (pictures
# 12-25..28); the second pair: 4 tiles short on purpose missed without it and arrived with it (2026-12-30)
_MEGA_END = "w 1 s\nwait 0.2\nw 14 d\ndoor\nw 11 d\nwait 0.2\nrot r 2\nwait 0.2\nw 15 w\nw 1 w d\nw 7 w\nw 4 s\nw 3 a\nwait 1"  # in the badge shop
_RAMP_JUMP ="ramp\ndown d\nhop\ngo 30"  # up onto the ramp ledge

# name: (label, cooldown s, words the E prompt should contain, path or path(route_slot))
COLLECT = {
    "clock": ("Wealth Clock", 3600, ("clock",),
              "ramp\nw 44.75 s a\nw 28 a\nw 10 s\nw 6 a\nw 12 s a\nwait 0.5\nw 1.5 d\nw 12.2 w\nw 14 a\nw 1.5 d s\n"
              "w 15 s\nw 7.5 a\nwait 0.5\nw 1.75 d\nw 4 w\nw 22.5 a\nrot l 2\nw 40 w\nw 1 s\nw 20 d\nw 5 w\nw 16 a\n"
              "w 15 w"),
    "honeydis": ("Honey Dispenser", 3600, ("dispenser", "honey"), _honeydis),
    "treatdis": ("Treat Dispenser", 3600, ("dispenser", "treat"),
                 "ramp\nw 67.5 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 16 d\ndown w\nwait 0.2\n"
                 "down space\nwait 0.1\nup space\nwait 0.8\nup w\nrot l 2\nw 29.25 w\nw 17 w a\nw 3 w"),
    "blueberrydis": ("Blueberry Dispenser", 14400, ("dispenser", "blueberr"),
                     "ramp\nw 88.875 s a\nw 27 a\nwait 0.05\nrot l 2\nwait 0.05\nw 30 w\nw 11.5 w d\nw 2 d"),
    "strawberrydis": ("Strawberry Dispenser", 14400, ("dispenser", "strawberr"),
                      "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 20.25 a\nrot r 4\n"
                      "w 60.75 w\nrot r 2\nw 9 s\nw 15.75 s d\nw 30 a\nw 36 w\nw 28 a\nw 5 d\nw 3.5 s\nw 23.5 a\n"
                      "w 3 s\nw 10 d\nw 3 a\nw 8 s"),
    "coconutdis": ("Coconut Dispenser", 14400, ("dispenser", "coconut"),
                   _RAMP_JUMP + "\nup d\ndown space\nwait 0.3\nup space\nw 4 d\nw 5 w\nw 3 d\ndown space\nwait 0.3\n"
                   "up space\nw 6 w\nw 2 a w\nw 8 w\ndown w d\ngo 11\ndown space\nup d\nwait 0.2\nup space\nwait 1.1\n"
                   "down space\nwait 0.2\nup space\nup w\nw 4 w\nrot l 1\nw 30 w\nwait 0.1\nrot r 1\nw 15.7 a\nw 8 w"),
    "royaljellydis": ("Royal Jelly Dispenser", 79200, ("dispenser", "royal", "jelly"),
                      # Natro walks 13 at the end. The landing varies (outside the star arch, or right at the
                      # dispenser where 13 walked past it, 2026-12-07): walk up to 13 until its prompt shows.
                      "cannon\ndown e\nwait 0.1\nup e\ndown a\nwait 0.75\nglide\nwait 2.25\ndown w\n"
                      "wait 1\nup a\nwait 1\nup w\nwait 2\nseek 13 w royal"),
    "robopass": ("Robo Pass Dispenser", 79200, ("robo", "pass", "dispenser"),
                 "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 3.375 a\nw 36 w\n"
                 "w 54 d\nw 54 s\nw 58.5 d\nw 3 a\nw 57 w\nw 16 a\nw 3 w\nw 8 a\nw 2 d\nw 13 w\nrot l 2\nw 1.5 w\n"
                 "jump 0.1\nw 8.5 w\nw 3 a\nw 20 w\nwait 0.5"),
    "antpass": ("Ant Pass Dispenser", 7200, ("ant", "pass", "dispenser"),
                "w 3 w\nw 52 a\nw 3 w\ndown w space\nwait 0.3\nup space\nw 5 d\ndown space\nwait 0.3\nup space w\n"
                "wait 0.5\nw 2 w\nw 15 d\nw 6 w d\nw 7 w\nw 5 s a\nw 23 w\nw 12 a\nw 8 a w\nw 10 w\nw 5 d\n"
                "w 25 w d\nw 25 a\nw 17 s"),
    "gluedis": ("Glue Dispenser", 79200, ("glue", "dispenser"),
                "w 3 w\nw 52 a\nw 3 w\ndown w space\nwait 0.3\nup space\nw 5 d\ndown space\nwait 0.3\nup space w\n"
                "wait 0.5\nw 2 w\nw 15 d\nw 6 w d\nw 7 w\nw 5 s a\nw 23 w\nw 12 a\nw 8 a w\nw 10 w\nw 5 d\n"
                "w 25 w d\nw 50 a\nw 2 d\nw 40 w\nrot r 2\nw 55 w\nw 10 a\nrot r 2\nw 5.79 w d\nw 50 w\n"
                "jump 0.3\nw 6 w\njump 0.1\nw 4 w d\nrot l 4\nwait 1.5"),
    "honeystorm": ("Honeystorm", 14400, ("honeystorm", "storm"),
                   "ramp\nw 44.75 s a\nw 52.5 a\nw 2.8 s d\nw 6.7 s\nw 40.5 a\nw 5 s\nrot r 2\nwait 0.25"),
    # Beesmas (seasonal): free machines; the prompt check skips them when they aren't there.
    "stockings": ("Stockings", 3600, ("stocking",),
                  "ramp\nw 47.25 s a\nw 40.5 a\nw 8.5 s\nw 43 a\nw 13 w"),
    "wreath": ("Honey Wreath", 1800, ("wreath",),
               "ramp\ndown d\nhop\ngo 12.5\nup d\nw 2.5 s a"),
    "feast": ("Beesmas Feast", 5400, ("feast",),
              "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 3.375 a\nw 36 w\n"
              "w 60 d\nw 60 s\nw 9 a\nw 3.5 w d\nw 8.5 w\njump 0.1\nw 5 w\nwait 1"),
    "gingerbread": ("Gingerbread House", 7200, ("gingerbread",),
                    "ramp\nrot r 2\nw 4.7 d\ndown space\nw 1.5 w\nup space\nwait 0.6\nw 6 w\nrot r 2\nw 25 w\n"
                    "w 3 w d\nw 15 w\nw 2 w d\nw 12.5 w"),
    "candles": ("Beesmas Candles", 14400, ("candle",),
                _RAMP_JUMP + "\ndown space\nwait 0.3\nup space\ndown w\ngo 4\nup w\ngo 3\nup d\nrot r 2\nwait 0.2\n"
                "jump 0.1\nw 3 w\nwait 1\ndown space d\nwait 0.1\nup space\nwait 0.3\ntap space\nup d\nwait 1\n"
                "w 4 d\nw 14 w\nw 8 d\nw 5 a"),
    "lidart": ("Lid Art", 28800, ("lid", "art"),
               "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 3.375 a\nw 36 w\nw 54 d\n"
               "w 54 s\nw 58.5 d\nw 3 a\nw 57 w\nw 16 a\nw 3 w\nw 8 a\nw 3.6 d\nw 41 w\njump 0.1\nw 21 w\n"
               "jump 0.1\nw 3 w\njump 0.1\nw 3 w\nwait 0.5\nseek 7 s art\nwait 1"),
    "samovar": ("Samovar", 21600, ("samovar",),
                "ramp\nw 67.5 s a\nrot r 4\nw 45 w\nrot r 2\nw 58.5 w\nw 18 d\ndown w\nwait 0.2\ndown space\n"
                "wait 0.1\nup space\nwait 0.8\nup w\nrot l 2\nw 63 w\nrot r 2\nw 45 w\nrot l 2\nw 27 w\njump 0.1\n"
                "w 3 w\nw 10 w d\nw 8 w a\njump 0.1\nw 3.5 w a\nrot r 1\nw 3 w\njump 0.1\nw 6 w"),
    "snowmachine": ("Snow Machine", 7200, ("snow", "machine"), _snowmachine),
    # Memory Match (off unless chosen: it costs honey). Cooldowns from bssmeta.org.
    "normalmm": ("Memory Match", 7200, ("memory match",),
                 "ramp\nw 69 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 16 d\ndown w\nwait 0.2\ndown space\n"
                 "wait 0.1\nup space\nwait 0.8\nup w\nrot l 2\nw 29.25 w\nw 15 w a\nw 8 a\nw 15 w a\nw 3.5 d\n"
                 "w 11 s\nrot l 2\nwait 1"),
    "megamm": ("Mega Memory Match", 14400, ("memory match",),
               "ramp\nw 67.5 s a\nrot r 4\nw 31 w\nw 7.8 a\nw 10 s\nw 5 d\nw 1.5 w\nw 60 a\nw 3.75 d\nw 38 w\n"
               "rot l 4\nw 14 d\nw 15 w a\n" + _MEGA_END),
    "extrememm": ("Extreme Memory Match", 28800, ("memory match",),
                  _RAMP_JUMP + "\nup d\ndown space\nwait 0.3\nup space\nw 4 d\nw 5 w\nw 3 d\ndown space\nwait 0.3\n"
                  "up space\nw 6 w\nw 2 a w\nw 8 w\ndown w d\ngo 11\ndown space\nup d\nwait 0.2\nup space\nwait 1.1\n"
                  "down space\nwait 0.2\nup space\ngo 4\nagain\ngo 12\ndown space\nwait 0.2\nup space\ngo 26\nup w\ndown d\n"
                  "down space\nwait 0.2\nup space\ngo 15\nup d\nw 2 w\nwait 1"),
    "wintermm": ("Winter Memory Match", 14400, ("memory match",),  # Beesmas
                 "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 2.25 s a\nw 36 a\nrot l 2\n"
                 "down w\ndown space\nwait 0.3\nup space\nwait 0.5\nrot r 2\nwait 1\ndown space\nwait 0.3\nup space\n"
                 "go 6\nup w\nw 6 d\nw 42 w\ndown a\ngo 7\njump 0.1\ngo 7\njump 0.1\ngo 10\nup a\nw 3.75 d\nw 6 s"),
    # Field boosters (Natro gtb- paths, 45 min cooldown each; free). Walking versions here, cannon below.
    "blueboost": ("Blue Field Booster", 2700, ("booster",),
                  "ramp\nw 88.875 s a\nw 27 a\nwait 0.05\nrot l 2\nw 50 w\n" + _BLUE_BOOST_END),
    "redboost": ("Red Field Booster", 2700, ("booster",),
                 "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 20.25 a\nrot r 4\n"
                 "w 60.75 w\nrot r 2\nw 9 s\nw 15.75 s d\nw 29.7 a\nw 11.25 w\nw 13.5 a"),
    "mountainboost": ("Mountain Top Booster", 2700, ("booster",),
                      "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 3.375 a\nw 36 w\n"
                      "w 54 d\nw 54 s\nw 58.5 d\nw 15.75 w a\nw 13.5 w\nrot r 4\nw 27 d\nw 18 s\nw 27 d"),
}
# Natro's cannon branches (the else{} in its gtc- paths), used when the move method is Cannon and there's a glider.
# over the wall behind the ramp, to the 35 bee shelf by the Red HQ
_OVER_WALL = (_RAMP_JUMP + "\ndown space\nwait 0.3\nup space\ndown w\ngo 4\nup w\ngo 3\nup d\nrot r 2\njump 0.1\n"
              "w 3 w\nwait 1\ndown space d\nwait 0.1\nup space\nwait 0.3\ntap space\nup d\nwait 1\n")
COLLECT_CANNON = {
    # glide = Natro's {space 2}: two separate taps opened the glider ~0.15 s late and overshot to the map edge.
    # A lone {space} after the flight closes the glider = "tap space". "wait 0.1" after a turn before E: turning
    # time comes off the next wait, which would otherwise cut the E press to nothing.
    "gluedis": "cannon\ndown e\nwait 0.1\nup e\ndown w\nwait 1.17\nglide\nup w\nwait 6.75\n"
               "w 18.7 w\nw 7.5 a\nw 3 a w\nwait 1.5",  # W: 18 was too short, 19.5 too long (owner, 2026-12-14/16);
    # A was 8.5: went too far left past it (owner, 2026-12-16)
    # Natro's glide (W+A, glider open 1.5 s in, 8 s into the Blue HQ's corner), as the owner's demo flies it too
    # (2026-12-20, research/frames/clock_demo_1220). It got the clock first try 33 of 36 times (12-10..15). "No glider"
    # (owner 2026-12-15) means none once it has landed in the corner: collect() walks the tail with glide off. A flight
    # without the glider (12-17..20) landed by the 10-bee gate every time and missed.
    "clock": _FIRE + "\ndown w a\nwait 1.5\nglide\nwait 8\nup w a\nw 15 s\nw 3.5 d\nw 2 d s\nw 1 s",
    "treatdis": _FIRE + "\ndown a\nwait 1.81\nglide\nwait 1.925\nup a\ntap space\nrot r 4\nwait 1.5",
    # Natro's last jump sends "{FwdKey down}" as plain text (a bug), so it jumps on the spot: kept as it works.
    "blueberrydis": _FIRE + "\ndown a\nwait 0.7\nglide\nwait 4.45\nup a\ntap space\nwait 1\nrot l 2\nw 10 a\n"
                    "w 8 d\nw 10 w\nrot r 1\nwait 0.1\nw 1.6 w\njump 0.3\ntap space\nwait 1.3",
    "robopass": _FIRE + "\ndown a s\nwait 1.4\nglide\nwait 1.1\nup a\nwait 0.65\nup s\ntap space\nrot r 4\n"
                "wait 1.5\nw 4 d w\nw 23 w\nw 9 a\nw 3 w\nw 8 a\nw 2 d\nw 13 w\nrot l 2\nw 1.5 w\njump 0.1\n"
                "w 8.5 w\nw 3 a\nw 20 w\nwait 0.5",
    "honeystorm": _FIRE + "\ndown a w\nwait 1.18\nglide\nwait 5\nup w a\ntap space\nwait 1.5\nw 10 w a\n"
                  "w 10 s\nw 7 s d\nw 6 s\nrot r 2\nwait 0.25",
    # the seeks (nothing walks once the prompt shows): up to the fireplace, back beside the pad, then across it. A freeze in
    # the flight puts it down short of the pad, beside the fireplace, or up on Brown Bear's platform on the left (2026-12-30)
    "stockings": _FIRE + "\ndown a w\nwait 1.18\nglide\nwait 4.95\nup w a\ntap space\nwait 1.5\nseek 12 w stocking\n"
                 "seek 4 s stocking\nseek 4 a stocking\nseek 9 d stocking\nseek 8 w stocking",
    "feast": "cannon\nrot l 4\nwait 0.1\ndown e\nwait 0.1\nup e\ndown w\nwait 0.76\nglide\nwait 2.1\ndown a\n"
             "wait 0.1\ntap space\nup w a\nw 10 a\nw 6 w\nw 2.2 d\nw 2 w\njump 0.1\nw 5 w\nwait 1",
    "lidart": _FIRE + "\ndown a s\nwait 1.4\nglide\nwait 1.1\nup a\nwait 0.65\nup s\ntap space\nrot r 4\n"
              "wait 1.5\nw 4 d w\nw 23 w\nw 9 a\nw 3 w\nw 8 a\nw 3.6 d\nw 41 w\njump 0.1\nw 21 w\njump 0.1\n"
              "w 3 w\njump 0.1\nw 3 w\nwait 0.5\nseek 7 s art\nwait 1",  # (up onto its stage, back until its text shows)
    "samovar": "cannon\nrot l 2\nwait 0.1\ndown e\nwait 0.1\nup e\ndown w\nwait 2\nglide\nwait 2.8\ndown a\n"
               "wait 0.9\nup a\nwait 1\nup w\nwait 0.65\ntap space\nwait 1\nrot l 2\nw 36 w\njump 0.1\nw 3 w\n"
               # s d = right along the wall: a long glide has it up on the dark block already, and the hops after that ended in the
               # channel left of the platform (9 misses 12-27..30). Off the block again, then left against its side
               "w 10 w d\nw 4 s d\nw 2 w d\nw 12 w a\njump 0.1\nw 3.5 w a\nrot r 1\nw 3 w\njump 0.1\nw 6 w",
    "snowmachine": "cannon\nrot l 2\nwait 0.1\ndown e\nwait 0.1\nup e\ndown w\nwait 1.25\nglide\nwait 2.2\n"
                   "down d\nwait 2.78\ntap space\nup w d\nrot l 4\nwait 1.5\nw 2 w\nw 1.5 d\nwait 0.3",
    "normalmm": _FIRE + "\nwait 2.5\nw 30 w\nw 2 s\nw 22 a hops0\nw 12 d\nw 3 a\nw 5 w\nrot r 2\nwait 1",
    "megamm": _FIRE + "\ndown d s\nwait 0.925\nglide\nwait 2.85\nup s\nwait 1.45\ntap space\nup d\nwait 0.6\n"
              "w 4 w\nw 15 w a\nw 10 a\n" + _MEGA_END,
    "wintermm": _FIRE + "\ndown d s\nwait 1.15\nglide\nwait 4.05\nup s\nwait 1\nup d\nwait 2.2\nrot r 4\nw 14 a\nw 4 w a\n"
                "jump 0.1\nw 3 a\nwait 0.6\njump 0.1\nw 8 a\nw 2 s\nwait 0.5",  # two steps up to it; one hop (Natro) slid off (2026-12-31)
    "blueboost": _FIRE + "\ndown a\nwait 0.7\nglide\nwait 4.45\nup a\ntap space\nwait 1\nrot l 2\nw 4 s a\n"
                 "w 8 w a\nw 6 w\nw 5 s\nw 8 d\nw 30 w hops1\n" + _BLUE_BOOST_END,  # hops1: a 2nd glider hop inside overshot (2026-12-28)
    "mountainboost": _FIRE + "\nwait 3\nw 40.5 d",
    # Natro's non-walk Red path isn't a cannon: it hops up the ramp ledge and over the wall.
    "redboost": _OVER_WALL + "w 8 w d\nw 1 w\n"
                "w 6.75 d\nwait 1\nrot r 4\nwait 0.1\nw 9 w\nw 3 w a\nw 5 w d",
    "strawberrydis": _OVER_WALL + "w 7.5 s d\nwait 0.5",  # Natro with more than 25 bees: 25 s instead of over a minute
}


def _rows(n, long, step):
    """Natro's pick-up walk: back and forward n times, a step to the left between, one last time back."""
    return f"w {long} s\nw {step} a\nw {long} w\nw {step} a\n" * n + f"w {long} s"


# What Natro does after pressing E: (seconds until the tokens lie there, the walk over them). Without it everything the
# machine threw out stayed on the ground (2026-12-25).
LOOT = {
    "stockings": (0.5, "w 8 w\nw 2.5 s\nw 3 d\ndown space\nwait 0.5\nup space\nw 3 d\nwait 0.3\nw 9 a\ndown space\nwait 0.5\n"
                       "up space\nw 3 a"),
    "wreath": (4, "w 1 s\nw 4.5 s a\nw 1 a\n" + "w 6 w\nw 1.25 d\nw 6 s\nw 1.25 d\n" * 3 + "w 6 w"),
    "feast": (3, "rot l 1\nw 3 w d\nw 1 d\n" + _rows(2, 5, 1.5)),
    "candles": (4, "w 4 w\nw 6 d\nw 10 a"),
    "lidart": (5, "w 3 w d\n" + _rows(2, 4.5, 1.25)),
    "samovar": (5, "w 4 w d\nw 1 d\n" + _rows(3, 6, 1.25)),
}
# The Honeystorm (also the snow storm, which falls on the same ground): from the pad into Clover, then round and round in it
# with the tool swinging until it's over. Left is a wall, which lines every lap up; past the far end it's down to the hives,
# so it turns 4.5 tiles before that. The storm lasts 21-23 s (7 recorded ones; 20 on the wiki), then the last coins.
STORM_IN, STORM_SECS = "w 11 w", 25
STORM_LAP = "\n".join(f"\nw 3 {k}\n".join([f"w 20 a\nw 3 {k}\nw 20 d"] * 3) for k in "ws")


def _statue_ring(g):
    """The green ring on the ground under the Gummy Bear statue: (middle x, middle y, width, height) or None."""
    img, k = g.shot(0, 0, g.w, int(g.h * 0.88)), g.h / 1009  # (below it: the Gumdrops in the hotbar)
    r, gr, b = img[..., 0], img[..., 1], img[..., 2]
    ys, xs = np.nonzero((r < 70) & (gr > 205) & (b > 90) & (b < 180))  # (it glows: the same at night)
    if len(xs) < 1500 * k * k:
        return None
    (x0, x1), (y0, y1) = np.percentile(xs, (0.5, 99.5)), np.percentile(ys, (0.5, 99.5))
    return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0


def _in_lair(g):
    """The lair: a pink floor and nothing around it (at night half as bright)."""
    img = g.shot(0, g.h // 2, g.w, g.h // 3).astype(int)
    r, gr, b = img[..., 0], img[..., 1], img[..., 2]
    return float(((r > 60) & (abs(r - b) < 40) & (r > 1.5 * gr)).mean()) > 0.3


def _on_statue(g):
    """Whether the flight ended on the statue or its wing: there a Gumdrop lets you in at once, beside or under it it's
    used up for nothing (owner, 2026-12-24). Seen from there the ring lies in front of you and a little to the left."""
    ring = _statue_ring(g)
    if not ring:
        return True  # can't tell: the game only asks "Use Gumdrops?" near the statue, so trying is safe
    x, y, wide, high = ring  # (the ring is about 7 tiles across; your feet are at 0.503, 0.565 of the screen)
    return -4 < 7 * (x - 0.503 * g.w) / wide < 1.5 and 7 * (y - 0.565 * g.h) / high > 1


def _gumdrop_in(g, ctl):
    """Natro's nm_GlueDis: the Glue path ends on the Gummy Bear statue; dragging Gumdrops from the Inventory onto
    it (uses one) teleports you into the lair, then 6 tiles forward reach the dispenser. Whether it was used shows in
    the count: one drag alone sometimes did nothing (owner, 2026-12-16; the row was still moving after the scroll).
    Returns True, False = no Gumdrops, None = the game didn't take one (not close enough?)."""
    from . import scan, shop
    from .rbc import _rows_now
    g.shift_lock(False)
    g.open_menu("Inventory")
    try:
        y = scan.find_item(g, ctl, "Gumdrops")
        if y is None:
            ctl.log("No Gumdrops in your inventory: can't get into Gummy Bear's Lair", "warn")
            return False
        row = lambda: next(((n, at) for t, n, at in _rows_now(g) if ocr.similar(t, "Gumdrops", 0.85)), None)
        used = False
        for attempt in range(3):
            ctl.sleep(0.4)  # the list has to stand still
            had = row() or (None, y)
            scan.drag_item(g, ctl, had[1], g.w // 2, g.h // 2)
            ctl.sleep(0.5)
            if shop.answer(g, ctl, ["gumdrop"]):  # near the statue the game asks "Use Gumdrops?" (owner, 2026-12-24)
                for _ in range(8):
                    if _in_lair(g):
                        used = True
                        break
                    ctl.sleep(0.25)
                if not used:
                    ctl.log("The Gumdrop didn't let you in", "info")
                break
            now = row()
            if not had[0] or not now or not now[0]:
                used = True  # can't tell: go on as if it worked
                break
            if now[0] < had[0]:
                used = True
                break
            ctl.log(f"The Gumdrop wasn't used (try {attempt + 1})", "info")
        if not used:
            return None
    finally:
        g.close_menus()
    ctl.sleep(0.5)
    g.walk(6, ["w"])
    ctl.sleep(0.5)
    return True
# GUI setting key for each (Collect tab). All are free machines, but for Memory Match (honey); the Blender and Sticker
# Printer aren't in this list at all.
COLLECT_KEY = {"clock": "collect.wealthClock", "honeydis": "collect.honeyDispenser", "treatdis": "collect.treat",
               "blueberrydis": "collect.blueberry", "strawberrydis": "collect.strawberry",
               "coconutdis": "collect.coconut", "royaljellydis": "collect.royalJelly", "gluedis": "collect.glue",
               "antpass": "collect.antPass", "robopass": "collect.roboPass", "honeystorm": "collect.honeystorm",
               "stockings": "collect.beesmas.stockings", "wreath": "collect.beesmas.wreath", "feast": "collect.beesmas.feast",
               "gingerbread": "collect.beesmas.gingerbread", "candles": "collect.beesmas.candles",
               "lidart": "collect.beesmas.lidArt", "samovar": "collect.beesmas.samovar",
               "snowmachine": "collect.beesmas.snowMachine", "normalmm": "collect.matchNormal",
               "megamm": "collect.matchMega", "extrememm": "collect.matchExtreme",
               "wintermm": "collect.matchWinter", "blueboost": "boost.fieldBoosters.blue",
               "redboost": "boost.fieldBoosters.red", "mountainboost": "boost.fieldBoosters.mountain"}


# What each Field Booster can boost (Natro's lists), for 15 minutes
BOOST_SECS = 900
BOOST_FIELDS = {"blueboost": ("Pine Tree", "Bamboo", "Blue Flower", "Stump"),
                "redboost": ("Rose", "Strawberry", "Mushroom", "Pepper"),
                "mountainboost": ("Cactus", "Pumpkin", "Pineapple", "Spider", "Clover", "Dandelion", "Sunflower")}


# Collected by itself, not on its own cooldown with the others: the main's meteor shower (app.summon_shower)
from . import meteor
EXTRA = {"meteor": ("Mythic Meteor Shower", meteor.COOLDOWN, ("meteor",), meteor.SUMMON)}
MATCH_COLS = {"normalmm": 4, "megamm": 4, "extrememm": 5, "wintermm": 5}  # Memory Match boards


def boosted_now(g):
    """The boosted fields showing in the buff row, in at least 2 of 3 looks (bees fly in front of it)."""
    from . import vision as V
    seen = []
    for _ in range(3):
        seen += V.boosted_fields(g.shot(0, g.offset() + V.ICON_ROW, g.w // 2, V.ICON))
        g.ctl.sleep(0.2)
    return [f for f in dict.fromkeys(seen) if seen.count(f) >= 2]


def boost_left(field=None):
    """Seconds left of the last Field Booster's boost (of the one that boosted `field`), 0 when it's over."""
    gone = time.time() - last(f"boosted_{field}" if field else "field_boost")
    return BOOST_SECS - gone if 0 <= gone < BOOST_SECS else 0


def _note_boost(g, ctl, name, before):
    """Just pressed a Field Booster: which field did it boost? Remembered with the time, for boost_left()."""
    mark("field_boost")
    now = []
    for _ in range(5):  # the icon takes a moment
        ctl.sleep(0.3)
        now = [f for f in boosted_now(g) if f in BOOST_FIELDS[name]]
        if any(f not in before for f in now):
            break
    new = [f for f in now if f not in before] or now  # the same field again only restarts its icon
    if len(new) == 1:
        mark(f"boosted_{new[0]}")
        ctl.log(f"{COLLECT[name][0]}: {new[0]} is boosted for 15 minutes", "ok")
    else:
        ctl.log(f"{COLLECT[name][0]}: couldn't see which field it boosted", "warn")


def pick_boosted(fields, own, hive, bees):
    """Which of the boosted fields to gather in: your own gather field if it's one of them, else your hive colour's
    best, else the one boosted longest from now. None if you can't or shouldn't go to any (not enough bees for its zone;
    the Stump Field has the Stump Snail; under 90 s of boost left isn't worth the trip)."""
    from .game import TO_FIELD
    from .optimize import FIELD_ORDER, zone_bees
    if own in fields:
        return own
    ok = [f for f in fields if f in TO_FIELD and f != "Stump" and zone_bees(f) <= bees and not 0 < boost_left(f) < 90]
    order = FIELD_ORDER.get(hive or "Mixed", ())
    return min(ok, key=lambda f: (order.index(f) if f in order else 99, -boost_left(f)), default=None)


def time_left(text):
    """Seconds from a cooldown like "(53:41)", "(1:02:03)" or, under a minute, "(34s)" in a prompt, else None."""
    import re
    m = (re.search(r"\((\d{1,2})\D{1,3}(\d{2})(?:\D{1,3}(\d{2}))?\)", text or "")  # "(40.•24)", 2026-12-31
         or re.search(r"\(?(\d{1,2}):(\d{2})(?::(\d{2}))?\)?", text or ""))  # OCR sometimes drops the brackets
    if not m:
        m = re.search(r"\((\d{1,2})\s*s\)", text or "", re.I)  # with its brackets: there are other numbers on the screen
        return int(m[1]) if m else None
    a, b, c = m.groups()
    return int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)


def _cooldown(g, text):
    """time_left() of what's on screen now."""
    left = time_left(text)
    if text and left is None and not g.e_key():  # Windows leaves out "(21:29:45)" on a second line (2026-12-24)
        left = time_left(g.banner_text(second=True))
    return left


def prompt_ok(text, words):
    """Press E only if the prompt names what we came for and costs nothing. Memory Match ("Spend 25,000 Honey to Play
    Memory Match") is paid in honey, and off unless it's switched on."""
    t = (text or "").lower()
    if "memory match" in words and "honey" in t:
        t = t.replace("spend", "")
    if not t or any(p in t for p in PAID_WORDS):
        return False
    return any(ocr.similar(t, w) or w in t for w in words)


def _look(g, ctl, words, tries=3):
    """The prompt banner's text if it names one of `words` (E prompt, or a red on-cooldown banner)."""
    says = lambda t: any(w in t.lower() or len(w) > 6 and any(ocr.similar(p, w, 0.75) for p in t.lower().split()) for w in words)
    for _ in range(tries):
        key = g.e_key()
        text = g.prompt_text() if key else g.banner_text()
        if text and says(text):
            return text
        if key:  # a prompt is up, but not understood: another reader before walking on ("Harvest the Hydroponic Planter"
            text = g.prompt_text(second=True)  # read as "Planter", and the search went past it; 2026-12-15)
            if text and says(text):
                return text
        ctl.sleep(0.25)
    return ""


def _search(g, ctl, words, legs=(("a", 3), ("s", 2), ("d", 6), ("w", 4), ("a", 3)), hop=True):
    """The path ended near but not at the machine: step around one tile at a time looking for its prompt
    (left, back, then right and forward past the start). Never presses anything."""
    for key, n in legs:
        for _ in range(n):
            # jump each step: machines often sit up a ledge. Land first: a jump in mid-air opens the glider, and one step
            # went 3 tiles past the Honeystorm and the Lid Art, seeing their prompts only from above (2026-12-25)
            g.run_path(f"down {key}\njump 0.1\ngo 1\nup {key}\nwait 0.4" if hop else f"w 1 {key}")
            text = _look(g, ctl, words, tries=1)
            if text:
                return text
    return ""


# What a Beesmas decoration says until its giver's quest is done (the wiki's texts): (words of it, giver)
LOCKED = {"wreath": ("uninspired", "Black Bear"), "stockings": ("so barren", "Brown Bear"), "feast": ("empty plate", "Polar Bear"),
          "gingerbread": ("far from complete", "Mother Bear"), "samovar": ("little rusty", "Dapper Bear"),
          "snowmachine": ("integral parts", "Bucko Bee"), "candles": ("trouble lighting", "Riley Bee"),
          "lidart": ("not very impactful", "Onett"), "wintermm": ("membership", "Spirit Bear")}


# Walked there straight from Clover, whose outline is half hidden by leaves and hedge: up to 4 tiles off, most often behind the
# snowman on the pad's right (both misses of 2026-12-31, 9 s of hopping about). No ledge there, so no hops: 0.6 s a step.
NEAR = {"honeystorm": (("a", 3), ("s", 3), ("d", 7), ("w", 6), ("a", 4))}


def collect(g, ctl, name):
    """Reset, walk Natro's path, press E if the prompt is the right free machine. Two tries, as Natro."""
    from . import chain
    from .game import NoRoblox, ResetFailed, Stop
    label, cooldown, words, path = COLLECT.get(name) or EXTRA[name]
    if (name in COLLECT_CANNON and ctl.cfg("settings.moveMethod", "Cannon") == "Cannon"
            and ctl.cfg("settings.glider", "Glider") != "None"
            and (name != "strawberrydis" or int(ctl.cfg("settings.beeCount", 40)) > 25)):
        path = COLLECT_CANNON[name]
    locked, giver = LOCKED.get(name, ("", ""))
    if locked:
        words = (*words, locked)
    for attempt in (1, 2):
        ctl.status(f"Collecting {label}" + (" (try 2)" if attempt > 1 else ""))
        if attempt > 1:
            chain.missed(g)  # (from the hive this time)
            if name == "clock":
                path = COLLECT[name][3]  # the walking route
        try:
            g.trip(name, path(g.route_slot()) if callable(path) else path, glide=name != "clock")
        except (Stop, NoRoblox, ResetFailed):
            raise  # F5 went on to a second try and pressed Esc
        except Exception as e:  # PathFailed (shop etc.): count as a miss
            ctl.log(f"{label}: {e}", "warn")
            continue
        if name == "gluedis":
            if not _on_statue(g):
                g.save_miss(label)
                ctl.log("The flight came down beside the Gummy Bear statue", "info")
                continue  # fly again
            used = _gumdrop_in(g, ctl)
            if used is False:
                break
            if used is None:
                continue  # walk there again
        text = _look(g, ctl, words)
        if not text and name in NEAR:
            text = _search(g, ctl, words, NEAR[name], hop=False)
        if not text:
            g.save_miss(label)  # where the walk ended, before the search steps around
            text = _search(g, ctl, words)
        left = _cooldown(g, text)
        if text and left is None and not g.e_key():
            # The search hops, so it can see the prompt mid-hop and land just out of its reach: that counted as "on
            # cooldown" and skipped a ready booster for an hour (2026-12-24). Really on cooldown = the banner stays up.
            ctl.sleep(0.6)
            text = _look(g, ctl, words, tries=2) or _search(g, ctl, words)
            left = _cooldown(g, text)  # (often read only now: "(37:53)" still counted as not read, 2026-12-29)
        if left is not None and any(w in text.lower() for w in words):
            mark(name, time.time() - cooldown + left + 5)
            ctl.log(f"{label} is on cooldown for {int(left // 60)}m {int(left % 60)}s", "info")
            return False
        if locked and locked in text.lower():
            mark(name, time.time() - cooldown + 3 * 3600)
            ctl.log(f"{label} isn't open yet: finish {giver}'s Beesmas quest first. Checking again in 3 hours", "info")
            return False
        if text and (not g.e_key() or g.prompt() == "red"):
            # No E key / red banner = on cooldown, even when the time wasn't read (Glue and Royal Jelly
            # 2026-12-07: the time was missed, E was pressed and logged as collected). Look again in an hour.
            mark(name, time.time() - cooldown + 3600)
            g.save_miss(label + " cooldown")
            ctl.log(f"{label} is on cooldown (time not read: {text!r}); checking again in an hour", "info")
            return False
        if prompt_ok(text, words):
            before = boosted_now(g) if name in BOOST_FIELDS else []
            if name in MATCH_COLS:
                return _match(g, ctl, name)
            g.tap("e")
            ctl.sleep(0.8)
            mark(name)
            mark(f"{name}_misses", 0)
            ctl.log(f"Collected {label}", "ok")
            if name in BOOST_FIELDS:
                _note_boost(g, ctl, name, before)
            _pick_up(g, ctl, name)
            return True
        ctl.log(f"{label}: prompt was {text!r}, not collecting", "info")
    # Couldn't get it (route off, or a seasonal machine that isn't there right now): wait 15 min, then
    # 30, 60... up to 6h between tries, so a missing machine doesn't eat every round.
    misses = int(last(f"{name}_misses")) + 1
    mark(f"{name}_misses", misses)
    mark(name, time.time() - cooldown + min(900 * 2 ** (misses - 1), 6 * 3600))
    return False


def _pick_up(g, ctl, name):
    """Walk over what the machine just threw out."""
    if name in LOOT:
        secs, path = LOOT[name]
        ctl.status(f"Picking up from {COLLECT[name][0]}")
        ctl.sleep(secs)
        g.run_path(path, glide=False)
    elif name == "honeystorm":
        ctl.status("Picking up the Honeystorm")
        _storm(g, ctl)
    elif name == "snowmachine":  # its storm falls where the Honeystorm does: go there, call that one too if it's due
        label, _, words, path = COLLECT["honeystorm"]
        if ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and ctl.cfg("settings.glider", "Glider") != "None":
            path = COLLECT_CANNON["honeystorm"]
        ctl.status("Picking up the snow storm")
        g.trip("honeystorm", path)
        if ctl.cfg(COLLECT_KEY["honeystorm"], False) and prompt_ok(_look(g, ctl, words), words) and g.e_key() and g.prompt() != "red":
            g.tap("e")
            mark("honeystorm")
            ctl.log(f"Collected {label}", "ok")
        _storm(g, ctl, 35)  # (how long the snow lasts was never seen)


def _storm(g, ctl, secs=STORM_SECS):
    """On the Honeystorm's pad: into Clover, and round it until the storm is over. The next job resets."""
    loot(g, ctl, STORM_IN)
    loot(g, ctl, STORM_LAP, secs)
    if not re.search(r"from\s*hone\s?y?\s*storm", _feed(g)):
        g.save_miss("Honeystorm honey")
        ctl.log("Honeystorm: no honey from it in the message feed", "info")


def _match(g, ctl, name):
    """Standing at a Memory Match's prompt: pay and play."""
    from . import memorymatch as M
    label, cols = COLLECT[name][0], MATCH_COLS[name]
    g.shift_lock(False)
    before = M._looks(g, M.spots(g.w, g.h, cols))
    g.tap("e")
    mark(name)
    mark(f"{name}_misses", 0)
    ctl.status(f"Playing {label}")
    pairs = M.play(g, ctl, cols, before)
    ctl.log(f"{label}: the board didn't open" if pairs is None else f"{label}: {pairs} pairs", "warn" if pairs is None else "ok")
    return pairs is not None


def collect_due(g, ctl):
    from . import chain
    one_at_a_time = ctl.cfg("boost.waitForBoost", False)
    names = list(COLLECT)
    if one_at_a_time:  # the boosters take turns: longest ago first
        names.sort(key=lambda n: last(n) if n in BOOST_FIELDS else 0)
    ready = [n for n in names if ctl.cfg(COLLECT_KEY[n], False) and due(n, COLLECT[n][1])]
    for name in chain.nearest(g, ready, lambda n: "" if one_at_a_time and n in BOOST_FIELDS else n):
        if due(name, COLLECT[name][1]):
            # the timer, and the icon for a boost it doesn't know of (pressed by hand, or made longer with Glitter)
            if name in BOOST_FIELDS and one_at_a_time and (boost_left() or boosted_now(g)):
                continue
            collect(g, ctl, name)


# ------------------------------------------------------------------ bug run (kill)
# mob: (respawn seconds, fields it spawns in (Natro's bug run order), max seconds to fight per field)
# keys match the GUI's Kill tab: kill.bugs.<key>
BUGS = {
    "spider": (1830, ("Spider",), 30),
    "ladybug": (330, ("Strawberry", "Mushroom", "Clover"), 12),
    "rhino": (330, ("Blue Flower", "Clover", "Bamboo", "Pineapple"), 12),
    "mantis": (1230, ("Pine Tree", "Pineapple"), 20),
    "scorpion": (1230, ("Rose",), 20),
    "werewolf": (3630, ("Pumpkin",), 30),
}


def respawn(mob, ctl):
    """Seconds until a defeated mob is back, with your Monster Respawn Time reduction (Settings > Player:
    Gifted Vicious Bee -15%, Stick Bug Amulet, Icicles...). The table's extra 30 s margin (Natro's) is kept."""
    mrt = min(90.0, max(0.0, float(ctl.cfg("settings.monsterRespawn", 0) or 0)))
    return (BUGS[mob][0] - 30) * (1 - mrt / 100) + 30


def mob_due(mob, ctl):
    return due(f"bug_{mob}", respawn(mob, ctl))


def _snake(length, reps, side):
    """Natro's nm_loot: `reps` times forward/back `length` tiles, stepping 1.5 tiles to `side` (a/d) between."""
    return f"w {length} w\nw 1.5 {side}\nw {length} s\nw 1.5 {side}\n" * reps


# Natro's bug run, per field: extra steps after arriving, and the loot walk (Natro nm_Move ms -> tiles: x4.5/1000).
# Pumpkin/Rose dodge in a square while fighting (DODGE); their loot starts from the square's corner.
# Pumpkin: the way there ends at its top wall. The werewolf comes from its cave, between Pumpkin and Cactus (below right from
# there), and goes back in when you're too far off: Natro's square went the other way (owner, 2026-12-28).
BUG_PRE = {"Mushroom": "rot l 2", "Pumpkin": "w 10 w\nw 6 s\nw 5 d", "Rose": "w 4.5 s\nw 6.75 d\nrot l 4"}
BUG_LOOT = {
    "Spider": "w 3 d\n" + _snake(9, 3, "a") + "w 6 s",
    "Strawberry": "w 2 s\nw 8 d s\n" + _snake(14, 2, "a") + "w 14 w",
    "Mushroom": "w 5 d s\nw 2 d\n" + _snake(9, 4, "a"),
    "Clover": "w 4 d\nw 8 w\nw 1.5 a\nw 8 s\nw 1.5 a\nw 8 w\nw 1.5 a\nw 16 s\n" + "w 1.5 a\nw 8 w\nw 1.5 a\nw 8 s\n" * 2,
    "Blue Flower": "w 2 s\nw 5 d s\n" + _snake(8, 3, "a"),
    "Bamboo": "w 9 s\nw 1.5 d\n" + _snake(18, 2, "a") + "w 18 w",
    "Pineapple": "w 4.5 s d\n" + _snake(13.5, 5, "a"),
    "Pumpkin": "w 8 a\nw 5 s\n" + _snake(11, 3, "d") + "w 11 w",
    "Pine Tree": "w 10 s\nw 1.5 a\n" + _snake(10, 3, "a") + "w 20 w\nw 1.5 d\nw 10 s\n" + "w 1.5 d\nw 10 w\nw 1.5 d\nw 10 s\n" * 3,
    "Rose": "w 4.5 s\nw 4.5 d\nw 2 w\nw 10 w a\n" + "w 16 s\nw 1.5 d\nw 16 w\nw 1.5 d\n" * 4 + "w 16 s\nw 6 w a",
}
DODGE = {"Pumpkin": (4, "awds"), "Rose": (6.75, "sdwa")}  # tiles a leg (Natro 1500 ms: 6.75), and the legs
WON = {"Pumpkin": "ewol|defeated w"}  # what the messages say once it's beaten; without them it's only out of sight


class Died(Exception):
    """Back on the hive pad in the middle of a fight."""


def _watch_death(g):
    """From here to _unwatch, dying raises Died: every walk (and whoever calls g.bag_sample) looks whether we're back on the
    hive pad. Often, since a loot walk is off the pad again within a second."""
    sample, t = g.bag_sample, [0.0]

    def watch():
        sample()
        if time.time() - t[0] >= 0.25:
            t[0] = time.time()
            if g.on_pad():
                raise Died()
    g.bag_sample = watch


def _unwatch(g):
    g.__dict__.pop("bag_sample", None)  # back to the Game's own


def fight(g, ctl, seconds, dodge=None, won=None):
    """Stand and fight whatever is in the field: hold the mouse (tool swings; bees attack on their own)
    until no mob health bars have shown for 2s, or `seconds` run out. With `dodge` (tiles, keys), walk Natro's square
    (one leg every ~1.25 s), then finish back at the start. `won` (a pattern for the messages): over when they say so, a bar
    that's gone may only be out of sight. Returns True if any mob was seen."""
    import re
    from . import vision as V, win
    seen, clear_since, t0, legs, next_leg = False, time.time(), time.time(), 0, time.time() + 1.25
    tiles, keys = dodge or (0, "")
    win.mouse_move(g.x + 350, g.y + g.offset() + 100)
    win.mouse_button(True)
    try:
        while time.time() - t0 < seconds:
            ctl.sleep(0.25)
            g.bag_sample()
            if V.health_bars(g.shot(0, 0, g.w, g.h)):
                seen, clear_since = True, time.time()
                g.hotbar("Attacking")
            elif seen and won:
                if time.time() - clear_since > 0.6 and re.search(won, _feed(g)):
                    break
            elif time.time() - clear_since > (2 if seen else 6 if won else 4):
                break
            if dodge and seen and time.time() >= next_leg:
                g.walk(tiles, [keys[legs % 4]])
                legs, next_leg = legs + 1, time.time() + 1.25
        while dodge and legs % 4:  # finish the square: back where the fight started
            g.walk(tiles, [keys[legs % 4]])
            legs += 1
    finally:
        win.mouse_button(False)
    return seen


def loot(g, ctl, path, secs=0):
    """Walk Natro's loot path over the field with the tool swinging, picking up what the mobs dropped. secs: round and round,
    for that long."""
    from . import win
    end = time.time() + secs
    win.mouse_button(True)
    try:
        if not secs:
            g.run_path(path)
        for step in itertools.cycle(path.split("\n")):
            if time.time() >= end:
                break
            g.run_path(step, glide=False)  # (a storm's coins on foot: the glider hops over them)
    finally:
        win.mouse_button(False)


def bug_run(g, ctl, mobs=None):
    """Kill every due mob ticked on the Kill tab, or only `mobs` (a quest's, whatever the Kill tab says)."""
    from . import chain
    mobs = [m for m in (mobs or BUGS) if (mobs or ctl.cfg(f"kill.bugs.{m}", False)) and mob_due(m, ctl)]
    if not mobs:
        return
    fields = []
    for m in mobs:
        for f in BUGS[m][1]:
            if f not in fields:
                fields.append(f)
    lost = set()
    for f in chain.nearest(g, fields, "field:{}".format):
        here = [m for m in mobs if f in BUGS[m][1]]
        secs = max(BUGS[m][2] for m in here)
        # Died there: leave the tokens and go again. From the second time on wait near the field first, until the bees are all
        # back (owner, 2026-12-26)
        for go in range(4):
            ctl.status(f"Bug run · {f}" + (f" (try {go + 1})" if go else ""))
            chain.reset(g)
            g.goto_field(f, pause=5 if go > 1 else 0)
            _watch_death(g)
            try:
                if f in BUG_PRE:
                    g.run_path(BUG_PRE[f])
                if f in WON:  # look down, as Natro does: its bar was off the screen, taken for beaten, and the loot walk began
                    g.tilted = 2  # (the next reset puts it back)
                    g.tap("pgup", g.tilted)
                base = _feed_count(g, "died")
                seen = fight(g, ctl, secs, DODGE.get(f), WON.get(f))
                if _feed_count(g, "died") > base:  # (it takes seconds to be back on the pad)
                    raise Died()
                if seen:
                    ctl.log(f"Fought mobs in {f}", "ok")
                    if any(ctl.cfg(f"kill.loot.{m}", True) for m in here):
                        ctl.status(f"Bug run · looting {f}")
                        loot(g, ctl, BUG_LOOT[f])
                break
            except Died:
                g.at = None  # (from the hive)
                ctl.log(f"Died in {f}" + ("; going back" if go < 3 else " 4 times; trying again in 10 minutes"), "warn")
            finally:
                _unwatch(g)
        else:
            lost.update(here)
    for m in mobs:
        mark(f"bug_{m}", *([time.time() - respawn(m, ctl) + 600] if m in lost else []))


# ------------------------------------------------------------------ bosses (King Beetle, Tunnel Bear)
BOSSES = {"kingBeetle": 86400, "tunnelBear": 172800, "coconutCrab": 129600}  # respawn seconds (Natro)
BOSS_NAMES = {"kingBeetle": "King Beetle", "tunnelBear": "Tunnel Bear", "coconutCrab": "Coconut Crab"}


def _feed(g):
    """The message feed (bottom right), in small letters."""
    from . import ocr
    img = g.shot(int(g.w * 0.55), int(g.h * 0.55), int(g.w * 0.45), int(g.h * 0.45))
    return " ".join(t for t, _ in ocr.read(img, scale=1.5)).lower()


def _feed_count(g, word):
    """How often `word` appears in the message feed, e.g. "...defeated King Beetle"."""
    return _feed(g).count(word)


def _colour_block(img, rgb, tol, size):
    """True if a size x size block of pixels within `tol` of `rgb` is somewhere in img (Natro's colour tiles)."""
    import numpy as np
    m = (np.abs(img.astype(int) - np.array(rgb)).max(-1) <= tol).astype(np.int32)
    s = np.pad(m.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    win = s[size:, size:] - s[:-size, size:] - s[size:, :-size] + s[:-size, :-size]
    return bool((win == size * size).any())


def _wait_baby_love(g, ctl, boss):
    from . import vision as V
    if not ctl.cfg(f"kill.babyLove.{boss}", False):
        return
    ctl.status("Waiting for Baby Love")
    ctl.sleep(1.5)
    for _ in range(30):  # Natro: up to 30 s
        row = g.shot(0, g.offset() + V.ICON_ROW, g.w // 2, V.ICON)
        if V.has_buff(row, "baby_love"):
            ctl.log("Baby Love is up", "ok")
            return
        ctl.sleep(1)
    ctl.log("No Baby Love after 30 s; fighting anyway", "info")


def _boss_done(boss, ok, ctl):
    if ok:
        mark(boss)
        ctl.log(f"Defeated {BOSS_NAMES[boss]}", "ok")
    else:  # not there / not confirmed: look again in 2 hours (Natro)
        mark(boss, time.time() - boss_respawn(boss, ctl) + 7200)


def boss_respawn(boss, ctl):
    mrt = min(90.0, max(0.0, float(ctl.cfg("settings.monsterRespawn", 0) or 0)))
    return BOSSES[boss] * (1 - mrt / 100)


def _twice(boss):
    """A boss fight that goes again once if you died in it: it stood on the hive pad until the time limit instead."""
    def wrap(fn):
        def run(g, ctl):
            for go in (1, 2):
                try:
                    return fn(g, ctl)
                except Died:
                    ctl.log(f"Died at {BOSS_NAMES[boss]}" + ("; going back" if go == 1 else " again; trying later"), "warn")
                finally:
                    _unwatch(g)
            _boss_done(boss, False, ctl)
            return False
        return run
    return wrap


# King Beetle: after each dodge step, if the kill message shows, the walk that brings you back to the lair's
# middle for looting (Natro's nm_Move sequence, ms -> tiles).
_KB_STEPS = [("", "w 4.5 s d\nw 11.25 s\nw 2.25 d"), ("w 9 s", "w 4.5 s d\nw 4.5 s\nw 2.25 d"),
             ("w 9 d", "w 6.75 s\nw 4.5 a"), ("w 9 s", "w 5.625 w\nw 4.5 a"), ("w 9 d", "w 5.625 w\nw 9 a"),
             ("w 9 s d", "w 11.25 w a\nw 11.25 a"), ("w 9 s d", "w 11.25 w a\nw 11.25 a")]


@_twice("kingBeetle")
def king_beetle(g, ctl):
    from . import chain, misc, vision as V
    for attempt in (1, 2):
        ctl.status("King Beetle" + (" (try 2)" if attempt > 1 else ""))
        if attempt > 1:
            g.at = None
        chain.reset(g)
        g.goto_field("Blue Flower")
        g.at = None  # (the lair isn't on the map)
        g.run_path("w 22.5 d w\nw 18 w\nrot r 2\nwait 1")
        if ctl.cfg("kill.babyLove.kingBeetle", False):
            g.walk(9, ["s"])
            _wait_baby_love(g, ctl, "kingBeetle")
            g.run_path("w 6.75 w\nw 6.75 a")
        g.run_path("w 5 d\njump 0.2\nw 3 d\nw 5 d w\nrot l 2")  # into the lair
        if not any(_colour_block(g.shot(0, g.h // 2, g.w, g.h // 2), (136, 125, 0), 10, 10) or ctl.sleep(0.2)
                   for _ in range(5)):
            ctl.log("King Beetle: not in the lair", "warn")
            continue
        if not any(V.health_bars(g.shot(0, 0, g.w, g.h)) or ctl.sleep(0.25) for _ in range(20)):
            ctl.log("King Beetle isn't there", "info")
            continue
        ctl.status("Fighting King Beetle")
        _watch_death(g)
        base, back = _feed_count(g, "king"), None
        ctl.sleep(2)
        for step, ret in _KB_STEPS:
            if step:
                g.run_path(step)
                ctl.sleep(1)
            if _feed_count(g, "king") > base:
                back = ret
                break
        if back is None:  # Natro: turn a little and wait up to 5 min for the kill message
            g.tap(",")
            for _ in range(300):
                g.bag_sample()
                g.hotbar("Attacking")
                if _feed_count(g, "king") > base:
                    g.tap(".")
                    back = "w 15.75 w a\nw 11.25 a"
                    break
                ctl.sleep(1)
        if back is None:
            ctl.log("King Beetle fight timed out", "warn")
            _boss_done("kingBeetle", False, ctl)
            return False
        g.run_path(back)
        if not misc.answer_amulet_prompt(g, ctl) and ctl.cfg("kill.bossLoot.kingBeetle", True):
            ctl.status("Looting King Beetle")
            loot(g, ctl, _snake(13.5, 7, "d"))
        _boss_done("kingBeetle", True, ctl)
        return True
    _boss_done("kingBeetle", False, ctl)  # not there, or the route missed the lair: not again every round
    return False


# Tunnel Bear (Natro): cannon flight (or the long walk) into the tunnel, which faces you back down it.
_TB_WALK = ("ramp\nw 67.5 s a\nrot r 4\nw 23.5 w\nw 31.5 w d\nw 10 d\nrot r 2\nw 28 w\nw 13 a\nw 25 d\n"
            "down space w\ngo 12\nup space w\nrot l 2\nw 35 w\nw 25 d\nw 12 w\nw 3.5 d\nrot r 4\nw 37 w\n")
_TB_CANNON = "cannon\ndown e\nwait 0.1\nup e\nwait 1\ndown a\nwait 0.1\nglide\nwait 0.9\nup a\nwait 6\n"
_TB_END = "w 10 w a\nw 5 s\nw 15 d\nw 10 s\nwait 3\nrot r 4\ntap pgup\ntap pgup\ntap pgup"


@_twice("tunnelBear")
def tunnel_bear(g, ctl):
    from . import vision as V
    for attempt in (1, 2):
        ctl.status("Tunnel Bear" + (" (try 2)" if attempt > 1 else ""))
        g.reset()
        cannon = ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and ctl.cfg("settings.glider", "Glider") != "None"
        g.run_path((_TB_CANNON if cannon else _TB_WALK) + _TB_END)
        top = g.shot(0, 0, g.w, g.h // 2)
        # Natro's three tunnel colours (grey stone now, green walls, old light grey); measured 2026-12-07: walls
        # (40,80,8), floor (150,150,150), so a little more tolerance than Natro's 15.
        if not any(_colour_block(top, c, 20, 25) for c in ((133, 142, 143), (45, 94, 11), (180, 193, 195))):
            ctl.log("Tunnel Bear: not in the tunnel", "warn")
            continue
        g.run_path("rot l 2\ntap pgdn\ntap pgdn\ntap pgdn\nwait 2")
        _wait_baby_love(g, ctl, "tunnelBear")
        g.run_path("w 27 s\nw 2.5 a")  # back down the tunnel to meet it
        if not any(V.health_bars(g.shot(0, 0, g.w, g.h)) or ctl.sleep(0.25) for _ in range(20)):
            ctl.log("Tunnel Bear isn't there", "info")
            _boss_done("tunnelBear", False, ctl)
            return False
        ctl.status("Fighting Tunnel Bear")
        _watch_death(g)
        g.run_path("tap pgup\ntap pgup\ntap pgup")
        base, dead = _feed_count(g, "tunnel"), False
        for _ in range(120):
            for _ in range(15):  # the bear right in front (screen top goes black): back off a little
                top = g.shot(int(g.w * 0.3), g.offset() + 60, int(g.w * 0.4), int(g.h * 0.2))
                if (top.max(-1) < 20).mean() < 0.6:
                    break
                g.walk(0.9, ["s"])
            if _feed_count(g, "tunnel") > base:
                dead = True
                break
            g.bag_sample()
            g.hotbar("Attacking")
            ctl.sleep(1)
        g.run_path("tap pgdn\ntap pgdn\ntap pgdn")
        if not dead:
            ctl.log("Tunnel Bear fight timed out", "warn")
            _boss_done("tunnelBear", False, ctl)
            return False
        if ctl.cfg("kill.bossLoot.tunnelBear", True):
            ctl.status("Looting Tunnel Bear")
            loot(g, ctl, "w 54 w\nw 81 s")
        _boss_done("tunnelBear", True, ctl)
        return True
    _boss_done("tunnelBear", False, ctl)  # the route missed the tunnel: not again every round
    return False


@_twice("coconutCrab")
def coconut_crab(g, ctl, limit=900):
    """Natro's Coco Crab: into Coconut field, a step right and back, look for its health bar for 5 s, then repeat
    Natro's 24 s dodge cycle with the tool swinging (forward 4; twice: forward 1, 14 two-tile steps left, back 1,
    14 right, one step every 0.31 s; then back 6.5 and wait out the cycle) until the message feed says it was
    defeated or 15 minutes pass (Natro: try again in 30 min then). Not there: look again in 2 hours."""
    from . import vision as V, win
    ctl.status("Coconut Crab")
    g.reset()
    g.goto_field("Coconut")
    g.tap("1")  # Natro: hotbar slot 1 (the sprinkler)
    g.run_path("down d\nwait 1.4\nup d\ndown s\nwait 1\nup s")
    if not any(V.health_bars(g.shot(0, 0, g.w, g.h)) or ctl.sleep(0.25) for _ in range(20)):
        ctl.log("Coconut Crab isn't there", "info")
        _boss_done("coconutCrab", False, ctl)
        return False
    ctl.status("Fighting Coconut Crab")
    _watch_death(g)
    base, t0, dead = _feed_count(g, "crab"), time.time(), False
    checked = [time.time()]

    def until(t, start):
        """Wait until `t` s into the cycle, checking the feed for the kill about once a second."""
        nonlocal dead
        while not dead:
            if time.time() - checked[0] >= 1:
                checked[0] = time.time()
                g.hotbar("Attacking")
                dead = _feed_count(g, "crab") > base
            left = start + t - time.time()
            if left <= 0:
                return
            ctl.sleep(min(left, 0.05))

    win.mouse_move(g.x + 350, g.y + g.offset() + 100)
    win.mouse_button(True)
    try:
        while not dead and time.time() - t0 < limit:
            start = time.time()
            g.walk(4, ["w"])
            until(0.5, start)
            for _ in range(2):
                for side in ("a", "d"):
                    g.walk(1, ["w" if side == "a" else "s"])
                    leg0 = time.time() - start
                    for k in range(1, 15):
                        if dead:
                            break
                        g.walk(2, [side])
                        until(leg0 + k * 0.31, start)
            until(19, start)
            if not dead:
                g.walk(6.5, ["s"])
            until(24, start)
        if dead:
            ctl.status("Coconut Crab: picking up loot")
            ctl.sleep(15)  # Natro waits ~20 s for the drops; the tool keeps swinging
    finally:
        win.mouse_button(False)
    if not dead:
        ctl.log("Coconut Crab fight hit the 15 minute limit", "warn")
        mark("coconutCrab", time.time() - boss_respawn("coconutCrab", ctl) + 1800)
        return False
    ctl.log(f"Coconut Crab fight took {int(time.time() - t0)} s", "info")
    _boss_done("coconutCrab", True, ctl)
    return True


def mondo_due(ctl):
    """Mondo Chick lands in the Mountain Top Field at the start of every hour (UTC, wiki) and is gone 15 minutes later: go
    in the first 12, once an hour, with the bees for that zone."""
    return (bool(ctl.cfg("kill.enabled", True)) and bool(ctl.cfg("kill.bosses.mondo", False)) and time.gmtime().tm_min < 12
            and due("mondo", 1800) and int(ctl.cfg("settings.beeCount", 0) or 0) >= 25)


def mondo_chick(g, ctl):
    """Natro's Mondo ("Kill"): its planter spot in Mountain Top, 14 tiles right, wait for a health bar, stay until it's
    beaten or its time is up, then loot. It loses health by itself, so any hive gets something out of being there."""
    from . import chain, vision as V, win
    mark("mondo")  # first: a trip that goes wrong isn't tried again until the next hour
    bars = lambda: V.health_bars(g.shot(0, 0, g.w, g.h))
    for go in range(4):
        ctl.status("Mondo Chick")
        if go:
            g.at = None
        chain.reset(g, convert=not go)
        g.goto_planter("Mountain Top", convert=not go)
        # Two turns: the whole field in view. After Natro's one the Mondo stood left of the screen and counted as gone
        # with 10 minutes to go (2026-12-24)
        g.run_path("w 14 d\nrot l 2")
        if not any(bars() or ctl.sleep(0.25) for _ in range(20)):
            ctl.log("Mondo Chick is gone" if go else "Mondo Chick isn't there", "info")
            return False
        ctl.status("Fighting Mondo Chick")
        said, base, quiet, died = False, _feed_count(g, "mondo"), 0, False
        win.mouse_move(g.x + 350, g.y + g.offset() + 100)
        win.mouse_button(True)
        try:
            # No health bar in sight: it's off screen, beaten or gone. Natro waits 15 s, but close by its bar is above the
            # screen for longer (it was left with 55,000 HP that way, 2026-12-24). Beating it shows at once in the feed.
            while time.gmtime().tm_min < 16 and quiet < (3 if said else 60) and not died:
                ctl.sleep(1)
                g.hotbar("Attacking")
                now = _feed_count(g, "mondo")
                said, base = said or now > base, now  # (older messages fade away meanwhile)
                quiet = 0 if bars() else quiet + 1
                died = quiet > 2 and g.on_pad()
        finally:
            win.mouse_button(False)
        if not died:
            break
        ctl.log("Died at Mondo Chick; going back", "warn")
        if time.gmtime().tm_min >= 14:
            return False
    else:
        return False
    if time.gmtime().tm_min >= 15 and not said:
        ctl.log("Mondo Chick left", "info")
        return False
    ctl.log("Defeated Mondo Chick", "ok")
    ctl.status("Looting Mondo Chick")
    # Natro goes back over the same half; on to the left covers the whole field in the same time
    loot(g, ctl, "w 7.5 w d\nw 7.5 d\n" + _snake(16, 9, "a"))
    return True


# Rogue Vicious Bee: field: (bees for its zone, then the field's left, right, top and bottom edge in tiles from where the
# way there ends: measured 2026-12-28, landings differ by up to 3). In Natro's order, but Pepper last: it's the only one
# without a cannon (35 s on foot)
VICIOUS = {"Mountain Top": (25, -13.4, 12.6, -6.9, 14.4), "Rose": (15, -11.4, 8.1, -14.4, 13.6),
           "Cactus": (15, -13.4, 15.6, -9.9, 8.6), "Spider": (5, -14.4, 10.6, 0.6, 21.6),
           "Clover": (0, -11.4, 14.6, -15.4, 11.1), "Pepper": (35, -13.9, 11.1, -7.4, 10.6)}


def vicious_fields(ctl):
    bees = int(ctl.cfg("settings.beeCount", 0) or 0)
    return [f for f, v in VICIOUS.items() if ctl.cfg(f"kill.vicious.fields.{f.replace(' ', '')}", True) and bees >= v[0]]


NIGHT = "it's night: looking for a Vicious Bee"


def vicious_due(g, ctl, wait=None):
    """Night, and not hunted yet this night. wait: sleeps between the looks instead of ctl.sleep (another thread's)."""
    if not (ctl.cfg("kill.enabled", True) and ctl.cfg("kill.vicious.hunt", False) and due("vicious", 600)
            and vicious_fields(ctl)):
        return False
    from .vicious import night
    looks = 0
    for _ in range(4):
        dark = night(g.shot(0, 0, g.w, g.h))
        if dark is False or not (dark or looks):
            return False
        looks += dark is True
        (wait or ctl.sleep)(0.7)
    return looks >= 3


def _news_lines(img):
    """[(top, bottom, left, right, "red" or "gold")] of the lines the game writes in red or black on gold in a picture of
    the chat, top to bottom."""
    import numpy as np
    a = img[..., :3].astype(int)
    r, gr, b = a[..., 0], a[..., 1], a[..., 2]
    out = []
    for name, m, least, gap in (("red", r - np.maximum(gr, b) > 110, 12, 3),
                                ("gold", (r > 80) & (gr > 0.65 * r) & (gr < 1.1 * r) & (b < 0.55 * r), 18, 6)):
        on, y = m.sum(1) > least, 0
        while y < len(on):
            end = y
            while end < len(on) and on[end:end + gap].any():
                end += 1
            if 6 <= end - y <= 22:
                xs = np.nonzero(m[y:end].any(0))[0]
                out.append((y, end, int(xs[0]), int(xs[-1]), name))
            y = end + 1
    return sorted(out)


def _chat_vicious(g):
    """What the newest line about it in the chat says: ("at", field) for "[Vicious Bee is attacking <name> in the Cactus
    Field!]" in red (field None: not readable), ("over", "left") for "[Vicious Bee left...]" in red, ("over", "defeated")
    for "[Vicious Bee has been defeated!]" in black on gold, or None. The text is 7 px tall: its red channel, 3x as big,
    was read right in 24 of 26 tries (2026-12-23)."""
    import re
    from difflib import SequenceMatcher
    import numpy as np
    from PIL import Image
    top = 90
    img = g.shot(g.w - 500, top, 390, int(g.h * 0.38) - top)  # (right of it is the red ? button)
    like = lambda words, w, r: any(SequenceMatcher(None, x, w).ratio() >= r for x in words)
    # chat lines start 24 px in; only the newest red one counts, and gold ones after it
    for y0, y1, x0, x1, colour in reversed([r for r in _news_lines(img) if 12 <= r[2] <= 40]):
        if colour == "gold":
            # Black on gold can't be read, but this one is 208 px long with a red party popper at both ends (a sprout's
            # has a green sprout: 0 red pixels there against 28 or more)
            ends = [img[y0:y1, a:a + 34, :3].astype(int) for a in (x0, max(0, x1 - 33))]
            if y1 - y0 >= 14 and 195 <= x1 - x0 <= 215 and all(
                    ((e[..., 0] > 150) & (e[..., 1] < 95) & (e[..., 2] < 130)).sum() >= 20 for e in ends):
                return "over", "defeated"
            continue
        c = Image.fromarray(np.repeat(img[max(0, y0 - 5):y1 + 5, :, :1], 3, 2).astype(np.uint8))
        big = Image.new("RGB", (c.width * 3 + 40, c.height * 3 + 40), tuple(int(v) for v in np.median(np.asarray(c), (0, 1))))
        big.paste(c.resize((c.width * 3, c.height * 3), Image.BICUBIC), (20, 20))
        words = re.findall(r"[a-z]+", " ".join(t for t, _ in ocr.read(np.asarray(big), scale=1)).lower())
        if x1 - x0 > 200:  # "[Vicious Bee left...]" is 97 px long, the other one 345
            if like(words, "attacking", 0.6) or like(words, "vicious", 0.6):
                at = max(((SequenceMatcher(None, w, f.split()[0].lower()).ratio(), f) for f in VICIOUS for w in words), default=(0, None))
                return "at", at[1] if at[0] >= 0.7 else None
            return None
        else:
            return ("over", "left") if like(words, "vicious", 0.6) or like(words, "left", 0.7) else None
    return None


def _feed_vicious(g):
    """The same from the game's own messages, which need no chat: bottom right, and the panel on the right while it attacks.
    A gifted one's count too. ("at", field), ("over", "left" or "defeated") or None; the newest one is the lowest."""
    from difflib import SequenceMatcher
    for x, y, w, h in ((g.w - 370, g.h - 141, 370, 137), (g.w - 260, g.h // 2 - 60, 260, 161)):
        text = " ".join(t for t, _ in ocr.read(g.shot(x, y, w, h), scale=2)).lower()
        found = [(m.start(), "at", m[1]) for m in re.finditer(r"v\w{4,7} bee is at\w+.{0,60}? in the (\w+)", text)]
        found += [(m.start(), "over", "left" if m[1] == "left" else "defeated")
                  for m in re.finditer(r"v\w{4,7} bee (left|has been def)|from (?:gifted )?v\w{4,7} bee", text)]
        if found:
            _, kind, what = max(found)
            if kind == "over":
                return kind, what
            like, field = max((SequenceMatcher(None, what, f.split()[0].lower()).ratio(), f) for f in VICIOUS)
            return kind, field if like >= 0.7 else None
    return None


def vicious_hunt(g, ctl):
    """Look over every ticked field for the thorn a Vicious Bee hides under and go straight to it, until the game says
    where one attacks (you, or anyone else); then fight it there, stepping out of the red circles its thorns come up in,
    until the game says it's over. Returns True if it was beaten."""
    import threading
    from . import chain, textcap, vicious, win
    mark("vicious")
    fields, t0 = chain.round_trip(g, vicious_fields(ctl)), time.time()
    if not fields:
        return False
    if len(fields) > 1:
        ctl.log(f"Vicious Bee: looking in {', '.join(fields)}", "info")
    news = {"now": None, "left": False}
    done = threading.Event()

    def tell(now):
        news["now"], news["left"] = now, now == ("over", "left")

    def watch():
        """Only what's new counts: the chat still shows the attack after the messages said it's over."""
        feed = chat = before = None
        while not done.wait(1 if there() else 0.3):  # (reading slows down the looks for red circles)
            try:
                now = _feed_vicious(g)
                if now and now != feed:
                    tell(now)
                feed = now
                now = _chat_vicious(g) if g.chat_open() else None
            except Exception:
                continue
            if now and before and now[0] == before[0]:  # twice the same; a line that scrolled away changes nothing
                if now != chat and (now[1] or not chat or chat[0] != now[0]):
                    old, chat = not chat and now[0] == "over", now  # (the first thing it shows: from before)
                    if old:
                        pass
                    elif not news["now"] or news["now"][0] != now[0] or now[1]:
                        tell(now)
            before = now

    there = lambda: bool(news["now"]) and news["now"][0] == "at"

    def go(field):
        chain.reset(g, convert=False)  # night is only 2.5 minutes
        ctl.status(f"Vicious Bee: to {field}")
        g.goto_field(field, convert=False)
        g.tilted = 2  # look down at the field, as Zephyr does (the next reset puts it back)
        g.tap("pgup", g.tilted)
        return vicious.Walker(g, ctl, VICIOUS[field][1:], field)

    def arm():
        """For the fight only: they'd cover the field, or fill it with tokens, while looking for the thorn."""
        textcap.chat_on(g, ctl)
        win.mouse_move(g.x + 350, g.y + g.offset() + 100)
        win.mouse_button(True)

    def search(me):
        """A look over the field from where you land, then one from further down for what was below the screen, and
        straight to a thorn in sight (owner, 2026-12-28: walking Natro's lanes took 18 s a field)."""
        # (the picture ends 6 tiles below you, and further to the left than to the right: the message panel's there)
        for x, y in ((0, 0), ((me.box[0] + me.box[1]) / 2 + 1.4, me.box[3] - 5.6)):
            me.to(x - me.at[0], y - me.at[1])
            if me.wake(there):
                return

    threading.Thread(target=watch, daemon=True).start()
    frames = g._start_capture()  # "Capture training frames"
    try:
        for field in fields:
            if time.time() - t0 > 300:
                ctl.log("Vicious Bee: 5 minutes are up", "info")
                break
            me = go(field)
            ctl.status(f"Looking for a Vicious Bee in {field}")
            search(me)
            if there():
                at = news["now"][1] or field
                if at not in fields:
                    ctl.log(f"A Vicious Bee is in {at}, which isn't ticked", "info")
                    return False
                ctl.log(f"Vicious Bee in {at}", "ok")
                if at != field:
                    me = go(at)
                arm()
                ctl.status(f"Fighting the Vicious Bee in {at}")
                t1, looked, aside = time.time(), 0.0, 0
                while time.time() - t1 < 300 and there():
                    aside += me.aside(follow=True)
                    ctl.sleep(0.03)
                    if time.time() - looked > 1.5:
                        looked = time.time()
                        g.hotbar("Attacking")
                        if there() and g.on_pad():  # died: back for the rest of it
                            me = go(at)
                            arm()
                over = not there()
                ctl.sleep(2)  # a few more looks at what it says
                won = over and not news["left"]
                ctl.log(("Defeated the Vicious Bee" if won else "The Vicious Bee left" if over
                         else "Vicious Bee: 5 minutes of fighting are up") + f" (stepped out of {aside} red circles)", "ok" if won else "info")
                return won
        else:
            ctl.log("No Vicious Bee in the ticked fields", "info")
        return False
    finally:  # (the chat is closed by the next reset)
        done.set()
        frames.clear()
        win.mouse_button(False)


def bosses_due(g, ctl):
    for boss, fn in (("tunnelBear", tunnel_bear), ("kingBeetle", king_beetle),
                     ("coconutCrab", coconut_crab)):  # Natro's order
        if boss == "coconutCrab" and int(ctl.cfg("settings.beeCount", 0) or 0) < 35:
            continue  # Coconut field is in the 35 Bee zone
        if ctl.cfg(f"kill.bosses.{boss}", False) and due(boss, boss_respawn(boss, ctl)):
            fn(g, ctl)


def upcoming(ctl):
    """[{name, type, eta seconds}] of enabled collectibles and bug runs, soonest first (dashboard Up next)."""
    now, t, out = time.time(), _load(), []
    wait = boost_left() if ctl.cfg("boost.waitForBoost", False) else 0
    for name, (label, cooldown, _, _) in COLLECT.items():
        if ctl.cfg(COLLECT_KEY[name], False):
            out.append({"name": label, "type": "collect",
                        "eta": max(0, t.get(name, 0) + cooldown - now, wait if name in BOOST_FIELDS else 0)})
    if ctl.cfg("kill.bosses.mondo", False):
        out.append({"name": "Mondo Chick", "type": "kill", "eta": 0 if mondo_due(ctl) else 3600 - now % 3600})
    for m in BUGS:
        if ctl.cfg(f"kill.bugs.{m}", False):
            out.append({"name": f"Bug run: {m.title()}", "type": "kill",
                        "eta": max(0, t.get(f"bug_{m}", 0) + respawn(m, ctl) - now)})
    return sorted(out, key=lambda x: x["eta"])


def run_due(g, ctl):
    """Called by the main loop between gathering rounds, in the order of Settings › Task priority. Planters go
    first whenever one is ready to harvest or a planter slot is empty (owner, 2026-12-08)."""
    from . import planters, quests

    def kill():
        if ctl.cfg("kill.enabled", True):
            bug_run(g, ctl)
            bosses_due(g, ctl)

    steps = {"Planters": lambda: planters.run_due(g, ctl), "Quests": lambda: quests.run_due(g, ctl),
             "Mondo": lambda: mondo_due(ctl) and mondo_chick(g, ctl),
             "Bug run": kill, "Collect": lambda: ctl.cfg("collect.enabled", True) and collect_due(g, ctl)}
    order = [k for k in (ctl.cfg("settings.priority") or []) if k in steps]
    order += [k for k in ("Mondo", "Collect", "Quests", "Bug run", "Planters") if k not in order]
    if "Quests" in order and "Bug run" in order and order.index("Quests") > order.index("Bug run"):
        order.remove("Quests")  # quests first: they can make mobs due for the bug run
        order.insert(order.index("Bug run"), "Quests")
    if ctl.cfg("progress.on", False) and "Quests" in order:
        order.remove("Quests")  # Auto Progress does them, by its own plan
    if planters.needs_work(ctl):
        order.remove("Planters")
        order.insert(0, "Planters")
    if vicious_due(g, ctl):  # before anything else: night is short
        vicious_hunt(g, ctl)
    for k in order:
        steps[k]()
    if quests.beesmas_on(ctl):
        quests.get_beesmas(g, ctl)
    if ctl.cfg("rbc.auto", False) and due("rbc", float(ctl.cfg("rbc.everyHours", 22) or 22) * 3600):
        from . import rbc
        ok, missing = rbc.ready(g, ctl)
        if ok:
            mark("rbc")  # before it starts: a run that goes wrong isn't tried again (and no second pass) until next time
            rbc.run_all(g, ctl)
        elif due("rbc_waiting", 1800):  # the macro goes on gathering, which builds both up
            mark("rbc_waiting")
            ctl.log(f"Robo Bear Challenge is due; waiting for {missing}", "info")
    from . import misc
    if ctl.cfg("boost.windShrine", False) and due("windshrine", max(1, float(ctl.cfg("boost.windShrineHours", 1) or 1)) * 3600):
        misc.wind_shrine(g, ctl)
        mark("windshrine")  # tried: don't walk there again before the next interval either way
    misc.answer_amulet_prompt(g, ctl)  # boss drops can leave a keep/replace prompt open
