"""Memory Match: walk up, pay the honey, turn tiles over and pair them. Where to stand and where the tiles are is Natro
Macro's (GPL-3.0, see NOTICE.md). It needs no pictures of the items: a tile is only ever compared with the other tiles."""
import random

import numpy as np

from . import win

STEP, TILE = 80, 50  # px between tiles, and the middle of a tile that's compared
SAME = 12  # mean colour difference (0-255) below which a tile is still face down
TWIN = 4  # and below which two tiles show the same item (measured: 0.0 for twins, 54 for others)
BACK = (177, 128, 62)  # a tile lying face down is this plain brown


def spots(w, h, cols):
    """The middle of every tile on a w x h game window: 4 rows of 4 (Normal, Mega) or 5 (Extreme, Winter)."""
    return [(int(w // 2 + (c - (cols - 1) / 2) * STEP), int(h // 2 + (r - 1.5) * STEP)) for r in range(4) for c in range(cols)]


def _looks(g, at):
    """Every tile as it looks now."""
    m = TILE // 2
    x0, y0 = min(x for x, _ in at) - m, min(y for _, y in at) - m
    img = g.shot(x0, y0, max(x for x, _ in at) + m - x0, max(y for _, y in at) + m - y0)[..., :3].astype(int)
    return [img[y - m - y0:y + m - y0, x - m - x0:x + m - x0] for x, y in at]


def _diff(a, b):
    return float(np.abs(a - b).mean())


def is_open(g):
    """The columns of a board that's open right now (left unfinished), or None. It covers the screen and blocks every
    reset until it's played to the end (2026-12-23)."""
    for cols in (4, 5):
        if sum(_diff(t, np.array(BACK)) < 3 for t in _looks(g, spots(g.w, g.h, cols))) >= 2:
            return cols
    return None


def play(g, ctl, cols, before=None):
    """Play the open board to the end; `before` is _looks() from before it opened (None: it's one left unfinished).
    Returns the pairs found, None if no board came."""
    at = spots(g.w, g.h, cols)
    end = g.clock() + 8
    back = np.array(BACK)
    while before is not None:  # open: the tiles all look alike (face down), and not like what was there before
        now = _looks(g, at)
        back = np.median(now, axis=0)
        if sum(_diff(t, back) < SAME for t in now) >= len(at) - 1 and np.mean([_diff(t, b) for t, b in zip(now, before)]) > SAME:
            break
        if g.clock() > end:
            return None
        ctl.sleep(0.2)

    def down(tiles):
        """Those of these that lie face down."""
        now = _looks(g, at)
        return [i for i in tiles if _diff(now[i], back) < SAME]

    def turn(i):
        """Click tile i; what it shows once it stands still, or None. Clicks are ignored while the board counts up its
        chances (the first game, 2026-12-23), so a tile that stays face down is clicked again."""
        x, y = at[i]
        for _ in range(6):
            win.mouse_move(g.x + x, g.y + y)
            ctl.sleep(0.25)
            win.click()
            ctl.sleep(0.1)
            win.mouse_move(g.x + g.w // 2, g.y + g.h // 2 - 190)  # off the tiles: the one under the mouse looks different
            last, t0 = None, g.clock()
            while g.clock() - t0 < 3:
                ctl.sleep(0.15)
                t = _looks(g, at)[i]
                if _diff(t, back) > SAME:
                    if last is not None and _diff(t, last) < 0.5:  # (3 let a tile through in the middle of its flip)
                        return t
                elif g.clock() - t0 > 1.2:
                    break  # still face down
                last = t
        return None

    every, seen, pairs, idle = list(range(len(at))), {}, 0, 0
    for _ in range(3 * len(at)):  # (the game ends it, after 10 misses at most)
        left = down(every)
        if len(left) < 2:  # all found, or the end: every tile shown, then the board closes
            idle += 1
            if idle > 2:
                break
            ctl.sleep(1)
            continue
        idle = 0
        twin = lambda i: next((j for j in left if j != i and j in seen and _diff(seen[i], seen[j]) < TWIN), None)
        new = [i for i in left if i not in seen]
        random.shuffle(new)
        a = next((i for i in left if i in seen and twin(i) is not None), None)
        if a is None:
            a = (new or left)[0]
        pic = turn(a)
        if pic is None:
            continue
        seen[a] = pic
        b = twin(a)
        if b is None:  # one not seen yet
            b = next((i for i in new if i != a), None)
        if b is None:
            b = next(i for i in left if i != a)
        pic = turn(b)
        if pic is None:
            continue
        seen[b] = pic
        if _diff(seen[a], seen[b]) < TWIN:
            pairs += 1
            ctl.sleep(1.2)  # after the last chance the game shows every tile: not one to pair
        else:
            end = g.clock() + 4
            while g.clock() < end and len(down([a, b])) < 2:  # a miss turns back over
                ctl.sleep(0.15)
            ctl.sleep(0.3)
            pairs += not down([a, b]) and bool(down(every))  # still up with the game going on: a pair after all
    return pairs
