"""What Next? tab: ranked advice from your Player Snapshot (items, gear, amulets, quests), hive picture (each bee,
level, gifted) and your honey, using the progression knowledge in data/progression.json (from the owner's guides,
YouTube guides and the BSS wiki: see its "sources"). Advice only: it never uses an item. Some recommendations carry
settings the GUI can change for you after showing them and asking.

Each recommendation: {id, cat, title, why, prio 0-100, now (you can do it right now), progress 0-1 or None,
progressText, needs [{name, have, need}], details [str], source, settings [{key, label, value}], children [...]}."""
import json
import re
from pathlib import Path

from . import optimize

DATA = Path(__file__).resolve().parent / "data"
CATS = [{"id": "do", "name": "Do now", "color": "#8fcf7a"}, {"id": "gear", "name": "Gear", "color": "#ffb627"},
        {"id": "amulets", "name": "Amulets", "color": "#c58cff"}, {"id": "hive", "name": "Hive bees", "color": "#7cc4f0"},
        {"id": "gifting", "name": "Gifting & levels", "color": "#ff8fb1"},
        {"id": "slots", "name": "Hive slots", "color": "#f2c14e"}, {"id": "quests", "name": "Quests", "color": "#5fd3c4"},
        {"id": "craft", "name": "Crafting", "color": "#e8a06a"}, {"id": "misc", "name": "Misc", "color": "#a3b1c2"}]


def knowledge():
    return json.loads((DATA / "progression.json").read_text(encoding="utf-8"))


def _n(v):
    """Inventory counts: a number, or None when the snapshot couldn't read it."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def short(n):
    if n is None:
        return "?"
    for d, s in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= d:
            return f"{n / d:.2f}".rstrip("0").rstrip(".") + s
    return f"{n:g}"


_RATE = [None]  # honey per hour from your last macro session (set by recommend), for "how long" estimates
_IGN = [set()]  # ids you chose to ignore (per profile; set by recommend)


def _eta(honey_short):
    rate = _RATE[0]
    if not rate or honey_short <= 0:
        return ""
    h = honey_short / rate
    when = f"{h * 60:.0f} min" if h < 1 else f"{h:.1f} h" if h < 48 else f"{h / 24:.1f} days"
    return f" (~{when} of macroing at {short(rate)}/h)"


def needs_for(cost, items, honey):
    """cost {"Honey": n, "<item>": n} -> (needs list, progress 0-1, all met, text). Unread counts don't count as
    met, and show as '?'; an item that isn't in a read Inventory at all is one you have 0 of."""
    needs, parts, met = [], [], True
    for name, need in (cost or {}).items():
        have = honey if name == "Honey" else _n(items.get(name, 0 if items else None))
        needs.append({"name": name, "have": have, "need": need})
        parts.append(1.0 if not need else min(1.0, (have or 0) / need))
        met = met and have is not None and have >= need
    prog = sum(parts) / len(parts) if parts else 1.0
    short_of = [f"{short(n['need'] - (n['have'] or 0))} {n['name']}" for n in needs
                if n["have"] is not None and n["have"] < n["need"]]
    unknown = [n["name"] for n in needs if n["have"] is None]
    hs = next((n["need"] - (n["have"] or 0) for n in needs if n["name"] == "Honey" and n["have"] is not None), 0)
    text = ("Ready to buy" if met else ("Short: " + ", ".join(short_of) + _eta(hs) if short_of else "")
            + (("; " if short_of else "") + "not read: " + ", ".join(unknown) if unknown else ""))
    return needs, prog, met, text


def _item(id, cat, title, why, prio, **kw):
    d = {"id": id, "cat": cat, "title": title, "why": why, "prio": max(1, min(100, round(prio))), "now": False,
         "progress": None, "progressText": "", "needs": [], "details": [], "source": "", "settings": [],
         "children": []}
    d.update(kw)
    return d


# ---------------------------------------------------------------------------------------------------------------
# Who you are: stage, hive colour, alt kind


def stage_of(K, acc, owned):
    """First stage whose 'until' you haven't reached (bees, or owning gear)."""
    bees = acc.get("beeTotal") or 0
    for st in K["stages"]:
        u = st.get("until", {})
        if u.get("bees") and bees < u["bees"]:
            return st
        if u.get("gear") and not any(g in owned for g in u["gear"]):
            return st
    return K["stages"][-1]


def owned_gear(K, acc, hive):
    """Gear names you have: what the snapshot saw (gear circles, Inventory items, planters incl. ones out in
    fields, your harvester setting), plus everything below it on each ladder (the shop sells them in order)."""
    seen = {e.get("name", "") for e in acc.get("gear", []) + acc.get("equipment", []) + acc.get("amulets", [])
            if isinstance(e, dict)}
    seen |= {k for k, v in (acc.get("items") or {}).items() if v}
    seen |= {k for k, v in (acc.get("planters") or {}).items() if v}
    seen |= set(acc.get("_planters", ())) | set(acc.get("bought") or ())  # (bought: by Auto Progress, autoplay.got)
    for k in ("_harvester", "_glider", "_bag"):
        if acc.get(k):
            seen.add(acc[k])
    owned = set(seen)
    for ladders in K["gear_ladders"].values():
        for slot, ladder in ladders.items():
            if slot == "Planter":
                continue  # planters aren't bought in order
            top = max((i for i, g in enumerate(ladder) if g in seen), default=-1)
            owned |= set(ladder[:top + 1])
    return owned


def unseen(settings):
    """The gear the game shows nowhere, from the settings."""
    s, wn = settings.get("settings") or {}, settings.get("whatnext") or {}
    return {"_harvester": s.get("harvester"), "_glider": s.get("glider"), "_bag": wn.get("bag")}


def _guess_unseen(K, ladders, owned, stage):
    """The snapshot can't see your tool, bag or glider (only gear circles show): assume the ones from stages you're
    past. Returns {slot: [guessed names]}."""
    order = [s["id"] for s in K["stages"]]
    past = order.index(stage["id"])
    # how far along each unseen ladder a player of this stage is (Porcelain gear by mid game, Coconut by endgame)
    upto = {"Tool": [0, 7, 8, 8, 9], "Bag": [0, 6, 7, 7, 8], "Glider": [0, 1, 1, 1, 1]}
    out = {}
    for slot in K.get("unseen_slots", []):
        lad = ladders.get(slot) or []
        if not lad or any(g in owned for g in lad):
            continue
        n = min(len(lad), upto.get(slot, [0] * 5)[past])
        if n:
            out[slot] = lad[:n]
    return out


def gear_recs(K, acc, hive, honey, owned, stage, alt):
    costs = {g["name"]: g for g in K.get("gear", [])}
    items = {**(acc.get("planters") or {}), **(acc.get("items") or {})}
    ladders = dict(K["gear_ladders"].get(hive) or K["gear_ladders"]["Mixed"])
    if alt and alt.get("gear_ladders"):
        ladders.update(alt["gear_ladders"])
    guessed, sure = _guess_unseen(K, ladders, owned, stage), owned
    owned = owned | {g for lst in guessed.values() for g in lst}
    bees = acc.get("beeTotal") or 0
    out = []

    def rec(name, slot, kids=(), guess=False):
        g = costs.get(name, {})
        cost = dict(g.get("cost") or {})
        needs, prog, met, text = needs_for(cost, items, honey)
        req = [r for r in g.get("requires", []) if r not in owned and "(for passive)" not in r]
        passive = [r.replace(" (for passive)", "") for r in g.get("requires", []) if "(for passive)" in r]
        if g.get("bees", 0) > bees:
            req.append(f"{g['bees']} bees (you have {bees})")
        if g.get("unlock"):
            req.append(g["unlock"])
        base = K.get("gear_prio", {}).get(name, K.get("slot_prio", {}).get(slot, 50))
        prio = base * (0.75 + 0.25 * prog) * (0.7 if req else 1)
        details = ([f"First you need: {', '.join(req)}"] if req else []) + list(g.get("stats", []))[:9] + (
            [f"Its passive needs: {', '.join(passive)}"] if passive else [])
        if guess:
            details.insert(0, f"The snapshot can't see your {slot.lower()}: this is guessed from your progress. "
                              "Ignore it if you already have it.")
            prio *= 0.8
        if g.get("shop"):
            details.append(f"Where: {g['shop']}")
        return _item(f"gear:{name}", "gear", f"{slot}: {name}", K.get("gear_why", {}).get(name)
                     or f"Next {slot.lower()} for a {hive.lower()} hive", prio,
                     now=met and not req and bool(cost), progress=prog if cost else None,
                     progressText=text if cost else "price not known", needs=needs, details=details,
                     source="BSS wiki (costs); order from the guides", children=list(kids))

    for slot, ladder in ladders.items():
        if slot == "Planter":  # each planter on its own; the two best you don't have
            for name in [p for p in ladder if p not in owned and f"gear:{p}" not in _IGN[0]][:2]:
                out.append(rec(name, slot))
            out += [rec(p, slot) for p in ladder if p not in owned and f"gear:{p}" in _IGN[0]]
            continue
        top = max((i for i, g in enumerate(ladder) if g in owned), default=-1)
        if top < 0 and slot != "Guard":  # yours isn't on this ladder (Honeycomb Belt): start at what costs as much
            price = lambda n: (costs.get(n, {}).get("cost") or {}).get("Honey", 0)
            worth = max((price(n) for n in owned if costs.get(n, {}).get("slot") == slot.lower()), default=0)
            top = next((i for i, n in enumerate(ladder) if price(n) >= worth), len(ladder)) - 1
        for n in ladder[:top + 1]:  # an alt's swap can ask for one below your best (Hasty Guard next to a Bomber Guard)
            if n in (alt or {}).get("need", ()) and n not in sure and f"gear:{n}" not in _IGN[0]:
                out.append(rec(n, slot, guess=slot in guessed))
        steps = [n for n in ladder[top + 1:] if f"gear:{n}" not in _IGN[0]]  # an ignored step: the next one leads
        out += [rec(n, slot) for n in ladder[top + 1:] if f"gear:{n}" in _IGN[0]]
        if not steps:
            continue
        later = [rec(n, slot) for n in steps[1:4]]
        for k in later:
            k["prio"] = round(k["prio"] * 0.6)
        out.append(rec(steps[0], slot, later, guess=slot in guessed))
    return out


