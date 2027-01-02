"""Planters: what to plant where (Natro-style manual cycles, or automatic by nectar), remember what's planted
and when, and harvest on time. Nothing happens unless the GUI's "Use planters" switch (planters.enabled) is on.

Field/planter numbers (nectar bonus, growth speed bonus, hours to grow, per field) are Natro Macro's planter
tables (GPL-3.0, see NOTICE.md), extracted to data/planters.json by tools/extract_planters.py. The nectar %
reading and the harvest-interval maths follow Natro's ba_GetNectarPercent / ba_SavePlacedPlanter."""
import json
import re
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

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
FIELD_RECOVERY = 12 * 3600  # default rest for a field after a planter (setting planters.avoidHours; guides say ~48 h)
PRESET_MIN = (80, 90, 90, 90, 40)  # Blue; the 5th (Invigorating) is off by default
DEFAULT_ALLOW = ("Plastic", "Candy", "Blue Clay", "Red Clay", "Tacky", "Pesticide")  # Natro's defaults
# Natro: nectar buff icon colours; the icon fills from the top, 38 px = 100%.
NECTAR_RGB = {"Comforting": (0x7E, 0x9E, 0xB3), "Motivating": (0x93, 0x7D, 0xB3), "Satisfying": (0xB3, 0x98, 0xA7),
              "Refreshing": (0x78, 0xB3, 0x75), "Invigorating": (0xB3, 0x59, 0x51)}



def _quest(ctl):
    """What a quest wants from planters now, {"nectar", "field"}, or None (Auto Progress; "mine": the Quests tab's, quests.run_due)."""
    q = getattr(ctl, "quest_planters", None)
    return q if q and (ctl.cfg("progress.on", False) or q.get("mine") and ctl.cfg("planters.enabled", False)) else None


def _switched_on(ctl):
    return ctl.cfg("planters.enabled", False) and ctl.cfg("planters.mode", "Off") != "Off"


def _on(ctl):
    """Planters are switched on, a quest wants them, or some are still out from a quest (also once it's over, or Auto
    Progress is switched off)."""
    return bool(_switched_on(ctl) or _quest(ctl) or any(e.get("quest") for e in load().get("planted", {}).values()))


def _most(ctl):
    """most(), or when the tab is off: Auto Progress's own number while a quest wants planters, else none (also right after
    the last one of a quest was harvested)."""
    if _switched_on(ctl):
        return most(ctl.cfg)
    if not _quest(ctl):
        return 0
    try:
        return max(1, min(3, int(ctl.cfg("progress.planterSlots", 1) or 1)))
    except (TypeError, ValueError):
        return 1


def most(cfg):
    """Max planters out at once, 1-3 (BSS has 3 planter slots) whatever settings.json says: the GUI box could be
    typed over with any number (owner 2026-12-21), and ?set writes what it's given. Manual: 3, its slots have their
    own switches (the box is an Auto-nectar one, hidden there)."""
    if cfg("planters.mode") == "Manual":
        return 3
    try:
        return max(1, min(3, int(cfg("planters.maxPlanters", 3) or 3)))
    except (TypeError, ValueError):
        return 3

def _notify(ctl, *a, **k):
    """Discord notification through the macro (test controllers have none)."""
    if hasattr(ctl, "notify"):
        ctl.notify(*a, **k)


def _state_file():
    """What this profile has planted where: settings/profiles/<profile>/planters.json."""
    from .scan import folder
    return folder() / "planters.json"


_LOCK = threading.RLock()


def load():
    with _LOCK:  # Windows won't replace a file that another thread is reading (see save)
        try:
            return json.loads(_state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}


def save(s):
    f = _state_file()
    tmp = f.with_suffix(".tmp")  # atomic: a load() during the write read {} = nothing planted
    with _LOCK:
        tmp.write_text(json.dumps(s, indent=1), encoding="utf-8")
        for n in range(20):
            try:
                tmp.replace(f)
                return
            except PermissionError:  # an antivirus or backup has it open for a moment
                if n == 19:
                    raise
                time.sleep(0.05)


def _change(fn):
    """Load, fn(state), save, in one go. Every change goes through here: the macro's round, the page's buttons, the
    monitor's clock and Discord each kept their own copy, and the last to save undid the others' (Clear came back).
    Never held while the game is being driven. Returns the state."""
    with _LOCK:
        st = _migrate(load())
        fn(st)
        save(st)
        return st


def item_name(ptype):
    """What the Inventory calls it: "Tacky Planter", but "The Planter Of Plenty"."""
    return ptype if ptype.lower().startswith("planter") else f"{ptype} Planter"


def _type(name):
    """An Inventory row's planter type: "Tacky Planter" -> "Tacky", "The Planter Of Plenty" -> "Planter of Plenty"."""
    t = re.sub(r"^\s*the\s+|\s*planter\s*$", "", name, flags=re.I).strip()
    return _POP["planter"] if t.lower() == _POP["planter"].lower() else t


def owned_planters():
    """Planter counts from this profile's last Player Snapshot, {} if never taken."""
    from .scan import account_file
    try:
        acc = json.loads(account_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in acc.get("items", {}).items() if "planter" in k.lower()}


def owned_types(acc=None):
    """Planter types you have: in the snapshot's Inventory, planted right now, or ever placed by the macro
    (a planter out in a field isn't in your Inventory, so a snapshot alone missed them, 2026-12-08)."""
    items = (acc or {}).get("items") if acc else None
    names = [k for k in (items or owned_planters()) if "planter" in k.lower()]
    st = load()
    return ({_type(k) for k in names} | {p.get("type") for p in st.get("planted", {}).values()}
            | set(st.get("owned", []))) - {None, ""}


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


