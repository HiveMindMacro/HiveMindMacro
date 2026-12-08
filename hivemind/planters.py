"""Planters: what to plant where (Natro-style manual cycles, or automatic by nectar), remember what's planted
and when, and harvest on time. Nothing happens unless the GUI's "Use planters" switch (planters.enabled) is on.

Field/planter numbers (nectar bonus, growth speed bonus, hours to grow, per field) are Natro Macro's planter
tables (GPL-3.0, see NOTICE.md), extracted to data/planters.json by tools/extract_planters.py. The nectar %
reading and the harvest-interval maths follow Natro's ba_GetNectarPercent / ba_SavePlacedPlanter."""
import json
import time
from pathlib import Path

import numpy as np

from . import ocr

DATA = json.loads((Path(__file__).resolve().parent / "data" / "planters.json").read_text(encoding="utf-8"))
NECTAR_FIELDS = {k: tuple(v) for k, v in DATA["nectarFields"].items()}
FIELD_NECTAR = {f: n for n, fs in NECTAR_FIELDS.items() for f in fs}
NECTARS = ("Comforting", "Motivating", "Satisfying", "Refreshing", "Invigorating")
# Natro has no row for the Planter of Plenty: x1.5 nectar everywhere, 16 h (wiki); used only when allowed.
_POP = {"planter": "Planter of Plenty", "nectar": 1.5, "speed": 1.0, "hours": 16.0}
ONE_TIME = ("Paper", "Ticket", "Sticker", "Festive")  # used up when planted (wiki "One-time Use")
ZONES = (("Starter", ("Sunflower", "Dandelion", "Mushroom", "Blue Flower", "Clover")),
         ("5 Bee", ("Strawberry", "Spider", "Bamboo")), ("10 Bee", ("Pineapple", "Stump")),
         ("15 Bee", ("Cactus", "Pumpkin", "Pine Tree", "Rose")), ("25 Bee", ("Mountain Top",)),
         ("35 Bee", ("Coconut", "Pepper")))
# Natro's presets (nm_NectarPreset): priority order, minimum % per priority position, allowed fields.
PRESETS = {  # Blue = the user's own setup (2026-12-06); Red/White are Natro's
    "Blue": (("Comforting", "Motivating", "Satisfying", "Refreshing", "Invigorating"),
             ("Dandelion", "Sunflower", "Blue Flower", "Spider", "Strawberry", "Pineapple", "Pine Tree", "Rose",
              "Pepper")),
    "Red": (("Invigorating", "Refreshing", "Motivating", "Satisfying", "Comforting"),
            ("Cactus", "Pepper", "Blue Flower", "Strawberry", "Spider", "Rose", "Sunflower", "Pineapple", "Pumpkin",
             "Dandelion", "Bamboo", "Pine Tree")),
    "White": (("Satisfying", "Motivating", "Refreshing", "Comforting", "Invigorating"),
              ("Sunflower", "Pineapple", "Spider", "Rose", "Blue Flower", "Strawberry", "Dandelion", "Bamboo",
               "Pine Tree", "Clover", "Cactus", "Pepper")),
}
PRESET_MIN = (80, 90, 90, 90, 40)  # Blue; the 5th (Invigorating) is off by default
DEFAULT_ALLOW = ("Plastic", "Candy", "Blue Clay", "Red Clay", "Tacky", "Pesticide")  # Natro's defaults
# Natro: nectar buff icon colours; the icon fills from the top, 38 px = 100%.
NECTAR_RGB = {"Comforting": (0x7E, 0x9E, 0xB3), "Motivating": (0x93, 0x7D, 0xB3), "Satisfying": (0xB3, 0x98, 0xA7),
              "Refreshing": (0x78, 0xB3, 0x75), "Invigorating": (0xB3, 0x59, 0x51)}


def _notify(ctl, *a, **k):
    """Discord notification through the macro (test controllers have none)."""
    if hasattr(ctl, "notify"):
        ctl.notify(*a, **k)


def _state_file():
    """What this profile has planted where: settings/profiles/<profile>/planters.json."""
    from .scan import folder
    return folder() / "planters.json"


def load():
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(s):
    _state_file().write_text(json.dumps(s, indent=1), encoding="utf-8")


