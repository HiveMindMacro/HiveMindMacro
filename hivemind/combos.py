"""Hive Combos (Beesmas 2026 update): which of the 204 your hive has now, and which it could have.

A combo is 3-6 certain bees in touching slots, in a fixed layout that can stand anywhere in the hive but isn't turned or
mirrored. Some need gifted bees, some one mutation on every bee. Works from hive.json (the hive picture); reads files only."""
import json
import random
import time
from functools import lru_cache
from pathlib import Path

from .beerules import rarity

DATA = Path(__file__).resolve().parent / "data" / "hive_combos.json"


@lru_cache(None)
def combos():
    return json.loads(DATA.read_text(encoding="utf-8"))["combos"]


# The game's own outline colours, over and over in the order of its list: white, red, blue, green, yellow, orange, purple, pink,
# teal (202 of its 204 cards checked, research/ext/combo_colours.py). The same nine are CBT in gui/index.html.
TINTS = ((245, 248, 252), (255, 104, 88), (92, 164, 236), (128, 246, 122), (255, 246, 84), (255, 164, 103), (190, 174, 255),
         (255, 150, 214), (96, 242, 230))


def tint(id):
    return TINTS[(id - 1) % 9]


@lru_cache(None)
def top_sets():
    """{hive colour: the best combos for it in general, whatever bees you have} (Hive Combos tab, Best set; owner, 2026-12-26):
    those of Hive Mind's comp with the highest estimate, for a macro and without a combo that could cost honey."""
    ids, out = {c["name"]: c["id"] for c in combos()}, {}
    for i, c in enumerate(comps()["ours"]):
        if c["macro"] and c["colour"] in COLOURS and not any(ids[n] in untested() for n in c["combos"]) \
                and (c["colour"] not in out or c["gain"][1] > out[c["colour"]]["gain"][1]):
            out[c["colour"]] = {**{k: c[k] for k in ("name", "for", "against", "gain", "size", "cells", "slots")},
                                "comp": i, "colour": c["colour"], "ids": [ids[n] for n in c["combos"]]}
    return out


def clash():
    """Combos that live off the same buff: [{ids}], only one of each counts."""
    return [set(s) for s in json.loads(DATA.read_text(encoding="utf-8"))["clash"]]


@lru_cache(None)
def untested():
    """Ids of the combos whose bonus grows with a buff's stacks while it halves the buff: worth a lot or less than nothing."""
    return json.loads(DATA.read_text(encoding="utf-8"))["untested"]


@lru_cache(None)
def comps():
    """Hive Comps tab: {"ours", "common", "values": {colour: {bee: what its first, second, ... copy is worth}}}. Every number
    is an estimate in % honey for a macro (made by research/ext/comp_build.py, sums in research/notes/combos_1225)."""
    return json.loads(DATA.with_name("hive_comps.json").read_text(encoding="utf-8"))


# Half slots from the hive's top edge: columns 2 and 4 stand half a slot higher. slot 1 = bottom of the left column.
_AT = {(c, 2 * (9 - r) + (c + 1) % 2): c * 10 + r + 1 for c in range(5) for r in range(10)}


@lru_cache(None)
def places(i):
    """Every way combo number i (its place in the list) fits in the hive: [(slot of its first bee, second bee, ...)]."""
    bees = combos()[i]["bees"]
    return [spot for dx in range(5) for dy in range(20)
            if len(spot := tuple(_AT[p] for _, _, x, y in bees if (p := (x + dx, y + dy)) in _AT)) == len(bees)]


def fits(cell, bee, gifted, mutation):
    """Whether the bee in this hive.json cell is what the combo wants there (a gifted one also does for a normal one)."""
    return bool(cell and cell.get("name") == f"{bee} Bee" and (cell.get("gifted") or not gifted)
                and (not mutation or mutation in (cell.get("mutation") or "")))