# The buff tooltip's digits as pictures (14 x 20), cut from real tooltips (2026-12-09): Windows OCR kept misreading
# this font's 8 ("a", "s", "9", or nothing), so the time is read by matching digit shapes, OCR only as a fallback.
_DIGITS = None


def _digit_glyphs():
    global _DIGITS
    if _DIGITS is None:
        from pathlib import Path
        z = np.load(Path(__file__).resolve().parent / "data" / "tooltip_digits.npz")
        _DIGITS = {k: z[k] for k in z.files}
    return _DIGITS


def _run(mask, gap=3):
    idx = np.nonzero(mask)[0]
    if not len(idx):
        return None
    end = idx[0]
    for i in idx[1:]:
        if i - end > gap:
            break
        end = i
    return idx[0], end + 1


def _tooltip_rect(a):
    """Just the tooltip's dark rectangle: the box finder can take in a lot of the game around it."""
    dark = a[..., :3].max(-1) < 75
    r = _run(dark[:, : max(40, a.shape[1] // 4)].mean(1) > 0.3)
    if not r:
        return a
    c = _run(dark[r[0]:r[1]].mean(0) > 0.3, gap=6)
    return a[r[0]:r[1], c[0]:c[1]] if c else a[r[0]:r[1]]


def _time_by_shapes(box):
    """Seconds left from the tooltip's time line, read by digit shapes, or None. The lowest text line whose
    characters make a valid H:MM:SS wins."""
    glyphs = _digit_glyphs()
    a = _tooltip_rect(box).astype(int)
    on_rows = (a[..., :3].min(-1) >= 200).sum(1) > 1
    lines, start = [], None
    for y, v in enumerate(list(on_rows) + [False]):
        if v and start is None:
            start = y
        elif not v and start is not None:
            if 6 <= y - start <= 30:
                lines.append((start, y))
            start = None
    for y0, y1 in lines[::-1][:3]:
        on = a[y0:y1, :, :3].min(-1) >= 170
        h = on.shape[0]
        cols, spans, st = on.sum(0) > 0, [], None
        for x, v in enumerate(list(cols) + [False]):
            if v and st is None:
                st = x
            elif not v and st is not None:
                spans.append((st, x))
                st = None
        digits = [(x0, x1) for x0, x1 in spans if on[:, x0:x1].sum() > h * 1.6 and x1 - x0 <= h]
        if not 5 <= len(digits) <= 6:
            continue
        out, worst = "", 0.0
        for x0, x1 in digits:
            g = on[:, x0:x1]
            ys = np.nonzero(g.any(1))[0]
            g = np.asarray(Image.fromarray((g[ys.min():ys.max() + 1] * 255).astype(np.uint8)).resize((14, 20), Image.BILINEAR)) / 255
            dist = {d: float(np.abs(g - t).mean()) for d, t in glyphs.items()}
            d = min(dist, key=dist.get)
            out, worst = out + d, max(worst, dist[d])
        hh, mm, ss = int(out[:-4]), int(out[-4:-2]), int(out[-2:])
        if worst < 0.25 and hh < 24 and mm < 60 and ss < 60:
            return hh * 3600 + mm * 60 + ss
    return None


HOUR_LOOKALIKE = {"a": 8, "s": 8, "S": 8, "B": 8, "e": 8, "o": 0, "O": 0, "D": 0, "l": 1, "I": 1, "i": 1, "z": 2,
                  "Z": 2, "q": 9, "g": 9}


# the last thing each nectar does, on the line above its time (Invigorating's was never seen in the log)
NECTAR_LAST = {"Comforting": "convert rate at hive", "Motivating": "bee ability rate", "Satisfying": "honey at hive",
               "Refreshing": "unique instant conversion"}


def _title_is(text, name):
    """The tooltip is this nectar's: its first words name it, misspellings allowed ("Motlvating Nectar"), or, when the
    title came out as junk, its last two effects are this nectar's ("White Pollen | Honey At Hive" = Satisfying)."""
    from difflib import SequenceMatcher
    lines = text.split("|")
    words = [re.sub(r"[^a-z]", "", w.lower()) for w in lines[0].split()[:3]]  # junk can come first
    if any(SequenceMatcher(None, w, name.lower()).ratio() >= 0.6 for w in words if w):
        return True
    said = [re.sub(r"[^a-z ]", "", ln.lower()).strip() for ln in lines]
    said = [ln.removeprefix("x ") for ln in said if len(ln) > 3]
    if name not in NECTAR_LAST or len(said) < 2 or not re.search("oll|red|blue|white", said[-2]):
        return False
    # lines are often cut off at the end ("Convert Rate A"): compared with as much of the real one
    like = {n: SequenceMatcher(None, said[-1], s[:max(8, len(said[-1]))]).ratio() for n, s in NECTAR_LAST.items()}
    return like[name] >= 0.7 and like[name] == max(like.values())


def _hms(line):
    """Seconds of a time left like "9:09:36", also with the colons read as something else or not at all ("23,58/49",
    "21:1803", "205117"), else None. Nothing else may be on the line. Five digits in a row are a time with one lost."""
    m = re.fullmatch(r"\W*(\d{1,2})([\s:.,;/]*)([0-5]\d)([\s:.,;/]*)([0-5]\d)\W*", line)
    if not m or int(m[1]) > 23 or (len(m[1]) == 1 and not m[2] and not m[4]):
        return None
    return int(m[1]) * 3600 + int(m[3]) * 60 + int(m[5])


def _tooltip_time(box):
    """(seconds, text read) of the time left on a buff tooltip's last line ("9:09:36"), or (None, text). Only the
    white lettering is read (the see-through tooltip let the ground behind spoil the last line). OCR is unsteady
    on it (colons dropped, "8" read as "s", 06 vs 08 between settings), so it's read at several brightness
    cut-offs and zooms and the time most of them agree on wins."""
    import re
    from collections import Counter
    votes, text = Counter(), ""
    try:
        shaped = _time_by_shapes(box)
    except Exception:
        shaped = None
    # the last try is Paddle's (Text reading: Optimized), only when Windows read no time at all
    for thr, zoom, pad in ((225, 2, 0), (225, 3, 0), (200, 3, 0), (240, 2, 0), (170, 2, 0), (225, 2, 1)):
        if pad and (votes or ocr.MODE() != "Optimized"):
            break
        b = np.where(box[..., :3].min(-1) >= thr, 0, 255).astype(np.uint8)
        lines = [t for t, _ in ocr.read(np.pad(np.dstack([b] * 3), ((10, 10), (10, 10), (0, 0)), constant_values=255),
                                        scale=zoom, paddle=bool(pad))]
        text = text or " | ".join(lines)
        for line in reversed(lines):
            # an hour read as a look-alike letter ("a 51:56" for 8:51:56): only a lone letter right before mm:ss
            m = re.fullmatch(r"\s*([A-Za-z])\s*[:.]?\s*(\d\d)\D+(\d\d)\s*", line)
            if m and m.group(1) in HOUR_LOOKALIKE:
                line = f"{HOUR_LOOKALIKE[m.group(1)]}:{m.group(2)}:{m.group(3)}"
            nums = re.findall(r"\d+", line)
            secs = _hms(line)
            if secs is None and len(nums) == 3 and int(nums[0]) < 24 and int(nums[1]) < 60 and int(nums[2]) < 60 \
                    and len(nums[2]) == 2:
                secs = int(nums[0]) * 3600 + int(nums[1]) * 60 + int(nums[2])
            if secs is not None:
                votes[secs] += 1
                break
            if nums:
                break  # the last line with numbers isn't a time
    if shaped is not None:  # the digit shapes are the reliable reading; OCR still gives the title for the check
        return shaped, text
    if not votes:
        return None, text
    return votes.most_common(1)[0][0], text


NECTAR_FULL = 24 * 3600  # a nectar buff lasts up to 24 hours: its time left / 24 h is its % (BSS wiki "Nectar")
# Nectar is read only when a planter is about to go out, and a reading this recent is reused (owner, 2026-12-11:
# it was hovered every round between gathers). A 24 h buff barely moves in 30 min.
NECTAR_EVERY = 30 * 60
_nectar_read = [0.0, {}]  # [when, {nectar: %}]


def nectar_by_hover(g, ctl):
    """Your nectar % read the reliable way (owner, 2026-12-09): the mouse rests on each nectar icon in the buff
    row and its tooltip's time left ("9:09:36") gives the %. A nectar whose icon isn't there is 0%. {nectar: %}.
    Hive Mind's window isn't touched here: the Redetect button minimizes it through Api._on_roblox (minimizing it
    with ShowWindow left the page blank)."""
    from . import vision as V, win
    try:
        g.refresh()
        g.focus()
        ctl.sleep(0.3)
        from .scan import _tooltip_box
        oy = g.offset()
        out = {n: 0.0 for n in NECTAR_RGB}
        win.mouse_move(g.x + g.w // 2, g.y + g.h // 2)  # nothing hovered: the "before" picture
        ctl.sleep(0.3)
        area = (0, oy + V.ICON_ROW, min(g.w, 1100), 420)
        before = g.shot(*area)
        def locate(rgb):  # where the icon is right now (buffs come and go and the row shifts); 3 looks
            for k in range(3):
                row = g.shot(0, oy + 30, min(860, g.w), 52).astype(int)
                ys, xs = np.nonzero(np.all(np.abs(row - rgb) <= 6, axis=-1))
                if len(xs):
                    return (int(xs[ys.argmin()]) // V.ICON) * V.ICON + V.ICON // 2
                ctl.sleep(0.2)
            return None

        y = oy + V.ICON_ROW + V.ICON // 2

        def read_once(name, rgb):  # one hover of the icon: (seconds left or None, text, icon gone)
            x = locate(rgb)  # the mouse is off the icons already (below the row): no trip across the screen
            if x is None:
                return None, "", True
            win.mouse_move(g.x + x - 6, g.y + y - 4)
            ctl.sleep(0.05)
            win.mouse_glide(g.x + x, g.y + y)
            text, secs = "", None
            for _ in range(6):  # the tooltip shows a moment after the mouse arrives
                ctl.sleep(0.25)
                shot = g.shot(*area)
                box = _tooltip_box(shot, before)  # just the dark tooltip that appeared, however tall
                if box is None:
                    # Over dark scenery the see-through tooltip barely changes the picture (Pine Tree's trees,
                    # 2026-12-11: shown on screen, found 0 times): read the spot under the icon where it shows.
                    # The time reader only looks at white lettering, so the scenery behind doesn't matter.
                    top = y + V.ICON // 2 - area[1]
                    box = shot[max(0, top):top + 150, max(0, x - 170):x + 170]
                secs, text = _tooltip_time(box)
                if secs is not None and not _title_is(text, name):
                    secs = None  # another buff's tooltip ("Puppy Love"): the row moved under the mouse
                    break
                if secs is not None:
                    break
            # straight down off the icon, past the menu buttons under the buff row (their labels pop up on hover)
            win.mouse_move(g.x + x, g.y + y + V.ICON * 3)
            ctl.sleep(0.2)
            return secs, text, False

        for name, rgb in NECTAR_RGB.items():
            # Each icon is hovered twice, then on to the next (owner, 2026-12-11: it kept going back to the same
            # icon up to 4 times). OCR misreads a digit now and then (8:50 as 9:50, 66% as 21%): only when the two
            # reads disagree by more than 2 minutes is there a third hover, and the two that agree win.
            reads, secs, text, gone = [], None, "", False
            for i in range(3):
                if i == 2 and len(reads) < 2:
                    break  # the third hover is only for settling two reads that disagree
                r, text, gone = read_once(name, rgb)
                if gone:
                    break
                if r is None:
                    continue
                agree = [v for v in reads if abs(v - r) <= 120]
                reads.append(r)
                if agree:
                    secs = (agree[0] + r) // 2
                    break
            if secs is None and reads:
                secs = sorted(reads)[(len(reads) - 1) // 2]  # one read: it; none agree: the middle (or lower) one
            if gone and not reads:
                continue  # no icon (looked three times): none of that nectar
            if secs is not None:
                out[name] = round(min(100.0, secs / NECTAR_FULL * 100), 1)
            else:
                ctl.log(f"Couldn't read the {name} nectar's time (read {text[-200:]!r})", "warn")
                out[name] = None
        return out
    finally:
        win.mouse_move(g.x + g.w // 2, g.y + g.h // 2)  # off the icons


def _allowed_planters(ctl):
    # with the ones out in a field when the snapshot ran, which it can't see: they were never planted again
    inv = owned_planters()
    owned = owned_types() if inv else ()
    # (one-time ones only from the snapshot: once planted they're used up; no snapshot: assume yes)
    have = lambda p: not inv or any(k.lower().startswith(p.lower()) for k in (inv if p in ONE_TIME else owned))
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
    Planter types and fields already in use are skipped. Guides (bssmeta planters, Blue Hive Guide): never replant a
    field back to back (Planters › Rest fields between planters, 12 h by default) and keep planters out of the fields you gather in (your bees sip
    from them), so those are only picked when the nectar has no other field; among recently used ones, the oldest.
    Above their minimums, nectars go by need: (1 - (% / 100) ** 0.7) weighted by priority (the nectar bonus
    grows like (hours left / 24) ** 0.7, so a low nectar gains the most)."""
    pr, fields, allow = _priority(ctl), _allowed_fields(ctl), _allowed_planters(ctl)
    # a planter on the skip list (not in the inventory / refused, for an hour) isn't an option: the next best one
    # fills the slot (it used to be planned anyway and then skipped, leaving the 3rd slot empty, owner 2026-12-20)
    used_types = {e["type"] for e in state.get("planted", {}).values()} | set(state.get("skip", {}))
    used_fields = {e["field"] for e in state.get("planted", {}).values()}
    est = {n: (levels.get(n) or 0) + sum(e.get("est", 0) for e in state.get("planted", {}).values()
                                            if e.get("nectar") == n) for n in NECTARS}
    order = [n for i, n in enumerate(pr) if est[n] < _min(ctl, n, i)]
    need = {n: (1 - i * 0.1) * (1 - (min(100.0, est[n]) / 100) ** 0.7) for i, n in enumerate(pr)}
    order += sorted((n for n in pr if n not in order), key=lambda n: -need[n])
    now = time.time()
    gathering = {ctl.cfg(f"gather.slot{k}.field") for k in (1, 2, 3) if ctl.cfg(f"gather.slot{k}.enabled")}
    used_at = dict(state.get("fieldUsed", {}))
    for n, f in state.get("last", {}).items():  # older state files only kept the last field per nectar
        used_at.setdefault(f, now - 1)
    rest = float(ctl.cfg("planters.avoidHours", FIELD_RECOVERY / 3600) or 0) * 3600 \
        if ctl.cfg("planters.avoidRecent", True) else 0.0  # Planters › Rest fields between planters
    recent = lambda f: max(0.0, rest - (now - used_at[f])) if f in used_at else 0.0  # rest left
    free = _free_slots(ctl, state)
    out = []
    q = _quest(ctl) or {}
    if q.get("field") and q["field"] not in used_fields and free:  # a quest's own field first
        row = next((r for r in options(q["field"]) if r["planter"] in allow and r["planter"] not in used_types), None)
        if row:
            out.append((free.pop(0), row, q["field"], FIELD_NECTAR.get(q["field"])))
            used_types.add(row["planter"])
            used_fields.add(q["field"])
    if q.get("nectar") and q["nectar"] not in {e.get("nectar") for e in state.get("planted", {}).values()}:
        order = [q["nectar"]] + [n for n in order if n != q["nectar"]]
    if q and not _switched_on(ctl):  # only for the quest
        growing = q.get("nectar") in {e.get("nectar") for e in state.get("planted", {}).values()}
        order = order[:0 if growing else 1] if q.get("nectar") else [] if q.get("field") else order
    for nectar in order:
        if not free:
            break
        best = None
        for f in NECTAR_FIELDS[nectar]:
            if f not in fields or f in used_fields:
                continue
            for row in options(f):
                if row["planter"] in allow and row["planter"] not in used_types:
                    key = (f in gathering, recent(f), -score(row))  # smallest wins
                    if best is None or key < best[0]:
                        best = (key, row, f)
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


def add(ptype, field, left, cfg=None):
    """GUI Planted now > Add: a planter you put out yourself, `left` seconds from ready. Into the first free slot, or the
    Manual one set to this planter and field. Returns "" or why not."""
    row = next((r for r in options(field) if r["planter"] == ptype), None)
    if field not in FIELD_NECTAR or not row and ptype not in ONE_TIME:
        return "Pick a planter and a field."
    try:
        left = float(left)
    except (TypeError, ValueError):
        left = -1
    if not 0 <= left <= 72 * 3600:
        return "The time left has to be between 0 and 72 hours."
    why = []

    def change(st):
        free = [s for s in "123" if s not in st["planted"]]
        if any(e["field"] == field for e in st["planted"].values()):
            return why.append(f"There's already a planter in {field} on the list.")
        if not free:
            return why.append("All 3 planter slots are taken. Clear one first.")
        slot = next((s for s in free if cfg and cfg("planters.mode") == "Manual"
                     and (cfg(f"planters.p{s}.type"), cfg(f"planters.p{s}.field")) == (ptype, field)), free[0])
        now, nectar = time.time(), FIELD_NECTAR[field]
        whole = max(left, row["hours"] * 3600 if row else 0, 1)
        st["planted"][slot] = {"type": ptype, "field": field, "nectar": nectar, "planted": now - (whole - left), "harvest_at": now + left,
                               "active": whole - left, "est": round(whole * row["nectar"] / 864, 1) if row else 0}
        st["tick"] = now  # (nobody ticked while nothing was out: what it has grown would count as time offline)
        st["owned"] = sorted(set(st.get("owned", [])) | {ptype})
        st.setdefault("last", {})[nectar] = field
        st.setdefault("fieldUsed", {})[field] = now
    _change(change)
    return "".join(why)


def clear_all():
    """GUI Planted now > Clear all: forget every planter that's out."""
    _change(lambda st: st["planted"].clear())


def edit(slot, action):
    """GUI Planted now buttons: "clear" forgets the planter (it's not harvested), "plus"/"minus" move its
    harvest time 10 minutes, "ready" makes it due now. Returns False if nothing is planted in that slot."""
    done = []

    def change(st):
        e = st["planted"].get(str(slot))
        now = time.time()
        if not e or action not in ("clear", "plus", "minus", "ready"):
            return
        done.append(1)
        if action == "clear":
            del st["planted"][str(slot)]
        elif action == "ready":
            e["harvest_at"] = min(e["harvest_at"], now)
        else:
            e["harvest_at"] = max(e.get("planted", now), e["harvest_at"] + (600 if action == "plus" else -600))
    _change(change)
    return bool(done)


def skipped():
    """The skip list for the GUI / ?planters: [{type, left (seconds until it's tried again)}]."""
    now = time.time()
    return [{"type": p, "left": round(3600 - (now - t))} for p, t in sorted(load().get("skip", {}).items())
            if now - t < 3600]


def clear_skip(ptype=None):
    """Forget the skip list (or one planter on it): those planters are tried again on the next planter round.
    Returns how many were cleared."""
    gone = []

    def change(st):
        gone.extend(p for p in st["skip"] if ptype in (None, p))
        for p in gone:
            del st["skip"][p]
    _change(change)
    return len(gone)


def _row(e):
    """The planter's row for its field (nectar bonus, full-growth hours), or None."""
    return next((r for r in options(e.get("field", "")) if r.get("planter") == e.get("type")), None)


def growth(e, now=None):
    """How far a planter has grown, counting only the time you were in the game (planters don't grow while you're
    offline, unless the Offline Voucher is redeemed): {"active": seconds grown, "progress": % of the time you set,
    "overdue": seconds past it, "estNow": nectar % it holds now, "full": seconds to full growth}. It keeps growing
    past your harvest time, up to full growth (owner, 2026-12-09)."""
    now = now or time.time()
    planned = max(1.0, e["harvest_at"] - e["planted"])
    active = e.get("active", now - e["planted"])  # planters from before this was tracked: wall time
    row = _row(e)
    full = row["hours"] * 3600 if row else planned
    rate = row["nectar"] / 864 if row else e.get("est", 0) / planned  # nectar % per second grown
    grown = min(active, full)
    return {"active": active, "progress": 100 * min(1.0, active / planned), "overdue": max(0.0, active - planned),
            "estNow": round(grown * rate, 1), "full": full, "remaining": planned - active}


def offline_voucher(ctl=None):
    """The Offline Voucher is redeemed: the setting, or the Sticker Book showed it faded (redeemed vouchers are)."""
    if ctl and ctl.cfg("planters.offlineVoucher", False):
        return True
    try:
        from .scan import account_file
        st = json.loads(account_file().read_text(encoding="utf-8")).get("stickers") or {}
        return (st.get("Offline Voucher") or {}).get("onHive", 0) > 0
    except Exception:
        return False


OFFLINE_CAP = 24 * 3600  # the voucher lets them grow offline up to 24 hours at a time


def tick(dt, in_game, ctl=None):
    """Add dt seconds of growth to every planter out if you're in the game (or the Offline Voucher is redeemed:
    then also offline, up to 24 h at a time). Called by the monitor every few seconds. Time that doesn't count (you
    were offline, or Hive Mind was closed, so nobody knows) moves the planting and harvest times along instead: a
    Hydroponic planted an hour before the PC went off was harvested the next morning, one hour grown."""
    if not load().get("planted"):
        return
    voucher = offline_voucher(ctl)

    def change(state):
        now = time.time()
        gap = max(0.0, now - state.get("tick", now - dt) - dt)  # since the last tick, beyond this one's own dt
        gap = gap if gap > 60 else 0.0  # (a slow pass isn't a gap)
        state["tick"] = now
        for e in state["planted"].values():
            old = min(gap, max(0.0, now - dt - e["planted"]))  # not from before it was planted
            active = e.get("active", now - dt - old - e["planted"])
            grown = 0.0
            for secs, here in ((old, False), (dt, in_game)):
                if here:
                    e.pop("offline", None)
                    grown += secs
                elif voucher and secs:
                    left = max(0.0, OFFLINE_CAP - e.get("offline", 0))
                    e["offline"] = e.get("offline", 0) + secs
                    grown += min(secs, left)
            e["active"] = active + grown
            lost = old + dt - grown
            e["planted"] += lost
            e["harvest_at"] = e.get("harvest_at", now) + lost
    _change(change)


def gui_list():
    """What's planted, with progress, time left (negative once overdue) and the nectar it holds now."""
    now = time.time()
    return [dict(e, **growth(e, now)) for e in status()]


USED_UP = ("Paper", "Ticket", "Sticker", "Festive")  # these don't come back to the Inventory when harvested


def _fed(g, ctl, sign, ptype):
    """The message feed at the bottom right says "-1 Petal Planter" (planted) or "+1 Petal Planter" (harvested), for about 5 s
    (owner's idea, 2027-01-01). False proves nothing: the banner can be missed. The thin minus isn't always read."""
    from . import pickups
    other = "+" if sign == "-" else "-"
    for n in range(4):
        for t in pickups.feed_lines(g):
            t = t.strip()
            if t[:1] != other and "(" not in t and "from" not in t.lower() and ocr.similar(t.lstrip("+-~ 1lI"), item_name(ptype), 0.9):
                return True
        if n < 3:
            ctl.sleep(0.25)
    return False


def back_in_inventory(g, ctl, ptype):
    """Is this planter in your Inventory again? While it's out in a field it isn't in the list, so this is the proof of
    a harvest. True / False, or None when it can't tell (the menu didn't open, the planters weren't found)."""
    import json
    from . import scan
    from .rbc import _open_inventory, _rows_now
    name = item_name(ptype)
    try:
        box = _open_inventory(g, ctl, top=False)
        if not box:
            return None
        y = scan.search_item(g, ctl, name)
        if y is not None:  # (looking through the whole list for one that isn't there: 77 s, and then it couldn't tell, 2026-12-31)
            return y > 0
        _open_inventory(g, ctl)
        try:
            items = list(json.loads(scan.account_file().read_text(encoding="utf-8"))["items"])
        except (OSError, ValueError, KeyError):
            items = []
        first = next((i for i, n in enumerate(items) if n.endswith("Planter")), 0)
        if first > 6:  # jump to just above the planters (90 px a row, 100 px a notch)
            scan.scroll(g, -(int(first * 0.9) - 5), *box)
            ctl.sleep(0.45)
        seen, before, still, past = False, None, 0, 0
        for _ in range(40):
            titles = [t for t, _, _ in _rows_now(g)]
            if any(ocr.similar(t, name, 0.85) for t in titles):
                return True
            here = any("lanter" in t.lower() for t in titles)
            past = past + 1 if seen and not here else 0
            if past >= 2:
                return False  # two pages past all of them
            # A scroll can get lost and show the same page again: only three still pages mean the end. One looked like
            # the end, the harvested planter counted as still out, and it was searched for in Strawberry for 8 hours
            # (2026-12-17).
            still = still + 1 if titles == before else 0
            if still >= 2:
                return False if seen else None
            seen, before = seen or here, titles
            scan.scroll(g, -3, *box)
            ctl.sleep(0.4)
        return None
    finally:
        g.close_menus()


def harvest(g, ctl, entry, travel=True, on_harvested=None):
    """Walk to the planter's field and press E on its prompt. If the game asks whether to harvest before
    it's full grown, answer Yes: harvest() is only called once the planter is due by your harvest rule."""
    from . import chain
    from .tasks import _look
    if travel:
        chain.reset(g)
        if ctl.cfg("planters.convertFull", False) and (g.backpack() or 0) >= 90 and g.at_hive():
            g.convert()  # make room for the loot first
        g.goto_planter(entry["field"])
    # "Harvest the Plastic Planter": it was placed where goto_planter stops, so the prompt is usually up already
    if not _find(g, ctl, entry["field"]):
        if entry["type"] not in USED_UP and back_in_inventory(g, ctl, entry["type"]):
            # Not in the field, but in your Inventory: it was harvested already (and the check after that was wrong)
            ctl.log(f"The {entry['type']} planter is in your Inventory: it was harvested already", "ok")
            if on_harvested:
                on_harvested()
            return True
        g.save_miss(f"harvest {entry['field']}")
        ctl.log(f"No planter prompt in {entry['field']}", "warn")
        return False
    for _ in range(4):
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
        if _fed(g, ctl, "+", entry["type"]):
            break
        if _look(g, ctl, ("harvest",), tries=2):
            continue  # still there: press again
        # The prompt going away isn't proof: with a Coconut Haste the character slid past the planter, that counted as
        # harvested, and the planter still standing there then blocked planting (owner, 2026-12-15).
        back = None if entry["type"] in USED_UP else back_in_inventory(g, ctl, entry["type"])
        if back or back is None and not _spiral(g, ctl, 2):
            break
        if back is False:
            ctl.log(f"The {entry['type']} planter isn't back in your Inventory: not harvested yet, looking for it", "warn")
            if not _spiral(g, ctl):
                return False  # reset, walk there again (_retry); it stays listed as planted
    else:
        ctl.log(f"The {entry['type']} planter in {entry['field']} didn't harvest", "warn")
        return False
    ctl.log(f"Harvested the {entry['type']} planter in {entry['field']}", "ok")
    if on_harvested:  # saved now: a stop during the loot pickup below used to leave it listed as still out
        on_harvested()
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


def _find(g, ctl, field):
    """At the planter's prompt? If not: look where in the field this is, walk to the planter's spot and search round it. Not in
    the field (the flight went wrong): only a short search, then False, and it starts over from the hive. The search
    alone took over 2 minutes, on a ledge above Spider or beside the cannon (owner, 2026-12-31)."""
    from . import chain
    from .tasks import _look
    if _look(g, ctl, ("harvest",)):
        return True
    spot = chain.PLACES.get(f"planter:{field}")
    if not spot or field not in chain.FIELDS or not g.at or not chain.on(g):
        return _spiral(g, ctl)
    ctl.status(f"Planter · looking for it in {field}")
    yaw = g.yaw
    seen = chain.look(g, field)
    chain.turn(g, yaw)
    ctl.log(f"No planter prompt where the way to {field} ended; " + ("walking to its spot" if seen else f"this doesn't look like {field}"), "info")
    if seen:
        chain.leg(g, spot[:2], glide=False)
        if _look(g, ctl, ("harvest",)):
            return True
    return _spiral(g, ctl, 4 if seen else 2)


def _spiral(g, ctl, rounds=8):
    """Natro's nm_searchForE: walk a growing square (3, 3, 6, 6, 9, 9 ... tiles, turning 90 degrees after each
    leg) until the planter's prompt shows, then step back if we overran it."""
    from .tasks import _look
    for i in range(1, rounds + 1):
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


def _click_word(g, ctl, words, region, lines=None):
    """Click the first OCR'd line in region (x, y, w, h) that is one of `words` (e.g. the Yes button). lines: it's read already."""
    x0, y0, w, h = region
    for t, (x, y, bw, bh) in ocr.read(g.shot(x0, y0, w, h), scale=2) if lines is None else lines:
        if ocr.button(t) in words:
            g.click_at(x0 + x + bw // 2, y0 + y + bh // 2)
            return True
    return False


def _other_asked(lines, ptype):
    """The game asks to place a planter other than `ptype` (the drag took hold of the row next to it): its type, else None."""
    letters = lambda s: re.sub(r"[^a-z]", "", s.lower())
    text = letters("".join(t for t, _ in lines))
    if "place" not in text or letters(ptype) in text:
        return None
    return next((k for k in {r["planter"] for rows in DATA["fields"].values() for r in rows} | set(USED_UP) if letters(k) in text), None)


def place(g, ctl, slot, ptype, field, travel=True, on_placed=None, on_refused=None):
    """Natro's way: stand in the field with the Inventory open, drag the planter onto the middle of the
    screen, then answer the game's "place it here?" with Yes. Placing doesn't use the planter up (reusable
    planters come back to your inventory when harvested)."""
    from . import chain, scan, win
    name = item_name(ptype)
    ctl.status(f"Planter · placing {name} in {field}")
    if travel:
        chain.reset(g)
        g.goto_planter(field)
    g.shift_lock(False)
    oy = g.offset()
    g.open_menu("Inventory")
    try:
        # Typed into the search box, Enter places it (owner, 2026-12-31): wherever the mouse is, asked in 0.2-0.4 s (4 of 4)
        y = scan.search_item(g, ctl, name)
        first = ["enter", None] if y else [None]
        if not y:
            y = scan.find_item(g, ctl, name, from_bottom=True)
        if y is None:
            ctl.log(f"No {name} in your inventory", "warn")
            return None  # trying again won't help
        # One click on it already makes the game ask, in 0.2 s (24 of 24, 2026-12-30): the drags are for when it didn't.
        # Drop it on the game world. The middle of the screen can be a wall or a cave after walking into a
        # corner, so if the game doesn't ask, try again lower down, near the player's feet.
        # Each spot gets two drags (Natro drags again until the Yes shows) and ~4 s for the Yes to appear.
        spots = ((g.w // 2, g.h // 2), (g.w // 2, int(g.h * 0.7)), (g.w // 2 - 250, int(g.h * 0.75)),
                 (g.w // 2 + 250, int(g.h * 0.75)))
        for n, spot in enumerate(first + [p for p in spots for _ in (0, 1)]):
            if spot == "enter":
                win.tap(spot)
                spot = None
            elif spot:
                if n < 3:  # (what was on the screen instead of the question)
                    g.save_miss(f"planter {ptype}")
                ctl.log(f"The game didn't ask to place {name} (try {n}); dragging it out", "info")
                scan.drag_item(g, ctl, y, *spot)
            else:
                scan.to_row(g, ctl, y)
                win.click()
            t_yes = time.time()
            for _ in range(20):
                if time.time() - t_yes > (4 if spot else 2):
                    break
                asks = (g.w // 2 - 250, g.h // 2 - 80, 500, 200)
                lines = ocr.read(g.shot(*asks), scale=2)
                other = _other_asked(lines, ptype)
                if other:
                    ctl.log(f"The game asked to place the {other} planter instead of the {ptype}: answered No", "warn")
                    _click_word(g, ctl, ("no",), asks, lines)
                    ctl.sleep(0.5)
                    return False
                if _click_word(g, ctl, ("yes",), asks, lines):
                    if on_placed:  # saved at once: F5 in the second below used to lose a planter that was out
                        on_placed()
                    fed = _fed(g, ctl, "-", ptype)  # (up to 1 s: the game's "no" shows by then)
                    msg = "" if fed else " ".join(t for t, _ in ocr.read(g.shot(g.w // 2, g.h // 2, g.w // 2, g.h // 2), scale=1.5))
                    low = msg.lower()
                    # ("You can only have 3 Planters active at a time" was logged as placed, 2026-12-30)
                    if any(w in low for w in ("only have", "already", "too many", "maximum")):
                        ctl.log(f"Couldn't place {name}: {msg[:120]}", "warn")
                        if on_refused:
                            on_refused()
                        return None  # trying again won't help
                    if "standing" in low or "must be" in low:  # "You must be standing in a field": reset, retry
                        ctl.log(f"Couldn't place {name}: {msg[:120]}", "warn")
                        if on_refused:
                            on_refused()
                        return False
                    # The game's "no" can be missed, and then it counted as planted for 2 hours (Petal in Pineapple, 2027-01-01).
                    # No "-1 Petal Planter" in the feed: a planter that's out isn't in the Inventory. Twice: that list may be a bit behind
                    if not fed and ptype not in USED_UP and back_in_inventory(g, ctl, ptype) and (ctl.sleep(1) or back_in_inventory(g, ctl, ptype)):
                        g.save_miss(f"not planted {field}")
                        ctl.log(f"{name} is still in your Inventory: not planted", "warn")
                        if on_refused:
                            on_refused()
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
        g.at = None  # (a trip straight from the last job doesn't try again: from the hive)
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


def needs_work(ctl):
    """A planter is ready to harvest, or fewer are out than the maximum: planters jump the task queue."""
    if not _on(ctl):
        return False
    planted = load().get("planted", {})
    now = time.time()
    return (any(now >= e.get("harvest_at", 0) for e in planted.values())
            or len(planted) < _most(ctl))


def run_due(g, ctl):
    if not _on(ctl):
        return
    from . import chain
    from .game import NoRoblox, Stop
    manual = ctl.cfg("planters.mode") == "Manual" and ctl.cfg("planters.enabled", False)
    now = time.time()
    planted = [(k, e) for k, e in _migrate(load())["planted"].items() if now >= e.get("harvest_at", 0)]
    for k, e in chain.nearest(g, planted, lambda p: f"field:{p[1]['field']}"):
        # still the planter this round started with (the page's Clear can take it off meanwhile)
        same = lambda st, k=k, e=e: st["planted"].get(k, {}).get("type") == e["type"] \
            and st["planted"][k]["field"] == e["field"]

        def harvested(k=k, e=e, same=same):
            def change(st):
                if same(st):
                    del st["planted"][k]
                    st.setdefault("fieldUsed", {})[e["field"]] = time.time()  # its rest starts now, not at planting
                    if manual:
                        st["cycle"][k] = st["cycle"].get(k, 0) + 1
            _change(change)

        def again(st, k=k, same=same):
            if same(st):
                n = st["planted"][k]["missed"] = st["planted"][k].get("missed", 0) + 1
                st["planted"][k]["harvest_at"] = time.time() + 3600 * min(8, 2 ** (n - 1))

        def go(g, ctl, e=e, done=harvested, same=same):
            if not same(_migrate(load())):
                return None  # cleared on the page: stop looking for it
            return harvest(g, ctl, e, on_harvested=done)
        if _retry(g, ctl, f"Harvesting the {e['type']} planter in {e['field']}", go) is False:
            # not found 5 times: again in an hour (then 2, 4, 8), not every round (12 min a round lost to the Hydroponic in
            # Dandelion, 2026-12-19, quests and mobs waited)
            _change(again)
    state = _migrate(load())
    levels = _nectar_read[1]
    free = len(state["planted"]) < _most(ctl)
    if not manual and free and (not levels or time.time() - _nectar_read[0] > NECTAR_EVERY):
        try:  # hovering each nectar icon: its time left (the colour bar under the icons read 3% for 38%)
            levels = {k: (v or 0) for k, v in nectar_by_hover(g, ctl).items()}
        except (Stop, NoRoblox):
            raise  # F5: the rough fallback was kept as your nectar for 30 minutes, and placing began
        except Exception:
            levels = nectar_levels(g)
        _nectar_read[:] = [time.time(), levels]
        if hasattr(ctl, "nectar"):
            ctl.nectar = levels  # the Dashboard's tubes
    if not free:
        return  # every planter is out and growing: nothing to plan
    for _round in range(3):  # a planter that fails goes on the skip list; plan again so its slot still gets one
        state = _change(lambda st: st.update(skip={p: t for p, t in st["skip"].items() if now - t < 3600}))
        failed = _place_plans(g, ctl, state, manual, levels)
        if manual or not failed or not _free_slots(ctl, state):
            break


def _free_slots(ctl, state):
    """Free planter slots, no more than there's room for (one can sit in a slot above a lowered maximum)."""
    out, n = state.get("planted", {}), _most(ctl)
    return [s for s in range(1, n + 1) if str(s) not in out][:max(0, n - len(out))]


def _place_plans(g, ctl, state, manual, levels):
    """Place what the plan says; returns how many failed (each one then sits on the skip list for an hour). `state` is
    kept up to date with every change saved."""
    from . import chain
    failed = 0

    def change(fn):
        new = _change(fn)
        if new is not state:
            state.clear()
            state.update(new)
    plans = plan_manual(ctl, state) if manual else plan_auto(ctl, state, levels)
    for slot, row, field, nectar in chain.nearest(g, plans, lambda p: f"field:{p[2]}"):
        if row["planter"] in state["skip"]:
            continue
        def placed(slot=slot, row=row, field=field, nectar=nectar):
            """Saved the moment the game's Yes is clicked (F5 right after used to lose it, owner 2026-12-09)."""
            if manual:
                hours = _manual_hours(ctl, slot, row)
            else:
                pos = _priority(ctl).index(nectar) if nectar in _priority(ctl) else 4
                have = (levels.get(nectar) or 0) + sum(e.get("est", 0) for e in state["planted"].values()
                                                       if e.get("nectar") == nectar)
                hours = harvest_hours(row, ctl, have, _min(ctl, nectar, pos))

            def put(st):
                st["planted"][str(slot)] = {**({} if _switched_on(ctl) else {"quest": True}), "type": row["planter"], "field": field, "nectar": nectar,
                                            "planted": time.time(), "harvest_at": time.time() + hours * 3600,
                                            "est": round(hours * 3600 * row["nectar"] / 864, 1)}
                st["owned"] = sorted(set(st.get("owned", [])) | {row["planter"]})  # for Auto-fill
                if nectar:
                    st["last"][nectar] = field
                st.setdefault("fieldUsed", {})[field] = time.time()
            change(put)

        def refused(slot=slot):  # the game said no after the Yes: it isn't out after all
            change(lambda st: st["planted"].pop(str(slot), None))

        if not _retry(g, ctl, f"Placing the {row['planter']} Planter in {field}",
                      lambda g, ctl, slot=slot, row=row, field=field, done=placed, no=refused:
                      place(g, ctl, slot, row["planter"], field, on_placed=done, on_refused=no)):
            # missing/refused: don't retry it for an hour
            change(lambda st, p=row["planter"]: st["skip"].update({p: time.time()}))
            failed += 1
    return failed
