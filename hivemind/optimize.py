"""Judgement calls that use your Player Snapshot: hive type, the gather settings for a field, and how good an
amulet is for your hive.

Sources: the user's BSS guides (reference/guides_notes.md: "E_Lol or SuperCat" outside Pine Tree, early blue
advice, amulet stat priorities), the BSS wiki (tool collection shapes in data/tools.json, amulet stat ranges in
data/amulets.json). Where a guide gives no number this is a rule of thumb, and each result says why."""
import json
import re
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
TOOLS = json.loads((DATA / "tools.json").read_text(encoding="utf-8"))["tools"]
AMULET_MAX = json.loads((DATA / "amulets.json").read_text(encoding="utf-8"))["ranges"]

# Bee colours (BSS): blue, red, or colorless/white.
BEE_COLOUR = {
    "Basic": "white", "Bomber": "white", "Brave": "white", "Bumble": "blue", "Cool": "blue", "Hasty": "white",
    "Looker": "white", "Rad": "red", "Rascal": "red", "Stubborn": "white", "Bubble": "blue", "Bucko": "blue",
    "Commander": "white", "Demo": "blue", "Exhausted": "white", "Fire": "red", "Frosty": "blue", "Honey": "white",
    "Rage": "red", "Riley": "red", "Shocked": "white", "Baby": "white", "Carpenter": "white", "Demon": "red",
    "Diamond": "blue", "Lion": "red", "Music": "white", "Ninja": "blue", "Shy": "red", "Buoyant": "blue",
    "Fuzzy": "white", "Precise": "red", "Spicy": "red", "Tadpole": "blue", "Vector": "white", "Bear": "white",
    "Cobalt": "blue", "Crimson": "red", "Digital": "white", "Festive": "red", "Gummy": "white", "Photon": "white",
    "Puppy": "white", "Tabby": "white", "Vicious": "blue", "Windy": "white"}
GEAR_COLOUR = {"Cobalt Guard": "blue", "Bubble Mask": "blue", "Diamond Mask": "blue", "Tide Popper": "blue",
               "Bubble Wand": "blue", "Blue Port-O-Hive": "blue", "Crimson Guard": "red", "Fire Mask": "red",
               "Demon Mask": "red", "Dark Scythe": "red", "Scythe": "red", "Red Port-O-Hive": "red",
               "Gummy Boots": "white", "Gummy Mask": "white", "Gummyballer": "white", "Coconut Belt": "white",
               "Porcelain Dipper": "white", "Porcelain Port-O-Hive": "white"}
# Our routes are Natro's (same landing spot and camera), so Natro's sprinkler corners/camera turns apply.
CALIBRATED = ("Sunflower", "Dandelion", "Mushroom", "Blue Flower", "Clover", "Spider", "Strawberry", "Bamboo",
              "Pineapple", "Stump", "Cactus", "Pumpkin", "Pine Tree", "Rose", "Mountain Top", "Coconut", "Pepper")
# Layouts the user knows are best (2026-12-06, their Natro settings): Kettle by Dully176, "widely seen as the best
# Pine Tree pattern" (Blue Hive Guide); it hugs Pine Tree's walls and re-aligns on them every loop.
BEST = {"Pine Tree": {"pattern": "Kettle", "size": "M", "width": 1, "camera": "Right", "turns": 4,
                      "sprinkler": "Upper Left", "distance": 7, "percent": 95, "gathertime": 10, "shiftlock": 1,
                      "invertFB": 0, "invertLR": 0}}
FIELD_COLOUR = {"Blue Flower": "blue", "Bamboo": "blue", "Pine Tree": "blue", "Mushroom": "red", "Strawberry": "red",
                "Rose": "red", "Pepper": "red", "Sunflower": "white", "Dandelion": "white", "Spider": "white",
                "Pineapple": "white", "Coconut": "white", "Clover": "mixed", "Stump": "mixed", "Cactus": "mixed",
                "Pumpkin": "mixed", "Mountain Top": "mixed"}


