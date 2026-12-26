"""Auto Progress: what the macro should do next to move the account forward. plan() only thinks (no keys, no clicks); the
doing is in autoplay.py. It sits on What Next? (gear, slots), questbook (every quest) and beerules (the hive).

"Never" beats "keep", "keep" beats a goal, a goal beats a default. Something not read is unknown: never 0, never enough."""
import json
import re
import time
import zlib
from pathlib import Path

from . import beerules, crafting, optimize, questbook, whatnext

_D = Path(__file__).parent / "data"
SHOPS = json.loads((_D / "shops.json").read_text(encoding="utf-8"))
BADGES = json.loads((_D / "badges.json").read_text(encoding="utf-8"))

ITEMS = {"treats": ("Treat", "Sunflower Seed", "Strawberry", "Blueberry", "Pineapple", "Bitterberry", "Neonberry", "Moon Charm"),
         "boosts": ("Red Extract", "Blue Extract", "Oil", "Glue", "Enzymes", "Gumdrops", "Jelly Beans", "Tropical Drink",
                    "Coconut", "Micro-Converter", "Cloud Vial"),
         "dice": ("Field Dice", "Smooth Dice", "Loaded Dice"),
         "eggs": ("Basic Egg", "Royal Jelly"), "stingers": ("Stinger",), "glitter": ("Glitter",),
         "passes": ("Ant Pass",), "sprouts": ("Magic Bean",)}
GROUP = {i: g for g, items in ITEMS.items() for i in items}
MAKE = {"basic": ("Red Extract", "Blue Extract", "Enzymes", "Oil", "Glue", "Gumdrops", "Moon Charm", "Tropical Drink"),
        "glitter": ("Glitter", "Star Jelly"), "wax": ("Soft Wax", "Hard Wax", "Swirled Wax", "Caustic Wax"),
        "dice": ("Field Dice", "Smooth Dice", "Loaded Dice"), "potions": ("Purple Potion", "Super Smoothie", "Turpentine")}
MAKES = {i: g for g, items in MAKE.items() for i in items}
RARE = {"Star Egg", "Star Treat", "Mythic Egg", "Gifted Mythic Egg", "Diamond Egg", "Gifted Diamond Egg", "Gold Egg",
        "Gifted Gold Egg", "Star Jelly", "Spirit Petal", "Loaded Dice", "Super Smoothie", "Turpentine", "Caustic Wax",
        "Swirled Wax", "Ant Pass", "Robo Pass", "Atomic Treat"}
GIVERS = ("blackBear", "motherBear", "brownBear", "pandaBear", "scienceBear", "dapperBear", "honeyBee", "polarBear", "riley",
          "bucko", "spiritBear", "onett", "roboBear")
TOKEN_FIELD = {"Strawberry": "Strawberry", "Blueberry": "Blue Flower", "Sunflower Seed": "Sunflower", "Pineapple": "Pineapple"}
DISPENSERS = {"Wealth Clock": "clock", "Strawberry Dispenser": "strawberrydis", "Blueberry Dispenser": "blueberrydis",
              "Glue Dispenser": "gluedis", "Coconut Dispenser": "coconutdis", "Honey Dispenser": "honeydis",
              "Treat Dispenser": "treatdis", "Royal Jelly Dispenser": "royaljellydis", "Gingerbread House": "gingerbread",
              "Samovar": "samovar", "Beesmas Feast": "feast", "Snow Machine": "snowmachine", "Honeyday Candles": "candles",
              "Lid Art": "lidart", "Stockings": "stockings"}
BUGS = ("ladybug", "rhino", "spider", "mantis", "scorpion", "werewolf")
BOSSES = {"king beetle": "kingBeetle", "tunnel bear": "tunnelBear", "coconut crab": "coconutCrab"}
NOT_YET = {  # objective type: why it needs you
    "leaf": "leaves and sparkles are only picked up by luck",
    "sparkle": "leaves and sparkles are only picked up by luck", "puffshroom": "I can't hunt puffshrooms yet",
    "memory_match": "switch Memory Match on in the Collect tab", "robo_challenge": "start a Robo Bear Challenge (Robo Bear tab)",
    "buy": "you have to pick this one yourself", "equip": "beequips are only ever moved by you", "talk": "you have to do this one",
    "visit": "I don't know a safe way to do this one yet", "boost": "you have to do this one"}
SPRINKLERS = {f"misc:{name}": key for key, name in whatnext.SPRINKLERS}
SCORE = {"amulet": 82, "turnin": 90, "claim": 86, "slot": 78, "gear": 80, "ticket": 76, "mob": 70, "quest": 60, "craft": 74, "buy": 74, "planter": 54,
         "gift": 73, "hive": 71, "level": 64, "badge": 30, "honey": 5}
YES_LASTS = 48 * 3600  # a yes that couldn't be acted on for this long is asked again
TREATS_BOND = beerules.RULES["levelling"]["bond_per_treat"]


# ------------------------------------------------------------------ reading what the settings and the snapshot say
def money(text):
    """"5B", "1.5 t", "250,000" -> a number; None for empty, False for something that isn't one."""
    t = str(text if text is not None else "").strip().lower().replace(",", "").replace(" ", "")
    if not t:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(k|m|b|t|qd|qa|q)?(?:honey)?", t)
    return int(float(m[1]) * {"k": 1e3, "m": 1e6, "b": 1e9, "t": 1e12, "qd": 1e15, "qa": 1e15, "q": 1e15}.get(m[2], 1)) if m else False


def short(n):
    for v, s in ((1e15, "Qd"), (1e12, "T"), (1e9, "B"), (1e6, "M"), (1e4, "K")):
        if n >= v:
            return f"{n / (1e3 if s == 'K' else v):.4g}{s}"
    return f"{int(n):,}"


def number(v, default, low, high):
    try:
        return max(low, min(high, int(float(v))))
    except (TypeError, ValueError, OverflowError):
        return default


def sane_items(items, store, stamp=None):
    """The counts with the ones that can't be right taken out (None = not known). A count more than 3 times the last one
    trusted, far below it, or more than anyone has, waits for another snapshot (stamp: when it was taken) that agrees.
    store["trusted"] and store["held"] remember them. Returns (items, warnings)."""
    trusted, held = store.setdefault("trusted", {}), store.setdefault("held", {})
    limit = {k: v for k, v in beerules.RULES["sane_max"].items() if isinstance(v, (int, float))}
    out, warn = {}, []
    for name, n in (items or {}).items():
        if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < 1e15:
            out[name] = None
            continue
        was, big = trusted.get(name), n > limit.get(name, 1e9)
        jump = was is not None and (n > 3 * was + 500 or n < was / 10 and was > 500)
        if big:
            out[name] = None
            warn.append(f"{name} reads {n:,.0f}: that can't be right, so none get used")
            continue
        if jump:
            h = held.get(name)
            if not (isinstance(h, list) and h[1] != stamp and h[0] * 0.8 <= n <= h[0] * 1.25):
                if not isinstance(h, list) or h[1] != stamp:
                    held[name] = [n, stamp]
                out[name] = None
                warn.append(f"{name} reads {n:,.0f}, it was {was:,.0f}: none get used until the next snapshot says the same")
                continue
        held.pop(name, None)
        trusted[name] = out[name] = int(n)
    return out, warn


class Ctx:
    """Everything the plan is made from, with the rules about spending."""

    def __init__(self, settings, acc, cells, store, honey, now, due):
        self.set, self.acc, self.cells, self.store, self.now = settings, acc, cells or {}, store, now
        self.due = due or {}
        self.swap, self.warn, self.lacks = False, [], {}  # swap: an alt that has started on its own hive; lacks: {why something is blocked: how many Royal Jelly would do}
        from . import pickups
        try:
            live = pickups.live_items(acc)
        except Exception:
            live = dict(acc.get("items") or {})
        self.items, w = sane_items({k: max(0, n) if isinstance(n, (int, float)) else n for k, n in live.items()}, store, acc.get("time"))
        self.warn += w
        self.honey = honey if isinstance(honey, (int, float)) and not isinstance(honey, bool) and 0 <= honey < 1e18 else None
        last = store.get("honeySeen")
        if self.honey is not None and last and not last / 3 <= self.honey <= last * 3 + 1e7:  # (one digit too many is 10 times)
            h = store.get("honeyHeld")
            if not (isinstance(h, list) and h[0] / 2 <= self.honey <= h[0] * 2 and 60 < now - h[1]):  # still so a minute later
                if not isinstance(h, list) or not h[0] / 2 <= self.honey <= h[0] * 2:
                    store["honeyHeld"] = [self.honey, now]
                self.warn.append(f"Honey reads {short(self.honey)}, it was {short(last)}: buying nothing until it still says so in a minute")
                self.honey = None
        if self.honey is not None:
            store["honeySeen"] = self.honey
            store.pop("honeyHeld", None)
        self.bees = acc.get("beeTotal") if isinstance(acc.get("beeTotal"), int) and 0 < acc["beeTotal"] <= 50 else None
        self.never = set(store.get("never") or ())
        self.keep = {k: v for k, v in (store.get("keep") or {}).items() if isinstance(v, (int, float))}
        self.wanted, self.owned, self.petal_first, self.petal_next, self.field = {}, set(), [], None, ""
        for key, label in (("keepHoney", "Honey to keep"), ("maxSpend", "Most per purchase"), ("maxSlot", "Most per hive slot")):
            v = money(self.on(key, ""))
            if v is False:
                self.warn.append(f"\"{label}\" says \"{self.on(key, '')}\", which isn't a number I know (try 5B or 250M): buying nothing with honey")
            setattr(self, key, v)

    def on(self, key, default=False):
        cur = self.set.get("progress") if isinstance(self.set.get("progress"), dict) else {}
        for p in key.split("."):
            if not isinstance(cur, dict) or p not in cur:
                return default
            cur = cur[p]
        return default if cur is None else cur

    def have(self, item):
        return self.items.get(item, 0) if self.items else None

    def reserve(self, item, purpose):
        """How many must stay. Your own keep amount always; for anything but gear also what gear and quests still need."""
        r = self.keep.get(item, 0)
        if purpose != "gear":
            for x in beerules.RULES["save"]:
                gear = {"Diamond Egg": "Diamond Mask", "Gold Egg": "Honey Mask", "Star Jelly": "Petal Belt",
                        "Glitter": "Diamond Mask"}.get(item)
                if x["item"] == item and gear and gear not in self.owned and purpose != "quest":
                    r = max(r, x["reserve"] or 0)
            if purpose not in ("quest", "gear"):
                r = max(r, self.keep.get(item, 0) + self.wanted.get(item, 0))
        if item == "Royal Jelly":  # (whatever it's for: the page says it always leaves this many)
            r = max(r, number(self.on("jellyKeep", 100), 100, 0, 10 ** 9))
        if item == "Ticket":
            r = max(r, number(self.on("keepTickets", 0), 0, 0, 10 ** 9))
        return r

    def can(self, cost, purpose):
        """(ok, why not, fix) for spending {item: n} (Honey too)."""
        for item, n in cost.items():
            if item in self.never:
                return False, f"{item} is on your never-use list", None
            if item == "Honey":
                if self.keepHoney is False or self.maxSpend is False or purpose == "slot" and self.maxSlot is False:
                    return False, "a honey limit isn't a number", {"key": "progress.keepHoney", "label": "Check the honey limits"}
                if self.honey is None:
                    return False, "your honey isn't read yet", None
                if self.maxSpend is not None and n > self.maxSpend:
                    return False, f"costs {short(n)}, more than your {short(self.maxSpend)} per purchase", {
                        "key": "progress.maxSpend", "label": "Change the most per purchase"}
                if purpose == "slot" and self.maxSlot is not None and n > self.maxSlot:
                    return False, f"the slot costs {short(n)}, more than your {short(self.maxSlot)}", {
                        "key": "progress.maxSlot", "label": "Change the most per slot"}
                if self.honey - n < (self.keepHoney or 0):
                    short_by = n + (self.keepHoney or 0) - self.honey
                    return False, f"{short(short_by)} more honey needed" + (
                        f" (keeping {short(self.keepHoney)})" if self.keepHoney else ""), None
                continue
            have = self.have(item)
            if have is None:
                return False, f"how many {item} you have isn't known: take a new snapshot", None
            r = self.reserve(item, purpose)
            if have - n < r:
                no = f"only {have:,} {item}, {n:,} needed" if have < n else f"keeping {r:,} {item}"
                if item == "Royal Jelly" and self.can({k: v for k, v in cost.items() if k != item}, purpose)[0]:  # (the last thing missing)
                    self.lacks[no] = max(self.lacks.get(no, 0), n + r - have)
                return False, no, None
        return True, "", None

    def spare(self, item, purpose):
        """The most that may be spent of it now."""
        if item in self.never:
            return 0
        if item == "Honey":
            top = [x for x in (self.maxSpend, self.maxSlot if purpose == "slot" else None) if isinstance(x, int) and x is not False]
            return max(0, min([(self.honey or 0) - (self.keepHoney or 0), *top]))
        return max(0, (self.have(item) or 0) - self.reserve(item, purpose))

    def way(self, entry):
        """A tested route the way you travel: one tested with the cannon says nothing about its walk."""
        s = self.set.get("settings") if isinstance(self.set.get("settings"), dict) else {}
        cannon = s.get("moveMethod", "Cannon") == "Cannon" and s.get("glider", "Glider") != "None"  # (as shop.cannon)
        return bool(entry and entry.get("tested") and (cannon or not entry.get("route_cannon") or entry.get("tested_walk")))

    def no_way(self, entry, place):
        return f"I don't know the way to {place} " + ("without the cannon and a glider " if entry and entry.get("tested") else "") + "yet: buy it yourself"

    def field_ok(self, field):
        from .game import TO_FIELD
        return field in TO_FIELD and optimize.zone_bees(field) <= (self.bees or 0)

    def honey_field(self):
        for f in (self.on("honeyField", "Best for my hive"), self.field):  # your choice, then your path's
            if self.field_ok(f):
                return f
        colour = (self.set.get("settings") or {}).get("hiveType")
        colour = colour if colour in ("Blue", "Red", "White") else (optimize.detect_hive(self.acc).get("type") or "Mixed")
        return optimize.pick_field(1, colour, self.bees or 0)[0]

    def colour_field(self, colour):
        from .quests import COLOUR_FIELD
        f = ((self.set.get("quests") or {}).get("colourField") or {}).get(colour) or COLOUR_FIELD.get(colour)
        if f and self.field_ok(f):
            return f
        easy = {"white": ("Pineapple", "Spider", "Dandelion", "Sunflower"), "red": ("Rose", "Strawberry", "Mushroom"),
                "blue": ("Pine Tree", "Bamboo", "Blue Flower")}.get(colour, ())
        return next((x for x in easy if self.field_ok(x)), None)