def shown(cells):
    """{number in the list: its slots} of the combos View Hive named on your bees ("combo" in hive.json), if they still stand there."""
    named, out = {}, {}
    for s, c in cells.items():
        if c and c.get("combo"):
            named.setdefault(c["combo"], set()).add(s)
    for i, c in enumerate(combos()):
        spots = [p for p in places(i) if all((cells.get(s) or {}).get("name") == f"{b[0]} Bee" for s, b in zip(p, c["bees"]))] if c["name"] in named else []
        p = max(spots, key=lambda p: len(named[c["name"]] & set(p)), default=())
        if len(named.get(c["name"], set()) & set(p)) > 1:
            out[i] = p
    return out


def trust(cells):
    """The cells with what a combo the game itself names asks of its bees filled in (gifted, mutation): one that wasn't read
    would have you make the combo again."""
    cells, L = {s: dict(c) if c else c for s, c in cells.items()}, combos()
    for i, p in shown(cells).items():
        for s, b in zip(p, L[i]["bees"]):
            if not fits(cells[s], b[0], b[1], L[i]["mutation"]):
                cells[s].update(gifted=cells[s].get("gifted") or b[1], mutation=L[i]["mutation"] or cells[s].get("mutation"))
    return cells


def look(cells):
    """[{**combo, "state": "active" | "have" | "short", "slots", "moves", "missing", "breaks"}] for the whole list. cells:
    hive.json with whole-number slots. slots = where it is, or where it takes the fewest moves. moves = {slot: the slot its
    bee comes from}, {} when it's active. missing = the bees you don't have for it. breaks = active combos it would use a
    bee or slot of."""
    out, taken, said = [], {}, shown(cells)
    busy = {s for p in said.values() for s in p}  # one bee counts for one combo: the one the game names
    for i, c in enumerate(combos()):
        here = said.get(i) or next((p for p in places(i) if not busy & set(p) and all(fits(cells.get(s), b[0], b[1], c["mutation"]) for s, b in zip(p, c["bees"]))), None)
        out.append({**c, "state": "active" if here else "", "slots": here, "moves": {}, "missing": [], "breaks": []})
        for s in here or ():
            taken.setdefault(s, []).append(c["name"])
        busy |= set(here or ()) if not said else set()  # no names read (side view): the first in the list has the bee
    for i, c in enumerate(out):
        if c["state"]:
            continue
        want, best = c["bees"], None
        able = [[s for s, cell in cells.items() if fits(cell, b[0], b[1], c["mutation"])] for b in want]
        free = sorted(range(len(want)), key=lambda k: len(able[k]))  # the bee with the least choice picks first
        # only slots with a bee in them: a Slot-Swapper swaps two bees
        for p in [p for p in places(i) if all((cells.get(s) or {}).get("name") for s in p)] or places(i):
            from_, used = {}, set()
            for k in free:  # those that stand right already
                if p[k] in able[k]:
                    from_[k] = p[k]
                    used.add(p[k])
            for k in free:
                if k not in from_:
                    s = next((s for s in sorted(able[k], key=lambda s: len(taken.get(s, ()))) if s not in used), None)
                    if s:
                        from_[k] = s
                        used.add(s)
            hurt = sorted({n for s in used | set(p) for n in taken.get(s, ())})
            score = (len(want) - len(from_), sum(from_.get(k) != p[k] for k in range(len(want))), len(hurt))
            if best is None or score < best[0]:
                best = score, p, from_, hurt
        _, p, from_, hurt = best
        c.update(slots=p, breaks=hurt, state="short" if len(from_) < len(want) else "have",
                 moves={p[k]: s for k, s in from_.items() if s != p[k]}, missing=[_missing(cells, want[k], c["mutation"], sum(b[0] == want[k][0] for b in want)) for k in free if k not in from_])
    return out


