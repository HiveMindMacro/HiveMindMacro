"""Auto Progress: the one next thing to do to the hive, or nothing and why.
Rules and numbers: hivemind/data/bee_rules.json. Nothing here touches the game.
Its checks: python -m tools.bee_rules_check

choose_action(cells, items, tickets, settings) -> {"do", "why", ...}
  cells     hive.json: {slot: {"name", "level", "gifted", "mutation", "beequip"} or {"empty": True}}
  items     the snapshot's Inventory: {name: count, None = not read}; a name that isn't there = you have 0
  tickets   a number, None = not read
  settings  bee_total (Bees menu, required), ssa (True/False, required from 45 bees), target ({bee: count},
            whatnext.pick_target), gifted_types (Bees menu stars), locked (slots), open_slots (bought and empty),
            (a Star Egg needs a fresh gifted_types: gifted.json keeps the old star of a row it missed this time)
            unique (more gifted kinds for the Star Amulet: from 25 bees, sure ones only until 45),
            free (slots you said may be swapped, whatever sits there: no automatic protection),
            swap (you agreed to swap to an alt's hive: gifted bees it doesn't use may go, and any kind it wants is rolled
            for, not only Mythics), swap_mythics (so may Mythics it doesn't use),
            colour, rbc (a challenge is running), allow (what it may do: ALLOW), reserve ({item: keep}),
            replace_gifted_dupes (needs "gifted_card": True on cells whose own card showed the star)
  do        star_treat, hatch, buy, roll, treats, none. "expect" is the bee that must still be in "slot": open its
            card and check right before acting. A lock keeps Star Treats away too (the page says it's left alone); plain Treats still level it."""
import json
import math
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
RULES = json.loads((DATA / "bee_rules.json").read_text(encoding="utf-8"))
KNOW = json.loads((DATA / "progression.json").read_text(encoding="utf-8"))
BEES, ODDS = RULES["bees"], RULES["odds"]
RANK = ("Common", "Rare", "Epic", "Legendary", "Mythic")
RARITIES = (*RANK, "Event")
NEEDED = RULES["star_egg"]["types_needed"]
ALLOW = {"star_treat", "hatch", "star_egg", "buy", "gifted_egg", "royal_jelly", "star_jelly", "basic_egg", "treats"}


def rarity(name):
    return BEES[name]["rarity"]


def new_type_chance(missing):
    """How often one gifted roll (Star Jelly, or a Royal Jelly that came out gifted) is a type you still miss."""
    size = Counter(b["rarity"] for b in BEES.values())
    return sum(ODDS.get(rarity(n), 0) / size[rarity(n)] for n in missing)  # Common: no jelly gives it


def protected(slot, bees, s):
    """Why the bee in this slot must stay (the first never_replace rule that fits), or None. Only your own lock and gifted,
    Mythic and event bees (owner, 2026-12-25): a mutation or beequip doesn't keep a bee."""
    c = bees[slot]
    if slot in s.get("free", ()) and slot not in s["locked"]:
        return None
    name, same = c["name"], [b for b in bees.values() if b["name"] == c["name"]]
    stars = sum(b.get("gifted_card") is True for b in same)
    facts = {"locked": slot in s["locked"],
             "rarity": rarity(name), "gifted": c["gifted"],
             "spare_gifted": bool(s.get("replace_gifted_dupes")) and c.get("gifted_card") is True and stars > 1,
             "type_gifted": name in (s.get("gifted_types") or ()) and not any(b["gifted"] for b in same)}
    lifted = {"gifted", "maybe_gifted"} | ({"mythic"} if s.get("swap_mythics") else set()) if extra(name, len(same), s) else ()
    return next((r["rule"] for r in RULES["never_replace"] if r["id"] not in lifted and all(facts[k] == v for k, v in r["test"].items())), None)


def extra(name, have, s):
    """In a swap to an alt's hive: more of these than that hive uses."""
    return bool(s.get("swap")) and have > (s.get("target") or {}).get(name, 0)