def owned_planters():
    """Planter counts from this profile's last Player Snapshot, {} if never taken."""
    from .scan import account_file
    try:
        acc = json.loads(account_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in acc.get("items", {}).items() if "planter" in k.lower()}


def options(field):
    """Planters for a field, best first: [{"planter", "nectar", "speed", "hours"}] (Natro's order)."""
    return list(DATA["fields"].get(field, [])) + [_POP]


def score(row):
    """How much nectar a planter makes per hour in that field, relative to a plain planter (Natro's comment)."""
    return row["nectar"] * row["speed"]


def nectar_levels(g):
    """Your current nectar % from the buff row, {nectar: % or None when the buff isn't showing}."""
    oy = g.offset()
    img = g.shot(0, oy + 30, min(860, g.w), 52).astype(int)  # the buff row only (menu icons below look similar)
    out = {}
    for name, rgb in NECTAR_RGB.items():
        hit = np.all(np.abs(img - rgb) <= 6, axis=-1)
        ys, xs = np.nonzero(hit)
        if not len(ys):
            out[name] = None
            continue
        y, x = ys.min(), xs[ys.argmin()]
        run = 0
        while y + run < img.shape[0] and hit[y + run, x] and run < 38:
            run += 1
        out[name] = round(run / 38 * 100)
    return out


def _allowed_planters(ctl):
    owned = owned_planters()
    have = lambda p: not owned or any(k.lower().startswith(p.lower()) for k in owned)  # no snapshot: assume yes
    return [p for p in [r["planter"] for r in options("Sunflower")]
            if ctl.cfg(f"planters.allow.{p}", p in DEFAULT_ALLOW) and have(p)]


def _allowed_fields(ctl):
    blue = set(PRESETS["Blue"][1])
    return [f for f in FIELD_NECTAR if ctl.cfg(f"planters.fields.{f}", f in blue)]


def _priority(ctl):
    """Nectars in priority order, without the ones switched off (Blue preset: Invigorating off)."""
    pr = [n for n in ctl.cfg("planters.nectarPriority", list(NECTARS)) if n in NECTARS]
    pr += [n for n in NECTARS if n not in pr]
    return [n for n in pr if ctl.cfg(f"planters.use.{n}", n != "Invigorating")]


def _min(ctl, nectar, pos):
    return float(ctl.cfg(f"planters.min.{nectar}", PRESET_MIN[min(pos, 4)]))


def harvest_hours(row, ctl, now_pct=0.0, min_pct=80.0):
    """When to harvest a just-placed planter, in hours (Natro ba_SavePlacedPlanter): full grown, every X hours,
    or Auto (stop once the nectar reaches its minimum / 100%)."""
    rule = ctl.cfg("planters.harvestRule", "Full grown")
    full = row["hours"]
    if rule == "Every X hours":
        return min(full, float(ctl.cfg("planters.harvestHours", 2)))
    if rule != "Auto":
        return full
    n, s = row["nectar"], row["speed"]
    cap = max(0.25, (max(0.0, 100 - now_pct) / n * 0.24) / s)
    if n * s < 1.2:
        auto = min(cap, 0.5)
    elif min_pct > now_pct and now_pct <= 90:
        auto = (((min_pct - now_pct + (100 / now_pct) * n * s) / n) * 0.24) / s if now_pct > 0 else full
    else:
        auto = cap
    return min(full, auto + auto / (n * s), cap + cap / (n * s))


def plan_auto(ctl, state, levels):
    """Next planters to place: [(slot, row, field, nectar)]. Nectars below their minimum come first (in priority
    order), then the lowest; for each, the allowed field + allowed planter pair that makes the most nectar.
    Planter types and fields already in use are skipped, and the field used last time for that nectar is only
    picked again if it's clearly better (planters grow slower in a field that was just used)."""
    pr, fields, allow = _priority(ctl), _allowed_fields(ctl), _allowed_planters(ctl)
    used_types = {e["type"] for e in state.get("planted", {}).values()}
    used_fields = {e["field"] for e in state.get("planted", {}).values()}
    est = {n: (levels.get(n) or 0) + sum(e.get("est", 0) for e in state.get("planted", {}).values()
                                            if e.get("nectar") == n) for n in NECTARS}
    order = [n for i, n in enumerate(pr) if est[n] < _min(ctl, n, i)]
    order += sorted((n for n in pr if n not in order), key=lambda n: est[n])
    free = [s for s in range(1, int(ctl.cfg("planters.maxPlanters", 3)) + 1)
            if str(s) not in state.get("planted", {})]
    out = []
    for nectar in order:
        if not free:
            break
        best = None
        for f in NECTAR_FIELDS[nectar]:
            if f not in fields or f in used_fields:
                continue
            for row in options(f):
                if row["planter"] in allow and row["planter"] not in used_types:
                    sc = score(row) * (0.9 if state.get("last", {}).get(nectar) == f else 1)
                    if best is None or sc > best[0]:
                        best = (sc, row, f)
                    break  # options are best first: the first allowed one is this field's best
        if best:
            _, row, f = best
            out.append((free.pop(0), row, f, nectar))
            used_types.add(row["planter"])
            used_fields.add(f)
    return out