def _missing(cells, bee, mutation, need=1):
    """What's needed for a bee you don't have: {"bee", "gifted", "mutation", "why"}. need = how many of that kind the combo takes."""
    same = [c for c in cells.values() if c and c.get("name") == f"{bee[0]} Bee"]
    why = ("none in your hive" if not same else "yours isn't gifted" if bee[1] and not any(c.get("gifted") for c in same)
           else f"yours has no {mutation} mutation" if mutation and not any(mutation in (c.get("mutation") or "") for c in same)
           else "you need one more" if len(same) < need
           else "one more of yours must " + " and ".join(["be gifted"] * bee[1] + [f"have {mutation}"] * bool(mutation)))
    return {"bee": bee[0], "gifted": bee[1], "mutation": mutation, "why": why}


COLOURS = ("Blue", "Red", "White", "Mixed")
MYTHIC = {"Buoyant", "Fuzzy", "Precise", "Spicy", "Tadpole", "Vector"}


def column(cells, colour):
    """Which of COLOURS' numbers to use: a hive with few mythics works like an early one, whatever its colour."""
    mythics = sum(c["name"][:-4] in MYTHIC for c in cells.values() if c and c.get("name"))
    return colour if colour in COLOURS and mythics >= 10 else "Mixed"


def _clashes(i, chosen):
    L = combos()
    return any(L[i]["id"] in s and any(L[j]["id"] in s for j in chosen) for s in clash())


def _assign(want, able):
    """{want: slot}, every wanted bee its own slot out of able[want], or None if there aren't enough (matching)."""
    got = {}

    def go(k, seen):
        for s in able[k]:
            if s not in seen:
                seen.add(s)
                if s not in got or go(got[s], seen):
                    got[s] = k
                    return True
        return False
    return {k: s for s, k in got.items()} if all(go(k, set()) for k in want) else None


def swaps(cells, want):
    """The swaps (slot, slot) that give every wanted slot its bee. want: {slot: (bee, gifted, mutation)}. A Slot-Swapper swaps
    two bees; two copies of a bee do the same job, so one that already stands right stays."""
    out, order = [], sorted(want, key=lambda s: not fits(cells.get(s), *want[s]))  # those that stand right pick first
    right = {s for s in want if fits(cells.get(s), *want[s])}  # taken from there only if no other copy is left
    able = {s: sorted((k for k, c in cells.items() if fits(c, *want[s])), key=lambda k: (k != s, k in right)) for s in order}
    pick = _assign(order, able)
    if pick is None:
        return None
    where = {k: k for k in cells}  # which bee (by its first slot) stands in a slot now
    for s in want:  # combo by combo: the page lists them that way, and they only work in this order
        frm = next(k for k, v in where.items() if v == pick[s])
        if frm != s:
            out.append((frm, s))
            where[frm], where[s] = where[s], where[frm]
    return out


