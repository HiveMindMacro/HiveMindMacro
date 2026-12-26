"""Every quest in the game as data (data/quest_library.json + beesmas_quests.json): what a title is, what its objectives
really ask for (so one misread digit doesn't matter), what comes after it and what future quests will want."""
import json
import math
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

_D = Path(__file__).parent / "data"
_load = lambda n: json.loads((_D / n).read_text(encoding="utf-8"))
LIB = _load("quest_library.json")["givers"]
_BEESMAS = _load("beesmas_quests.json")
EVENT, BEESMAS_ENDS, BEESMAS_YEAR = _BEESMAS["givers"], _BEESMAS["ends"], _BEESMAS["year"]
NAMES = {**{k: g["name"] for k, g in EVENT.items()}, **{k: g["name"] for k, g in LIB.items()}}
BEESMAS = "beesmas."  # a bear can have its own quest and a Beesmas one at once: that one's key is "beesmas.polarBear"

_norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
_words = lambda s: re.sub(r"[\d,./]+|complete!?.*$", " ", (s or "").lower()).strip()
_digits = lambda s: re.sub(r"\D", "", s or "")
_ratio = lru_cache(20000)(lambda a, b: SequenceMatcher(None, a, b).ratio())

QUESTS = [dict(q, giver=k, pool=pool) for k, g in LIB.items()
          for pool, lst in ((False, g["quests"]), (True, g["pool"] if g.get("pool") else [])) for q in lst]
QUESTS += [dict(q, giver=BEESMAS + k, pool=False) for k, g in EVENT.items() for q in g["quests"]]


def giver_name(key):
    base = key.removeprefix(BEESMAS)
    return NAMES.get(base, base) + (" (Beesmas)" if key != base else "")


def find(title, giver=None, objs=()):
    """The library quest called `title` (typos allowed), or None. Numbered titles ("Star Journey 2") must agree on the
    number; when the title alone leaves a choice, the objectives decide."""
    t = _norm(title)
    hits = []
    for q in QUESTS:
        if giver and q["giver"] != giver:
            continue
        n = _norm(q["name"])
        r = 1.0 if n == t else _ratio(t, n) if len(t) > 3 and abs(len(t) - len(n)) <= 3 else 0
        if r >= 0.85 and _digits(title) != _digits(q["name"]):
            r = 0.8  # another number, or a letter read as one: only if the objectives agree
        if r >= 0.8:
            hits.append((r + 0.5 * _fit(q, objs), r, q))
    if not hits:
        return None
    score, r, q = max(hits, key=lambda h: h[0])
    if r < 0.85 and sum(h[0] > score - 1e-9 for h in hits) > 1:
        return None  # its number was misread, and more than one of the line fits as well
    return q if r >= 0.85 or _fit(q, objs) >= 0.6 else None


def _fit(q, objs):
    """How well read objectives (texts) fit a quest, 0..1."""
    if not objs or not q["objs"]:
        return 0
    return sum(max(_ratio(_words(o["text"]), _words(t)) for t in objs) >= 0.8 for o in q["objs"]) / len(q["objs"])


def amount_at(o, x):
    """An objective's amount when it's quest number x with that giver (Brown Bear, Bucko, Riley, Honey Bee grow)."""
    def p(c):
        cent = lambda v: math.floor((v * c + 0.5) / 100) * 100
        done = x - 1
        base = cent(2500) + done * cent(5000)
        req = base + (cent(1e13) - base) * (done / 1000) ** (4 if done < 1000 else 2)
        step = 10 ** max(math.floor(math.log10(req)) - 1, 1)
        return round(req / step) * step
    if not o.get("formula"):
        return o.get("amount")
    return eval(o["formula"], {"__builtins__": {}}, {"X": x, "floor": math.floor, "P": p})


def number_of(q, needs):
    """Which number a growing quest is (X), from the amounts its objectives read; None if they don't agree."""
    pairs = [(o, n) for o, n in zip(q["objs"], needs) if o.get("formula") and n]
    if not pairs:
        return None
    best = max(range(1, 1500), key=lambda x: sum(abs(amount_at(o, x) - n) <= 0.02 * n for o, n in pairs))
    good = sum(abs(amount_at(o, best) - n) <= 0.02 * n for o, n in pairs)
    return best if good * 2 > len(pairs) else None


def _int(s):
    s = _digits((s or "").replace("O", "0").replace("o", "0"))
    return int(s) if s else None


def progress(text):
    """(have, need) from an objective's "8,276,299/10,000,000"; None for what isn't there."""
    m = re.search(r"([\d.,Oo]+)\s*/\s*([\d.,Oo]+)", text or "")
    return (_int(m[1]), _int(m[2])) if m else (None, None)


FIELDS = ("Sunflower", "Dandelion", "Mushroom", "Blue Flower", "Clover", "Strawberry", "Spider", "Bamboo",
          "Pineapple", "Stump", "Cactus", "Pumpkin", "Pine Tree", "Rose", "Mountain Top", "Coconut", "Pepper")
