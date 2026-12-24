"""Vision / AI > Text training: Hive Mind drives the game through screens with text on them, over and over, while
a recorder saves every screenshot that changed, for training its own text reader (owner, 2026-12-18: "buffs and
nectars and all the menus, and chat, and hives and player names and the claim prompts and prompts that say trading
disabled, shops, doing this stuff while walking too so new backgrounds").

Only looks: it opens menus, the People list, bee cards, the Beequip Case and Sticker Book, tooltips (hover), a shop
(arrow buttons only), walks and gathers. It never clicks buy, use, feed, equip, a sticker or anything else that
changes the game. F5 / Stop / ?stop end it."""
import random
import threading
import time

import numpy as np
from PIL import Image

from . import vision as V
from . import win
from .game import SLOT_GAP, TO_FIELD, Stop


def record(g, stop, out, every=lambda: 1.0, log=None):
    """Save a full Roblox screenshot every `every()` seconds into `out` while `stop` is clear, skipping pictures
    that didn't change and moments another window is in front. Returns how many were saved."""
    out.mkdir(parents=True, exist_ok=True)
    n, last = 0, None
    while not stop.wait(every()):
        try:
            g = g.refresh(restore=False)  # a minimized Roblox is skipped, not popped up
            if win.user32.GetForegroundWindow() != g.hwnd:
                continue  # another window in front (Hive Mind itself got recorded, 2026-12-13)
            img = g.shot(0, 0, g.w, g.h)
        except Exception:
            continue
        small = img[::8, ::8].astype(np.int16)
        if last is not None and last.shape == small.shape and np.abs(small - last).mean() < 2:
            continue  # nothing changed (a menu left open): don't save the same picture again
        last = small
        n += 1
        # shot() gives int16 (for colour maths): a picture file needs 0-255 bytes (saving int16 crashed the first
        # real recording, 2026-12-13)
        Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(
            out / f"m{time.strftime('%H%M%S')}_{n:04d}.jpg", quality=92)
    return n


# ---- the steps: each one shows the recorder something with text ----

def people(g, ctl):
    """Esc > People: names and display names (tiles look, then rows look, scrolled)."""
    from . import players
    players.player_list(g, ctl)


def hives(g, ctl):
    """Walk the row of hive pads both ways, stopping a moment at every prompt: Claim Hive, Send Trade Request to
    <name>, the red "<name> has Disabled Trade Requests", Make Honey, and the names above the hives."""
    from . import players
    was = [None]

    def pause(here):
        p = players.at_pad(g)
        new, was[0] = p is not None and p != was[0], p
        if not new:
            ctl.sleep(0.03)
            return False
        win.key_up("a"), win.key_up("d")
        ctl.sleep(1.2)  # standing still long enough for the recorder to catch it
        return True

    g.reset()
    right = players._sweep(g, "d", 6 * SLOT_GAP + 10, 0.0, pause)
    players._sweep(g, "a", 12 * SLOT_GAP, right, pause)


def menus(g, ctl, walk=False):
    """Every menu tab, scrolled a few pages down. walk: hold a direction while it's open (gathering in a field),
    so the same text sits on new backgrounds."""
    from .scan import scroll
    oy = g.offset()
    top, bottom = oy + 140, g.h - 120
    keys = ["w", "a", "s", "d"]
    for tab in V.MENU_TABS:
        g.open_menu(tab)
        if g.open_tab() != V.MENU_TABS.index(tab):
            continue
        pages = 1 if tab == "Shop" else 6  # the Robux shop: only looked at
        for _ in range(pages):
            key = random.choice(keys) if walk else None
            if key:
                win.key_down(key)
            try:
                ctl.sleep(1.0)
            finally:
                if key:
                    win.key_up(key)
            if tab != "Shop":
                scroll(g, -5, top, bottom)
        g.close_menus()


def _hover(g, ctl, x, y, secs=1.2):
    """Rest the cursor on (x, y) with a small wiggle: Roblox shows a tooltip on real movement, not a jump."""
    win.mouse_move(g.x + x - 9, g.y + y - 6)
    ctl.sleep(0.05)
    win.mouse_glide(g.x + x, g.y + y)
    for i in range(3):
        win.mouse_glide(g.x + x + (2 if i % 2 else -2), g.y + y, steps=3, secs=0.04)
        ctl.sleep(secs / 3)