def best(cells, colour="Mixed", seconds=4.0, seed=1):
    """The set of combos that together are worth the most for the bees in this hive, each bee used once, and a place for each
    with few swaps: {"ids", "worth", "slots": {id: slots}, "swaps", "sure": no better set exists}, or None if none fits."""
    k, L = COLOURS.index(colour if colour in COLOURS else "Mixed"), combos()
    cells = {s: c for s, c in cells.items() if c and c.get("name")}
    wants = {i: [(b[0], b[1], c["mutation"]) for b in c["bees"]] for i, c in enumerate(L) if c["worth"][k] >= 1}  # less isn't worth its swaps
    able = {w: [s for s, c in cells.items() if fits(c, *w)] for ws in wants.values() for w in ws}
    pool = [i for i, ws in wants.items() if _assign(range(len(ws)), [able[w] for w in ws])]
    pool.sort(key=lambda i: -L[i]["worth"][k] / len(wants[i]))  # worth per bee, so the bound below is tight
    worth, end, rng = {i: L[i]["worth"][k] for i in pool}, time.monotonic() + seconds, random.Random(seed)
    sets, top = [], [0.0]  # every set worth trying, best first

    def grow(at, chosen, bees, total):
        if total > top[0] * 0.8:
            sets.append((total, chosen))
            top[0] = max(top[0], total)
        left, bound = len(cells) - len(bees), total
        for i in pool[at:]:  # the rest at best: as much as fits in the bees that are left
            bound += worth[i] * min(1, left / len(wants[i]))
            left -= len(wants[i])
            if left <= 0:
                break
        if bound <= top[0] * 0.8 or time.monotonic() > end - seconds / 2:
            return
        for j in range(at, len(pool)):
            if _clashes(pool[j], chosen):
                continue
            more = bees + wants[pool[j]]
            if _assign(range(len(more)), [able[w] for w in more]):
                grow(j + 1, chosen + (pool[j],), more, total + worth[pool[j]])

    grow(0, (), [], 0.0)
    done = time.monotonic() < end - seconds / 2
    sets = sorted({(-round(t, 2), c) for t, c in sets})
    for n, (total, chosen) in enumerate(sets[:200]):
        chosen = sorted(chosen, key=lambda i: -worth[i])  # the first swaps bring the most
        found = _pack(chosen, cells, wants, rng, end if n == 0 else min(end, time.monotonic() + 0.3))
        if found:
            swap, spots = found
            return {"ids": [L[i]["id"] for i in chosen], "worth": round(-total, 1), "slots": {L[i]["id"]: spots[i] for i in chosen}, "swaps": swap,
                    "sure": done and n == 0}
    return None


def _pack(chosen, cells, wants, rng, end):
    """A place for each chosen combo, none over another, with the fewest swaps found: (swaps, {combo: slots}) or None."""
    fit = {i: [(sum(not fits(cells.get(s), *w) for s, w in zip(p, wants[i])), p) for p in places(i) if all(s in cells for s in p)] for i in chosen}
    good, tries = None, 0
    while tries < 3000 and time.monotonic() < end or tries < 30:
        tries += 1
        used, spots = set(), {}
        for i in sorted(chosen, key=lambda i: (rng.random() * 3 - len(wants[i]))):  # the big ones mostly first
            free = [(c + rng.random() * 1.5 + sum(_loose(p, used, cells)) * 0.15, p) for c, p in fit[i] if not used.intersection(p)]
            if not free:
                break
            spots[i] = min(free)[1]
            used.update(spots[i])
        else:
            want = {s: w for i in chosen for s, w in zip(spots[i], wants[i])}
            swap = swaps(cells, want)
            if good is None or len(swap) < len(good[0]):
                good = swap, spots
    return good