def _acc():
    from .scan import account_file
    try:
        return json.loads(account_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def detect_hive(acc=None):
    """{type: Blue/Red/White/Mixed/None, why}. Bees count most (the snapshot's bee types and counts), then gear
    and the colour stats on amulets. A colour has to clearly lead (1.3x the next) or it's Mixed."""
    acc = acc if acc is not None else _acc()
    if not acc:
        return {"type": None, "why": "take a Player Snapshot first"}
    score = {"blue": 0.0, "red": 0.0, "white": 0.0}
    seen = acc.get("bees") or acc.get("beesSeen", [])  # the ones you have: the menu lists every type ever found
    counts = acc.get("bees", {})
    for b in set(seen):
        c = BEE_COLOUR.get(b.replace(" Bee", ""))
        if c:
            score[c] += max(1, counts.get(b, 1))
    for e in acc.get("equipment", []):
        c = GEAR_COLOUR.get(e.get("name", "").replace("Diamond ", "").strip()) or GEAR_COLOUR.get(e.get("name", ""))
        if c:
            score[c] += 3
        for stat, kind, val in e.get("stats", []):
            for col in ("blue", "red", "white"):
                if stat.lower().startswith(col) and "pollen" in stat.lower():
                    score[col] += val / 20
    order = sorted(score, key=score.get, reverse=True)
    top, second = score[order[0]], score[order[1]]
    why = ", ".join(f"{c} {score[c]:.0f}" for c in order)
    if top == 0:
        return {"type": None, "why": "no bees in the snapshot"}
    if top < 1.3 * second:
        return {"type": "Mixed", "why": why}
    return {"type": order[0].title(), "why": why}


def hive_type(ctl, acc=None):
    t = ctl.cfg("settings.hiveType", "Auto-detect")
    if t in ("Blue", "Red", "White", "Mixed"):
        return {"type": t, "why": "set in Settings"}
    if t == "Don't know":
        return {"type": None, "why": "set to Don't know"}
    return detect_hive(acc)


# Where each hive colour gathers, best first (guides: Pine Tree is the blue main field, Pepper red, Coconut and Spider
# white; the rest are the best of each colour you can reach with fewer bees).
FIELD_ORDER = {"Blue": ("Pine Tree", "Bamboo", "Blue Flower"),
               "Red": ("Pepper", "Rose", "Strawberry", "Mushroom"),
               "White": ("Coconut", "Spider", "Pineapple", "Sunflower"),
               "Mixed": ("Mountain Top", "Pineapple", "Spider", "Sunflower")}


def zone_bees(field):
    """Bees needed to enter the zone a field is in (Starter 0, then the 5/10/15/25/35 Bee zones)."""
    from .planters import ZONES
    for name, fields in ZONES:
        if field in fields:
            return 0 if name == "Starter" else int(name.split()[0])
    return 0


def pick_field(slot, hive, bees, current=None):
    """The field for gather slot 1/2/3: your hive colour's best fields that your bee count can enter, best first
    (slot 2 gets the second best...). A field you can't enter is never picked. Returns (field, why)."""
    from .game import TO_FIELD
    order = FIELD_ORDER.get(hive or "Mixed", FIELD_ORDER["Mixed"])
    ok = [f for f in order if zone_bees(f) <= bees and f in TO_FIELD]
    if not ok:
        ok = [f for f in FIELD_ORDER["Mixed"] if zone_bees(f) <= bees] or ["Sunflower"]
    i = min(slot - 1, len(ok) - 1)
    field = ok[i]
    skipped = [f for f in order if zone_bees(f) > bees]
    rank = ("best", "2nd best", "3rd best")[min(i, 2)]
    why = (f"{rank} {hive.lower() if hive else 'mixed'} field" + (" you can enter" if skipped else "")
           + (f" ({', '.join(f'{f} needs {zone_bees(f)} bees' for f in skipped)}, you have {bees})" if skipped else ""))
    return field, why


# Planters you keep forever (placing one doesn't use it up). Paper/Ticket/Festive/Sticker are left as you set them.
KEEP_PLANTERS = ("Plastic", "Candy", "Red Clay", "Blue Clay", "Tacky", "Pesticide", "Heat-Treated", "Hydroponic",
                 "Petal", "Planter of Plenty")


def pick_planters(owned, fields, keep=3):
    """Which reusable planters to allow (owner, 2026-12-08): the ones you own, minus any that another planter you
    own beats in every field you allow planters in (Natro's nectar x growth score per field; at least as good
    everywhere and better somewhere): Plastic loses to everything, Blue Clay to Hydroponic in blue fields.
    At least `keep` stay allowed so every planter slot can be filled. Returns ({type: allowed}, {type: why off})."""
    from .planters import DATA
    sc = {f: {r["planter"]: r["nectar"] * r["speed"] for r in DATA["fields"][f]} for f in fields if f in DATA["fields"]}
    mine = [p for p in KEEP_PLANTERS if p in owned]
    beaten = {}
    for a in mine:
        if not sc or a not in next(iter(sc.values())):
            continue  # not in Natro's tables (Planter of Plenty): never switched off
        b = next((b for b in mine if b != a and b in next(iter(sc.values()))
                  and all(s[b] >= s[a] for s in sc.values()) and any(s[b] > s[a] for s in sc.values())), None)
        if b:
            beaten[a] = f"{b} is as good or better in all your planter fields"
    avg = lambda p: sum(s.get(p, 3) for s in sc.values()) / max(1, len(sc))
    for p in sorted(beaten, key=avg, reverse=True):  # too few left for every slot: the best beaten ones come back
        if len(mine) - len(beaten) >= keep:
            break
        del beaten[p]
    return {p: p in owned and p not in beaten for p in KEEP_PLANTERS}, beaten


def no_digital(acc=None):
    """The Player Snapshot says there's no Digital Bee in the hive. False when it can't tell: no snapshot, or neither the
    bee list nor the hive picture has all of your bees (the missing one can be the Digital Bee; a 45-bee hive's list
    had 44, 2026-12-15)."""
    acc = acc if acc is not None else _acc()
    bees, total, cells = acc.get("bees") or {}, acc.get("beeTotal") or 0, _hive_bees()
    if not total or acc.get("drives") or "Digital Bee" in bees or "Digital Bee" in cells:
        return False
    return max(sum(bees.values()), len(cells)) >= total


def _hive_bees():
    """The bee in every filled cell of the last hive picture."""
    from .scan import folder
    try:
        cells = json.loads((folder() / "hive.json").read_text(encoding="utf-8"))
        return [c["name"] for c in cells.values() if c.get("name")]
    except (OSError, ValueError, AttributeError):
        return []


def optimize_gather(field, harvester, hive, acc=None):
    """Gather settings for a field: Natro's per-field defaults (pattern, size, width, camera turns, sprinkler
    corner, invert: these keep the pattern inside the field), then adjusted for your harvester and hive.
    Returns {pattern, size, width, untilBag, maxMinutes, invertFB, invertLR, cameraTurns, sprinkler,
    sprinklerDist, reason}."""
    from .game import EDGE_ANCHOR, field_data
    if field in EDGE_ANCHOR:
        # Zephyr knows this field's shape (its own re-align), so it's the pick (owner, 2026-12-10): it beat Kettle
        # by a third in honey per hour in the A/B, and Zephyr: Duped also walks onto Digital Bee's duped tokens
        # (plain Zephyr if the token model can't run). It sets its own size, camera, sprinkler spot and drift.
        plain = no_digital(acc)  # nothing makes duped tokens then (owner, 2026-12-24)
        name, chase = ("Zephyr", " (your snapshot has no Digital Bee, so no duped tokens to walk to)") if plain else \
            ("Zephyr: Duped", " and walks onto duped tokens (Digital Bee)")
        return {"pattern": name, "size": "M", "width": 2, "untilBag": 95, "maxMinutes": 10,
                "invertFB": False, "invertLR": False, "cameraTurns": 0, "sprinkler": "Center", "sprinklerDist": 0,
                "shiftLock": True,
                "reason": f"Auto: {name}, Hive Mind's own {field} route: it looks down at the field and keeps "
                          f"itself inside with the field model{chase}. Its size, "
                          "camera, sprinkler spot and drift are set by the route itself."}
    best = field in BEST
    d = BEST.get(field) or field_data()["defaults"].get(field, {})
    tool = TOOLS.get(harvester or "", {})
    shape = tool.get("shape", "surround")
    pattern, size, width = d.get("pattern", "CornerXSnake"), d.get("size", "M"), int(d.get("width", 3))
    cam = d.get("camera", "None")
    turns = 0 if cam == "None" else int(d.get("turns", 1)) * (-1 if cam == "Left" else 1)
    why = [f"{'Best known' if best else chr(78) + 'atro' + chr(39) + 's'} {field} setup: {pattern} {size}x{width}, "
           f"sprinkler {d.get('sprinkler', 'Center')} {d.get('distance', '')}".rstrip()
           + (f", camera {cam.lower()} {abs(turns)}" if turns else "")]
    stationary = pattern == "Stationary"
    if best:  # a proven layout: the harvester doesn't change it
        shape = "keep"
    # The harvester: tools that hit a big area around you do well standing still or on a compact pattern; tools
    # that only hit a line/arc in front of you need to keep moving over fresh flowers.
    if shape in ("line", "single") and stationary:
        pattern, size, width = "Squares", "S", 2
        why.append(f"{harvester} only hits flowers right in front of you, so it keeps moving (small squares) "
                   "instead of standing still")
    elif shape in ("line", "lines", "crescent") and not stationary:
        size = "L" if size == "M" else size
        why.append(f"{harvester} sweeps a {shape} in front of you: longer passes")
    elif shape == "flower" and not stationary:
        pattern = "SuperCat"
        why.append(f"{harvester} hits a big flower-shaped area (x2 pollen): SuperCat's tight back-and-forth keeps "
                   "it on fresh flowers (the guides' pick with E_lol)")
    elif shape == "spike" and not stationary:
        pattern = "e_lol"
        why.append(f"{harvester} pokes a spike ahead: e_lol's loops keep turning it onto new flowers (the guides' "
                   "pick with SuperCat)")
    elif shape == "fullest3":
        pattern, size, width = "Stationary" if stationary else "Squares", "S", 1
        why.append(f"{harvester} grabs the 3 fullest flowers nearby wherever you stand: little movement needed")
    elif shape == "ball" and not stationary:
        pattern = "SuperCat"
        why.append(f"{harvester} collects in a ball and takes goo: SuperCat stays over the goo")
    # Colour: in a field that isn't your hive's colour, shorter trips.
    fc = FIELD_COLOUR.get(field, "mixed")
    max_min = int(d.get("gathertime", 10)) or 10
    if hive in ("Blue", "Red", "White") and fc not in (hive.lower(), "mixed"):
        max_min = min(max_min, 8)
        why.append(f"{field} is a {fc} field and your hive is {hive.lower()}: shorter trips")
    tc = tool.get("colour")
    if tc and fc == tc and tool.get("mult"):
        why.append(f"{harvester} gets x{tool['mult']} {tc} pollen here")
    # Natro's setups start from a sprinkler corner reached from Natro's own arrival spot. Our cannon flights land
    # elsewhere (tested 2026-12-06: CornerXSnake M x3 from Pine Tree's landing ran into Pumpkin/Cactus), so until
    # each field's corner is calibrated: start where the route lands, no camera turn, and keep the patterns that
    # drift (corner snakes, SuperCat, Auryn) small so they stay inside the field.
    calibrated = field in CALIBRATED
    if not calibrated:
        turns, loc, dist, inv_lr = 0, "Center", 0, False
        if pattern in ("CornerXSnake", "SuperCat", "Auryn", "XSnake", "Skillet"):
            size, width = "S", min(width, 2)
        else:
            width = min(width, 3)
        why.append("started from where the route lands (corner setups need per-field calibration first)")
    else:
        loc, dist, inv_lr = d.get("sprinkler", "Center"), int(d.get("distance", 0)), bool(d.get("invertLR"))
    return {"pattern": pattern, "size": size, "width": width, "untilBag": int(d.get("percent", 95)),
            "maxMinutes": max_min, "invertFB": bool(d.get("invertFB")) if calibrated else False,
            "invertLR": inv_lr, "cameraTurns": turns, "sprinkler": loc, "sprinklerDist": dist,
            "shiftLock": bool(d.get("shiftlock", 0)),
            "reason": "Auto: " + "; ".join(why) + "."}


# ------------------------------------------------------------------ amulet scoring
# What each hive colour wants on each amulet, best first (the user's guides: Blue Hive Guide 1.1.1 section 1.6,
# Red Hive Guide 5.0 "Amulets", White Hive Guide 3.0, ALL Early Colour Guide). Alternatives in one slot
# ("Blue Pollen OR Pollen") share a tuple. "must" = never take the amulet without these (Blue: Blue Pollen AND
# Convert Rate on the Star). Passives only exist on Star Amulets.
IDEAL = {
    "Blue": {
        "Star Amulet": {"stats": [("Blue Pollen",), ("Convert Rate",), ("Bee Ability Rate",), ("Pollen",),
                                  ("Critical Chance",)],
                        "must": ["Blue Pollen", "Convert Rate"],
                        "passive_must": [["Pop Star"]], "passive_good": ["Guiding Star", "Star Shower"]},
        "Ant Amulet": {"stats": [("Critical Chance",), ("Critical Power",), ("Blue Pollen",), ("Player Movespeed",),
                                 ("White Pollen", "Red Pollen")]},
        "Stick Bug Amulet": {"stats": [("Blue Pollen", "Pollen"), ("Blue Bee Attack",),
                                       ("Monster Respawn Time", "Bee Attack"), ("Bee Attack", "Blue Bomb Pollen")]},
        "Moon Amulet": {"stats": [("Honey Per Pollen",), ("Bond From Treats", "White Pollen")]},
        "Cog Amulet": {"stats": [("Blue Pollen", "Pollen"), ("Bubble Pollen",), ("Ability Token Lifespan",),
                                 ("Instant Blue Conversion",), ("Bee Attack", "Blue Bee Attack")]},
        "King Beetle Amulet": {"stats": [("Convert Rate",), ("Bee Attack",), ("Bamboo Field Pollen",)]},
        "Shell Amulet": {"stats": [("Pollen",), ("Honey From Tokens", "Goo Conversion", "White Pollen")]},
    },
    "Red": {
        "Star Amulet": {"stats": [("Red Pollen",), ("Pollen",), ("Critical Chance",),
                                  ("Instant Conversion", "Bee Ability Rate"), ("Bee Gather Pollen",)],
                        "passive_must": [["Scorching Star", "Scorch Star"], ["Star Saw"]], "passive_good": []},
        "Ant Amulet": {"stats": [("Critical Power",), ("Critical Chance",), ("Red Pollen",),
                                 ("Pollen", "Bee Attack", "Player Movespeed"), ("Blue Pollen",)]},
        "Stick Bug Amulet": {"stats": [("Red Pollen", "Pollen"), ("Bee Attack", "Red Bomb Pollen"),
                                       ("Red Bee Attack",), ("Bee Attack",)]},
        "Moon Amulet": {"stats": [("Honey Per Pollen",), ("Bond From Treats",)]},
        "Cog Amulet": {"stats": [("Bee Attack", "Red Bee Attack"), ("Red Pollen", "Pollen"),
                                 ("Flame Pollen", "Bee Gather Pollen", "Event Bee Pollen"), ("Super-Crit Power",),
                                 ("Instant Red Conversion",)]},
        "King Beetle Amulet": {"stats": [("Convert Rate",), ("Bee Attack", "Red Bee Attack"),
                                         ("Strawberry Field Pollen",), ("Mushroom Field Pollen",)]},
        "Shell Amulet": {"stats": [("Goo",), ("Goo Conversion",), ("Pollen", "Convert Amount")]},
    },
    "White": {
        "Star Amulet": {"stats": [("White Pollen",), ("Pollen",), ("Critical Chance",), ("Bee Ability Rate",),
                                  ("Bee Gather Pollen",)],
                        "passive_must": [["Gummy Star"]], "passive_good": ["Star Saw", "Star Shower"]},
        "Ant Amulet": {"stats": [("Critical Power",), ("Critical Chance",), ("White Pollen",), ("Player Movespeed",),
                                 ("Red Pollen", "Blue Pollen")]},
        "Stick Bug Amulet": {"stats": [("White Pollen", "Pollen"), ("Honey From Tokens",), ("Red Bee Attack",),
                                       ("Bee Attack", "Monster Respawn Time")]},
        "Moon Amulet": {"stats": [("White Pollen",), ("Bee Gather Pollen", "Pollen")]},
        "Cog Amulet": {"stats": [("Bee Attack", "Red Bee Attack"), ("White Pollen", "Pollen"),
                                 ("Mark Ability Pollen",), ("Honey From Tokens", "Super-Crit Power"),
                                 ("Instant White Conversion",)]},
        "King Beetle Amulet": {"stats": [("Convert Rate",), ("Bee Attack",), ("Bamboo Field Pollen",),
                                         ("Blue Flower Field Pollen",)]},
        "Shell Amulet": {"stats": [("Goo",), ("Goo Conversion",), ("Honey From Tokens", "White Pollen"),
                                   ("Spider Field Pollen",)]},
    },
}
IDEAL["Mixed"] = IDEAL["Blue"]  # early/mixed: the early guide's picks are the blue ones (Pop Star + 2nd passive)
# Best rolls the guides quote for a Supreme Star (above the wiki's normal ranges), so a near-max roll scores ~1.
_STAR_MAX = {"Blue Pollen": 70, "Red Pollen": 70, "White Pollen": 70, "Convert Rate x": 1.25, "Bee Ability Rate": 7,
             "Pollen": 20, "Critical Chance": 7, "Bee Gather Pollen": 70, "Instant Conversion": 12}
SECOND_PASSIVE = 1.3  # worth more than one good stat, less than two: 4/5 double > 5/5 solo > 3/5 double (Blue guide); a
# 3/5 double with very high rolls can still beat a 5/5 solo with poor ones, as the guide says
MISSING_MUST = 3.0    # a must-have stat missing costs about three good stats


def _base(name):
    return re.sub(r"^(Supreme|Diamond|Mythic|Legendary|Epic|Rare|Gold|Silver|Bronze)\s+", "", name).strip()


def _pct(kind, val):
    """Everything on one scale: x1.25 -> 25, +25% -> 25 (flat numbers stay as they are)."""
    return (val - 1) * 100 if kind == "x" else val


def score_amulet(name, stats, passives, hive, other=None):
    """Score an amulet for a hive colour the way the guides judge them. Returns (total, notes): each ideal stat
    counts up to 1 (how close the roll is to the best roll), earlier stats in the guide's order a bit more;
    stats the colour doesn't use count 0.1; a missing must-have stat or passive costs a lot; a good second passive
    adds 1.5."""
    base = _base(name)
    ideal = IDEAL.get(hive or "Mixed", IDEAL["Mixed"]).get(base, {"stats": []})
    ref_tab = dict(AMULET_MAX.get(base, {}))
    if base == "Star Amulet":
        ref_tab.update(_STAR_MAX)
    other = {(s, k): v for s, k, v in (other or [])}
    have = {s for s, _, _ in stats}
    total, notes, used = 0.0, [], set()
    for rank, slot in enumerate(ideal["stats"]):
        best = None
        for s, k, v in stats:
            if s in slot and s not in used:
                ref = ref_tab.get(s + (" x" if k == "x" else ""), ref_tab.get(s))
                ref = _pct(k, ref) if ref is not None and k == "x" and ref < 5 else ref
                mine = _pct(k, v)
                theirs = _pct(k, other[(s, k)]) if (s, k) in other else 0  # absent there: not a reference
                ref = max(abs(x) for x in (ref or 0, mine, theirs, 1e-9))
                q = min(1.0, mine / ref)
                if best is None or q > best[0]:
                    best = (q, s, k, v)
        if best:
            q, s, k, v = best
            used.add(s)
            pts = q * (1.0 - 0.05 * rank)  # the guide's order: first stat counts a little more than the last
            total += pts
            notes.append(f"{'x' if k == 'x' else '+'}{v:g}{'%' if k == '%' else ''} {s} ({pts:.2f})")
    total += 0.1 * sum(1 for s in have if s not in used and s != "Capacity")
    for m in ideal.get("must", []):
        if m not in have:
            total -= MISSING_MUST
            notes.append(f"MISSING {m} (must-have)")
    for group in ideal.get("passive_must", []):
        if not any(p in passives for p in group):
            total -= MISSING_MUST + 2
            notes.append(f"MISSING {group[0]} passive (must-have for {hive or 'this'} hive)")
    good = [p for p in passives if p in ideal.get("passive_good", [])]
    if good:
        total += SECOND_PASSIVE
        notes.append(f"double passive with {good[0]} (+{SECOND_PASSIVE})")
    return round(total, 2), notes


def compare_amulets(old, new, hive, farm_fields=()):
    """Advice for the game's keep/replace choice. old/new: {"name", "stats", "passives"}. Never picks for you."""
    hive = hive or "Mixed"
    so, no = score_amulet(old["name"], old["stats"], old.get("passives", []), hive, new["stats"])
    sn, nn = score_amulet(new["name"], new["stats"], new.get("passives", []), hive, old["stats"])
    gap = abs(sn - so)
    if gap < 0.15:
        verdict = "About the same: keep the old one unless you want a different stat"
    else:
        verdict = "Replace (take the new one)" if sn > so else "Keep the old one"
    lines = [f"{verdict}. Score for a {hive} hive (about 1 per ideal stat at its best roll): old {so} vs new {sn}."]
    lines.append("Old: " + "; ".join(no))
    lines.append("New: " + "; ".join(nn))
    lost = [p for p in old.get("passives", []) if p not in new.get("passives", [])]
    gained = [p for p in new.get("passives", []) if p not in old.get("passives", [])]
    if lost:
        lines.append("Replacing loses passive: " + ", ".join(lost))
    if gained:
        lines.append("Replacing gains passive: " + ", ".join(gained))
    return {"old": so, "new": sn, "verdict": verdict, "text": "\n".join(lines)}


# ---- Fill diagnosis (guides: Blue Hive Guide, Paniq/Zanprez videos): how long the bag takes to fill tells whether
# a hive is balanced. ~8 min in your main field is ideal; under 6 = overfill (more capacity / convert), not full
# after ~10 = underfill (check lag, nectars, Cog Amulet and blessing before swapping bees for pollen ones).
FILL_FAST, FILL_SLOW = 6.0, 10.0


def fill_diagnosis(trips):
    """trips: [{"field", "min", "full", "until", "max"}], one per gather that ended on a full bag or on the time
    limit (min = minutes gathered, until = the bag % it stops at, max = the time limit). For the most-gathered
    field: {"field", "kind": overfill|balanced|underfill, "minutes" (to 100%), "trips", "text"} or None."""
    from collections import Counter
    from statistics import median
    if not trips:
        return None
    field = Counter(t["field"] for t in trips).most_common(1)[0][0]
    ts = [t for t in trips if t["field"] == field]
    full = [t["min"] * 100 / max(50, t.get("until") or 100) for t in ts if t["full"]]
    slow = [t for t in ts if not t["full"] and (t.get("max") or 0) >= FILL_SLOW]  # a short limit proves nothing
    n = len(full) + len(slow)
    if n < 2:
        return None
    m = median(full) if full else None
    if len(slow) > len(full) or (m and m > FILL_SLOW):
        kind = "underfill"
        text = ((f"Bag full in {m:.1f} min" if m else "Bag never filled") + f" in {field} ({len(full)}/{n} trips "
                "filled): underfill. Before swapping bees, check lag, nectars, Cog Amulet and balloon blessing; "
                "then more pollen bees (Tadpoles on blue).")
    elif m < FILL_FAST:
        kind = "overfill"
        text = (f"Bag full in {m:.1f} min in {field}: overfill (guides aim for ~8). Add capacity or convert: "
                "Diamond Bees on blue, a bigger bag, or a bigger/better field.")
    else:
        kind = "balanced"
        text = f"Bag full in {m:.1f} min in {field}: balanced (guides aim for ~8)."
    return {"field": field, "kind": kind, "minutes": round(m, 1) if m else None, "trips": n, "text": text}