# ------------------------------------------------------------------ your path: main, a kind of alt, or your own
SAME, MAIN, OWN = "same", "main", "own:"  # path ids; an alt kind's is What Next?'s ("tad", "guiding"...)
COLOURS = ("Blue", "Red", "White", "Mixed")
PETALS = ("Petal Belt", "Petal Wand")  # the guides: 1st Spirit Petal, then the 2nd (or a Windy Bee, which is luck)


def clean_path(d):
    """A path of your own as the page sent it -> only what makes sense in it. None without a name."""
    d = d if isinstance(d, dict) else {}
    name = re.sub(r"\s+", " ", str(d.get("name") or "")).strip()[:40]
    if not name:
        return None
    K = whatnext.knowledge()
    gear = {g["name"] for g in K["gear"]} | {n for _, n in whatnext.SPRINKLERS}
    names = lambda key: list(dict.fromkeys(x for x in d.get(key) or () if x in gear))[:30] if isinstance(d.get(key), (list, tuple)) else []
    bees, left = {}, 50
    for b, n in (d.get("bees") or {}).items() if isinstance(d.get("bees"), dict) else ():
        n = min(left, number(n, 0, 0, 50))
        if b in beerules.BEES and n:
            bees[b], left = n, left - n
    from .game import TO_FIELD
    return {"name": name, "base": d.get("base") if d.get("base") in {a["id"] for a in K["alts"]} else MAIN,
            "colour": d.get("colour") if d.get("colour") in COLOURS else "",
            "hive": d.get("hive") if d.get("hive") in {t["name"] for ts in K["hive_targets"].values() for t in ts} else "",
            "bees": bees, "first": [n for n in names("first") if n not in names("skip")], "skip": names("skip"), "field": d.get("field") if d.get("field") in TO_FIELD else ""}


def path_of(settings, store):
    """(the settings with your path in them for What Next?'s advice, the alt kind or None, your own path or {}, what the
    page shows)."""
    K = whatnext.knowledge()
    alts = {a["id"]: a for a in K["alts"]}
    group = lambda k: settings.get(k) if isinstance(settings.get(k), dict) else {}
    own = {k: c for k, v in (store.get("paths") or {}).items() if (c := clean_path(v))} if isinstance(store.get("paths"), dict) else {}
    pid, wn, st = store.get("path") or SAME, dict(group("whatnext")), dict(group("settings"))
    mine = own.get(pid.removeprefix(OWN), {}) if isinstance(pid, str) and pid.startswith(OWN) else {}
    if not mine and pid not in alts and pid != MAIN:
        pid = SAME  # (also a path that was deleted)
    kind = mine.get("base") or pid
    if kind != SAME:
        wn.update(alt=kind in alts, altType=kind if kind in alts else wn.get("altType"))
        if mine or kind in alts:
            wn["hiveTarget"] = mine.get("hive") or None
    alt = alts.get(wn.get("altType")) if wn.get("alt") else None
    if mine.get("colour"):
        st["hiveType"] = mine["colour"]
        alt = dict(alt, hive_colour=mine["colour"]) if alt else None
    if alt and (mine.get("bees") or mine.get("hive")):  # (the hive it swaps to is yours then)
        alt = dict(alt, hive=next((t for ts in K["hive_targets"].values() for t in ts if t["name"] == mine.get("hive")), None)
                   if not mine.get("bees") else {"name": "your own mix", "bees": mine["bees"]})
        wn["hiveTarget"] = None
        alt["swap"] = f"{alt['id']}:{zlib.crc32(json.dumps(alt['hive']['bees'] if alt['hive'] else {}, sort_keys=True).encode()):08x}"
    yes = (store.get("answers") or {}).get(f"alt:swap:{alt.get('swap') or alt['id']}") if alt else None  # (a yes stands when honey dips a little)
    wn.update(_alt=alt, altAsk=True, altSwapped=store.get("altHive"), altSkip=mine.get("skip"),
              altReady=isinstance(yes, list) and bool(yes) and isinstance(yes[0], (int, float)) and 0 <= time.time() - yes[0] < YES_LASTS)
    said = f"an alt: {alt['name']}" if alt else "a main account"
    choices = [{"id": SAME, "name": "Same as What Next?", "desc": f"What you picked there: {said}" if pid == SAME else "What you picked in that tab"},
               {"id": MAIN, "name": "Main account", "desc": "Every quest, the guides' gear order and the hive for your colour"}]
    choices += [{"id": a["id"], "name": a["name"], "desc": a["desc"]} for a in K["alts"]]
    choices += [{"id": OWN + k, "name": v["name"], "desc": f"Your own, from {alts[v['base']]['name'] if v['base'] in alts else 'a main account'}", "own": True}
                for k, v in own.items()]
    return {**settings, "whatnext": wn, "settings": st}, alt, mine, {
        "id": pid, "name": next(c["name"] for c in choices if c["id"] == pid), "alt": alt["name"] if alt else None, "choices": choices, "own": own,
        "hives": {c: [t["name"] for t in ts] for c, ts in K["hive_targets"].items()}, "gear": gear_names(K), "bees": sorted(beerules.BEES)}


def bought(acc, store):
    """Gear the snapshot may not show: what was bought since, and what a shop said you have."""
    return sorted({*(acc.get("bought") or ()), *(k for k, v in (store.get("shop") or {}).items() if v in ("Equip", "Equipped"))})


def gear_names(K):
    out = {}
    for g in K["gear"]:
        out.setdefault(g["slot"].title(), []).append(g["name"])
    return {**out, "Sprinkler": [n for _, n in whatnext.SPRINKLERS]}


def first_gear(mine, owned, acc, honey):
    """The gear you put first on your own path, as recommendations: in your order, before anything else."""
    costs = {g["name"]: g for g in whatnext.knowledge()["gear"]}
    out = []
    for i, name in enumerate(n for n in mine.get("first", ()) if n not in owned and n in costs):  # (sprinklers: their own advice)
        g = costs[name]
        needs, prog, _, _ = whatnext.needs_for(dict(g.get("cost") or {}), acc.get("items") or {}, honey)
        req = [r for r in g.get("requires", []) if "(for passive)" not in r and r not in owned]
        if (g.get("bees") or 0) > (acc.get("beeTotal") or 0):
            req.append(f"{g['bees']} bees")
        out.append({"id": f"gear:{name}", "cat": "gear", "why": f"Number {i + 1} on your own path", "prio": 100 - i, "needs": needs, "progress": prog,
                    "details": [f"First you need: {', '.join(req)}"] if req else [], "first": True})
    return out


def the(name):
    return name if name.lower().startswith("the ") else f"the {name}"


def petals(c, at, alt=None, skip=()):
    """The Spirit Petal card: what the next ones are for and where they come from. skip: never bought on your path."""
    plan_, use = [p for p in PETALS if p not in c.owned and p not in skip], c.on("petals", "Belt, then wand")
    for slot, name in (("Belt", "Petal Belt"), ("Tool", "Petal Wand")):  # some alts are better off with other gear
        ladder = ((alt or {}).get("gear_ladders") or {}).get(slot)
        if ladder and name not in ladder and name in plan_:
            plan_.remove(name)
    price = {g["name"]: (g.get("cost") or {}).get("Honey", 0) for g in whatnext.knowledge()["gear"] if g["slot"] == "tool"}
    if any(price.get(t, 0) > price["Petal Wand"] for t in c.owned):  # you have a better tool
        plan_ = [p for p in plan_ if p != "Petal Wand"]
    if use == "Belt, then save for a Windy Bee":
        plan_ = [p for p in plan_ if p != "Petal Wand"]
    if use == "Save them for me":
        plan_ = []
    if c.petal_first:  # your own path's order goes first
        plan_ = c.petal_first + [p for p in plan_ if p not in c.petal_first]
    return {"have": c.have("Spirit Petal"), "next": plan_[0] if plan_ else None, "plan": plan_, "coming": questbook.coming("Spirit Petal", at)[:3],
            "text": f"Your next Spirit Petal goes to {the(plan_[0])}." if plan_ else
            "Your Spirit Petals are kept. A Windy Bee comes from donating one at the Wind Shrine, which is luck: that stays yours to do."}