def _loose(p, used, cells):
    """1 for each free slot above or below a place: few of them leaves bigger holes for the rest."""
    return (1 for s in p for n in (s - 1, s + 1) if n in cells and (n - 1) // 10 == (s - 1) // 10 and n not in used and n not in p)


def advice(cells, colour, ids=(), steps=5, seconds=4.0):
    """Which bees to bring in, gift or mutate for combos your bees can't make yet, best first, on top of the combos in `ids`
    (best()'s set): [{"id", "gives": % honey of the combo, "bees": how much more the new bees are worth by themselves than the
    ones that leave, "get": [{"bee", "gifted", "mutation", "how": "new" | "gift" | "mutate", "slot": where it goes in or
    stands}], "out": [{"bee", "slot", "gifted"}], "ends": [names of active combos that lose a bee by it]}]. Only where the
    combo pays for the swap. Each step counts on the ones before it."""
    L, col = combos(), column(cells, colour)
    k, val = COLOURS.index(col), comps()["values"][col]
    cells = {s: dict(c) for s, c in cells.items() if c and c.get("name")}
    alive = [c for c in look(cells) if c["state"] == "active" and c["id"] not in ids]
    wants = {i: [(b[0], b[1], c["mutation"]) for b in c["bees"]] for i, c in enumerate(L)}
    chosen, out, end, rng = [i for i, c in enumerate(L) if c["id"] in ids], [], time.monotonic() + seconds, random.Random(1)

    def bee_worth(count, bee):  # of the last copy; ponytail: as if the bees didn't change each other's worth
        v = val.get(bee) or [0]
        return v[min(count, len(v)) - 1]

    def change(i):
        """(what the bees are worth more, get, out, the cells after it) for combo i, or None."""
        now, get, gone, net = {s: dict(c) for s, c in cells.items()}, [], [], 0.0
        need = [w for j in chosen for w in wants[j]]
        best_first = sorted(now, key=lambda s: not now[s].get("gifted"))  # gifted ones are kept before normal ones
        keep = _assign(range(len(need)), [[s for s in best_first if fits(now[s], *w)] for w in need])
        if keep is None:
            return None
        busy = set(keep.values())
        for w in sorted(wants[i], key=lambda w: sum(fits(c, *w) for c in now.values())):
            bee, gifted, mutation = w
            s = next((s for s, c in now.items() if s not in busy and fits(c, *w)), None)
            if s is None:
                s = next((s for s, c in sorted(now.items(), key=lambda x: not x[1].get("gifted")) if s not in busy and c["name"] == f"{bee} Bee"), None)
                how = "" if s is None else "gift" if gifted and not now[s].get("gifted") else "mutate"
                if s is None and col == "Mixed" and bee in MYTHIC:
                    return None  # no hive that early buys a mythic for a combo
                if s is None and rarity(f"{bee} Bee") == "Event" and any(c["name"] == f"{bee} Bee" for c in now.values()):
                    return None  # the one you can have is in another combo
                if s is None:  # the bee whose place costs the least makes room
                    how, count = "new", {}
                    for c in now.values():
                        count[c["name"][:-4]] = count.get(c["name"][:-4], 0) + 1
                    names = {b for b, *_ in wants[i]}
                    free = [(bee_worth(count[c["name"][:-4]], c["name"][:-4]), bool(c.get("gifted")), s) for s, c in now.items() if s not in busy and c["name"][:-4] not in names]
                    if not free:
                        return None
                    lost, _, s = min(free)  # the normal copy before the gifted one
                    net += bee_worth(count.get(bee, 0) + 1, bee) - lost
                    gone.append({"bee": now[s]["name"][:-4], "slot": s, "gifted": bool(now[s].get("gifted"))})
                net -= 0.15 if mutation else 0  # it gives up its Movespeed or Ability Rate
                now[s] = {"name": f"{bee} Bee", "gifted": gifted or how != "new" and now[s].get("gifted"), "mutation": mutation or how != "new" and now[s].get("mutation") or ""}
                get.append({"bee": bee, "gifted": gifted, "mutation": mutation, "how": how, "slot": s})
            busy.add(s)
        return net, get, gone, now

    while len(out) < steps and time.monotonic() < end:
        tries = [(r, i) for i, c in enumerate(L) if c["worth"][k] >= 1.5 and i not in chosen and c["id"] not in untested() and not _clashes(i, chosen)
                 and (r := change(i)) and r[1] and c["worth"][k] + min(r[0], 0) >= 1]
        for (net, get, gone, now), i in sorted(tries, key=lambda t: -L[t[1]]["worth"][k] - min(t[0][0], 0)):
            if time.monotonic() > end:
                break
            if _pack(chosen + [i], now, wants, rng, time.monotonic() + 0.4):  # all of them still fit in the hive
                cells = now
                chosen.append(i)
                ends = [c for c in alive if c["id"] != L[i]["id"] and not all(fits(now.get(s), b[0], b[1], c["mutation"]) for s, b in zip(c["slots"], c["bees"]))]
                alive = [c for c in alive if c not in ends]
                out.append({"id": L[i]["id"], "gives": L[i]["worth"][k], "bees": round(net, 1), "get": get, "out": gone, "ends": [c["name"] for c in ends]})
                break
        else:
            break
    return out
