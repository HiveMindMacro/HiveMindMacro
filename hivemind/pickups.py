"""Pickup tracker: reads the game's message feed (the blue banners at the bottom right: "+12 Coconuts (from
Coconut Dispenser)") while the macro runs, and keeps your inventory counts up to date between Player Snapshots
(What Next? uses them), plus a list of what was picked up for the log and the hourly report.

The feed stacks the same item: pick up 2 Treats ("+2 Treats"), then an Oil, then another Treat, and the Treat
banner moves to the bottom showing "+3 Treats". A banner that's still showing and grows counts only the
difference (here +1, not +3); a banner that went away and comes back is a new pickup (owner, 2026-12-08)."""
import json
import re
import threading
import time
from difflib import get_close_matches

import numpy as np

from . import ocr

BLUE = np.array([35, 87, 165])
_LINE = re.compile(r"^([+-])\s*(\d[\d,\. ]*?)\s+([^\d\s].*?)\s*(?:\((?:from|x).*)?$", re.I)  # "+1 720 Honey": OCR spaces
_SKIP = ("honey", "pollen", "bond", "ticket from")  # honey/pollen aren't items; they're read elsewhere
_LOCK = threading.RLock()  # the banners are read on another thread than the macro's
GONE_AFTER = 4.0  # seconds a banner can be missing (read misses, flicker) before it counts as gone


def _file():
    from .scan import folder
    return folder() / "pickups.json"


def load():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"since": None, "delta": {}, "log": [], "gear": []}


def save(st):
    from .app import write_json
    write_json(_file(), st)  # (in one go: a half written file read as "nothing picked up")


def reset(since):
    """A new Player Snapshot is the new baseline: counts picked up before it are in it already."""
    with _LOCK:
        save({"since": since, "delta": {}, "log": [], "gear": []})


def singular(name, known=()):
    """"Coconuts" -> "Coconut", "Royal Jellies" -> "Royal Jelly", snapped to an inventory name you have."""
    from .crafting import _SINGULAR
    n = re.sub(r"\s+", " ", name.strip(" .!"))
    n = _SINGULAR.get(n, n)
    if n not in known:
        for a, b in (("ies", "y"), ("es", ""), ("s", "")):
            if n.endswith(a) and n[:-len(a)] + b in known:
                return n[:-len(a)] + b
        m = get_close_matches(n, list(known), n=1, cutoff=0.85)
        if m:
            return m[0]
        if n.endswith("s") and not n.endswith("ss"):
            n = n[:-1]
    return n


def match_item(text, known):
    """The item a feed line names, only if it's one you have (snapshot Inventory) or gear: "Blueberries rom Pine
    Tree Fore" -> "Blueberry". The line's first words are tried, longest first, because what follows ("from
    Werewolf") is often mangled. Honey and pollen lines, and garbage ("Hpney", "oney rom ..."), give None."""
    words = re.sub(r"[()\[\]]", " ", text).split()
    for n in range(min(4, len(words)), 0, -1):
        cand = " ".join(words[:n])
        if cand.lower().startswith(("hon", "pollen")):
            return None
        s = singular(cand, known)
        if s in known:
            return s
    return None


def feed_lines(g):
    """OCR of the message feed's banners, bottom first, or [] when no banner is up (a colour check first, so
    the OCR only runs when there's something to read)."""
    # only the banners' own column (340 px at the right edge): with the Rose Field's brambles beside it, none was read (2026-12-25)
    x0, y0 = g.w - int(365 * max(1, g.h / 1009)), int(g.h * 0.45)
    img = g.shot(x0, y0, g.w - x0, g.h - y0 - 8)
    blue = (np.abs(img[..., :3].astype(int) - BLUE).sum(-1) < 60)
    if blue.sum() < 2000:
        return []
    lines = ocr.read(img, scale=1.5)
    return [t for t, (x, y, w, h) in sorted(lines, key=lambda l: -l[1][1])]


_OWNABLE = []


def ownables():
    """Planter and gear names (What Next?'s data). For these only owning counts, not how many: placing and
    harvesting a planter you already have changes nothing; one never seen before is new (owner, 2026-12-09)."""
    if not _OWNABLE:
        try:
            from .whatnext import knowledge
            _OWNABLE.extend(g["name"] for g in knowledge().get("gear", []))
        except Exception:
            pass
    return set(_OWNABLE)


def owned_from(acc):
    """What a snapshot says you own of those: Inventory items, planters (also out in fields), gear circles."""
    out = {k for k, v in (acc.get("items") or {}).items() if v}
    out |= {e.get("name", "") for e in (acc.get("gear") or []) + (acc.get("equipment") or []) if isinstance(e, dict)}
    try:
        from . import planters
        # the plain type too: What Next? calls the Planter of Plenty that
        out |= {n for p in planters.owned_types(acc) if p for n in (p, planters.item_name(p))}
    except Exception:
        pass
    return out