# ------------------------------------------------------------------ jobs
def job(id, kind, title, why, do=None, needs=(), progress=None, blocked="", fix=None, rare=False, **kw):
    return {"id": id, "kind": kind, "title": title, "why": why, "do": do, "needs": list(needs), "progress": progress,
            "blocked": blocked, "fix": fix, "rare": rare, "score": SCORE.get(kind, 20), "pinned": False, "state": "", **kw}


def fix(key, label):
    return {"key": key, "label": label}


def camel(s):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s or "").lower().replace("manti", "mantis").replace("mantiss", "mantis")


def quest_jobs(c, quests, live):
    """Jobs for every objective of the quests you're on, and for handing in and fetching."""
    out = []
    routes = {k for k in GIVERS if k in _paths() or c.way(SHOPS["givers"].get(k))}
    for q in quests:
        base = q["giver"].removeprefix(questbook.BEESMAS)
        event = base != q["giver"]
        name = f"{q['name']}: {q['title']}"
        off = None
        if event and not c.on("beesmas", False):
            off = ("Beesmas quests are switched off", fix("progress.beesmas", "Do Beesmas quests"))
        elif not event and (not c.on("quests", True) or not c.on(f"giver.{base}", base != "roboBear")):
            off = (f"{q['name']}'s quests are switched off", fix(f"progress.giver.{base}", f"Do {q['name']}'s quests"))
        if not q["objs"]:
            continue
        if all(o["done"] for o in q["objs"]):
            b, f = off or ("", None)
            if not b and base not in routes:
                b = f"finished! Talk to {q['name']}: I don't know the way there yet"
            out.append(job(f"turnin:{q['giver']}", "turnin", f"Hand in {q['name']}'s quest", q["title"],
                           {"act": "turnin", "giver": base}, blocked=b, fix=f, progress=1.0))
            continue
        mine = []
        for i, o in enumerate(q["objs"]):
            if o["done"]:
                continue
            j = objective_job(c, q, o, name)
            mine.append(j)
            j["obj"] = (q["giver"], i)
            o["how"], o["blocked"] = j["title"], j["blocked"]
            if off:
                j.update(blocked=off[0], fix=off[1])
            elif o.get("seen") is False:
                j["score"] -= 15  # not seen in the log this time: what was read comes first
            out.append(j)
        # One that can be finished comes before one that will wait for you anyway, the nearly finished first
        if not off and not any(j["blocked"] for j in mine):
            for j in mine:
                j["score"] += 2 + round(5 * sum(o["done"] for o in q["objs"]) / len(q["objs"]))
    here = {q["giver"] for q in quests}
    if live and c.on("quests", True):  # only a log read just now can say that somebody's quest is missing
        for k in GIVERS:
            g = questbook.LIB.get(k)
            if k in here or k not in routes or not c.on(f"giver.{k}", k != "roboBear") or not g:
                continue
            last = (c.store.get("questN") or {}).get(k)
            if g["quests"] and last and last >= len(g["quests"]) and not g.get("pool"):
                continue  # that line is finished
            if (g["gate"]["bees"] or 0) > (c.bees or 0) or not c.due.get(f"fetch:{k}", True):
                continue
            out.append(job(f"fetch:{k}", "turnin", f"Get a quest from {g['name']}", "No quest from them in your log",
                           {"act": "turnin", "giver": k}))
            out[-1]["score"] -= 25
    return out


def _paths():
    from .quests import GIVERS as G
    return G


def objective_job(c, q, o, name):
    """One objective -> a job: what to do for it, or why it can't be done."""
    t, need, have = o["type"], o.get("need"), o.get("have")
    left = max(0, need - (have or 0)) if need else None
    prog = min(1.0, have / need) if need and have is not None else None
    what = o.get("what") or o.get("item") or ""
    ns = [{"name": o["text"], "have": have, "need": need}]
    mk = lambda id, kind, title, do=None, **kw: job(id, kind, title, name, do, ns, prog, **kw)
    gather = lambda f, title, **do: (mk(f"field:{f}" + (":petals" if do.get("petals") else ":goo" if do.get("goo") else ""), "quest", title,
                                        {"act": "gather", "field": f, **do}) if f and c.field_ok(f) else
                                     mk(f"obj:{q['giver']}:{o['text'][:40]}", "quest", o["text"], blocked=(
                                         f"{f} needs {optimize.zone_bees(f)} bees" if f and optimize.zone_bees(f) > (c.bees or 0)
                                         else f"I have no route to {f or 'a field for it'}")))
    blocked = lambda why, f=None: mk(f"obj:{q['giver']}:{o['text'][:40]}", "quest", o["text"], blocked=why, fix=f)
    amount = f"{short(left)} more" if left else "some"
    if need and have is None and t in ("use", "feed", "craft", "goo", "ant_challenge"):  # else it'd use the full amount every time
        return blocked("I couldn't read how much of it is done, so nothing gets used")

    if t == "pollen":
        f = o.get("field") or (c.colour_field(o["colour"]) if o.get("colour") else c.honey_field())
        if o.get("with"):
            return blocked(f"needs {o['with']}: check that yourself") if not o.get("field") and not o.get("colour") else gather(f, f"Gather in {f}")
        return gather(f, f"Gather in {f}: {amount} {o['colour'] + ' ' if o.get('colour') else ''}pollen")
    if t in ("honey", "token"):
        colour = next((x for x in ("red", "blue") if what.lower().startswith(x)), None)
        f = TOKEN_FIELD.get(what) or o.get("field") or (c.colour_field(colour) if colour else c.honey_field())
        return gather(f, f"Gather in {f}: {amount} " + (f"{what} tokens" if t == "token" and what not in ("", "any") else "tokens" if t == "token" else "honey"))
    if t == "petal":
        from .quests import PETAL_FIELD
        f = o.get("field") or PETAL_FIELD.get((o.get("colour") or what).lower())
        return gather(f, f"Chase blooms in {f}: {amount} petals", petals=True) if f else blocked("I don't know which field drops these petals")
    if t == "goo":
        f = o.get("field") or (c.colour_field(o["colour"]) if o.get("colour") else c.honey_field())
        if not c.on("useItems") or not c.on("use.boosts"):
            return blocked("goo comes from Gumdrops, and quests may not use them", fix("progress.use.boosts", "Let quests use Gumdrops"))
        if not q["known"]:
            return blocked("it's not a quest I know, so it gets none of your items")
        ok, why, fx = c.can({"Gumdrops": 1}, "quest")
        return gather(f, f"Gather in {f} with Gumdrops: {amount} goo", goo=True, spare=c.spare("Gumdrops", "quest")) if ok else blocked(why, fx)
    if t == "mob":
        m = camel(what).replace(" beetle", "" if "rhino" in what.lower() else " beetle").strip()
        if not c.on("mobs", True):
            return blocked("fighting for quests is switched off", fix("progress.mobs", "Fight mobs for quests"))
        if m in BUGS:
            wait = c.due.get(f"mob:{m}", 0) or 0
            j = mk(f"mob:{m}", "mob", f"Fight {m}s: {amount}", {"act": "mobs", "mobs": [m]})
            j["wait"] = wait
            return j
        if m in BOSSES:
            j = mk(f"boss:{BOSSES[m]}", "mob", f"Fight the {m.title()}", {"act": "boss", "boss": BOSSES[m]})
            j["wait"] = c.due.get(f"mob:{BOSSES[m]}", 0) or 0
            return j
        if m == "vicious bee":
            return blocked("Vicious Bee only comes at night: switch the hunt on in the Kill tab")
        if "ant" in m.split():
            return ant_job(c, q, name, blocked, mk)
        return blocked(f"I can't fight {m or 'that'} yet")
    if t == "ant_challenge":
        return ant_job(c, q, name, blocked, mk)
    if t in ("use", "feed", "donate"):
        return item_job(c, q, o, name, t, what, left, blocked, mk)
    if t == "craft":
        if not c.on("craft", True):
            return blocked("crafting is switched off", fix("progress.craft", "Allow crafting"))
        item = what if what in crafting.RECIPES else useful_craft(c)
        if not item:
            return blocked("nothing to craft with what you can spare")
        return craft_job(c, item, min(left or 1, 10), name, "quest", ns, prog)
    if t in ("nectar", "planter"):
        if not c.on("planters", True) or not c.on("planterFor." + ("nectar" if t == "nectar" else "harvest"), True):
            return blocked("planters for quests are switched off", fix("progress.planters", "Use planters for quests"))
        kind = next((n for n in ("Comforting", "Motivating", "Satisfying", "Refreshing", "Invigorating") if n.lower() == str(o.get("kind") or what).lower()), None)
        if (c.set.get("planters") or {}).get("enabled") and (c.set.get("planters") or {}).get("mode") == "Manual":
            return blocked("your planters are set to Manual, so I leave them as you set them")
        f = o.get("field") or TOKEN_FIELD.get(what)
        return mk(f"planter:{kind or f or 'any'}", "planter", f"Planters {'in ' + f if f else 'for ' + kind + ' nectar' if kind else 'for this quest'}: {amount}",
                  passive="planted and harvested between the other jobs", plant={"nectar": kind, "field": f})
    if t == "dispenser":
        n = DISPENSERS.get(what)
        if not n:
            return blocked(f"I don't know the way to the {what or 'machine'}")
        j = mk(f"claim:{n}", "claim", f"Use the {what}: {amount}", {"act": "collect", "name": n})
        j["wait"] = c.due.get(f"collect:{n}", 0) or 0
        return j
    if t == "booster":
        n = next((v for k, v in (("red", "redboost"), ("blue", "blueboost"), ("mountain", "mountainboost")) if k in o["text"].lower()), "redboost")
        j = mk(f"claim:{n}", "claim", f"Use a Field Booster: {amount}", {"act": "collect", "name": n})
        j["wait"] = c.due.get(f"collect:{n}", 0) or 0
        return j
    if t == "level":
        if not c.on("level"):
            return blocked("levelling bees is switched off", fix("progress.level", "Level up bees"))
        return level_job(c, name, o.get("level")) or blocked("no Treats to spare for levelling")
    if t in ("discover", "hatch"):
        return blocked("it takes new kinds of bees", None if c.on("hive") else fix("progress.hive", "Fix my hive"))
    if t == "sprout":
        return blocked("sprouts need Magic Beans, and I can't plant them yet")
    if t == "other" and "badge" in what.lower():
        return blocked("it counts badges: queue some in Badges")
    if t == "other" and "convert" in what.lower():
        return gather(c.honey_field(), f"Gather and convert at the hive: {amount}")
    return blocked(NOT_YET.get(t, "I can't do this one: it needs you"))