# (the first line first: goals whose words say something else, like "Pop 500 Level 5+ Blooms" or 'Complete 2 "Collect Spider
# Field Pollen" Quests in Robo Bear's Challenge'. An unknown quest with one of them fed a bee Treats; 2026-12-25)
_TYPES = (("robo_challenge", r"robo bear'?s? challenge|robo part(?:y|ies)|\bcogs?\b"), ("ant_challenge", r"ant (?:challenge|field)"),
          ("honey", r"honey from bloom"), ("donate", r"^\W*obtain .*\bto(?: give\b|\W*$)"),
          ("other", r"^\W*(?:pop\b(?!.*puffshroom)|share\b|convert\b)|\bbeams?\b|\bbeacon\b|from stick bug|hive combo|hub field"),
          ("mob", r"defeat|kill|slay|destroy"), ("petal", r"petal"), ("puffshroom", r"puffshroom"), ("goo", r"\bgoo\b"),
          ("nectar", r"nectar"), ("sprout", r"sprout"), ("craft", r"^\W*craft"), ("feed", r"^\W*feed"),
          ("donate", r"donate"), ("planter", r"harvest|planter"), ("dispenser", r"dispenser"),
          ("booster", r"field booster"), ("memory_match", r"memory match"), ("level", r"raise|level"),
          ("discover", r"discover"), ("hatch", r"hatch"), ("buy", r"purchase|\bbuy\b"), ("equip", r"^\W*equip"),
          ("use", r"^\W*use\b"), ("pollen", r"\bpollen\b"), ("token", r"token"), ("honey", r"\bhoney\b"))


def classify(text):
    """An objective nobody has in the library, as data: at least {"text", "type", "amount"}."""
    t = (text or "").lower()
    kind = next((k for k, p in _TYPES if re.search(p, t)), "other")
    have, need = progress(text)
    said = re.search(r"\d[\d,.]*", re.split(r"[\d,.O]+\s*/", text or "")[0])
    o = {"text": text, "type": kind, "amount": need or (_int(said[0]) if said else None)}
    field = next((f for f in FIELDS if f.lower() in t), None)
    colour = next((c for c in ("white", "red", "blue") if re.search(rf"\b{c} (?:pollen|flower)", t)), None)
    if kind == "goo" and re.search(r"blue flowers", t):
        field = None
    if kind == "petal":
        from .quests import PETAL_FIELD
        field = field or next((f for c, f in PETAL_FIELD.items() if re.search(rf"\b{c}\b", t)), None)
    if field and kind not in ("mob", "robo_challenge"):
        o["field"] = field
    elif colour:
        o["colour"] = colour
    if kind == "other" and re.match(r"\W*convert\b", t):
        o["what"] = "convert"
    if kind == "mob":
        m = re.search(r"(?:defeat|kill|slay|destroy)\s+(?:[\d,.]+\s+|a\s+)?([a-z ]+)", t)
        o["what"] = singular(m[1].strip()) if m else ""
    if kind == "use":
        m = re.search(r"use\s+(?:[\d,.]+\s+|a\s+)?([A-Za-z' -]+)", text)
        o["item"] = m[1].strip().title() if m else ""
    return o


def singular(w):
    w = w.lower().strip(" .")
    for a, b in (("werewolves", "werewolf"), ("werewolfs", "werewolf"), ("mantises", "mantis"), ("rhino beetle", "rhino"),
                 ("jellies", "jelly"), ("berries", "berry")):
        w = w.replace(a + "s", b).replace(a, b)
    return w[:-1] if w.endswith("s") and not w.endswith(("ss", "mantis")) else w