def tooltips(g, ctl):
    """Hover every circle right of the hotbar (amulets, gear and their passives, vouchers) and the buff icons
    along the top (names, stacks, nectar): their tooltips."""
    from .scan import _equip_slots
    g.close_menus()
    for x, y, _ in _equip_slots(g.shot(0, 0, g.w, g.h)):
        _hover(g, ctl, x, y)
    y = g.offset() + V.ICON_ROW + V.ICON * 3 // 4  # the middle was slightly too high (owner, 2026-12-18)
    for i in range(14):
        _hover(g, ctl, i * V.ICON + V.ICON // 2, y, 0.8)
    win.mouse_move(g.x + g.w // 2, g.y + g.h // 3)


def beequips(g, ctl):
    """Inventory > Beequip Case: open the details of the first four (stats, waxes), then scroll the list. Only read: before each icon click the list must be showing, not a beequip's details (whose
    Unequip / Discard buttons are where the icons are); back with the case's X."""
    from . import ocr
    from .scan import CASE_X, _case_title, _close_case, _details_open, open_inventory_window, scroll
    _close_case(g, ctl)
    open_inventory_window(g, ctl, "Beequip Case")
    try:
        for page in range(5):
            # details only on the first page: there the case's title shows (it scrolls away with the list), so
            # it's certain the case is what's open
            rows = [] if page else [b[1] + 250 for t, b in ocr.read(g.shot(90, 250, 220, g.h - 380), scale=1.5)
                                    if b[3] >= 14 and len(t) <= 22 and not t[:1].islower()]  # titles only
            for y in rows[:4]:
                if _details_open(g) or "beequip case" not in _case_title(g).lower():
                    # only ever click an icon in the case's list: not on Unequip/Discard, not on an Inventory item
                    raise RuntimeError("the Beequip Case list wasn't showing")
                _hover(g, ctl, 40, y + 27, 0.6)  # the icon left of the title
                win.click()
                ctl.sleep(1.5)
                if _details_open(g):
                    g.click_at(*CASE_X)  # back to the list (only then: in the list this X closes the case)
                    ctl.sleep(0.8)
            scroll(g, -3, 250, g.h - 130)
            ctl.sleep(1.0)
    finally:
        _close_case(g, ctl)
        g.close_menus()


def sticker_book(g, ctl):
    """Inventory > Sticker Book: scroll through it, resting the cursor on a few stickers a page (never a click:
    a clicked sticker can be discarded)."""
    from . import stickers
    from .scan import open_inventory_window
    stickers.clear_popups(g, ctl)
    if not stickers.is_open(g):
        open_inventory_window(g, ctl, "Sticker Book")
    try:
        if not stickers.is_open(g):
            return
        top, bottom = g.offset() + 215, g.h - 120
        for _ in range(8):
            cells = stickers.cells(g.shot(0, top, 300, bottom - top))
            for y0, y1, x0, x1 in random.sample(cells, min(3, len(cells))):
                _hover(g, ctl, (x0 + x1) // 2, top + (y0 + y1) // 2, 0.9)
            win.wheel_at(g.x + stickers.SCROLL_X, g.y + (top + bottom) // 2, -3)
            ctl.sleep(0.8)
    finally:
        stickers.close_book(g, ctl)


def bee_cards(g, ctl, n=6):
    """Click a few bees in your hive (the bottom half: always bought) and let each card show."""
    from . import misc
    g.reset()
    if not g.at_hive():
        return
    g.shift_lock(False)
    side = misc.hive_side(g)
    misc.side_view(g, side)
    shift = misc.hive_shift(g, side)
    if shift is None:
        ctl.log("Text training: couldn't line up with the hive for bee cards", "warn")
        return
    cells = [c for c in misc.hive_cells_side(g, shift, side) if (c[0] - 1) % 10 < 5]
    for _, x, y in random.sample(cells, min(n, len(cells))):
        g.quick_click(x, y)
        ctl.sleep(1.2)
    at = misc._card_x(g)
    if at:
        g.quick_click(at[0] + 22, at[1] + 20)
    g.close_bee_card()


def field(g, ctl):
    """A random field: gather a minute in short walks (pollen numbers, buffs, nectar, the feed), with the menus
    opened while walking."""
    name = random.choice(list(TO_FIELD))
    ctl.log(f"Text training: gathering a bit in {name}")
    g.goto_field(name)
    win.mouse_button(True)
    try:
        for key in ["w", "s", "a", "d"] * 4:
            win.key_down(key)
            try:
                ctl.sleep(1.5)
            finally:
                win.key_up(key)
    finally:
        # let go BEFORE any menu: a held button dragged over the Inventory would drag an item out and use it
        win.mouse_button(False)
    tooltips(g, ctl)  # buffs from gathering: Haste, nectar, field boosts...
    menus(g, ctl, walk=True)


def honey(g, ctl):
    """Back at the hive after the field: make honey for a while (the pollen and honey numbers changing, the honey
    feed lines)."""
    g.reset()
    if g.make_honey():
        g.tap("e")
        ctl.sleep(15)



def shop(g, ctl):
    """The sprinkler shop by the Blender: open it, click through the items with the arrow buttons only, leave."""
    from .scan import TO_SPRINKLER_SHOP
    g.reset()
    g.run_path(TO_SPRINKLER_SHOP)
    g.moved = True
    win.key_down("w")
    try:
        t0 = time.time()
        while time.time() - t0 < 5 and not (g.e_key() and "open shop" in g.prompt_text().lower()):
            ctl.sleep(0.05)
    finally:
        win.key_up("w")
    if not g.e_key():
        return
    g.tap("e")
    ctl.sleep(2)
    try:
        if not g.in_shop():
            return
        k = g.h / 1009
        for _ in range(8):
            g.click_at(g.w // 2 + int(112 * k), g.h - int(183 * k), stay=True)  # the right arrow, never Buy/Equip
            ctl.sleep(1.2)
    finally:
        g.leave_shop()


def chat_on(g, ctl):
    """The chat open, so other players' messages get recorded too."""
    if not g.chat_open():
        g.click_at(138, 33)
        ctl.sleep(0.3)


STEPS = [("chat", chat_on), ("people", people), ("hives", hives), ("tooltips", tooltips), ("menus", menus),
         ("beequips", beequips), ("sticker book", sticker_book), ("bee cards", bee_cards), ("field", field),
         ("honey", honey), ("shop", shop)]
REJOIN = {"Off": None, "Same server": False, "New public server": True}  # every 3 loops


def run(g, ctl):
    """Loop the steps until stopped. A step that fails is logged and skipped; the loop goes on."""
    rejoin = REJOIN.get(ctl.cfg("vision.trainRejoin", "Off"))
    # every reset closes the chat (it covers shop and menu text for the macro): here open it again right after
    # (owner's test run, 2026-12-18: the chat showed for a few seconds a loop)
    reset = g.reset
    g.reset = lambda: (reset(), chat_on(g, ctl))[0]
    try:
        _loops(g, ctl, rejoin)
    finally:
        del g.reset  # the macro's own reset again


def _loops(g, ctl, rejoin):
    from . import reconnect
    loop = 0
    while True:
        loop += 1
        for name, step in STEPS:
            ctl.status(f"Text training · loop {loop} · {name}")
            try:
                back_online(g, ctl, "Text training")
                step(g, ctl)
            except Stop:
                raise
            except Exception as e:
                win.release_all()
                ctl.log(f"Text training: {name} didn't work ({type(e).__name__}: {e}); going on", "warn")
                try:
                    g.close_menus()
                except Exception:
                    pass
        if rejoin is not None and loop % 3 == 0:
            if reconnect.rejoin(g, ctl, public=rejoin):
                reconnect.claim_hive(g.refresh(), ctl)


def back_online(g, ctl, what):
    """Before each step: if Roblox is gone or shows a disconnect, join again and claim a hive (own private server
    if set, else a public one), so an overnight run doesn't loop through failing steps (2026-12-18 20:39: Text
    training ran empty loops while Roblox was gone). A failed rejoin waits a minute before the next try."""
    from . import reconnect
    if not reconnect.disconnected(g):
        return
    ctl.log(f"{what}: Roblox is gone or disconnected; joining again", "warn")
    if reconnect.rejoin(g, ctl):
        reconnect.claim_hive(g.refresh(), ctl)
    else:
        ctl.sleep(60)


# ---- Bloom training (owner, 2026-12-19): every field over and over, gathering, for a bloom + petal model ----

def bloom_sweep(field, margin=2.0, step=2.0):
    """One loop over (nearly) the whole field from its middle: to the far-left corner `margin` tiles in from the
    edges, lanes along the field `step` tiles apart, back to the middle (so loops don't drift). The biggest path
    that still fits (owner, 2026-12-19). Field half-sizes are Natro's (w/s along its length, a/d across, arrival
    camera); patterns like CornerXSnake lean on the walls instead, so they can't be sized like this."""
    from .game import field_data
    sz = field_data()["sizes"][field]
    hl, hw = (max(1.0, 18 * sz[k] / 4000 - margin) for k in ("len_ms", "wid_ms"))
    lanes = max(1, int(2 * hw // step))
    ops, down = [("walk", hw, ["a"]), ("walk", hl, ["w"])], True
    for i in range(lanes + 1):
        ops.append(("walk", 2 * hl, ["s" if down else "w"]))
        down = not down
        if i < lanes:
            ops.append(("walk", 2 * hw / lanes, ["d"]))
    return ops + [("walk", hw, ["a"]), ("walk", hl, ["w" if not down else "s"])]


# Field sizes in tiles, from the BSS wiki (2026-12-20). Natro's walk distances are sprinkler spots, about 60% of the
# real half-size: a box from them left the blooms and petals in the outer part of a field alone (Strawberry: a box
# of 16x12 in a 22x26 field, 2026-12-20).
FIELD_TILES = {"Sunflower": (20, 33), "Dandelion": (18, 36), "Mushroom": (32, 23), "Blue Flower": (17, 43),
               "Clover": (26, 29), "Strawberry": (22, 26), "Spider": (26, 28), "Bamboo": (18, 39),
               "Pineapple": (33, 23), "Cactus": (33, 18), "Pumpkin": (17, 33), "Pine Tree": (23, 31), "Rose": (20, 31),
               "Mountain Top": (24, 28), "Coconut": (30, 21), "Pepper": (21, 27)}


# Fields whose route doesn't end in the middle: the legs from there to it, walked before the sprinkler goes down.
# Pumpkin's cannon flight always ends at its back wall (2026-12-20 and 12-22): the wall cut every walk up short, so
# each loop slid further down, over the edge and into Cactus. The wall first, so it always starts from the same line.
TO_MIDDLE = {"Pumpkin": [(["w"], 4), (["s"], 7.5)]}


def bloom_slot(field):
    """A gather slot that walks bloom_sweep from the field's middle, looking down with turns 0 (the bloom chaser's
    camera), and bloomBox: the field around that start, 2 tiles in from its real edges (FIELD_TILES), which the chase
    keeps to. Its long side goes where Natro's numbers have theirs: a square of the long side let it cross
    Dandelion's fence into the next field (2026-12-19), the field is a narrow strip there."""
    from .game import field_data
    sz = field_data()["sizes"][field]
    hl, hw = (round(max(1.0, 18 * sz[k] / 4000 - 1), 1) for k in ("len_ms", "wid_ms"))
    if field in FIELD_TILES:  # (no size for Stump: Natro's numbers)
        short, long_ = sorted(FIELD_TILES[field])
        hl, hw = (long_ / 2 - 2, short / 2 - 2) if hl >= hw else (short / 2 - 2, long_ / 2 - 2)
    return {"pattern": "Bloom sweep", "ops": bloom_sweep(field), "size": "M", "width": 1, "cameraTurns": 0,
            "sprinkler": "Center", "sprinklerDist": 0, "invertFB": False, "invertLR": False, "topDown": True,
            "toMiddle": TO_MIDDLE.get(field, []), "bloomBox": (-hw, hw, -hl, hl)}


def bloom_field(g, ctl, name, minutes=1.0):
    """Gather in `name` for about a minute with Hive Mind's own gathering (blooms grow and pop where pollen is
    collected), along bloom_sweep's path (random walks fell out of the fields, owner 2026-12-19), looking down
    (PgUp x2, the chaser's camera, for the model). Pine Tree keeps Zephyr (its own edge anchor). Empty the bag at
    the hive first when it's over 80%: a full bag collects nothing, so no bloom would pop."""
    from . import optimize
    from .game import EDGE_ANCHOR
    from .rbc import _Ctl
    g.reset()
    if (g.backpack() or 0) > 80:
        g.convert()
    g.goto_field(name)
    if name in EDGE_ANCHOR:
        slot = optimize.optimize_gather(name, ctl.cfg("settings.harvester", ""), optimize.hive_type(ctl)["type"])
    else:
        slot = bloom_slot(name)
    slot.update(field=name, untilBag=95, maxMinutes=minutes, topDown=True)
    g.ctl = _Ctl(ctl, slot, lambda: None, name="bloom")
    try:
        g.gather("bloom")
    finally:
        g.ctl = ctl


def bloom_run(g, ctl):
    """Every field in a new random order each round, until stopped. A field that fails is logged and skipped."""
    rnd = 0
    while True:
        rnd += 1
        for name in random.sample(list(TO_FIELD), len(TO_FIELD)):
            ctl.status(f"Bloom training · round {rnd} · {name}")
            try:
                back_online(g, ctl, "Bloom training")
                bloom_field(g, ctl, name)
            except Stop:
                raise
            except Exception as e:
                win.release_all()
                ctl.log(f"Bloom training: {name} didn't work ({type(e).__name__}: {e}); going on", "warn")


def start(g, ctl, out, loop=None):
    """Runs `loop` (Text training's run() unless given) with the recorder alongside. Returns how many screenshots
    were saved."""
    stop = threading.Event()
    saved = [0]
    every = lambda: float(str(ctl.cfg("vision.recordEvery", "1s")).rstrip("s") or 1)
    t = threading.Thread(target=lambda: saved.__setitem__(0, record(g, stop, out, every)), daemon=True)
    t.start()
    try:
        (loop or run)(g, ctl)
    except Stop:
        pass
    finally:
        win.release_all()
        stop.set()
        t.join(5)
    return saved[0]