def ant_job(c, q, name, blocked, mk):
    """Ants only come in the Ant Challenge: one Ant Pass a go (a free one every 2 hours, 10 at most)."""
    if not c.on("useItems") or not c.on("use.passes"):
        return blocked("ants are in the Ant Challenge, which takes an Ant Pass", fix("progress.use.passes", "Play the Ant Challenge"))
    if not q["known"]:
        return blocked("it's not a quest I know, so it gets none of your items")
    ok, why, fx = c.can({"Ant Pass": 1}, "quest")
    return mk("ants", "quest", "Play the Ant Challenge", {"act": "ants"}, rare=True) if ok else blocked(why, fx)


def item_job(c, q, o, name, t, item, left, blocked, mk):
    group = GROUP.get(item)
    n = left or o.get("need") or 1
    if t == "donate":
        return blocked("it's handed over or donated: do that yourself")
    if item.endswith(" Wax"):
        return blocked("wax changes a beequip for good, so that one is yours to pick")
    if not c.on("useItems"):
        return blocked("quests may not use your items", fix("progress.useItems", "Let quests use my items"))
    if not q["known"]:
        return blocked("it's not a quest I know, so it gets none of your items")
    if not group:
        return blocked(f"{item or 'this item'} isn't something I use by myself")
    if item in ITEMS["eggs"]:
        return blocked("it changes one of your bees: Fix my hive does that", None if c.on("hive") and c.on("jelly") else
                       fix("progress.hive", "Fix my hive"))
    if not c.on(f"use.{group}"):
        return blocked(f"quests may not use {item}", fix(f"progress.use.{group}", f"Allow {item} for quests"))
    ok, why, fx = c.can({item: n}, "quest")
    if not ok:
        have = c.have(item)
        if have is not None and item in crafting.RECIPES and item not in c.never and have < n and c.on("craft", True):
            return craft_job(c, item, n - have, name, "quest")
        return blocked(why, fx)
    if t == "feed":
        bee = lowest_bee(c)
        if not bee:
            return blocked("I need a hive picture to know which bee to feed")
        slot, x = bee
        return mk(f"feed:{item}", "quest", f"Feed {n:,} {item} to your {x['name']} (slot {slot})",
                  {"act": "feed", "item": item, "n": n, "slot": slot, "expect": x["name"]}, rare=item in RARE)
    return mk(f"use:{item}", "quest", f"Use {n:,} {item}", {"act": "use", "item": item, "n": n, "field": c.honey_field()}, rare=item in RARE)


def lowest_bee(c, below=26, ok=lambda slot, bee: True):
    """(slot, bee) with the lowest level, None without a readable one."""
    return min(((int(s), x) for s, x in c.cells.items() if x.get("name") and isinstance(x.get("level"), int) and 1 <= x["level"] < below and ok(s, x)),
               key=lambda b: (b[1]["level"], b[0]), default=None)


def craft_job(c, item, n, why, purpose, needs=(), prog=None):
    """Make n of item, or first the ingredient that's missing (one shared budget: what this branch takes is taken)."""
    n = max(1, min(100, int(n)))
    g = MAKES.get(item, "potions")
    bad = lambda b, f=None: job(f"craft:{item}", "craft", f"Craft {n} {item}", why, None, needs, prog, b, f)
    if not c.on("craft", True):
        return bad("crafting is switched off", fix("progress.craft", "Allow crafting"))
    if not c.on(f"make.{g}", g == "basic"):
        return bad(f"making {item} is switched off", fix(f"progress.make.{g}", f"Allow crafting {item}"))
    cost = {k: v * n for k, v in crafting.RECIPES[item].items()}
    ok, b, f = c.can(cost, purpose if purpose == "gear" else "craft" if purpose != "quest" else "quest")
    ns = list(needs) or [{"name": k, "have": c.have(k), "need": v} for k, v in cost.items()]
    if ok:
        return job(f"craft:{item}", "craft", f"Craft {n} {item}", why, {"act": "craft", "item": item, "n": n}, ns, prog,
                   rare=bool(RARE & {item, *cost}), wait=c.due.get("blender", 0) or 0)
    for k, v in cost.items():
        have = c.have(k)
        if have is not None and have < v and k in crafting.RECIPES and k not in c.never:
            sub = craft_job(c, k, v - have, f"For {item}: {why}", purpose)
            if not sub["blocked"]:
                return sub
    return bad(b, f)


def useful_craft(c):
    """What to make when a quest only says "craft something": Gumdrops (no Royal Jelly), or with plenty of jelly the
    basic you have least of."""
    fits = [i for i in MAKE["basic"][:6] if c.can(crafting.RECIPES[i], "craft")[0]]
    if (c.have("Royal Jelly") or 0) < 1000 and c.can(crafting.RECIPES["Gumdrops"], "craft")[0]:
        return "Gumdrops"
    return min(fits, key=lambda i: c.have(i) or 0, default=None)