class Tracker:
    def __init__(self):
        self.seen = {}  # item -> (count on its banner, last time seen)

    def update(self, g, known=(), log=None, owned=()):
        """Read the feed once; record new pickups. Returns [(item, how many more)]. owned: planters and gear
        you're known to have (owned_from(snapshot)); a planter/gear banner for one of those is ignored, one
        for something new is recorded once as newly owned."""
        now = time.time()
        got = {}
        own = ownables()
        for t in feed_lines(g):
            m = _LINE.match(t.strip())
            if not m or any(s in t.lower() for s in _SKIP):
                continue
            thing = match_item(m.group(3), own)
            if thing:  # a planter or gear: only something you didn't have before counts, once
                if m.group(1) == "+" and thing not in owned and thing not in load().get("gear", []):
                    with _LOCK:
                        st = load()
                        st.setdefault("gear", []).append(thing)
                        st["delta"][thing] = 1
                        st["log"] = (st["log"] + [[round(now), thing, 1, "new"]])[-2000:]
                        save(st)
                    if log:
                        log(f"New: {thing}", "ok")
                continue
            try:
                n = int(float(re.sub(r"[ ,]", "", m.group(2))))
            except ValueError:
                continue
            item = match_item(m.group(3), set(known) - own)
            if not item:
                continue  # honey, pollen, or OCR too mangled to name a real item (most of the feed overnight)
            if m.group(1) == "-":  # "-25 Gumdrops": spent (a separate key, so it stacks like pickups do)
                item = "-" + item
            got[item] = max(got.get(item, 0), n)
        new = []
        for item, n in got.items():
            prev = self.seen.get(item)
            if prev and now - prev[1] <= GONE_AFTER:
                d = n - prev[0] if n > prev[0] else 0  # the same banner grew (or didn't)
            else:
                d = n  # a new banner
            self.seen[item] = (max(n, prev[0]) if prev and now - prev[1] <= GONE_AFTER else n, now)
            if d > 0:
                new.append((item, d))
        new = [(i[1:], -d) if i.startswith("-") else (i, d) for i, d in new]
        if new:
            for item, d in new:
                record(item, d)
            if log:
                log("; ".join(("Picked up " if d > 0 else "Used ") + f"{abs(d)} {i}" for i, d in new), "info")
        return new


def record(item, d, why=""):
    """Count d more (or, negative, fewer) of an item: from the feed, or when the macro uses one itself
    (an egg in the hatcher, a Wind Shrine donation, a planter placed or harvested). What was spent can come from both, the
    macro (with a why) and the game's banner: within a minute, the same number of the same item counts once."""
    try:
        with _LOCK:
            st, now = load(), time.time()
            twin = next((e for e in reversed(st["log"]) if e[1:3] == [item, d] and now - e[0] < 60 and len(e) == (3 if why else 4)), None)
            if twin:
                twin[3:] = [why or twin[3], "banner"]
            else:
                st["delta"][item] = st["delta"].get(item, 0) + d
                st["log"] = (st["log"] + [[round(now), item, d] + ([why] if why else [])])[-2000:]
            save(st)
    except Exception:
        pass  # bookkeeping must never stop the macro


def event(text):
    """Something worth knowing that isn't a count (a new amulet offered, ...): kept with the pickups."""
    try:
        with _LOCK:
            st = load()
            st.setdefault("events", []).append([round(time.time()), text])
            st["events"] = st["events"][-200:]
            save(st)
    except Exception:
        pass


def live_items(acc):
    """The snapshot's item counts plus what was picked up since it was taken."""
    items = dict(acc.get("items") or {})
    st = load()
    if st.get("since") and st["since"] != acc.get("time"):
        return items  # picked up since an older snapshot: those counts don't belong to this one
    for k, d in st.get("delta", {}).items():
        if isinstance(items.get(k), (int, float)):
            items[k] = items[k] + d
        elif k not in items:
            items[k] = d
    return items


def summary(since, until=None):
    """{item: count} picked up in [since, until)."""
    out = {}
    for t, item, d, *_ in load().get("log", []):
        if t >= since and (until is None or t < until):
            out[item] = out.get(item, 0) + d
    return out


if __name__ == "__main__":
    # The feed stacks: "+2 Treats", then "+1 Oil", then "+3 Treats" counts 3 Treats, not 5.
    class G:
        w, h = 1920, 1009

    tr, lines, saved = Tracker(), [], {}
    globals().update(feed_lines=lambda g: list(lines), save=lambda st: None,
                     load=lambda: saved.setdefault("st", {"since": None, "delta": {}, "log": [], "gear": []}))
    known = {"Treat", "Oil", "Coconut", "Royal Jelly"}
    for frame in (["+2 Treats"], ["+2 Treats", "+1 Oil"], ["+1 Oil", "+3 Treats"], ["+3 Treats"],
                  ["+12 Coconuts (from Coconut Dispenser)", "Activated \"Coconut Field Boost\""], ["-1 Oil"]):
        lines[:] = frame
        tr.update(G(), known)
    assert saved["st"]["delta"] == {"Treat": 3, "Oil": 0, "Coconut": 12}, saved["st"]["delta"]
    # planters/gear: one you have changes nothing (placing, harvesting); a new one counts once
    _OWNABLE[:] = ["Pesticide Planter", "Petal Planter", "Diamond Mask"]
    for frame in (["-1 Pesticide Planter"], ["+1 Pesticide Planter"], ["+1 Petal Planter"], ["+1 Petal Planter"],
                  ["-1 Petal Planter"]):
        lines[:] = frame
        tr.update(G(), known, owned={"Pesticide Planter"})
    assert "Pesticide Planter" not in saved["st"]["delta"] and saved["st"]["delta"]["Petal Planter"] == 1
    assert saved["st"]["gear"] == ["Petal Planter"], saved["st"]
    assert singular("Royal Jellies", known) == "Royal Jelly" and singular("Blueberries") == "Blueberry"
    print("pickups ok")