def slot_first(K, acc, honey, slot, price, owned, ladders):
    """What the guides get before this hive slot (progression.json "slot_gates"), only gear this hive uses. A thing that
    waits for something honey can't buy doesn't hold the slots up once your honey covers both; the Star Amulet always does."""
    costs, items, out, held = {g["name"]: g for g in K.get("gear", [])}, acc.get("items") or {}, [], 0
    price_of = lambda n: (costs.get(n, {}).get("cost") or {}).get("Honey", 0)
    better = lambda n: any(costs[o]["slot"] == costs[n]["slot"] and price_of(o) >= price_of(n) for o in owned if o in costs)  # (a Honeycomb Belt)
    for row in K.get("slot_gates", []):
        if slot < row["from"]:
            break
        for n in row["gear"]:
            if n in owned or better(n) or f"gear:{n}" in _IGN[0] or not any(n in lad for lad in ladders.values()):
                continue
            g = costs.get(n, {})
            cost = dict(g.get("cost") or {})
            gold = cost.pop("Honey", 0)
            stuck = not needs_for(cost, items, honey)[2] or (g.get("bees") or 0) > slot - 1 or g.get("unlock") or [
                r for r in g.get("requires", []) if r not in owned and "(for passive)" not in r]
            if stuck and (honey or 0) >= held + gold + price:
                held += gold
            else:
                out.append(n)
        if row.get("ssa") and not _has_ssa(acc):
            out.insert(0, "Supreme Star Amulet")
    return out


SLOT_WHEN = ("When the guides say so", "As soon as I can pay")


def slot_recs(K, acc, honey, owned=(), ladders=None, alt=None, when=SLOT_WHEN[0]):
    bees = acc.get("beeTotal")
    if bees is None or bees >= 50:  # None: not read, so the next slot isn't known
        return []
    costs = {s["slot"]: s for s in K.get("hive_slots", [])}
    nxt = bees + 1

    def cost_of(s):
        c = costs.get(s, {})
        return {k: v for k, v in (("Honey", c.get("honey")), ("Ticket", c.get("tickets"))) if v}

    needs, prog, met, text = needs_for(cost_of(nxt), acc.get("items") or {}, honey)
    # More bees = more of everything, and new zones open at 5/10/15/25/35 bees: early slots come first.
    prio = 92 if bees < 25 else 82 if bees < 35 else 70
    if (costs.get(nxt, {}).get("honey") or 0) > 250e6:
        prio -= 15  # guides: from ~200-250M a slot, gear comes first again
    zones = [z for z in (5, 10, 15, 25, 35) if z > bees]
    why = f"Slot {nxt} of 50: every bee adds pollen and conversion" + (
        f"; {zones[0]} bees opens the {zones[0]} Bee Zone" if zones else "")
    kids = []
    for s in range(nxt + 1, min(51, nxt + 4)):
        n, p, _, t = needs_for(cost_of(s), acc.get("items") or {}, honey)
        kids.append(_item(f"slot:{s}", "slots", f"Slot {s}", "", prio * 0.5, progress=p if cost_of(s) else None,
                          progressText=t if cost_of(s) else "", needs=n))
    details = ["The guides' order: Beekeeper's Boots, Mask and Mondo Belt Bag before slot 26; Porcelain Dipper before 34; "
               "Porcelain Port-O-Hive and Bubble Mask before 36; Diamond Mask and Petal Belt before 41; a Supreme Star "
               "Amulet and the Coconut Canister before 46."]
    first = []
    if when != SLOT_WHEN[1] and bees >= 25:
        first = slot_first(K, acc, honey, nxt, costs.get(nxt, {}).get("honey") or 0, owned, ladders or {})
        if (alt or {}).get("slots_to", 50) < nxt:
            first = [f"the {alt['name']} hive itself (this kind swaps at {alt['slots_to']} bees)"]
    if first:
        details.insert(0, f"First you need: {', '.join(first)}")
        prio *= 0.7
    return [_item(f"slot:{nxt}", "slots", f"Buy hive slot {nxt}", why, prio, now=met and not first,
                  progress=prog if cost_of(nxt) else None,
                  progressText=text if cost_of(nxt) else "price not known", needs=needs, children=kids,
                  details=details, source="BSS wiki (Hive Slots), Early-game Guide 101")]


def _avg_level(cells):
    lv = [c.get("level") or 0 for c in (cells or {}).values() if c.get("name")]
    return sum(lv) / len(lv) if lv else 0


def _has_ssa(acc):
    return any("Supreme Star" in e.get("name", "") for e in acc.get("amulets", []) if isinstance(e, dict))


ALT_HOW = ("Early blue first, then swap", "Early blue first, swap later", "Alt hive right away", "Keep the honey hive")


