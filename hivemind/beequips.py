"""Beequips tab: which beequip each bee in your hive should wear, the buffs to look for, the waxes they need and the odds.

data/beequip_stats.json   the game's own tables (tools/build_beequips.py): base stats, wax upgrades, who may wear it
data/beequip_guide.json   what the Blue / Red / White hive guides use, on which bee and why
Odds: worked out from those tables the way the game rolls them (wiki: Beequip/Generation, Module:RQValue)."""
import json
import math
import random
import re
from functools import lru_cache
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parent / "data"


@lru_cache(None)
def stats():
    return json.loads((DATA / "beequip_stats.json").read_text(encoding="utf-8"))


@lru_cache(None)
def guide():
    return json.loads((DATA / "beequip_guide.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- names, as the game shows them
BEE = {"AbilityPollen": "Ability Pollen", "AbilityRate": "Ability Rate", "AttackAdd": "Attack", "AttackMul": "Attack",
       "BlueBombPollen": "Blue Bomb Pollen", "BombPollen": "Bomb Pollen", "BubbleChance": "Gathering Bubble Chance",
       "BubblePollen": "Bubble Pollen", "BuzzBombPollen": "Buzz Bomb Pollen", "ConvertAdd": "Convert Amount",
       "ConvertAtHiveMul": "Convert Rate at Hive", "ConvertMul": "Convert Amount", "CriticalChance": "Critical Chance",
       "CriticalPower": "Critical Power", "EnergyAdd": "Energy", "EnergyMul": "Energy", "FlameChance": "Gathering Flame Chance",
       "FlamePollen": "Flame Pollen", "GatherAdd": "Gather Amount", "GatherBlueMul": "Blue Gather Amount",
       "GatherMul": "Gather Amount", "GatherPollinationChance": "Gather Pollination Chance",
       "GatherRedMul": "Red Gather Amount", "GatherWhiteMul": "White Gather Amount",
       "InstantConversion": "Instant Conversion", "MarkDur": "Mark Duration", "MovespeedAdd": "Movespeed",
       "MovespeedMul": "Movespeed", "RedBombPollen": "Red Bomb Pollen", "SuperCritChance": "Super-Crit Chance",
       "SuperCritPower": "Super-Crit Power"}
HIVE = {"AbilityTokenLifespan": "Ability Token Lifespan", "BaseProductionRate": "Convert Rate", "BeeAbilityRate": "Bee Ability Rate",
        "BeeAttackMultiplier": "Bee Attack", "BeeMovespeedMultiplier": "Bee Movespeed", "BombPollen": "Bomb Pollen",
        "ContainerSpace": "Capacity", "ContainerSpaceMultiplier": "Capacity", "ConversionAtHive": "Convert Rate at Hive",
        "CriticalPower": "Critical Power", "HoneyAtHive": "Honey at Hive",
        "HoneyFromInstantConversion": "Honey From Instant Conversion", "HoneyFromTokens": "Honey From Tokens",
        "HoneyPerGoo": "Honey Per Goo", "Luck": "Loot Luck", "MarkDurationMultiplier": "Mark Duration",
        "MaxBeeEnergy": "Max Bee Energy", "MonsterCooldownReduction": "Monster Respawn Time",
        "PlayerMovespeed": "Player Movespeed", "PollenBonus": "Pollen", "PollenConversion": "Conversion",
        "PollenPreserved": "Unique Instant Conversion", "SuperCritChance": "Super-Crit Chance",
        "SuperCritPower": "Super-Crit Power", "TicketChance": "Ticket Chance", "TreatBondMultiplier": "Bond From Treats"}
FLAT = {"AttackAdd", "ConvertAdd", "EnergyAdd", "GatherAdd", "MovespeedAdd", "ContainerSpace"}
# Bee stats kept as a multiplier: 1.25 shows as +25%, 0.45 as -55%
TIMES = {"AbilityPollen", "AbilityRate", "AttackMul", "BlueBombPollen", "BombPollen", "BubblePollen", "BuzzBombPollen",
         "ConvertAtHiveMul", "ConvertMul", "EnergyMul", "FlamePollen", "GatherBlueMul", "GatherMul", "GatherRedMul",
         "GatherWhiteMul", "MarkDur", "MovespeedMul", "RedBombPollen"}
POOLS = {"Bomb": "a random Bomb", "Bomb+": "a random Bomb+", "Boost": "a random Boost"}


def _name(e):
    """(key, label, kind) of a table entry; kind: "+" flat, "%" percent, "x" multiplier, "ability"."""
    if "BeeAbility" in e or "BeeAbilityPoolId" in e:
        a = e.get("BeeAbility") or POOLS.get(e["BeeAbilityPoolId"], e["BeeAbilityPoolId"])
        return "Ability: " + a, a, "ability"
    bee = e.get("Stat") or e.get("BeeStat")
    if bee:
        kind = "+" if bee in FLAT else "%"
        return f"{kind}{BEE[bee]}", BEE[bee], kind
    t, p = e.get("Type") or e.get("HiveBonusStat"), e.get("Params") or {}
    kind = "x" if e.get("Op") == "Mul" and t != "PollenPreserved" else "+" if t in FLAT or t == "PlayerMovespeed" else "%"
    label = HIVE[t]
    if "Color" in p:
        label = f"{p['Color']} " + ("Field Capacity" if t == "ContainerSpaceMultiplier" else
                                    "Bee " + label.replace("Bee ", "") if t in ("BaseProductionRate", "BeeAttackMultiplier") else label)
    elif "Zone" in p:
        label = f"{p['Zone']} {label}"
    elif "Tag" in p:
        label = f"Instant {p['Tag']} Conversion" if t == "PollenConversion" else f"{p['Tag']} {label}"
    return f"HB {kind}{label}", label, kind


def _show(e, v, upgrade):
    """A table value in the numbers the game shows: 1.25 -> 25 (%), x1.03 -> 3 (hundredths), 20 -> 20."""
    bee, t = e.get("Stat") or e.get("BeeStat"), e.get("Type") or e.get("HiveBonusStat")
    if (bee or t) in FLAT or t == "PlayerMovespeed" and e.get("Op") == "Add":
        return v
    if t == "PollenPreserved":
        return 100 * (1 - v)
    if bee in TIMES and not upgrade or e.get("Op") == "Mul" and v > 0.4:
        return 100 * (v - 1)
    return 100 * v


# ---------------------------------------------------------------- the game's dice
_seen = {}


def _dist(spec, q, old=False):
    k = (json.dumps(spec), q, old)
    if k not in _seen:
        _seen[k] = _roll(spec, q, old)
    return dict(_seen[k])


def _roll(spec, q, old):
    """{value: chance} of one roll of a table value for potential q (0..1), without its own Chance (see _chance)."""
    if isinstance(spec, (int, float)):
        return {spec: 1.0}
    if isinstance(spec, list):
        spec = {"Value": spec}
    v = spec["Value"]
    if isinstance(v, dict):
        return _dist(v, q, old)
    if isinstance(v, (int, float)):
        return {v: 1.0}
    lo, hi = v
    if lo == hi:
        return {lo: 1.0}
    res = spec.get("Resolution")
    if spec.get("ScalingPower") and not old:
        q = q ** spec["ScalingPower"]
    if spec.get("Linear") or spec.get("ScalingPower") and not spec.get("Bias") and not old:
        lin = spec.get("Linear") or 1
        out = {lo + (hi - lo) * min(1, q / (1 if lin is True else lin)): 1.0}
    else:
        left, right = spec.get("Bias") or (1, 1)
        if old:
            pull = right * q / max(1, left * (1 - q))
        else:
            pull = 1 if q >= 1 else q ** (1 + (left / right - 1) * 0.5)
        bias, n, out = lo + (hi - lo) * pull, 40, {}
        for i in range(n):
            r = lo + (hi - lo) * (i + 0.5) / n
            for j in range(n):
                k = (j + 0.5) / n
                x = round((r * (1 - k) + bias * k) / ((hi - lo) / 40)) * (hi - lo) / 40 if not res else r * (1 - k) + bias * k
                out[x] = out.get(x, 0) + 1 / n / n
    if res:
        back = {}
        for x, p in out.items():
            x = round(int(x / res + 0.5) * res, 6) if x >= 0 else round(-int(-x / res + 0.5) * res, 6)
            back[x] = back.get(x, 0) + p
        out = back
    return out


def _chance(spec, q, old):
    c = spec.get("Chance", 1) if isinstance(spec, dict) else 1
    return sum(min(1, max(0, v)) * p for v, p in _dist(c, q, old).items())


@lru_cache(None)
def _weights(name, q):
    """The wax upgrades' weights, as a few equally likely sets (some beequips roll the weights themselves)."""
    b, rng, old = stats()[name], random.Random(1), bool(stats()[name].get("OldRNG"))
    dists = [_dist(u.get("Chance", 1), q, old) for u in b["Upgrades"]]
    n = 1 if all(len(d) == 1 for d in dists) else 40
    return [[rng.choices(list(d), list(d.values()))[0] for d in dists] for _ in range(n)]


def _binom(n, p):
    out = [1.0]
    for _ in range(n):
        out = [(out[k] if k < len(out) else 0) * (1 - p) + (out[k - 1] * p if k else 0) for k in range(len(out) + 1)]
    return out


def _grid(d):
    """{value: chance} -> (lowest value, chances in steps of 0.1): adding two rolls is then one np.convolve."""
    lo = min(d)
    out = np.zeros(round((max(d) - lo) * 10) + 1)
    for v, p in d.items():
        out[round((v - lo) * 10)] += p
    return lo, out


@lru_cache(None)
def options(name):
    """Every buff the beequip can have: {key: {label, kind, hive, lo, hi, max, only: None/"wax"/"caustic", ...}}.
    lo..hi: what it starts with; max: with every wax upgrade landing on it at its best."""
    out = {}
    b = stats()[name]
    for a in b.get("Abilities") or []:
        label = a.get("Name") or POOLS.get(a.get("PoolId"), "an ability")
        out["Ability: " + label] = {"label": label, "kind": "ability", "hive": False, "always": True, "only": None}
    for e in (b.get("Modifiers") or []) + (b.get("HiveBonuses") or []):
        key, label, kind = _name(e)
        v = [_show(e, x, False) for x in _dist(e["Value"], 0.5, bool(b.get("OldRNG")))] + [
            _show(e, x, False) for x in _ends(e["Value"])]
        out[key] = {"label": label, "kind": kind, "hive": key.startswith("HB"), "lo": round(min(v), 1), "hi": round(max(v), 1),
                    "max": round(max(v), 1), "only": None, "_base": e}
    for i, e in enumerate(b.get("Upgrades") or []):
        key, label, kind = _name(e)
        o = out.setdefault(key, {"label": label, "kind": kind, "hive": key.startswith("HB"), "lo": None, "hi": None, "max": 0,
                                 "only": "caustic" if e.get("CausticOnly") else "wax"})
        o.update(_up=i, caustic=bool(e.get("CausticOnly")))
        if kind != "ability":
            o["max"] = round((o["hi"] or 0) + min(20, e.get("Max", 20)) * max(_show(e, x, True) for x in _ends(e["Value"])), 1)
    return out


def _ends(v):
    while isinstance(v, dict):
        v = v["Value"]
    return v if isinstance(v, list) else [v]


@lru_cache(None)
def odds(name, key, need, stars, hard=0, caustic=0, start=None):
    """Chance (0..1) that buff `key` is at least `need` (abilities: is there) on a beequip with that potential, after
    `hard` Hard Waxes (60% each, 2 upgrades) and `caustic` Caustic ones that landed (4 upgrades). start: the buff's
    value now, for a beequip you own; None = a fresh one, base stats rolled too.
    ponytail: an upgrade that's full (Max) leaves the draw; only the asked buff's own Max is counted. That makes the odds
    a little low in rare cases, never high; simulate the draw if it ever matters."""
    b, o, q = stats()[name], options(name)[key], stars / 5
    old = bool(b.get("OldRNG"))
    if o.get("always"):
        return 1.0
    if start is not None:
        base = {start: 1.0}
    elif "_base" in o:
        e = o["_base"]
        c = _chance(e, q, old)
        base = {0: 1 - c} if c < 1 else {}
        for v, p in _dist(e["Value"], q, old).items():
            v = round(_show(e, v, False), 3)
            base[v] = base.get(v, 0) + p * c
    else:
        base = {0: 1.0}
    cut = need - (0.5 if o["kind"] in "%x" else 1e-6) if o["kind"] != "ability" else 1
    if "_up" not in o or not (hard or caustic):
        return sum(p for v, p in base.items() if v >= cut)
    u, ups = b["Upgrades"][o["_up"]], b["Upgrades"]
    top = u.get("Max", 20)
    hits = [0.0] * (top + 1)
    for w in _weights(name, q):
        every = sum(w)
        plain = sum(x for x, e in zip(w, ups) if not e.get("CausticOnly"))
        pc, pn = w[o["_up"]] / every, 0 if u.get("CausticOnly") else w[o["_up"]] / plain
        first = _binom(4 * caustic, pc)
        for landed, pl in enumerate(_binom(hard, 0.6)):
            for i, a in enumerate(first):
                for j, c in enumerate(_binom(2 * landed, pn)):
                    hits[min(top, i + j)] += pl * a * c / len(_weights(name, q))
    if o["kind"] == "ability":
        return base.get(1, 0) + (1 - base.get(1, 0)) * (1 - hits[0])
    step = {}
    for v, p in _dist(u["Value"], q, old).items():
        v = _show(u, v, True)
        step[v] = step.get(v, 0) + p
    (lo, have), (slo, more), total = _grid(base), _grid(step), 0.0
    for h in hits:
        total += h * have[max(0, math.ceil((cut - lo) * 10 - 1e-6)):].sum()
        lo, have = lo + slo, np.convolve(have, more)
    return min(1.0, float(total))


# ---------------------------------------------------------------- who may wear what
BOOST = {"Bucko", "Cool", "Diamond", "Frosty", "Rad", "Riley", "Shy", "Tadpole", "Windy"}  # (the wiki's bee pages)
BLUE_BOMB = {"Bubble", "Bumble", "Buoyant", "Cobalt", "Frosty", "Ninja"}
BOMB = BLUE_BOMB | {"Bomber", "Commander", "Crimson", "Demo", "Demon", "Exhausted", "Festive", "Fire", "Fuzzy", "Lion",
                    "Rascal", "Shy"}


def cant_wear(name, cell):
    """Why this bee can't wear it, or None. Unknown (no mutation read) isn't a reason."""
    from .optimize import BEE_COLOUR
    from .scan import RARITY_OF
    r, bee, mut = stats()[name].get("Requirements") or {}, cell["name"].replace(" Bee", ""), cell.get("mutation")
    if "Types" in r and bee not in r["Types"]:
        return "only for " + ", ".join(r["Types"])
    if "Rarities" in r and RARITY_OF.get(bee) not in r["Rarities"]:
        return "only for " + " and ".join(r["Rarities"]) + " bees"
    if "Color" in r and "Types" not in r and BEE_COLOUR.get(bee, "").title() != r["Color"]:
        return f"only for {r['Color']} bees"
    for tag in r.get("AbilityTags") or []:
        if bee not in {"Boost": BOOST, "Bomb": BOMB, "Blue Bomb": BLUE_BOMB}[tag]:
            return f"the bee must know a {tag} ability"
    if r.get("Gifted") and not cell.get("gifted"):
        return "the bee must be gifted"
    if (cell.get("level") or 99) < r.get("Lvl", 0):
        return f"needs level {r['Lvl']}"
    if mut is not None:
        if r.get("Mutation") and not mut:
            return "the bee needs a mutation"
        want = "Energy" if r.get("Mutation") == "Energy" else "Convert" if r.get("MutationGroup") else None
        if want and want.lower() not in mut.lower():
            return f"the bee needs a{'n' if want[0] in 'AE' else ''} {want} mutation"
    return None


def rules(name):
    r = stats()[name].get("Requirements") or {}
    out = [f"level {r.get('Lvl', 1)}+"]
    if r.get("Gifted"):
        out.append("gifted")
    if "Types" in r:
        out.append(", ".join(r["Types"]))
    elif "Color" in r:
        out.append(f"{r['Color']} bees")
    if "Rarities" in r:
        out.append(" / ".join(r["Rarities"]))
    if r.get("Mutation"):
        out.append("Energy mutation" if r["Mutation"] == "Energy" else "any mutation")
    if r.get("MutationGroup"):
        out.append(f"{r['MutationGroup']} mutation")
    out += [f"knows a {t} ability" for t in r.get("AbilityTags") or []]
    return " · ".join(out)


# ---------------------------------------------------------------- the plan for a hive
def _middle(slot):
    """How far a hive slot (1-50) is from the balloon in the middle: Diamonds close to it convert more (Blue guides)."""
    col, row = divmod(slot - 1, 10)
    return ((col - 2) ** 2 + ((row + (0.5 if col % 2 else 0) - 4.75) * 0.9) ** 2) ** 0.5


def _convert(cell):
    m = re.search(r"(\d+)\s*%\s*Convert", cell.get("mutation") or "", re.I)
    return int(m.group(1)) if m else 0


def plan(cells, colour, slots=13, owned=()):
    """{slot: index into guide()["hives"][colour]} for your bees: the guide's list from the top, each on the best bee
    you have for it. owned: beequip names you have (they win among the optional ones)."""
    entries = guide()["hives"][colour]
    have = list(owned)
    order = sorted(range(len(entries)), key=lambda i: (entries[i]["tier"] >= 3, entries[i]["tier"] >= 3 and entries[i]["equip"] not in have, i))
    out, used = {}, 0
    from .scan import RARITY_OF
    for i in order:
        e = entries[i]
        if e["tier"] > 3:
            continue  # last resort / not worth it: only shown as "also fits"
        for _ in range(e.get("count", 1)):
            if used >= slots:
                return _sort_diamonds(out, cells, entries)
            best = None
            for slot, c in cells.items():
                if slot in out or not c.get("name") or cant_wear(e["equip"], c):
                    continue
                bee = c["name"].replace(" Bee", "")
                rank = next((k for k, b in enumerate(e["bees"]) if b in (bee, "any " + RARITY_OF.get(bee, ""), "any")), None)
                if rank is None:
                    continue
                move = c.get("beequip") != e["equip"]  # a listed bee that wears it already keeps it
                score = (rank, -_convert(c), _middle(slot)) if bee == "Diamond" else (move, rank, -(c.get("level") or 0), slot)
                if best is None or score < best[0]:
                    best = (score, slot)
            if best:
                out[best[1]] = i
                used += 1
    return _sort_diamonds(out, cells, entries)


def _sort_diamonds(out, cells, entries):
    """The most Convert Amount on the best Diamond (highest Convert mutation, closest to the middle): they multiply."""
    dia = [s for s in out if cells[s]["name"] == "Diamond Bee"]
    want = guide()["convert_order"]
    gear = sorted((out[s] for s in dia), key=lambda i: want.index(entries[i]["equip"]) if entries[i]["equip"] in want else 99)
    for s, i in zip(sorted(dia, key=lambda s: (-_convert(cells[s]), _middle(s))), gear):
        out[s] = i
    for s in dia:  # not worth moving for 1-2%: a Diamond Bee keeps what it wears when the other's Convert mutation is close
        if cells[s].get("beequip") != entries[out[s]]["equip"]:
            other = next((o for o in dia if entries[out[o]]["equip"] == cells[s].get("beequip") != cells[o].get("beequip")
                          and abs(_convert(cells[s]) - _convert(cells[o])) <= 3), None)
            if other:
                out[s], out[other] = out[other], out[s]
    return out


def buffs(name, wants):
    """The rows for one beequip: the wanted buffs first, with their odds for 0-5 stars."""
    rows, opts, keys = [], options(name), [w[0] for w in wants]
    for key in keys + [k for k in opts if k not in keys]:
        o, want = opts[key], next((w for w in wants if w[0] == key), None)
        row = {k: v for k, v in o.items() if k[0] != "_"}
        if want:
            row["good"], need = want[1:], want[1] if len(want) > 1 else 1  # good: [from, to]; [] for an ability
            if "_up" in o:
                row["odds"] = [{"hard": odds(name, key, need, s, hard=5), "caustic": odds(name, key, need, s, caustic=1),
                                "both": odds(name, key, need, s, hard=4, caustic=1)} for s in range(6)]
            elif not o.get("always"):
                row["odds"] = [{"base": odds(name, key, need, s)} for s in range(6)]
        rows.append(row)
    return rows


# ---------------------------------------------------------------- the Beequips tab
def owned(names, cells):
    """{beequip: how many}: the Beequip Case as the snapshot read it (it lists worn ones too), or what the bees wear."""
    from difflib import get_close_matches
    case, worn = {}, {}
    for n in names:
        if m := get_close_matches(n.title(), stats(), 1, 0.8):
            case[m[0]] = case.get(m[0], 0) + 1
    for c in cells.values():
        if c.get("beequip"):
            worn[c["beequip"]] = worn.get(c["beequip"], 0) + 1
    return {n: max(case.get(n, 0), worn.get(n, 0)) for n in {**case, **worn}}


def colour_of(cells):
    """Your hive's colour by its bees, for a mixed or unknown hive type."""
    from .optimize import BEE_COLOUR
    n = {"Blue": 0, "Red": 0, "White": 0}
    for c in cells.values():
        col = BEE_COLOUR.get((c.get("name") or "").replace(" Bee", ""), "").title()
        if col in n:
            n[col] += 1
    return max(n, key=n.get)


def page(cells, colour, slots, case):
    """Everything the tab shows, so clicking around needs no more calls. cells: hive.json with whole-number slots."""
    entries, have = guide()["hives"][colour], owned(case, cells)
    worn = sum(1 for c in cells.values() if c.get("beequip"))
    slots = max(slots, worn)  # (you can't wear more than you have slots for: 14 or 15 from old Beesmas events)
    best = {s: entries[i]["equip"] for s, i in plan(cells, colour, slots, have).items()}
    kinds = {}
    for e in entries:
        kinds[e["equip"]] = {"tier": e["tier"], "why": e["why"], "bees": e["bees"], "src": e["src"], "buffs": buffs(e["equip"], e["wants"])}
    for n in stats():
        k = kinds.setdefault(n, {"tier": 9, "why": f"No {colour} hive guide uses this one.", "bees": [], "src": ["wiki"], "buffs": buffs(n, [])})
        k.update(rules=rules(n), limit=stats()[n].get("EquipLimit"), wax=guide()["wax"][n], own=have.get(n, 0))
    fits = {}
    for s, c in cells.items():
        if c.get("name"):
            bee = c["name"].replace(" Bee", "")
            can = [n for n in kinds if not cant_wear(n, c)]
            fits[s] = sorted(can, key=lambda n: (kinds[n]["tier"], bee not in kinds[n]["bees"], not kinds[n]["own"]))
    return {"colour": colour, "slots": slots, "worn": worn, "best": best, "fits": fits, "kinds": kinds, "sources": guide()["sources"],
            "read": any("beequip" in c for c in cells.values())}