def level_job(c, why, to=None):
    """Feed the lowest bee to its next level with plain Treats (and berries above what's kept)."""
    to = number(to or c.on("levelTo", 10), 10, 1, 25)
    lvls, fed = beerules.RULES["levelling"], c.store.get("fed") or {}
    need = lambda x: -(-lvls["bond_to_reach"].get(str(x["level"] + 1), 0) // TREATS_BOND["Treat"])

    def left(slot, x):  # (the hive picture still shows the level from before it was fed)
        f = fed.get(str(slot))
        return need(x) - (f[2] if isinstance(f, list) and f[:2] == [x["name"], x["level"]] else 0)
    bee = lowest_bee(c, to, lambda s, x: left(s, x) > 0)
    if not bee:
        return None
    slot, x = bee
    lv, n = x["level"], left(*bee)
    spare = (c.have("Treat") or 0) - c.reserve("Treat", "hive")
    if not n or "Treat" in c.never or spare <= 0:
        return None
    most = min(n, spare, lvls["caps"].get("max_treats_per_action") or 10 ** 6)
    if most < n * 0.02:
        return None  # a drop in the ocean
    return job(f"level:{slot}", "level", f"Feed {most:,} Treats to your {x['name']} (slot {slot}, level {lv})", why,
               {"act": "feed", "item": "Treat", "n": int(most), "slot": slot, "expect": x["name"], "level": lv},
               [{"name": "Treat", "have": c.have("Treat"), "need": n}])


def unlocked(c, text):
    """Whether what a shop asks for ("discover 4 blue bee types", "10 Ace Badges") is there: True, False, or None = the
    shop will say. The bees are the ones in your hive and the gifted ones you ever had."""
    ok = []
    have = {x.get("name") for x in c.cells.values()} | set(c.acc.get("gifted") or ())
    seen = c.store.get("badges") or {}
    for part in text.split(";"):
        kinds, badges = re.search(r"discover (\d+) (blue|red|white) bee", part, re.I), re.search(r"(\d+) (\w+) badges?", part, re.I)
        goo = re.search(r"goo (\w+) badge", part, re.I)
        tier = lambda w: next((i + 1 for i, t in enumerate(("cadet", "hotshot", "ace", "master", "grandmaster")) if t == w.lower()), None)
        if kinds:
            n = sum(1 for b in have if b in beerules.BEES and str(beerules.BEES[b].get("color") or beerules.BEES[b].get("colour")).lower() == kinds[2].lower())
            ok.append(True if n >= int(kinds[1]) else None if not c.cells else False)
        elif goo and tier(goo[1]):
            ok.append(number((seen.get("goo") or {}).get("tier"), 0, 0, 5) >= tier(goo[1]) if seen.get("goo") else None)
        elif badges and tier(badges[2]):
            ok.append(sum(1 for b in seen.values() if number((b or {}).get("tier"), 0, 0, 5) >= tier(badges[2])) >= int(badges[1]) if seen else None)
        else:
            ok.append(None)
    return False if False in ok else None if None in ok else True


def gear_jobs(c, recs):
    """What Next?'s gear and hive slots, as things to buy (or craft for, or save honey for)."""
    out, saving = [], None  # saving: what you put first on your own path, until it's bought
    unlocks = {g["name"]: g["unlock"] for g in whatnext.knowledge()["gear"] if g.get("unlock")}
    for r in sorted(recs, key=lambda r: r["id"].startswith("slot")):  # (slots last: they look at what happens with the gear)
        sprinkler = SPRINKLERS.get(r["id"]) or SPRINKLERS.get("misc:" + r["id"].split(":", 1)[-1])
        if r.get("ignored") or not (sprinkler or r["cat"] in ("gear", "slots") and r["id"].split(":")[0] in ("gear", "slot")):
            continue
        slot = r["cat"] == "slots" or r["id"].startswith("slot")
        kind, key = ("slot", "slots") if slot else ("gear", "gear")
        name = "Hive Slot" if slot else r["id"].split(":", 1)[1]
        cost = {n["name"]: n["need"] for n in r.get("needs", []) if n.get("need")}
        shop, entry = shop_of(name)
        guess = any("guessed from your progress" in d for d in r.get("details", []))
        need_first = next((d for d in r.get("details", []) if d.startswith("First you need")), "")
        if unlocks.get(name) and unlocked(c, unlocks[name]) is not False:  # (advice always names it, also once you have it)
            left = [x for x in need_first.partition(": ")[2].split(", ") if x and x != unlocks[name]]
            need_first = f"First you need: {', '.join(left)}" if left else ""
        if slot and need_first:
            need_first = slot_waits(c, need_first, cost.get("Honey", 0), out)
        seen = (c.store.get("shop") or {}).get(name, "")
        if not slot and seen in ("Equip", "Equipped"):
            continue  # the shop said you have it
        j = job(r["id"], kind, f"Buy {'a hive slot' if slot else the(name)}", r["why"], None, r.get("needs", []), r.get("progress"),
                goal=True)
        j["score"] = SCORE[kind] - 12 + round(r["prio"] * 0.2)
        big = cost.get("Honey", 0) > 0.25 * (c.honey or 0)
        j["rare"] = big or bool(RARE & set(cost))
        if not c.on(key, not slot):
            j.update(blocked=f"{'buying hive slots' if slot else 'buying gear'} is switched off",
                     fix=fix(f"progress.{key}", "Allow buying hive slots" if slot else "Allow buying gear"))
        elif not cost:
            j["blocked"] = "I don't know its price"
        elif slot and [n for n in c.store.get("open") or () if isinstance(n, int) and n > (c.bees or 0)]:
            j["blocked"] = "the slot you bought last is still empty: it takes a bee first"
        elif need_first:
            j["blocked"] = need_first
        elif entry and (entry.get("bees") or 0) > (c.bees or 0):
            j["blocked"] = f"you need {entry['bees']} bees to get to its shop"
        elif guess and not seen and (c.store.get("looked") or {}).get(shop, 0) > c.now - 12 * 3600:
            j["blocked"] = "I looked in its shop and couldn't tell if you have it: pick your tool and bag in Settings and What Next?"
        elif guess and not seen and c.way(entry):  # the game shows tools, bags and gliders nowhere else
            j.update(id=f"look:{shop}", title=f"Look in the {shop} for what you have", why="Tools, bags and gliders only show there",
                     do={"act": "look", "shop": shop}, rare=False, goal=False, needs=[], progress=None)
        elif guess and not seen:
            j["blocked"] = "I can't see if you have one already: pick your tool and bag in Settings and What Next?"
        elif "Spirit Petal" in cost and name != c.petal_next:
            j["blocked"] = f"your next Spirit Petal goes to {the(c.petal_next)}" if c.petal_next else "your Spirit Petals are kept (your choice)"
        elif saving and not r.get("first") and (cost.get("Honey", 0) > 0.05 * saving[1].get("Honey", 0) or any(
                k != "Honey" and k in saving[1] and (c.have(k) or 0) - n < saving[1][k] for k, n in cost.items())):
            j["blocked"] = f"saving for {the(saving[0])} first (your path)"
        elif not c.way(entry):
            j.update(blocked=c.no_way(entry, shop or "its shop"), short=True)  # (put first, it's still saved for: you buy it)
        else:
            ok, why, fx = c.can(cost, kind)
            if ok:
                j["do"] = {"act": "buy", "shop": shop, "item": name, "cost": cost, "spare": {k: c.spare(k, kind) for k in cost}, **({"set": sprinkler} if sprinkler else {})}
            else:
                rest = {k: v for k, v in cost.items() if k != "Honey"}
                can_rest = c.can(rest, kind)[0]
                missing = [(k, v - (c.have(k) or 0)) for k, v in rest.items() if c.have(k) is not None and c.have(k) < v]
                j.update(blocked=why, fix=fx, short=not fx, honey_only=can_rest and not fx and c.honey is not None and "more honey" in why)
                for k, n in missing:
                    if k in crafting.RECIPES and k not in c.never:
                        s = craft_job(c, k, n, f"For the {name}", "gear")
                        s["score"] += round(r["prio"] * 0.05)
                        out.append(s)
        if r.get("first") and not saving and j.get("short"):
            saving = (name, cost)
        out.append(j)
    return out


def aside(c, id):
    """You skipped it, or it failed and waits."""
    return max((c.store.get("skip") or {}).get(id) or 0, ((c.store.get("fails") or {}).get(id) or {}).get("until") or 0) > c.now


def slot_waits(c, text, price, jobs):
    """The gear the guides want before this slot, without what isn't going to be bought anyway (switched off, over your
    limits, no way there, kept materials, skipped) once your honey covers that too. The Star Amulet always counts."""
    costs, out, held = {g["name"]: g for g in whatnext.knowledge()["gear"]}, [], price
    for n in text.partition(": ")[2].split(", "):
        g = costs.get(n)
        lead = g and next((j for j in jobs if j["kind"] == "gear" and (costs.get(j["id"][5:]) or {}).get("slot") == g["slot"]), None)
        gold = ((g or {}).get("cost") or {}).get("Honey", 0)
        wont = not lead or lead["blocked"] and not lead.get("honey_only") or aside(c, lead["id"]) or lead["rare"] and c.on("rare", "Ask me first") == "Save it for me"
        if g and wont and (c.honey or 0) >= held + gold:
            held += gold
        else:
            out.append(n)
    return f"First you need: {', '.join(out)}" if out else ""


def jelly_job(c, jobs):
    """Buy Royal Jelly, only for something that waits for it (owner, 2026-12-24): a craft, gear, a quest or your bees."""
    short = [(j["score"], c.lacks[j["blocked"]], j["title"]) for j in jobs if j["blocked"] in c.lacks and not aside(c, j["id"])]
    if c.lacks.get("hive", 0) > 0:
        short.append((SCORE["hive"], c.lacks["hive"], "your bees"))
    if not short:
        return []
    if not c.on("buyJelly"):
        for j in jobs:
            if j["blocked"] in c.lacks and not j["fix"]:
                j["fix"] = fix("progress.buyJelly", "Let it buy Royal Jelly")
        return []
    score, n, what = max(short)
    shop, entry = shop_of("Royal Jelly")
    each = entry["items"][0]["most"]
    left = number(c.on("jellyDay", 100), 100, 0, 10 ** 6) - sum(x[1] for x in c.store.get("jellyBought") or () if c.now - x[0] < 86400)
    n = min(n, left, max(1, c.spare("Honey", "jelly") // each))  # (fewer when that's what your honey or limits allow)
    j = job("buy:Royal Jelly", "buy", f"Buy {max(1, n):,} Royal Jelly", f"For: {what}", rare=n * each > 0.25 * (c.honey or 0), goal=True)
    j["score"] = score
    ok, why, fx = c.can({"Honey": max(1, n) * each}, "jelly")
    if left <= 0:
        j.update(blocked="that's the most you let it buy in a day", fix=fix("progress.jellyDay", "Change the most a day"))
    elif (entry.get("bees") or 0) > (c.bees or 0):
        j["blocked"] = f"you need {entry['bees']} bees to get to its shop"
    elif not c.way(entry):
        j["blocked"] = c.no_way(entry, f"the {shop}")
    elif not ok:
        j.update(blocked=why, fix=fx, honey_only=not fx and "more honey" in why)
    else:
        j["do"] = {"act": "buy", "shop": shop, "item": "Royal Jelly", "n": n, "cost": {"Honey": n * each}, "spare": {"Honey": c.spare("Honey", "jelly")}}
    j["needs"] = [{"name": "Honey", "have": c.honey, "need": max(1, n) * each}]
    return [j]


def blender_done(c):
    b = c.store.get("blender")  # what autoplay started
    if not isinstance(b, dict) or not b.get("item") or c.now < b.get("t", 0):
        return []
    return [job("claim:blender", "claim", f"Take the {b['n']} {b['item']} out of the Blender", "It's done",
                {"act": "blender", "item": b["item"], "n": b["n"]})]


def shop_of(name):
    for shop, s in SHOPS["shops"].items():
        if any(i["name"] == name for i in s["items"]):
            return shop, s
    return None, None


def hive_jobs(c, target, ssa, egg):
    """One change to the hive at most, from beerules (its checks come first); star treats and tickets included."""
    allow = set()
    if c.on("hive"):
        allow |= {"hatch"} if c.on("eggsUse") else set()
        allow |= {"royal_jelly"} if c.on("jelly") else set()
    if c.on("gift") or c.on("starEgg") or c.on("starAmulet"):
        allow |= ({"star_jelly", "royal_jelly"} if c.on("jelly") else set()) | ({"gifted_egg", "basic_egg", "hatch"} if c.on("eggsUse") else set())
        allow |= {"star_treat"} if c.on("starTreats") else set()
    if c.on("starEgg") and c.on("eggsUse"):
        allow.add("star_egg")
    tick = {"Star Treat": "starTreat", "Tabby Bee Egg": "tabby", "Cobalt Bee Egg": "cobalt", "Festive Bee Egg": "festive",
            "Photon Bee Egg": "photon", "Crimson Bee Egg": "crimson", "Puppy Bee Egg": "puppy"}
    # (a never-listed egg isn't in `items` below, so it would look like you have none and be bought again and again)
    buys = {k for k, v in tick.items() if c.on(f"ticket.{v}") and k not in c.never and "Ticket" not in c.never}
    if buys:
        allow |= {"buy", "hatch"} if c.on("eggsUse") else {"buy"}
    opened = open_slots(c)
    if opened and c.on("eggsUse"):
        allow.add("hatch")
    if not allow:
        return [], ""
    locks = {int(k): v for k, v in (c.store.get("locks") or {}).items() if v and str(k).isdigit()}
    moved = next((f"slot {k} holds your {c.cells[str(k)]['name']} now, you locked your {v} there" for k, v in locks.items()
                  if isinstance(v, str) and (c.cells.get(str(k)) or {}).get("name") not in (None, v)), None)
    if moved:
        return [], f"{moved}. Lock your bees again in the Hive tab: I change none until then"
    items = {k: v for k, v in c.items.items() if k not in c.never}
    keep = {k: c.reserve(k, "hive") for k in items}
    s = {"bee_total": c.bees, "ssa": ssa, "target": target or {}, "gifted_types": c.acc.get("gifted"), "gifted_ever": c.acc.get("giftedEver"), "locked": set(locks),
         "free": {int(k) for k, x in c.cells.items() if str(k).isdigit() and freed(c.store, k, x.get("name"))},
         "swap": c.swap and c.on("hive"), "swap_mythics": c.swap and c.on("altMythics"), "allow": allow, "reserve": keep, "tickets": buys, "unique": c.on("starAmulet"), "open_slots": opened[:1], "colour": c.acc.get("_colour") or "Mixed"}
    out, why = [], ""
    for _ in range(5):  # one that waits (for you, or put aside) doesn't hold up the rest
        jobs, why = hive_job(c, beerules.choose_action(c.cells, items, c.have("Ticket") if c.items else None, s), buys)
        if not jobs:
            break
        j = jobs[0]
        out.append(j)
        waits = waiting(c, j)
        if not waits:
            break
        do = j["do"] or {}
        if j["kind"] == "ticket":  # (cheaper things don't get the tickets while it's asked)
            s["allow"] = s["allow"] - {"buy"}
        elif do.get("item") in items:
            del items[do["item"]]
        else:
            break
        if waits == "ask" and do.get("slot"):  # it's yours to decide about: nothing else goes there
            s["locked"] = s["locked"] | {do["slot"]}
            s["open_slots"] = [x for x in s["open_slots"] if x != do["slot"]]
    return out, "" if out else why


def swap_job(c, grow):
    """The one big question of an alt: from its honey hive to its own hive (owner, 2026-12-24). Until everything the guides
    ask for is there, the goal with what's missing."""
    if not grow or grow["asked"] or grow["phase"] == "honey":
        return []
    left = [r for r in grow["need"] if not r["ok"]] if grow["phase"] == "early" else []
    for r in grow["need"]:
        key, on, what = {"bees": ("slots", False, "Buy hive slots"), "level": ("level", False, "Level up my bees"), "gear": ("gear", True, "Buy gear"),
                         "ssa": ("starAmulet", False, "Work towards the Star Amulet")}.get(r["key"], ("", True, ""))
        if not r["ok"] and not c.on(key, on):
            r["fix"] = fix(f"progress.{key}", f"Turn on {what}")
        elif r["key"] == "level" and not r["ok"] and (n := re.search(r"level (\d+)", r["text"])) and number(c.on("levelTo", 10), 10, 1, 25) < int(n[1]):
            r["fix"] = fix("progress.levelTo", f"Level them up to {n[1]}")
    alt = next(a for a in whatnext.knowledge()["alts"] if a["id"] == grow["kind"])
    j = job(f"alt:swap:{grow['swap']}", "hive", f"Swap to the {grow['name']} hive", ("Everything the guides ask for first is there. " if grow["phase"] == "ready" else "") +
            "It changes your hive bee by bee: bees the new hive doesn't use go, also gifted ones. The ones you locked stay.",
            {"act": "swap", "swap": grow["swap"]}, rare=True, goal=True, progress=sum(r["ok"] for r in grow["need"]) / max(1, len(grow["need"])))
    j["score"] = 95
    if left:
        j.update(do=None, score=20, why=f"Until then it makes honey with the {grow['early']} hive",
                 blocked="first: " + ", ".join(r["text"] for r in left[:4]) + (f" and {len(left) - 4} more" if len(left) > 4 else ""))
        if [r["key"] for r in left] == ["honey"]:
            want = alt["early"]["rec" if grow["how"] == whatnext.ALT_HOW[1] and "honey" in alt["early"]["rec"] else "min"]["honey"]
            j.update(honey_only=True, needs=[{"name": "Honey", "have": c.honey, "need": want}])
    elif not c.on("hive"):
        j.update(do=None, blocked="Fix my hive is switched off", fix=fix("progress.hive", "Turn on Fix my hive"))
    return [j]


def waiting(c, j):
    """"ask" (a yes is needed), "aside" (blocked, put aside, or saved for you), or "" when it can be done."""
    until = max((c.store.get("skip") or {}).get(j["id"]) or 0, ((c.store.get("fails") or {}).get(j["id"]) or {}).get("until") or 0)
    mode = c.on("rare", "Ask me first")
    if j["blocked"] or until > c.now or j["rare"] and mode == "Save it for me":
        return "aside"
    return "ask" if j["rare"] and mode != "Just do it" and not said_yes(c, j) else ""


def open_slots(c):
    """Where a new bee can go, best guess first: cells without a bee in the row of a slot that was just bought (the game
    doesn't say which one; one that took no egg is in store["noslot"]), or in the 25 every hive starts with."""
    empty = lambda rows: [col * 10 + r + 1 for r in rows for col in range(5) if not (c.cells.get(str(col * 10 + r + 1)) or {}).get("name")]
    rows = {(n - 1) // 5 for n in c.store.get("open") or () if isinstance(n, int) and 1 <= n <= 50 and n > (c.bees or 0)}
    if c.cells and c.bees and c.bees < 25:
        rows |= set(range(5))
    return [n for n in empty(sorted(rows)) if n not in (c.store.get("noslot") or ()) and not (c.store.get("locks") or {}).get(str(n))]


def hive_job(c, a, buys):
    """beerules' action as a job: ([job], "") or ([], why not)."""
    if a["do"] == "none":
        if (a.get("lacks") or {}).get("Royal Jelly") and "Royal Jelly" not in c.never and c.have("Royal Jelly") is not None:
            c.lacks["hive"] = a["lacks"]["Royal Jelly"] + c.reserve("Royal Jelly", "hive") - c.have("Royal Jelly")
        return [], a["why"]
    if a["do"] == "buy":
        if a["item"] not in buys:
            return [], f"next with tickets would be {a['item']}, which is switched off"
        shop, entry = shop_of(a["item"])
        j = job(f"ticket:{a['item']}", "ticket", f"Buy a {a['item']} for {a['tickets']} tickets", a["why"],
                {"act": "buy", "shop": shop, "item": a["item"], "cost": {"Ticket": a["tickets"]},
                 "spare": {"Ticket": c.spare("Ticket", "hive")}}, rare=True,
                needs=[{"name": "Ticket", "have": c.have("Ticket"), "need": a["tickets"]}])
        ok, no, fx = c.can({"Ticket": a["tickets"]}, "hive")
        if not c.way(entry):
            j.update(do=None, blocked=c.no_way(entry, shop or "the Ticket Tent"))
        elif not ok:
            j.update(do=None, blocked=no, fix=fx)
        return [j], ""
    kind = {"star_treat": "gift", "roll": "gift" if c.on("gift") or c.on("starEgg") or c.on("starAmulet") else "hive"}.get(a["do"], "hive")
    title = {"star_treat": f"Give a Star Treat to your {a.get('expect')}", "hatch": f"Hatch a {a.get('item')} in slot {a.get('slot')}" + (f" (replaces your {a['expect']})" if a.get("expect") else ""),
             "roll": f"Use {a.get('item')} on slot {a.get('slot')} ({a.get('expect')})"}[a["do"]]
    if (a.get("max") or 1) > 1:
        title = title.replace("Use ", f"Use up to {a['max']} ", 1)
    old = c.cells.get(str(a.get("slot"))) or {}
    prized = a["do"] != "star_treat" and (old.get("gifted") or (beerules.BEES.get(old.get("name")) or {}).get("rarity") in ("Mythic", "Event"))
    if prized:  # (only when you said that very bee may be swapped, or agreed to the swap to an alt's hive)
        title += ", which is gifted" if old.get("gifted") else ", which is very hard to get back"
    # (the id names the bee and the item: a yes is for exactly this)
    return [job(f"hive:{a['do']}:{a.get('slot')}:{a.get('item')}:{a.get('expect') or 'empty'}", kind, title, a["why"], {"act": a["do"], **a},
                rare=bool(prized and not a.get("swap")) or a.get("item") in RARE or str(a.get("item")).endswith("Egg") and a["item"] not in ("Basic Egg", "Silver Egg"))], ""


def badge_list(c):
    """The Badges page: what the menu said last time, your queue, and how each would be worked on."""
    seen, queue, out = c.store.get("badges") or {}, c.store.get("queue") or {}, []
    for b in sorted(BADGES["badges"], key=lambda b: b.get("menu_order") or 99):
        s = seen.get(b["key"]) or {}
        tier = number(s.get("tier"), 0, 0, 5)
        do, can, why = b["do"], True, ""
        if do["type"] == "gather":
            f = do.get("field") or (c.colour_field(do["colour"]) if do.get("colour") else c.honey_field())
            text = f"Gather in {f}"
            if not c.field_ok(f):
                can, why = False, f"{f} needs {optimize.zone_bees(f)} bees" if optimize.zone_bees(f) > (c.bees or 0) else f"no route to {f}"
        else:
            text = {"quest": "Finish quests", "playtime": "Counts while you play", "mob": "Fight mobs", "goo": "Goo from Gumdrops",
                    "token": "Collect tokens"}.get(do["type"], "Needs you")
            if do["type"] in ("manual", "goo"):
                can, why = False, do.get("why") or "goo comes from Gumdrops, which I only use for quests"
        need = s.get("need") or (b["need"][tier] if tier < 5 else None)
        most = 5 - tier
        out.append({"key": b["key"], "name": b["name"], "group": b["group"], "tier": tier, "have": s.get("have"), "need": need,
                    "unit": b.get("unit") or b.get("counts") or "", "bonus": b["bonus"], "seen": bool(s),
                    "reward": (b["rewards"][tier] or {}).get("Ticket") if tier < 5 and isinstance(b["rewards"][tier], dict) else None,
                    "queued": max(0, min(most, number(queue.get(b["key"]), 0, 0, 5))), "do": text, "can": can and most > 0,
                    "why": why or ("already at the best" if most == 0 else ""), "field": f if do["type"] == "gather" else None})
    return out


def badge_jobs(c, badges):
    if not c.on("badges", True):
        return []
    order = list(c.store.get("queue") or {})
    out = []
    for b in sorted((b for b in badges if b["queued"]), key=lambda b: order.index(b["key"])):
        p = b["have"] / b["need"] if b["have"] is not None and b["need"] else None
        j = job(f"badge:{b['key']}", "badge", f"{b['name']} Badge: {b['do'].lower() if b['do'] else ''}", f"Queued: {b['queued']} more level{'s' * (b['queued'] > 1)}",
                {"act": "gather", "field": b["field"]} if b["field"] and b["can"] else None,
                [{"name": b["unit"] or b["name"], "have": b["have"], "need": b["need"]}], p, "" if b["can"] else b["why"])
        if b["can"] and not b["field"]:
            j["passive"] = "it goes up while the other jobs are done"
        out.append(j)
    for i, j in enumerate(out):
        j["score"] -= i
    return out


def star_egg(c, at):
    """The Star Egg card: how far every type below Mythic is gifted, and where the next egg comes from."""
    need = beerules.NEEDED
    here = {x["name"] for x in c.cells.values() if x.get("gifted") and x.get("name")}
    stars = set(c.acc.get("gifted") or ())
    missing = [n for n in need if n not in here or (stars and n not in stars)]
    coming, have = questbook.coming("Star Egg", at)[:3], c.have("Star Egg")
    n = len(need) - len(missing)
    if not c.cells:
        text = "Take a snapshot with the hive picture first."
    elif not missing:
        text = "Every type below Mythic is gifted: a Star Egg hatches a gifted Mythic now."
    else:
        text = f"{n} of {len(need)} types gifted. A Star Egg only hatches a gifted Mythic when all of them are, so it's saved until then."
    return {"have": have, "owned": n, "total": len(need), "missing": missing, "coming": coming, "text": text}


STARS = [(i["name"], int(i["needs"][0].split()[0]), i["cost"]["Honey"]) for i in SHOPS["shops"]["Star Hall"]["items"]]


def gifted_kinds(c):
    """The gifted kinds you have ever had (that's what the Star Hall counts) and the ones left, with the Star Amulet they
    lead to. store["gifts"] is the log: {kind: when it was first seen}, 0 = you had it before the log began."""
    menu = c.acc.get("gifted")
    here = {x["name"] for x in c.cells.values() if x.get("gifted_card") is True and x.get("name") in beerules.BEES}
    known = {n for n in [*(menu or ()), *(c.acc.get("giftedEver") or ()), *(c.store.get("gifts") or {})] if n in beerules.BEES} | here
    first = "gifts" not in c.store
    log = c.store.setdefault("gifts", {})
    if not isinstance(log, dict):
        log = c.store["gifts"] = {}
    new = sorted(known - set(log))
    if menu is not None or here:
        log.update({n: 0 if first else c.now for n in new})
    elif first:
        c.store.pop("gifts")  # nothing read yet: don't call everything new later
    n, order = len(known), lambda k: (beerules.RARITIES.index(beerules.rarity(k)), k)
    mine = (star_amulet(c) or {}).get("name")
    rank = next((i for i, s in enumerate(STARS) if mine and mine.startswith(s[0].split()[0])), -1)
    nxt = next(((s, need - n) for s, need, _ in STARS if need > n), None)
    return {"have": [{"name": k, "rarity": beerules.rarity(k), "here": k in here, "since": log.get(k) or None} for k in sorted(known, key=order)],
            "need": [{"name": k, "rarity": beerules.rarity(k)} for k in sorted(set(beerules.BEES) - known, key=order)],
            "n": n, "new": [] if first else new, "amulet": mine, "rank": rank,
            "tiers": [{"name": s, "need": need, "cost": cost, "open": n >= need, "yours": i == rank} for i, (s, need, cost) in enumerate(STARS)],
            "next": {"name": nxt[0], "left": nxt[1]} if nxt else None}


def star_amulet(c):
    """Your Star Amulet {"name", "stats", "passives"}: the one it rolled itself when that's newer than the snapshot."""
    own, age = c.store.get("star"), snapshot_age(c.acc, c.now)
    if isinstance(own, dict) and own.get("name") and (age is None or own.get("t", 0) > c.now - age):
        return own
    return next((e for e in c.acc.get("amulets") or () if isinstance(e, dict) and "Star Amulet" in str(e.get("name"))), None)


def star_quality(c, colour):
    """How good your Star Amulet's roll is for your hive, 0-1 (None: not known), and what it misses. As What Next? judges it."""
    a = star_amulet(c)
    if not a or not isinstance(a.get("stats"), list) or not a["stats"]:
        return None, []
    score, notes = optimize.score_amulet(a["name"], a["stats"], a.get("passives") or [], colour)
    spec = optimize.IDEAL.get(colour, optimize.IDEAL["Mixed"]).get("Star Amulet", {})
    best = len(spec.get("stats", [])) * 0.9 + (optimize.SECOND_PASSIVE if spec.get("passive_good") else 0)
    return (max(0.0, min(1.0, score / best)) if best else None), [n for n in notes if "MISSING" in n]


def amulet_job(c, kinds, colour):
    """Roll a Star Amulet when it's time: a better kind than yours that its price is small change for, or (Diamond and
    Supreme) better stats. The guides: no honey for the low ones on the way to the Supreme, so they have to be cheap for you."""
    if not c.on("starAmulet"):
        return []
    if c.acc.get("gifted") is None:
        return [job("amulet:?", "amulet", "Roll a Star Amulet", "", blocked="your gifted kinds aren't read yet: take a new snapshot")]
    best = max((i for i, t in enumerate(kinds["tiers"]) if t["open"]), default=None)
    nxt, rank = kinds["next"], kinds["rank"]
    goal = next((t for i, t in enumerate(kinds["tiers"]) if i > rank and not t["open"]), None)
    ahead = [job(f"amulet:{goal['name']}", "amulet", f"Get a {goal['name']}", "More kinds of gifted bee open better Star Amulets",
                 needs=[{"name": "Gifted kinds", "have": kinds["n"], "need": goal["need"]}], progress=kinds["n"] / goal["need"],
                 blocked=f"{goal['need'] - kinds['n']} more gifted kinds needed")] if goal else []
    if best is None or best < rank:
        return ahead
    name, _, price = STARS[best]
    top = name.startswith("Supreme")
    better, share = best > rank, price / c.honey if c.honey else 1
    if better:
        why = f"You have {kinds['n']} gifted kinds: enough for it" + (f" (yours is a {kinds['amulet']})" if kinds["amulet"] else "")
        most = 0.5 if top else 0.02
    else:
        q, missing = star_quality(c, colour)
        if c.on("starRolls", "Better stats too") != "Better stats too" or best < 3 or q is None or q >= 0.8 and not missing:
            return ahead
        why = f"Yours has {q:.0%} of the best roll for a {colour} hive" + (": " + ", ".join(m.replace("MISSING ", "no ") for m in missing[:2]) if missing else "")
        most = 0.1 if top else 0.02
    j = job(f"amulet:{name}{'' if better else ':again'}", "amulet", f"Roll a {name}" + ("" if better else " again for better stats"), why,
            needs=[{"name": "Honey", "have": c.honey, "need": price}], rare=price >= 1e9 or share > 0.01)
    entry = SHOPS["shops"]["Star Hall"]
    ok, no, fx = c.can({"Honey": price}, "amulet")
    today = sum(1 for t in c.store.get("starRolls") or () if isinstance(t, (int, float)) and 0 <= c.now - t < 86400)
    if today >= number(c.on("starMax", 3), 3, 0, 50):
        j.update(blocked=f"rolled {today} times in the last day, which is your most", fix=fix("progress.starMax", "Change the most rolls a day"))
    elif nxt and nxt["left"] <= 2 and share > 0.002:
        j["blocked"] = f"only {nxt['left']} more gifted kind{'s' * (nxt['left'] > 1)} to the {nxt['name']}: waiting for that one"
    elif not ok:
        j.update(blocked=no, fix=fx, honey_only=top and better and not fx and c.honey is not None)
    elif share > most:
        j.update(blocked=f"{short(price)} is {share:.0%} of your honey: waiting until it's under {most:.0%}", honey_only=top and better)
    elif not c.way(entry):
        j["blocked"] = c.no_way(entry, "the Star Hall").replace("buy", "roll")
    else:
        j["do"] = {"act": "amulet", "item": name, "cost": {"Honey": price}, "colour": colour}
    return [j]


def contradictions(c, link):
    """Settings that work against each other, said in plain words."""
    w, on = [], c.on
    work = ("quests", "gear", "craft", "badges")
    if not any(on(k, True) for k in work) and not any(on(k) for k in ("beesmas", "slots", "hive", "gift", "starEgg", "starAmulet", "level")):
        w.append("Everything to work on is switched off, so it only gathers honey.")
    if on("quests", True) and not any(on(f"giver.{g}", g != "roboBear") for g in GIVERS):
        w.append("Quests are on, but every quest giver is switched off.")
    if on("useItems") and not any(on(f"use.{g}") for g in ITEMS):
        w.append("Quests may use your items, but every kind of item is switched off.")
    if on("starEgg") and not any(on(k) for k in ("jelly", "eggsUse", "starTreats")):
        w.append("Working towards a Star Egg needs Royal Jelly, eggs or Star Treats, and all three are switched off: it will only save the egg.")
    if on("starEgg") and not on("eggsUse") and any(on(k) for k in ("jelly", "starTreats")):
        w.append("Eggs are switched off on the Hive tab, so your Star Egg is saved but never hatched.")
    if any(on(f"ticket.{t}") for t in ("tabby", "cobalt", "festive", "photon", "crimson", "puppy")) and not on("eggsUse"):
        w.append("Tickets may buy event bee eggs, but eggs are switched off on the Hive tab: they stay in your bag.")
    if on("ticket.starTreat") and not (on("starTreats") and (on("gift") or on("starEgg") or on("starAmulet"))):
        w.append("Tickets may buy Star Treats, but none is bought until Star Treats and Gift my bees are on in the Hive tab.")
    if (c.bees or 25) < 25 and not on("eggsUse"):
        w.append("You have empty hive slots: allow eggs on the Hive tab to fill them.")
    if not on("quests", True) and any(isinstance(v, dict) and v.get("enabled") for v in (c.set.get("quests") or {}).values()):
        w.append("Quests are switched off here, so nobody does the quests you ticked in the Quests tab.")
    if on("starAmulet") and not any(on(k) for k in ("jelly", "eggsUse", "starTreats")):
        w.append("More gifted kinds for the Star Amulet need Royal Jelly, eggs or Star Treats, and all three are switched off: it only rolls what your kinds allow already.")
    if on("hive") and not on("jelly") and not on("eggsUse"):
        w.append("Fix my hive is on, but it may use neither Royal Jelly nor eggs, so it can't change anything.")
    if c.swap and not on("hive"):
        w.append("This alt has started its swap, but Fix my hive is off: nothing gets changed.")
    elif c.swap and on("hive") and not on("altMythics"):
        w.append("Mythics your alt hive doesn't use are kept, and most Mythics that come out of jelly are the wrong one. Turn on 'Alt: roll over other Mythics' if they may go.")
    if on("gift") and not any(on(k) for k in ("jelly", "eggsUse", "starTreats")):
        w.append("Gift my bees is on, but Royal Jelly, eggs and Star Treats are all switched off under it, so it can't gift any.")
    locks = [k for k, v in (c.store.get("locks") or {}).items() if v]
    if (on("hive") or on("gift")) and c.cells and len(locks) >= sum(1 for x in c.cells.values() if x.get("name")):
        w.append("Every bee is locked, so the hive can't change.")
    if on("craft", True) and not any(on(f"make.{g}", g == "basic") for g in MAKE):
        w.append("Crafting is on, but every kind of craft is switched off.")
    if on("useLink") and not (link or {}).get("on"):
        w.append("The link is switched on here, but not in the Discord tab: working alone.")
    elif on("useLink") and not (link or {}).get("ready"):
        w.append("The link isn't filled in yet: working alone.")
    if c.keepHoney and c.honey is not None and c.keepHoney > c.honey and (on("gear", True) or on("slots")):
        w.append(f"You keep {short(c.keepHoney)} honey and have {short(c.honey)}: nothing gets bought until you have more.")
    if c.maxSpend is not None and c.maxSpend is not False and c.maxSlot and c.maxSlot > c.maxSpend and on("slots"):
        w.append(f"A hive slot may cost {short(c.maxSlot)}, but no purchase may cost more than {short(c.maxSpend)}: the lower one counts.")
    if on("level") and number(on("levelTo", 10), 10, 1, 25) <= min((x["level"] for x in c.cells.values() if isinstance(x.get("level"), int)), default=0):
        w.append(f"Every bee is already level {number(on('levelTo', 10), 10, 1, 25)} or more: nothing to level.")
    return w


def snapshot_age(acc, now):
    try:
        return now - time.mktime(time.strptime(acc.get("time", ""), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError, OverflowError):
        return None


# ------------------------------------------------------------------ the plan
def plan(settings, acc, cells, store, honey=None, now=None, due=None, link=None, live=None, running=False):
    """The whole Auto Progress page (the PLAN of research/notes/progress/spec.md), and for the macro each job's "do".
    live: (quests, titles) from a log read just now, else the snapshot's. due: seconds until timers are ready."""
    now = now or time.time()
    lk = {"on": False, "ready": False, "why": "", **(link or {})}
    empty = {"ready": False, "why": "", "account": "", "age": "", "honey": honey, "tickets": None, "bees": None, "stage": "",
             "running": running, "jobs": [], "asks": [], "badges": [], "hive": [], "quests": [], "items": [], "warnings": [],
             "starEgg": {"have": None, "owned": 0, "total": len(beerules.NEEDED), "missing": [], "coming": [], "text": ""},
             "kinds": {"have": [], "need": [], "n": 0, "new": [], "amulet": None, "rank": -1, "tiers": [], "next": None},
             "petals": {"have": None, "next": None, "plan": [], "coming": [], "text": ""},
             "path": path_of(settings if isinstance(settings, dict) else {}, store or {})[3],
             "log": (store or {}).get("log", [])[-200:], "link": lk}
    if not isinstance(acc, dict) or not acc.get("items") or not acc.get("beeTotal"):
        return {**empty, "why": "Take a full Player Snapshot first: Auto Progress works from what you have."}
    settings = settings if isinstance(settings, dict) else {}
    c = Ctx(settings, acc, cells, store, honey, now, due)
    age = snapshot_age(acc, now)
    if age is None or age > 24 * 3600:
        c.warn.append("Your Player Snapshot is " + ("of an unknown age" if age is None else f"{age / 3600:.0f} hours old" if age < 48 * 3600 else f"{age / 86400:.0f} days old") + ": take a new one for better choices.")
    log, titles = live or (acc.get("quests") or {}, acc.get("questTitles") or {})
    quests = [questbook.understand(k, titles.get(k), o) for k, o in log.items() if k in questbook.NAMES or k.startswith(questbook.BEESMAS)]
    at = {q["giver"]: q["n"] for q in quests if q["n"] and q["giver"] in questbook.LIB and questbook.LIB[q["giver"]]["quests"]
          and not (q["quest"] or {}).get("pool")}
    for k, n in at.items():
        store.setdefault("questN", {})[k] = n
    c.wanted = questbook.wanted({k: n for k, n in at.items() if c.on(f"giver.{k}", True)}) if c.on("quests", True) else {}
    advice, alt, mine, path = path_of(settings, store)
    acc = dict(acc, bought=bought(acc, store), beeTotal=c.bees)  # (c.bees: None if it can't be right)
    K = whatnext.knowledge()
    try:
        alt, grow = whatnext.alt_now(K, advice, acc, cells or {}, c.honey)
    except Exception as e:  # (as below)
        c.warn.append(f"Your alt's plan failed ({type(e).__name__})")
        grow = None
    c.field = mine.get("field") or next((f for f in (alt or {}).get("fields", ()) if c.field_ok(f)), "")
    c.swap = bool(grow and grow["phase"] == "alt" and store.get("altHive") == grow["swap"])
    try:
        w = whatnext.recommend(acc, cells or {}, advice, c.honey, None, [f"{k}:{g}" for g in mine.get("skip", ()) for k in ("gear", "misc")])
    except Exception as e:  # an odd snapshot must not stop quests and gathering
        c.warn.append(f"The gear advice failed ({type(e).__name__}): only quests, badges and honey for now")
        w = {"items": [], "stage": {"name": ""}, "hive": "Mixed", "target": None}
    try:
        c.owned = set(whatnext.owned_gear(K, dict(acc, **whatnext.unseen(advice)), w["hive"]))
        ssa = bool(whatnext._has_ssa(acc))
        t = whatnext.pick_target(K, dict(acc, _hiveTarget=advice["whatnext"].get("hiveTarget")), cells or {}, w["hive"], alt)
        own = mine.get("bees") if not grow else None  # (an alt's own mix is the hive it swaps to: path_of)
        target = own or dict((t or {}).get("bees") or {})
        path["target"] = "your own mix" if own else (t or {}).get("name", "")
        first = first_gear(mine, c.owned, dict(acc, items=c.items), c.honey)
        w["items"] = first + [r for r in w["items"] if r["id"] not in {x["id"] for x in first}]
    except Exception:
        ssa, target = None, {}
    c.petal_first = [g for g in mine.get("first", ()) if g in PETALS and g not in c.owned]
    petal = petals(c, at, alt, mine.get("skip", ()))
    c.petal_next = petal["next"]
    if c.petal_next and c.have("Spirit Petal") and not any(r["id"] == f"gear:{c.petal_next}" for r in w["items"]):  # (the wand is on no blue ladder)
        w["items"] += [dict(r, first=False, prio=60, why="The best use of your Spirit Petal")
                       for r in first_gear({"first": [c.petal_next]}, c.owned, dict(acc, items=c.items), c.honey)]
    path["colour"] = w["hive"]
    acc = c.acc = dict(acc, _colour=w["hive"])
    jobs = quest_jobs(c, quests, bool(live)) + gear_jobs(c, w["items"]) + blender_done(c)
    hive, hive_why = hive_jobs(c, target, ssa, None)
    jobs += hive + swap_job(c, grow)
    path["grow"] = grow
    if c.on("level") and not any(j["kind"] == "level" for j in jobs):
        lj = level_job(c, "Level up your bees")
        jobs += [lj] if lj else []
    kinds = gifted_kinds(c)
    jobs += amulet_job(c, kinds, w["hive"])
    badges = badge_list(c)
    jobs += badge_jobs(c, badges)
    jobs += jelly_job(c, jobs)
    jobs.append(honey_job(c, jobs))
    jobs = settle(c, merge(jobs))
    touched = {n["name"] for j in jobs for n in j["needs"]} | set(c.keep) | c.never | set(c.wanted)
    for q in quests:
        nxt = questbook.after(q["giver"], q["n"]) if not (q["quest"] or {}).get("pool") else None
        g = (nxt or {}).get("gate") or {}
        q["after"] = {"title": nxt["name"], "needs": "; ".join(o["text"] for o in nxt["objs"][:4])
                      + (f" (needs {nxt['min_bees']} bees)" if (nxt.get("min_bees") or 0) > (c.bees or 0) else "")} if nxt else None
        q["objs"] = [{"text": o["text"], "have": o["have"], "need": o["need"], "done": o["done"], "how": o.get("how", ""),
                      "blocked": o.get("blocked", "")} for o in q["objs"]]
        q.pop("quest", None)
    stage = w["stage"]["name"]
    return {**empty, "ready": True, "account": acc.get("user") or "", "age": age_text(age), "honey": c.honey, "tickets": c.have("Ticket"),
            "bees": c.bees, "stage": stage, "jobs": [j for j in jobs if j["state"] != "ask"], "asks": [j for j in jobs if j["state"] == "ask"],
            "badges": badges, "hive": hive_view(c, target), "starEgg": star_egg(c, at), "kinds": kinds, "petals": petal, "path": path, "quests": quests,
            "items": [{"name": n, "have": c.have(n), "keep": c.keep.get(n), "never": n in c.never} for n in sorted(touched) if n in c.items or n in c.never or n in c.keep],
            "warnings": contradictions(c, lk) + c.warn + ([f"Hive: {hive_why}"] if hive_why and any(c.on(k) for k in ("hive", "gift", "starEgg", "starAmulet")) else [])}


def age_text(s):
    if s is None:
        return "unknown"
    return "just now" if s < 90 else f"{s / 60:.0f} min ago" if s < 5400 else f"{s / 3600:.0f} hours ago" if s < 172800 else f"{s / 86400:.0f} days ago"


def honey_job(c, jobs):
    goal = max((j for j in jobs if j.get("honey_only")), key=lambda j: j["score"], default=None)
    f = c.honey_field()
    j = job("honey", "honey", f"Gather honey in {f}", f"Saving for: {goal['title'].removeprefix('Buy ')}" if goal else "Nothing better to do right now",
            {"act": "gather", "field": f})
    if goal:
        n = next((x for x in goal["needs"] if x["name"] == "Honey"), None)
        if n and n.get("need"):
            j["needs"], j["progress"] = [n], min(1.0, (n.get("have") or 0) / n["need"])
    return j


def merge(jobs):
    """The same field, mob or craft for several reasons is one job with all of them; each extra reason counts a little."""
    out = {}
    for j in jobs:
        o = out.get(j["id"])
        if not o:
            out[j["id"]] = j
        elif o["blocked"] and not j["blocked"]:
            out[j["id"]] = j
        elif not j["blocked"] or o["blocked"]:
            if j["why"] not in o["why"]:
                o["why"] += " · " + j["why"]
            o["needs"] += [n for n in j["needs"] if n not in o["needs"]]
            o["score"] = max(o["score"], j["score"]) + 2
            if o["kind"] == "badge" or j["kind"] == "honey":
                o["score"] = max(o["score"], j["score"])
            if (o.get("do") or {}).get("act") == "craft" and (j.get("do") or {}).get("act") == "craft":
                n = max(o["do"]["n"], j["do"]["n"])
                o["do"]["n"], o["title"] = n, f"Craft {n} {o['do']['item']}"
    # a badge or honey trip in a field a quest wants anyway goes along with the quest's
    fields = {(j["do"] or {}).get("field"): j for j in out.values() if j["kind"] == "quest" and not j["blocked"] and (j["do"] or {}).get("act") == "gather"}
    for j in list(out.values()):
        o = fields.get((j["do"] or {}).get("field"))
        if j["kind"] == "badge" and o and not j["blocked"]:
            o["score"] += 3
            o["why"] += f" · {j['title'].split(':')[0]}"
    return list(out.values())


def size(j):
    """How much a job spends, so that a yes for a little isn't one for a lot."""
    do = j["do"] or {}
    return do.get("n") or do.get("max") or sum(v for v in (do.get("cost") or {}).values() if isinstance(v, (int, float))) or 1


def said_yes(c, j):
    """A yes counts once, for two days, and for no more than what was asked. (answers: {id: [when, size]})"""
    a = (c.store.get("answers") or {}).get(j["id"])
    return isinstance(a, list) and len(a) == 2 and all(isinstance(x, (int, float)) for x in a) and 0 <= c.now - a[0] < YES_LASTS and size(j) <= a[1]


def settle(c, jobs):
    """States and order: what's pinned, skipped, put aside after failing, waiting for a timer, needs a yes, or can't be done."""
    age = snapshot_age(c.acc, c.now)
    unsure = any(isinstance(t, (int, float)) and (age is None or t > c.now - age) for t in (c.store.get("pressed") or {}).values())
    skip, pins, fails = (c.store.get(k) or d for k, d in (("skip", {}), ("pin", []), ("fails", {})))
    mode = c.on("rare", "Ask me first")
    for j in jobs:
        j["pinned"] = j["id"] in pins
        j["score"] += 1000 if j["pinned"] else 0
        until = max(skip.get(j["id"]) or 0, (fails.get(j["id"]) or {}).get("until") or 0)
        if j["blocked"]:
            j.update(state="blocked", **({"skipped": "you"} if (skip.get(j["id"]) or 0) > c.now else {}))
        elif unsure and (j["do"] or {}).get("act") == "buy":
            j.update(state="blocked", blocked="I pressed Buy in a shop and it didn't show if that worked: waiting for a new look at your Inventory")
        elif until > c.now:
            why = "you put it aside" if (skip.get(j["id"]) or 0) >= until else fails[j["id"]].get("why") or "it didn't work"
            left = (until - c.now) / 60
            j.update(state="blocked", blocked=f"{why}: again in {left / 60:.0f} h" if left > 90 else f"{why}: again in {max(1, round(left))} min",
                     skipped="you" if (skip.get(j["id"]) or 0) >= until else "failed")
        elif j["rare"] and mode == "Save it for me" and (j["do"] or {}).get("act") != "swap":  # (that one only you can say yes to)
            j.update(state="blocked", blocked="ready, and saved for you to do", fix=fix("progress.rare", "Change what happens with rare things"))
        elif j["rare"] and mode != "Just do it" and not said_yes(c, j):
            j["state"] = "ask"
        elif j.get("wait", 0) > 0:
            j.update(state="later", why=j["why"] + f" · ready in {max(1, round(j['wait'] / 60))} min")
        else:
            j["state"] = "ready"
    order = sorted(jobs, key=lambda j: ({"ready": 0, "later": 1, "ask": 2, "blocked": 3}[j["state"]], -j["score"]))
    ready = [j for j in order if j["state"] == "ready" and j["do"]]
    for i, j in enumerate(ready):
        j["state"] = "now" if i == 0 else "next" if i < 6 else "later"
    for j in order:
        if j["state"] == "ready":  # comes along by itself: planters, a badge for playtime
            j.update(state="later", why=j["why"] + (f" · {j['passive']}" if j.get("passive") else ""))
        if not j["fix"]:
            j["fix"] = None
    return order


def freed(store, slot, name):
    """You said this very bee may be swapped, whatever it is (another bee in that slot is protected again)."""
    return bool(name) and (store.get("free") or {}).get(str(slot)) == name and not (store.get("locks") or {}).get(str(slot))


def hive_view(c, target):
    locks, out = c.store.get("locks") or {}, []
    bees = {int(k): x for k, x in c.cells.items() if str(k).isdigit() and x.get("name") in beerules.BEES and isinstance(x.get("gifted"), bool)}
    rules = {"locked": (), "free": {k for k, x in bees.items() if freed(c.store, k, x["name"])}, "target": target or {}, "gifted_types": c.acc.get("gifted"),
             "swap": c.swap and c.on("hive"), "swap_mythics": c.swap and c.on("altMythics")}
    for s in sorted((int(k) for k in c.cells if str(k).isdigit())):
        x = c.cells[str(s)] if str(s) in c.cells else c.cells[s]
        n = x.get("name")
        b = beerules.BEES.get(n) or {}
        auto = (beerules.protected(s, bees, rules) or "") if s in bees else "it wasn't read right" if n else ""
        out.append({"slot": s, "name": n, "level": x.get("level"), "gifted": bool(x.get("gifted")), "rarity": b.get("rarity", ""),
                    "locked": bool(locks.get(str(s))), "free": freed(c.store, s, n), "auto": auto})
    return out


def now_job(p):
    return next((j for j in p["jobs"] if j["state"] == "now"), None)