def alt_now(K, settings, acc, cells, honey, alt=None):
    """(the kind of alt you are right now, what the page shows about it). Every guide lets an alt make honey first with an
    early blue hive, and swap to its own hive once the bees, amulet, gear and honey are there (each alt's "early" in
    progression.json). Until then this gives a stand-in: a blue honey hive that also buys what the swap asks for.
    whatnext.altSwapped: the swap you agreed to (grow["swap"]: the kind, with your own mix a yes counts for that mix only);
    altReady: grow["ready"] of the last time it was ready (spending the honey doesn't undo that); altSkip: gear you never want."""
    wn = settings.get("whatnext") if isinstance(settings.get("whatnext"), dict) else {}
    alt = alt or wn.get("_alt") or (next((a for a in K.get("alts", []) if a["id"] == wn.get("altType")), None) if wn.get("alt") else None)
    e = (alt or {}).get("early")
    if not e or wn.get("hiveTarget"):  # (a hive you chose yourself is built as it is)
        return alt, None
    how = (settings.get("progress") or {}).get("altHive")
    how = how if how in ALT_HOW else ALT_HOW[0]
    blue, own, wants = K["gear_ladders"]["Blue"], alt.get("gear_ladders") or {}, {**e["min"], **(e["rec"] if how == ALT_HOW[1] else {})}
    need, ladders = set(wants.get("gear", ())) - set(wn.get("altSkip") or ()), {}
    swap = alt.get("swap") or alt["id"]
    for slot, names in blue.items():
        names = [n for n in names if n in need] if slot == "Planter" else own.get(slot, names) if need & set(own.get(slot, ())) - set(names) else names
        ladders[slot] = [n for n in names if n in need or n not in e["skip_gear"]]
    grows = {"id": alt["id"], "name": alt["name"], "hive_colour": "Blue", "gear_ladders": ladders, "fields": [e["field"]], "growing": True, "need": sorted(need),
             "last": e["last"] if how != ALT_HOW[3] else None, **({"slots_to": e["slots_to"]} if e.get("slots_to") and how == ALT_HOW[0] else {})}
    have, levels = {}, [c.get("level") or 0 for c in (cells or {}).values() if c.get("name")]
    for c in (cells or {}).values():
        have[c.get("name")] = have.get(c.get("name"), 0) + 1
    fits = lambda t: sum(min(have.get(b, 0), n) for b, n in t["bees"].items())
    main, most = max(alt["hive"]["bees"].items(), key=lambda x: x[1])
    early = pick_target(K, dict(acc, _hiveTarget=None), cells, "Blue", grows)
    owned = owned_gear(K, dict(acc, _planters=_my_planters(acc), **{k: v for k, v in unseen(settings).items() if v}), "Blue")
    ssa = [a for a in acc.get("amulets") or [] if isinstance(a, dict) and "Supreme Star" in a.get("name", "")]
    bees, rows = acc.get("beeTotal"), []

    def row(key, text, ok, now=""):
        rows.append({"key": key, "text": text, "ok": bool(ok), "now": now})
    row("bees", f"{wants['bees']} bees", (bees or 0) >= wants["bees"], str(bees or "not read"))
    if wants.get("lowest_level"):
        row("level", f"Every bee at level {wants['lowest_level']}", levels and min(levels) >= wants["lowest_level"], f"lowest is {min(levels)}" if levels else "no hive picture")
    else:
        avg = sum(levels) / len(levels) if levels else 0
        row("level", f"Bees at level {wants['level']} on average", avg >= wants["level"], f"{int(avg * 10) / 10:g}" if levels else "no hive picture")
    if wants.get("ssa"):
        row("ssa", "Supreme Star Amulet", ssa)
    for p in wants.get("passive", ()):
        row("ssa", f"{p} on that amulet", any(p in (a.get("passives") or ()) for a in ssa))
    for g in wants.get("gear", ()):
        if g in need:
            row("gear", g, g in owned)
    row("honey", f"{short(wants['honey'])} honey saved up" + (" (my own estimate: no guide says how much)" if e.get("honey_guess") else ""),
        honey is not None and honey >= wants["honey"], "not read" if honey is None else short(honey))
    grow = {"kind": alt["id"], "name": alt["name"], "how": how, "early": (early or {}).get("name", ""), "need": rows, "source": e["source"], "asked": False,
            "swap": swap, "ready": f"{swap}|{how}"}
    if how == ALT_HOW[3]:
        return grows, {**grow, "phase": "honey", "need": []}
    if wn.get("altSwapped") == swap:
        return alt, {**grow, "phase": "alt", "asked": True, "swapped": True}
    if how == ALT_HOW[2] or have.get(main, 0) * 2 >= most and fits(alt["hive"]) > max(map(fits, K["hive_targets"]["Blue"])):
        return alt, {**grow, "phase": "alt"}  # (it's mostly that hive already)
    if all(r["ok"] for r in rows) or wn.get("altReady") in (True, grow["ready"]):
        return grows if wn.get("altAsk") else alt, {**grow, "phase": "ready"}
    return grows, {**grow, "phase": "early"}


def _my_planters(acc):
    """Every planter you own, also the ones out in the fields; the plain type too: the Planter of Plenty is on the ladder
    under that name."""
    try:
        from . import planters
        return {n for p in planters.owned_types(acc) if p for n in (p, planters.item_name(p))}
    except Exception:
        return set()


def pick_target(K, acc, cells, hive, alt):
    """The hive to compare with: the one you chose (What Next? › Hive to aim for), else your alt kind's, else the
    latest your colour and progress reach. Builds marked "manual" (they need a balloon blessing or alts the
    snapshot can't see) are only used when you choose them."""
    chosen = acc.get("_hiveTarget")
    if chosen:
        for lst in K["hive_targets"].values():
            for t in lst:
                if t["name"] == chosen:
                    return t
    if alt and alt.get("hive"):
        return alt["hive"]
    ssa, bees, lvl = _has_ssa(acc), acc.get("beeTotal") or 0, _avg_level(cells)
    pick = None
    for t in K["hive_targets"].get(hive) or K["hive_targets"]["Mixed"]:
        if t.get("manual"):
            continue
        w = t.get("when", {})
        if bees >= w.get("bees_min", 0) and (not w.get("ssa") or ssa) and lvl >= w.get("level_min", 0):
            pick = t
        if alt and alt.get("last") == t["name"]:  # an alt's honey hive doesn't go further: it will be swapped
            break
    return pick


def _group(names, most=3):
    """['Tadpole Bee', 'Tadpole Bee', 'Looker Bee'] -> '2 Tadpole Bees and Looker Bee'."""
    from collections import Counter
    parts = [f"{n} {b}s" if n > 1 else b for b, n in Counter(names).most_common()]
    more = len(parts) - most
    return " and ".join(parts[:most]) + (f" and {more} other kind{'s' if more > 1 else ''}" if more > 0 else "")


def hive_recs(K, acc, cells, hive, alt):
    """Your hive next to the guides' hive for your colour and stage (or alt kind): one comparison item, then
    one item per bee type to add, each saying which of your bees it replaces."""
    if not cells:
        return [_item("hive:picture", "hive", "Make a hive picture",
                      "Hive and leveling advice needs it (Misc › Hive picture)", 55, now=True, glyph="hive",
                      details=["It reads every bee's type, level and gifted star."])]
    tgt = pick_target(K, acc, cells, hive, alt)
    if not tgt:
        return []
    want = dict(tgt.get("bees", {}))
    have = {}
    for c in cells.values():
        if c.get("name"):
            have[c["name"]] = have.get(c["name"], 0) + 1
    keep = K.get("keep_ok", {})
    value = K.get("bee_value", {})
    out = []
    short_of = {b: n - have.get(b, 0) for b, n in want.items() if have.get(b, 0) < n}
    extra = {b: n - want.get(b, 0) for b, n in have.items() if n > want.get(b, 0)}
    spare = sorted((b for b in extra if b not in keep), key=lambda b: value.get(b, 2))  # least useful first
    spare += [b for b in extra if b in keep]
    rank = list(want)
    rows = [{"bee": b, "want": want.get(b, 0), "have": have.get(b, 0), "keep": keep.get(b, "")}
            for b in rank + sorted(b for b in have if b not in want)]
    rows.sort(key=lambda r: r["want"] == r["have"])  # the changes first, then the bees that already match
    diff = sum(short_of.values())
    out.append(_item("hive:compare", "hive", f"Your hive vs the {tgt['name']} hive",
                     f"{diff} bee{'s' if diff != 1 else ''} to change" if diff else "Your hive matches it",
                     70 if diff else 20, progress=1 - diff / 50, progressText=f"{50 - diff}/50 match",
                     compare={"kind": "hive", "name": tgt["name"], "rows": rows}, glyph="hive",
                     details=tgt.get("notes", []), source=tgt.get("source", "")))
    gives = {}
    for b in short_of:  # the guides' own swaps first (Exhausted for Shocked...), then the least useful spare bee
        pref = K.get("swaps", {}).get(b)
        while extra.get(pref, 0) > 0 and len(gives.setdefault(b, [])) < short_of[b]:
            gives[b].append(pref)
            extra[pref] -= 1
    for b in sorted(short_of, key=rank.index):
        g = gives.setdefault(b, [])
        while len(g) < short_of[b]:
            w = next((w for w in spare if extra.get(w, 0) > 0), None)
            if not w:
                break
            g.append(w)
            extra[w] -= 1
    out[0]["compare"]["cells"] = {k: {"name": c.get("name"), "gifted": bool(c.get("gifted")), "level": c.get("level")}
                                  for k, c in cells.items() if c.get("name")}
    out[0]["compare"]["gives"] = {b: list(g) for b, g in gives.items() if g}
    # why each bee is added, swapped out or kept (shown when you click a bee in the hive pictures)
    bees_info = K.get("bees", {})
    why = {}
    for b in set(have) | set(want):
        info = bees_info.get(b, {}).get("why", "")
        if b in short_of:
            why[b] = f"Add: the {tgt['name']} hive runs {want[b]}, you have {have.get(b, 0)}." + (f" {info}" if info else "")
        elif b in extra or have.get(b, 0) > want.get(b, 0):
            takers = ", ".join(a for a, g in gives.items() if b in g)
            head = f"Swap out for {takers}" if takers else "Not in this hive"
            if b in keep:  # the guide says it's fine to keep: an optional swap
                why[b] = f"{head} (optional). {keep[b]}."
            elif any(K.get("swaps", {}).get(a) == b for a in gives if b in gives[a]):
                why[b] = f"{head}: the guide's own swap for this hive." + (f" What it does: {info}." if info else "")
            else:
                why[b] = f"{head}: it adds less to a {hive.lower()} hive than {takers or 'the bees this hive runs'}." +                     (f" What it does: {info}." if info else "")
        else:
            why[b] = f"Keep: the {tgt['name']} hive runs {want.get(b, 0)}." + (f" {info}" if info else "")
    out[0]["compare"]["why"] = why
    for i, b in enumerate(sorted(short_of, key=rank.index)):
        n, give = short_of[b], gives[b]
        info = K.get("bees", {}).get(b, {})
        out.append(_item(f"hive:add:{b}", "hive", f"Get {n} more {b}{'s' if n > 1 else ''}"
                         + (f" (replace {_group(give)})" if give else ""),
                         info.get("why") or f"The {tgt['name']} hive runs {want[b]}",
                         74 - i * 3, progress=have.get(b, 0) / want[b], progressText=f"{have.get(b, 0)} / {want[b]}",
                         details=([f"How to get it: {info['source']}"] if info.get("source") else [])
                         + [f"Why swap out {x}: {keep[x]}" if x in keep else f"{x}: not in this hive" for x in
                            dict.fromkeys(give)], source=tgt.get("source", "")))
    return out


