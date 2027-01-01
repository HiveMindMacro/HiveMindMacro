"""Player Snapshot: read your inventory (items, planters, amulets...), your bees and your quests from the game's
menus with OCR, and save them per profile to settings/profiles/<profile>/account.json plus a readable
account_log.txt there (one block per
scan, so changes over time can be compared). Planters/quests/crafting use this to know what you have.

Read only: it opens menus, scrolls and closes them. It never clicks an item."""
import json
from collections import Counter
from functools import lru_cache
import re
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import ocr, vision as V, win

SETTINGS = Path(__file__).resolve().parent.parent / "settings"


def profile():
    """The GUI's active profile (each profile is its own Roblox account/setup)."""
    try:
        return json.loads((SETTINGS / "state.json").read_text("utf-8")).get("profile") or "Default"
    except (OSError, ValueError):
        return "Default"


def folder():
    """settings/profiles/<active profile>/ : this profile's snapshot, log and planter state."""
    d = SETTINGS / "profiles" / profile()
    d.mkdir(parents=True, exist_ok=True)
    old = SETTINGS / "account.json"  # snapshots from before profiles: hand them to the first profile used
    if old.exists() and not (d / "account.json").exists():
        old.replace(d / "account.json")
        if (SETTINGS / "account_log.txt").exists():
            (SETTINGS / "account_log.txt").replace(d / "account_log.txt")
    return d


def account_file():
    return folder() / "account.json"


def log_file():
    return folder() / "account_log.txt"


def alone():
    """Only one profile: records from before they named theirs are its own. With two nobody knows whose they are."""
    return len({p.stem for p in (SETTINGS / "profiles").glob("*.json")} | {profile()}) < 2


def last_honey(app, new=None):
    """This profile's honey: the run's newest reading, else the last one kept in state.json. new: a reading to keep.
    (It was one number for every profile: the main's 1Qd counted as the alt's, owner 2026-12-24.)"""
    m, prof, last = app.macro, app.state.get("profile", "Default"), app.state.get("lastHoney")
    if not isinstance(last, dict):
        last = {prof: last} if last and alone() else {}
    if new:
        from .app import write_json
        app.state["lastHoney"] = {**last, prof: new}
        write_json(SETTINGS / "state.json", app.state)
        return new
    hist = getattr(m, "honey_hist", None)
    return hist[-1][1] if hist and getattr(m, "state", "") in ("running", "paused") else last.get(prof)


def _scan_honey(g, ctl, problems):
    for _ in range(4):
        n = g.honey()
        if n and n == g.honey():  # two reads agree
            last_honey(ctl.app, n)
            return ctl.log(f"Player Snapshot · Honey: {n:,}")
        ctl.sleep(0.5)
    problems.append("Honey: couldn't be read from the top bar (is something covering it?)")


PANEL_W = 306  # the menu panel's width (its scroll bar starts at x 306)