def pick_victim(bees, s, rarities=RANK[:4], spare_only=False, reuse=None):
    """The least useful slot that may be replaced, or None. reuse: a type that may go even if it's the last one
    (the hatcher's own slot: its Basic Bee is rolled over again). The only one of a kind the hive needs is never picked: that's a step back.
    A bee you let go (free) has no shield, but the plain ones still go first."""
    have = Counter(b["name"] for b in bees.values())
    rarities = (*rarities, "Mythic") if s.get("swap") and s.get("swap_mythics") else rarities
    out = []
    for slot, c in bees.items():
        n = c["name"]
        over = have[n] > s["target"].get(n, 0)
        free = slot in s.get("free", ()) and slot not in s["locked"]
        if n != reuse and have[n] == 1 and n in s["target"] or not (free or rarity(n) in rarities) or spare_only and not over:
            continue
        if not protected(slot, bees, s):
            special = c["gifted"] or rarity(n) in ("Mythic", "Event")
            out.append((n != reuse, free and special, not over, RARITIES.index(rarity(n)), KNOW["bee_value"].get(n, 2), -have[n], bool(c["gifted"]), slot))
    return min(out)[-1] if out else None


def choose_action(cells, items, tickets, settings):
    s = {"allow": ALLOW, "colour": "Blue", "open_slots": (), "reserve": {}, **settings}
    s["locked"], s["free"] = ({int(x) for x in s.get(k) or ()} for k in ("locked", "free"))
    s["target"] = s.get("target") or {}
    keep = {x["item"]: x["reserve"] or 0 for x in RULES["save"]} | s["reserve"]
    skipped, unread, lacks = [], set(), {}  # lacks: what it would do more with, {item: how many it takes to start}

    def none(why):
        return {"do": "none", "why": "; ".join(dict.fromkeys([why] + skipped)), "lacks": lacks}

    def spare(item):
        """How many you may use; an unread or impossible count is 0, and says so."""
        n = items.get(item, 0) if items else None
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= RULES["sane_max"].get(item, 1e12):
            skipped.append(f"{item} count not read" if n is None else f"{item} count looks misread ({n})")
            unread.add(item)
            return 0
        return max(0, n - keep.get(item, 0))

    def on_slot(do, slot, why, **more):
        if do != "star_treat" and slot in bees and slot not in s["free"] and extra(bees[slot]["name"], names[bees[slot]["name"]], s):
            more["swap"] = True  # (you agreed to all of them at once)
        return {"do": do, "slot": slot, "expect": bees[slot]["name"] if slot in bees else None, "why": why, **more}

    # 1. Is the hive picture whole? If not, nothing else can be trusted.
    if not cells:
        return none("no hive picture yet")
    bees = {int(k): c for k, c in cells.items() if not c.get("empty")}
    bad = sorted(k for k, c in bees.items() if c.get("name") not in BEES or not isinstance(c.get("gifted"), bool))
    if bad:
        return none(f"slots not read: {', '.join(map(str, bad))}. Make a new hive picture")
    total, ssa = s.get("bee_total"), s.get("ssa")
    if total != len(bees):
        return none(f"the hive picture has {len(bees)} bees, the Bees menu says {total if total is not None else '?'}")
    if ssa is None and total >= 45:
        return none("not known if you own a Supreme Star Amulet")
    stage = next(x for x in RULES["stages"] if x["bees_min"] <= total <= x["bees_max"]
                 and x.get("ssa", bool(ssa)) == bool(ssa))
    names = Counter(c["name"] for c in bees.values())
    in_hive = {c["name"] for c in bees.values() if c["gifted"]}
    menu = s.get("gifted_types")
    missing = [n for n in NEEDED if n not in in_hive or (menu is not None and n not in menu)]

    # 2. Star Treat: event bees and mythics in the guide's order. Keeps the bee, so RBC doesn't matter.
    order = KNOW["gift_order"].get(s["colour"]) or KNOW["gift_order"]["Mixed"]
    rank = {n: i for i, n in enumerate(order)}
    ungifted = sorted((rank.get(c["name"], 99), k) for k, c in bees.items()
                      if not c["gifted"] and c["name"] not in (menu or ()) and k not in s["locked"]
                      and (rarity(c["name"]) == "Event" or rarity(c["name"]) == "Mythic" and c["name"] in rank))
    if ungifted and "star_treat" in s["allow"] and spare("Star Treat"):
        k = ungifted[0][1]
        return on_slot("star_treat", k, f"gifts your {bees[k]['name']}: {BEES[bees[k]['name']]['bonus']}", item="Star Treat")
    if s.get("rbc"):
        return none("a Robo Bear Challenge is running: hatching or jelly would end it")

    # 3. An open slot: a new bee costs you nothing.
    free = next((k for k in sorted(map(int, s["open_slots"])) if k not in bees), None)
    if free and "hatch" in s["allow"]:
        egg = next((e for e in ("Gold Egg", "Silver Egg", "Basic Egg") if spare(e)), None)
        if egg:
            return on_slot("hatch", free, "fills an open slot", item=egg)
        skipped.append(f"slot {free} is open but there's no egg to spare")

    # 4. Star Egg: only when it has to be a mythic.
    if "star_egg" in s["allow"] and spare("Star Egg"):
        k = pick_victim(bees, s)
        if menu is None:
            skipped.append("Star Egg saved: read the Bees menu's stars first")
        elif missing:
            skipped.append(f"Star Egg saved: {len(missing)} types not gifted in the hive ({', '.join(missing[:3])}...)")
        elif unsure := [n for n in NEEDED if not any(c["name"] == n and c.get("gifted_card", c["gifted"]) for c in bees.values())]:
            skipped.append(f"Star Egg saved: no {unsure[0]} in your hive showed Gifted on its own card")
        elif k:
            return on_slot("hatch", k, "all 29 types below mythic are gifted: a gifted mythic", item="Star Egg")
        else:
            skipped.append("Star Egg ready, but no slot may be replaced")

    # 5. Tickets, strictly in order: too few for the next thing means save, not buy a cheaper one.
    place = free or pick_victim(bees, s)
    if "buy" in s["allow"] and total >= 25:
        known = isinstance(tickets, int) and tickets >= 0 and bool(items)
        if not known:
            skipped.append("tickets or Inventory not read")
        for t in RULES["ticket_order"] if known else ():
            what, bee = t["what"], t["what"].removesuffix(" Egg")
            if s.get("tickets") is not None and what not in s["tickets"]:
                continue  # not one of the things tickets may buy
            if what == "Star Treat":
                wanted = bool(ungifted) and "star_treat" in s["allow"] and items.get(what, 0) == 0
            else:  # its jelly in the Inventory (even 0 = in use) means you own the bee
                wanted = (bee not in names and f"{bee} Jelly" not in items and (not ssa or bee in s["target"])
                          and not (t.get("after_gifts") and ungifted))
            if not wanted:
                continue
            if what != "Star Treat":
                if not place:
                    skipped.append(f"no slot to put a {bee} in")
                    continue
                if spare(what) and "hatch" not in s["allow"]:
                    skipped.append(f"you have a {what}: allow eggs to hatch it")
                    continue
                if spare(what):
                    return on_slot("hatch", place, f"you have its egg: {t['why']}", item=what)
                if what in unread:  # you may have the egg already
                    break
            if tickets >= t["cost"] + keep.get("Ticket", 0):
                return {"do": "buy", "item": what, "tickets": t["cost"], "why": t["why"],
                        "slot": None if what == "Star Treat" else place,
                        "expect": None if what == "Star Treat" else bees.get(place, {}).get("name")}
            skipped.append(f"saving tickets for {what} ({tickets}/{t['cost']})")
            break

    # 6. Gifted types you still miss (45+ bees, before the SSA): sure eggs first, then jelly.
    goal, limit = stage["roll_until"], stage["max_jelly_per_slot"]
    if s.get("swap"):
        goal, stage = "Mythic", {**stage, "victims": RANK[:4], "spare_only": True}
    sure = goal != "gifted" and s.get("unique") and total >= 25  # (only what surely gives a gifted one, then rule 7)
    if sure:  # kinds you had before count for the Star Amulet, even if they aren't in the hive now
        missing = [n for n in NEEDED if n not in in_hive and n not in (menu or ()) and n not in (s.get("gifted_ever") or ())] if menu is not None else []
    if (goal == "gifted" or sure) and missing and not (k := pick_victim(bees, s)):
        skipped.append("no slot may be replaced")
    elif (goal == "gifted" or sure) and missing:
        if "gifted_egg" in s["allow"]:
            left = {rarity(n) for n in missing}
            for egg in [f"Gifted {n} Egg" for n in missing] + [f"Gifted {e} Egg" for e, r in (
                    ("Silver", "Rare"), ("Gold", "Epic"), ("Diamond", "Legendary")) if r in left]:
                if spare(egg):
                    return on_slot("hatch", k, "a gifted type you may still miss", item=egg)
        p, stop = new_type_chance(missing), {"gifted": missing, "any": "Mythic"}
        for item, per, enough in (("Star Jelly", p, 1), ("Royal Jelly", p * ODDS["gifted"], limit)):
            if sure and item == "Royal Jelly":
                break
            n = spare(item) if p and item.lower().replace(" ", "_") in s["allow"] else 0
            if n >= enough and (item == "Royal Jelly" or n * per >= 1):
                return on_slot("roll", k, f"{len(missing)} gifted types missing, 1 in {1 / per:,.0f} each", item=item,
                               max=min(n, limit), stop_at=stop)
        if not sure and "Basic Bee" in missing and "basic_egg" in s["allow"] and spare("Basic Egg") >= 10:
            k = pick_victim(bees, s, reuse="Basic Bee")
            if bees[k]["name"] == "Basic Bee" and not ("royal_jelly" in s["allow"] and spare("Royal Jelly")):
                return none("a Basic Egg can't go on a Basic Bee: it takes a Royal Jelly first")
            if bees[k]["name"] == "Basic Bee":
                return on_slot("roll", k, "a Basic Egg can't go on a Basic Bee, so a Royal Jelly first", item="Royal Jelly", max=1)
            return on_slot("hatch", k, "gifted Basic Bee, 1 in 287 eggs", item="Basic Egg", stop_at={"gifted": ["Basic Bee"]})
        if not sure:
            skipped.append(f"{len(missing)} gifted types missing, not enough jelly ({limit} to start)")
            if p and "royal_jelly" in s["allow"]:
                lacks["Royal Jelly"] = limit
    # 7. Better bees for the hive you're building.
    if goal != "gifted" and "royal_jelly" in s["allow"]:
        short = [n for n, w in s["target"].items() if names[n] < w and rarity(n) in RANK[1 if s.get("swap") else RANK.index(goal):]]
        soon = s.get("swap") and new_type_chance([n for n in short if rarity(n) != "Mythic"])
        if soon:  # (its Rare to Legendary kinds first: 3 times the average is enough 95% of the time)
            limit = min(limit, math.ceil(3 / soon))
        k = pick_victim(bees, s, stage["victims"], stage["spare_only"]) if short else None
        if not s["target"]:
            skipped.append("no hive to aim for")
        elif short and not k:
            skipped.append("no slot may be replaced")
        elif k and (n := spare("Royal Jelly")) >= limit:
            return on_slot("roll", k, f"the new hive still needs {', '.join(short[:3])}" + ("..." if len(short) > 3 else "") if s.get("swap")
                           else f"{goal} or better for the hive you're building", item="Royal Jelly", max=min(n, limit),
                           stop_at={"wanted": short, **({} if s.get("swap") else {"rarity": goal})})
        elif k:
            skipped.append(f"not enough Royal Jelly to roll until {'a bee it needs' if soon else goal} ({limit:,} to start)")
            lacks["Royal Jelly"] = limit

    # 8. Treats: the lowest bee first, one level at a time.
    # ponytail: strictly even; whatnext.LEVEL_ORDER has the guide's "Diamonds one level ahead" for 50 bees
    if stage["level_target"] and "treats" in s["allow"]:
        low = min(((c["level"], k) for k, c in bees.items() if isinstance(c.get("level"), int)
                   and 1 <= c["level"] < stage["level_target"]), default=None)
        if low:
            lv = RULES["levelling"]
            need = -(-lv["bond_to_reach"][str(low[0] + 1)] // lv["bond_per_treat"]["Treat"])
            if (n := spare("Treat")) >= need:
                return on_slot("treats", low[1], f"level {low[0]} to {low[0] + 1}", item="Treat",
                               max=min(need, lv["caps"]["max_treats_per_action"]))
            skipped.append(f"level {low[0] + 1} needs {need:,} Treats, {n:,} to spare")
    return none("nothing to do")