EVENT_BEES = ("Tabby Bee", "Vicious Bee", "Cobalt Bee", "Bear Bee", "Festive Bee", "Gummy Bee", "Puppy Bee",
              "Crimson Bee", "Photon Bee", "Digital Bee", "Windy Bee")
MYTHICS = ("Buoyant Bee", "Tadpole Bee", "Fuzzy Bee", "Precise Bee", "Spicy Bee", "Vector Bee")
# Blue Hive Guide 7.4: who to level first, and why
LEVEL_ORDER = {"Blue": [(("Diamond Bee",), "Shimmering Honey: +5% Honey at Hive per level"),
                        (("Tadpole Bee", "Buoyant Bee"), "fill: bubbles, Baby Love and balloon time grow with level"),
                        (("Digital Bee",), "only if you run it with drives"),
                        (("Music Bee",), "Melody and Focus"),
                        (("Looker Bee", "Commander Bee", "Puppy Bee"), "Focus producers"),
                        (("Exhausted Bee", "Shocked Bee", "Basic Bee"), "Token Link producers"),
                        (("Ninja Bee", "Bucko Bee", "Cool Bee"), "Haste producers")],
               "Red": [(("Precise Bee",), "Target Practice and attack"), (("Vector Bee",), "marks"),
                       (("Spicy Bee",), "Scorching Star")],
               "White": [(("Vector Bee",), "marks"), (("Precise Bee",), "Target Practice"), (("Digital Bee",), "drives")]}


def gifting_recs(K, acc, cells, hive, alt):
    if not cells:
        return []
    order = ((alt or {}).get("gift_order") or K["gift_order"].get(hive) or K["gift_order"]["Mixed"])
    bonus = K.get("gift_bonus", {})
    ungifted = {}
    for slot, c in cells.items():
        if c.get("name") and not c.get("gifted"):
            ungifted.setdefault(c["name"], []).append(int(slot))
    items = acc.get("items") or {}
    st = _n(items.get("Star Treat"))
    out = []
    rank = [b for b in order if b in ungifted] + sorted(b for b in ungifted if b not in order)
    for i, b in enumerate(rank):
        slots = sorted(ungifted[b])
        n = len(slots)
        if b == "Basic Bee":
            how = "Only from Basic Eggs (1 in 287): never a Star Treat. Misc › Gifted Basic Bee hatcher."
        elif b in EVENT_BEES:
            how = "Event bee: only a Star Treat (or Gingerbread) gifts it" + (f"; you have {st}" if st is not None else "")
        elif b in MYTHICS:
            how = "Mythic: Ticket Shop Star Treats (until ~4T per 500 tickets) or its favourite fruit"
        else:
            how = "Roll it gifted with Royal Jelly (save fruit and Star Treats for event bees and mythics)"
        out.append(_item(f"gift:{b}", "gifting", f"Gift your {b}{'s' if n > 1 else ''}" + (f" ({n})" if n > 1 else
                         f" (slot {slots[0]})"), f"Gifted bonus: {bonus.get(b, 'better stats and Inspire')}",
                         84 - i * 4, now=bool(st) and b in EVENT_BEES + MYTHICS,
                         details=[how, "Slots: " + ", ".join(map(str, slots[:20]))], source=K.get("gift_source", "")))
    out += level_recs(K, acc, cells, hive)
    return out


def level_recs(K, acc, cells, hive):
    """Leveling, as steps in the guide's order: which bees, to what level, and why them first."""
    bees = [(int(s), c) for s, c in cells.items() if c.get("name")]
    if not bees:
        return []
    lvl = sum(c.get("level") or 0 for _, c in bees) / len(bees)
    if _has_ssa(acc) and (acc.get("beeTotal") or 0) < 50:
        return [_item("levels", "gifting", "Don't level yet",
                      "Blue guide: slots and mythics first; leveling waits until you have 50 bees", 45,
                      progress=(acc.get("beeTotal") or 0) / 50, progressText=f"{acc.get('beeTotal') or 0}/50 bees",
                      source="Blue Hive Guide 4.1")]
    target = next((s for s in K.get("level_steps", [20]) if s > min(c.get("level") or 0 for _, c in bees)), None)
    if not target:
        return []
    groups = LEVEL_ORDER.get(hive, [])
    done = set()
    steps = []
    for names, why in groups:
        low = sorted((c.get("level") or 0, s) for s, c in bees if c["name"] in names and (c.get("level") or 0) < target)
        done |= set(names)
        if low:
            steps.append((names, why, low))
    rest = sorted((c.get("level") or 0, s) for s, c in bees if c["name"] not in done and (c.get("level") or 0) < target)
    if rest:
        steps.append((("the rest",), "everything else, evenly", rest))
    if not steps:
        return []
    treats = _n((acc.get("items") or {}).get("Treat"))
    kids = []
    for i, (names, why, low) in enumerate(steps[1:4], 2):
        label = " / ".join(n.replace(" Bee", "") for n in names)
        kids.append(_item(f"levels:{i}", "gifting", f"{i}. {label} to {target}", why, 30,
                          progressText=f"{len(low)} bee{'s' if len(low) > 1 else ''} below {target}"))
    names, why, low = steps[0]
    label = " / ".join(n.replace(" Bee", "") for n in names)
    need = sum(1 for c in (c for _, c in bees) if (c.get("level") or 0) < target)
    return [_item("levels", "gifting", f"Level up: {label} first", f"To level {target}: {why}",
                  62 if lvl < 17 else 48, progress=1 - need / len(bees), progressText=f"{len(bees) - need}/{len(bees)} "
                  f"bees at {target}+", children=kids, icon="Treat",
                  details=[f"Then: " + "; ".join(f"{' / '.join(n.replace(' Bee', '') for n in s[0])}" for s in steps[1:])]
                  + [f"Slots now: " + ", ".join(f"{s} (lv {l})" for l, s in low[:12])]
                  + ([f"You have {short(treats)} Treats (10 bond each); favourite fruit gives more bond."] if treats else [])
                  + (["Blue guide steps: full 17 + level 18 Diamonds, then full 18 + 19 Diamonds, then full 20."]
                     if hive == "Blue" else []),
                  source="Blue Hive Guide 7.4" if hive == "Blue" else "Early Game Hive Guide 1.12")]


def _amulet_compare(name, a, hive, K=None):
    """Rows for the amulet table: each stat the guides want (with the guides' target roll, else the wiki's best)
    next to yours."""
    targets = ((K or {}).get("amulet_targets", {}).get(hive) or {}).get(name, {})
    ideal = optimize.IDEAL.get(hive, optimize.IDEAL["Mixed"]).get(name, {})
    ref = dict(optimize.AMULET_MAX.get(name, {}))
    if name == "Star Amulet":
        ref.update(optimize._STAR_MAX)
    mine = {s: (k, v) for s, k, v in (a or {}).get("stats", [])}
    rows = []
    for alts in ideal.get("stats", []):
        got = next(((s,) + mine[s] for s in alts if s in mine), None)
        best = next((ref[s] for s in alts if s in ref), None)
        aim = " or ".join(f"{targets[s]} {s}" for s in alts if s in targets)
        fmt = lambda s, k, v: f"{'x' if k == 'x' else '+'}{v:g}{'%' if k == '%' else ''} {s}"
        rows.append({"want": " or ".join(alts),
                     "best": aim or (f"up to {best:g}" if isinstance(best, (int, float)) else ""),
                     "have": fmt(*got) if got else "", "ok": bool(got)})
    for group in ideal.get("passive_must", []):
        rows.append({"want": f"Passive: {' or '.join(group)}", "best": "must have",
                     "have": next((p for p in (a or {}).get("passives", []) if p in group), ""),
                     "ok": any(p in group for p in (a or {}).get("passives", []))})
    if ideal.get("passive_good"):
        rows.append({"want": "2nd passive: " + " or ".join(ideal["passive_good"]), "best": "nice to have",
                     "have": next((p for p in (a or {}).get("passives", []) if p in ideal["passive_good"]), ""),
                     "ok": any(p in ideal["passive_good"] for p in (a or {}).get("passives", []))})
    extra = [f"{'x' if k == 'x' else '+'}{v:g}{'%' if k == '%' else ''} {s}" for s, (k, v) in mine.items()
             if not any(s in alts for alts in ideal.get("stats", []))]
    return {"kind": "amulet", "rows": rows, "extra": extra}


