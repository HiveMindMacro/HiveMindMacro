"""Buying, crafting and claiming for Auto Progress. The one rule here: a button is only clicked right after it was
read on the screen, and what's bought is named and priced as planned (2026-12-24: a blind click where the Blender's
arrow should have been landed on "Speed Up for 13 Tickets")."""
import json
import re
import time
from pathlib import Path

import numpy as np

from . import crafting, ocr, win
from .tasks import mark

# Red cannon to the badge building, then the corner next to the Blender (Natro's gtc-blender)
BLENDER = ("cannon\ndown e\nwait 0.1\nup e\ndown d s\nwait 0.925\nglide\nwait 2.85\nup s\nwait 1.45\ntap space\nup d\n"
           "wait 0.6\nw 4 w\nw 15 w a\nw 10 a\nw 1.5 s\nwait 0.2\nw 14 d\ndoor\nw 11 d\nwait 0.2\nrot r 2\nwait 0.2\nw 15 w\nw 1 w d\nw 7 w\n"
           "w 3 s\nw 26 a\nw 1 w a\nwait 0.3")
BLENDER_WALK = ("ramp\nw 67.5 s a\nrot r 4\nw 31 w\nw 7.8 a\nw 10 s\nw 5 d\nw 1.5 w\nw 60 a\nw 3.75 d\nw 38 w\nrot l 4\n"
                "w 14 d\nw 15 w a\nw 1 s\nwait 0.2\nw 14 d\ndoor\nw 11 d\nwait 0.2\nrot r 2\nwait 0.2\nw 15 w\nw 1 w d\nw 7 w\nw 3 s\n"
                "w 26 a\nw 1 w a\nwait 0.3")
ORDER = ["Red Extract", "Blue Extract", "Enzymes", "Oil", "Glue", "Tropical Drink", "Gumdrops", "Moon Charm", "Glitter",
         "Star Jelly", "Purple Potion", "Soft Wax", "Hard Wax", "Swirled Wax", "Caustic Wax", "Field Dice", "Smooth Dice",
         "Loaded Dice", "Super Smoothie", "Turpentine"]  # the Blender's pages, read in game; they wrap around
CRAFT_SECS = 300  # each item
SHOPS = json.loads((Path(__file__).parent / "data" / "shops.json").read_text(encoding="utf-8"))


UNITS = {"k": 1e3, "m": 1e6, "b": 1e9, "t": 1e12, "qd": 1e15}


def cannon(ctl):
    return ctl.cfg("settings.moveMethod", "Cannon") == "Cannon" and ctl.cfg("settings.glider", "Glider") != "None"