def plan_manual(ctl, state):
    """Manual: each enabled slot cycles through its planter/field pairs (up to 3, "None" skips)."""
    out = []
    for s in (1, 2, 3):
        if not ctl.cfg(f"planters.p{s}.enabled", True) or str(s) in state.get("planted", {}):
            continue
        cycles = [(ctl.cfg(f"planters.p{s}.type"), ctl.cfg(f"planters.p{s}.field"))]
        cycles += [(ctl.cfg(f"planters.p{s}.c{c}.type", "None"), ctl.cfg(f"planters.p{s}.c{c}.field", "None"))
                   for c in (2, 3)]
        cycles = [(t, f) for t, f in cycles if t and f and t != "None" and f != "None"]
        if not cycles:
            continue
        i = state.get("cycle", {}).get(str(s), 0) % len(cycles)
        t, f = cycles[i]
        row = next((r for r in options(f) if r["planter"] == t), {"planter": t, "nectar": 1, "speed": 1,
                                                                   "hours": 4.0})
        out.append((s, row, f, FIELD_NECTAR.get(f)))
    return out


def _manual_hours(ctl, slot, row):
    rule = ctl.cfg(f"planters.p{slot}.harvest", "Full grown")
    every = {"Every 1h": 1, "Every 2h": 2, "Every 3h": 3, "Every 4h": 4, "Every 6h": 6}.get(rule)
    return min(every, row["hours"]) if every else row["hours"]


def status(ctl=None):
    """What's planted, for the GUI: [{slot, type, field, nectar, planted, harvest_at}]."""
    st = load()
    return [dict(e, slot=int(k)) for k, e in sorted(st.get("planted", {}).items())]


def edit(slot, action):
    """GUI Planted now buttons: "clear" forgets the planter (it's not harvested), "plus"/"minus" move its
    harvest time 10 minutes, "ready" makes it due now. Returns False if nothing is planted in that slot."""
    st = _migrate(load())
    e = st["planted"].get(str(slot))
    if not e:
        return False
    now = time.time()
    if action == "clear":
        del st["planted"][str(slot)]
    elif action in ("plus", "minus"):
        e["harvest_at"] = max(e.get("planted", now), e["harvest_at"] + (600 if action == "plus" else -600))
    elif action == "ready":
        e["harvest_at"] = min(e["harvest_at"], now)
    else:
        return False
    save(st)
    return True


def gui_list():
    """What's planted, with progress and time left, for the GUI's Planted now cards."""
    now = time.time()
    return [dict(e, progress=100 * min(1, (now - e["planted"]) / max(1, e["harvest_at"] - e["planted"])),
                 remaining=e["harvest_at"] - now) for e in status()]


