"""Bee Swarm actions: reset, travel, gather, convert. Coordinates are relative to the Roblox client area."""
import math
import re
import threading
import time
from collections import Counter
from pathlib import Path

import numpy as np

from . import vision as V
from . import win

# ------------------------------------------------------------------ paths
# One step per line (all distances in tiles, 1 tile = 4 studs, all speed-compensated):
#   w <tiles> <keys...> [hops<N>]  hold keys, walk, release; straight legs glide (at most N hops)
#                                                                        go <tiles>      walk with whatever is held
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
# Last stretch to the hive: from the back wall, walk along it to the red-cannon (ramp) end, step back into the lane
# (2.9 tiles off the wall: hive stands with skins stick out and catch you closer in), then find_hive_slot() works
# left along the row until the Make Honey prompt shows.
# All 2.9 tiles back into the lane first (owner 2026-12-19: 3.2 a bit far; going right flat against the wall snags),
# then right to the ramp. With only 1 or 1.5 back before going right it stayed stuck in the gap beside an empty hive
# or on a hive's edge (Pine Tree, Clover, Stump; frames 2026-12-23).
HOME = "w 2.9 s\nhere hive\nw 35 d"  # (here: often in front of your own hive already, 2026-12-31)
HOME_WALL = HOME
# Fields where the look-down mode re-aligns on the field itself each pattern loop (arrival camera keys): walk into
# the solid `wall`, then toward the `edge` until grass shows, then `up` tiles back from the edge and `in` tiles away
# from the wall = the start spot. Pine Tree: the left wall is solid its whole length; the bottom edge is grass
# (24 tiles down the wall, measured 2026-12-09). No sprinkler needed (a second Supreme Saturator looks like yours).
# box = where the field is, in tiles from the anchored start spot (x right, y down = s), 1 tile in from its edges:
# the token chaser only goes for tokens inside it
# up 10: tried 8 (2026-12-10) and the route's lower-left then passed behind the tree by the wall, which hides you
# from the camera and reads as "off the field" (20 of 33 false exits in one run).
# in 7 (was 4; owner 2026-12-10: sprinkler "not so close to the wall"). Measuring the width to start mid-field
# failed: 1-tile steps undercount (start ran out by Pumpkin), and walking it continuously starts right behind the
# tree by the wall, whose leaves read as "off" after 2-3 tiles.
# box: the field around the start, for the token chaser (the chase also stops if it steps off the field)
# up 12 (owner 2026-12-10: "more in the middle ... rather than bottom left"; the field model now catches real exits)
EDGE_ANCHOR = {"Pine Tree": {"wall": "a", "edge": "s", "up": 12, "in": 9, "box": (-8, 7, -15, 12)}}
# Zephyr's spot across the field (0 = the wall, 1 = the far edge), held by field_align from the field model's
# picture each loop; the full wall re-align (edge_anchor) only every REALIGN_EVERY loops, for the up-down drift
# (0.6 until 2026-12-23: in 1,400 saved frames every way out was over the far edge or the bottom, never the wall's side)
ALIGN_FRAC, REALIGN_EVERY = 0.54, 4
# A leg stops this many tiles from the field's edge, plus what you still cover in EDGE_LAG seconds. PIC_DELAY: a picture
# shows where you were this long ago (measured in Pine Tree, 6,900 pairs of looks, 2026-12-24)
EDGE_GAP, EDGE_LAG, PIC_DELAY = 0.8, 0.08, 0.07
# Zephyr: Duped's look-down view (PgUp x2, turns 0, shift-lock on), as fractions of the window: your feet on screen
# (1920x1009: the character is the one thing that never moves on screen, x ~938, hat 477 to feet 577, from 250
# gather frames) and about how many pixels one tile is near you (42-47 px; research/frames/measure_tiles_t2).
PLAYER_SPOT, TILE_PX = (0.489, 0.572), 0.044
# The look-down camera's perspective (2026-12-20, from the flower grid in 265 Strawberry frames,
# research/frames/petal_straw_1220): a tile is TILE_SLOPE * (y - horizon) px wide at screen row y (33 px at row 260,
# 61 px at 835 of 1009), the horizon is 0.414 of the height above the screen's top, and with Roblox's 70 degree field
# of view the tile rows' heights matched too (within 1 px, top to bottom). The flat 44 px/tile guess put the field's
# far side at 7 tiles when it's 11: walks to far petals fell short.
HORIZON, TILE_SLOPE, FOV = -0.414, 0.0487, 70


# The sprinkler's glow sits above the ground: standing level with it, ground() puts it this far "down" (2026-12-22)
GLOW_UP = -1.7
FENCE_FIT = 0.74  # _find_in_field: how well the outline must fit (its place is known to a few tiles there)
SPRINKLER_OFF = 6  # tiles the added-up spot may be wrong by after a petal chase


GUILD_ROW, GUILD_TILE = 617, 28  # face_guild_door: the pad's row when level with it, rows per tile (of 1009)


def ground(sx, sy, w, h):
    """Screen point -> (tiles right, tiles down) on the ground from your feet, for the look-down camera (PgUp x2,
    zoomed out, turns 0). None at or above the horizon."""
    yh = HORIZON * h
    if sy <= yh + 1:
        return None
    f = h / 2 / math.tan(math.radians(FOV / 2))
    a = f / (TILE_SLOPE * math.cos(math.atan((h / 2 - yh) / f)))  # ground rows: tiles = a / (y - horizon) + const
    px, py, cx = PLAYER_SPOT[0] * w, PLAYER_SPOT[1] * h, w / 2
    return ((sx - cx) / (TILE_SLOPE * (sy - yh)) - (px - cx) / (TILE_SLOPE * (py - yh)),
            a / (py - yh) - a / (sy - yh))


def on_screen(right, down, w, h):
    """ground() the other way: tiles right and down from your feet -> screen point (beyond the view's far end: its horizon)."""
    yh, f = HORIZON * h, h / 2 / math.tan(math.radians(FOV / 2))
    a = f / (TILE_SLOPE * math.cos(math.atan((h / 2 - yh) / f)))
    px, py, cx = PLAYER_SPOT[0] * w, PLAYER_SPOT[1] * h, w / 2
    sy = yh + a / max(1e-6, a / (py - yh) - down)
    return cx + TILE_SLOPE * (sy - yh) * (right + (px - cx) / (TILE_SLOPE * (py - yh))), sy


def world(right, down, yaw):
    """Tiles right and down on the screen -> studs (x, z) on the map, with the camera `yaw` turns from facing the hives."""
    t = -math.pi / 4 * yaw
    lx, lz = math.sin(t), math.cos(t)  # where the camera looks
    return -4 * (right * lz + down * lx), 4 * (right * lx - down * lz)


def petal_order(spots, start, n=5):
    """The petal to go for next: first stop of the shortest walk through the nearest n (every order tried, n! is
    120). Greedy nearest-first zig-zagged across a pop's scatter and left the far side for last."""
    near = sorted(spots, key=lambda p: math.dist(p, start))[:n]
    if len(near) < 2:
        return near[0] if near else None
    from itertools import permutations
    best = min(permutations(near), key=lambda o: math.dist(start, o[0]) + sum(map(math.dist, o, o[1:])))
    return best[0]
# where the BOTTOM of a token's ring shows when you stand under it, in tiles from your feet (x right, y down).
# From the owner's own boxes (Hive Mind's model boxes the whole ring): the 17 rings drawn around the character had
# their bottom at y ~582 (feet 577) and their middle ~24 px right of it (2026-12-10). Owner, watching the test with
# the feet on the ring's bottom: line the HEAD up with it instead (head ~y 510 at 1009 high = 1.5 tiles up).
UNDER = (0.5, -1.5)
CHASE_ALL = 25  # seconds one stop may spend chasing token after token (8 s at most for each)
CHASE_CONF = 0.5  # model confidence for a token to chase (0.6 missed too many, owner 2026-12-10)
# how close counts as "under it": the owner's 210 Collected? answers (2026-12-11) had the token being collected in 95%
# of the frames where it was within 1.5 tiles of the aim (139/146), and often even 2-3 tiles off. It used to step on
# until within 1 tile, and that fine-tuning ended in "couldn't get closer" (301 times overnight).
UNDER_R = 1.5
CAM_LAG = 0.16  # s the game's camera trails you (measured on 11 recorded chases, 2026-12-25)
STAND_SECS = 1.6  # under a duped token for 1 s activates it (wiki, Digital Bee); 1.6 s = the owner's pick
# Petal quests (owner, 2026-12-19): walk onto blooms in view, wait for them to pop, then walk a square around the
# spot where the petals land. Hive Mind's own bloom model (models/blooms_hivemind.onnx, tools/label/train.py blooms;
# 0.9 F1 on blooms at 0.4-0.55 on the owner's held-back frames). Fuzzy's BloomsAI circles 3.5 tiles for 5 s.
BLOOM_CONF, BLOOM_NEAR, POP_SECS, PETAL_RING = 0.5, 1.5, 8, 3.5
# petals score lower than blooms (small, often half hidden; the model was right 80-90% of the time from 0.25 up),
# and a pop scatters them well past the ring: pick them up one by one for up to PETAL_SECS (owner 2026-12-20:
# "it missed SOOO many petals" with the old 3 steps)
PETAL_CONF, PETAL_SECS = 0.4, 20  # 0.4: the Blooms 2 model's best petal F1 (0.80; 2026-12-20)
# _pick_petals' memory: a sighting within PETAL_MATCH tiles of a remembered petal is that petal; walking within
# PETAL_GOT tiles of one picks it up
# a quest gather reads the open Quests menu this often (game._watch_quest)
QUEST_LOOK = 3
PETAL_MATCH, PETAL_GOT = 1.5, 0.5  # 0.5: run right onto it (owner 2026-12-21: "chase them more accurately")
# Jump + glide on straight route legs (owner 2026-12-11). Measured with the Glider at move speed 32 on the hive row
# (ramp end -> the step by the Clubhouse, ~50 tiles; walking 6.3-6.9 s; times from recorded frames,
# research/frames/run_glide_*): press space, let go after 0.08 s, press again GLIDE_OPEN s after the jump to open
# the glider; it lands ~1.0-1.1 s after the jump. Two hops then walking the rest, glider opened at:
#   0.2 s: 6.4-7.2 s (slower than walking)   0.35 s: 4.8-5.9 s (fast but uneven)   0.5 s: 5.71/5.74/5.74 s
#   0.65 s: 5.7-6.4 s.   A 1.1 s hop cycle was no better than 1.3 s.
# So a hop (GLIDE_HOP s, jump to jump) saves ~0.36 s = covers ~13.3 tiles = GLIDE_X times what walking covers in
# that time. A hop only starts when it fits with GLIDE_END tiles to spare, so every leg ends walking (legs that end
# against a wall or step still stop there: a hop clears low steps and fences).
# Hops in a leg = floor((leg - GLIDE_END) / (GLIDE_X * GLIDE_HOP * tiles per second)); time saved ~0.36 s each.
# ponytail: one measured hop length scaled by walk speed; re-measure with research/ext/glide_calib.py (+ the frame
# timing in its notes) if speed gear or a different glider changes how far a hop carries you.
GLIDE_OPEN, GLIDE_HOP, GLIDE_X, GLIDE_END = 0.5, 1.3, 1.28, 3
# No hop above this speed (studs/s): the hop length was measured at 32 and is only a guess at Haste x7-x10. At 56+ walks
# home with hops found the hive 39 times and missed it 47, without hops 84 and 9 (debug.log to 2026-12-21).
GLIDE_MAX_V = 40
DIRS = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}
OPPOSITE = {"w": "s", "s": "w", "a": "d", "d": "a"}
SATURATOR = np.array([1, 216, 255])  # the sprinkler's glowing cyan top (Natro's fdc "saturator" bitmap)
SLOT_GAP = 9.2  # tiles between neighbouring hive pads. Facing the hives, slot 1 is on the right (by the ramp).
_RED_SIDE = "ramp\nw 67.5 s a\nrot r 4\nw 31 w\nw 7.8 a\nw 10 s\nw 5 d\nw 1.5 w\nw 60 a"  # shared start
_COCONUT = ("ramp\ndown d\nhop\ngo 30\nup d\njump 0.3\n"
            "w 4 d\nw 5 w\nw 3 d\njump 0.3\nw 6 w\nw 2 a w\nw 8 w\ndown w d\ngo 11\ndown space\nup d\n"
            "wait 0.2\nup space\nwait 1.1\njump 0.2\ngo 4\nagain\ngo 12")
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
    # 33 right (Natro's older value), not 42: from the arrival spot, 41.6 tiles left of the ramp, 42 went up past it
    # (2026-12-23). The 35 along the hives still reaches the ramp from the far side of the field.
    # 2.5 s: along Dandelion's top fence the lamp post is in the way; pressed to the fence it got caught there (the alt, 6 times
    # in the night of 2026-12-31; Clover's way home comes past it too)
    "Dandelion": "rot r 2\nw 13.5 w\nw 2.5 s\nw 33 d\nw 30.5 w\nw 3 s\nw 35 d\nw 1.2 s",
    "Mushroom": "w 13.5 w\nw 27 a\nrot l 4\nw 11.5 a\nw 72 w\n" + HOME,
    "Blue Flower": "w 18 d\nw 8 a\nw 65 w\nw 10 d\nw 4 s\nw 3 a\nrot r 2\nwait 0.2\ntap e\nwait 1.5\nw 5 d\nw 2 a\nw 5 s a\nw 22 a\nw 3 d\nw 8 s\nw 10 a\nw 10 d\nw 5 w\nw 4 s",
    # 26 w: from its bottom 18 fell short of the wall, so it came out too low, at the shop stand beside Dandelion (2026-12-31)
    "Clover": "w 26 w\nw 36 d\nw 4.5 s\nw 25 d\nw 2.5 s\nw 25.5 d\nw 38.5 w\n" + HOME,
    "Bamboo": "w 15 a\nw 25 w\nw 7 d\nw 5 s\nw 15 d\nw 3 w\nw 17 d\nw 8 a\nw 8 d\nw 45 w\nw 10 d\nw 4 s\nw 3 a\nrot r 2\nwait 0.2\ntap e\nwait 1.5\nw 5 d\nw 2 a\nw 5 s a\nw 22 a\nw 3 d\nw 8 s\nw 10 a\nw 10 d\nw 5 w\nw 4 s",
    "Spider": "w 22.5 w\nw 27 a\nrot l 4\nw 64 w\nw 5.5 w d\nw 36 w\n" + HOME,
    "Strawberry": "rot l 2\nw 12 s\nw 15 s a\nw 18 a\nw 15 w\nw 6 a\nw 95 w\n" + HOME,
    "Pineapple": "w 18 w\nw 31.5 d\nw 4 a\nw 10 s\nw 4 d\nrot l 4\nw 60 w\nw 5.5 s\nw 10 d\n" + _YELLOW_CANNON + "\n" + HOME,
    "Stump": "w 40.5 d\nrot r 2\nw 22.5 d\nw 22.5 s\nw 13 d\nw 40.5 w\nw 5.5 s\nw 10 d\n" + _YELLOW_CANNON + "\n" + HOME,
    "Cactus": "w 8 s\nw 10 a s\nw 14.5 s\nw 28 a\nw 36 w\nw 3 d\nw 4 w\nw 4 a\nw 27 w\nw 2.75 w a\nw 90 w\n" + HOME,
    # hops4: uphill to the mountain top a 5th hop landed against the top step (owner 2026-12-11: walk it instead)
    # 32 w: up to the low wall at the front of Polar Bear's ledge, which stops you. With 18 counted it came up short now and then (3 of
    # 37, 2027-01-01), went right too early and took off far left of the line, or before the edge
    "Pine Tree": "w 31 w\nw 75 d hops4\nrot l 4\nwait 0.05\nw 20 w\nw 3 w a\nw 32 w\nw 15 d\nw 2 a\ndown w\ngo 3\njump 0.2\ngo 108\nup w\n" + HOME_WALL,
    "Pumpkin": "w 9 d\nrot l 4\nw 9 s\ndown s a\nwait 2\njump 0.2\nwait 2\nup s a\nw 36 w\nw 4.5 w d\nw 4.5 w a\nw 27 w\nw 3 w a\nw 85.5 w\n" + HOME,
    "Rose": "w 12 w\nw 20 a\nw 8 d\nrot l 2\nw 35 a\nw 41 w\nw 9 a\nw 28 w\nw 8 a\nw 6 w a\nw 6 w\nw 3 s\nw 35 d\nw 1.2 s",
    # after gliding off the mountain (the 100-tile leg) no more glide hops: they bounced off the back wall and
    # went too far (owner, 2026-12-14)
    "Mountain Top": "w 3 s\nw 1 a\n" * 15 + "w 36 w d\nw 100 w\nw 32 d hops0\nw 37 w hops0\nw 2 s\nw 35 d hops0\nw 1.2 s",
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
    "Pineapple": "ramp\nw 67.5 s a\nrot r 4\nw 30 w\nw 20 w d\nrot r 2\nw 43.5 w\nw 20.5 d\nw 6 w\nrot l 2\nw 66 w\nw 19 w a\nw 12 a\nw 7 s d",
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
# the jump to the hive wall vs 11.6 s walking), then to the back wall. 28 tiles, not 16: some glides land 12 short of it
# (5 of the 12 misses until 2026-12-31), and the wall stops you.
GLIDE_HOME = {
    "Pine Tree": TO_HIVE["Pine Tree"].replace("jump 0.2\ngo 108\nup w\n",
                                              "jump 0.2\nwait 0.3\nup w\ntap space\nwait 5\nw 28 w\nhives\n"),
}
# Cannon flights: fire, then timed steering; "tap space" twice in the air opens the glider/parachute.
_FIRE = "cannon\ndown e\nwait 0.1\nup e"
# Roblox moves you by at most 1/15 s for each picture it draws: under 15 a second, or with a short freeze, a flight runs slower than
# the clock (up to 0.55 s in the first 2.1 s; Pineapple came down short, on the ledge at the mountain, 2 of 7, 2027-01-01).
# So the steering goes by the clock, and waits longer by what such a freeze cost (owner's idea).
AIR_STEP = 1 / 15
AIR_USUAL = 0.06  # the routes were tuned on a PC that lost this much of a flight: only what's lost beyond it is added


def _glider(t):
    """Open the glider `t` seconds into a cannon flight. It takes two presses. Right after each other they now and then counted as one
    on a slow PC, and then it stayed shut (Spider, 2026-12-31): the first comes early. 0.34: the glider opens at the same moment
    as with two presses in a row after `t`."""
    return f"wait 0.5\ntap space\nwait {t - 0.34:.3f}\ntap space"