def texts(g, box):
    """[(text, x, y)] of what's written in box (x, y, w, h); x, y is the middle of the text, client coordinates."""
    x0, y0, w, h = box
    return [(t.strip(), x0 + x + bw // 2, y0 + y + bh // 2)
            for t, (x, y, bw, bh) in ocr.read(g.shot(x0, y0, w, h), scale=1.5)]


def says(text, word):
    """Is this text that button? Whole words only: "No" isn't in "Note", and "Make Oil" isn't "Make Glue"."""
    a, b = (re.sub(r"[^a-z0-9]", "", s.lower()) for s in (ocr.button(text), word))
    return a == b or (len(b) > 5 and abs(len(a) - len(b)) <= 1 and ocr.similar(a, b, 0.9))


def lit(img):
    """Whether a button is one that can be pressed: greyed ones keep their words but turn teal ("Make X" with too few
    ingredients is (37,133,129), "Equipped" (39,126,146)); green, red and yellow ones are clear colours."""
    r, gr, b = (float(v) for v in np.median(img.reshape(-1, 3), axis=0))
    return (gr > 1.5 * r and gr > 1.5 * b) or (r > 1.5 * b)


def press(g, ctl, word, box, green=False):
    """Click the button that says `word`, if it's there now and not greyed out (green: only when it's the green one)."""
    hit = next((t for t in texts(g, box) if says(t[0], word)), None)
    if not hit or not lit(img := g.shot(hit[1] - 60, hit[2] - 16, 120, 32)):
        return False
    if green and np.median(img.reshape(-1, 3), axis=0)[0] > np.median(img.reshape(-1, 3), axis=0)[1]:
        return False
    g.click_at(hit[1], hit[2])
    return True


def go(g, ctl, place, word="shop"):
    """Walk from the hive to a shop or giver of shops.json. True when its E prompt (naming `word`) shows."""
    p = SHOPS["shops"].get(place) or SHOPS["givers"].get(place) or {}
    path = p.get("route_cannon") if cannon(ctl) and p.get("route_cannon") else p.get("route")
    if not path:
        return False
    path += "".join("\n" + leg for leg in p.get("legs", {}).get(word, ()))  # the Star Hall: from its door to each generator
    head, seek, tail = path.partition("\nseek ")
    from . import chain
    from .game import PathFailed
    chain.reset(g)
    # (the Star Hall's legs end somewhere else each time: not on the map)
    spot = "" if p.get("legs") else f"giver:{place}" if place in SHOPS["givers"] else f"shop:{place}"
    straight = chain.go(g, spot, path)
    try:
        if not straight:
            g.from_hive(path)
            g.run_path(head, glide=True)
            if seek:  # indoors, looking for the prompt: short steps, no gliding
                g.run_path(("seek " + tail), glide=False)
            chain.arrive(g, spot)
    except PathFailed as e:
        ctl.log(f"{place}: {e}", "warn")
        return False
    for _ in range(6):  # the banner slides in: at the Pro Shop's door it was only half there (2026-12-24)
        if g.e_key() and word in g.prompt_text().lower():
            return True
        ctl.sleep(0.25)
    chain.missed(g)
    return straight and go(g, ctl, place, word)  # came straight from the last job: once more, from the hive


def spots(g):
    """In the open shop: the button's middle (x, y) and the top of the item's panel at the right edge. The panels keep their
    size in every window, only their place moves (1000x640 to 1920x1080 measured, 2026-12-25; scaled with the window's
    height, a small window's names came back cut or empty)."""
    return round(g.w * 0.4846), round(g.h * 0.845 - 26.6), round(g.h * 0.18 + 48)


def item(g):
    """(the item's name, the button's text, the button's place) in the open shop."""
    from .rbc import _shop_item
    return _shop_item(g, 170)


def next_item(g, ctl):
    x, y, _ = spots(g)
    g.click_at(x + 142, y - 2, stay=True)
    ctl.sleep(0.7)


def catalogue(g, ctl, most=25):
    """[(name, button)] of the open shop, only pressing the right arrow, until it's back at the first one."""
    out = []
    for _ in range(most):
        name, button, _ = item(g)
        if out and says(name, out[0][0]):
            break
        out.append((name, button))
        next_item(g, ctl)
    return out


def button_kind(text):
    """"buy" / "craft" / "equip" / "equipped" / "afford" (can't) / "locked" / None, with the price when it names one:
    ("buy", 333333333, "Honey"). "uy for 10,000 Honey" (its B cut off) still counts."""
    t = " ".join(text.split())
    m = re.search(r"uy for ([\d.,]+)\s?(K|M|B|T|Qd)?(?:\s*(?=Honey|Ticket)|\s+)(Honey|Tickets?|\w+)", t)  # ("1,000,000Honey" too)
    if m:
        n = float(m[1].replace(",", "")) * UNITS.get((m[2] or "").lower(), 1) \
            if re.fullmatch(r"\d{1,3}(,\d{3})*(\.\d+)?|\d+(\.\d+)?", m[1]) else None
        return "buy", round(n) if n else None, "Ticket" if m[3].startswith("Ticket") else m[3]
    low = t.lower()
    for word, kind in (("equipped", "equipped"), ("equip", "equip"), ("craft item", "craft"), ("afford", "afford"),
                       ("locked", "locked"), ("capacity", "full"), ("not for sale", "locked"), ("purchased", "owned")):
        if word in low:
            return kind, None, None
    return None, None, None


def _costs(g):
    """The ingredient counts under "Crafting Cost" (their icons aren't read): [150, 50, ...]."""
    lines = ocr.read(g.shot(g.w - 464, spots(g)[2], 225, 300), scale=2)
    return [int(n.replace(",", "")) for t, _ in lines for n in re.findall(r"[xX×]\s?([\d,]+)", t) if n.replace(",", "")]


def asked(g):
    """Whether a Yes/No box is open, by its colours alone (quick: no reading)."""
    img = g.shot(g.w // 2 - 250, g.h // 2 - 130, 500, 260).astype(int)
    r, gr, b = img[..., 0], img[..., 1], img[..., 2]
    blue = (abs(r - 50) < 22) & (abs(gr - 130) < 22) & (b > 225)
    return bool(blue.mean() > 0.06 and ((r > 150) & (gr < 70) & (b < 75)).mean() > 0.02 and ((gr > 100) & (r < 70) & (b < 90)).mean() > 0.02)


def question(g):
    """The text of an open Yes/No box, "" without one. The box looks the same everywhere."""
    lines = texts(g, (g.w // 2 - 250, g.h // 2 - 130, 500, 260))
    if not (any(says(t[0], "Yes") for t in lines) and any(says(t[0], "No") for t in lines)):
        return ""
    return " ".join(t[0] for t in lines if not says(t[0], "Yes") and not says(t[0], "No")) or "?"


def answer(g, ctl, want, never=("ticket", "robux", "combo")):
    """Yes to the open question if it names `want` (a word of it, or a function that says so) and nothing in `never`;
    else No ("combo": the game warns before a bee is taken out of a Hive Combo). True/False, None when nothing was asked."""
    q = question(g)
    if not q:
        return None
    low = q.lower()
    named = lambda w: re.search(rf"\b{re.escape(w.lower())}" if len(w) < 4 else re.escape(w.lower()), low)  # ("ant" isn't in "want")
    ok = bool(want(low) if callable(want) else any(named(w) for w in want)) and not any(w in low for w in never)
    ctl.log(f"The game asked: {q[:120]!r}: {'Yes' if ok else 'No'}", "info")
    press(g, ctl, "Yes" if ok else "No", (g.w // 2 - 250, g.h // 2 - 130, 500, 260))
    ctl.sleep(0.8)
    if q := question(g):  # asked twice, or the click didn't take: not something planned for
        ctl.log(f"The game asked: {q[:120]!r}: No", "info")
        press(g, ctl, "No", (g.w // 2 - 250, g.h // 2 - 130, 500, 260))
        ctl.sleep(0.5)
        return False
    return ok


def enter(g, ctl, place):
    """Walk there and open the shop. "" when it's open, else why not. (Leave with g.leave_shop.)"""
    if not go(g, ctl, place):
        return f"didn't get to {place}"
    g.close_chat()
    g.tap("e")
    ctl.sleep(1.5)
    return "" if g.in_shop() else f"{place} didn't open"


def look(g, ctl, place):
    """(why not, [(name, button)]) of a whole shop; presses nothing but the arrow."""
    ctl.status(f"Walking to {place} to look")
    why = enter(g, ctl, place)
    try:
        return why, [] if why else catalogue(g, ctl)
    finally:
        g.leave_shop(meant=True)


def titled(text, name):
    """How many of `name` the shop's title is about: "Treat" is 1, "100,000 Treats" 100000; None when it's something else."""
    m = re.match(r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s+(.+)", text.strip())
    n, rest = (int(re.sub(r"\D", "", m[1])), m[2]) if m else (1, text)
    many = {name, name + "s", re.sub(r"y$", "ies", name)}
    return n if any(says(rest, x) for x in many) else None


def set_amount(g, ctl, name, n):
    """Type how many into the shop's Amount box (the Treat Shop's and the Royal Jelly Shop's). True when the title says
    exactly that many of `name`."""
    x, y, _ = spots(g)
    r, gr, b = np.median(g.shot(x + 92, y - 72, 15, 16).reshape(-1, 3), axis=0)
    if not (abs(r - 34) < 12 and abs(gr - 87) < 14 and abs(b - 168) < 20):  # no Amount box there: nothing is typed into the game
        return False
    g.click_at(x + 47, y - 64, stay=True)
    ctl.sleep(0.3)
    g.tap("end")
    g.tap("backspace", 9)
    win.type_text(str(n))
    g.tap("enter")
    for _ in range(6):
        ctl.sleep(0.4)
        if titled(item(g)[0], name) == n:
            return True
    return False


def buy(g, ctl, place, name, cost, spare=None, dry=True, clicking=lambda: None, n=1):
    """Go to `place` and buy n `name`, planned to cost {what: how many}. spare(what) = how many may be spent, asked with
    the price on the button. Clicks once, and only a lit Buy/Craft button of that very item; clicking() comes right
    before that. Returns {"ok", "why", "seen": {item: button}, "price", "dry"}."""
    out = {"ok": False, "why": "", "seen": {}, "price": None, "dry": dry}
    ctl.status(f"Walking to {place}: {name}")
    why = enter(g, ctl, place)
    if why:
        return {**out, "why": why}
    try:
        return _buy(g, ctl, place, name, cost, spare, dry, out, clicking, n)
    finally:
        g.leave_shop(meant=True)


def _buy(g, ctl, place, name, cost, spare, dry, out, clicking, many=1):
    sells = {i["name"]: i for i in SHOPS["shops"].get(place, {}).get("items", [])}
    known = set(sells)
    blank = 0
    for _ in range(30):
        n, text, at = item(g)
        if not n.strip() and blank < 3:  # a bee or a bubble in front
            blank += 1
            ctl.sleep(0.6)
            continue
        blank = 0
        real = next((k for k in known if says(n, k)), n)
        if real in out["seen"] and len(out["seen"]) > 1 and real == next(iter(out["seen"])):
            break  # round and back at the first
        out["seen"][real] = button_kind(text)[0] or text
        if titled(n, name):  # (in a shop with an Amount box the arrows change the amount: "10 Treats" is the same thing)
            break
        next_item(g, ctl)
    else:
        n = ""
    if not titled(n, name):
        return {**out, "why": f"{name} isn't in {place} (it has {', '.join(out['seen'])[:150]})"}
    if titled(n, name) != many:
        if not set_amount(g, ctl, name, many):
            return {**out, "why": f"couldn't set the amount to {many:,} (it says {item(g)[0]!r})"}
        n, text, at = item(g)
    kind, price, money = button_kind(text)
    for _ in range(4):  # a bee flying past hides a digit: "Buy for 1,0000Honey"
        if kind not in (None, "buy") or kind and price is not None:
            break
        ctl.sleep(0.5)
        n2, text, at = item(g)
        kind, price, money = button_kind(text) if titled(n2, name) == many else (None, None, None)
    if kind == "buy" and price is None:  # "Buy for 10,0 Honey" (2026-12-24): the panel on the right says it too
        panel = " ".join(t for t, _ in ocr.read(g.shot(g.w - 222, spots(g)[2] + 50, 208, 34)))
        price, money = button_kind(f"uy for {panel}")[1:]
        ctl.log(f"The button's price reads {text!r}, the panel's {panel!r}", "info")
    out["price"] = price
    if kind in ("equip", "equipped", "owned"):
        return {**out, "ok": True, "why": "you have it already"}
    if kind not in ("buy", "craft"):
        return {**out, "why": {"afford": "the shop says you can't afford it", "locked": "the shop says it's locked for you",
                               "full": "you can't hold more of them"}.get(kind, f"its button says {text!r}")}
    if kind == "buy":
        planned = cost.get(money)
        if price is None or planned is None:
            return {**out, "why": f"its price isn't what I planned for ({text!r})"}
        each = sells.get(name) or {}  # (Royal Jelly gets dearer with every one you buy: between its first and its last price)
        low, high = (each["cost"][money] * many, each["most"] * many) if each.get("most") else (planned * 0.9, planned * 1.1)
        if not low <= price <= high:
            return {**out, "why": f"it costs {price:,} {money}, I expected {planned:,}"}
        if spare and price > spare(money):
            return {**out, "why": f"it costs {price:,} {money}, more than you allow"}
    else:
        want, read = sorted(v for k, v in cost.items() if k != "Honey"), sorted(_costs(g))
        if want != read:
            return {**out, "why": f"it takes {read or 'something I cannot read'} of its ingredients, I expected {want}"}
    if not lit(g.shot(at[0] - 60, at[1] - 16, 120, 32)):
        return {**out, "why": "its button is greyed out"}
    if dry:
        return {**out, "ok": True, "why": f"would have bought it ({text})"}
    before = g.honey()
    clicking()
    g.click_at(*at)
    ctl.sleep(1)
    if answer(g, ctl, name.split(), ("robux",)) is False:
        return {**out, "why": "the game asked something I didn't expect, so I said No"}
    ctl.sleep(0.5)
    n2, text2, _ = item(g)
    after = g.honey()
    fell = price and money == "Honey" and before and after and before - after >= price * 0.98
    # ("can't afford" or "full" right after a lit Buy: that purchase did it)
    changed = says(n2, name) and button_kind(text2)[0] in ("equip", "equipped", "owned", "afford", "full") or button_kind(text2)[1] not in (None, price)
    if not (fell or changed and many == 1):  # (the amount going back to 1 changes the price too)
        return {**out, "why": "pressed Buy, and the shop doesn't show if it worked: your Inventory will", "pressed": True}
    out["seen"][name] = button_kind(text2)[0] or text2
    ctl.log(f"Bought {f'{many:,} ' if many > 1 else ''}{name} at {place}" + (f" for {price:,} {money}" if price else ""), "ok")
    return {**out, "ok": True}


def _amount(img):
    """The number under "Select Quantity:". Windows doesn't see a digit on its own; Paddle does."""
    from . import paddle
    lines = paddle.read(img, 2) if paddle.load() else ocr.read(img, scale=3)
    return next((int(t.replace(",", "")) for t, _ in lines if t.strip().replace(",", "").isdigit()), None)


def _blender_box(g):
    return g.w // 2 - 290, int(0.48 * g.h) - 230, 580, 440


def _secs(text):
    """"1:02:21" -> 3741, None if it isn't a time."""
    m = re.fullmatch(r"(?:(\d+):)?(\d?\d):(\d\d)", text.strip())
    return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def blender_screen(lines):
    """What the Blender shows, from its texts: {"kind": "ask" (a Yes/No box), "busy", "done", "amount", "recipe" or None,
    "item", "left" (seconds)}."""
    t = [x[0] for x in lines]
    joined = " ".join(t)
    left = next((s for s in map(_secs, t) if s is not None), None)
    m = re.search(r"Crafting ([A-Z][A-Za-z ]+)", joined.replace("End Crafting", ""))
    item = lambda s: next((r for r in ORDER if says(s, r)), None)
    if any(says(x, "Yes") for x in t) and any(says(x, "No") for x in t):
        return {"kind": "ask", "item": None, "left": None}
    if any("End Craft" in x for x in t):
        return {"kind": "busy" if left or "Speed Up" in joined else "done", "item": item(m[1]) if m else None, "left": left}
    if any(says(x, "Confirm") for x in t):
        return {"kind": "amount", "item": next((item(x) for x in t if item(x)), None), "left": None}
    made = next((item(x[5:]) for x in t if x.startswith("Make ") and item(x[5:])), None)
    return {"kind": "recipe" if made else None, "item": made, "left": None}


def close_blender(g, ctl):
    """No to any question, then the X. Never leaves a Yes/No box open."""
    box = _blender_box(g)
    for _ in range(3):
        lines = texts(g, box)
        kind = blender_screen(lines)["kind"]
        if kind == "ask":
            press(g, ctl, "No", box)
        elif kind == "amount":
            press(g, ctl, "Cancel", box)
        elif any("Blender" in t[0] for t in lines):
            g.click_at(g.w // 2 - 250, int(0.48 * g.h) - 200)
        else:
            return True
        ctl.sleep(0.6)
    return False


def craft(g, ctl, item, amount, collect_only=False, dry=False):
    """Walk to the Blender, take out what's finished, and start `amount` of `item`. Returns {"ok", "busy" (seconds until
    it's free), "item" (what's cooking), "took" (what was finished), "why"}."""
    out = {"ok": False, "busy": 0, "item": None, "took": None, "why": ""}
    if item not in ORDER or not 0 < amount <= 100:
        return {**out, "why": f"{amount} {item} isn't something the Blender makes"}
    ctl.status(f"Walking to the Blender: {amount} {item}")
    g.reset()
    g.run_path(BLENDER if cannon(ctl) else BLENDER_WALK, glide=True)
    if not (g.e_key() and "blender" in g.prompt_text().lower()):
        return {**out, "why": "didn't arrive at the Blender"}
    g.tap("e")
    ctl.sleep(1)
    try:
        return _craft(g, ctl, item, amount, collect_only, out, dry)
    finally:
        close_blender(g, ctl)


def _craft(g, ctl, item, amount, collect_only, out, dry=False):
    box, cx, cy = _blender_box(g), g.w // 2, int(0.48 * g.h)
    now = lambda: blender_screen(texts(g, box))
    s = now()
    if s["kind"] == "busy":
        return {**out, "busy": s["left"] or CRAFT_SECS, "item": s["item"], "why": f"it's already making {s['item']}"}
    if s["kind"] == "done":
        if press(g, ctl, "End Crafting", box, green=True):  # red would stop a craft that's still cooking
            out["took"] = s["item"]
        ctl.sleep(1)
        s = now()
        if s["kind"] == "done":
            return {**out, "why": "couldn't take out what's finished"}
    if collect_only:
        return {**out, "ok": True}
    for _ in range(len(ORDER)):  # the shorter way round
        if s["kind"] != "recipe" or s["item"] == item:
            break
        ahead = (ORDER.index(item) - ORDER.index(s["item"])) % len(ORDER)
        g.click_at(cx + (230 if ahead <= len(ORDER) // 2 else -230), cy + 135, stay=True)
        ctl.sleep(0.4)
        s = now()
    if s["kind"] != "recipe" or s["item"] != item:
        return {**out, "why": f"couldn't find {item} in the Blender (it shows {s['item'] or 'something else'})"}
    if dry:
        b = next((t for t in texts(g, box) if says(t[0], f"Make {item}")), None)
        can = b and lit(g.shot(b[1] - 60, b[2] - 16, 120, 32))
        return {**out, "ok": bool(can), "why": f"would have made {amount} {item}" if can else f"not enough ingredients for {item}"}
    if not press(g, ctl, f"Make {item}", box):
        return {**out, "why": f"not enough ingredients for {item}"}
    ctl.sleep(0.6)
    if now()["kind"] != "amount":
        return {**out, "why": "the Blender didn't open its amount box"}
    for _ in range(amount - 1):
        g.click_at(cx - 59, cy + 155, stay=True)
        ctl.sleep(0.05)
    ctl.sleep(0.3)
    n = _amount(g.shot(cx - 280, cy + 80, 276, 110))
    if n != amount and not (n is None and amount == 1):  # nothing pressed: it opens on 1
        return {**out, "why": f"the amount reads {n}, not {amount}"}
    if not press(g, ctl, "Confirm", box):
        return {**out, "why": "no Confirm button"}
    ctl.sleep(1)
    s = now()
    ok = s["kind"] in ("busy", "done")
    if ok:
        mark("blender_done", time.time() + amount * CRAFT_SECS)
        ctl.log(f"The Blender is making {amount} {item}", "ok")
    return {**out, "ok": ok, "busy": s["left"] or 0, "item": s["item"], "why": "" if ok else "the craft didn't start"}


if __name__ == "__main__":  # self-check: python -m hivemind.shop
    L = lambda *t: [(x, 0, 0) for x in t]
    assert set(ORDER) == set(crafting.RECIPES)
    busy = L("x", "Blender", "1/ 20", "Crafting Red Extract..", "1:01:50", "57/70", "Speed Up for 13", "End Crafting", "Tickets")
    assert blender_screen(busy) == {"kind": "busy", "item": "Red Extract", "left": 3710}
    assert blender_screen(L("Complete blending for 13", "Tickets?", "Yes", "No"))["kind"] == "ask"
    assert blender_screen(L("Blender", "Gumdrops", "Select Ouantity:", "Confirm", "Cancel"))["kind"] == "amount"
    for r in ORDER:
        assert blender_screen(L("Blender", r + "-", "Make " + r)) == {"kind": "recipe", "item": r, "left": None}, r
    assert blender_screen(L("You already have a Quest"))["kind"] is None
    assert not says("Note: You may close", "No") and not says("Make Oil", "Make Glue") and says("Make Red Extrac", "Make Red Extract")
    assert button_kind("Buy for 333,333,333 Honey") == ("buy", 333333333, "Honey") == button_kind("uy for 333,333,333 Honey")
    assert button_kind("Buy for 1B Honey")[1] == 10 ** 9 and button_kind("Buy for 1,000 Tickets")[1:] == (1000, "Ticket")
    assert button_kind("Buy for 1,000,000Honey")[1:] == (1000000, "Honey") and button_kind("Buy for 5 Bitterberry")[1:] == (5, "Bitterberry")
    assert button_kind("Buy for 1,0000Honey 11") == ("buy", None, "Honey")  # read in the Royal Jelly Shop, 2026-12-24
    assert button_kind("Buy for 1,00 Honey") == ("buy", None, "Honey")  # a digit lost: no price rather than a wrong one
    assert [button_kind(t)[0] for t in ("Equip", "Equipped", "Craft Item", "Can't afford", "Locked", "Capacity Exceeded", "Purchased", "", "xyz")] \
        == ["equip", "equipped", "craft", "afford", "locked", "full", "owned", None, None]
    assert [titled(t, "Royal Jelly") for t in ("Royal Jelly", "50 Royal Jellies", "1,000 Royal Jelly", "10 Treats", "")] == [1, 50, 1000, None, None]
    assert titled("100,000 Treats", "Treat") == 100000 and titled("Star Treat", "Treat") is None
    print("shop ok")