def harvest(g, ctl, entry, travel=True):
    """Walk to the planter's field and press E on its prompt. If the game asks whether to harvest before
    it's full grown, answer Yes: harvest() is only called once the planter is due by your harvest rule."""
    if travel:
        g.reset()
        if ctl.cfg("planters.convertFull", False) and (g.backpack() or 0) >= 90 and g.at_hive():
            g.convert()  # make room for the loot first
        g.goto_planter(entry["field"])
    from .tasks import _look
    # "Harvest the Plastic Planter": it was placed where goto_planter stops, so the prompt is usually up already
    if not (_look(g, ctl, ("harvest",)) or _spiral(g, ctl)):
        ctl.log(f"No planter prompt in {entry['field']}", "warn")
        return False
    for _ in range(2):
        g.tap("e")
        ctl.sleep(0.8)
        _click_word(g, ctl, ("yes",), (g.w // 2 - 250, g.h // 2 - 80, 500, 200))
        ctl.sleep(1.5)
        # Done only if the prompt went away while we're still in the field: a mob (the Coconut Crab) once
        # killed the character before the Yes, the respawn hid the prompt, and the planter stayed out.
        if g.at_hive():
            ctl.log(f"Died before harvesting the {entry['type']} planter in {entry['field']}", "warn")
            _notify(ctl, "deaths", "Died", f"Before harvesting the {entry['type']} planter in {entry['field']}", "warn")
            return False
        if not _look(g, ctl, ("harvest",), tries=2):
            break
    else:
        ctl.log(f"The {entry['type']} planter in {entry['field']} didn't harvest", "warn")
        return False
    ctl.log(f"Harvested the {entry['type']} planter in {entry['field']}", "ok")
    _notify(ctl, "planters", "Planter harvested", f"{entry['type']} in {entry['field']}", "ok")
    if ctl.cfg("planters.gatherLoot", True):
        _loot(g, ctl, entry["field"])
    return True


# How far around the planter to pick up loot, in tiles (user: "typically a 5-radius square"). Smaller
# fields get less so the square stays inside them; walls just stop the legs.
LOOT_RADIUS = {"Stump": 4, "Mountain Top": 4, "Coconut": 4, "Pepper": 4}


def _loot(g, ctl, field):
    """Pick up the planter's loot: a snake over the square of LOOT_RADIUS tiles around the planter, in rows
    2 tiles apart, then back to the planter."""
    r = ctl.cfg(f"planters.lootRadius.{field}", LOOT_RADIUS.get(field, 5))
    g.walk(r, ["a"])  # to the square's back-left corner
    g.walk(r, ["w"])
    rows = int(r)  # 2r tiles deep, a row every 2 tiles
    for i in range(rows + 1):
        g.walk(2 * r, ["d" if i % 2 == 0 else "a"])
        if i < rows:
            g.walk(2, ["s"])
    g.walk(r, ["w"])  # back to the middle
    g.walk(r, ["a" if rows % 2 == 0 else "d"])


def _spiral(g, ctl):
    """Natro's nm_searchForE: walk a growing square (3, 3, 6, 6, 9, 9 ... tiles, turning 90 degrees after each
    leg) until the planter's prompt shows, then step back if we overran it."""
    from .tasks import _look
    for i in range(1, 9):
        for _ in range(2):
            for _ in range(3 * i):
                g.walk(1, ["w"])
                if _look(g, ctl, ("harvest",), tries=1):
                    for _ in range(9):  # overran: the prompt went away while stopping
                        ctl.sleep(0.4)
                        if _look(g, ctl, ("harvest",), tries=1):
                            return True
                        g.walk(1.5, ["s"])
                    return False
            g.run_path("rot r 2")
    return False


def _click_word(g, ctl, words, region):
    """Click the first OCR'd line in region (x, y, w, h) that is one of `words` (e.g. the Yes button)."""
    x0, y0, w, h = region
    for t, (x, y, bw, bh) in ocr.read(g.shot(x0, y0, w, h), scale=2):
        if t.strip().lower().rstrip("!.") in words:
            g.click_at(x0 + x + bw // 2, y0 + y + bh // 2)
            return True
    return False


def place(g, ctl, slot, ptype, field, travel=True):
    """Natro's way: stand in the field with the Inventory open, drag the planter onto the middle of the
    screen, then answer the game's "place it here?" with Yes. Placing doesn't use the planter up (reusable
    planters come back to your inventory when harvested)."""
    from . import scan, vision as V
    name = f"{ptype} Planter"
    ctl.status(f"Planter · placing {name} in {field}")
    if travel:
        g.reset()
        g.goto_planter(field)
    g.shift_lock(False)
    oy = g.offset()
    g.open_menu("Inventory")
    try:
        y = scan.find_item(g, ctl, name, from_bottom=True)
        if y is None:
            ctl.log(f"No {name} in your inventory", "warn")
            return None  # trying again won't help
        # Drop it on the game world. The middle of the screen can be a wall or a cave after walking into a
        # corner, so if the game doesn't ask, try again lower down, near the player's feet.
        for tx, ty in ((g.w // 2, g.h // 2), (g.w // 2, int(g.h * 0.7)), (g.w // 2 - 250, int(g.h * 0.75)),
                       (g.w // 2 + 250, int(g.h * 0.75))):
            scan.drag_item(g, ctl, y, tx, ty)
            for _ in range(8):
                if _click_word(g, ctl, ("yes",), (g.w // 2 - 250, g.h // 2 - 80, 500, 200)):
                    ctl.sleep(1)
                    msg = " ".join(t for t, _ in ocr.read(g.shot(g.w // 2, g.h // 2, g.w // 2, g.h // 2), scale=1.5))
                    low = msg.lower()
                    if "already" in low or "too many" in low or "maximum" in low:
                        ctl.log(f"Couldn't place {name}: {msg[:120]}", "warn")
                        return None  # trying again won't help
                    if "standing" in low or "must be" in low:  # "You must be standing in a field": reset, retry
                        ctl.log(f"Couldn't place {name}: {msg[:120]}", "warn")
                        return False
                    ctl.log(f"Placed {name} in {field}", "ok")
                    _notify(ctl, "planters", "Planter placed", f"{name} in {field}", "ok")
                    return True
                ctl.sleep(0.2)
        ctl.log(f"The game didn't ask to place {name}", "warn")
        return False
    finally:
        g.close_menus()


TRIES = 5


def _retry(g, ctl, what, fn, *a):
    """Plant/harvest with up to TRIES tries; each try resets and walks there again. A None result means a
    retry can't help (no planter in the inventory, already at the planter limit) and stops at once."""
    for n in range(1, TRIES + 1):
        r = fn(g, ctl, *a)
        if r or r is None:
            return r
        if n < TRIES:
            ctl.log(f"{what} failed; resetting and trying again ({n + 1}/{TRIES})", "warn")
    ctl.log(f"{what} failed {TRIES} times; moving on", "err")
    return False


def _migrate(st):
    """Old state files kept one entry per "p<slot>" key."""
    if "planted" not in st:
        st = {"planted": {str(e["slot"]): dict(e, harvest_at=e.get("planted", 0) + 4 * 3600)
                          for k, e in st.items() if isinstance(e, dict) and "slot" in e}}
    st.setdefault("cycle", {})
    st.setdefault("last", {})
    st.setdefault("skip", {})
    return st


def run_due(g, ctl):
    if not ctl.cfg("planters.enabled", False) or ctl.cfg("planters.mode", "Off") == "Off":
        return
    manual = ctl.cfg("planters.mode") == "Manual"
    state = _migrate(load())
    now = time.time()
    for k, e in list(state["planted"].items()):
        if now >= e.get("harvest_at", 0) and _retry(g, ctl, f"Harvesting the {e['type']} planter in {e['field']}",
                                                    harvest, e):
            del state["planted"][k]
            if manual:
                state["cycle"][k] = state["cycle"].get(k, 0) + 1
            save(state)
    levels = {} if manual else nectar_levels(g)
    state["skip"] = {p: t for p, t in state["skip"].items() if now - t < 3600}
    plans = plan_manual(ctl, state) if manual else plan_auto(ctl, state, levels)
    for slot, row, field, nectar in plans:
        if row["planter"] in state["skip"]:
            continue
        if not _retry(g, ctl, f"Placing the {row['planter']} Planter in {field}", place, slot, row["planter"], field):
            state["skip"][row["planter"]] = time.time()  # missing/refused: don't retry it for an hour
            save(state)
            continue
        if manual:
            hours = _manual_hours(ctl, slot, row)
        else:
            pos = _priority(ctl).index(nectar) if nectar in _priority(ctl) else 4
            have = (levels.get(nectar) or 0) + sum(e.get("est", 0) for e in state["planted"].values()
                                                   if e.get("nectar") == nectar)
            hours = harvest_hours(row, ctl, have, _min(ctl, nectar, pos))
        state["planted"][str(slot)] = {"type": row["planter"], "field": field, "nectar": nectar,
                                       "planted": time.time(), "harvest_at": time.time() + hours * 3600,
                                       "est": round(hours * 3600 * row["nectar"] / 864, 1)}
        if nectar:
            state["last"][nectar] = field
        save(state)