TO_FIELD_CANNON = {
    "Blue Flower": _FIRE + "\ndown a\n" + _glider(0.675) + "\nwait 1.84\nup a\nwait 1.25\ntap space\nrot l 2\nwait 1",
    "Bamboo": _FIRE + "\ndown a\n" + _glider(1.25) + "\nwait 0.84\nup a\nwait 1.2\ntap space\nrot l 2\nwait 2\nw 5 d",  # (d: off the snow ledge beside the field, 2 landings of 3 on 2026-12-31)
    "Cactus": "cannon\nrot r 3\ndown e\nwait 0.1\nup e\ndown w\n" + _glider(0.967) + "\nup w\nwait 2.44\ntap space\nwait 1.5\nrot l 3",
    "Clover": "cannon\nrot l 1\ndown e\nwait 0.1\nup e\ndown w\n" + _glider(1.1) + "\nup w\nwait 3.607\ntap space\nrot r 1\nwait 1.5",
    "Mountain Top": _FIRE + "\nwait 2.8\nw 6 w\nw 1 d",
    "Pine Tree": _FIRE + "\ndown d s\n" + _glider(0.925) + "\nwait 4.34\nup s\nwait 0.5\nup d\ntap space\nrot l 4\nwait 2",
    "Pineapple": _FIRE + "\ndown a\n" + _glider(1.85) + "\nwait 2.59\nup a\ndown s\nwait 1.15\nup s\ntap space\nrot r 4\nwait 2",
    # 0.3 (was 0.6): it flew into the wall behind the field, and 2 of 4 times over it, onto the ledge (2026-12-31)
    "Pumpkin": _FIRE + "\ndown d s\n" + _glider(0.95) + "\nwait 2.54\nup d\nwait 0.5\nup s\nwait 0.3\ntap space\nrot l 4\nwait 1.5",
    # (E alone first, then the steering: with both at once it stepped away from the cannon before E counted, 2026-12-31)
    "Rose": "cannon\nrot r 2\ndown e\nwait 0.1\nup e\ndown w\n" + _glider(0.58) + "\nup w\nwait 2.89\ntap space\nwait 2",
    # 0.925 (was 1.075): that came down 18 studs from the back edge, and 0.1 s of lag put it on the ledge behind (2026-12-31)
    "Spider": _FIRE + "\ndown s\n" + _glider(0.925) + "\nup s\nwait 0.3\ntap space\nrot r 4\nwait 2",
    "Strawberry": _FIRE + "\ndown d s\n" + _glider(0.7) + "\nwait 1.54\nup d s\ntap space\nrot r 2\nwait 2",
    "Stump": _FIRE + "\ndown a\n" + _glider(1.85) + "\nwait 2.59\nup a\nrot l 2\ndown w a\nwait 0.9\nup a\nwait 1.65\nup w\ntap space\nwait 1",
}
# Planter spots by cannon. Natro's own planter flights differ from the field flights we tuned and missed
# (Blue Flower landed in Bamboo, Bamboo walked into a bamboo stalk). Our field flights land where the walking
# field route ends, facing the same way, so: tuned flight + the end of Natro's walking planter route (run into
# a corner, step out), converted to start from that landing spot and camera.
_PLANTER_TAIL = {
    "Blue Flower": "w 15 w\nw 20 a\nw 20 w\nw 10 s\nw 4 d",  # 4 d: off the yellow side wall
    "Bamboo": "w 30 w\nw 20 a\nw 3 w\nw 1 d\nw 3 s",
    "Cactus": "w 30 a\nw 5 w\nw 3 d",
    "Clover": "w 1 w\nw 20 w a\nw 3 w\nw 3 a\nw 5 d\nw 10 d w\nw 3 s",
    "Mountain Top": "w 0 w\nw 0 d",  # (just the step out)
    "Pine Tree": "w 20 a w\nrot l 2\nw 9 d\nw 9 w\nw 3 a\nw 3 s",
    "Pineapple": "w 19 w a\nw 12 a\nw 7 s d",  # 12 a: it stopped 7 tiles before the side wall (owner, 2026-12-31)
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


def split_route(route, tiles):
    """A walking route in two: the way there, and its last `tiles` tiles."""
    lines, end = route.split("\n"), []
    while lines and tiles > 0:
        op, *a = lines.pop().split()
        if op == "w" and float(a[0]) > tiles:
            lines.append(" ".join(["w", f"{float(a[0]) - tiles:g}", *a[1:]]))
            a[0] = f"{tiles:g}"
        end.insert(0, " ".join([op, *a]))
        tiles -= float(a[0]) if op == "w" else 0
    return "\n".join(lines), "\n".join(end)


class NoRoblox(Exception):
    pass


class Broken(Exception):
    """Something the macro relies on stopped working (prompt never seen, picture no longer matches). The
    macro stops and the GUI shows the message, which says what to do."""


class Lost(Exception):
    """Gathering isn't adding pollen, so the character isn't where it should be."""


class ResetFailed(RuntimeError):
    """No hive pad after 5 resets: the server may be gone (app.Macro.run looks, and rejoins)."""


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
        self._bar_t = 0  # when the bar was last looked for without finding it
        self.bar_votes = Counter()  # bar height readings for this window size; the most common one wins
        self._bag_watch = None  # while gathering: the "until bag %" limit; walks then sample the bag (bag_sample)
        self._bag, self._bag_t, self._bag_full, self._bag_since = [], 0.0, None, None
        self._swing_t = 0.0  # when the held click was last pressed again (swing)
        self.tilted = 0  # PgUp presses of Zephyr's look-down since the last respawn
        self.at_home = False  # just walked home to the hive: a cannon route can start without a reset

    # ---------------------------------------------------------- window and screen
    def refresh(self, restore=True):
        """restore=False for background reads (the Dashboard's status, What Next?'s honey): a minimized Roblox is
        left alone (raises NoRoblox) instead of popping back up (owner, 2026-12-11)."""
        self.hwnd = win.find_roblox()
        if not self.hwnd:
            raise NoRoblox("Roblox window not found")
        if win.user32.IsIconic(self.hwnd) and not restore:
            raise NoRoblox("Roblox is minimized")
        if win.user32.IsIconic(self.hwnd):  # minimized: screenshots need it on screen; restore its own size
            win.user32.ShowWindow(self.hwnd, 9)  # (only a rejoin maximizes Roblox: reconnect.rejoin, owner 2026-12-11)
            self.ctl.sleep(0.5)
        self.x, self.y, self.w, self.h = win.client_rect(self.hwnd)
        if self.size != (self.w, self.h):  # resized: the bar may have moved, start the vote again
            self.size, self.oy = (self.w, self.h), None
            self.bar_votes.clear()
        return self

    def clock(self):
        """time.time() without the time spent paused: walked distances and gather minutes are counted with it."""
        return time.time() - getattr(self.ctl, "paused_total", 0)

    def shot(self, x, y, w, h, size=None):
        return V.grab(self.x + x, self.y + y, w, h, size)

    def vote_bar(self):
        """Add one reading of the bar's height (the bar is see-through, so a light background can fool a
        single reading; readings from different views outvote it)."""
        y = V.bar_top(self.shot(self.w // 2 + 30, 0, 1, 140)[:, 0])
        # Only where the Pollen box's top and bottom both are (row 31 alone is still in the box from 0): Start on a
        # disconnected Roblox measured 0 on that screen and kept it, so trips ended with "No pollen gained" and the
        # balloon was hardly emptied (2026-12-25)
        if y is not None and all((V.pollen_fill(self._pollen_row(y, r)) or (0, 0))[1] > 150 for r in (8, 31)):  # (221 wide)
            self.bar_votes[y] += 1
            self.oy = self.bar_votes.most_common(1)[0][0]

    def offset(self):
        """Top of the Honey/Pollen bar, found by colour (no text reading, so font changes don't matter)."""
        if self.oy is None:
            if time.time() - self._bar_t < 5:
                return 21
            self._bar_t = time.time()
            for _ in range(5):
                self.vote_bar()
                self.ctl.sleep(0.05)
            if self.oy is None:  # not in the game yet: a guess, measured again in 5 s
                return 21
        return self.oy

    def to_front(self):
        """After a pause: Roblox in front again before the held keys go down. The mouse goes to its hold spot first:
        moved while shift-lock is on and Roblox is in front, it turns the camera."""
        hwnd = win.find_roblox()
        if hwnd and win.user32.GetForegroundWindow() != hwnd:
            x, y, _, _ = win.client_rect(hwnd)
            win.mouse_move(x + 350, y + (self.oy or 21) + 100)
            win.activate(hwnd)

    def focus(self):
        self.refresh()
        win.activate(self.hwnd)
        win.mouse_move(self.x + 350, self.y + self.offset() + 100)

    def _pollen_row(self, oy=None, row=31):
        # Row 31 below the bar's top edge: inside the Pollen box, under the digits.
        return self.shot(self.w // 2 + 40, (self.offset() if oy is None else oy) + row, 260, 1)[0]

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

    def swing(self):
        """Walking with the click held: pressed again every 4 s, so the tool keeps swinging even if the hold got lost. A slow
        PC can miss the one press a gather starts with, and then walked the whole trip without the tool (owner's laptop and
        a friend, 2027-01-01). Only called by whoever walks, so a stop or pause can't come in between."""
        if "mouse" in win.held and time.time() - self._swing_t > 4:
            self._swing_t = time.time()
            win.mouse_button(False)
            win.mouse_button(True)

    def bag_sample(self):
        """While gathering: one bag reading a second. Full (limit - 2, as Natro) has to hold for 3 s before
        _bag_full is set (see below). (Reading the pollen numbers with OCR was tried as a check: Windows OCR doesn't
        read "9,812/129,090,000" reliably, 2026-12-07.)"""
        now = time.time()
        if self._bag_watch is None or self._bag_full or now - self._bag_t < 1:
            return
        self._bag_t = now
        seen = getattr(self, "_field", None)
        if seen and now - seen[0] < max(0.6, 2 * self._look) and self._outside(seen[1]):
            # Off the field your capacity drops (its bonus is gone), so the bag reads full: "680M/311M" outside was 32%
            # inside, and it went home with that (2026-12-16)
            self._bag_since = None
            return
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

    def pollen_moving(self):
        """A second look before a gather is called lost: the pollen number read twice, 1.5 s apart. It fired 7
        times in one evening while gathering fine in Pine Tree (2026-12-19), where the bag barely fills and the
        saved frames showed the number changing all along; a "Harvest the Candy Planter" prompt there can read
        as the hive's banner now and then. At the hive the number changes too (converting), so that doesn't count."""
        old, self.oy, self._bar_t = self.oy, None, 0  # the bar's height may be what's wrong (0 for a whole run, 2026-12-25): measure again
        self.bar_votes.clear()
        if old is not None and abs(self.offset() - old) > 3:
            self.ctl.log(f"The Pollen bar is at {self.offset()}, not {old}: carrying on gathering", "info")
            return True
        a = self.pollen_text()
        self.ctl.sleep(1.5)
        b = self.pollen_text()
        hive = self.at_hive()
        moving = bool(a is not None and b is not None and (a.shape != b.shape or (a != b).sum() >= 15) and not hive)
        self.ctl.log(f"Pollen check: {'still gathering' if moving else 'no change'} (bar at {self.oy}, "
                     f"votes {dict(self.bar_votes.most_common(3))}, prompt {self.prompt()}, at hive {hive})", "info")
        return moving

    def honey(self):
        """Your honey, read from the top bar's Honey box with Windows OCR (None if it can't be read)."""
        from . import ocr
        # The whole top band rather than the box at offset(): a wrong bar-height guess can't shift it away.
        return ocr.bar_number(self.shot(self.w // 2 - 242, 0, 222, 80))

    def e_pic(self):
        """The picture with the E prompt in it, or None: for prompt_text, when it can be gone by the time it's read."""
        img = self.shot(self.w // 2 - 250, 0, 500, 200)
        return None if V.find(img, "e_button", 2) is None else img

    def prompt_text(self, paddle=False, second=False, img=None):
        """What the E prompt says ("Make Honey", "Claim Hive", "Fire the Red Cannon"...), read with OCR;
        "" if there's no E prompt. The banner sits under the top bar, so the band below it is read.
        paddle=True: read with the Text reading setting (slower; for usernames). second=True: with another reader
        than the one in that setting, for a prompt the first one couldn't make sense of. img: read e_pic()'s picture."""
        from . import ocr
        if img is None:
            img = self.shot(self.w // 2 - 250, 0, 500, 200)
        hit = V.find(img, "e_button", 2)
        if not hit:
            return ""
        x, y = hit
        # Lettering starts ~84px right of the key. 75px tall: long prompts wrap onto a 2nd line ("Use the Blue
        # Field" / "Booster"), which a 50px band cut off, so the booster was never recognised (2026-12-07).
        # With a long buff row its icons reach the key and only the key's bottom edge is found: the text below that was
        # read, so a planter's prompt came out empty and the harvest walked past it (owner, 2026-12-15). The banner
        # never sits lower than this under the top bar.
        top = max(0, min(y - 4, self.offset() + 45))
        band = img[top:top + 80, x + 74:]
        lines = ocr.read_other(band, scale=2) if second else ocr.read(band, scale=2, paddle=paddle)
        return " ".join(t for t, _ in lines).strip()

    def banner_text(self, paddle=False, h=70, second=False):
        """OCR of the prompt banner area under the top bar, E key or not. A machine on cooldown shows its
        banner in red with the time left and no E key, e.g. "Use the Wealth Clock (53:41)".
        second=True: with the other reader, as in prompt_text."""
        from . import ocr
        img = self.shot(self.w // 2 - 300, self.offset() + 28, 600, h)
        return " ".join(t for t, _ in (ocr.read_other(img, scale=2) if second else ocr.read(img, scale=2, paddle=paddle))).strip()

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
            if key in (",", "."):
                self._count()  # (the steps so far went the old way)
                self.yaw = (self.yaw + (1 if key == "." else -1)) % 8
            win.tap(key)
            self.ctl.sleep(0.05 + self.keydelay())

    def hotbar(self, where, field=None):
        """Boosts > Hotbar: use what's due "Gathering", "At hive"... (the macro's own runs only, see Macro.hotbar)."""
        use = getattr(self.ctl, "hotbar", None)
        if use:
            use(where, field)

    def _buffs(self):
        """(Haste stacks, Bear Morph name or None), re-read from the buff icons at most 4 times a second (while gathering
        the helper does that, see _read_along: on a slow PC a reading took longer than the steps it's for)."""
        now = time.time()
        if now - getattr(self, "_buff_t", 0) >= (1.5 if self._reading and threading.current_thread() is not self._reading else 0.25):
            self._buff_t = now
            try:
                row = self.shot(0, self.offset() + V.ICON_ROW, self.w // 2, V.ICON)
                if not hasattr(self, "_haste_seen"):
                    self._haste_seen = {}  # the last clearly seen Haste icon (see V.haste_stacks)
                stacks = V.haste_stacks(row, self._haste_seen)
                # Over the yellow honeycomb the see-through icon is lost for a look or two: 0 in the middle of Haste x10
                # doubled the step back off the hive wall and missed the pad (owner's clip, 2026-12-24)
                if stacks:
                    self._haste_last = (now, stacks)
                elif now - getattr(self, "_haste_last", (0, 0))[0] < 0.6:
                    stacks = self._haste_last[1]
                self._buff = (stacks, V.bear_morph(row), V.speed_buffs(row))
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
        add = 24 if bear == "Gummy" else 4 if bear else 0
        # Coconut Haste Surge: +10 player movespeed for 2 s, shown as a second Haste icon (BSS wiki, Buffs & Debuffs)
        if getattr(self, "_haste_seen", {}).get("icons", 0) >= 2:
            add += 10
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

    def glides(self):
        """Jump + glide along long straight route legs (Settings > Movement). Only with the Glider: the
        timings below were measured with it; a Parachute's hop is untested."""
        if getattr(self, "no_glide", False):  # the Player Snapshot walks without gliding (owner, 2026-12-11)
            return False
        return self.ctl.cfg("settings.glideStraights", True) and self.ctl.cfg("settings.glider", "Glider") == "Glider"

    def travel(self, tiles, may_skip=False, glide=False, max_hops=99, interruptible=False, v=None):
        """Keep whatever keys are held down until `tiles` (1 tile = 4 studs) are covered, re-checking
        speed as it goes so Haste gained or lost mid-walk is accounted for.
        With may_skip (straight one-key legs only: diagonal legs slide along walls on purpose to line
        up), if the ground in view stops changing for 2.5s the character is pushed flat against a wall,
        so the rest of the leg is skipped.
        v: the speed read just before the keys went down. Near the end of a leg the speed isn't read again: a reading
        takes 60-200 ms with the keys held, up to 3 tiles too far at Haste x10 (2026-12-24).
        With glide, hop (jump, open the glider at GLIDE_OPEN, land after GLIDE_HOP) while a whole hop plus
        GLIDE_END tiles still fit, counting hop time GLIDE_X times walking speed; the end of the leg is walked."""
        self.moved = True  # off the hive pad since the last reset (see from_hive)
        self.at_home = False
        self._count()  # (the keys may be down already: "down d / jump 0.1 / go 1")
        need, done, last = tiles * 4, 0.0, self.clock()
        # (not in a pattern between known edges: no walls there, 1 hit in 1,342 gathers, and each look costs a screenshot)
        watch = may_skip and self.ctl.cfg("settings.skipWhenBlocked", True) and tiles >= 3 and not (interruptible and self._rooms is not None)
        prev, still, next_look = None, 0.0, last + 0.5
        hop = None  # time the current hop started
        keys = set()  # space presses in flight
        try:
            while done < need:
                # Roblox crashed or closed: gathering went on for 71 s, its keys going to the window in front (2026-12-23)
                if self.hwnd and not win.user32.IsWindow(self.hwnd):
                    raise NoRoblox("Roblox closed")
                if v is None or need - done > v * 0.3:
                    v = self.speed()
                now = self.clock()
                if glide and hop is None and max_hops > 0 and v <= GLIDE_MAX_V and need - done >= GLIDE_X * GLIDE_HOP * v + GLIDE_END * 4:
                    hop, phase, max_hops = now, 0, max_hops - 1
                    self.hops = getattr(self, "hops", 0) + 1
                    win.key_down("space")  # jump
                    keys.add("space")
                if hop is not None:
                    t = now - hop
                    if phase == 0 and t >= 0.08 or phase == 2 and t >= GLIDE_OPEN + 0.03:
                        win.key_up("space")
                        keys.discard("space")
                        phase += 1
                    elif phase == 1 and t >= GLIDE_OPEN:
                        win.key_down("space")  # second press in the air opens the glider
                        keys.add("space")
                        phase = 2
                    if t >= GLIDE_HOP:  # landed: the next loop jumps again if a whole hop still fits
                        hop = None
                        for k in keys:
                            win.key_up(k)
                        keys.clear()
                step = 0.02 if hop is not None or self._rooms is not None else 0.05
                if hop is None:
                    step = max(0.005, min(step, (need - done) / v - (now - last)))  # (what the reading took is walked too)
                self.ctl.sleep(step)
                now = self.clock()
                part = v * (now - last) * (GLIDE_X if hop is not None else 1)
                done += part
                last = now
                self._moved(part / 4, v)
                if done >= need and self._rooms is not None:
                    break  # let go now: the looks below take up to 40 ms, over half a tile at Haste x10
                self.swing()
                if not self._reading or "bag_sample" in vars(self):  # (a Robo Bear round's own one ends the walk: see _read_along)
                    self.bag_sample()
                # Backpack full while gathering: stop mid-pattern (Natro checks every second). Only while gathering
                # (_bag_watch set): the flag stays set after it, and checking it then cut every walk home to nothing.
                if self._bag_watch is not None and self._bag_full:
                    return done / 4
                stop = interruptible and getattr(self, "_leg_stop", None)
                if stop and stop():  # Zephyr: Duped saw a token mid-leg: go for it now, not at the leg's end
                    return done / 4
                if watch and hop is None and now >= next_look and need - done > v * 0.5:  # mid-hop the ground moves up and down anyway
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
        finally:
            for k in keys:
                win.key_up(k)
        return tiles

    def locate_sprinkler(self, expect=None):
        """Client (x, y) of the sprinkler's saturator glow nearest the screen centre, or None. Natro's
        nm_LocateSprinkler: an 11x13 patch of the saturator's cyan (1, 216, 255) within 50 per channel, searched
        below the top 75 px (and above the hotbar). expect: (tiles right, tiles down) from your feet to where it
        should be (look-down view, see ground): the one nearest there and within SPRINKLER_OFF tiles, however many
        show (a yellow balloon in the next field passes for one too)."""
        top = self.offset() + 75
        full_img = self.shot(0, top, self.w, self.h - top - 150)  # not the hotbar: cyan slots by yellow icons
        img = full_img[::2, ::2, :3].astype(np.int16)  # half size: ~4x faster, the patch is still 5x6 there
        on = (np.abs(img - SATURATOR) <= 50).all(-1)
        if on.sum() < 5 * 6:
            return None
        # whole 5x6 (half-size) blocks of it, via a summed-area table
        sat = np.pad(on.cumsum(0, dtype=np.int32).cumsum(1), ((1, 0), (1, 0)))
        full = (sat[6:, 5:] - sat[:-6, 5:] - sat[6:, :-5] + sat[:-6, :-5]) == 5 * 6
        ys, xs = np.nonzero(full)
        if not len(ys):
            return None
        cx, cy = xs * 2 + 5, ys * 2 + 6  # back to full-size client pixels (below `top`)
        # Nearest the centre first, but it needs the Saturator's yellow disc right by the cyan: on their own,
        # the cyan matched bubble rings, Blue Bomb rings and the hive's cyan pad too (top-down test, 2026-12-09:
        # sprinklers had 240-950 yellow pixels within 50 px, the false hits 0-80).
        # Further than ~550 px isn't yours: drift correction looks at the end of a pattern loop, when you're
        # back by your own sprinkler (real ones were at most 379 px off in the tests). Another player's Supreme
        # Saturator looks the same, so only "nearest you, and near" tells them apart.
        d2 = (cx - self.w / 2) ** 2 + (cy + top - self.h / 2) ** 2
        # Two Supreme Saturators look identical, and with yours hidden for a moment it walked you to the other
        # one (owner, 2026-12-09). So when more than one shows, none counts: skipping a correction is harmless.
        rejected, found = [], []
        # At night the yellow disc is a dull brown, so it never found one and nothing corrected the drift until
        # morning (2026-12-23). The cyan and the small green lamp under it glow: those count then (1,870 saved frames:
        # seen in 43% of the night ones instead of 4%, about 95% of the hits real).
        night = np.median(full_img[::8, ::8, :3].max(-1)) < 130
        for i in np.argsort(d2):
            x, y = int(cx[i]), int(cy[i])
            if any(abs(x - fx) < 120 and abs(y - fy) < 120 for fx, fy in found + rejected):
                continue
            box = full_img[max(0, y - 50):y + 50, max(0, x - 50):x + 50].astype(np.int16)
            yellow = int(((box[..., 0] > 200) & (box[..., 1] > 180) & (box[..., 2] < 110)).sum())
            cyan = int(on[max(0, y // 2 - 25):y // 2 + 25, max(0, x // 2 - 25):x // 2 + 25].sum())
            lamp = 12 <= self._lamp(full_img[max(0, y - 20):y + 110, max(0, x - 70):x + 70]) <= 250
            # by day a bloom with yellow petals and a blue one passed too (little cyan), and yellow balloons in front of
            # something cyan (far more yellow than the disc has): a petal chase took them for it (2026-12-23)
            # In shade the disc is a dimmer yellow: with the lamp and enough cyan that counts as well (92% real)
            r, g, b = (box[..., i] for i in range(3))
            dim = int(((r > 45) & (r > 0.85 * g) & (r < 1.7 * g) & (b < 0.55 * r)).sum())
            if yellow >= 150 and cyan >= 180 and (yellow <= 1000 or lamp) \
                    or lamp and (night and cyan >= 130 or dim >= 200 and cyan >= 150):
                found.append((x, y))
            else:
                rejected.append((x, y))
            if len(rejected) >= 12 or len(found) >= (2 if expect is None else 6):
                break
        if expect is not None:
            off = lambda p: math.dist(ground(p[0], p[1] + top, self.w, self.h) or (99, 99), (expect[0], expect[1] + GLOW_UP))
            p = min(found, key=off, default=None)
            return (p[0], p[1] + top) if p and off(p) <= SPRINKLER_OFF else None
        if len(found) == 1 and (found[0][0] - self.w / 2) ** 2 + (found[0][1] + top - self.h / 2) ** 2 <= 550 ** 2:
            return found[0][0], found[0][1] + top
        return None

    @staticmethod
    def _lamp(img):
        """Pixels of the sprinkler's green lamp."""
        r, g, b = (img[..., i].astype(np.int16) for i in range(3))
        return int(((g > 170) & (r < 120) & (b < 150) & (g - b > 70) & (g - r > 100)).sum())

    # Staying in the field while gathering (2026-12-24). At Haste x10 you cover 16 tiles a second, over a tile between
    # two looks: 34 of a night's 43 "Left the field" were at Haste x6+. So the edges are remembered as places, your own
    # steps are counted in between, and a leg ends while there's still room.
    _pos, _dir, _rooms = (0.0, 0.0, 0.0, 0.0, 0.0), (0.0, 0.0), None

    # Slow PCs (owner's laptop, 2026-12-29). There a look of the field model takes 0.3 s or more, so none was ever "fresh": it
    # stood still 0.7 s after every leg waiting for one (47% of the gather in research/ext/slow_sim.py), and never saw that
    # it was out of the field. So an old look counts too, for where you've walked to since.
    # _look: seconds a look takes. _lag: how much longer than at 60 fps the game takes to show or do something.
    # _reading: the thread that reads speed and bag meanwhile.
    _look, _lag, _reading = 0.05, 0.0, None

    def _read_along(self):
        """While gathering: Haste and the bag are read beside the walking, not in it, and once a minute how fast the game
        runs. Returns the event that ends it."""
        done, run = threading.Event(), getattr(self.ctl, "run_ev", None)

        def read():
            lag_at = 0.0
            while not done.wait(0.05):
                if run is None or run.is_set():  # (paused: something else may be on the screen)
                    try:
                        self._buffs()
                        if "bag_sample" not in vars(self):  # (rbc's raises to end the gather, which got lost in this thread)
                            self.bag_sample()
                        if self._rooms is not None and self._leg_keys and time.time() >= lag_at:
                            lag = self._game_lag()
                            lag_at = time.time() + (3 if lag is None else 60)
                            if lag is not None:
                                if lag >= 0.05 and self._lag < 0.05:
                                    self.ctl.log(f"The game runs at about {1 / (lag / 3 + 1 / 60):.0f} fps here (a look at the field "
                                                 f"takes {self._look:.2f} s): allowing for that", "info")
                                self._lag = lag
                    except Exception:
                        done.wait(0.5)
        self._reading = threading.Thread(target=read, daemon=True)
        self._reading.start()
        return done

    def _game_lag(self):
        """_lag, from how many different pictures the game shows in up to half a second of one leg; None when that was too
        short. (0 when nearly every screenshot differs: the game draws faster than this PC takes them.)"""
        t0, n, new, last = time.time(), 0, 0, None
        while time.time() - t0 < 0.5:
            if not self._leg_keys:
                if time.time() - t0 < 0.25 or n < 6:
                    return None
                break
            img = self.shot(self.w // 2 - 200, self.h // 3, 400, 2)
            new += last is not None and not np.array_equal(img, last)
            n, last = n + 1, img
        fps = new / (time.time() - t0)
        if new < 2:
            return None
        if new >= 0.85 * (n - 1) and fps > 28:
            return 0.0
        return min(0.3, max(0.0, 3 * (1 / fps - 1 / 60)))  # (a key and a picture are about 3 frames on their way)

    # The map (chain.py): where you stand in the world in studs (x, z), None when it isn't known, and the camera's turns
    # from facing the hives. Every step with a walking key down counts, whoever holds it.
    # walked: tiles since that was last checked against the picture. place: where that was ("field:Spider", "clock").
    at, yaw, walked, place, links, _counted, _v = None, 0, 0.0, None, (), 0.0, 32.0
    # Notes for ?map (livemap.py), nothing else reads them. trail: (route, at, yaw, the first one since the reset, its line, when),
    # plan: chain.py's (links, at, place, when). goal: the place a trip is going to, None when there.
    trail = plan = goal = None

    def _count(self, tiles=None):
        now, last, self._counted = self.clock(), self._counted, self.clock()
        dirs = [DIRS[k] for k in "wasd" if k in win.held]
        r, d = sum(p[0] for p in dirs), sum(p[1] for p in dirs)
        if self.at and (r or d):
            tiles = (now - last) * self._v / 4 if tiles is None else tiles
            n = tiles / math.hypot(r, d)
            x, z = world(r * n, d * n, self.yaw)
            self.at, self.walked = (self.at[0] + x, self.at[1] + z), self.walked + tiles

    def _moved(self, tiles, v):
        """Count a step of the walk going on. _pos: when, tiles right and down since the start, and how fast (tiles/s)."""
        if v:
            self._v = v
            self._count(tiles)
        _, x, y, _, _ = self._pos
        dx, dy = self._dir
        self._pos = (time.time(), x + dx * tiles, y + dy * tiles, dx * v / 4, dy * v / 4)

    def _where(self, ago=0.0):
        t, x, y, vx, vy = self._pos
        dt = min(0.1, time.time() - t) - ago
        return x + vx * dt, y + vy * dt

    @staticmethod
    def edge_tiles(lab):
        """{key: (tiles, seen)} from your feet to the field's edge that way, in the field model's picture; seen False:
        no edge in view for at least that far (the screen's end, the hotbar, or a tree in front). {} off the field.
        Down, a tree in front doesn't matter (_edge_beside): most of a night's 25 ways out were over the bottom, beside the
        tree there (2026-12-27). Below 0: past it."""
        ph, pw = lab.shape
        fx, fy = int(PLAYER_SPOT[0] * pw), int(PLAYER_SPOT[1] * ph) + 2
        row, col, low = lab[fy - 1:fy + 2], lab[:, fx - 1:fx + 2].T, int(ph * 0.86)
        feet = lab[fy - 1:fy + 2, fx - 1:fx + 2]
        y = Game._edge_beside(lab) if (feet == 2).mean() > 0.5 or (col[:, fy:low] == 2).any() else None
        beside = {"s": (ground(fx, y, pw, ph)[1], True)} if y else {}
        if (feet != 1).all():
            return beside if (feet == 2).mean() > 0.5 else {}
        out = {}
        for key, line in (("d", row[:, fx:]), ("a", row[:, fx::-1]), ("s", col[:, fy:low]), ("w", col[:, fy::-1])):
            off, n = (line == 0).all(0), line.shape[1]
            hit = next((i for i in range(n) if off[i:i + 4].all()), n)  # (a speck isn't the edge)
            trees = np.nonzero((line == 2).any(0))[0]
            tree = int(trees[0]) if len(trees) else n
            i = min(hit, tree)
            sx, sy = {"d": (fx + i, fy), "a": (fx - i, fy), "s": (fx, fy + i), "w": (fx, fy - i)}[key]
            at = ground(sx, sy, pw, ph)
            out[key] = (abs(at[0] if key in "ad" else at[1]), hit < tree)
        return out if out["s"][1] else {**out, **beside}

    def _see_edges(self, lab, at):
        """Remember where the edges are, from a picture taken while you stood at `at` (see _where)."""
        now, rooms = time.time(), dict(self._rooms or {})
        for key, (d, seen) in self.edge_tiles(lab).items():
            axis, sign = (0, DIRS[key][0]) if key in "ad" else (1, DIRS[key][1])
            if seen:
                rooms[key] = (now, at[axis] + sign * d)
            elif key in rooms and d > (rooms[key][1] - at[axis]) * sign + 1:
                del rooms[key]  # clear field past where it was thought to be
        self._rooms = rooms

    def room(self, key, keep=3.0):
        """Tiles left to the field's edge that way (steps since the picture taken off), or None if it wasn't seen in
        the last `keep` seconds."""
        if self._fence:
            return self._sides()[key]
        t, place = (self._rooms or {}).get(key, (0, 0))
        if time.time() - t > keep:
            return None
        axis, sign = (0, DIRS[key][0]) if key in "ad" else (1, DIRS[key][1])
        return (place - self._where()[axis]) * sign

    # Petal trips (2026-12-31): Pine Tree's edges come from the field model, the other fields' from the map (chain.FIELDS). The
    # flight had put you 6 tiles beside Clover's middle, and the lap, sized for the middle, pushed against the wall at the
    # top and slid right each time, over the ledge to the Royal Jelly Dispenser. There no sprinkler is in sight, so
    # nothing brought it back. _fence: the field, while where you stand in it (self.at) is known.
    _fence = None

    def _sides(self):
        """{key: tiles from your feet to the fenced field's edge that way}; below 0: past it."""
        from . import chain
        cx, cz, sx, sz = chain.FIELDS[self._fence]
        right, down = chain.seen_at((cx, cz), self.at, self.yaw)
        w, h = (sz / 8, sx / 8) if self.yaw % 4 else (sx / 8, sz / 8)
        return {"d": right + w, "a": w - right, "s": down + h, "w": h - down}

    def _outline(self, reach):
        """One look: put self.at right from the fenced field's outline. False: it doesn't show well enough. In the middle
        of the field only one way may show; the other one stays as counted."""
        from . import chain
        at = self.at
        p, fit = chain.where(self.shot(0, 0, self.w, self.h), self._fence, at, self.yaw, reach)
        if not p or fit < FENCE_FIT or p == (None, None):
            return False
        self.at = tuple(b if a is None else a for a, b in zip(p, at))
        return True

    def _find_in_field(self, spot, tries=3):
        """Put self.at right from the fenced field's outline in the look-down picture, or with balloons all over it from the
        sprinkler, which stands at `spot`. False: neither shows."""
        from . import chain
        for n in range(tries):
            if n:
                self.ctl.sleep(0.15)
            if self._outline(8):
                return True
            p = self.locate_sprinkler(chain.seen_at(spot, self.at, self.yaw))
            if p:
                gx, gy = ground(*p, self.w, self.h)
                self.at = tuple(a + b for a, b in zip(spot, world(-gx, GLOW_UP - gy, self.yaw)))
                return True
        return False

    def _back_to(self, spot):
        """Petal trips, after each lap: look where you really are and walk to `spot`. None: it can't be seen. Raises Lost
        when you're off the field and can't walk back in (over a ledge)."""
        from . import chain
        for n in range(3):
            if not self._find_in_field(spot):
                return None
            out = -min(self._sides().values())
            if out < 1.5:
                chain.leg(self, spot, glide=False)
                return True
            if n < 2:
                self.ctl.log(f"Left {self._fence} by {out:.0f} tiles; walking back in", "warn")
                chain.leg(self, spot, glide=False)
        raise Lost(f"Off {self._fence} and couldn't get back in")

    def _at_edge(self, keys):
        """While gathering: which of these keys are about to walk you out of the field."""
        if not (self._rooms or self._fence) or not keys:
            return set()
        gap = EDGE_GAP + bool(self._fence) + self.speed() / 4 * (EDGE_LAG + self._lag * 2 / 3)
        return {k for k in keys if k in DIRS and (r := self.room(k)) is not None and r <= gap}

    def _see(self, fm):
        """The field model's picture of the screen right now."""
        size = getattr(fm, "size", None)
        return fm(self.shot(0, 0, self.w, self.h, size) if size else self.shot(0, 0, self.w, self.h))

    def off_field(self, confirm=True, lawn=False):
        """Off the field? The ground just below the character, in the look-down view (see grass() below). Checked on
        ~7,000 recorded Pine Tree frames, day and night (2026-12-09). lawn: only the yellowish green of lawn grass
        counts, not the bluish green of tree leaves (blue under 0.6 x green; leaves 0.65-0.70). It misses some real
        exits by Pumpkin and the quest pad, so it's only for finding the field's bottom edge, which is lawn.
        There snow counts as well: it lies on the lawn during Beesmas (2026-12-27)."""
        def grass():
            # relative colours, so it works at night too (absolute "bright green" missed every exit at night and
            # the edge anchor walked into Cactus, 2026-12-09): no blue petals (Pine Tree's tiles always have them)
            # and mostly green-dominant pixels. Tree canopy over you also counts; near Pine Tree's trees that's
            # mostly the gap by the quest pad, which is outside the field too.
            a = self.shot(self.w // 2 - 120, self.h // 2 + 20, 240, 120)[..., :3].astype(np.int16)
            r, g, b = a[..., 0], a[..., 1], a[..., 2]
            leafless, snow = (b < 0.6 * g, a.min(-1) > 200) if lawn else (True, False)
            # g < 220: green bubbles are far brighter than any grass (they read as "off", 2026-12-10)
            return float(((b > g + 25) & (b > r + 45)).mean()) < 0.02 and \
                float(((g > r + 25) & (g > b + 25) & (g < 220) & leafless | snow).mean()) > 0.4
        seen = getattr(self, "_field", None)  # (time, label map) from the field model, kept fresh while gathering
        fresh, limit = max(0.4, 1.5 * self._look), max(0.6, 3 * self._look)
        if not lawn and seen and time.time() - seen[0] >= 0.4:
            # An old look: on the field where you are by now, in that picture? Then there's nothing to wait for.
            if time.time() - seen[0] < 2.5 and self._outside_now(seen) is False:
                return False
            # Otherwise stand and wait for a new one instead of the colour check, which bubbles and night fool (the "Left the
            # field" walks). None at all = assume still on the field.
            t0 = time.time()
            while time.time() - t0 < limit and self._field is not None and self._field[0] < t0:
                self.ctl.sleep(0.03)
            seen = self._field
            if not seen or seen[0] < t0:
                return False
        if not lawn and seen and time.time() - seen[0] < fresh:
            # The field model (trained on the owner's outlines): mostly "outside" under you = off. A tree in front
            # hides you and is NOT "off" (the colour check read leaves as grass: most of its false exits, 2026-12-10);
            # it also sees exits onto stone (the quest pad), which have no green to catch.
            from . import field as fields
            box = (self.w // 2 - 120, self.h // 2 + 20, self.w // 2 + 120, self.h // 2 + 140)
            if fields.share(seen[1], box, self.w, self.h)[0] <= 0.5:
                return False
            if not confirm:
                return True
            t0 = time.time()  # twice: wait for the next picture
            while self._field[0] == seen[0] and time.time() - t0 < fresh:
                self.ctl.sleep(0.03)
            return fields.share(self._field[1], box, self.w, self.h)[0] > 0.5
        if not grass():
            return False
        if not confirm:
            return True
        self.ctl.sleep(0.15)  # twice: a green bubble passing under you read as grass once
        return grass()

    def _outside_now(self, seen):
        """_outside for where you are now, in a look taken a moment ago; None when that's out of its view."""
        from . import field as fields
        (x, y), (x0, y0) = self._where(), seen[2]
        cx, cy = on_screen(x - x0, y - y0 + 0.8, self.w, self.h)  # (0.8 tiles below the feet: the middle of _outside's box)
        if not (120 < cx < self.w - 120 and 60 < cy < self.h * 0.86):
            return None
        return fields.share(seen[1], (cx - 120, cy - 60, cx + 120, cy + 60), self.w, self.h)[0] > 0.5

    def _outside(self, lab, limit=0.5):
        """The field model's picture says the ground under you isn't field (a tree in front of you doesn't count)."""
        from . import field as fields
        box = (self.w // 2 - 120, self.h // 2 + 20, self.w // 2 + 120, self.h // 2 + 140)
        return fields.share(lab, box, self.w, self.h)[0] > limit

    def back_into_field(self):
        """Off the field: walk to the nearest spot well inside it, as seen in the field model's picture, looking again
        after every walk. Undoing the last leg (the old way) only works when that leg is what took you out: after a
        false alarm it walked out of the bottom, then shuffled about outside for 27 s (owner, 2026-12-16).
        Returns the tiles walked, or None if it didn't get back in."""
        fm, walked = self.field_model(), 0.0
        for look in range(10):
            lab = self._see(fm)
            if not self._outside(lab, 0.15 if walked else 0.5):  # once walking: properly in, not just onto the edge
                return walked
            ph, pw = lab.shape
            tile = TILE_PX * ph
            on, r = (lab == 1), max(1, int(1.5 * tile))
            inside = on.copy()  # 1.5 tiles in from every edge
            for n in range(1, r + 1):
                inside[n:] &= on[:-n]
                inside[:-n] &= on[n:]
                inside[:, n:] &= on[:, :-n]
                inside[:, :-n] &= on[:, n:]
            ys, xs = np.nonzero(inside if inside.any() else on)
            if len(ys) < 20:  # not in view (the camera got pushed in close by something): look again
                self.ctl.sleep(0.3)
                continue
            dx, dy = (xs - PLAYER_SPOT[0] * pw) / tile, (ys - PLAYER_SPOT[1] * ph) / tile
            i = int((dx ** 2 + dy ** 2).argmin())
            if max(abs(dx[i]), abs(dy[i])) < 0.4 and not self._outside(lab):
                return walked  # as far in as it looks
            for d, keys in ((dy[i], "ws"), (dx[i], "ad")):
                if abs(d) >= 0.4:
                    n = min(6.0, abs(float(d)))
                    self.walk(n, [keys[0] if d < 0 else keys[1]])
                    walked += n
        return None

    def edge_anchor(self, field, first=False):
        """Re-align on the field's own shape (EDGE_ANCHOR). Returns False if this field has none or the edge
        wasn't found (then it walks back up what it walked down, so it never wanders off)."""
        a = EDGE_ANCHOR.get(field)
        if not a:
            return False
        self.walk(18, [a["wall"]])  # the wall stops you (travel notices and cuts the leg short)
        fm = self.field_model()
        if fm:
            # With the field model: over to the start column first (away from the tree by the wall), then down
            # only until the bottom edge shows in the picture, and from there straight to the right height. Walking
            # down until off the field went over the edge onto the grass every time (owner, 2026-12-10).
            self.walk(a["in"], [OPPOSITE[a["wall"]]])
            for _ in range(9):  # (it shows from 6 tiles; the field is 27 high)
                d = self._edge_below(fm)
                if d is not None:
                    up = a["up"] + 1 - d
                    if abs(up) >= 0.3:
                        self.walk(abs(up), [OPPOSITE[a["edge"]] if up > 0 else a["edge"]])
                    return True
                self.walk(4, [a["edge"]])
            # Not seen at all. (It walked on down along the wall until the lawn showed: with Beesmas snow on it that went
            # over the ledge into the corner below, all 4 "couldn't get back in" of a night; owner, 2026-12-27)
            self.walk(a["up"], [OPPOSITE[a["edge"]]])
            return False
        # A loop ends ~`up` tiles above the edge (a trip's first anchor starts higher, at the cannon landing), so
        # the first stretch is walked without looking: a tree by the wall read as "off the field" and stopped it.
        blind = 14 if first else max(0, a["up"] - 4)
        self.walk(blind, [a["edge"]])
        # lawn only: walking down along the wall passes behind a tree whose leaves read as "off the field", which
        # put the start too high and sent the route out at the top (2026-12-10)
        if self.walk_until_off(a["edge"], 14, lawn=True) is None:
            self.walk(blind + 14, [OPPOSITE[a["edge"]]])
            return False
        self.walk(a["up"] + 1, [OPPOSITE[a["edge"]]])
        self.walk(a["in"], [OPPOSITE[a["wall"]]])
        return True

    def _edge_below(self, fm):
        """Tiles from your feet down to the field's bottom edge, from the field model's picture of the screen right
        now, or None if it isn't in view (it shows within ~6 tiles; the hotbar covers the bottom). Below 0: you're past it.
        Rows below the feet are a little closer to the camera, so this reads slightly long: it stops short, not over."""
        lab = self._see(fm)
        ph, pw = lab.shape
        fx, fy = int(PLAYER_SPOT[0] * pw), int(PLAYER_SPOT[1] * ph)
        for y in range(fy, int(ph * 0.86)):
            strip = lab[y, max(0, fx - 2):fx + 3]
            if (strip == 2).mean() > 0.5:
                y = self._edge_beside(lab)
            elif (strip == 0).mean() > 0.5:
                y = self._edge_beside(lab) or y if y == fy else y  # (off the field already: how far)
            else:
                continue
            return y and (y - fy) / (TILE_PX * ph)
        return None

    @staticmethod
    def _edge_beside(lab):
        """The row of the field's bottom edge, or None, for when it can't be told right below your feet: the tree by the wall
        hides 7 tiles of it, but it's in plain view beside the tree, and it runs level across the screen. (20 misses in a
        night, 2026-12-27; the same as straight below within half a tile in all 59 pictures that show both.)"""
        ph, pw = lab.shape
        tile, low = TILE_PX * ph, int(ph * 0.86)
        lab = lab[:low, :int(pw * 0.86)]  # (the message feed is right of it)
        on = lab == 1
        end = low - 1 - on[::-1].argmax(0)  # each column's lowest field pixel
        c = np.nonzero(on.any(0) & (end < low - 5) & (end > 3))[0]
        c = c[(lab[end[c] + 1, c] == 0) & (lab[end[c] + 3, c] == 0) & on[end[c] - 3, c]]  # the field ends there, not a tree
        if len(c) < 1.5 * tile:
            return None
        row = np.median(end[c])
        if (np.abs(end[c] - row) <= 0.4 * tile).mean() < 0.7:
            return None
        return float(row + 1)

    def walk_until_off(self, key, max_tiles, lawn=False):
        """Hold `key` until off the field (looked at all the way, two looks in a row); returns the tiles walked (time
        x speed), or None if still on it after max_tiles. One walk, not 1-tile steps: each short step starts from
        standing and covers less than a tile, so the field measured ~23 "tiles" wide and the route's "middle"
        start ran out on the Pumpkin side (2026-12-10)."""
        tps, hits = self.speed() / 4, 0
        win.key_down(key)
        t0 = self.clock()
        try:
            while (self.clock() - t0) * tps < max_tiles:
                hits = hits + 1 if self.off_field(confirm=False, lawn=lawn) else 0
                if hits >= 2:
                    return (self.clock() - t0) * tps
                self.ctl.sleep(0.03)
            return None
        finally:
            win.key_up(key)

    def field_model(self):
        """The field model (hivemind/field.py), loaded once; None if it can't run here."""
        if not hasattr(self, "_field_model"):
            from . import field as fields
            self._field_model = fields.load(lambda t: self.ctl.log(t, "warn"))
        return self._field_model

    def detector(self):
        """The duped-token detector, loaded once (None if it can't run here; tokens.load logs why)."""
        if not hasattr(self, "_detector"):
            from . import tokens
            self._detector = tokens.load(lambda t: self.ctl.log(t, "warn"))
        return self._detector

    def chase_duped(self, x, y, box):
        """Zephyr: Duped. Walk onto the duped tokens (and Smileys) in view, steering by where they show on screen
        at each look, like drift correction does with the sprinkler, so no exact screen -> ground map is needed.
        Then hold the same keys back for the same times, which puts the player where the pattern left off.
        (x, y) = tiles from the loop's start, box = the field around it (EDGE_ANCHOR). Returns tokens reached."""
        det = self.detector()
        px, py, tile = PLAYER_SPOT[0] * self.w, PLAYER_SPOT[1] * self.h, TILE_PX * self.h
        tps, dz = self.speed() / 4, tile * 0.5
        # tokens float: on screen a token under which you stand shows above your feet, not on them. Aim the
        # token at this spot instead (owner, 2026-12-10: it stopped "a little bit behind it and not under")
        uy = UNDER[1]
        tries = getattr(self, "under_tries", None)  # test scripts: aim heights to cycle through, one per chase
        if tries:
            self._chase_n = getattr(self, "_chase_n", -1) + 1
            uy = tries[self._chase_n % len(tries)]
        ax, ay = px + UNDER[0] * tile, py + uy * tile
        held, since = set(), self.clock()
        track = [(since, x, y)]  # where you were when
        got, target, misses, t0, first, why = 0, None, 0, time.time(), None, "time up"
        x0, y0 = x, y
        # Keep going for the next token in view after each one (owner, 2026-12-11: "it ignores them a bunch": one
        # token per stop, then a walk back to the pattern, and the rest were gone by the next stop). 8 s per token,
        # CHASE_ALL s for the whole run; a token just taken is ignored for 2 s while it fades.
        t_one, taken = time.time(), []

        last = {}
        fm_on = self.field_model() is not None

        def look():
            out = []
            last["img"] = self.shot(0, 0, self.w, self.h)
            # The picture shows where you were CAM_LAG ago: 2-3 tiles back at full speed. Every token is put where it will
            # show once the camera has caught up; without that the walk went past it and stood there (2026-12-25).
            hold(held)
            ts, xs, ys = zip(*track[-40:])
            trail = last["trail"] = [(p - float(np.interp(since - CAM_LAG, ts, ps))) * tile for p, ps in ((x, xs), (y, ys))]
            last["boxes"] = det(last["img"], CHASE_CONF)
            last["n"] = sum(n == "Smiley" or n.startswith("Duped") for _, n, _ in last["boxes"])
            for (x1, y1, x2, y2), name, _ in last["boxes"]:
                sx, sy = (x1 + x2) / 2 - trail[0], y2 - trail[1]  # its bottom: you must be lined up with it to be under it (owner)
                tx, ty = x + (sx - ax) / tile, y + (sy - ay) / tile  # rough: perspective shrinks far tiles
                # anywhere on screen inside the field (owner, 2026-12-10)
                # the rough field box only without the field model: with it, the spot under each token is checked
                # on the field picture below (the box threw out tokens still in the field: "2 on screen, 0 in its
                # field area", 2026-12-11)
                if (name == "Smiley" or name.startswith("Duped")) and (fm_on or box[0] <= tx <= box[1] and box[2] <= ty <= box[3]):
                    out.append((sx, sy, name))
            return out

        def hold(want):
            nonlocal held, since, x, y, target
            now = self.clock()
            if held:
                secs = now - since
                n = (2 ** -0.5) if len(held) == 2 else 1  # diagonals move at the same speed
                mx = sum(DIRS[k][0] for k in held) * secs * tps * n
                my = sum(DIRS[k][1] for k in held) * secs * tps * n
                x, y = x + mx, y + my
                if target is not None:  # the camera follows you: the token's spot on screen moves the other way
                    target = (target[0] - mx * tile, target[1] - my * tile, target[2])
            for k in held - want:
                win.key_up(k)
            for k in want - held:
                win.key_down(k)
            held, since = want, now
            track.append((now, x, y))

        checked = 0.0

        def outside():
            """Off the field, seen twice. With its own pictures: the looker rests during a chase, and off_field() then waited
            0.6 s for a new one at every look, so the walk went 6 tiles past each token before it looked again (130 of 140
            chases "couldn't get closer", 2026-12-19)."""
            nonlocal checked
            fm = self.field_model()
            if not fm:
                return self.off_field()
            if time.time() - checked < 0.3:
                return False
            checked = time.time()
            return self._outside(self._see(fm)) and self._outside(self._see(fm))

        dist = lambda p, q: math.hypot(p[0] - q[0], p[1] - q[1])
        best, best_t = None, time.time()  # closest it got, and when: no closer for 1.5 s = can't reach it
        cap = getattr(self, "_capture", None)  # "Capture training frames": chase frames too, for the aim (owner)
        try:
            while time.time() - t_one < 8 and time.time() - t0 < CHASE_ALL:  # chasing can't take the trip over
                if held and outside():  # its field box is a rough guess: never follow a token off the field
                    why = "it was off the field"
                    break
                pts = look()
                if target is not None:
                    near = min(pts, key=lambda p: dist(p, target), default=None)
                    if near is None or dist(near, target) > 2.5 * tile:
                        misses += 1
                        # Out of sight: keep heading for where it was (moved along as you walk, in hold()). Far
                        # tokens are small and bees/balloons pass in front, so give it ~1.5 s
                        if misses >= 18:
                            near_me = dist(target, (ax, ay)) < 2.5 * tile
                            got += near_me
                            why = "picked up" if near_me else "lost sight of it"
                            target, misses, best = None, 0, None
                    else:
                        target, misses = (*near[:2], target[2]), 0
                smileys = [q for q in pts if q[2] == "Smiley"]
                if target is not None and target[2] != "Smiley" and smileys:
                    target, misses = min(smileys, key=lambda q: dist(q, (ax, ay))), 0  # switch: it collects them all
                look_box = pts
                if target is None and taken:
                    # the one just taken stays on screen a moment (turning pink) where you stand: not again
                    pts = [q for q in pts if not any(time.time() - t < 2 and dist(q, (ax, ay)) < 1.5 * tile
                                                     for t in taken)]
                if target is None:
                    # "Just Smileys" decides what to go for, not what to follow: a Smiley seen edge-on is read as another
                    # duped token every other look, and the chase lost it and swung from side to side (2026-12-25)
                    if getattr(self, "smiley_only", False):
                        pts = [q for q in pts if q[2] == "Smiley"]
                    if not pts and first is None and time.time() - t0 < 0.7:
                        # The looker saw one a moment ago. Tokens turn: a Smiley edge-on or behind a balloon isn't read as one
                        # for a bit, and 8 of 10 chases gave up on that one look ("Just Smileys", 2026-12-25)
                        self.ctl.sleep(0.05)
                        continue
                    fm = self.field_model()
                    if pts and fm:
                        # where you'd stand to take it (the aim's offset from the feet, undone) must be field or
                        # trees on it (owner, 2026-12-10: go for duped tokens in the trees too; a trunk in the way
                        # ends the chase with "couldn't get closer"), not outside the field
                        from . import field as fields
                        lab = self._see(fm)
                        pts = [q for q in pts if fields.at(lab, q[0] + last["trail"][0] - UNDER[0] * tile, q[1] + last["trail"][1] - uy * tile,
                                                           self.w, self.h) in (1, 2)]
                        if not pts:
                            why = why if first else "only ones over trees or off the field"
                    if not pts:
                        if got:  # why the chain stopped: nothing left, or tokens it wouldn't go for
                            why += f"; then {last.get('n', 0)} on screen, {len(look_box)} in its field area"
                        break
                    # a duped Smiley first: claiming it collects every other duped token at once (owner,
                    # 2026-12-10), like a Token Link for duped tokens
                    target = min(pts, key=lambda p: (p[2] != "Smiley", dist(p, (ax, ay))))
                    if first is None:
                        first = target[2], dist(target, (ax, ay)) / tile
                hold(held)  # (the look took ~0.1 s: up to 2 tiles further)
                dx, dy = target[0] - ax, target[1] - ay
                d = math.hypot(dx, dy)
                if best is None or d < best - tile * 0.5:  # (closest so far: progress)
                    best, best_t = d, time.time()
                elif d > tile * 2 and time.time() - best_t > 1.5:
                    # a Smiley behind the tree at the field's top kept it 4.3 tiles off for 8 s (2026-12-10)
                    why = "couldn't get closer"
                    break
                if cap is not None and "img" in last and time.time() - cap.get("t", 0) > 0.3:
                    # every chase look (~3/s): the frame and where it thought the token and the aim were, so the
                    # owner can mark the frames where the token is really being collected (its ring flipping)
                    cap["t"] = time.time()
                    cap["q"].append((last["img"], {"target": [round(target[0]), round(target[1])], "kind": target[2],
                                                   "aim": [round(ax), round(ay)], "d_tiles": round(d / tile, 2),
                                                   "boxes": [[round(v) for v in b] + [n] for b, n, _ in last["boxes"]]}))
                if d < tile * UNDER_R and held:
                    # Not yet: stop, let the camera catch up and look again, or you stand next to it for 1.6 s
                    hold(set())
                    self.ctl.sleep(0.25)
                    continue
                if d < tile * UNDER_R:
                    # Under it (seen, or where it was reckoned to be: up close you and your bees cover it): let go,
                    # stand STAND_SECS, count it as collected and go on (owner, 2026-12-10: "wait till it's under then
                    # wait 1.6 sec then mark that token as collected")
                    hold(set())
                    # ...or less: its ring turns bright pink the moment it's collected (owner, 2026-12-10). Compared
                    # with the pink there when it started standing, so pink already on screen doesn't count.
                    def pink():
                        x0, y0 = int(max(0, target[0] - 2 * tile)), int(max(0, target[1] - 4 * tile))
                        a = self.shot(x0, y0, int(4 * tile), int(4.3 * tile))[..., :3].astype(np.int16)
                        return float(((a[..., 0] > 200) & (a[..., 2] > 150) & (a[..., 1] < 140)).mean())
                    t_s, base, why = time.time(), pink(), f"stood under it {STAND_SECS:g}s"
                    while time.time() - t_s < STAND_SECS:
                        self.ctl.sleep(0.08)
                        if pink() - base > 0.08:
                            why = f"turned pink after {time.time() - t_s:.1f}s"
                            break
                    got += 1
                    taken.append(time.time())
                    target, best, misses, t_one = None, None, 0, time.time()
                    continue
                if d > 3 * tile:  # far: keep walking toward it, steering at every look
                    # sideways only when it's over a tile off: with the camera's lag a half-tile dead zone swung you
                    # 2 tiles right, 4 left and back on the way to a far token (2026-12-10); the near steps finish it
                    side = tile if ({"a", "d"} & held) == set() else tile * 0.4  # keep going once started
                    hold({"a" if dx < -side else "d" if dx > side else None,
                          "w" if dy < -dz else "s" if dy > dz else None} - {None})
                else:
                    # Near: stop, step exactly that far, stop again and let the camera catch up before the next
                    # look. Steering while walking ran circles round a Smiley for 13 s (2026-12-10): Roblox's camera
                    # trails the character and a look takes ~0.1 s, so it kept seeing the token where it had been.
                    hold(set())
                    for k, off in (("a" if dx < 0 else "d", abs(dx)), ("w" if dy < 0 else "s", abs(dy))):
                        if off > tile * 0.3:  # finer than the far steering: "under" is within 0.7 tile
                            hold({k})
                            self.ctl.sleep(off / tile / tps)
                            hold(set())
                    self.ctl.sleep(0.25)
                    continue
                self.ctl.sleep(0.02)
        finally:
            hold(set())
        self.chase_found = first is not None
        if first:
            self.ctl.log(f"{first[0]} ~{first[1]:.0f} tiles away{f' (aim {uy:g})' if tries else ''}: {why}, {got} picked up in "
                         f"{time.time() - t0:.1f}s", "info")
        # back where the pattern left off, by the net distance: replaying each ~0.1 s key change backwards added
        # up to errors, and the pattern then left the field 16 times in one trip (2026-12-10)
        bx, by = x0 - x, y0 - y
        diag = min(abs(bx), abs(by))
        keys = ["d" if bx > 0 else "a", "s" if by > 0 else "w"]
        if diag >= 0.3:
            self.walk(diag * 2 ** 0.5, keys)
        rest = abs(bx) - diag if abs(bx) > abs(by) else abs(by) - diag
        if rest >= 0.3:
            self.walk(rest, [keys[0] if abs(bx) > abs(by) else keys[1]])
        return got

    def bloom_detector(self):
        """Hive Mind's bloom + petal model (models/blooms_hivemind.onnx), loaded once; None if it can't run here.
        A bloom stays put, so the CPU (~0.3 s a look) is fast enough when there's no DirectML card."""
        if not hasattr(self, "_bloom_det"):
            self._bloom_det = None
            from . import tokens
            model = tokens.MODELS[0].with_name("blooms_hivemind.onnx")
            try:
                import onnxruntime as ort
                if not model.exists():
                    raise FileNotFoundError(f"no {model.name} in {model.parent}")
                have = ort.get_available_providers()
                self._bloom_det = tokens.Detector(ort.InferenceSession(
                    str(model), providers=[p for p in ("DmlExecutionProvider", "CPUExecutionProvider") if p in have]))
            except Exception as e:
                self.ctl.log(f"Couldn't load the bloom model ({e}); gathering without going for blooms", "warn")
        return self._bloom_det

    chase_from = None  # where (0, 0) of the next chase_bloom is on the map, when that's known

    def chase_bloom(self, x, y, box):
        """Petal quests: walk onto the nearest bloom in view, stand on it until it pops (or POP_SECS), walk a square
        PETAL_RING tiles around it where the petals land, then from petal to petal while any are in view
        (_pick_petals), then walk back to (x, y). No bloom but 2+ petals in the field: just the petals.
        Spots go through the camera's perspective (ground), with a fresh look after every walk.
        (x, y) = tiles from the loop's start, box = the field around it (x0, x1, y0, y1). Returns 1 if it popped."""
        from . import chain
        det = self.bloom_detector()
        x0, y0, t0 = x, y, time.time()
        far = lambda p: math.hypot(*p)

        def look():
            """Blooms and petals in view in the field box: (tiles right, tiles down) from your feet, through the
            camera's perspective (ground). The box keeps 2 tiles' slack for petals still in the air (they show
            higher than where they land; walks stay inside it: go_to), and each fresh look corrects the spot."""
            out = {"bloom": [], "petal": []}
            for (x1, y1, x2, y2), name, conf in det(self.shot(0, 0, self.w, self.h), PETAL_CONF):
                if name == "bloom" and conf < BLOOM_CONF:
                    continue
                # a bloom lies flat (its middle); a petal's lowest part is nearest where it lies or will land
                g = ground((x1 + x2) / 2, (y1 + y2) / 2 if name == "bloom" else y2 - 0.3 * (y2 - y1), self.w, self.h)
                if g is None:
                    continue
                dx, dy = g
                if name == "petal" and math.hypot(x + dx, y + dy) < 1.2:
                    continue  # the sprinkler, where the gather started: the model takes its cup for a petal at times
                if name in out and box[0] - 2 <= x + dx <= box[1] + 2 and box[2] - 2 <= y + dy <= box[3] + 2:
                    out[name].append((dx, dy))
            return out

        def go_to(tx, ty):
            """Straight there where it can: diagonally (two keys, same speed) for the shorter side, then straight
            for the rest; kept inside the field box. One axis at a time took the long way round (an L)."""
            nonlocal x, y
            tx, ty = min(max(tx, box[0]), box[1]), min(max(ty, box[2]), box[3])
            dx, dy = tx - x, ty - y
            kx, ky = "a" if dx < 0 else "d", "w" if dy < 0 else "s"
            diag = min(abs(dx), abs(dy))
            if diag >= 0.3 and not self._bag_full:
                moved = (self.walk(diag * 2 ** 0.5, [kx, ky]) or 0) / 2 ** 0.5
                x, y = x + math.copysign(moved, dx), y + math.copysign(moved, dy)
            dx, dy = tx - x, ty - y
            if abs(dx) >= abs(dy):
                d, k, axis = dx, kx, 0
            else:
                d, k, axis = dy, ky, 1
            if abs(d) >= 0.3 and not self._bag_full:
                moved = math.copysign(self.walk(abs(d), [k]) or 0, d)
                if axis == 0:
                    x += moved
                else:
                    y += moved

        tps, held, since = self.speed() / 4, set(), self.clock()

        def steer(want):
            """Hold `want` from now on; first adds up how far the keys held so far moved you (time x speed,
            diagonals at the same speed), like chase_duped."""
            nonlocal x, y, held, since, tps
            now = self.clock()
            tps = self.speed() / 4  # (Haste comes and goes during a chase of up to 20 s)
            self._v = tps * 4  # what the map's count (self.at) goes by
            if held:
                n = 2 ** -0.5 if len(held) == 2 else 1
                x += sum(DIRS[k][0] for k in held) * (now - since) * tps * n
                y += sum(DIRS[k][1] for k in held) * (now - since) * tps * n
            for k in held - set(want):
                win.key_up(k)
            for k in set(want) - held:
                win.key_down(k)
            held, since = set(want), now

        def where():
            steer(held)
            return x, y

        def back():
            """To where the pattern left off, from where you really are: the added-up spot is some tiles off after a
            chase full of turns, and the rest of the lap then walked out of Pumpkin into Cactus (2026-12-22). The
            sprinkler stands at (0, 0)."""
            nonlocal x, y
            spot, self.chase_from = self.chase_from, None
            if self._fence and spot and self._find_in_field(spot):
                right, down = chain.seen_at(spot, self.at, self.yaw)
                x, y = -right, -down
                go_to(x0, y0)
                return
            for _ in range(3):  # (bees and balloons cover it for a moment)
                p = self.locate_sprinkler((-x, -y))
                if p:
                    gx, gy = ground(*p, self.w, self.h)
                    x, y = -gx, GLOW_UP - gy
                    break
                self.ctl.sleep(0.15)
            go_to(x0, y0)

        self.bloom_picked, picked, why, first = 0, 0, "", None
        try:
            seen = look()
            if seen["petal"]:
                # petals first (owner 2026-12-21): they're what the quest counts and they vanish; a bloom waits
                picked += self._pick_petals(look, steer, where, box)
                seen = look()
            target = min(seen["bloom"], key=far, default=None)
            if target is None:
                if picked:
                    self.ctl.log(f"Picked up petals: {picked} ({time.time() - t0:.0f}s)", "info")
                back()
                self.bloom_picked = picked
                return 0
            first, why = far(target), "lost sight of it"
            for _ in range(5):  # walk the distance, stop, let the camera catch up, look again
                if far(target) < BLOOM_NEAR:
                    break
                go_to(x + target[0], y + target[1])
                self.ctl.sleep(0.3)
                near = min(look()["bloom"], key=far, default=None)
                if near is None or far(near) > 4:  # under you (you and your bees cover it) or popped already
                    break
                target = near
            # stand on it until it pops: it's gone (3 looks running) or petals show around you
            t_s, gone, popped = time.time(), 0, False
            for _ in range(int(POP_SECS / 0.3)):  # counted too, not only timed: a stalled clock can't hold it here
                if time.time() - t_s >= POP_SECS or self._bag_full:
                    why = f"still there after {POP_SECS}s" if not self._bag_full else "bag full"
                    break
                self.ctl.sleep(0.3)
                seen = look()
                if len([p for p in seen["petal"] if far(p) < PETAL_RING + 2]) >= 2:
                    popped, why = True, f"popped after {time.time() - t_s:.1f}s"
                    break
                gone = 0 if any(far(p) < 3 for p in seen["bloom"]) else gone + 1
                if gone >= 3:
                    popped, why = True, f"gone after {time.time() - t_s:.1f}s"
                    break
            else:
                why = f"still there after {POP_SECS}s"
            n = self._pick_petals(look, steer, where, box)
            ring = ""
            if popped and not n:
                # none in view: they land around it, a square PETAL_RING out (smaller where the field is narrower),
                # then any that show
                ring = "walked round it, then "
                rx, ry = min(PETAL_RING, (box[1] - box[0]) / 2), min(PETAL_RING, (box[3] - box[2]) / 2)
                cx, cy = min(max(x, box[0] + rx), box[1] - rx), min(max(y, box[2] + ry), box[3] - ry)
                for tx, ty in ((cx - rx, cy - ry), (cx + rx, cy - ry), (cx + rx, cy + ry), (cx - rx, cy + ry),
                               (cx - rx, cy - ry)):
                    go_to(tx, ty)
                n = self._pick_petals(look, steer, where, box)
            picked += n
            self.ctl.log(f"Bloom ~{first:.0f} tiles away: {why}; {ring}picked up {picked} petals "
                         f"({time.time() - t0:.0f}s)", "info")
            back()
            self.bloom_picked = picked
            return int(popped)
        finally:
            steer(set())

    def _pick_petals(self, look, steer, where, box):
        """Run from petal to petal without stopping (owner 2026-12-21: "hesitates too much"): keys held toward the
        target, a fresh look every ~0.1 s while running, position added up from time x speed (steer/where).
        Every petal seen is remembered as a field spot (nudged by each sighting), so one hidden by bees or
        balloons for a moment is still gone for; the target is kept until reached or given up (no switching back
        and forth), and within 1.5 tiles its spot is no longer nudged: Roblox's camera trails a running
        character, so sightings then are off by the lag. Next target: the shortest walk through the nearest
        (petal_order). Within PETAL_GOT tiles = picked up. Ends with none left for 0.6 s, or after PETAL_SECS.
        Returns how many it picked up."""
        n, t0, skip, known = 0, time.time(), [], []  # known: [x, y, last seen, times seen]
        target, t_target, empty_since, best = None, 0.0, None, 0.0
        try:
            while time.time() - t0 < PETAL_SECS and not self._bag_full:
                x, y = where()
                now = time.time()
                for q in look()["petal"]:
                    s = (x + q[0], y + q[1])
                    if any(math.dist(s, a) < 1 for a in skip):
                        continue
                    k = min(known, key=lambda k: math.dist(s, k[:2]), default=None)
                    if k is not None and math.dist(s, k[:2]) < PETAL_MATCH:
                        if not (k is target and math.dist(k[:2], (x, y)) < 1.5):
                            k[0], k[1] = (k[0] + s[0]) / 2, (k[1] + s[1]) / 2
                        k[2], k[3] = now, k[3] + 1
                    else:
                        known.append([s[0], s[1], now, 1])
                x, y = where()
                got = [k for k in known if math.dist(k[:2], (x, y)) <= PETAL_GOT]
                n += len(got)
                # not seen for a second: gone (someone took it, or a false box); the target gets 2 s (covered)
                known = [k for k in known if k not in got and now - k[2] < (2 if k is target else 1)]
                if target is not None:
                    d = math.dist(target[:2], (x, y))
                    if d < best - 0.5:  # getting closer
                        best, t_target = d, now
                    if not any(k is target for k in known) or now - t_target > 1.5:
                        if now - t_target > 1.5:  # no closer for 1.5 s (a wall, a tree): leave it
                            skip.append(tuple(target[:2]))
                            known = [k for k in known if k is not target]
                        target = None
                # only petals seen in 2+ looks are run to: a false box (the sprinkler, a balloon's edge) mostly
                # shows for one look and is gone the next (owner 2026-12-21: "its hitting false flags")
                sure = [k for k in known if k[3] >= 2]
                if target is None and sure:
                    p = petal_order([tuple(k[:2]) for k in sure], (x, y))
                    target, t_target = next(k for k in sure if tuple(k[:2]) == p), now
                    best = math.dist(p, (x, y))
                if target is None:
                    steer(set())
                    empty_since = empty_since or now
                    if now - empty_since > 0.6 and not known:
                        break
                    self.ctl.sleep(0.1)
                    continue
                empty_since = None
                dx, dy = target[0] - x, target[1] - y
                want = {"a" if dx < -0.25 else "d" if dx > 0.25 else None,
                        "w" if dy < -0.25 else "s" if dy > 0.25 else None} - {None}
                # never past the field's edge: that side's key is let go there
                want -= {k for k, out in (("a", x <= box[0]), ("d", x >= box[1]), ("w", y <= box[2]),
                                          ("s", y >= box[3])) if out}
                if not want:  # at the edge with it beyond: leave that one
                    skip.append(tuple(target[:2]))
                    known = [k for k in known if k is not target]
                    target = None
                steer(want)
                # next look straight away: a look (screenshot + model) is ~60 ms on the graphics card, so this runs
                # ~15 looks a second (owner 2026-12-21: quicker than every 0.1 s); 5 ms only yields to other threads
                self.ctl.sleep(0.005)
        finally:
            steer(set())
        return n

    def drift_compensate(self):
        """Natro's nm_fieldDriftCompensation: if the sprinkler is off the middle of the screen, walk towards it
        (camera-relative keys, so it works with any camera turn) until it's back in the middle box. Corner
        patterns get re-aligned by the walls; this is what keeps patterns in the open from wandering off.
        Returns (start (x, y), end (x, y) or None, seconds walked) if it walked, else None."""
        box_x, box_y = (self.w / 2.14, self.w / 1.88), (self.h / 2.14, self.h / 1.88)
        p = self.locate_sprinkler()
        for _ in range(2):  # balloons/bees often cover it for a moment: two more looks before skipping this loop
            if p is not None:
                break
            self.ctl.sleep(0.25)
            p = self.locate_sprinkler()
        if p is None or (box_x[0] <= p[0] <= box_x[1] and box_y[0] <= p[1] <= box_y[1]):
            return None
        start, t0 = p, time.time()
        dbg = getattr(self, "drift_debug", None)  # test scripts: a folder for a picture of each correction
        if dbg:
            from PIL import Image, ImageDraw
            im = Image.fromarray(self.shot(0, 0, self.w, self.h).astype("uint8"))
            ImageDraw.Draw(im).rectangle((p[0] - 20, p[1] - 20, p[0] + 20, p[1] + 20), outline="red", width=4)
            im.resize((self.w // 2, self.h // 2)).save(f"{dbg}/drift_{time.strftime('%H%M%S')}.jpg", quality=80)
        held = set()
        try:
            # Natro: 300 x 20 ms. Here a look takes ~60 ms, so cap the time itself: chasing something that isn't
            # the sprinkler must not walk far
            while time.time() - t0 < 6:
                if p is None:  # lost it (a bee/bubble over it): wait up to 0.5 s for it to show again
                    for k in held:
                        win.key_up(k)
                    t_lost = time.time()
                    while p is None and time.time() - t_lost < 0.5:
                        self.ctl.sleep(0.02)
                        p = self.locate_sprinkler()
                    if p is None:
                        break
                    for k in held:
                        win.key_down(k)
                want = {"a" if p[0] < box_x[0] else "d" if p[0] > box_x[1] else None,
                        "w" if p[1] < box_y[0] else "s" if p[1] > box_y[1] else None} - {None}
                for k in held - want:
                    win.key_up(k)
                for k in want - held:
                    win.key_down(k)
                held = want
                if not held:
                    break
                self.ctl.sleep(0.02)
                p = self.locate_sprinkler()
        finally:
            for k in held:
                win.key_up(k)
        return start, p, round(time.time() - t0, 1)

    def walk(self, tiles, keys, glide=False, max_hops=99, interruptible=False):
        """Walk `tiles` holding `keys`; returns the tiles actually covered (less if gathering stopped for a full
        bag partway). glide: hop along it (route legs only, see travel)."""
        keys = [k for k in keys if k]
        dirs = [DIRS[k] for k in keys if k in DIRS]
        n = len(dirs) ** -0.5 if dirs else 0
        v = self.speed()  # before the keys go down
        self._dir = (sum(d[0] for d in dirs) * n, sum(d[1] for d in dirs) * n)
        for k in keys:
            win.key_down(k)
        try:
            return self.travel(tiles, may_skip=len(keys) == 1, glide=glide and self.glides(), max_hops=max_hops,
                               interruptible=interruptible, v=v)
        finally:
            for k in keys:
                win.key_up(k)
            self._moved(0, 0)
            self._dir = (0.0, 0.0)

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

    def face_guild_door(self):
        """Left of the Badge Bearer's Guild's door: line up with it. The flight there lands a tile or two off at times, and
        walking right then went past the door (owner, 2026-12-24). The pad's row on the screen only depends on how far
        up or down you stand: GUILD_ROW when you're level with the door."""
        for _ in range(4):
            row = V.guild_pad(self.shot(0, 0, self.w, self.h))
            off = None if row is None else (row * 1009 / self.h - GUILD_ROW) / GUILD_TILE  # tiles
            self.ctl.log("Guild door: " + ("its pad isn't in view" if off is None else f"{abs(off):.1f} tiles {'down' if off > 0 else 'up'}"), "info")
            if off is None or abs(off) < 0.5:
                return
            self.walk(min(abs(off), 4), ["s" if off > 0 else "w"])
            self.ctl.sleep(0.4)

    def face_shop_door(self):
        """On the plateau of Dapper Bear's shop: to the foot of its stairs. The Beesmas Samovar stands where the route cut
        across, and the climb up there ends up to 6 tiles apart (2026-12-25). The door tells where we are: 36 px a tile
        sideways; its bottom edge moves 13 rows a tile back and forth."""
        for _ in range(10):
            at = V.green_door(self.shot(0, 0, self.w, self.h))
            if at is None:  # still on the dark block left of the Samovar
                self.walk(1.5, ["s"])
                self.walk(3, ["d"])
            else:
                x, row = at
                if x > 480:  # beside the Samovar: in front of it first
                    self.walk(min((x - 430) / 36, 4), ["d"])
                elif row > 400:
                    self.walk(min((row - 386) / 13.3, 4), ["s"])
                elif x > 110:  # the stairs' side needs a hop
                    self.run_path(f"down d\njump 0.1\ngo {min((x - 45) / 41, 4):.1f}\nup d")
                elif abs(x - 45) > 25:
                    self.walk(abs(x - 45) / 36, ["d" if x > 45 else "a"])
                else:
                    self.ctl.log("Dapper Bear's shop: in front of the stairs", "info")
                    return
            self.ctl.sleep(0.8)
        self.ctl.log("Dapper Bear's shop: couldn't line up with the stairs", "info")

    def air_wait(self, secs):
        """Wait `secs` of a cannon flight by the clock; longer when the game lags (see AIR_STEP)."""
        t0 = last = self.clock()
        lost, prev = 0.0, None
        box = int(self.w * 0.1), int(self.h * 0.4), int(self.w * 0.35), int(self.h * 0.35), (120, 60)  # the ground, left of you
        while True:
            now = self.clock()
            left = secs - (now - t0) + max(0.0, lost + max(0.0, now - last - AIR_STEP) - AIR_USUAL * secs)
            if left < 0.02 or now - t0 > secs + 1.5:  # (came down already: no new pictures)
                self.ctl.sleep(max(0.0, min(0.02, left)))
                return
            self.ctl.sleep(0.002)  # (every picture is needed: at 20 looks a second it missed some, and flew too far)
            try:
                pic = self.shot(*box)
            except Exception:  # (no picture: by the clock)
                self.ctl.sleep(max(0.0, secs - (self.clock() - t0)))
                return
            if prev is None:
                prev = pic
            elif np.abs(pic - prev).mean() > 0.35:
                now = self.clock()
                lost += max(0.0, now - last - AIR_STEP)
                prev, last = pic, now

    def run_path(self, text, glide=True):
        self.moved = True  # routes also move by held keys and jumps, not only walk legs
        self.at_home = False
        slot = self.route_slot()
        held = []
        # Natro sends taps instantly ({space 2}); ours take ~0.1s each while steering keys stay held, which
        # stretches cannon flights (Pumpkin landed on the ramp). Time spent tapping comes off the next wait.
        debt = 0.0
        trail = text, self.at, self.yaw, self.trail is None
        # Cannon flights are filmed like the walk home: a missed one couldn't be seen afterwards (Pineapple, owner 2027-01-01)
        film = self._start_capture("flight", 1) if "cannon" in text.split("\n") and not getattr(self, "_capture", None) else None
        try:
            lines = text.splitlines()
            shot = next((n for n, line in enumerate(lines) if line.split()[:1] in (["cannon"], ["fire"])), len(lines))
            down = max((n for n, line in enumerate(lines) if line == "tap space"), default=0)  # lets go of the glider
            for n, line in enumerate(lines):
                self.trail = *trail, n, self.clock()
                line, run = self._skip(line.strip())
                if not line or not run:
                    continue
                op, *a = line.split()
                if op not in ("tap", "rot", "wait", "down", "up"):
                    debt = 0.0  # walks are measured in distance, not time
                if op in ("glide", "cannon", "fire") or line == "tap e":  # flights and portals aren't counted
                    self.at = None  # (chain.arrive says where that ended)
                if op == "w":  # straight legs glide; diagonal ones slide along walls on purpose, so they walk
                    hops = [int(t[4:]) for t in a[1:] if t.startswith("hops")]
                    keys = [t for t in a[1:] if not t.startswith("hops")]
                    self.walk(float(a[0]), keys, glide=glide and len(keys) == 1, max_hops=hops[0] if hops else 99)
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
                elif op == "hop":  # onto the red cannon's ramp, after "ramp" and "down d"
                    self.ramp_hop()
                elif op == "again":  # after the hop between the blocks behind the 35 bee gate, w held: 3 of 37 stopped at the edge
                    for _ in range(3):
                        if not self.blocked(0.2):
                            break
                        self.ctl.log("Still below the edge; hopping again", "info")
                        self.hop()
                        self.travel(4)
                elif op == "door":
                    self.face_guild_door()
                elif op == "shopdoor":
                    self.face_shop_door()
                elif op == "here":  # here <word>: its prompt shows already, so the steps after this would only lead away from it
                    if a[0] == "hive":  # (it pops up a moment after you stop; one look was just too early, 2027-01-01)
                        if any(self.at_hive() or self.ctl.sleep(0.15) for _ in range(6)):
                            return
                    elif self.e_key() and a[0] in self.prompt_text().lower():
                        return
                elif op == "hives":
                    self.up_to_hives()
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
                    self.to_ramp(slot, glide=True)
                elif op == "cannon":
                    near, self.by_cannon = getattr(self, "by_cannon", False), False
                    if near:  # on foot to hive 1 (chain.to_cannon), a few tiles off: up to the hive's wall, along it into the
                        # notch beside the ramp, and out of it. Left first: too far right it went up the ramp (2026-12-28)
                        for n, k in ((2.8, "wa"), (6, "w"), (10, "d"), (6, "w"), (2, "s")):
                            self.walk(n, list(k))
                    else:
                        self.to_ramp(slot, glide=True)
                    self.goto_cannon(4 if near else 0)
                elif line == "tap space" and shot < n < down:  # opens the glider: a freeze during the press counts as well
                    win.key_down("space")
                    try:
                        self.air_wait(0.08)
                    finally:
                        win.key_up("space")
                    self.air_wait(0.08)
                    debt += 0.16
                elif op == "tap":
                    t = time.time()
                    if a[0] == "space":  # (held a bit longer, for a slow PC)
                        win.tap("space", 0.08)
                        self.ctl.sleep(0.08)
                    else:
                        self.tap(a[0])
                    debt += time.time() - t
                    if a[0] == "e":  # meant for a portal/cannon; if it opened a shop, the route is off
                        self.ctl.sleep(0.8)
                        if self.leave_shop():
                            raise PathFailed("Pressed E next to a shop instead of the portal")
                elif op == "fire":  # press E only at that cannon ("Spend 25,000 Honey to Play Memory Match" is nearby)
                    k = "a" if a[0] == "blue" else "d"  # the way onto its platform (the other one leads off it)
                    if not self.find_prompt(f"fire_{a[0]}", k):
                        # The hop onto its platform didn't take (Stump, 2026-12-23): up against its side, hop again
                        # with the key held: let go for the hop it didn't get up there either (2026-12-28)
                        self.run_path(f"down {k}\ngo 5\njump 0.05\ngo 4\nup {k}\nwait 0.8", glide=False)
                        if not self.find_prompt(f"fire_{a[0]}", k):
                            raise PathFailed(f"Not at the {a[0]} cannon")
                    self.tap("e")
                elif op == "wait":
                    (self.air_wait if shot < n < down else self.ctl.sleep)(max(0.0, float(a[0]) - debt))
                    debt = 0.0
                else:
                    raise ValueError(f"Unknown path step: {line}")
        finally:
            for k in held:  # never leave a key stuck down if a path ends early or is stopped
                win.key_up(k)
            if film:
                film.clear()
                self._capture = None

    def shift_locked(self):
        """True when the blue shift-lock icon is lit (bottom-left corner)."""
        return V.find(self.shot(5, self.h - 54, 50, 50), "shiftlock", 2) is not None

    def shift_lock(self, on):
        """Shift-lock on or off; True when its icon then shows it. A slow PC can miss the key or show the icon late: pressed
        again after 1.5 s. 3 times at most: where the icon is never recognised that's the same as pressing once."""
        on = bool(on)
        for n in range(4):
            if self.shift_locked() == on:
                return True
            if n == 3:
                return False
            self.tap("lshift")
            for _ in range(10):
                self.ctl.sleep(0.15)
                if self.shift_locked() == on:
                    return True

    # ---------------------------------------------------------- hive
    def make_honey(self):
        """True if the blue prompt actually says "Make Honey". Cannons and shop entrances use the same blue
        E banner; their lettering scores ~0.4-0.56 against it, Make Honey scores 1.0."""
        return self.prompt_says("makehoney")

    def find_prompt(self, lettering, first="d"):
        """Look for a prompt with this lettering where we stand, then in short steps right (up to 4.5
        tiles) and back left past the start (up to 4.5 tiles the other way). Never presses E. first="a": left first."""
        for key, steps in ((None, 1), (first, 3), ("a" if first == "d" else "d", 6)):
            for _ in range(steps):
                if key:
                    self.walk(1.5, [key])
                if any(self.prompt_says(lettering) or self.ctl.sleep(0.15) for _ in range(3)):
                    return True
        return False

    def _lettering(self):
        """The E prompt's lettering as a picture, or None without an E prompt."""
        img = self.shot(self.w // 2 - 250, self.offset() + 30, 500, 120)
        hit = V.find(img, "e_button", 2)
        if not hit:
            return None
        # The lettering starts ~84px right of and ~10px below the E key's top-left: search just there.
        x, y = hit[0] + 70, max(0, hit[1])
        return img[y:y + 75, x:x + 300]

    def prompt_says(self, lettering):
        """True if an E prompt is showing and its lettering matches templates/<lettering>.png."""
        crop = self._lettering()
        if crop is None:
            return False
        score = V.match_score(crop, lettering, 40)
        return score >= 0.8 or (score < 0.6 and self._relearn_lettering(lettering, crop, score))

    # What OCR must read in a prompt before its lettering template may be re-learned from the screen.
    LETTERING_WORDS = {"makehoney": "Make Honey", "fire_yellow": "Yellow Cannon", "fire_blue": "Blue Cannon"}

    def _relearn_lettering(self, lettering, crop, old):
        """The lettering doesn't match its template at all, but if OCR (which doesn't care about the font)
        reads the right words, the game's font changed: save the lettering on screen as the new template so
        detection keeps working. A bee flying over the text only lowers the score a little (kept >= 0.6),
        a cannon's or shop's prompt is caught by the OCR check."""
        from . import ocr
        words = self.LETTERING_WORDS.get(lettering)
        if not words or not ocr.similar(" ".join(t for t, _ in ocr.read(crop, scale=2)), words):
            return False
        # A banner pops in drawn bigger for a moment (Make Honey right after Stop Making Honey): that's no font
        # change. It got saved that way and the next normal banner didn't match it: two "font changes" a second
        # apart, every few days (2026-12-19). So look again once it has settled, and only re-learn a lasting one.
        self.ctl.sleep(0.5)
        crop = self._lettering()
        if crop is None:
            return False
        again = V.match_score(crop, lettering, 40)
        if again >= 0.8:
            return True
        if again >= 0.6 or not ocr.similar(" ".join(t for t, _ in ocr.read(crop, scale=2)), words):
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
        # That banner with pollen in the bag isn't one: a neighbour's blue balloon behind the spot looks like it, and a walk home
        # "found the hive" two hives too early with a full bag; the way to the cannon then began there (5 times, 2026-12-30)
        p = self.prompt()
        return (p == "blue" and self.make_honey()) or (p == "info" and not self.backpack()) or (p == "red" and not self.in_shop())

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
        # Inside the hive isn't always black: 2026-12-11 it was flat dark purple (48,43,65), dark share 1%, and the
        # route left backwards. A view that's one flat colour is a wall up against the camera: 95% within 15 of the
        # middle colour there; facing the hive 3-21%, gather frames at most 47%.
        flat = (np.abs(img - np.median(img.reshape(-1, 3), 0)).max(-1) < 15).mean()
        return dark > 0.5 or grass > 0.45 or flat > 0.8

    def line_up_camera(self):
        """After a reset: make sure the camera faces your hive, the view every walk path starts from. Like
        Natro's nm_HiveCameraDirection: first trust the view the game gives on respawn (it faces the hive);
        if that's facing away, turn 180° and check again; only then search all 8 directions.
        (The old way searched first and scored yellow, which in a full server of skinned hives picked a
        neighbour's wall 45-90° off.)"""
        def look():
            self.ctl.sleep(0.4)  # let the camera settle after the respawn
            img = self.shot(0, self.offset() + 80, self.w, int(self.h * 0.55) - self.offset() - 80)
            return self.facing_away(), V.yellow_share(img)
        # Facing away isn't always dark: from the front of the pad it's the fence and the chest, and the route left backwards
        # (3 of 24 times, 2026-12-30). But no honeycomb: at most 3% yellow in all 5 pictures of it, facing the hive 9% (hive 1
        # behind its balloon) to 51%
        away, yellow = look()
        if not away and yellow > 0.06:
            return True
        self.tap(",", 4)
        away2, yellow2 = look()
        if not away2 and (away or yellow2 > yellow):
            self.ctl.log("Camera was facing away from the hive after the reset; turned it round", "info")
            return True
        if not away:  # a hive with hardly any yellow
            self.tap(",", 4)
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

    def reset(self, convert=True):
        """Respawn on the hive pad and point the camera away from the hive, ready for any walk path. convert=False:
        don't empty the bag first (?players only walks the hive row: it waited for the whole bag, owner 2026-12-21)."""
        self.tilted = 0  # a respawn puts the camera's tilt back to the default
        self.at_home = self.by_cannon = False
        for attempt in range(1, 6):
            self.ctl.status(f"Resetting character ({attempt})")
            if attempt > 1:  # an open conversation blocks every reset (Polar Bear 2026-12-19, Panda Bear 2026-12-25)
                from . import quests, reconnect
                if reconnect.disconnected(self):  # after a kick no reset ever works (owner, 2026-12-26): rejoin right away
                    raise NoRoblox("Disconnected")
                quests.talk(self, self.ctl, press=False)
                if attempt > 2 and getattr(self, "talk_stuck", False):  # the next resets wouldn't work either
                    raise ResetFailed("A conversation won't close")
            self.respawn()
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
                self._after_respawn()
                self.moved, self.trail = False, None
                self.at, self.yaw = None, 0  # (on the pad every way starts from the hive: the map isn't needed)
                # Pollen in the bag on the pad (Make Honey / Stop Making Honey showing): convert it before anything
                # else (owner, 2026-12-10; every step resets through here and most didn't convert after it). Not
                # the balloon: emptying it took 3 min and the "Balloon" setting decides when (owner).
                if convert and self.prompt() in ("blue", "red") and not self.in_shop() and self.backpack():
                    self.convert()
                return True
            from . import memorymatch
            if cols := memorymatch.is_open(self):
                self.ctl.log("A Memory Match board was still open; finishing it", "warn")
                memorymatch.play(self, self.ctl, cols)
        raise ResetFailed("Not on the hive pad after 5 resets")

    def respawn(self, wait=0):
        """Esc, R, Enter: the character dies and respawns (on your hive pad, or at the spawn without a hive). reset()
        waits for the pad; ?claim has no hive yet, so it only waits `wait` seconds (2026-12-20: reset gave up there
        with "Not on the hive pad after 5 resets" before ?claim walked a step)."""
        self.focus()
        self.leave_shop()
        self.close_menus()
        self.shift_lock(False)
        self.close_chat()
        win.let_go()  # with Ctrl still down, Esc opens the Start menu instead
        for k in ("esc", "r", "enter"):
            # Enter held 0.15 s: like the chat box, the respawn box sometimes ignores a 0.05 s tap (it sat
            # open for 11 s, 2026-12-07).
            win.tap(k, 0.15 if k == "enter" else 0.05)
            self.ctl.sleep(0.25 + self.keydelay())
        self._confirm_respawn()
        self.tilted = 0
        self.moved, self.at = True, None
        if wait:
            self.ctl.sleep(wait)

    def _after_respawn(self):
        """Back on the pad: zoom right out and make the camera face the hive, the view every route starts from."""
        # Zoom out BEFORE judging the view: zoom carries over a respawn, and zoomed all the way in (BSS's
        # closest view, after a stray mouse wheel) facing away showed plain sand, which passed as "facing
        # the hive" and the route left backwards (2026-12-07). Zoomed out, facing away puts the
        # camera inside the hive (dark), which facing_away() catches.
        self.tap("o", 10)
        self.line_up_camera()
        self.tap("o", 5)  # and end zoomed out, as Natro does

    def died_home(self):
        """Just died and back on the hive pad: ready for a cannon route without resetting once more (a reset is another
        ~8 s; Robo Bear rounds, owner 2026-12-16). False if it isn't on the pad after all. Like coming home on foot,
        walking routes still reset first (from_hive)."""
        self.shift_lock(False)
        self.tilted = 0  # a respawn puts the tilt back
        t0, seen = time.time(), 0
        while time.time() - t0 < 4 and seen < 2:
            seen = seen + 1 if self.on_pad() else 0
            self.ctl.sleep(0.3)
        if seen < 2:
            return False
        self._after_respawn()
        self.at_home = True
        return True

    def in_shop(self):
        """Inside a shop (its blue Buy/Equip panel is on screen and the Leave Shop E prompt shows)."""
        img = self.shot(self.w // 2 - 200, int(self.h * 0.76), 400, int(self.h * 0.12))
        return V.shop_panel(img) and self.e_key()

    def leave_shop(self, meant=False):
        """If a walk accidentally pressed E next to a shop, press E again to leave it (as Natro does). meant: it was opened
        on purpose, so that's not worth a warning."""
        left = False
        for _ in range(3):
            if not self.in_shop():
                break
            self.tap("e")
            self.ctl.sleep(1.2)
            left = True
        if left and not meant:
            self.ctl.log("Left a shop the character had walked into", "warn")
        return left

    def open_tab(self):
        """Index (into V.MENU_TABS) of the game menu that's open now, or None."""
        return self._menu(V.menu_vote)  # panel colour + tab icons combined

    def ui(self):
        """How big the game's menus are, compared with this PC's: 1. They keep their size in pixels in every window
        (measured from 1000x640 to 1920x1080, 2026-12-25; from 12-18 on it reckoned that they grow with the height, and no
        menu was seen in a window that wasn't 1009 to 1015 px tall, fullscreen for one). On the owner's laptop that
        reckoning helped, so it's still tried when 1 finds nothing, and _menu remembers which one fits."""
        return getattr(self, "_ui", 1.0)

    def _menu(self, test):
        """test(the panel's strip, the row of tab icons, size) at each size the menus may have; the first answer, or None."""
        oy = self.offset()
        for k in dict.fromkeys((self.ui(), 1.0, self.h / 1009)):
            y, r = oy + int(V.MENU_TAB_Y * k), int(22 * k)
            y0, y1 = int(V.MENU_STRIP_Y[0] * k), min(int(V.MENU_STRIP_Y[1] * k), self.h - oy - 130)  # (the hotbar is over its end)
            if y1 - y0 < 100:
                continue
            x = int((V.MENU_STRIP_X + (k != 1)) * k)  # (two columns wide: resized, its second one is the clean one)
            got = test(self.shot(x, oy + y0, 1, y1 - y0)[:, 0], self.shot(0, y - r, int(360 * k), 2 * r), k)
            if got is not None:
                self._ui = k
                return got
        return None

    def tab_at(self, i):
        """Client (x, y) of menu tab i."""
        return V.tab_xs(self.ui())[i], self.offset() + int(V.MENU_TAB_Y * self.ui())

    def open_menu(self, name):
        """Open the game menu `name` (Inventory, Quests, Bees, Badges, Settings, Shop). Its tab toggles, so
        if that menu is already open it's left open (clicking would close it); another open menu is closed
        first."""
        want = V.MENU_TABS.index(name)
        from . import stickers
        stickers.close_window(self, self.ctl)  # an open Sticker Book sits over the Inventory
        self.close_combos()
        tab = self.open_tab()
        if tab == want:
            return
        if tab is not None:
            self.close_menus()
        self.click_at(*self.tab_at(want))
        for _ in range(8):  # on as soon as it shows (was a fixed 0.8 s)
            if self.open_tab() == want:
                self.ctl.sleep(0.15)  # let its rows finish drawing
                return
            self.ctl.sleep(0.1)

    def chat_open(self):
        """The Roblox chat is showing: its top-bar button is filled white (an outline when hidden)."""
        return float(self.shot(130, 26, 16, 10)[..., :3].mean()) > 150

    def close_chat(self):
        """Hide the chat when it's open: it covers the right side of the screen, where shops and menus show their
        text (owner, 2026-12-15; a White Drive was skipped because of it). Commands that need it open it themselves
        (players.send_chat)."""
        if not self.chat_open():
            return False
        self.click_at(138, 33)
        self.ctl.sleep(0.2)
        self.ctl.log("Closed the chat", "info")
        return True

    def close_menus(self, keep=None):
        """If one of the game's menu tabs (Inventory, Quests, Bees, Badges, Settings, Shop) is open,
        click its tab to close it. Returns True if something was closed. keep: a menu left open (the Quests menu
        a quest gather watches)."""
        closed = self.close_bee_card()
        from . import stickers
        closed = stickers.close_window(self, self.ctl) or closed
        closed = self.close_combos() or closed
        for attempt in range(3):
            tab = self.open_tab()
            if tab is None or (keep and tab == V.MENU_TABS.index(keep)):
                break
            if attempt:  # an open Yes/No box covers everything, the menus too: No
                from . import shop
                if shop.asked(self):
                    shop.answer(self, self.ctl, ())
            self.click_at(*self.tab_at(tab))
            self.ctl.log(f"Closing the {V.MENU_TABS[tab]} menu" + (f" (try {attempt + 1})" if attempt else ""), "info")
            closed = True
        return closed

    def close_combos(self):
        """The Hive Combos window (new 2026-12-25, opened from the Bees menu) has a grey panel of its own, so open_tab
        doesn't know it: left open, it covered the view for whole trips, and opening Bees only closed it."""
        if not self._menu(lambda strip, row, k: V.combos_window(strip, row, k) or None):
            return False
        self.click_at(*self.tab_at(V.MENU_TABS.index("Bees")))
        self.ctl.log("Closed the Hive Combos window", "info")
        self.ctl.sleep(0.4)
        return True

    def close_bee_card(self):
        """Clicking a bee in a hive opens its info card (red X, yellow title, stats) over the middle of the
        screen, hiding the view. Spot its X button (scores 1.0; the red cannon, also red, ~0.66) and click it."""
        top = self.offset() + 80
        for _ in range(2):
            img = self.shot(self.w // 2 - 300, top, 600, int(self.h * 0.5))
            hit = V.find(img, "beecard_x", 30) or V.find(img, "result_x", 30)  # ("Your Riley Bee transformed into a...": a lower bar)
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

    def hop(self):
        """Jump while walking on for 2 tiles. Space stays down for one of them: 0.1 s fell into a hang of the game and there was
        no jump at all (Spirit Bear, 2026-12-30). Let go long before the landing (0.5 s), so it's one jump."""
        win.key_down("space")
        try:
            self.ctl.sleep(0.1)
            self.travel(1)
        finally:
            win.key_up("space")
        self.travel(1)

    def blocked(self, still=0.4):
        """Keys are down but the picture stands still for 0.9 s: pushing against a wall. At the ramp walking or hopping changes
        50-90% of it in 0.3 s, pushing up to 24% (your bees), 42% while the camera settles. Behind the 35 bee gate walking is
        32-60% (32 at night), pushing 0-12%, so still=0.2 there (films of 2026-12-30). Not for everywhere: at night behind
        the palm leaf (Spirit Bear's ledge) walking changes too little as well."""
        look = lambda: self.shot(0, int(self.h * 0.2), self.w, int(self.h * 0.6))[::8, ::8].mean(-1)
        a = look()
        for _ in range(3):
            self.ctl.sleep(0.3)
            b = look()
            if a.shape != b.shape or (np.abs(b - a) > 8).mean() > still:
                return False
            a = b
        return True

    def _pushing(self, seen):
        """blocked() for a loop that has to keep looking at other things: call it over and over with the same list. True once
        the picture stood still for 0.6 s."""
        now = time.time()
        if seen and now - seen[0] < 0.3:
            return False
        b = self.shot(0, int(self.h * 0.2), self.w, int(self.h * 0.6))[::8, ::8].mean(-1)
        same = seen and seen[1].shape == b.shape and (np.abs(b - seen[1]) > 8).mean() <= 0.4
        seen[:] = now, b, seen[2] + 1 if same else 0
        return seen[2] >= 2

    def to_ramp(self, slot, glide=False):
        """From your hive along the hive wall to the ramp's foot. A step off the wall on the way: pressed to it, it got
        caught in the gap between two hives (slot 6, 2026-12-31). The last bit until the ramp's side stops you: counted only, a
        walk that was slowed down ended in front of a hive and the hop onto the ramp was for nothing (owner, 2026-12-31)."""
        self.walk(5, ["w"])
        self.walk(1.5, ["s"])
        self.walk(SLOT_GAP * slot - 8, ["d"], glide=glide)
        seen, t = [], time.time()
        win.key_down("d")
        try:
            while time.time() - t < 3 and not self._pushing(seen):
                self.ctl.sleep(0.05)
        finally:
            win.key_up("d")
        self.walk(1.5, ["w"])  # (any further forward the cannon's barrel is in the way; further back you pass behind it)

    def ramp_hop(self):
        """From the ramp's foot up onto it, d held. Without the jump it pushes against the ramp's side and every later step is
        one ledge behind: hop again. (On the ramp: 8.5 tiles further when this ends.)"""
        for n in range(4):
            self.hop()
            if n == 0:
                self.walk(1.8, ["w"])
            self.travel(4)  # (without the jump it's still walking up to the ramp until here)
            if not self.blocked():
                return
            self.ctl.log("The hop onto the ramp didn't take; hopping again", "info")

    def past_hives(self):
        """On the ramp: gone past the red cannon, as the hives' yellow isn't on the left any more. (Up to 4% there, 33% or more
        short of it, at night too: films of 2026-12-31.)"""
        img = self.shot(0, int(self.h * 0.15), self.w // 2, int(self.h * 0.65))[::4, ::4, :3].astype(np.float32) + 1
        r, g, b = img[..., 0], img[..., 1], img[..., 2]
        return ((r > 60) & (g > 0.68 * r) & (g < 1.02 * r) & (b < 0.38 * r)).mean() < 0.05

    def goto_cannon(self, up=0):
        """From the bottom of the ramp, hop up and walk right until the red cannon's E prompt shows,
        then back up if we ran past it (Natro's approach). Up to 3 tries, resetting in between. up: this many
        tiles further from the back wall than the ramp leaves you."""
        from . import chain, ocr
        self.moved = True
        slot = self.route_slot()
        for attempt in range(3):
            win.key_down("d")
            try:
                self.hop()
                if up:  # straight, not slanting into the cannon's barrel (2026-12-28)
                    win.key_up("d")
                    self.walk(up, ["w"])
                    win.key_down("d")
                self.walk(1.5, ["w"])
                t0 = t1 = time.time()
                hops, past, seen = 0, 0, []
                while time.time() - t0 < 14 and past < 4:  # (past it: it ran on, over the edge into the pit behind)
                    self.ctl.sleep(0.05)
                    pic = self.e_pic()  # (first: on a busy PC it ran by while the other looks were taken, 2026-12-31)
                    past = past + 1 if not up and pic is None and self.past_hives() else 0
                    if up and time.time() - t1 > 1.5:  # up against the barrel: round behind it (Sunflower, 2026-12-28)
                        self.walk(2, ["w"])
                        t1 = time.time()
                    elif not up and (self._pushing(seen) or time.time() - t1 > 80 / self.speed()):
                        # The walk ended short of the ramp (a slow PC), so the hop did too, and it stood pushing against the
                        # ramp's side for 10 s (all 4 pictures, 2026-12-29; it's 2 s to the cannon at 32): hop again. Or it's on
                        # the ramp, caught on the cannon's wheel (2026-12-31): the hop gets it round that too.
                        # Every second time back first: it may be caught in the gap between two hives
                        hops += 1
                        if hops % 2 == 0:
                            self.walk(2, ["s"])
                        self.hop()
                        self.walk(1.5, ["w"])
                        t1 = time.time()
                        seen.clear()
                    # Stop first, then read it: ran past it while reading (2026-12-28). It slides on a bit, so step back to it; one
                    # look only and it went on right, over the platform's edge and down where nothing leads back up (3 times on
                    # 2026-12-31). Another prompt (Black Bear's) is read twice, then on. And what stopped it is read first: a
                    # player at the first hive has "Send Trade Request", and it went looking left for that, off the way and
                    # behind the cannon's wheel (owner, 2026-12-31: "it just needs to keep walking right").
                    if pic is None:
                        pic = self.e_pic()
                    if pic is not None:
                        win.key_up("d")
                        words = self.prompt_text(img=pic).lower().split()
                        if words and not any(ocr.similar(t, "cannon", 0.6) for t in words):
                            win.key_down("d")
                            continue
                        other = 0
                        for key, n in (("a", 1), ("s", 1.5), ("a", 1), ("s", 1), ("a", 0)):  # (behind it the prompt is narrow)
                            self.ctl.sleep(0.2)
                            if self.at_cannon():
                                return True
                            if not self.e_key():
                                self.walk(n, [key])
                            elif other:
                                break
                            else:
                                other = 1
                        win.key_down("d")
                        self.ctl.sleep(0.15)
            finally:
                win.key_up("d")
            for n in range(14):  # ran past it? step back left until the prompt is there
                self.ctl.sleep(0.5)
                if self.at_cannon():
                    return True
                if n == 3:  # it went by behind the cannon, into the back corner (3 times on 2026-12-31): no prompt there
                    self.walk(2, ["s"])
                self.walk(1.5, ["a"])
            self.ctl.log(f"Didn't reach the cannon (try {attempt + 1}); resetting", "warn")
            self.save_miss("cannon")
            chain.missed(self)  # (came on foot: that way was wrong)
            if not self.missed_walk():
                self.reset()
            slot, up = self.route_slot(), 0
            self.to_ramp(slot)
        raise RuntimeError("Couldn't reach the red cannon after 3 tries")

    def missed_walk(self):
        """A walk from the hive didn't get there. The second time within 10 minutes: are the hive slot and the move speed
        right (every such walk is timed with them)? By walking the row of hives and from the game's Settings menu, at most once
        an hour (owner, 2026-12-29: 5 missed cannons and 2 missed givers in 10 minutes, because the gifted Hasty Bee was gone:
        28 instead of 32.2, all walks 15% short). True: checked, and back on the pad."""
        now = time.time()
        self.misses = [t for t in getattr(self, "misses", []) if now - t < 600] + [now]
        if len(self.misses) < 2 or now - getattr(self, "slot_checked", 0) < 3600:
            return False
        from . import players, scan
        self.slot_checked, old = now, self.route_slot()
        self.ctl.log(f"Two walks missed: checking your hive slot ({old}) and move speed", "info")
        slot, why = players.detect_hive_slot(self, self.ctl)
        if slot and slot != old:
            self.ctl.set_setting("settings.hiveSlot", slot)
            self.ctl.log(f"Hive slot: {old} -> {slot} ({why})", "ok")
        else:
            self.ctl.log(f"Hive slot {old} is right" if slot else f"Hive slot not checked: {why}", "info")
        was = float(self.ctl.cfg("settings.moveSpeed", 28))
        speed, why = scan.read_movespeed(self, self.ctl)
        if speed and abs(speed - was) > 0.3:
            self.ctl.set_setting("settings.moveSpeed", speed)
            self.ctl.log(f"Move speed: {was:g} -> {speed:g}", "ok")
        else:
            self.ctl.log(f"Move speed {was:g} is right" if speed else f"Move speed not checked: {why}", "info")
        self.reset()
        return True

    def at_cannon(self):
        """The red cannon's "Fire the Red Cannon" prompt is up. Any E prompt isn't enough: the Black Bear
        stands right by the cannon and his "Talk to Black Bear" prompt also shows there. Still up after the reading: slid past it
        in that time, E did nothing and the flight's steps were walked on the ground (Spider, 2026-12-31)."""
        return self.e_key() and "cannon" in self.prompt_text().lower() and self.e_key()

    def up_to_hives(self):
        """After the glide from Pine Tree: really up against the hives? Their honeycomb fills 0.4 of the view and more there by
        day (0.3 at night, 0.38 in a snow storm, 0.17 with a level camera and a big balloon in front), up to 0.32 from 4 tiles
        off, 0.14 at most behind something (V.hive_share). Some glides come down short, behind the fence, lamp post or folding boards on either side of the gap; the search to the left then went along behind those and got
        jammed (6 misses 2026-12-28 to 2027-01-01, three of them in the very same spot beside the Beequip Storage). So: a bit
        further (a glide that only dropped early), then back out and round it on the right, then on the left."""
        for n, way in enumerate(([(12, "w")], [(6, "s"), (7, "d"), (30, "w")], [(6, "s"), (14, "a"), (30, "w")], [])):
            self.ctl.sleep(0.3)
            top = self.offset() + 80
            if V.hive_share(self.shot(0, top, self.w, int(self.h * 0.55) - top)) >= (0.16 if n else 0.36):
                return
            if n == 1:
                self.ctl.log("Came down short of the hives; going round what's in the way", "info")
                self.save_miss("hive_short")
            for tiles, k in way:  # (the hives stop the last one)
                self.walk(tiles, [k])
        raise PathFailed("Stuck short of the hives")

    def find_hive_slot(self):
        """Natro's nm_findHiveSlot, run from the red-cannon end of the hive row (where HOME leaves you):
        hold left, checking for a prompt the whole way, but only as far as your slot can be (so a miss
        stays within reach of the overshoot check). The moment any E key shows, let go and check it
        says Make Honey; if not, keep walking. Then Natro's overshoot check: wait 0.5s, look,
        otherwise step 1.5 tiles back right (up to 9 times). If that all fails you were too far from the hives for a
        prompt (2026-12-24: over the pad's front edge the whole way), so walk up to your hive, step back into HOME's
        lane from there and look; if that isn't it either, search once more from the red-cannon end."""
        for attempt in range(2):
            if attempt:
                self.ctl.log("Didn't find the hive; lining up on the hive wall and searching again", "info")
                self.save_miss("hive")
                # _overshoot ends 4 tiles right of your pad's middle, up to 9 if you were that far out: there the ramp
                # stops you later (in game 2026-12-24: 4.4 left ended in the gap beside the hive)
                self.walk(*((6.5, ["a"]) if seen else (7, ["d"])))  # (no prompt at all: still where the way left ended)
                self.walk(12, ["w"])  # your hive stops this early
                self.walk(2.9, ["s"])
                self.ctl.sleep(0.3)
                if self.at_hive():
                    return True
                self.walk(60, ["d"])  # the wall at the ramp end stops this early
            self._prompts = 0
            if self._sweep_left(self.route_slot() * SLOT_GAP + 4):
                return True
            seen = self._prompts  # no hive's prompt the whole way: the wrong lane, 9 looks on the way back find nothing either
            if (seen or attempt) and self._overshoot():
                return True
        return False

    def _sweep_left(self, tiles):
        if self.at_hive():
            return True
        self.moved = True
        done, last = 0.0, self.clock()
        win.key_down("a")
        try:
            while done < tiles * 4:
                self.ctl.sleep(0.02)
                now = self.clock()
                done += self.speed() * (now - last)
                last = now
                if self.e_key():
                    self._prompts += 1
                    # yours by its lettering, or by how far it is from the end wall (as reconnect._pads counts them):
                    # at Haste x10 the prompt is gone again before it's read
                    mine = self.make_honey() or abs(done / 4 - 4.1 - (self.route_slot() - 1) * SLOT_GAP) < SLOT_GAP / 2
                    win.key_up("a")
                    self.ctl.sleep(0.3)
                    if self.at_hive():
                        return True
                    if mine:  # Haste carried you past it: step back now, not after the next hives too
                        break
                    win.key_down("a")
                    last = self.clock()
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
            self.hotbar("At hive")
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
            self.hotbar("At hive")
            self.ctl.sleep(1)
        secs = int(time.time() - t0)
        self.ctl.log(f"Balloon emptied in {secs}s", "ok")
        return secs

    # ---------------------------------------------------------- field
    def goto_field(self, field, pause=0, convert=True):
        """pause: walk there, and wait that many seconds 20 tiles before the end of the way, outside the field."""
        if field not in TO_FIELD:
            raise RuntimeError(f"No route to {field} yet. Routes exist for: {', '.join(TO_FIELD)}")
        # Cannon flights glide (double-jump in the air), so they need a Parachute or Glider.
        cannon = (self.ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and field in TO_FIELD_CANNON
                  and self.ctl.cfg("settings.glider", "Glider") != "None") and not pause
        route = TO_FIELD_CANNON[field] if cannon else TO_FIELD[field]
        from . import chain
        self.goal = f"field:{field}"
        if not pause and chain.go(self, f"field:{field}", route):
            return True
        self.from_hive(route, convert)
        self.ctl.status(f"{'Cannon' if cannon else 'Walking'} to {field}")
        self.leave_shop()
        self.close_menus()
        self.shift_lock(False)
        if pause:
            there, route = split_route(route, 20)
            self.run_path(there)
            self.ctl.status(f"Waiting for the bees before {field}")
            self.ctl.sleep(pause)
            self.ctl.status(f"Walking to {field}")
        self.run_path(route)
        chain.arrive(self, f"field:{field}")

    def trip(self, place, route, glide=True):
        """To a machine or giver: by its usual way from the hive, or straight from where you are if that's quicker (chain.py):
        then it returns True."""
        from . import chain
        chain.reset(self)
        if chain.go(self, place, route):
            return True
        self.from_hive(route)
        self.run_path(route, glide=glide)
        chain.arrive(self, place)

    def from_hive(self, route="", convert=True):
        """Field and planter routes start on your hive pad: if the character has walked anywhere since the last
        reset, reset first. The main loop resets, then runs the extras (Glue, planters, ...), each resetting at
        its start, so the last one left you where it ended and the field route ran from there (owner,
        2026-12-08: after the Glue Dispenser, and after the 3rd planter in Pineapple).
        Except straight after walking home to the hive: a cannon route starts from there without a reset (owner,
        2026-12-11: back wall, right, cannon). Walk home leaves you in the row in front of your hive with the
        route camera, and "cannon" walks to the back wall first and finds the cannon by its prompt, so it doesn't
        need the pad. Walking routes still reset: their legs are measured from the pad."""
        from . import chain
        self.by_cannon = False
        if chain.to_cannon(self, route):  # near enough to walk there instead
            return
        self.at = None
        if self.at_home and route.startswith("cannon"):
            self.at_home, self.yaw = False, 0
            if self.tilted:  # Zephyr's look-down: tilt back what gather() tilted
                self.tap("pgdn", self.tilted)
                self.tilted = 0
                self.ctl.sleep(0.3)
            return
        if getattr(self, "moved", True):
            self.reset(convert=convert)

    def goto_planter(self, field, convert=True):
        """Go to Natro's planter spot in a field: by cannon when that's your move method and Natro has a cannon
        version, else walking. Both end by walking into a wall/corner, so planting and harvesting match."""
        cannon = (self.ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and field in TO_PLANTER_CANNON
                  and self.ctl.cfg("settings.glider", "Glider") != "None")
        route = TO_PLANTER_CANNON[field] if cannon else TO_PLANTER[field]
        out = self.ctl.cfg("planters.stepOut", 2)
        from . import chain
        if field in _PLANTER_TAIL and chain.go(self, f"field:{field}", route, TO_FIELD_CANNON[field]):
            self.run_path(step_out(_PLANTER_TAIL[field], out), glide=False)  # the corner, from the landing in the field
            chain.arrive(self, f"planter:{field}")
            return True
        self.goal = f"planter:{field}"
        self.from_hive(route, convert)
        self.ctl.status(f"{'Cannon' if cannon else 'Walking'} to the planter spot in {field}")
        self.leave_shop()
        self.close_menus()
        self.shift_lock(False)
        # No gliding: planter spots are found by walking into a wall or corner, and a hop clears it (Blue Flower,
        # 2026-12-11: glided into the Blue HQ in the corner, "You must be standing in a field" 4 times)
        self.run_path(step_out(route, out), glide=False)
        chain.arrive(self, f"planter:{field}")

    def walk_home(self, field, may_reset=True):
        film = self._start_capture("home", 1)  # (the walk too: a miss couldn't be seen afterwards, owner 2026-12-31)
        try:
            return self._walk_home(field, may_reset)
        finally:
            film.clear()
            self._capture = None

    def _walk_home(self, field, may_reset=True):
        """may_reset=False: never reset on the way (a Robo Bear convert quest: a reset loses the pollen)."""
        # Zephyr walks home too when "Return" is Walk (owner, 2026-12-10: resetting with a big bag wastes honey).
        # Its look-down tilt doesn't change which way the keys walk, the route starts by walking into the field's
        # top-right corner (walls stop it, so it works from anywhere in the field), and the next reset puts the
        # tilt back (self.tilted stays set until then).
        self.ctl.status("Walking back to hive")
        # A look of its own: the gather's last picture was often left behind half a second old, and then the check waited
        # for a new one that never came and passed. Only looking down: the model learned the field from that view.
        fm = self.field_model() if may_reset and field in EDGE_ANCHOR and self.tilted else None
        if fm and all(self._outside(self._see(fm)) for _ in range(2)):
            # The route home starts by walking into the field's corner, so it only works from inside the field.
            # Off it (a speed burst carried you out as the bag filled: owner's idea for the 24 misses, 2026-12-11)
            # it ends somewhere else at the hive: reset instead (a reset converts too).
            self.ctl.log(f"Off {field} when the bag filled; resetting instead of walking home", "info")
            self.reset()
            return True
        self.shift_lock(False)
        # what the walk was timed with, for checking misses at high speed (owner 2026-12-11: missed the hive 24
        # times overnight, thought to be speed buffs)
        self.hops, v0, t0 = 0, self.speed(), time.time()
        buffs = f"Haste x{self.haste()}, bear {self.bear() or 'none'}, other {', '.join(sorted(self.other_speed_buffs())) or 'none'}"
        route = TO_HIVE[field]
        if self.ctl.cfg("settings.glider", "Glider") != "None" and field in GLIDE_HOME:
            route = GLIDE_HOME[field]
        try:
            # Never hop on the way home: the routes line up on walls, doorways and portals, and a hop flies over them
            # (over Blue HQ's portal, into King Beetle's lair, onto the red cannon's platform; frames 2026-12-23). From
            # 2026-12-20 on 88 of 263 walks with hops missed the hive, 1 of 17 without. Pine Tree's ledge glide stays.
            self.run_path(route, glide=False)
        except PathFailed as e:
            self.ctl.log(f"{e}; giving up on this trip home", "warn")
            return False
        if self.leave_shop():  # ended up in a shop anyway: this trip is lost
            return False
        self.at_home = self.at_hive() or self.find_hive_slot()
        self.ctl.log(f"Walk home: {'found the hive' if self.at_home else 'hive NOT found'} in {time.time() - t0:.0f}s; "
                     f"speed {v0:.1f} at the start ({buffs}), {self.speed():.1f} at the end, {self.hops} glide hops", "info")
        return self.at_home

    def save_miss(self, what):
        """A walk that didn't get there: the screen right now, in settings/captures/<date>/missed (local), so the cause
        can be seen afterwards (owner, 2026-12-24: "failed bad, check what just happened", and there was no picture)."""
        try:
            from PIL import Image
            d = Path(__file__).resolve().parent.parent / "settings" / "captures" / time.strftime("%Y-%m-%d") / "missed"
            d.mkdir(parents=True, exist_ok=True)
            Image.fromarray(self.shot(0, 0, self.w, self.h).astype("uint8")).save(
                d / f"{time.strftime('%H%M%S')}_{re.sub(r'[^A-Za-z0-9]+', '_', what)}.jpg", quality=88)
        except Exception as e:
            self.ctl.log(f"No picture of the miss: {e}", "info")

    def _start_capture(self, what="gather", every=None):
        """Vision > "Capture training frames": while gathering, save a frame every "Capture every" seconds into
        settings/captures/<date>/ (local, never shared) for labelling and training. A background thread, so the
        pattern never waits for it. Returns the Event that keeps it going (cleared when gathering ends)."""
        on = threading.Event()
        if not self.ctl.cfg("vision.capture", False):
            return on
        try:
            every = every or max(0.5, float(str(self.ctl.cfg("vision.captureEvery", "5s")).rstrip("s")))
        except ValueError:
            every = 5.0
        folder = Path(__file__).resolve().parent.parent / "settings" / "captures" / time.strftime("%Y-%m-%d")
        (folder / "chase").mkdir(parents=True, exist_ok=True)
        self._capture = {"q": []}  # chase_duped adds (frame, note) here; saved below, so the chase never waits
        on.set()

        def capture():
            import json
            from PIL import Image
            while on.is_set():
                while self._capture["q"]:
                    img, note = self._capture["q"].pop(0)
                    name = f"c{time.strftime('%H%M%S')}_{int(time.time() * 100) % 100:02d}"
                    try:
                        Image.fromarray(img.astype("uint8")).save(folder / "chase" / f"{name}.jpg", quality=90)
                        (folder / "chase" / f"{name}.json").write_text(json.dumps(note))
                    except Exception:
                        pass
                try:
                    Image.fromarray(self.shot(0, 0, self.w, self.h).astype("uint8")).save(
                        folder / f"f{time.strftime('%H%M%S')}_{int(time.time() * 10) % 10}_{what}.jpg", quality=90)
                except Exception:
                    pass
                end = time.time() + every
                while on.is_set() and time.time() < end:
                    time.sleep(0.1)
        threading.Thread(target=capture, daemon=True).start()
        return on

    def field_align(self, frac):
        """Sideways re-align from the field model's picture: on your own row (just below the feet), find the field's
        left and right edges and step to `frac` of the way across. Returns the tiles walked (0 if already there), or
        None if it can't tell: no fresh picture, an edge off screen or behind a tree."""
        t0, fresh = time.time(), max(0.3, 2.5 * self._look)
        while time.time() - t0 < 0.6 and not (getattr(self, "_field", None) and time.time() - self._field[0] < fresh):
            self.ctl.sleep(0.05)  # a fresh picture (the helper makes one every ~0.1 s)
        seen = getattr(self, "_field", None)
        if not seen or time.time() - seen[0] > fresh:
            return None
        lab = seen[1]
        ph, pw = lab.shape
        fx, fy = int(PLAYER_SPOT[0] * pw), min(ph - 1, int(PLAYER_SPOT[1] * ph) + 2)
        row = lab[fy]
        if row[fx] != 1:
            return None
        l, r = fx, fx
        while l > 0 and row[l - 1] == 1:
            l -= 1
        while r < pw - 1 and row[r + 1] == 1:
            r += 1
        if l == 0 or r == pw - 1 or row[l - 1] == 2 or row[r + 1] == 2:
            return None
        move = (l + frac * (r - l) - fx) / (TILE_PX * ph)  # label pixels -> tiles (TILE_PX is a share of the height)
        if time.time() - seen[0] > 0.3:
            move -= self._where()[0] - seen[2][0]  # walked since that picture
        if abs(move) < 0.7:
            return 0.0
        most = 8.0 if 22 <= (r - l) / (TILE_PX * ph) <= 28 else 4.0  # the whole field seen: trust it (4 fell short each trip)
        move = max(-most, min(most, move))
        self.walk(abs(move), ["d" if move > 0 else "a"])
        self.ctl.log(f"Field re-align: {move:+.1f} tiles across (field {(r - l) / (TILE_PX * ph):.0f} wide here)", "info")
        return move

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

    def _watch_quest(self, key, field):
        """Read the open Quests menu every 3 s while this gather runs (a thread: it only reads the screen, on the
        CPU text reader, so it doesn't stall the walking). When every objective of `key`'s quest that wants
        `field` says Complete, end the gather like a full bag would (_bag_full), saying why (_quest_done), and
        drop the cached quest log so the next round reads what's next. Returns the event that ends it (set when the
        gather ends)."""
        from . import quests
        name, done = quests.questbook.giver_name(key), threading.Event()

        def run():
            while not done.wait(QUEST_LOOK):
                try:
                    objs = quests.view(self, key)
                except Exception:
                    continue
                if done.is_set():  # the gather ended during this read: not the next one's business
                    return
                mine = [o for o in objs or [] if quests.wants(self.ctl, o, field)]
                if mine and all(o["done"] for o in mine):
                    self._quest_done = f"{name}'s quest: the {field} part is done"
                    self._quests = None
                    self._bag_full = self._bag_full or 100
                    return
        threading.Thread(target=run, daemon=True).start()
        return done

    def _watch_night(self):
        """The same for "Hunt at night", every 2 s: gather_interrupt is only asked after a whole pattern loop, 19 s after
        nightfall (owner, 2026-12-28), and a night is short. Not in gathers that night may not end (Robo Bear, helping)."""
        from . import tasks
        ctl, done = self.ctl, threading.Event()
        stop = getattr(ctl, "gather_interrupt", None)
        if not stop or stop != getattr(getattr(ctl, "_ctl", ctl), "gather_interrupt", None):
            return done

        def run():
            while not done.wait(2):
                try:
                    dark = tasks.vicious_due(self, ctl, done.wait)
                except Exception:
                    continue
                if dark and not done.is_set():
                    self._quest_done = tasks.NIGHT
                    self._bag_full = self._bag_full or 100
                    return
        threading.Thread(target=run, daemon=True).start()
        return done

    def gather(self, slot):
        from . import chain
        from .tasks import NIGHT
        c = lambda k, d=None: self.ctl.cfg(f"gather.slot{slot}.{k}", d)
        field, pat, size = c("field"), c("pattern", "Snake"), c("size", "M")
        width, until, max_min = int(c("width", 3)), int(c("untilBag", 95)), float(c("maxMinutes", 15))
        inv_fb, inv_lr = c("invertFB"), c("invertLR")
        turns, loc, dist = int(c("cameraTurns", 0)), c("sprinkler", "Center"), float(c("sprinklerDist", 0) or 0)
        shift = c("shiftLock", True)
        top_down = bool(c("topDown", False))
        drift = bool(c("drift", True)) and pat != "Stationary"  # Natro: FieldDriftCheck, never for Stationary
        zephyr, duped = pat.startswith("Zephyr"), pat == "Zephyr: Duped"
        if zephyr:
            # Zephyr = the tested route (honey A/B 2026-12-09, +33% vs Kettle): look down, camera turns 0, no drift
            # correction (another player's Supreme Saturator looks the same), XSnake M x2 from the edge anchor,
            # whose numbers are for this size. Shift-lock on: the chaser's player spot was measured with it.
            top_down, turns, drift, shift, size, width, inv_fb, inv_lr = True, 0, False, True, "M", 2, False, False
            if field not in EDGE_ANCHOR:
                self.ctl.log(f"Zephyr only knows Pine Tree's edges; in {field} it just looks down"
                             + (" (no token chasing)" if duped else ""), "warn")
        box = EDGE_ANCHOR.get(field, {}).get("box")
        chase = duped and box and self.detector() is not None
        # petal quests (app.gather_in): go for blooms too. Needs the chaser's camera (look-down, turns 0, shift-lock)
        bbox = box or c("bloomBox")
        bchase = bool(c("chaseBlooms")) and bbox and top_down and not turns and shift \
            and self.bloom_detector() is not None
        # Just Smileys (Gather, under Pattern): the other duped tokens pile up, and a Smiley collects them all
        self.smiley_only = bool(c("smileyOnly", False))
        fb = ("s", "w") if inv_fb else ("w", "s")
        lr = ("d", "a") if inv_lr else ("a", "d")
        from . import patterns
        if c("ops"):  # a ready-made loop of legs (rbc.zigzag)
            ops = c("ops")
        elif pat in patterns.names():
            ops = patterns.run(pat, size, width, fb, lr)
        else:
            self.ctl.log(f"No pattern file for {pat}; using Snake.", "warn")
            ops = [("walk", t, list(k)) for k, t in pattern("Snake", size, width, fb, lr)]
        to_spot = c("toMiddle") or sprinkler_legs(field, loc, dist)
        if not to_spot or top_down:
            # Started in the open (no sprinkler corner, or the look-down spot mid-field): walk an unclosed
            # pattern's leftover back so it can't wander off (XSnake M x2 ends 0.6 tiles off: mid-field it crept to
            # Pumpkin's edge in one trip, 2026-12-09). From a corner, Natro's patterns lean into the walls on purpose and the walls re-align them each
            # loop; walking the leftover back there pushed the player out of the field (Pine Tree -> Cactus).
            ex, ey = patterns.trace(ops)[-1]
            back = [("walk", abs(ex), ["a" if ex > 0 else "d"]), ("walk", abs(ey), ["w" if ey > 0 else "s"])]
            ops = ops + [o for o in back if o[1] >= 0.5]
        self.ctl.sleep(1)  # let the character land/settle first, or the sprinkler fails with "You must be
        # standing in a field to build a Sprinkler". Natro's order: walk to the sprinkler spot (e.g. Upper
        # Left, distance 7) with the arrival camera, place the sprinkler, THEN turn the camera for the pattern.
        if top_down:
            # look down at the field: PgUp tilts down (stops at its steepest after ~4 presses). Every trip starts
            # from a reset, which sets the default tilt, so 2 presses always gives the same view. 2 beat 6 for the
            # token model: 68% of gather frames with tokens vs 30% (A/B, 2026-12-09), and most of the field shows.
            # Tilted before the edge anchor: its grass check was measured on this view.
            self.tilted = int(c("topDownTilt", 2))  # hidden setting, for tests; PgUp presses to undo
            self.tap("pgup", self.tilted)
        anchored = top_down and not turns and self.edge_anchor(field, first=True)
        self._fence = spot = None
        if anchored:
            to_spot = []  # the anchor walked to the start spot; it's also how each loop re-aligns
        elif c("bloomBox") and top_down and not turns and self.at and field in chain.FIELDS:
            yaw = self.yaw
            self.ctl.sleep(0.35)
            seen = chain.look(self, field)
            chain.turn(self, yaw)
            if seen:  # to its middle, which the lap and the box for the blooms are measured from
                self._fence, spot, to_spot = field, chain.FIELDS[field][:2], []
                chain.leg(self, spot, glide=False)
        for keys, tiles in to_spot:
            self.walk(tiles, keys)
        self.tap("1")
        if turns:
            self.tap("." if turns > 0 else ",", abs(turns))
        # A quest gather (quests.gather_field): its quest stays in view in the Quests menu, read every 3 s, and the
        # gather ends as soon as the part it's here for says Complete (owner 2026-12-21). Opened before shift-lock
        # and the held click: menus need the mouse.
        qw, self._quest_done, keep, qev, nev = getattr(self, "quest_watch", None), None, None, None, None
        self.quest_watch = None
        if qw and qw[1] == field:
            from . import quests
            if quests.show(self, self.ctl, qw[0]):
                keep = "Quests"  # (watched from the loop's start, below)
            else:
                self.close_menus()
        # Mouse to where the click is held BEFORE shift-lock: with shift-lock on, moving the mouse turns the camera
        # (2026-12-11: the owner's mouse was elsewhere and the move flicked the view up-left, under the ground).
        win.mouse_move(self.x + 350, self.y + self.offset() + 100)
        locked = self.shift_lock(shift) and shift  # (False too where the icon isn't recognised: no checks below then)
        self.ctl.status(f"Gathering · {field} · {pat} {size}×{width}")
        # what every pattern leg is timed with: too high and the legs fall short of the walls that re-align
        # patterns like Kettle (owner's alt, 2026-12-08)
        self.ctl.log(f"Gather speed {self.speed():.1f} (setting {self.ctl.cfg('settings.moveSpeed', 28)}, "
                     f"Haste x{self.haste()}, bear {self.bear() or 'none'}, "
                     f"other {', '.join(sorted(self.other_speed_buffs())) or 'none'})", "info")
        self.hotbar("Gather start", field)
        t0 = self.clock()
        stall = float(self.ctl.cfg("settings.lostCheckSecs", 60) or 0)
        best, last_gain, last_text, last_check = -1, self.clock(), None, 0.0  # (a pause isn't "no pollen")
        win.mouse_button(True)  # the mouse was put in place before shift-lock (above)
        # Like Natro, the backpack is watched every second mid-pattern (see bag_sample) and gathering stops as soon
        # as it's full. The routes home start from where a pattern loop begins, though: stopping mid-loop and
        # heading straight home went into Pumpkin (live tests 2026-12-07). Getting back to the loop's start:
        # - from a sprinkler corner (to_spot): walk into that corner again after the camera is back (below, after
        #   `finally`). Walking the loop's steps backwards can't work there: patterns like Kettle lean into the
        #   walls on purpose, the walls cut legs short, and replaying them in reverse overshot every time.
        # - in the open: the loop's steps replayed backwards (`done` = this loop so far, the last one as far as it
        #   got), which is exact when nothing cut the legs short.
        self._bag_watch, self._bag, self._bag_full, self._bag_since = until, [], None, None
        done, back_to_corner, loops, blind = [], False, 0, 0
        chased, quiet = 0, 0.0
        popped, bquiet, seen_b = 0, 0.0, [0.0]
        chase = chase and anchored  # its field box is measured from the anchored start spot
        capturing = self._start_capture()
        seen, looking = [0.0], threading.Event()
        fm = self.field_model() if top_down and field in EDGE_ANCHOR else None  # (it only learned Pine Tree)
        self._field = self._leg_keys = None
        self._rooms = {} if fm and anchored else None  # (None: no edge stops in this gather)
        if chase or fm or bchase:
            # Looks WHILE you walk: for tokens (so the pattern only stops when there is one to chase; looking
            # between legs made it stall at every turn, owner 2026-12-10) and with the field model, so the off-field
            # check has a fresh picture without stopping. Not game-driving: it only reads the screen.
            det = self.detector() if chase else None
            bdet = self.bloom_detector() if bchase else None
            looking.set()

            def looker():
                while looking.is_set():
                    if getattr(self, "_chasing", False):
                        time.sleep(0.05)
                        continue
                    try:
                        t, at = time.time(), self._where(PIC_DELAY + self._lag)
                        img = self.shot(0, 0, self.w, self.h) if det or bdet else None  # (these need the full picture)
                        if fm:
                            lab = self._see(fm) if img is None else fm(img)
                            if looking.is_set():  # (a look still going when the gather ended left its picture behind)
                                self._field = (t, lab, at)
                                self._look += 0.3 * (time.time() - t - self._look)
                                if self._rooms is not None and not getattr(self, "_chasing", False):
                                    self._see_edges(lab, at)
                        if det and any(n == "Smiley" or n.startswith("Duped") and not self.smiley_only for _, n, _ in det(img, CHASE_CONF)):
                            seen[0] = time.time()
                        if bdet:
                            found = bdet(img, PETAL_CONF)
                            if (any(n == "bloom" and c >= BLOOM_CONF for _, n, c in found)
                                    or sum(n == "petal" for _, n, _ in found) >= 2
                                    or any(n == "petal" and c >= 0.55 for _, n, c in found)):  # one sure petal
                                seen_b[0] = time.time()
                        # a weak graphics card draws the game too: let it (nothing to wait for on a fast one)
                        time.sleep(min(0.4, max(0.0, time.time() - t - 0.15)))
                    except Exception:
                        time.sleep(0.5)
            threading.Thread(target=looker, daemon=True).start()
        # a pattern leg stops as soon as the looker sees a token it may chase (not during a chase: its own walks)
        # ... or as it's about to walk out of the field (2026-12-23: that was twice a trip)
        self._leg_stop = lambda: self._at_edge(self._leg_keys) or (pos is not None and not getattr(self, "_chasing", False) and (
            chase and time.time() - seen[0] < 0.4 and time.time() > quiet
            or bchase and time.time() - seen_b[0] < 0.4 and time.time() > bquiet))
        reads = self._read_along()
        pos, strayed = None, False  # strayed: it was really off the field, so the next loop re-aligns on its edges
        try:
            if keep:
                qev = self._watch_quest(*qw)
            nev = self._watch_night()
            while True:
                if self._bag_full:
                    if top_down and field in EDGE_ANCHOR or self._quest_done == NIGHT:
                        pass  # the way home from here (Pine Tree) works from anywhere in the field; at night it resets
                    elif to_spot and not top_down:  # (looking down it's mid-field: the corner walk went into Pumpkin)
                        self._walk_back([op for op in done if op[0] == "rot"])  # camera only
                        back_to_corner = True
                    elif self._fence and self._find_in_field(spot):
                        self._bag_watch = None  # (this walk must not stop for the full bag)
                        chain.leg(self, spot, glide=False)
                    else:
                        self._walk_back(done)
                    return self._quest_done or f"Backpack {self._bag_full}%"
                done = []
                pos = [0.0, 0.0]  # tiles from the loop's start (camera turns 0 in Zephyr, so keys = directions)
                if anchored and (loops or fm):
                    # sideways from the field picture every loop (no walk to the wall: several seconds a loop);
                    # the wall + edge re-align every REALIGN_EVERY loops for the up-down drift, or when the
                    # picture can't tell (a tree in the way, an edge off screen)
                    aligned = fm and loops % REALIGN_EVERY and not strayed and self.field_align(ALIGN_FRAC) is not None
                    if not aligned and loops and not self.edge_anchor(field):
                        self.ctl.log("Couldn't find the field's edge to re-align on", "warn")
                        pos = None  # the chaser's field box needs a known start
                    elif not aligned and fm:
                        self.field_align(ALIGN_FRAC)  # after the wall re-align: over to the spot across the field
                    elif fm and (d := self.room(EDGE_ANCHOR[field]["edge"], 25)) is not None:
                        # up or down every loop too, from where this loop saw the bottom edge (14 of a night's 43 ways
                        # out were over the bottom, 2026-12-24)
                        up, edge = EDGE_ANCHOR[field]["up"] - d, EDGE_ANCHOR[field]["edge"]
                        if abs(up) > 1.5:
                            self.walk(min(5, abs(up)), [OPPOSITE[edge] if up > 0 else edge])
                            self.ctl.log(f"Field re-align: {abs(up):.1f} tiles {'up' if up > 0 else 'down'}", "info")
                loops += 1
                strayed = False
                if self.clock() - t0 >= max_min * 60:
                    return f"{max_min:g} minutes up"
                stop = getattr(self.ctl, "gather_interrupt", None)
                why = stop() if callable(stop) and self.clock() - t0 > 20 else None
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
                    left = op[1]  # a token seen mid-leg cuts it short; the rest is walked after the chase
                    if op[0] == "wait":  # Stationary: watch the bag meanwhile, and do the checks below (it ran to the
                        while left > 0 and not self._bag_full:  # time limit with a full bag, 2026-12-19)
                            self.ctl.sleep(min(1.0, left))
                            left -= 1.0
                            self.bag_sample()
                            self.swing()
                    keys = op[2] if op[0] == "walk" else []  # (a wait has none: it crashed here, 2026-12-30)
                    while op[0] == "walk":
                        out = self._at_edge(keys)
                        if out:  # only the key that leads out is let go: a diagonal leg carries on along the edge
                            left *= (len(set(keys) - out) / len(keys)) ** 0.5
                            keys = [k for k in keys if k not in out]
                            self.ctl.sleep(0.02)
                            if left < 0.3:
                                break
                        self._leg_keys = keys
                        done.append(("walk", self.walk(left, keys, interruptible=True) or 0, keys))
                        self._leg_keys = None
                        left -= done[-1][1]
                        if self._fence and done[-1][1] >= 5:  # up/down only shows near the field's top and bottom edge:
                            self._outline(5)  # there a lap begun 3 tiles too low is seen, before it goes over the ledge
                        if self._bag_full:
                            break
                        if fm and anchored and self.off_field():
                            walked = self.back_into_field()
                            if walked is None:
                                raise Lost(f"Off {field} and couldn't get back in")
                            if walked >= 0.5:  # 0: a false alarm, nothing to undo
                                self.ctl.log(f"Left the field; walked {walked:.1f} tiles back in", "warn")
                                left, strayed = 0, walked > 2
                                if strayed:
                                    break
                                pos = None  # no longer where the steps say (the chaser needs to know)
                        # only where off_field was made for (Pine Tree's colours and field model): in other fields
                        # it read the field as grass and walked half of every leg back (Bloom training, 2026-12-19)
                        elif top_down and field in EDGE_ANCHOR and not (fm and anchored) and self.off_field():
                            # walked off the field (a diagonal swing past a corner, 2026-12-09): undo that leg and one
                            # tile more, inward. Uses only the field's edge, not the sprinkler (a second Supreme
                            # Saturator in the field looks the same as yours).
                            back = [{"w": "s", "s": "w", "a": "d", "d": "a"}.get(k, k) for k in keys]
                            self.walk(done[-1][1] + 1, back)
                            self.ctl.log(f"Left the field; walked back in ({'+'.join(back)})", "warn")
                            left = 0  # the leg was walked back: the rest of it is dropped
                            # pos stays where it was before that leg (the leg was walked back): chasing goes on
                        elif pos is not None:
                            n = len([k for k in keys if k in DIRS]) ** -0.5 if keys else 0
                            pos[0] += sum(DIRS[k][0] for k in keys if k in DIRS) * done[-1][1] * n
                            pos[1] += sum(DIRS[k][1] for k in keys if k in DIRS) * done[-1][1] * n
                        if chase and pos is not None and time.time() - seen[0] < 0.4 and time.time() > quiet:
                            self._chasing = True
                            try:
                                chased += self.chase_duped(pos[0], pos[1], box)
                            finally:
                                self._chasing, seen[0] = False, 0.0
                                self._rooms = {} if self._rooms is not None else None  # its steps aren't counted
                            if not self.chase_found:  # only ones it won't chase (off the field, too far): don't
                                quiet = time.time() + 2  # stop for them again at every leg
                            if self._bag_full:
                                break
                        if bchase and pos is not None and time.time() - seen_b[0] < 0.4 and time.time() > bquiet:
                            self._chasing = True
                            try:
                                self.chase_from = spot
                                if self._fence:
                                    right, down = chain.seen_at(spot, self.at, self.yaw)
                                    pos = [-right, -down]
                                got = self.chase_bloom(pos[0], pos[1], bbox)
                            finally:
                                self._chasing, seen_b[0] = False, 0.0
                            popped += got
                            # not straight back to one that wouldn't pop or lies outside the field box
                            bquiet = time.time() + (3 if got or getattr(self, 'bloom_picked', 0) else 15)
                            if self._bag_full:
                                break
                        if self._bag_full or left < 0.3:
                            break
                    if self._bag_full or strayed:
                        break  # the loop top returns "Backpack N%"
                    now = time.time()
                    if now - last_check < 5:
                        continue  # keep moving: the checks below cost screenshots, so run them every 5 s at most
                    last_check = now
                    self.close_menus(keep=keep)
                    self.hotbar("Gathering", field)
                    if locked and not self.shift_locked():  # without it the mouse can lie on a buff icon, which takes the click
                        self.ctl.log("Shift-lock had gone off while gathering; turning it on again", "info")
                        locked = self.shift_lock(True)
                    # Lost check: in a field the pollen fill rises or the pollen number keeps changing.
                    # Neither for `stall` seconds = not gathering, so not in the field.
                    px = self.pollen_px()
                    if px is not None and px > best:
                        best, last_gain = px, self.clock()
                    text = self.pollen_text()
                    # Pollen also changes at the hive (bees unloading), so that never counts as gathering.
                    if last_text is not None and (text != last_text).sum() >= 15 and not self.at_hive():
                        last_gain = self.clock()
                    last_text = text
                    if stall and self.clock() - last_gain > stall:
                        if not self.pollen_moving():
                            raise Lost(f"No pollen gained in {stall:g}s, probably not in {field}")
                        last_gain = self.clock()
                if self._fence and not self._bag_full:
                    if self._back_to(spot):
                        blind = 0
                        continue
                    blind += 1
                    if blind >= 3:  # not seen for three laps: turn round for a better view, or start over from the hive
                        yaw, blind = self.yaw, 0
                        seen = chain.look(self, field)
                        chain.turn(self, yaw)
                        if not seen:
                            raise Lost(f"Can't see where in {field} this is")
                        continue
                fixed = drift and not self._bag_full and self.drift_compensate()
                if fixed:
                    (sx, sy), _, secs = fixed
                    self.ctl.log(f"Drift correction: sprinkler was {sx - self.w // 2:+d}, {sy - self.h // 2:+d} px "
                                 f"from the middle; walked back for {secs:g}s", "info")
                elif c("toMiddle") and drift and not self._bag_full and self.locate_sprinkler() is None:
                    # out of sight (behind balloons, or too far off): line up on the wall again, like at the start
                    (wall, n), *rest = c("toMiddle")
                    self.walk(n + 16, wall)
                    for keys, tiles in rest:
                        self.walk(tiles, keys)
                    self.drift_compensate()
                    self.ctl.log("Sprinkler not in sight; lined up on the field's wall again", "info")
        finally:
            if nev:
                nev.set()
            if qev:  # first: a stop ends this block at its first sleep, and the watch then ran on into later gathers
                qev.set()
            reads.set()
            self._reading = None
            self._bag_watch = None  # stop sampling: walks outside gathering never stop for the bag
            self._leg_stop = self._rooms = self._fence = None
            looking.clear()
            self._field = None  # no model looks after gathering: off_field() goes back to the colour check
            looking.clear()
            capturing.clear()
            self._capture = None
            if bchase:
                self.ctl.log(f"Popped {popped} bloom{'s' * (popped != 1)} for petals this trip", "info")
            if chase:
                self.ctl.log(f"Zephyr: Duped walked onto {chased} duped token{'s' * (chased != 1)} this trip", "info")
            win.mouse_button(False)
            self.shift_lock(False)
            if keep:  # the quest's menu closes (walking home needs the view)
                self.close_menus()
            if turns:
                self.tap("," if turns > 0 else ".", abs(turns))
            if back_to_corner:  # arrival camera again: the same legs into the same corner (half again, to be sure)
                for keys, tiles in to_spot:
                    self.walk(tiles * 1.5, keys)
            # Like Natro (nm_walkFrom), head home from where the pattern loop starts (the corner).