def understand(giver, title, objs):
    """A quest as the log shows it -> as it really is. objs: [{"text", "done"}]. Returns {"giver", "name", "title", "n",
    "of", "known", "note", "quest", "objs": [library objective + {"have", "need", "done"}]}. A known quest's amounts come
    from the library; only progress is read, and a progress that can't be (over 100%) is None, not trusted."""
    texts = [o["text"] for o in objs]
    q = find(title, giver, texts) or find(title, None, texts)
    g = LIB.get(giver, {})
    out = {"giver": q["giver"] if q else giver, "title": q["name"] if q else title or "", "known": bool(q), "note": "",
           "quest": q, "n": None, "of": None, "objs": []}
    out["name"] = giver_name(out["giver"])
    if q and q.get("year", BEESMAS_YEAR) < BEESMAS_YEAR:
        q = None  # the decorations come back every year under the same names, with other goals (2026-12-25)
        out.update(quest=None, known=False)
    if not q:
        out["note"] = "Not a quest I know: going by what the log says" if title or objs else ""
        for o in objs:
            c = classify(o["text"])
            have, need = progress(o["text"])
            out["objs"].append({**c, "need": c["amount"], "done": bool(o.get("done")),
                                "have": have if have is None or not c["amount"] or have <= c["amount"] else None})
        return out
    if not q["pool"] and out["giver"] in LIB:
        out["n"], out["of"] = q["n"], len(LIB[out["giver"]]["quests"])
    # Each library objective takes the read line most like it, the surest pair first (in the library's order "Use 100 Field
    # Dice" took the line of the Loaded Dice, and was done)
    fits = sorted(((_ratio(_words(want["text"].replace("{amount}", " ")), _words(o["text"])), -i, -j)
                   for i, want in enumerate(q["objs"]) for j, o in enumerate(objs)), reverse=True)
    line = {}
    for r, i, j in fits:
        if r >= 0.7 and -i not in line and -j not in line.values():
            line[-i] = -j
    pairs = [(want, objs[line[i]] if i in line else None) for i, want in enumerate(q["objs"])]
    read = [progress(b["text"])[1] if b else None for _, b in pairs]
    x = number_of(q, read)
    if x:
        out["n"] = x
    notes = []
    for (want, got), total in zip(pairs, read):
        need = amount_at(want, x) if x and want.get("formula") else want.get("amount") or total
        have, done = progress(got["text"])[0] if got else None, bool(got and got.get("done"))
        if have is not None and need and have > need * 1.001:
            notes.append(f"progress {have:,} of {need:,} can't be right")
            have = None
        if done:
            have = need
        elif have is not None and need and have >= need:
            have = None  # full but not "Complete!": one of the two was misread
        out["objs"].append({**want, "text": want["text"].replace("{amount}", f"{need:,}" if need else "some"), "need": need,
                            "have": have, "done": done, "seen": got is not None})
    if any(b is None for _, b in pairs):
        notes.append("some objectives weren't read")
    out["note"] = "; ".join(notes)
    return out


def after(giver, n):
    """The next quest of a line, or None (the last one, a pool, or an unknown number)."""
    return next((q for q in LIB.get(giver, {}).get("quests", []) if n and q["n"] == n + 1), None)


def future(giver, n, most=99):
    return [q for q in LIB.get(giver, {}).get("quests", []) if n and n <= q["n"] < n + most]


def coming(item, at):
    """Where the next `item` rewards come from. at: {giver: the number of the quest you're on}. Nearest first."""
    return sorted(({"from": f"{giver_name(g)} quest {q['n']}", "in": q["n"] - n} for g, n in at.items()
                   for q in future(g, n) if q["rewards"].get(item)), key=lambda c: c["in"])


def wanted(at, ahead=3):
    """{item: how many} the quests you're on and the next few use up (used, donated, handed in, fed), so nothing else
    spends them first."""
    out = {}
    for g, n in at.items():
        for q in future(g, n, ahead):
            for o in q["objs"]:
                it = o.get("item") or o.get("what")
                if o["type"] in ("use", "donate", "feed") and it and o.get("amount"):
                    out[it] = out.get(it, 0) + o["amount"]
            for it, k in (q.get("takes") or {}).items() if isinstance(q.get("takes"), dict) else ():
                out[it] = out.get(it, 0) + k
    return out


if __name__ == "__main__":  # self-check: python -m hivemind.questbook
    O = lambda *t: [{"text": s, "done": s.rstrip().endswith("Complete!")} for s in t]
    u = understand("brownBear", "Coco-Pepp-Clove-Pine", O(
        "Collect 8,000 Pollen from the Coconut Field. 0/81,000", "Collect 81,000 Pollen from the Pepper Patch. 7,025/81,000",
        "Collect 81,000 Pollen from the Clover Field. Complete!", "Collect 81,000 Pollen from the Pine Tree Forest. Complete!"))
    assert u["known"] and [o["need"] for o in u["objs"][:2]] == [81000, 81000] and [o["done"] for o in u["objs"]] == [False, False, True, True], u
    assert find("Star Journey 2", "onett")["n"] == 2 and find("Star Journey", "onett") is None
    assert find("Pretty Pumpklns")["giver"] == "blackBear" and find("Some Unknown Event Quest") is None
    u = understand("blackBear", "Pretty Pumpkins", O("Collect 10,000,000 Pollen from the Pumpkin Patch. 82,762,990/10,000,000"))
    assert u["objs"][0]["have"] is None and u["objs"][0]["need"] == 10_000_000 and "can't be right" in u["note"], u
    u = understand("blackBear", "Zzz Not Real", O("Collect 500 Red Pollen. 20/500", "Defeat 3 Rhino Beetles. 1/3"))
    assert not u["known"] and u["objs"][0]["colour"] == "red" and u["objs"][1]["what"] == "rhino", u
    assert after("motherBear", 9)["n"] == 10 and after("motherBear", 14) is None and after("motherBear", None) is None
    assert {c["from"] for c in coming("Star Egg", {"motherBear": 3, "pandaBear": 20})} == {"Mother Bear quest 10", "Panda Bear quest 22"}
    for q in QUESTS:  # every title finds itself
        r = find(q["name"], q["giver"], [o["text"] for o in q["objs"]])
        assert r and _norm(r["name"]) == _norm(q["name"]), (q["giver"], q["name"], r and r["name"])
    print("questbook ok:", len(QUESTS), "quests")