def amulet_recs(K, acc, hive, alt, cells):
    have = {optimize._base(e["name"]): e for e in acc.get("amulets", []) if isinstance(e, dict)}
    if not _has_ssa(acc):
        have.pop("Star Amulet", None)  # a lower one: the goal is still the Supreme, not rerolling this
    order = (alt or {}).get("amulets") or K["amulets"].get(hive) or K["amulets"]["Mixed"]
    ideal = optimize.IDEAL.get(hive, optimize.IDEAL["Mixed"])
    info = K.get("amulet_info", {})
    gifted = len(set(acc.get("gifted") or []) | set(acc.get("giftedEver") or []))
    lvl = _avg_level(cells)
    tiers = K.get("amulet_tier_by_level", {}).get(hive, {})
    rank = ("Bronze", "Silver", "Gold", "Diamond", "Supreme")
    out = []
    for i, name in enumerate(order):
        a = have.get(name)
        meta = info.get(name, {})
        prio = 80 - i * 6
        cmp = _amulet_compare(name, a, hive, K)
        if not a:
            gate = meta.get("gate", {}).get("gifted")
            out.append(_item(f"amu:{name}", "amulets", f"Get a {'Supreme ' if name == 'Star Amulet' else ''}{name}",
                             meta.get("why", ""), prio * (1.15 if name == "Star Amulet" else 1),
                             progress=min(1, gifted / gate) if gate else None,
                             progressText=f"{gifted} / {gate} gifted types" if gate else "",
                             now=bool(gate) and gifted >= gate, compare=cmp,
                             details=[f"How: {meta['how']}"] if meta.get("how") else [], source=meta.get("source", "")))
            continue
        tier = next((t for t in rank if a["name"].startswith(t)), "")
        want_tier = max((t for lv, t in tiers.get(name, []) if lvl >= lv), key=rank.index, default=None)
        score, notes = optimize.score_amulet(a["name"], a["stats"], a.get("passives", []), hive)
        spec = ideal.get(name, {})
        best = len(spec.get("stats", [])) * 0.9 + (optimize.SECOND_PASSIVE if spec.get("passive_good") else 0)
        q = max(0.0, min(1.0, score / best)) if best else None
        low_tier = bool(want_tier and tier and rank.index(tier) < rank.index(want_tier))
        if not low_tier and (q is None or q >= 0.85):
            continue  # good enough: no advice
        missing = [r["want"] for r in cmp["rows"] if not r["ok"]]
        why = (f"Guides want a {want_tier} one by level {lvl:.0f}. " if low_tier else "") + (
            ("Missing: " + ", ".join(missing[:3])) if missing else "Has the right stats; the rolls are low")
        out.append(_item(f"amu:{name}", "amulets", f"Reroll your {a['name']}", why,
                         prio * (1.1 - (q or 0) * 0.5) + (10 if low_tier else 0), progress=q,
                         progressText=f"{round((q or 0) * 100)}% of the ideal", compare=cmp,
                         details=notes + ([f"How to reroll: {meta['how']}"] if meta.get("how") else []),
                         source=meta.get("source", "")))
    return out


_FRAC = re.compile(r"([\d.,]+)\s*/\s*([\d.,]+)")


def _num(s):
    s = s.strip(".,")
    if re.fullmatch(r"\d{1,3}\.\d{3}", s):  # "250.000": a comma read as a dot
        return float(s.replace(".", ""))
    return float(s.replace(",", "").replace(".", "")) if s.count(".") > 1 or "," in s else float(s)


def _amounts(text):
    """Every number in an objective ("Collect 1.927.500.000 Pollen..." -> [1927500000])."""
    out = []
    for t in re.findall(r"\d[\d.,]*", text):
        try:
            out.append(_num(t))
        except ValueError:
            pass
    return out


def _words(text):
    return re.sub(r"[^a-z ]", "", re.sub(r"\d[\d.,]*", " ", text.lower())).split()


def _similar(a, b):
    from difflib import SequenceMatcher
    return SequenceMatcher(None, " ".join(_words(a)), " ".join(_words(b))).ratio()


def _line_quest(line, objs, title):
    """Which quest of a quest line you're on: by its title, else by its objectives (same words and amount)."""
    if title:
        best = max(line["quests"], key=lambda q: _similar(q["name"], title))
        if _similar(best["name"], title) > 0.8:
            return best["n"]
    best, score = None, 0.0
    for q in line["quests"]:
        s = 0.0
        for o in objs:
            amt = _amounts(o.get("text", ""))
            for t in q["objs"]:
                if _similar(o.get("text", ""), t["text"]) > 0.75 and (
                        not t.get("amount") or any(abs(a - t["amount"]) <= 0.02 * t["amount"] for a in amt)):
                    s += 1
                    break
        s /= max(1, len(q["objs"]))
        if s > score:
            best, score = q["n"], s
    return best if score >= 0.5 else None


def _repeat_number(rep, objs):
    """Bucko/Riley quests scale with X (= quests done + 1): solve X from an objective's amount."""
    for o in objs:
        text = o.get("text", "")
        amt = _amounts(text)
        if not amt:
            continue
        for q in rep["quests"]:
            for t in q["objs"]:
                if _similar(text, t) < 0.7:
                    continue
                m = re.search(r"([\d,]+)\s*x\s*X\b", t)
                if m and "+" not in t.split("x X")[0][-12:]:
                    c = float(m.group(1).replace(",", ""))
                    for a in amt:
                        x = a / c
                        if x >= 1 and abs(x - round(x)) < 0.05:
                            return int(round(x))
                m = re.search(r"([\d,]+)\s*\+\s*([\d,]+)\s*x\s*\(X\s*-\s*1\)", t)
                if m:
                    a0, b0 = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
                    for a in amt:
                        x = (a - a0) / b0 + 1
                        if x >= 1 and abs(x - round(x)) < 0.05:
                            return int(round(x))
    return None


# how much each kind of milestone matters, by what you still need
def _milestone_prio(reward, owned, acc):
    r = reward.lower()
    if "tide popper" in r:
        return 80 if "Tide Popper" not in owned else 0
    if "dark scythe" in r:
        return 70 if "Dark Scythe" not in owned else 0
    if "hydroponic" in r:
        return 78 if "Hydroponic Planter" not in owned else 0
    if "heat-treated" in r:
        return 55 if "Heat-Treated Planter" not in owned else 0
    if "spirit petal" in r:
        return 76 if "Petal Belt" not in owned else 50
    if "star egg" in r:
        return 0 if _has_ssa(acc) else 72
    if "diamond egg" in r and "gifted" not in r:
        return 66 if "Diamond Mask" not in owned else 25
    if "translator" in r:
        return 58
    if "star treat" in r:
        return 50
    if "mythic egg" in r or "gifted" in r:
        return 40
    if "beequip case slot" in r:
        return 38
    return 20