def _rows(img):
    """Item rows in a menu panel screenshot: the spans between the gaps. A gap is a line of plain, even
    grey (text lines are uneven, row backgrounds are lighter)."""
    band = img[:, 100:300].astype(int)
    px = band.min(-1)
    med, spread = np.median(px, axis=1), px.std(axis=1)
    colour = np.median(band, axis=1)
    sat = colour.max(-1) - colour.min(-1)
    # gaps are see-through, so the scene tints them a little; a hovered row is flat too but saturated blue
    # A hovered grey row's plain lines are 203-206 (Bomber Bee's row was taken for a gap), but so are gaps over a
    # bright scene: from 195 up it's only a gap when the icon column is that bright too.
    icon = np.median(img[:, 8:90].min(-1).astype(int), axis=1)
    gap = (med > 100) & (med < 215) & (spread < 25) & (sat < 70) & ((med < 195) | (np.abs(icon - med) < 15))
    rows, start = [], None
    for y, on in enumerate(list(~gap) + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            if y - start >= 55:
                rows.append((start, y))
            start = None
    # Snow behind a gap made it as bright as a row, and two items were read as one (Gumdrops got Coconut's count,
    # 2026-12-25): in a "row" too tall to be one, 8 see-through (never quite flat) lines in a run are a gap too.
    seen = (med > 100) & (med < 215) & (spread > 3) & (spread < 25) & (sat < 70)
    out = []
    for y0, y1 in rows:
        cut = y0
        for y in range(y0 + 55, y1 - 54) if y1 - y0 > 150 else ():
            if y - cut >= 55 and seen[y:y + 8].all():
                out.append((cut, y))
                cut = next(k for k in range(y, y1 + 1) if k == y1 or not seen[k])
        if y1 - cut >= 55:
            out.append((cut, y1))
    return out


ROW, PITCH = 81, 90.3  # an Inventory row's height, and from one row to the next (px, the same in every window size)


def _items(img):
    """_rows for the Inventory. Rows still run together are cut apart by their fixed height: the middle of two is the line between
    them, so dragging the Pesticide Planter took hold of nothing, and then of the Heat-Treated Planter (2026-12-30)."""
    out = []
    for y0, y1 in _rows(img):
        n = max(1, round((y1 - y0 + PITCH - ROW) / PITCH)) if y0 >= 2 else -int(-(y1 - y0) // PITCH)
        top = y0 if y0 >= 2 else y1 - ROW - (n - 1) * PITCH  # (cut off at the panel's top: counted from its bottom)
        for a, b in [(y0, y1)] if n == 1 else [(round(top + k * PITCH), round(top + k * PITCH) + ROW) for k in range(n)]:
            a, b = max(a, y0), min(b, y1) if a + ROW < y1 - 6 else y1
            if b - a >= 55:
                out.append((a, b))
    glow = _glowing(img)  # the one that was searched for: at its brightest it's too yellow to be a row
    if glow and not any(a < sum(glow) / 2 < b for a, b in out):
        out = sorted(out + [glow])
    return out


def list_view(g, ctl):
    """With the Inventory open at its top: untick "Grid View" (new 2026-12-25). It shows no names, and items are found
    by name."""
    y = g.offset() + 252
    box = g.shot(38, y - 9, 19, 19)[..., :3].astype(int)
    if (box.max(-1) < 90).sum() > 90 and (box.min(-1) > 200).sum() >= 8:  # the dark box with its white tick
        ctl.log("Switched your inventory back to its list: Hive Mind can't read the Grid View", "info")
        g.click_at(47, y)
        ctl.sleep(0.5)


# (darkest grey that counts as text, zoom) for the count reader, most reliable first
_COUNT_TRIES = ((180, 4), (180, 3), (200, 3), (150, 2), (220, 2), (180, 5), (150, 4), (200, 4), (220, 3), (150, 8),
                (150, 3), (200, 5), (150, 5), (120, 6))
_COUNT_OK = (re.compile(r"[^\dx/]*x(\d+)", re.I), re.compile(r"[^\d/]*(\d+)/\d+"))


def _count(img):
    """The count printed on an item icon ("x62", "17/100" -> 17): white digits with a dark outline.
    OCR gets a smooth, enlarged greyscale copy (text black on white) at a few grey cut-offs and zooms; only a
    reading that is exactly "x<digits>" or "<digits>/<digits>" counts, and the first value read twice wins.
    Cutting the picture to pure black/white broke the thin small-font digits of big numbers apart
    ("x185355" -> 1) and kept bottle shine as digits ("x1262" -> 511262, or a dropped last digit), 2026-12-09.
    Checked by tests/count_check.py against real rows. ponytail: 9-digit counts (Treat) are too small for OCR
    at any zoom; a digit-template reader would get those."""
    g = img.astype(int).min(-1)  # white text high; the coloured picture and the dark outline lower
    votes = Counter()
    # nothing usable from the chosen reader (Night Bell x5, Treat x170408045; 2026-12-23): ask the other one, a few tries
    for read, (lo, zoom) in [(ocr.read, t) for t in _COUNT_TRIES] + [(ocr.read_other, t) for t in _COUNT_TRIES[:4]]:
        if read is ocr.read_other and votes:
            break
        v = np.clip((g - lo) / (250 - lo), 0, 1)
        inv = (255 - v * 255).astype(np.uint8)
        big = np.asarray(Image.fromarray(inv).resize((inv.shape[1] * zoom, inv.shape[0] * zoom), Image.LANCZOS))
        rgb = np.pad(np.dstack([big] * 3), ((20, 20), (20, 20), (0, 0)), constant_values=255)
        for t, _ in read(rgb, scale=1):
            t = re.sub(r"[\s,.]", "", t)
            m = _COUNT_OK[0].fullmatch(t) or _COUNT_OK[1].fullmatch(t)
            if m:
                n = int(m.group(1))
                votes[n] += 1
                if votes[n] >= 2:
                    return n
    return votes.most_common(1)[0][0] if votes else None


def _page(img, in_use=None, end=False, have=None):
    """[(title, count)] for the rows on one page of a list menu. A permanent event-bee jelly has no number:
    count 1, or 0 when its icon is faded (the bee is in your hive; owner, 2026-12-09), and then its name goes
    into the in_use set if one is given. A row cut off at the panel's edge is skipped, the next page has it whole
    (its description was read as a title, or its count was missing); at the end of the list the last one counts.
    have: {title: count} from the pages before; those rows are left out (every row shows on 2 or 3 pages, and reading the
    counts again was most of the 86 s an Inventory took, 2026-12-25)."""
    out = []
    for y0, y1 in _items(img):
        if y0 < 2 or (y1 > img.shape[0] - 2 and not end):
            continue
        row = img[y0:y1, :PANEL_W]
        lines = ocr.read(row[:, 96:], scale=1.5)
        if not lines:
            continue
        title = min(lines, key=lambda l: l[1][1])[0].strip()  # topmost line in the row
        if have and have.get(title) is not None:
            continue
        count = _count(row[max(0, y1 - y0 - 45):, 0:96])
        if count is None and title.endswith("Bee Jelly"):
            faded = float((row[:, :90].max(-1) < 60).mean()) < 0.005  # a faded icon has no dark outline at all
            count = 0 if faded else 1
            if faded and in_use is not None:
                in_use.add(title)
        out.append((title, count))
    return out


BEE_TYPES = ("Basic", "Bomber", "Brave", "Bumble", "Cool", "Hasty", "Looker", "Rad", "Rascal", "Stubborn",
             "Bubble", "Bucko", "Commander", "Demo", "Exhausted", "Fire", "Frosty", "Honey", "Rage", "Riley",
             "Shocked", "Baby", "Carpenter", "Demon", "Diamond", "Lion", "Music", "Ninja", "Shy", "Buoyant",
             "Fuzzy", "Precise", "Spicy", "Tadpole", "Vector", "Bear", "Cobalt", "Crimson", "Digital", "Festive",
             "Gummy", "Photon", "Puppy", "Tabby", "Vicious", "Windy")


# BEE_TYPES is in rarity order: 1 common, 9 rare, 11 epic, 8 legendary, 6 mythic, 11 event
RARITY_OF = dict(zip(BEE_TYPES, ["Common"] + ["Rare"] * 9 + ["Epic"] * 11 + ["Legendary"] * 8 + ["Mythic"] * 6
                     + ["Event"] * 11))


def bee_name(text, rarity=None):
    """Snap OCR of a bee title to a real bee type ("Bunb0eBee" -> "Bumble Bee"); rare bees use an outlined
    font that OCR mangles. With the card's rarity ("Mythic", "Blue Mythic"...), only bees of that rarity count:
    a mangled "Fuzzy" once snapped to Lion (2026-12-08). None if it doesn't look like a bee."""
    from difflib import get_close_matches
    t = re.sub(r"[^a-z]", "", text.lower().replace("0", "o"))
    t = re.sub(r"b(ec|ce|ce?c)$", "bee", t)  # "Exhausted Bec": c for e (Hive Mind's reader, 2026-12-14)
    if not t.endswith(("bee", "be", "ee")):
        return None
    t = re.sub(r"b?e+e?$", "", t)
    pool = [b for b in BEE_TYPES if not rarity or rarity.split()[-1] == RARITY_OF[b]] or list(BEE_TYPES)
    m = get_close_matches(t, [b.lower() for b in pool], n=1, cutoff=0.4 if rarity else 0.6)
    return f"{pool[[b.lower() for b in pool].index(m[0])]} Bee" if m else None


FACES = Path(__file__).resolve().parent / "data" / "bees" / "faces"


SPRINKLER_NAMES = {"basic": "Basic", "silver": "Silver", "golden": "Golden", "gushers": "Golden", "diamond": "Diamond",
                   "drenchers": "Diamond", "soakers": "Silver", "supreme": "Supreme", "saturator": "Supreme"}


def read_shop_equipped(g, ctl, tries=8):
    """Inside a gear shop (owner showed the sprinkler shop, 2026-12-08): the item's name is in the blue panel
    on the right and the button under it says "Equip" (owned), "Equipped" (in use) or a price. Only the arrows
    either side of that button are clicked to browse; the button itself never is. Returns the equipped item's
    name, or None."""
    from .shop import spots
    x, y, top = spots(g)
    seen = []
    for _ in range(tries):
        name = " ".join(t for t, _ in ocr.read(g.shot(g.w - 230, top + 5, 225, 50), scale=2)).strip()
        button = " ".join(t for t, _ in ocr.read(g.shot(x - 80, y - 27, 220, 50), scale=2)).strip().lower()
        if name in seen:
            break  # back round to the first item
        seen.append(name)
        if "equipped" in button:
            return name
        g.click_at(x + 142, y, stay=True)  # the right arrow (x 1055-1090 at 1920 wide)
        ctl.sleep(0.6)
    return None


# Red cannon to the badge building door (Natro's gtc-blender flight, then the owner's legs after landing:
# W, W+A, A, S, D; tuned live with the owner watching, 2026-12-09)
TO_SPRINKLER_SHOP = ("cannon\ndown e\nwait 0.1\nup e\ndown d s\nwait 0.925\nglide\nwait 2.85\nup s\nwait 1.45\n"
                     "tap space\nup d\nwait 0.6\nw 4 w\nw 15 w a\nw 10 a\nw 1.5 s\nwait 0.2\nw 14 d\ndoor\nw 18 d\nwait 0.2")
# (32 to the right in all: owner, 2026-12-13, "it needs to hold d for slightly longer"; "door": Game.face_guild_door)


def read_sprinkler(g, ctl):
    """Which sprinkler you have: go to the sprinkler shop (by the Blender in the badge building), hold W through
    the door until "Open Shop" shows, open it, find the one marked Equipped (arrow clicks only), leave.
    Returns ("Supreme"/"Diamond"/..., None) or (None, why)."""
    import time as _t
    g.reset()
    g.run_path(TO_SPRINKLER_SHOP)
    g.moved = True
    win.key_down("w")  # owner: at the door just hold W (no tapping) until the shop's prompt shows
    found = False
    try:
        t0 = _t.time()
        while _t.time() - t0 < 5 and not found:
            found = g.e_key() and "open shop" in g.prompt_text().lower()
            ctl.sleep(0.05)
    finally:
        win.key_up("w")
    if not found:
        return None, "didn't reach the sprinkler shop (the walk there was off)"
    g.tap("e")
    ctl.sleep(2)
    try:
        from .shop import spots
        first = " ".join(t for t, _ in ocr.read(g.shot(g.w - 230, spots(g)[2] + 5, 225, 50), scale=2))
        if not sprinkler_kind(first):
            return None, f"the shop there isn't the sprinkler shop ({first[:40]})"
        name = read_shop_equipped(g, ctl)
        kind = sprinkler_kind(name)
        return (kind, None) if kind else (None, "no sprinkler in the shop said Equipped")
    finally:
        g.leave_shop()
        g.reset()


def check_sprinkler_slot(g, ctl):
    """Gathering puts the sprinkler down with key 1, so it has to be in hotbar slot 1 (owner, 2026-12-15). Says so if
    it isn't, and keeps the slot in account.json ("detected") for What Next?. Returns the slot, 0 = not in the hotbar."""
    for _ in range(3):  # something can be in front of it
        slot = V.sprinkler_slot(g.shot(0, 0, g.w, g.h))
        if slot == 1:
            break
        ctl.sleep(0.4)
    if slot != 1:
        ctl.log(f"Your sprinkler is in hotbar slot {slot}, not slot 1: drag it to slot 1, or it won't be placed" if slot
                else "Your sprinkler isn't in hotbar slot 1: open the Inventory and drag the Sprinkler Builder there, "
                     "or it won't be placed", "warn")
    try:
        acc = json.loads(account_file().read_text(encoding="utf-8"))
        if acc.get("detected", {}).get("sprinklerSlot") != slot:
            acc.setdefault("detected", {})["sprinklerSlot"] = slot
            account_file().write_text(json.dumps(acc, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass  # no Player Snapshot yet
    return slot


def sprinkler_kind(name):
    """"Golden Gushers" -> "Golden" (the Settings › Sprinkler choice)."""
    low = (name or "").lower()
    return next((v for k, v in SPRINKLER_NAMES.items() if k in low), None)


def _starred(row):
    """A star of either kind on a Bees menu row: its middle isn't the row's own colour."""
    return int(np.abs(np.median(row[17:24, 281:288, :3], (0, 1)) - np.median(row[2:6, 299:304, :3], (0, 1))).max()) > 10


def read_bee_faces(g, ctl, pages=40, counts=None, found=None):
    """Bees menu: save each bee type's face (the square icon on its row) to data/bees/faces/<Type>.png and
    read the star by its name (filled = you own the gifted version). Returns {"Basic Bee": True/False, ...}.
    With a `counts` dict, the same pass also fills it like read_list does ({"You Have 50 Bees": None,
    "Tadpole Bee": 10, ...}), so the snapshot reads the Bees menu once, not twice (owner, 2026-12-08).
    `found` (a set) gets the kinds you have ever had gifted: a black star, or a faint one (owner, 2026-12-25)."""
    oy = g.offset()
    for _ in range(2):
        g.open_menu("Bees")
        if g.open_tab() == V.MENU_TABS.index("Bees"):
            break
    else:  # never scroll with no menu open: the wheel zooms the camera instead (as in read_list)
        raise RuntimeError("the Bees menu didn't open")
    top, bottom = oy + 140, g.h - 120
    FACES.mkdir(parents=True, exist_ok=True)
    gifted_file = folder() / "gifted.json"  # per profile: another account has other gifted bees
    try:
        known = json.loads(gifted_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    gifted, stale = {}, 0
    try:
        to_top(g, ctl, top, bottom)
        if counts is not None:  # "You Have 50 Bees" sits above the rows
            for t, _ in ocr.read(g.shot(0, top, PANEL_W, 130), scale=1.5):
                counts[t] = None
        for _ in range(pages):
            img = g.shot(0, top, PANEL_W, bottom - top)
            new = 0
            full = [(y0, y1) for y0, y1 in _rows(img) if y1 - y0 >= 110 and y0 >= 2 and y1 <= img.shape[0] - 2]
            names = []
            for y0, y1 in full:
                lines = ocr.read(img[y0:y1, 96:PANEL_W - 40], scale=1.5)
                names.append(bee_name(min(lines, key=lambda l: l[1][1])[0]) if lines else None)
            # The menu lists every type in BEE_TYPES order, one row each, so a row OCR can't read (rare bees use an
            # outlined font: "Fj7@Bee") is named from a readable row on the same page and how far it is from it.
            anchor = next(((i, BEE_TYPES.index(n.replace(" Bee", ""))) for i, n in enumerate(names) if n), None)
            for i, (y0, y1) in enumerate(full):
                name = names[i]
                if not name and anchor:
                    k = anchor[1] + i - anchor[0]
                    name = f"{BEE_TYPES[k]} Bee" if 0 <= k < len(BEE_TYPES) else None
                row = img[y0:y1]
                if not name or name in gifted:
                    continue
                # the face: the square left of the text, minus its frame; the "x2" count in its corner is
                # painted over with the face's own background
                face = row[12:96, 7:91].astype(np.uint8).copy()
                bg = face[6, 6].copy()
                face[56:, 46:] = np.where((face[56:, 46:].min(-1, keepdims=True) > 200), bg, face[56:, 46:])
                file = FACES / f"{name.replace(' Bee', '')}.png"
                if not file.exists():  # (a bee you have none of is faded in the menu: that spoiled 14 good ones, 2026-12-24)
                    Image.fromarray(face[..., :3]).save(file)
                star = row[8:42, 262:300].astype(int)
                gifted[name] = int((star.max(-1) < 70).sum()) > 60  # filled star = dark pixels
                if found is not None and _starred(row):
                    found.add(name)
                if counts is not None:
                    counts[name] = _count(row[max(0, y1 - y0 - 45):, 0:96])
                new += 1
            stale = stale + 1 if new == 0 else 0
            if stale >= 3:
                break
            scroll(g, -2, top, bottom)  # small steps: a row across the panel edge is skipped, the next page has it
            ctl.sleep(0.45)
    finally:
        g.close_menus()
    known.update(gifted)
    if known:  # nothing read: no file, so the next hive picture tries again
        gifted_file.write_text(json.dumps(known, indent=1), encoding="utf-8")
    return known


def read_list(g, ctl, tab, pages=100, in_use=None):
    """Open menu `tab`, read every row while scrolling down, close it. {title: count or None}. in_use: a set
    that gets the permanent jellies that are in use (see _page)."""
    oy = g.offset()
    for _ in range(2):
        g.open_menu(tab)
        if g.open_tab() == V.MENU_TABS.index(tab):
            break
    else:  # never scroll with no menu open: the wheel zooms the camera instead (2026-12-09)
        raise RuntimeError(f"the {tab} menu didn't open")
    top, bottom = oy + 140, g.h - 120
    items, stale = {}, 0
    try:
        to_top(g, ctl, top, bottom)  # menus remember where they were scrolled to
        if tab == "Inventory":
            list_view(g, ctl)
        if tab == "Bees":  # "You Have 50 Bees" sits above the rows
            for t, _ in ocr.read(g.shot(0, top, PANEL_W, 130), scale=1.5):
                items[t] = None
        for _ in range(pages):
            img = g.shot(0, top, PANEL_W, bottom - top)
            new = 0
            for title, count in _page(img, in_use, have=items):
                if title and title not in items:
                    items[title] = count
                    new += 1
                elif title and items[title] is None:
                    items[title] = count  # not readable on the last page: this one may have it
            stale = stale + 1 if new == 0 else 0
            if stale >= 3:  # three pages with nothing new: the end of the list
                # In a small window the panel runs further down than `bottom`, so at the end of the list its last
                # rows sit below what was read (5 jellies missed at 960x540, 2026-12-08): read down to the edge.
                # (this page's own last row first: when it ends right at `bottom` the longer picture runs on past it)
                for title, count in (_page(img, in_use, end=True, have=items)
                                     + _page(g.shot(0, top, PANEL_W, g.h - 10 - top), in_use, end=True, have=items)):
                    if title and items.get(title) is None:
                        items[title] = count
                break
            scroll(g, -3, top, bottom)  # as find_item: every row is whole on some page, in a small window too
            ctl.sleep(0.45)
    finally:
        g.close_menus()
    return items


def to_row(g, ctl, y):
    """The mouse on the icon of the Inventory row at client y. Again when it isn't there after a moment (your own hand moved it:
    planters took 4-5 drags while someone was at the PC, never in the night, 2026-12-30)."""
    for _ in range(5):
        win.mouse_glide(g.x + 30, g.y + y)
        ctl.sleep(0.2)
        if win.cursor_at(g.x + 30, g.y + y, 8):
            break


def drag_item(g, ctl, y, tx, ty, over=None, want=None):
    """Drag the Inventory row at client y onto the game world at (tx, ty) (Natro's MouseClickDrag): how items
    are used on something (planters on a field, Gumdrops on the Gummy Bear statue).
    over: what the game says the item is over (misc.hovered): on a bee the owner's way (2026-12-27), a wiggle on the row, a jump to
    the slot (gliding there crossed other slots, and a frame skip dropped it on one), a wiggle, let go. Only if the game still says
    it's over something other than `want` it is carried back to the menu, and False comes back."""
    def wiggle(x, y, n=6):
        for i in range(n):
            win.mouse_move(g.x + x + (4 if i % 2 else -4), g.y + y + (2 if i % 2 else -2))
            ctl.sleep(0.03)
        win.mouse_move(g.x + x, g.y + y)

    # Held a moment before it moves, moved in small steps, held still over the target before letting go: the
    # quicker version (0.1 s hold, 0.3 s move) often dropped nothing (planters, owner 2026-12-20)
    for n in range(5):
        to_row(g, ctl, y)
        # One click on the icon first, then the drag with the mouse still on it: the press alone was often missed, so
        # planters weren't picked up (owner, 2026-12-24)
        if n % 2 == 0:
            win.click()
            ctl.sleep(0.25)
        win.mouse_button(True)
        ctl.sleep(0.25)  # picked up before it moves
        win.mouse_move(g.x + 36, g.y + y)  # a small first nudge: the game starts the drag on movement
        ctl.sleep(0.08)
        if not over:
            break
        # Every other jelly wasn't picked up and the empty hand went all the way to the slot, 5 s each (owner, 2026-12-27).
        # The slots turn green 0.3-0.6 s after the press when it is: not green, press again right here
        end = time.time() + 0.7
        while (at := over()) is None and time.time() < end:
            wiggle(36, y, 4)
        if at is not None:
            break
        win.mouse_button(False)
        ctl.sleep(0.15)
    else:
        return False
    held = True
    if over:
        win.mouse_move(g.x + tx, g.y + ty)
        end, since, at = time.time() + 2, None, None
        while time.time() < end and not (since and time.time() - since >= 0.4):
            wiggle(tx, ty, 4)
            at = over()
            if at:  # (an egg hides most of the white: a look that sees nothing doesn't start the wait over)
                since = (since or time.time()) if at == want else None
        held = not at or at == want  # (none: it can't be seen; it has crossed no other slot)
        if not held:
            wiggle(36, y)
            end = time.time() + 5
            while time.time() < end and over():
                wiggle(36, y)
    else:
        for i in range(1, 21):
            win.mouse_move(g.x + 30 + (tx - 30) * i // 20, g.y + y + (ty - y) * i // 20)
            ctl.sleep(0.03)
        ctl.sleep(0.3)
    win.mouse_button(False)
    ctl.sleep(0.5)
    return held


_found_at = {}  # (item, from_bottom) -> notches scrolled when it was last found, to jump near it next time


def _search_box(img):
    """The middle (y) of the Inventory's search box in a strip from where it can be, or None: one even grey that nothing else
    there has. It scrolls with the list until it's at the panel's top."""
    on = np.concatenate([[False], (np.abs(img[..., :3].astype(int) - (141, 140, 146)).max(-1) < 12).mean(1) > 0.2, [False]])
    ends = np.flatnonzero(on[1:] != on[:-1]).reshape(-1, 2)
    return next((int(a + b) // 2 for a, b in ends if 16 <= b - a <= 28), None)


def _glowing(img):
    """(top, bottom) of the row with the yellow edge the search puts around an item (it fades in and out), or None."""
    edge = img[:, :5, :3].astype(int)
    on = np.concatenate([[False], ((edge[..., 0] - edge[..., 2]).mean(1) > 30) & (edge[..., 0].mean(1) > 200), [False]])
    ends = np.flatnonzero(on[1:] != on[:-1]).reshape(-1, 2)
    return next(((int(a), int(b)) for a, b in ends if ROW - 12 <= b - a <= ROW + 12), None)


def search_item(g, ctl, name, exact=False):
    """Type an item's name into the Inventory's search box (new in the game; owner, 2026-12-31): the list jumps to it in half a
    second and it glows yellow. Returns its row's centre y, 0 when the game says "No items match", or None when it can't tell
    (no box, something else glows). Enter uses what glows; the box lets go of the keys with the next click."""
    from .shop import says
    top, bottom = g.offset() + 140, g.h - 120
    for _ in (0, 1):
        at = _search_box(g.shot(160, g.offset() + 145, 104, 125))
        if at is None:
            return None
        at += g.offset() + 145
        x = g.shot(266, at - 7, 14, 14)[..., :3].min(-1) > 190
        if x.sum() < 8:
            break
        g.click_at(273, at)  # its X: an earlier word is still in it
        ctl.sleep(0.3)
    g.click_at(225, at)
    ctl.sleep(0.2)
    win.type_text(name)
    end = time.time() + 2
    last = None
    while time.time() < end:
        ctl.sleep(0.15)
        img = g.shot(0, top, PANEL_W, bottom - top)
        row = _glowing(img)
        if row and last and abs(row[0] - last[0]) + abs(row[1] - last[1]) <= 10:  # (the list stands still)
            lines = sorted(ocr.read(img[row[0]:row[1], 96:PANEL_W], scale=1.5), key=lambda l: l[1][1])[:1]
            if any(says(t, name) if exact else ocr.similar(t, name, 0.9 if name.endswith("Planter") else 0.85) for t, _ in lines):
                return top + sum(row) // 2
        last = row
    at = _search_box(g.shot(160, g.offset() + 145, 104, 125))
    if at is None or last:
        return None
    at += g.offset() + 145
    read = lambda *a: " ".join(t for t, _ in ocr.read(g.shot(*a), scale=2)).lower()
    word = read(172, at - 12, 94, 25)[2:]  # (a long name's start is out of the box; its first letter there can be cut in two)
    if "no items match" in read(155, at + 14, 129, 30) and len(word) > 1 and ocr.similar(word, name.lower()[-len(word):], 0.85):
        return 0  # (the whole name is in the box: no letter got lost)
    return None


def find_item(g, ctl, name, pages=40, from_bottom=False, exact=False):
    """With the Inventory open: scroll from the top (or from the bottom, upwards: planters sit near the end of
    the list) until a row titled like `name` is on screen. Returns that row's centre y (client coords), or None.
    3 notches a step: bigger steps sometimes skip a row that sits across the panel edge on both pages. Where an
    item was found last time is remembered, and the search jumps to just before it (then checks normally).
    exact: the row's title has to be that name: "Gifted Silver Egg" isn't a Silver Egg, a Star Treat isn't a Treat."""
    from .shop import says
    top, bottom = g.offset() + 140, g.h - 120
    step = 3 if from_bottom else -3
    key = (name, from_bottom)
    y = search_item(g, ctl, name, exact)
    if y:  # (0, "No items match": the game may write it a bit differently, so the list is looked through)
        return y
    for attempt in (0, 1):
        if attempt == 0:
            to_top(g, ctl, top, bottom)
            list_view(g, ctl)
        to_top(g, ctl, top, bottom, down=from_bottom)
        moved = 0
        if attempt == 0 and _found_at.get(key, 0) > 6:
            moved = _found_at[key] - 6  # just before where it was
            scroll(g, moved if from_bottom else -moved, top, bottom)
            ctl.sleep(0.45)
        prev, still = None, 0
        for _ in range(pages):
            img = g.shot(0, top, PANEL_W, bottom - top)
            if prev is not None and np.abs(img.astype(np.int16) - prev).mean() < 1.5:
                still += 1  # a scroll can get lost: only three in a row that don't move mean the end
                if still >= 3:
                    break
            else:
                still = 0
                for y0, y1 in _items(img):
                    if y1 - y0 < 60 or y0 < 2 or y1 > img.shape[0] - 2:
                        continue  # half a row at an edge: scroll it fully into view first
                    lines = ocr.read(img[y0:y1, 96:PANEL_W], scale=1.5)
                    for t, _ in sorted(lines, key=lambda l: l[1][1])[:1] if exact else lines:
                        # (0.85 took a Ticket Planter for the Sticker Planter: 0.89 alike, and both are used up)
                        if says(t, name) if exact else ocr.similar(t, name, 0.9 if name.endswith("Planter") else 0.85):
                            _found_at[key] = moved
                            return top + (y0 + y1) // 2
                prev = img.astype(np.int16)
            scroll(g, step, top, bottom)
            moved += abs(step)
            ctl.sleep(0.45)
        if not _found_at.pop(key, None):
            return None  # searched the whole list from the start
    return None


FULL_PANEL = 720  # menu panel height (px) at 1920x1009, where every step size here was tuned


TILE_X = (14, 86, 156, 226)  # the Hive Combos list: 4 tiles of 66 px next to each other, a row every 70 px


def _combo_look(tile):
    """A tile's colours without its grey, 8x8: the same for a combo in full colour (discovered) and washed out (not yet)."""
    s = np.array(Image.fromarray(tile.astype(np.uint8)).resize((8, 8), Image.BOX), float)
    s[:3, 5:] = s[0, 0]  # one you just discovered has a red "!" in this corner
    return s - s.mean(-1, keepdims=True)


def _combo_rows(img):
    """Where the first row of tiles starts (0-69): the lines between the rows are darker than the tiles."""
    m = np.mean([img[:, a:a + 7].astype(float).mean((1, 2)) for x in TILE_X for a in (x + 2, x + 58)], 0)
    return max(range(70), key=lambda p: np.median([m[y + 2:y + 64].mean() - m[y - 3:y - 1].mean()
                                                   for y in range(p + 70 * (p < 3), len(m) - 65, 70)] or [0]))


@lru_cache(None)
def _combo_tiles():
    d = np.load(Path(__file__).resolve().parent / "data" / "combo_tiles.npz")  # made by research/ext/combo_tiles.py
    v = d["look"].astype(float).reshape(len(d["ids"]), -1)
    n = np.linalg.norm(v, axis=1)
    return [int(i) for i in d["ids"]], v / n[:, None], n


def _combo_grid(img):
    return [[img[y:y + 66, x:x + 66] for x in TILE_X] for y in range(_combo_rows(img), len(img) - 65, 70)]


def combos_loading(img):
    """Some tiles are still empty: the game loads their pictures when they come into view (0.5-1 s, 2026-12-27)."""
    return any(_combo_look(t).std((0, 1)).max() < 1 for row in _combo_grid(img) for t in row)


def combo_page(img):
    """One picture of the Hive Combos list: {combo id: (how sure, discovered)} for the tiles that show whole. The list always
    has the same order, so the tiles' colours say which rows these are; one under a tooltip looks like nothing and is left out."""
    ids, looks, washed = _combo_tiles()
    tiles = _combo_grid(img)
    if not tiles:
        return {}
    v = np.array([[_combo_look(t).ravel() for t in row] for row in tiles]).reshape(4 * len(tiles), -1)
    strong = v @ looks.T
    like = strong / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)
    at = lambda o: [(i, i + 4 * o) for i in range(len(v)) if 0 <= i + 4 * o < len(ids) and like[i, i + 4 * o] > 0.8]
    first = sorted(range(1 - len(tiles), len(ids) // 4), key=lambda o: len(at(o)))
    if len(at(first[-1])) < max(4, 2 * len(at(first[-2]))):
        return {}
    # a discovered one's colours are 2.0-2.4 times as strong as washed out (0.8-1.0)
    return {ids[p]: (float(like[i, p]), bool(strong[i, p] > 1.5 * washed[p])) for i, p in at(first[-1])}


def read_combos(g, ctl):
    """Bees menu > Hive Combos: which of the 204 you have discovered (their tiles are in full colour), saved as combos.json in
    your profile folder. Only looks: it clicks no tile. {"msg", "found"}"""
    oy = g.offset()
    top, bottom = oy + 140, g.h - 120
    is_open = lambda: g._menu(lambda strip, row, k: V.combos_window(strip, row, k) or None)
    seen, total = {}, None

    def look():
        for _ in range(14):
            img = g.shot(0, top + 30, PANEL_W, bottom - top - 30)  # (a row's top half is hidden above that)
            if not combos_loading(img):
                break
            ctl.sleep(0.15)
        page = combo_page(img)
        for i, (sure, found) in page.items():
            if sure > seen.get(i, (0,))[0]:
                seen[i] = sure, found
        return page
    try:
        g.open_menu("Bees")
        if g.open_tab() != V.MENU_TABS.index("Bees"):
            raise RuntimeError("the Bees menu didn't open")
        to_top(g, ctl, top, bottom)
        at = next(((x + w // 2, top + y + h // 2) for t, (x, y, w, h) in ocr.read(g.shot(0, top, PANEL_W, 260), scale=1.5)
                   if t.strip().lower() == "combos"), None)
        if not at:
            raise RuntimeError("no Hive Combos button in the Bees menu")
        g.click_at(*at, stay=True)
        for _ in range(20):
            ctl.sleep(0.1)
            if is_open():
                break
        else:
            raise RuntimeError("the Hive Combos window didn't open")
        to_top(g, ctl, top, bottom)
        text = " ".join(t for t, _ in ocr.read(g.shot(0, top, PANEL_W, min(260, bottom - top)), scale=1.5))
        m = re.search(r"([\dOoIl|]+)\s*of\s*([\dOoIl|]{3})\s*Hive", text)  # "You've Discovered II of 2O4 Hive Combos"
        total = tuple(int(re.sub("[Il|]", "1", re.sub("[Oo]", "0", n))) for n in m.groups()) if m else None
        ids = _combo_tiles()[0]
        for end, way in ((ids[-1], -2.1), (ids[0], 1.4)):  # down 3 rows at a time; up again, by 2, if a tooltip hid some
            for _ in range(80):  # 17 pages in a full-size window, more in a small one
                if end in look():
                    break
                scroll(g, way, top, bottom)
                ctl.sleep(0.4)
            win.mouse_move(g.x + PANEL_W + 60, g.y + (top + bottom) // 2)  # off the list: no tooltip over its last tiles
            win.mouse_nudge()
            ctl.sleep(0.3)
            look()
            if len(seen) == len(ids):
                break
    finally:
        g.close_menus()
    found = sorted(i for i, (_, f) in seen.items() if f)
    if total and total[1] != len(ids):
        return {"msg": f"The game has {total[1]} Hive Combos now and Hive Mind knows {len(ids)}, so nothing was marked."}
    if len(seen) < len(ids) or total and total[0] != len(found):
        ctl.log(f"Hive Combos: read {len(seen)} of {len(ids)} tiles, {len(found)} discovered, the game says {total and total[0]}", "warn")
        return {"msg": f"Couldn't read the whole list ({len(seen)} of {len(ids)} combos, {len(found)} discovered"
                       + (f", the game says {total[0]}" if total else "") + "). Nothing was changed. Try again."}
    (folder() / "combos.json").write_text(json.dumps({"found": found}), encoding="utf-8")
    ctl.log(f"Hive Combos: {len(found)} of {len(ids)} discovered", "ok")
    return {"msg": f"{len(found)} of {len(ids)} Hive Combos discovered.", "found": found}


def combo_named(text):
    """The combo a line like 'Hive Combo discovered: "Evapor-Hate"!' names (its id), None if it's none for sure."""
    from difflib import SequenceMatcher
    from .combos import combos
    plain = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())
    said = re.split(r"discovered", text, flags=re.I)[-1]
    if len(plain(said)) < 4:
        return None
    a, b = sorted(((SequenceMatcher(None, plain(said), plain(c["name"])).ratio(), c["id"]) for c in combos()), reverse=True)[:2]
    return a[1] if a[0] >= 0.95 or a[0] >= 0.75 and a[0] - b[0] >= 0.1 else None  # (Red Buds, Blue Buds)


def combos_said(g, everywhere=True):
    """The ids of the combos the game says you just discovered (screenshots of 2026-12-27): the yellow line in the message feed at
    the bottom right and, everywhere=True, the card "Hive Combo Discovered!" in the middle and the message list at the top right."""
    said, k = [], max(1, g.h / 1009)

    def yellow(x, y, w, h, need, tall, scale):
        """The text of every yellow line in this part of the screen."""
        img = g.shot(x, y, w, h)[..., :3].astype(int)
        rows = np.nonzero(((img[..., 0] > 200) & (img[..., 1] > 150) & (img[..., 0] - img[..., 2] > 110)).sum(1) >= need)[0]
        for r in np.split(rows, np.nonzero(np.diff(rows) > 2)[0] + 1):
            if tall[0] <= len(r) <= tall[1]:
                line = ocr.read(img[max(0, r[0] - 5):r[-1] + 6].astype(np.uint8), scale=scale)
                text = " ".join(t for t, _ in sorted(line, key=lambda l: l[1][0]))
                if re.search(r"combo\s*discovered", text, re.I):
                    said.append(text)
    x = g.w - int(365 * k)
    yellow(x, int(g.h * 0.45), g.w - x - 8, int(g.h * 0.55) - 8, 150, (14, 40), 1.5)
    if everywhere:
        yellow(g.w - 485, 100, 415, 260, 25, (4, 14), 3)
        lines = ocr.read(g.shot(g.w // 2 - 420, int(g.h * 0.28), 840, int(g.h * 0.32)), scale=1.5)
        for t, (x, y, w, h) in lines:
            if re.search(r"combo\s*discovered", t, re.I):  # the card: its name is the line in quotes under the picture
                said += [n for n, (nx, ny, nw, nh) in lines if 60 < ny - y < 200 and abs(nx + nw / 2 - x - w / 2) < 60 and re.search(r"[\"'\u201c\u201d]", n)]
    return {i for i in map(combo_named, said) if i}


def combos_in_list(g):
    """The discovered ones on screen while you have the game's Hive Combos list open."""
    if not g._menu(lambda strip, row, k: V.combos_window(strip, row, k) or None):
        return set()
    top = (g.oy or 21) + 170 - 21
    return {i for i, (_, found) in combo_page(g.shot(0, top, PANEL_W, g.h - 120 - top)).items() if found}


def add_combos(ids):
    """Newly discovered combos into combos.json: (the new ones, all of them)."""
    f = folder() / "combos.json"
    try:
        had = set(json.loads(f.read_text(encoding="utf-8"))["found"])
    except (OSError, ValueError, KeyError, TypeError):
        had = set()
    new = set(ids) - had
    if new:
        f.write_text(json.dumps({"found": sorted(had | new)}), encoding="utf-8")
    return sorted(new), sorted(had | new)


def scroll(g, notches, top, bottom):
    # Park in the middle of the menu panel and stay there (user: the thin scroll bar at its edge was often
    # missed, and moving away and back can miss too). The row under the cursor turns blue; reads don't mind.
    # A notch moves a fixed ~100 px whatever the window size, so in a smaller window the panel is shorter and
    # the tuned steps jumped past whole rows (owner, 2026-12-08): shrink the steps with the panel.
    # A step is "notches" of 100 px (one notch at 1920x1009 here), shrunk with the panel; how many wheel units
    # that takes on this PC comes from the scroll-speed check (_PX_PER_UNIT, measured in to_top).
    k = min(1.0, (bottom - top) / FULL_PANEL)
    px = notches * 100 * k
    win.wheel_at(g.x + PANEL_W // 2, g.y + (top + bottom) // 2, 0, units=px / _PX_PER_UNIT.get((g.w, g.h), 100 / 120))


_PX_PER_UNIT = {}  # (window w, h) -> menu pixels moved per wheel unit (120 units = 1 notch), measured once


def _text_mask(g, top, bottom):
    # only the white text: the panels are see-through, so the game moving behind them changes everything else
    return g.shot(0, top, PANEL_W, bottom - top).min(-1) >= 200


def _shift(a, b):
    """How many px the list moved up between masks a and b, and how well it matched (differing px per text px in
    the overlap; 1.0 when there's too little text to tell). At most half the panel: with bigger shifts the overlap
    was a thin strip, often blank, that "matched" perfectly (logged 2756 px per notch, 2026-12-08)."""
    H = a.shape[0]

    def score(d):
        text = int(a[d:].sum()) + int(b[:H - d].sum())
        return (a[d:] != b[:H - d]).sum() / text if text >= 400 else 1.0
    d = min(range(0, H // 2), key=score)
    return d, float(score(d))


def measure_scroll(g, ctl, top, bottom):
    """Scroll-speed check (owner's idea, 2026-12-08): on the owner's laptop one notch moved a whole page, so rows
    were skipped and Movespeed was missed. With the list at the top, scroll down a quarter notch, see how far it
    moved, scroll back. Once per window size."""
    if (g.w, g.h) in _PX_PER_UNIT:
        return
    x, y = g.x + PANEL_W // 2, g.y + (top + bottom) // 2
    a = _text_mask(g, top, bottom)
    win.wheel_at(x, y, 0, units=-30)
    ctl.sleep(0.4)
    d, diff = _shift(a, _text_mask(g, top, bottom))
    win.wheel_at(x, y, 0, units=60)  # back to the top (extra is harmless there)
    ctl.sleep(0.3)
    if d >= 4 and diff < 0.15:  # a clean match; a list too short to scroll moves 0: keep the default
        _PX_PER_UNIT[(g.w, g.h)] = d / 30
        ctl.log(f"Menu scroll speed: {d / 30 * 120:.0f} px per wheel notch", "info")


def to_top(g, ctl, top, bottom, down=False):
    """Scroll a menu list up (or down, to the bottom) until it stops moving."""
    prev = None
    for _ in range(15):
        win.wheel_at(g.x + PANEL_W // 2, g.y + (top + bottom) // 2, -25 if down else 25)  # whole notches: far
        ctl.sleep(0.3)
        # (10 s in the Quests menu when the whole picture was compared, 2026-12-08)
        img = _text_mask(g, top, bottom)
        if prev is not None and (img != prev).mean() < 0.002:
            if not down:
                measure_scroll(g, ctl, top, bottom)
            return
        prev = img


RINGS = {"grey": (177, 187, 180), "orange": (221, 137, 12), "green": (50, 215, 49)}


def _ring_score(Fm, h, w, r0, r1):
    """Share of ring-coloured pixels on the annulus r0..r1 around every pixel (FFT convolution)."""
    yy, xx = np.mgrid[-int(r1) - 1:int(r1) + 2, -int(r1) - 1:int(r1) + 2]
    d = np.hypot(yy, xx)
    k = ((d >= r0) & (d <= r1)).astype(float)
    k /= k.sum()
    K = np.zeros((h, w))
    kh, kw = k.shape
    K[:kh, :kw] = k[::-1, ::-1]
    K = np.roll(K, (-(kh // 2), -(kw // 2)), (0, 1))
    return np.fft.irfft2(Fm * np.fft.rfft2(K), s=(h, w))


def _equip_slots(img, box=None):
    """Every equipped-item circle right of the hotbar, however many there are and however they're laid out
    (it varies by player, and the size by window). Each circle has a thin coloured ring (grey amulet, orange
    gear, green voucher): look for ring colour on a circle with no ring colour just inside or outside it, so
    flowers and other blobs of the same colours don't count. Returns [(x, y, ring)] bottom row first.
    box (x0, y0, x1, y1): search there instead (mobile_layout looks in the top-left band)."""
    H, W = img.shape[:2]
    x0, y0, x1, y1 = box or (W // 2 + 180, max(0, H - 320), W, H)
    a = img[y0:y1, x0:x1, :3].astype(int)
    h, w = a.shape[:2]
    m = np.zeros((h, w))
    for c in RINGS.values():
        m = np.maximum(m, np.abs(a - c).sum(-1) < 60)
    Fm = np.fft.rfft2(m)
    best = None
    for R in range(8, 22):  # ring radius (12 at 1920x1009)
        s = _ring_score(Fm, h, w, R - 0.7, R + 0.7) - np.maximum(_ring_score(Fm, h, w, R - 3.7, R - 2.3),
                                                                  _ring_score(Fm, h, w, R + 2.3, R + 3.7))
        if best is None or s.max() > best[0]:
            best = (s.max(), R, s)
    _, R, s = best
    out = []
    for idx in np.argsort(s.ravel())[::-1]:
        y, x = divmod(int(idx), w)
        if s[y, x] < 0.4:
            break
        if any(abs(x - px) < R and abs(y - py) < R for px, py, _ in out):
            continue
        ring = Counter(min(RINGS, key=lambda k: np.abs(a[yy, xx] - RINGS[k]).sum())
                       for t in np.linspace(0, 2 * np.pi, 24, endpoint=False)
                       for yy, xx in [(int(round(y + R * np.sin(t))), int(round(x + R * np.cos(t))))]
                       if 0 <= yy < h and 0 <= xx < w).most_common(1)[0][0]
        out.append((x, y, ring))
    rows = []  # bottom row first, left to right (centres in a row differ by a pixel or so)
    for x, y, r in sorted(out, key=lambda p: -p[1]):
        if not rows or rows[-1][0][1] - y > R:
            rows.append([])
        rows[-1].append((x0 + x, y0 + y, r))
    return [p for row in rows for p in sorted(row)]


def mobile_layout(img):
    """Roblox is showing BSS's mobile (touch) layout: the gear/amulet/voucher circles sit in the top-left buff
    row instead of right of the hotbar, and menus are much shorter. Nothing reads right in it. Seen 2026-12-08
    on the owner's PC (13 circles at the top, none at the bottom). A player with no gear has no circles at all,
    so that never counts as mobile."""
    H, W = img.shape[:2]
    return not _equip_slots(img) and len(_equip_slots(img, (0, 0, min(W, 1000), min(H, 200)))) >= 3


def _tooltip_box(img, before=None):
    """The dark hover tooltip in img, cropped, or None. With `before` (the same area with nothing hovered),
    only dark pixels that appeared count, so dark scenery can't join the box."""
    # It's see-through: dark green (13,31,15) over grass, near-black (20,20,20) over the grey road (2026-12-08;
    # only accepting the green cut tooltips over the road short or missed them).
    dark = img.max(-1) < 60
    if before is not None:
        dark &= np.abs(img.astype(int) - before.astype(int)).max(-1) > 25
    rows = np.where(dark.sum(1) > 60)[0]
    if len(rows) < 20:
        return None
    cols = np.where(dark[rows].sum(0) > len(rows) * 0.6)[0]
    if len(cols) < 60:
        return None
    return img[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


# Glyph advances of the tooltip font in px (measured on the game's tooltips): used to tell "+27%" from "+2700".
_ADV = {"+": 9, "x": 8, "1": 5, ".": 4, ",": 4, "%": 8}


def _width(s):
    return sum(_ADV.get(c, 9) for c in s) - 2


def _bands(box):
    """Row ranges of the tooltip's text lines."""
    on = (box.min(-1) >= 150).any(1)
    out, y = [], 0
    while y < len(on):
        if on[y]:
            y0 = y
            while y < len(on) and on[y]:
                y += 1
            out.append((y0, y))
        y += 1
    return out


# Stats the game shows as flat numbers ("+9 Player Movespeed"); "%" and a digit are the same width, so for
# these the width can't decide and "%" is never assumed.
FLAT = ("convert amount", "movespeed", "jump power", "movement collection")  # flat Capacity is "250,000"
# Words of stat names, to snap OCR slips ("Pdllen", "Stunhp") back to the real word.
VOCAB = ("Pollen Bee Bees Attack Capacity Convert Rate Amount Red Blue White Colorless Bomb Buzz Bubble Flame "
         "Field Stump Spider Clover Pumpkin Patch Bamboo Pineapple Sunflower Dandelion Mushroom Strawberry Cactus "
         "Rose Pine Tree Mountain Top Coconut Pepper Honey From Tokens Critical Chance Power Defense Instant "
         "Conversion Ability Token Lifespan Loot Luck Goo Bond Treats Player Movespeed Jump Movement Collection "
         "Gather Honeymaking Speed Precision Duration Haste Focus Pulser Passive Needs Mask Diamond Drain Storm "
         "Petal Trail Star Guiding Pop Bombs").split()


def _fix_number(word, px, rest=""):
    """Windows OCR reads this tiny font's "%" as "0", "00", "1" or ".". Pick the reading of the first word
    whose width in the font matches the `px` it takes on screen: "+2700" is 44 px wide, "+27%" 33."""
    if not re.match(r"^[+x*]?[\dl]", word):
        return word
    sign = word[0].replace("*", "+") if word[0] in "+x*" else ""
    body = word[len(sign):].replace("l", "1")
    if sign == "x":  # multipliers never have "%"
        return "x" + re.sub(r"[^\d.]", "", body)
    if re.match(r"^\d{1,3}([.,]\d{3})+$", body):  # 250,000 (often read 250.000)
        return sign + re.sub(r"\D", "", body)
    d = re.sub(r"[^\d.]", "", body)
    whole = d.rstrip(".")
    pct = [sign + d[:k].rstrip(".") + "%" for k in range(1, len(d) + 1) if d[:k].rstrip(".")]
    flat = any(f in rest.lower() for f in FLAT)
    if flat or not pct:
        return sign + whole
    options = pct if "%" in word else [sign + whole] + pct
    return min(options, key=lambda o: (abs(_width(o) - px), not o.endswith("%")))


def _snap(word):
    from difflib import get_close_matches
    core = re.sub(r"[^A-Za-z?]", "", re.sub(r"[^\x20-\x7e]", "?", word))
    if "?" in core:  # an unreadable letter: "B?e" -> Bee
        hits = [v for v in VOCAB if re.fullmatch(core.replace("?", "."), v)]
        if len(hits) == 1:
            return hits[0]
    if len(core) < 3 or core in VOCAB:
        return word
    m = get_close_matches(core, VOCAB, n=1, cutoff=0.7)
    return m[0] if m else word


def _tooltip(box):
    """Tooltip lines, OCR'd one line at a time (dark padding, inverted, scaled 4x reads best)."""
    out, pad, sc = [], 12, 4
    for y0, y1 in _bands(box):
        line = box[max(0, y0 - 2):y1 + 2]
        g = np.pad(line.min(-1), pad)
        im = Image.fromarray((255 - g).astype(np.uint8))
        im = np.asarray(im.resize((im.width * sc, im.height * sc), Image.LANCZOS))
        words = ocr.read(np.dstack([im] * 3), scale=1, words=True)
        if not words:
            continue
        words.sort(key=lambda w: w[1][0])
        if len(words) > 1 and len(words[0][0]) <= 2 and not re.match(r"^[+x*]", words[0][0]) \
                and re.match(r"^[+x*]", words[1][0]):
            words = words[1:]  # a stray mark left of "+9 ..."
        first, (_, _, ww, _) = words[0]
        rest = " ".join(_snap(t) for t, _ in words[1:])
        text = f"{_fix_number(first, ww / sc, rest)} {rest}".strip()
        out.append(text.replace("*Passive", "+Passive"))
    return out


_STAT = re.compile(r"^([+x-])([\d.]+)(%?)\s+(.+)$")  # "-2% Monster Respawn Time" is a minus stat


def parse_stats(lines):
    """Tooltip stat lines -> ([[stat, kind, value]], [passives]); kind is "%", "x" or "+"
    (an item can have "+250000 Capacity" and "+50% Capacity" both)."""
    stats, passives = [], []
    for t in lines:
        if t.lower().startswith("+passive:"):
            passives.append(t.split(":", 1)[1].strip())
            continue
        m = _STAT.match(t)
        if m:
            op, val, pct, name = m.groups()
            try:
                stats.append([name.strip(" -.:;'"), "x" if op == "x" else "%" if pct else "+", float(val)])
            except ValueError:
                pass
    return stats, passives


def _looks_like_name(t):
    """An item name ("Supreme Star Amulet", "x2 Bee Gather Voucher"), not a jumble of stat lines."""
    return bool(t) and "%" not in t and "+" not in t and len(t.split()) <= 5


def _hover_tooltip(g, ctl, x, y, x0, y0, before):
    """Hover the circle at (x, y) and read its tooltip's lines ([] if none showed)."""
    # Jump next to the circle, then slide onto it like a hand would: Roblox shows the tooltip on real
    # mouse movement over the icon, not on a cursor that just appears there.
    win.mouse_move(g.x + x - 9, g.y + y - 6)
    ctl.sleep(0.05)
    win.mouse_glide(g.x + x, g.y + y)
    box = None
    for i in range(8):  # the tooltip shows a moment after the cursor moves onto the circle
        win.mouse_glide(g.x + x + (2 if i % 2 else -2), g.y + y + (1 if i % 2 else -1), steps=3, secs=0.04)
        ctl.sleep(0.2)
        box = _tooltip_box(g.shot(x0, y0, g.w - x0, g.h - y0), before)
        if box is not None:
            ctl.sleep(0.15)  # let it finish drawing
            box = _tooltip_box(g.shot(x0, y0, g.w - x0, g.h - y0), before)
            break
    return _tooltip(box) if box is not None else []


def read_equipment(g, ctl):
    """Hover each amulet/gear circle right of the hotbar and read its tooltip.
    Returns [{"name", "stats": [...], "ring": grey|orange|green}]."""
    g.refresh()
    img = g.shot(0, 0, g.w, g.h)
    slots = _equip_slots(img)
    out = []
    x0, y0 = max(0, slots[0][0] - 420) if slots else 0, max(0, g.h - 500)
    win.mouse_move(g.x + 600, g.y + 300)  # off the circles: no tooltip in the "before" picture
    ctl.sleep(0.3)
    before = g.shot(x0, y0, g.w - x0, g.h - y0)
    for x, y, ring in slots:
        lines = []
        for attempt in range(2):
            if attempt:
                # A tooltip still fading out next to the new one read as both at once ("x2 x2 Bee Bee Gather
                # Gather Vouche...", "+99% +84% King Bam...", 2026-12-09): move off, let it go, hover again.
                win.mouse_move(g.x + 600, g.y + 300)
                ctl.sleep(0.5)
            lines = _hover_tooltip(g, ctl, x, y, x0, y0, before)
            if lines and _looks_like_name(lines[0]):
                break
        if lines and _looks_like_name(lines[0]):
            stats, passives = parse_stats(lines[1:])
            out.append({"name": lines[0], "ring": ring, "lines": lines[1:], "stats": stats, "passives": passives})
        else:
            ctl.log(f"No readable tooltip for the item at {x},{y}" + (f" (read {lines[0]!r})" if lines else ""), "warn")
    win.mouse_move(g.x + 600, g.y + 300)
    return out


def _speed_buffs(g):
    """The speed buffs showing now, in words ("" if none)."""
    g._buff_t = 0  # read the icons fresh, not the 0.25 s cache
    haste, bear, others = g._buffs()
    return ", ".join(([f"Haste x{haste}"] if haste else []) + ([f"{bear} Bear Morph"] if bear else [])
                     + sorted(others))


def gear_speed(acc):
    """The base move speed your gear adds up to (Gummy Boots 9 + Ant Amulet 3 -> 32), None if no gear was read."""
    add, mult = 20.0, 1.15 if "Hasty Bee" in (acc.get("gifted") or []) else 1.0
    for e in acc.get("equipment") or []:
        for stat, kind, val in e.get("stats", []):
            if stat.lower() == "player movespeed":
                add, mult = add + val * (kind == "+"), mult * (val if kind == "x" else 1 + val / 100 if kind == "%" else 1)
    return round(add * mult, 1) if acc.get("equipment") else None


def read_movespeed(g, ctl, gear=None):
    """Your base move speed from the game's Settings menu (Character Stats > "Movespeed"), which includes gear
    and any speed buff that's up. No waiting for buffs to run out (owner, 2026-12-09: too slow): the buffs
    showing are taken back out (Game.unbuffed: 41.6 with Haste x3 -> 32). The read only counts if the same
    buffs show before and after it (a Haste stack gained mid-read would be wrong). gear: see gear_speed.
    Returns (speed, None) or (None, why)."""
    g.refresh()
    try:
        # Scroll to Movespeed once, then re-read just the number between two buff checks until they agree
        # (re-opening the menu per try took ~6 s and buffs building up in a field kept changing, 2026-12-09)
        if not _goto_movespeed(g, ctl):
            return None, "couldn't find Movespeed in the Settings menu's stats"
        # The see-through Haste icon can go unseen for a while: shaded in its last seconds (35.6 for 32, 2026-12-23), or
        # over the honeycomb at the hive (35.2 for 32, one stack, 2026-12-25). So a speed counts at once only when your
        # gear adds up to it. Otherwise the same base has to hold for 21 s (a Haste stack lasts 20), or come out as two
        # different numbers of stacks on top of the gear's, one of them small: with two big ones it's the gear that wasn't
        # read whole (boots' tooltip missing: 30 looks like 20 with 5, and every walk would be timed for 20).
        first, stacks, end = None, set(), time.time() + 60
        while time.time() < end:
            before = _speed_buffs(g)
            v = _movespeed_on_page(g)
            if v and _speed_buffs(g) == before:
                base = g.unbuffed(v) if before else v
                extra = (base / gear - 1) * 10 if gear else 0
                if 0.5 < extra < 10.5 and abs(extra - round(extra)) < 0.03:
                    stacks.add(round(extra))
                if len(stacks) > 1 and min(stacks) <= 2:
                    ctl.log(f"Movespeed {v} read with a Haste that didn't show: base speed {gear} (your gear)", "info")
                    return gear, None
                sure = gear and abs(base - gear) <= 0.3
                if not sure and (first is None or abs(base - first[1]) > 0.3):
                    first = time.time(), base
                elif sure or time.time() - first[0] >= 21:
                    if before:
                        ctl.log(f"Movespeed {v} read with {before} up: base speed {base}", "info")
                    return base, None
            ctl.sleep(0.4)
        return None, "speed buffs kept changing"
    finally:
        g.close_menus()

def _movespeed_on_page(g):
    """The Movespeed value if its row is on screen in the open Settings menu, else None."""
    top, bottom = g.offset() + 140, g.h - 120
    lines = ocr.read(g.shot(0, top, PANEL_W, bottom - top), scale=1.5)
    label = next((b for t, b in lines if ocr.similar(t.split(":")[0], "Movespeed", 0.85) and "bee" not in t.lower()), None)
    if label:  # its value is on the same row, in the right-hand column
        cy = label[1] + label[3] / 2
        for t, b in lines:
            m = re.fullmatch(r"\s*(\d{1,3}(?:[.,]\d+)?)\s*", t)
            if m and b[0] > 150 and abs(b[1] + b[3] / 2 - cy) < 10:
                v = float(m.group(1).replace(",", "."))
                if 10 <= v <= 120:
                    return v
    return None


def _goto_movespeed(g, ctl):
    """Open the Settings menu and scroll until the Movespeed row shows; the menu is left open. Returns the
    value read there (None if it wasn't found). One notch moves the list ~100 px of a ~730 px panel and Movespeed
    is ~15 notches down (2026-12-08): jump close (or to where it was last found), step 6; else a full pass."""
    g.open_menu("Settings")
    top, bottom = g.offset() + 140, g.h - 120
    v = _movespeed_on_page(g)
    if v:
        return v
    for start in (_MOVESPEED_AT.get("n", 12), 0):
        to_top(g, ctl, top, bottom)
        done = start
        if start:
            scroll(g, -start, top, bottom)
            ctl.sleep(0.35)
        for _ in range(4 if start else 14):
            v = _movespeed_on_page(g)
            if v:
                _MOVESPEED_AT["n"] = max(0, done - 2)
                return v
            scroll(g, -6, top, bottom)
            done += 6
            ctl.sleep(0.35)
    return None


def _read_movespeed_stat(g, ctl):
    """The Movespeed number from the Settings menu's Character Stats (menu closed afterwards), or None."""
    try:
        return _goto_movespeed(g, ctl)
    finally:
        g.close_menus()

_MOVESPEED_AT = {}  # notches down the Settings menu where Movespeed was last found


CASE_X = (284, 190)  # the Beequip Case's red X (also the X of a beequip's details), client px at 1920x1009


def _case_title(g):
    return " ".join(t for t, _ in ocr.read(g.shot(0, 150, 320, 80), scale=1.5))


def _details_open(g):
    """A beequip's details are showing (they have Unequip/Discard buttons; the list doesn't)."""
    text = " ".join(t for t, _ in ocr.read(g.shot(0, 150, 320, 700), scale=1)).lower()
    return any(w in text for w in ("unequip", "discard", "waxes used"))


def open_inventory_window(g, ctl, title):
    """Open the Beequip Case or Sticker Book: the two buttons at the top of the Inventory."""
    for _ in range(2):
        g.open_menu("Inventory")
        if g.open_tab() == V.MENU_TABS.index("Inventory"):
            break
    else:  # never scroll with no menu open: the wheel zooms the camera instead (2026-12-09)
        raise RuntimeError("the Inventory didn't open")
    oy = g.offset()
    word = title.split()[0].lower()
    btn = None
    for _ in range(3):
        # the buttons scroll with the list, and the snapshot just read the whole Inventory (left at the bottom:
        # menus remember their scroll), so they were never on screen in real snapshots (2026-12-08)
        to_top(g, ctl, oy + 140, g.h - 120)
        btn = next((b for t, b in ocr.read(g.shot(0, oy + 60, PANEL_W, 200), scale=1.5) if word in t.lower()), None)
        if btn:
            break
        ctl.sleep(0.4)
    if not btn:
        g.close_menus()
        raise RuntimeError(f"didn't find the {title} button in the Inventory")
    g.click_at(btn[0] + btn[2] // 2, oy + 60 + btn[1] + 10)
    ctl.sleep(1.0)
    if title.lower() not in _case_title(g).lower():
        g.close_menus()
        raise RuntimeError(f"the {title} didn't open")


def read_icicles(g, ctl):
    """Monster Respawn Time from Icicles beequips: Inventory > Beequip Case lists your beequips; hovering an
    item's icon and clicking it shows its stats (owner, 2026-12-08). Only reads: before every icon click the
    window must say "Beequip Case" (a beequip's details have Unequip and Discard buttons where icons are).
    Returns (total % reduction, [one line per Icicles], [every beequip name in the case, for the Inventory tab])."""
    total, found = 0.0, []
    _close_case(g, ctl)  # left open earlier: clicking Inventory over it closes everything
    open_inventory_window(g, ctl, "Beequip Case")
    seen, stale = [], 0
    try:
        for _ in range(20):
            img = g.shot(90, 250, 220, g.h - 380)
            rows = [(t, b[1] + 250) for t, b in ocr.read(img, scale=1.5) if b[3] >= 14 and len(t) <= 22
                    and not t[:1].islower()]  # titles only (descriptions are smaller/longer lines)
            names = [t for t, _ in rows]
            k = max((n for n in range(min(len(seen), len(names)), 0, -1) if seen[-n:] == names[:n]), default=0)
            new = rows[k:]
            seen += [t for t, _ in new]
            stale = stale + 1 if not new else 0
            for name, y in new:
                if not ocr.similar(name, "Icicles", 0.75):
                    continue
                if _details_open(g):  # never click an icon spot while Unequip/Discard could be there
                    raise RuntimeError("a beequip's details were open instead of the list")
                x, iy = g.x + 40, g.y + y + 27  # the icon left of the title
                win.mouse_move(x - 9, iy - 6)
                ctl.sleep(0.05)
                win.mouse_glide(x, iy)
                for i in range(3):
                    win.mouse_glide(x + (2 if i % 2 else -2), iy, steps=3, secs=0.04)
                    ctl.sleep(0.25)
                win.click()
                ctl.sleep(1.0)
                lines = [t for t, _ in ocr.read(g.shot(0, 150, 320, 700), scale=1.5)]
                for t in lines:
                    m = re.search(r"(\d+(?:\.\d+)?)\s*%.*respawn", t, re.I)
                    if m:
                        total += float(m.group(1))
                        found.append(t)
                if not any("respawn" in t.lower() for t in lines):
                    found.append("Icicles: no Monster Respawn line read")
                g.click_at(*CASE_X)  # back to the list
                ctl.sleep(0.8)
            if stale >= 2:
                break
            scroll(g, -3, 250, g.h - 130)
            ctl.sleep(0.5)
    finally:
        _close_case(g, ctl)
        g.close_menus()
    return round(total, 1), found, seen


def _close_case(g, ctl):
    """Close a beequip's details and the Beequip Case if they're open (its title and X scroll with the list)."""
    if _details_open(g):
        g.click_at(*CASE_X)  # details -> list
        ctl.sleep(0.8)
    text = " ".join(t for t, _ in ocr.read(g.shot(0, 150, 320, 700), scale=1)).lower()
    if "equipped" not in text and "beequip case" not in text:
        return
    for _ in range(3):
        scroll(g, 25, 250, g.h - 130)
        ctl.sleep(0.2)
    if "beequip case" in _case_title(g).lower():
        g.click_at(*CASE_X)
        ctl.sleep(0.6)


def write_log(acc):
    """settings/profiles/<profile>/account_log.txt: the latest snapshot only (replaced each time), in sections."""
    det = acc.get("detected", {})
    out = [f"PLAYER SNAPSHOT  {acc['time']}  (profile {profile()})",
           "Complete" if acc.get("complete") else "NOT complete (stopped early): Auto-fill is off", ""]

    def section(title, lines):
        out.extend([f"== {title} ==", *(lines or ["(nothing read)"]), ""])

    section("Problems", [f"- {p}" for p in acc.get("problems", [])] or ["none"])
    if acc.get("bought"):
        section("Bought by Auto Progress", acc["bought"])
    section("Detected for Auto-fill", [
        f"Bee count: {acc.get('beeTotal')}",
        f"Move speed: {det.get('moveSpeed') or '-'}" + (f"  ({det['moveSpeedWhy']})" if det.get("moveSpeedWhy") else ""),
        f"Hive slot: {det.get('hiveSlot') or '-'}" + (f"  ({det['hiveSlotWhy']})" if det.get("hiveSlotWhy") else ""),
        f"Monster respawn time: -{det.get('monsterRespawn', 0):g}%  ({det.get('monsterRespawnWhy', '-')})"])
    counts = acc.get("bees", {})
    section("Bees", [f"{acc.get('beeTotal')} bees, {len(counts)} types"] +
            [f"  {b}" + (f" x{counts[b]}" if counts.get(b) else "") + (" (gifted)" if b in acc.get("gifted", []) else "")
             for b in sorted(set(acc.get("beesSeen", [])))])
    section("Amulets", [f"{e['name']}: " + ", ".join(e["lines"]) for e in acc.get("amulets", [])])
    section("Gear", [f"{e['name']}: " + ", ".join(e["lines"]) for e in acc.get("equipment", [])
                     if e.get("ring") == "orange"])
    section("Gamepass buffs", [e["name"] for e in acc.get("equipment", []) if e.get("ring") == "green"])
    section("Planters", [f"{k} x{v}" for k, v in acc.get("planters", {}).items()])
    section("Quests", [f"{k}: " + "; ".join(o["text"] + (" (done)" if o["done"] else "") for o in objs)
                       for k, objs in acc.get("quests", {}).items()])
    section("Blender recipes you can make now", [f"{k} x{v}" for k, v in acc.get("craftable", {}).items()])
    section("Inventory", [f"{k}: {v}" for k, v in sorted(acc.get("items", {}).items())])
    log_file().write_text("\n".join(out), encoding="utf-8")


# The snapshot's steps, in the order they run (keys for scan(only=...) and the GUI's "Only some steps").
STEPS = {"inventory": "Inventory", "bees": "Bees", "quests": "Quests", "badges": "Badges", "gear": "Amulets and gear",
         "beequips": "Beequips / monster respawn", "slot": "Hive slot", "speed": "Move speed",
         "sprinkler": "Sprinkler", "stickers": "Sticker Book", "hive": "Hive picture"}
PART_OF = {"beequips": "Monster respawn time"}  # the name its problems are logged under


def scan(g, ctl, only=None):
    """The Player Snapshot (see _scan). Walks without gliding; that's undone at the end, however it ends."""
    g.no_glide = True
    try:
        return _scan(g, ctl, only)
    finally:
        g.no_glide = False


def _scan(g, ctl, only=None):
    """Read inventory, bees and quests; save and return the result. only: a list of STEPS keys to run just
    those (owner, 2026-12-09: re-check only the inventory, the sprinkler or the hive slot); everything else
    keeps what the last snapshot read."""
    from . import quests
    run = lambda k: not only or k in only
    ctl.status("Taking a Player Snapshot" + (f" ({', '.join(STEPS[k] for k in STEPS if run(k))})" if only else ""))
    g.refresh()
    g.focus()
    g.check_layout()
    old = {}
    if only:
        try:
            old = json.loads(account_file().read_text(encoding="utf-8"))
        except Exception:
            pass
    acc = dict(old)
    if run("inventory") or "time" not in acc:  # pickups count from the time of the last inventory read
        acc["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if not only and account_file().exists():  # tools, bags and gliders show nowhere in the game: what was bought stays
        try:
            acc["bought"] = json.loads(account_file().read_text(encoding="utf-8")).get("bought") or []
        except (OSError, ValueError, AttributeError):
            pass
    problems = []  # one plain reason per part that failed or read nothing (shown in the GUI)
    if only:  # keep earlier problems of steps not run this time
        problems = [p for p in old.get("problems", []) if not any(p.startswith(PART_OF.get(k, STEPS[k])) for k in only) and not p.startswith("Honey:")]

    def part(what, fn, empty):
        """Run one part of the snapshot; on an error or an empty result note why and carry on."""
        from .game import NoRoblox, Stop
        try:
            got = fn()
        except (Stop, NoRoblox):
            raise  # stopped (F5/Stop) or Roblox gone: the whole snapshot ends, unfinished
        except Exception as e:
            import traceback
            with open(SETTINGS / "debug.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Player Snapshot, {what}:\n{traceback.format_exc()}")
            problems.append(f"{what}: error ({type(e).__name__}: {e}); details in settings/debug.log")
            ctl.log(f"Player Snapshot · {what} failed: {e}", "warn")
            try:
                g.close_menus()
            except (Stop, NoRoblox):
                raise
            except Exception:
                pass  # a Sticker Book that won't close: later parts say so themselves, what was read is still saved
            return empty
        return got

    if getattr(ctl, "app", None):  # (it was never read here: the plans went on with an old number)
        part("Honey", lambda: _scan_honey(g, ctl, problems), None)
    if run("inventory"):
        in_use = set()
        acc["items"] = part("Inventory", lambda: read_list(g, ctl, "Inventory", in_use=in_use), {})
        acc["inUse"] = sorted(in_use)
        if only and not acc["items"] and old.get("items"):  # a re-read that got nothing keeps what you had
            acc["items"], acc["inUse"] = old["items"], old.get("inUse", [])
            acc["time"] = old.get("time", acc["time"])  # still those counts: what was picked up since stays added
        if not acc["items"]:
            problems.append("Inventory: no items read. The Inventory menu didn't open or its text couldn't be read "
                            "(is something covering the game, or is Roblox minimised?)")
        acc["planters"] = {k: v for k, v in acc["items"].items() if "planter" in k.lower()}
        from .crafting import craftable
        acc["craftable"] = craftable(acc["items"])
    if run("bees"):
        _scan_bees(g, ctl, acc, part, problems)
    if run("quests"):
        acc["questTitles"] = {}
        acc["quests"] = part("Quests", lambda: quests.parse(quests.read_log(g, ctl), all_givers=True,
                                                             titles=acc["questTitles"]), {})
        if not acc["quests"]:
            problems.append("Quests: no quests read (the Quests menu didn't open, or you have none)")
            if only and old.get("quests"):
                acc["quests"], acc["questTitles"] = old["quests"], old.get("questTitles", {})
    if run("badges") and getattr(ctl, "app", None):  # kept in progress.json (owner, 2026-12-24: the Badges page showed none)
        from . import autoplay
        got = part("Badges", lambda: autoplay.read_badges(g, ctl), {}) or {}
        gone = [b["name"] for b in autoplay.progress.BADGES["badges"] if b.get("menu_order") and b["key"] not in got]  # (the others only show once you have one)
        if gone:
            problems.append("Badges: none read" if not got else f"Badges: not read: {', '.join(gone[:4])}" + ("..." if len(gone) > 4 else "") + " (they keep what was read before)")
    if run("gear"):
        acc["equipment"] = part("Amulets and gear", lambda: read_equipment(g, ctl), [])
        if not acc["equipment"]:
            problems.append("Amulets and gear: no tooltips read (the circles right of the hotbar weren't found)")
            if only and old.get("equipment"):
                acc["equipment"] = old["equipment"]
        acc["amulets"] = [e for e in acc["equipment"] if "amulet" in e["name"].lower()]
        acc["gear"] = [e for e in acc["equipment"] if e["ring"] == "orange"]
    acc["problems"] = problems
    _scan_detect(g, ctl, acc, part, run)
    if not only:
        acc["complete"] = True  # ran to the end (a stopped snapshot never gets here and saves nothing)
    account_file().write_text(json.dumps(acc, indent=1), encoding="utf-8")
    if run("inventory") and acc.get("items") and acc["items"] is not old.get("items"):  # really re-read
        from . import pickups
        pickups.reset(acc["time"])  # the new baseline: pickups count from here
    write_log(acc)
    ctl.log(f"Player Snapshot: {len(acc.get('items', {}))} items, {acc.get('beeTotal')} bees, "
            f"{len(acc.get('planters', {}))} planter types, {len(acc.get('quests', {}))} quests, "
            f"{len(acc.get('amulets', []))} amulets, {len(acc.get('gear', []))} gear", "warn" if problems else "ok")
    for p in problems:
        ctl.log(f"Player Snapshot · {p}", "warn")
    return acc


def _scan_bees(g, ctl, acc, part, problems):
    # One pass over the Bees menu: types, counts, the header and each type's gifted star (it used to be read
    # twice: once here and again for the gifted check)
    bees, gifted, found = {}, {}, set()
    gifted.update(part("Bees", lambda: read_bee_faces(g, ctl, counts=bees, found=found), {}) or {})
    total = next((int(m.group(1)) for k in bees for m in [re.search(r"have\s+(\d+)\s+bee", k, re.I)] if m), None)
    if total is None:
        problems.append("Bees: couldn't read how many bees you have (the Bees menu header wasn't found)")
        total = acc.get("beeTotal")  # a re-read that got nothing keeps what you had
    acc["beeTotal"] = total
    if acc.get("beesSeen") and not any(map(bee_name, bees)):
        return
    acc["gifted"] = [k for k, v in gifted.items() if v]
    acc["giftedEver"] = sorted(found | set(acc["gifted"]) | set(acc.get("giftedEver") or ()))  # what the Star Hall counts
    acc["bees"], acc["beesSeen"] = {}, []
    for title, count in bees.items():
        name = bee_name(title)
        if name:
            acc["beesSeen"].append(name)
            if count:
                acc["bees"][name] = count


def _scan_detect(g, ctl, acc, part, run):
    # What settings can be filled in from the game (applied when you press Auto-fill settings; the hive slot at once).
    from . import players
    det = dict(acc.get("detected") or {})
    if run("sprinkler"):
        det["sprinklerSlot"] = check_sprinkler_slot(g, ctl)

    def detect_speed():
        det["moveSpeed"], det["moveSpeedWhy"] = read_movespeed(g, ctl, gear_speed(acc))

    def detect_mrt():
        """Monster Respawn Time reduction: Gifted Vicious Bee hive bonus -15%, plus any "Monster Respawn Time"
        stat on your amulets (Stick Bug Amulets roll it), plus Icicles beequips (Beequip Case)."""
        parts, total = [], 0.0
        if "Vicious Bee" in acc.get("gifted", []):
            total += 15
            parts.append("Gifted Vicious Bee 15%")
        for e in acc.get("equipment", []):
            for stat, kind, val in e.get("stats", []):
                if "respawn" in stat.lower():
                    total += val
                    parts.append(f"{e['name']} {val:g}%")
        # Saved before the Beequip Case, which may not open. An earlier total that's higher may have Icicles in it.
        if total >= (det.get("monsterRespawn") or 0):
            det["monsterRespawn"] = round(total, 1)
            det["monsterRespawnWhy"] = ", ".join(parts + ["Icicles not read"])
        ice, lines, acc["beequips"] = read_icicles(g, ctl)
        if ice:
            total += ice
            parts.append(f"Icicles {ice:g}%")
        parts += [l for l in lines if "no Monster" in l]
        det["monsterRespawn"] = round(total, 1)
        det["monsterRespawnWhy"] = ", ".join(parts) or "no reductions found"

    if run("beequips"):
        part("Monster respawn time", detect_mrt, None)

    def detect_slot():
        det["hiveSlot"], det["hiveSlotWhy"] = players.detect_hive_slot(g, ctl)
        slot, old = det["hiveSlot"], ctl.cfg("settings.hiveSlot", 3)
        if slot and slot != old:  # at once, not only with Auto-fill (owner, 2026-12-24): the next steps walk from it
            ctl.set_setting("settings.hiveSlot", slot)
            ctl.log(f"Hive slot: {old} → {slot} (found by the snapshot)", "ok")
        g.reset()

    if run("slot"):
        part("Hive slot", detect_slot, None)  # first (owner): the speed check may end up far from the hive
    if run("speed"):
        part("Move speed", detect_speed, None)

    def detect_sprinkler():
        det["sprinkler"], det["sprinklerWhy"] = read_sprinkler(g, ctl)

    if run("sprinkler"):
        part("Sprinkler", detect_sprinkler, None)

    def hive_picture():  # the same as Misc › Hive picture (owner, 2026-12-09: also a snapshot step)
        from . import misc
        msg = misc.hive_picture(g, ctl, bees_total=acc.get("beeTotal")).get("msg", "")
        if msg.startswith("Couldn't"):
            raise RuntimeError(msg)
        cells = json.loads((folder() / "hive.json").read_text(encoding="utf-8"))
        acc["drives"] = next((c["drives"] for c in cells.values() if c.get("drives")), None)  # Digital Bee's

    def sticker_book():
        from . import stickers
        acc["stickers"] = stickers.read_book(g, ctl, lambda g, ctl: open_inventory_window(g, ctl, "Sticker Book"))

    if run("stickers"):
        part("Sticker Book", sticker_book, None)
    if run("hive"):
        part("Hive picture", hive_picture, None)
    acc["detected"] = det