def questline_recs(K, acc, settings, stage, owned):
    """For each quest line in your quest log: which quest you're on, and how far its next milestone that's
    still useful to you is. Lines with nothing useful left, and lines not in the log, aren't shown."""
    try:
        QL = json.loads((DATA / "questlines.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    log, titles = acc.get("quests") or {}, acc.get("questTitles") or {}
    qs = settings.get("quests", {})
    out = []

    def add(key, name, n, total, ms, done_text):
        ahead = [m for m in ms if m["n"] >= n]
        useful = [(m, _milestone_prio(m["reward"], owned, acc)) for m in ahead]
        useful = [(m, p) for m, p in useful if p > 0]
        if not useful:
            return
        m, p = useful[0]
        left = m["n"] - n + 1  # the quest you're on counts
        sets = [{"key": f"quests.{key}.enabled", "label": f"Quests › {name}", "value": True}] \
            if key in qs and not (qs.get(key) or {}).get("enabled") else []
        out.append(_item(f"quest:{key}", "quests", f"{name}: quest {n}" + (f" of {total}" if total else ""),
                         f"{m['reward']} at quest {m['n']} ({left} to go)" + (f": {m['why']}" if m["why"] else ""),
                         p * (0.8 + 0.2 / max(1, left)), now=True, settings=sets,
                         progress=min(1, n / m["n"]), progressText=f"quest {n} / {m['n']}",
                         details=([f"Later: " + "; ".join(f"q{x['n']} {x['reward']}" for x, _ in useful[1:5])]
                                  if len(useful) > 1 else []) + ([done_text] if done_text else []),
                         source="BSS wiki (quest lines)"))

    for key, line in QL["lines"].items():
        objs = log.get(key)
        if not objs:
            continue
        if line.get("after") and any(_similar(o.get("text", ""), t["text"]) > 0.8 for o in objs for q in line["after"]
                                     for t in q["objs"]):
            continue  # past the line: only its repeatable quests now
        n = _line_quest(line, objs, titles.get(key))
        if n:
            add(key, line["name"], n, len(line["quests"]), line["milestones"], "")
    for key, rep in QL["repeat"].items():
        objs = log.get(key)
        x = _repeat_number(rep, objs) if objs else None
        if x:
            add(key, rep["name"].replace("Gifted ", ""), x, None, rep["milestones"], "")
    return out


def quest_recs(K, acc, settings, stage, owned):
    """Polar Bear (Polar Power) from the quest log, then which quest of each quest line you're on."""
    out = []
    qs = settings.get("quests", {})
    objs = (acc.get("quests") or {}).get("polarBear")
    polar = next((q for q in K.get("quests", []) if q["key"] == "polarBear"), {})
    if objs is not None or (acc.get("beeTotal") or 0) >= 15:
        on = (qs.get("polarBear") or {}).get("enabled")
        left = [o for o in objs or [] if not o.get("done")]
        sets = [] if on else [{"key": "quests.polarBear.enabled", "label": "Quests › Polar Bear", "value": True}]
        out.append(_item("quest:polarBear", "quests", "Polar Bear quests" + (" (on)" if on else ""),
                         "Polar Power keeps bees awake: aim for 1,500+ and keep them on until Quest Grandmaster",
                         polar.get("prio", 80) * (0.6 if on else 1), now=not on, settings=sets,
                         details=(["Now: " + "; ".join(o.get("text", "") for o in left)] if left else [])
                         + [f"Rewards: {polar.get('rewards', '')}"], source=polar.get("source", "")))
    out += questline_recs(K, acc, settings, stage, owned)
    return out


def craft_recs(recs, acc):
    """Blender crafts that unblock your top goals: a material a goal is short of that you can make."""
    from .crafting import RECIPES, plan
    items = acc.get("items") or {}
    out, seen = [], set()
    uses = {}  # material -> every goal that needs it: [{name, icon, need, have}] (shown at the top of the craft)
    for r in sorted(recs, key=lambda r: -r["prio"]):
        for n in r.get("needs", []):
            if n["name"] in RECIPES and n["have"] is not None and n["have"] < n["need"]:
                goal = r["title"].split(": ")[-1]
                uses.setdefault(n["name"], []).append({"name": goal, "icon": r.get("icon") or goal,
                                                       "need": n["need"], "have": n["have"]})
    for r in sorted(recs, key=lambda r: -r["prio"]):
        for n in r.get("needs", []):
            m = n["name"]
            if m not in RECIPES or m in seen or n["have"] is None or n["have"] >= n["need"]:
                continue
            seen.add(m)
            short_by = n["need"] - n["have"]
            can = min(((items.get(k) or 0) // v for k, v in RECIPES[m].items()), default=0)
            lack = {k: v * short_by - (items.get(k) or 0) for k, v in RECIPES[m].items()
                    if (items.get(k) or 0) < v * short_by}
            one = {k: v - (items.get(k) or 0) for k, v in RECIPES[m].items() if (items.get(k) or 0) < v}
            goal = r['title'].split(': ')[-1]
            out.append(_item(f"craft:{m}", "craft", f"Craft {short(short_by)} {m}",
                             f"For the {goal}: you can make {short(can)} now" if can else
                             f"For the {goal}: first get " + ", ".join(f"{short(v)} {k}" for k, v in one.items()),
                             r["prio"] * (0.8 if can else 0.45),
                             now=can > 0, progress=min(1, can / short_by), progressText=f"can make {short(can)}, need {short(short_by)}",
                             icon=m, needs=[{"name": k, "have": items.get(k), "need": v * short_by}
                                            for k, v in RECIPES[m].items()],
                             tree=plan(items, m, n["need"]), uses=uses.get(m, []),
                             details=[f"Each needs: " + ", ".join(f"{v} {k}" for k, v in RECIPES[m].items()),
                                      "At the Blender (Black Bear's area)."]
                             + ([f"To make them all you're short: " + ", ".join(f"{short(v)} {k}" for k, v in lack.items())]
                                if lack else []), source="BSS wiki (Blender)"))
    return out[:6]


SPRINKLERS = [("Basic", "Basic Sprinkler"), ("Silver", "Silver Soakers"), ("Golden", "Golden Gushers"),
              ("Diamond", "Diamond Drenchers"), ("Supreme", "The Supreme Saturator")]


def misc_recs(K, acc, settings, honey, owned, hive):
    """Sprinkler upgrades and the badges your next gear needs."""
    out = []
    s = (settings.get("settings") or {}).get("sprinkler", "")
    at = (acc.get("detected") or {}).get("sprinklerSlot")
    if at is not None and at != 1:
        out.append(_item("misc:sprinkler-slot", "misc", "Put your sprinkler in hotbar slot 1",
                         "Hive Mind places it with key 1" + (f"; it's in slot {at} now" if at else
                                                             "; it wasn't seen in your hotbar"), 95, now=True,
                         details=["Open the Inventory and drag the Sprinkler Builder onto the first hotbar slot.",
                                  "Checked each time the macro starts; this goes away at the next start."],
                         icon="Sprinkler Builder", source="Hive Mind"))
    cur = next((i for i, (k, _) in enumerate(SPRINKLERS) if k == s), -1)
    costs = {g["name"]: g for g in K.get("gear", [])}
    if cur + 1 < len(SPRINKLERS):
        name = SPRINKLERS[cur + 1][1]
        g = costs.get(name, {})
        needs, prog, met, text = needs_for(g.get("cost") or {}, acc.get("items") or {}, honey)
        out.append(_item(f"misc:{name}", "misc", f"Sprinkler: {name}", "More sprinklers and flowers they water: "
                         "more pollen everywhere" + ("; the Saturator also stops field drift" if "Supreme" in name else ""),
                         60, now=met, progress=prog if g.get("cost") else None, needs=needs,
                         progressText=text if g.get("cost") else "", details=list(g.get("stats", []))[:6]
                         + [f"Your Hive Mind setting says {s or 'no'} sprinkler: change it if you have a better one."],
                         icon=name, source="BSS wiki"))
    mine = set(owned)
    ladders = K["gear_ladders"].get(hive) or K["gear_ladders"]["Mixed"]
    badges = {}
    for g in K.get("gear", []):
        u = (g.get("unlock") or "").split(";")[0].strip()
        if "badge" not in u.lower():
            continue
        if g["name"] in mine:
            badges[u] = None  # you own gear that needed it: you have the badge
        elif badges.get(u, []) is not None and any(g["name"] in lad for lad in ladders.values()):
            badges.setdefault(u, []).append(g["name"])
    for u, gear in badges.items():
        if gear:
            out.append(_item(f"misc:badge:{u}", "misc", u, f"Needed for the {', '.join(gear)}", 35, icon=gear[0],
                             details=["Badges come from collecting pollen, goo and tokens or defeating mobs: "
                                      "the Badge Bearer's Guild lists them."], source="BSS wiki"))
    return out


def activity_recs(K, acc, hive, honey, settings, recs, alt, cells):
    """What to spend macro time on now: honey, quests, materials, planters, boosts."""
    out = []
    g = settings.get("gather", {}).get("slot1", {})
    fields = (alt or {}).get("fields") or optimize.FIELD_ORDER.get(hive, optimize.FIELD_ORDER["Mixed"])
    bees = acc.get("beeTotal") or 0
    field = next((f for f in fields if optimize.zone_bees(f) <= bees), fields[-1])
    honey_need = [r for r in recs if any(n["name"] == "Honey" and (n["have"] or 0) < n["need"] for n in r["needs"])]
    top = max(honey_need, key=lambda r: r["prio"], default=None)
    o = optimize.optimize_gather(field, (settings.get("settings") or {}).get("harvester", ""), hive, acc)
    names = {"field": "field", "pattern": "pattern", "size": "size", "width": "width", "untilBag": "until bag %",
             "maxMinutes": "max minutes", "sprinkler": "sprinkler", "sprinklerDist": "sprinkler distance",
             "cameraTurns": "camera turns", "invertFB": "invert forward/back", "invertLR": "invert left/right"}
    vals = dict(o, field=field)
    sets = [{"key": f"gather.slot1.{k}", "label": f"Gather slot 1 › {lab}", "value": vals[k]} for k, lab in names.items()
            if vals.get(k) is not None and g.get(k) != vals[k]]
    if not g.get("enabled"):
        sets.insert(0, {"key": "gather.slot1.enabled", "label": "Gather slot 1 › on", "value": True})
    why = (f"Your top honey goal: {top['title']} ({top['progressText']})" if top else
           f"{field} is the best {hive.lower()} field you can reach")
    out.append(_item("do:honey", "do", f"Macro honey in {field}" + ("" if sets else " (already set up)"), why,
                     72 + (12 if top else 0), now=True,
                     details=[f"Pattern {o['pattern']} {o['size']}x{o['width']}, sprinkler {o['sprinkler']}",
                              o.get("reason", "")] + (alt or {}).get("honey_notes", []),
                     settings=sets, source=K.get("field_source", "")))
    ssa = _has_ssa(acc)
    gifted_cells = {c["name"] for c in (cells or {}).values() if c.get("gifted")}
    for a in K.get("activities", []):
        if a.get("hive") and hive not in a["hive"]:
            continue
        if a.get("bees_min", 0) > bees or a.get("bees_max", 99) < bees:
            continue
        if a.get("ssa") and not ssa:
            continue
        nb = a.get("need_not_gifted")
        if nb and (nb in gifted_cells or nb in (acc.get("gifted") or [])):
            continue
        sets = [s for s in a.get("settings", []) if _get(settings, s["key"]) != s["value"]]
        if sets and all(any(x["key"] == s["key"] for r in recs + out for x in r["settings"]) for s in sets):
            continue  # another recommendation already changes these
        if a.get("only_if_off") and not sets:
            continue  # already set up the way it says: nothing to do
        out.append(_item(f"do:{a['id']}", "do", a["title"], a["why"], a.get("prio", 50),
                         now=a.get("now", bool(sets)), details=a.get("details", []), settings=sets,
                         source=a.get("source", ""), glyph=a.get("glyph"), icon=a.get("icon")))
    for a in (alt or {}).get("activities", []):
        out.append(_item(f"do:alt:{a['id']}", "do", a["title"], a["why"], a.get("prio", 60), now=True,
                         details=a.get("details", []), source=a.get("source", "")))
    return out


FILL_TIPS = {"Blue": {"overfill": "Blue: from ~19 avg level add Diamond Bees (centre slots), up to 6 below 80x "
                                    "blessing; keep 14-18 Buoyants.",
                       "underfill": "Blue: add Tadpoles (6-12) once lag, nectars and amulets are ruled out."}}
SWITCH_GATES = {  # guides (bssmeta progression, Red/White hive guides): when a switch off blue pays
    "Red": [("level", 20, "Average bee level 20"), ("gear", "Dark Scythe", "Dark Scythe"),
            ("bee", "Digital Bee", "Digital Bee (gifted, ~500 red drives)"), ("honey", 1.5e15, "~1.5 Qd honey")],
    "White": [("level", 20, "Average bee level 20"), ("gear", "Gummyballer", "Gummyballer"),
              ("gear", "Coconut Belt", "Coconut Belt"), ("bee", "Digital Bee", "Digital Bee (gifted, ~500 white drives)"),
              ("honey", 1.5e15, "~1.5 Qd honey")]}


# Digital Bee drives to aim for per hive colour (guides: Blue Hive Guide, Red/White guides, RBC guide 6.8 in
# research/notes/guides.md). Each colour maxes at 500; glitched have no real cap.
DRIVE_TARGETS = {"Blue": {"White": 500, "Blue": 500, "Glitched": 80}, "Red": {"Red": 500, "White": 500, "Glitched": 100},
                 "White": {"White": 500, "Red": 500, "Glitched": 300}, "Mixed": {"White": 500}}


def drives_of(acc, cells):
    """The Digital Bee's drive counts from the hive picture (or the snapshot's copy), or None."""
    return next((c["drives"] for c in (cells or {}).values() if c.get("drives")), None) or acc.get("drives")


def drive_rec(acc, cells, hive):
    d = drives_of(acc, cells)
    if not d:
        return []
    want = DRIVE_TARGETS.get(hive, DRIVE_TARGETS["Mixed"])
    rows = [{"name": f"{k} Drive", "have": d.get(k, 0), "need": n} for k, n in want.items()]
    prog = sum(min(1, r["have"] / r["need"]) for r in rows) / len(rows)
    nxt = next((r for r in rows if r["have"] < r["need"]), None)
    return [_item("hive:drives", "hive", f"Digital Bee drives: {nxt['name']}s next" if nxt else "Digital Bee drives: done",
                  "Drives your Digital Bee has: " + ", ".join(f"{k} {v}" for k, v in d.items()), 45 if nxt else 10,
                  progress=prog, progressText=" · ".join(f"{r['name'][0]} {r['have']}/{r['need']}" for r in rows),
                  needs=rows, icon=f"{nxt['name']}" if nxt else None,
                  details=["Max order: White, then Red, then Glitched/Blue (RBC guides).",
                           "Drives come from the Robo Bear Challenge; beating round 20+ gives a Glitched Drive every 20 h."],
                  source="Blue/Red/White hive guides, RBC guide")]


def guide_recs(K, acc, cells, hive, honey, owned, fills):
    """From the owner's guide list (research/notes/guides_hivemind.md): the fill diagnosis from your own macro
    trips, red/white switch gates for a finished blue hive, and spending orders."""
    out = []
    d = optimize.fill_diagnosis(fills or [])
    if d:
        tip = FILL_TIPS.get(hive, {}).get(d["kind"])
        out.append(_item("hive:fill", "hive", f"Bag fill: {d['kind']}", d["text"], 15 if d["kind"] == "balanced" else 68,
                         progress=min(1.0, 8 / d["minutes"]) if d["minutes"] else 0,
                         progressText=f"{d['minutes']} min to fill (aim ~8)" if d["minutes"] else "never filled",
                         details=[f"From your last {d['trips']} macro trips in {d['field']}."] + ([tip] if tip else []),
                         source="Blue Hive Guide, Paniq / Zanprez hive videos", glyph="hive"))
    gifted = {c["name"] for c in (cells or {}).values() if c.get("gifted")} | set(acc.get("gifted") or [])
    lvl = _avg_level(cells)
    if hive == "Blue" and _has_ssa(acc) and (acc.get("beeTotal") or 0) >= 50:
        for colour, gates in SWITCH_GATES.items():
            rows = []
            for kind, want, label in gates:
                ok = (lvl >= want if kind == "level" else want in owned if kind == "gear"
                      else want in gifted if kind == "bee" else (honey or 0) >= want)
                rows.append({"name": label, "have": 1 if ok else 0, "need": 1})
            done = sum(r["have"] for r in rows)
            out.append(_item(f"misc:switch:{colour}", "misc", f"Switch to {colour.lower()}? {done}/{len(rows)} ready",
                             "Guides only switch off blue once these are in place; it also takes alts and a new hive",
                             20 + done * 5, progress=done / len(rows), progressText=f"{done} / {len(rows)} gates",
                             needs=rows, details=["Guides disagree on honey: ~500T for the switch alone vs 1.5-2 Qd "
                                                  "with SSA and gifting."], source="bssmeta progression, Red/White hive guides"))
    items = acc.get("items") or {}
    stingers = _n(items.get("Stinger"))
    if stingers:
        nxt = next((g for g in ("Cobalt Guard", "Vicious Bee", "Crimson Guard")
                    if g not in owned and g not in gifted), None)
        if nxt:
            out.append(_item("misc:spend:stinger", "misc", f"Stingers: save for the {nxt}",
                             "Guides' order: Cobalt Guard, then a gifted Vicious Bee, then Crimson Guard", 30,
                             details=[f"You have {stingers:,} Stingers."], source="bssmeta progression", icon="Stinger"))
    if _n(items.get("Star Egg")):
        from .scan import RARITY_OF
        rare_up = [f"{b} Bee" for b, r in RARITY_OF.items() if r in ("Rare", "Epic", "Legendary")]
        missing = [b for b in rare_up if b not in gifted]
        if missing or not rare_up:
            out.append(_item("misc:spend:staregg", "misc", "Keep your Star Eggs for now",
                             "Guides: hatch Star Eggs only once every Rare to Legendary type is gifted"
                             + (f" ({len(missing)} still not)" if missing else ""), 28, icon="Star Egg",
                             details=["Use Star Treats first on types Royal Jelly can't gift (Tabby, Bear, Gummy, "
                                      "Festive)."], source="bssmeta mutations-gifted, progression"))
    return out


def _get(settings, key):
    cur = settings
    for p in key.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


# ---------------------------------------------------------------------------------------------------------------


def recommend(acc, cells, settings, honey=None, rate=None, ignored=(), fills=None):
    """Everything for the What Next? tab, ranked. acc: Player Snapshot; cells: hive.json; settings: the GUI's;
    ignored: ids you chose to ignore (they're kept, greyed and last; in a gear line the next step leads)."""
    K = knowledge()
    _RATE[0] = rate
    _IGN[0] = set(ignored or ())
    s = settings.get("settings") or {}
    wn = settings.get("whatnext") or {}
    alt, grow = alt_now(K, settings, acc, cells, honey)
    h = s.get("hiveType")
    hive = h if h in ("Blue", "Red", "White", "Mixed") else (optimize.detect_hive(acc)["type"] or "Mixed")
    if alt and alt.get("hive_colour"):
        hive = alt["hive_colour"]
    mine = _my_planters(acc)
    try:  # snapshot counts plus what the pickup tracker saw since (pickups.py)
        from . import pickups
        acc = dict(acc, items=pickups.live_items(acc))
    except Exception:
        pass
    acc = dict(acc, **unseen(settings), _planters=mine, _hiveTarget=wn.get("hiveTarget") or None)
    owned = owned_gear(K, acc, hive)
    stage = stage_of(K, acc, owned)
    recs = []
    recs += gear_recs(K, acc, hive, honey, owned, stage, alt)
    ladders = {**(K["gear_ladders"].get(hive) or K["gear_ladders"]["Mixed"]), **((alt or {}).get("gear_ladders") or {})}
    guessed = {g for lst in _guess_unseen(K, ladders, owned, stage).values() for g in lst}
    recs += slot_recs(K, acc, honey, owned | guessed, ladders, alt, (settings.get("progress") or {}).get("slotWhen"))
    recs += hive_recs(K, acc, cells, hive, alt)
    if grow and grow["phase"] in ("early", "ready"):
        left = [r for r in grow["need"] if not r["ok"]]
        recs.append(_item("hive:altswap", "hive", f"Swap to the {grow['name']} hive" + (" later" if left else ""),
                          f"Make honey with the {grow['early']} hive first" if left else "Everything the guides ask for first is there", 60 if left else 95,
                          now=not left, progress=1 - len(left) / len(grow["need"]), progressText=f"{len(grow['need']) - len(left)} of {len(grow['need'])} done",
                          details=[("Done: " if r["ok"] else "Still needed: ") + r["text"] + (f" (now {r['now']})" if r["now"] and not r["ok"] else "") for r in grow["need"]],
                          source=grow["source"], glyph="hive"))
    recs += gifting_recs(K, acc, cells, hive, alt)
    recs += amulet_recs(K, acc, hive, alt, cells)
    recs += quest_recs(K, acc, settings, stage, owned)
    recs += misc_recs(K, acc, settings, honey, owned, hive)
    recs += guide_recs(K, acc, cells, hive, honey, owned, fills)
    recs += drive_rec(acc, cells, hive)
    recs += activity_recs(K, acc, hive, honey, settings, recs, alt, cells)
    recs += craft_recs([r for r in recs if r["id"] not in _IGN[0]], acc)
    from .crafting import RECIPES, plan
    for r in recs:  # every craftable material a step is short of, broken down to what it takes (owner, 2026-12-09)
        if r["cat"] != "craft":
            r["crafts"] = [plan(acc.get("items") or {}, n["name"], n["need"]) for n in r.get("needs", [])
                           if n["name"] in RECIPES and n["have"] is not None and n["have"] < n["need"]]
    # Stage weighting: each stage says which categories matter more right now
    w = stage.get("weights", {})
    if alt:
        w = {**w, **alt.get("weights", {})}
    for r in recs:
        r["prio"] = max(1, min(100, round(r["prio"] * w.get(r["cat"], 1.0))))
        if r["id"] in _IGN[0]:
            r.update(ignored=True, now=False)
    recs.sort(key=lambda r: (bool(r.get("ignored")), -r["prio"]))
    qnames = {q["key"]: q["name"] for q in K.get("quests", [])}
    for r in recs:
        _set_icon(r, qnames)
    warn = []
    if not acc.get("complete"):
        warn.append("Your last Player Snapshot didn't finish: some advice may be missing. Take a new one.")
    for p in acc.get("problems", [])[:3]:
        warn.append("Snapshot: " + p)
    return {"stage": {"name": stage["name"], "why": stage.get("why", "")}, "hive": hive,
            "bees": acc.get("beeTotal"), "honey": honey, "rate": rate, "snapshot": acc.get("time"),
            "alt": alt["name"] if alt else None, "grow": grow, "cats": CATS, "items": recs, "warnings": warn,
            "drives": drives_of(acc, cells),
            "icons": icons_for(recs),
            "targets": {c: [t["name"] for t in lst] for c, lst in K["hive_targets"].items()},
            "target": next((r["compare"]["name"] for r in recs if r["id"] == "hive:compare"), None)}


def _set_icon(r, qnames):
    """The picture for a recommendation (a name looked up by icons_for), from what it's about."""
    if not r.get("icon"):
        kind, _, rest = r["id"].partition(":")
        r["icon"] = {"gear": rest, "amu": rest, "gift": rest, "slot": "Hive Slot", "levels": "Treat",
                     "quest": qnames.get(rest, rest)}.get(kind) or (
            rest.split(":", 1)[1] if kind == "hive" and ":" in rest else "Honey" if r["id"] == "do:honey" else None)
    for c in r.get("children", []):
        _set_icon(c, qnames)


def _icon_file(name):
    p = DATA / "icons" / f"{name}.png"
    if p.exists():
        return p
    # The wiki has no picture of each bee's jelly or egg ("Fire Bee Jelly", "Gifted Frosty Bee Egg"): use the
    # bee's own; "Aged Gingerbread Bear" uses the Gingerbread Bear's (Inventory tab, 2026-12-09)
    m = re.fullmatch(r"(?:Gifted )?(\w+) Bee (?:Jelly|Egg)", name)
    if m and (DATA / "bees" / f"{m.group(1)}.png").exists():
        return DATA / "bees" / f"{m.group(1)}.png"
    if name.startswith("Aged ") and (DATA / "icons" / f"{name[5:]}.png").exists():
        return DATA / "icons" / f"{name[5:]}.png"
    if name.endswith(" Bee"):  # the bee's face from the Bees menu (as in the hive picture), else the wiki's
        for p in (DATA / "bees" / "faces" / f"{name[:-4]}.png", DATA / "bees" / f"{name[:-4]}.png"):
            if p.exists():
                return p
    return None


def icons_for(recs):
    """{name: data URL} for every picture the recommendations use (the GUI draws an icon for the rest)."""
    import base64
    out, todo = {}, list(recs)
    while todo:
        r = todo.pop()
        todo += r.get("children", [])
        names = [r.get("icon")]
        cmp = r.get("compare") or {}
        if cmp.get("kind") == "hive":
            names += [row["bee"] for row in cmp.get("rows", [])] + [c["name"] for c in cmp.get("cells", {}).values()]
        stack = ([r["tree"]] if r.get("tree") else []) + list(r.get("crafts") or [])
        while stack:  # crafting tree: every material's picture
            t = stack.pop()
            names.append(t["name"])
            stack += t["parts"]
        names += [x["name"] for x in r.get("needs", [])] + [u.get("icon") for u in r.get("uses", [])]
        for n in names:
            if n and n not in out:
                p = _icon_file(n)
                if p:
                    out[n] = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()
    return out
