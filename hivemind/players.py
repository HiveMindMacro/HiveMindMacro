"""Who's in the server: the Roblox menu's People list (read with OCR, sent as pictures), each hive's slot and
owner with a picture of the hive, and private-server /kick and /ban typed into the game chat (Discord ?players / ?kick / ?ban)."""
import re
import time

import numpy as np

from . import ocr, vision as V, win
from .game import SLOT_GAP

NAME = re.compile(r"@([A-Za-z0-9_]{3,20})")


def _menu_crop(g):
    """The People panel of the Roblox menu (it sits in the middle of the screen at any size)."""
    return g.shot(int(g.w * 0.28), int(g.h * 0.13), int(g.w * 0.44), int(g.h * 0.75))


def _read_names(img, scale=2):
    """Text lines of the People list with the Paddle reader, whatever Text reading says: Hive Mind's own reader never
    saw these small grey "@username" lines and read the "@" as "Q", "e" or "0" (or "@J_" as "l,"), so those rows
    didn't count and the names after them were paired with the wrong people (owner, 2026-12-18). Paddle read them
    all right."""
    from . import paddle
    if paddle.load():
        return paddle.read(np.ascontiguousarray(np.asarray(img)[..., :3]).astype(np.uint8), scale)
    return ocr.read(img, scale=scale, paddle=True)


def _keep_names(img, lines):
    """Save each "@username" line and Paddle's reading of it, to teach Hive Mind's own reader these small grey lines
    later (owner, 2026-12-18). settings/captures/<date>/names: local only, never shared."""
    from pathlib import Path
    from PIL import Image
    try:
        d = Path(__file__).resolve().parent.parent / "settings" / "captures" / time.strftime("%Y-%m-%d") / "names"
        d.mkdir(parents=True, exist_ok=True)
        for t, (x, y, w, h) in lines:
            if NAME.fullmatch(t.replace(" ", "")):
                crop = np.asarray(img)[max(0, y - 3):y + h + 3, max(0, x - 6):x + w + 6, :3]
                stem = f"{time.strftime('%H%M%S')}_{t.lstrip('@')}"
                Image.fromarray(crop.astype(np.uint8)).save(d / f"{stem}.png")
                (d / f"{stem}.txt").write_text(t, encoding="utf-8")
    except Exception:
        pass  # training material only: never in the way of ?players


def _fill_missed_usernames(img, lines):
    """For each player row read as a display name with no "@username" line right under it, read the strip
    under it once more (text kept by brightness, black on white, 3x). Returns the lines with any found added."""
    import numpy as np
    out = list(lines)
    name_x = [b[0] for t, b in lines if t.startswith("@")]
    if not name_x:
        return out
    x0 = min(name_x)
    rows = sorted((l for l in lines if abs(l[1][0] - x0) <= 8), key=lambda l: l[1][1])  # the names column only
    for i, (t, (x, y, w, h)) in enumerate(rows):
        if t.startswith("@") or "server" in t.lower():
            continue  # display-name lines only
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        if nxt and nxt[0].startswith("@") and 0 < nxt[1][1] - y < 2.5 * h:
            continue  # its username was read
        y1, y2 = y + h + 2, min(img.shape[0], y + h + int(2.2 * h))
        strip = img[y1:y2, max(0, x - 6):min(img.shape[1], x + 260)].astype(int).max(-1)
        if strip.size == 0:
            continue
        bw = np.where(strip >= 120, 0, 255).astype(np.uint8)
        rgb = np.pad(np.dstack([bw] * 3), ((8, 8), (8, 8), (0, 0)), constant_values=255)
        got = " ".join(tt for tt, _ in _read_names(rgb, 3)).replace(" ", "")
        if got and not got.startswith("@"):
            got = "@" + got.lstrip("©®")
        if NAME.fullmatch(got.replace("-", "_")):
            out.insert(out.index((t, (x, y, w, h))) + 1, (got, (x, y1, w, y2 - y1)))
    return out


def player_list(g, ctl):
    """Open the Roblox menu (Esc), read every row's "@username" (and the display name above it), scrolling
    the list if it's long. Returns ([png...], [(username, display name)]). Closes the menu again."""
    g.refresh()
    g.focus()
    ctl.sleep(0.4)  # Roblox misses a key pressed right as it gets focus
    for _ in range(2):
        win.tap("esc")
        ctl.sleep(1.2)
        if any("server" in t.lower() or "people" in t.lower() for t, _ in ocr.read(_menu_crop(g), scale=1)):
            break
    else:
        raise RuntimeError("The Roblox menu didn't open")
    list_view(g, ctl)
    pngs, names = [], []
    unread = set()  # display names whose @username line didn't read (restart_server: someone may be missing)
    try:
        for _ in range(4):  # 16 players at most: a few scrolls cover the list
            img = _menu_crop(g)
            pngs.append(V.to_png(img))
            lines = _read_names(img)  # usernames: Paddle tells l from 1 better (and reads the "@")
            # only the rows under "In this server" (the tab bar above has a gear icon OCR reads as "@")
            top = next((b[1] for t, b in lines if "server" in t.lower()), -1)
            lines = [(t, b) for t, b in lines if b[1] > top]
            # A row whose small grey "@username" line didn't read (it missed "@Romo_01234" under "Marco_Italy",
            # 2026-12-08): read just that line again, zoomed and made black-on-white.
            lines = _fill_missed_usernames(img, lines)
            _keep_names(img, lines)
            unread |= _no_username(lines)
            new = 0
            for i, (text, (ux, uy, uw, uh)) in enumerate(lines):
                m = NAME.fullmatch(text.replace(" ", "").replace("-", "_"))  # the whole line is "@username" ("_" can read as "-"; icons read as @ too)
                if m and m.group(1) not in [n for n, _ in names]:
                    # the display name: the line right above it in the same column (in the rows look the row's buttons,
                    # "Add Friend", are on the same height further right, 2026-12-18)
                    above = [(t2, b2) for t2, b2 in lines if abs(b2[0] - ux) <= 20 and 0 < uy - b2[1] <= 2.5 * uh]
                    shown = re.sub(r"[\s@©®(]+$", "", max(above, key=lambda l: l[1][1])[0]) if above else ""  # drop the badge icon
                    names.append((m.group(1), "" if NAME.fullmatch(shown.replace(" ", "")) else shown))
                    new += 1
            if not new and len(pngs) > 1:
                pngs.pop()  # the scroll changed nothing: don't post the same list twice (2026-12-09)
            if not new or len(names) < 6:  # nothing new, or the whole list fit on one screen
                break
            win.wheel_at(g.x + g.w // 2, g.y + int(g.h * 0.55), -5)
            ctl.sleep(0.6)
    finally:
        win.tap("esc")
        ctl.sleep(0.5)
    # (read on another page after all: not missing)
    g.unread_players = len({re.sub(r"[\s@©®(]+$", "", t) for t in unread} - {d for _, d in names})
    return pngs, names


def _no_username(lines):
    """Display names in the People list without their "@username" line under them."""
    at = [b[0] for t, b in lines if t.startswith("@")]
    if not at:
        return set()
    rows = sorted((l for l in lines if abs(l[1][0] - min(at)) <= 8), key=lambda l: l[1][1])
    out = set()
    for i, (t, b) in enumerate(rows[:-1]):  # not the last line: its username can be below the edge
        nxt = rows[i + 1]
        if not t.startswith("@") and "server" not in t.lower() and not (
                nxt[0].startswith("@") and 0 < nxt[1][1] - b[1] < 2.5 * b[3]):
            out.add(t)
    return out


TRADE_TO = re.compile(r"Trade\s*Request\s*to\s*@?([A-Za-z0-9_ ]{3,24})", re.I)
TRADE_OFF = re.compile(r"([A-Za-z0-9_ ]{3,24}?)\s*has\s*Disabled", re.I)


def list_view(g, ctl):
    """The People list has two looks since a Roblox update: tiles, whose names are cut short ("@Bluemu..."), so none
    of them counted and the list came out empty, and rows with the whole names. Click the rows button, the right one
    of the two at the end of the "In this server" line, under the Help tab (owner, 2026-12-18). Clicking it when
    the rows already show does nothing."""
    x0, y0 = int(g.w * 0.03), int(g.h * 0.03)
    lines = ocr.read(g.shot(x0, y0, int(g.w * 0.94), int(g.h * 0.45)), scale=1)
    server = next((b for t, b in lines if "server" in t.lower()), None)
    help_ = next((b for t, b in lines if "help" in t.lower() and len(t) <= 8), None)  # ("O Help": its icon too)
    if not server or not help_:
        return False
    k = g.h / 1009
    g.click_at(x0 + help_[0] + help_[2] + int(11 * k), y0 + server[1] + server[3] // 2)
    ctl.sleep(0.6)
    return True


def pad_owner(text, usernames):
    """The username a pad's prompt names, or None: blue "Send Trade Request to <name>" (E prompt) or the red
    "<name> has Disabled Trade Requests" banner (no E key; trades turned off). Snapped to the People list."""
    m = TRADE_TO.search(text or "") or TRADE_OFF.search(text or "")
    if m:
        raw = m.group(1).strip()
    elif re.search(r"trade|reques", text or "", re.I):
        # the prompt read, but mangled before the name ("Send Trade Reques o Sleezy7771", "t034200 joinhs0515",
        # 2026-12-09: half the reads were thrown away and Sleezy's hive was missed): the name is at the end
        raw = " ".join(re.sub(r"[^A-Za-z0-9_ ]", "", text).split()[-2:])
    else:
        return None
    raw = re.sub(r"\s+", "_", raw).replace("-", "_")
    # The closest People-list name (OCR mangles some: "thepiggygamer100" read "thepi9ty_amer100_40"), if close
    # enough; otherwise keep it as read.
    from difflib import SequenceMatcher
    # compare with OCR look-alikes folded together (0/o, 1/l/i, 5/s, 9/g); the name returned keeps its real casing
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower()).translate(str.maketrans("o1li59", "011isg"))
    # A People-list name inside what was read wins outright: stray game text (a floating "17" token number)
    # can land next to the prompt and get read into it ("17_Romo_01234", 2026-12-08). Longest first.
    inside = [u for u in usernames if len(norm(u)) >= 3 and norm(u) in norm(raw)]
    if inside:
        return max(inside, key=len)
    best = max(usernames, key=lambda u: SequenceMatcher(None, norm(raw), norm(u)).ratio(), default=None)
    if best and SequenceMatcher(None, norm(raw), norm(best)).ratio() >= 0.6:
        return best
    return raw if m and NAME.fullmatch("@" + raw) else None  # a mangled read only counts if it matched the list


def _sweep(g, key, tiles, pos=0.0, on_step=None):
    """Hold `key` ("d" = toward slot 1, "a" = toward slot 6) along the row of hive pads for up to `tiles`,
    stopping early when pressed against the end of the row (the ground stops moving). Returns where it ended,
    in tiles, + = toward slot 1. on_step(position) is called on every check."""
    sign = 1 if key == "d" else -1
    g.moved = True  # see Game.from_hive
    clock = getattr(g, "clock", time.time)  # (paused time isn't walking)
    done, last, still, prev, stopped_at = 0.0, clock(), 0, None, 0.0
    win.key_down(key)
    try:
        while done < tiles * 4:
            now = clock()
            done += g.speed() * (now - last)
            last = now
            if on_step and on_step(pos + sign * done / 4):
                # it stopped to read a pad: that time wasn't walking, and the ground looked still meanwhile
                win.key_down(key)
                last, prev, still = clock(), None, 0
                continue
            if not on_step:
                g.ctl.sleep(0.05)
            ground = g._ground()
            # walking changes it by ~13-25, pressed against the end ~3-7 (bees flying past keep it above 2,
            # which used to let the walk run on to its limit, 2026-12-08)
            if prev is not None and ground.shape == prev.shape and float(abs(ground - prev).mean()) < 8.0:
                if still == 0:
                    stopped_at = done  # where it stopped moving: the 6 checks to be sure aren't walking
                still += 1
                if still >= 6 and done > 20:  # not while still getting going (a false stop at 4 tiles)
                    # counting the confirm time as distance made the walk depend on how fast the PC takes
                    # screenshots (alt's 83-tile walk vs 74, 2026-12-08)
                    done = stopped_at
                    break
            else:
                still = 0
            prev = ground
    finally:
        win.key_up(key)
    return pos + sign * done / 4


# Measured from slot 1 (2026-12-08, 3 runs, counting only up to where the walk stops moving): its pad is 4.1
# tiles from the slot-1 end of a 70.5-tile walk (3.4-4.7 / 69.0-71.5).
# As shares of the walk, so a wrong move speed (every walk long or short by the same factor) cancels out.
SLOT1_SHARE = 4.1 / 70.5
SLOT_SHARE = SLOT_GAP / 70.5


def _row_walk(g, key, tiles):
    """Hold `key` along the row of hives for `tiles`, on against its end wall. Returns (tiles until the wall or None, [where
    your own pad's prompt showed]). The wall is found afterwards, where the ground went from moving to still over the whole
    walk: looked for on the way, a few bees flying past hid it for seconds (owner, 2026-12-26: often a wrong slot)."""
    g.moved = True
    clock = getattr(g, "clock", time.time)
    done, last, prev, at, moves, mine = 0.0, clock(), None, [], [], []
    win.key_down(key)
    try:
        while done < tiles * 4:
            g.ctl.sleep(0.02)
            now = clock()
            done, last = done + g.speed() * (now - last), now
            if g.on_pad():
                mine.append(done / 4)
            ground = g._ground()
            if prev is not None and ground.shape == prev.shape:
                at.append(done / 4)
                moves.append(float(abs(ground - prev).mean()))
            prev = ground
            # long enough against it to be sure
            if done > 60 * 4 and np.median([m for t, m in zip(at, moves) if t > done / 4 - 15]) < 0.6 * np.median(moves[:len(moves) // 2]):
                break
    finally:
        win.key_up(key)
    m = np.array(moves)
    if len(m) < 12:
        return None, mine
    cuts = range(3, len(m) - 3)
    cut = min(cuts, key=lambda i: np.abs(m[:i] - np.median(m[:i])).sum() + np.abs(m[i:] - np.median(m[i:])).sum())
    return (at[cut] if np.median(m[cut:]) < 0.7 * np.median(m[:cut]) else None), mine


def detect_hive_slot(g, ctl):
    """Your hive slot (1-6), found by walking: right to the end of the row (slot 1's side), then left to the other end. Where
    your own pad's prompt shows between the two ends gives the slot; as a share of the whole walk, so a wrong move speed
    (walks run long or short) doesn't matter. Returns (slot, detail) or (None, why).
    The prompt missed (a slow screen): how far the walk right from your pad was, but only when two tries say the same."""
    why, said = None, []
    for attempt in range(3):
        g.reset(convert=False)
        right, _ = _row_walk(g, "d", 6 * SLOT_GAP + 10)
        total, mine = _row_walk(g, "a", 12 * SLOT_GAP)
        if not total or total < 6 * SLOT_GAP:
            why = "didn't find the end of the row of hives" if not total else f"the walk along the hives was too short ({total:.0f} tiles): something was in the way"
            continue
        at = (mine[0] + mine[-1]) / 2 if mine else right
        if at is None:
            why = "didn't see your own pad"
            continue
        pos = 1 + (at / total - SLOT1_SHARE) / SLOT_SHARE
        slot = max(1, min(6, round(pos)))
        why = f"slot {pos:.2f}: pad {at:.1f} tiles from the slot-1 end of a {total:.1f}-tile walk" + ("" if mine else " (its prompt wasn't seen)")
        if abs(pos - slot) <= 0.35:
            if mine or slot in said:
                return slot, why
            said.append(slot)
        ctl.log(f"Hive slot: not sure yet ({why})", "info")
    return None, f"not sure after 3 tries: {why}"


def at_pad(g):
    """"red" at the hive of someone with trades turned off: a red banner without an E key, which g.prompt() doesn't
    count, so ?players walked past every one of them (owner, 2026-12-23). "prompt" at any other pad, else None."""
    if g.prompt() is not None:
        return "prompt"
    return "red" if V.is_red_banner(np.asarray(g.shot(g.w // 2 - 250, g.offset() + 30, 500, 120)).astype(int)) else None


def hive_owners(g, ctl, usernames, own=None, shots=None):
    """{hive slot: username}. From your own pad, walk along the row of pads right to the slot-1 end, then left to
    the slot-6 end, reading each pad's prompt as you pass ("Send Trade Request to <name>", or the red "<name> has
    Disabled Trade Requests" when they've turned trades off; your own pad says Make Honey; empty hives say
    nothing). The slot of each name comes from where along the walk its prompt showed: hive widths (SLOT_GAP)
    from your pad. Replaces stepping one hive at a time while reading the names above the hives, which often
    walked too far (owner, 2026-12-08). shots: a dict that gets {slot: png} of each claimed hive."""
    mine = max(1, min(6, int(ctl.cfg("settings.hiveSlot", 3))))
    g.reset(convert=False)
    seen = {}  # username -> [positions in tiles, + = toward slot 1 (right)]
    pics = {}

    was = [None]
    strips = []  # what was under the top bar all along the walk: saved when someone's hive wasn't found

    def read_pad(here):
        """Called all along the walk. Only when a pad's prompt appears: let go, read it standing (reading takes a
        while, over RDP longer than walking past a pad: prompts were missed and names put on the wrong hives,
        owner 2026-12-18), then walk on. Returns True when it stopped."""
        p = at_pad(g)
        new, was[0] = p is not None and p != was[0], p
        if not strips or p or time.time() - strips[-1][0] >= 0.15:
            strips.append((time.time(), here, p, g.shot(g.w // 2 - 300, 0, 600, 180)))
        if not new:
            g.ctl.sleep(0.03)
            return False
        win.key_up("a"), win.key_up("d")
        # The picture that showed the red banner is read first: with Haste x10 it had slid past the hive, and the banner
        # was gone, before it stood still to read (owner, 2026-12-23)
        seen_text = _strip_text(g, strips[-1][3]) if p == "red" else ""
        ctl.sleep(0.25)
        for n in range(3):  # numbers floating over the name ("a71022", 2026-12-21): look again when they've moved on
            if n:
                ctl.sleep(0.5)
            text = g.prompt_text() if g.e_key() else g.banner_text(h=100)  # (the red banner has two lines)
            if pad_owner(seen_text, usernames):
                text = seen_text
            elif re.search(r"trade|reques|disabled", text, re.I):  # a name to read: once more with Paddle ("loveaxe11070")
                text = (g.prompt_text(paddle=True) if g.e_key() else g.banner_text(paddle=True, h=100)) or text
            u = pad_owner(text, usernames)
            if u or p == "prompt" and re.search(r"honey|claim", text, re.I):
                break
            if p == "prompt" and n == 0:
                seen_text = _strip_text(g, strips[-1][3])
        if p == "red" or "honey" not in text.lower():
            ctl.log(f"Hive walk {here:+.1f} tiles: read {text!r} -> {u} (speed {g.speed():.0f})")
        if u:
            seen.setdefault(u, []).append(here)
            pics.setdefault(u, V.to_png(g.shot(0, 0, g.w, g.h)))
        return True

    # a whole hive further than the last pad (the end walls stop it): 3 tiles further ended the walk just as slot 6's
    # name came up (2026-12-23)
    start = 0.0
    if mine > 1:
        start = _sweep(g, "d", mine * SLOT_GAP, 0.0, read_pad)
    if mine < 6 or start:
        _sweep(g, "a", start + (7 - mine) * SLOT_GAP, start, read_pad)
    # Slot from distance, but the order along the row is what's certain: the distance estimate ran short and put
    # two neighbours on one slot (2026-12-08: Romo_01234 at 3 pushed thepiggygamer100 out). So go along the row
    # in order and give each name its estimated slot, or the next one after the previous name if that's taken.
    # Anyone with a hive is in the server, so a name not in the People list is an OCR misread ("joinhs0515"
    # read "Zoij", 2026-12-09): give it to the closest People-list player no pad has named yet.
    from difflib import SequenceMatcher
    for u in [u for u in seen if u not in usernames]:
        free = [p for p in usernames if p not in seen and p != own]
        like = lambda p: SequenceMatcher(None, u.lower(), p.lower()).ratio()
        # only a name that looks like it (a cut "Doctor" is 0.55 like Doctor_Daniel124): someone who joined after the
        # list was read got another player's name, and ?ban by slot then hit that player
        if free and like(max(free, key=like)) >= 0.5:
            best = max(free, key=like)
            seen[best] = seen.pop(u)
            pics[best] = pics.pop(u)
    found = {}
    if own:
        found[mine] = own
    est = sorted((mine - sorted(ps)[len(ps) // 2] / SLOT_GAP, u) for u, ps in seen.items())
    right = [(k, u) for k, u in est if k < mine]   # toward slot 1, nearest first
    left = [(k, u) for k, u in est if k >= mine]   # toward slot 6, nearest first
    for side, step in ((sorted(right, reverse=True), -1), (left, 1)):
        prev = mine
        for k, u in side:
            k = round(k)
            if (k - prev) * step < 1:
                k = prev + step
            if 1 <= k <= 6 and k not in found:
                found[k] = u
                prev = k
                if shots is not None:
                    shots[k] = pics[u]
    lost = [u for u in usernames if u not in found.values()]
    if lost and len(found) < 6:
        ctl.log(f"No hive found for {', '.join(lost)}; pictures of the walk are in {_keep_walk(strips)}")
    return dict(sorted(found.items()))


def _strip_text(g, strip):
    """What the banner said in a picture of the hive walk (600 wide, from the top of the screen)."""
    top = g.offset() + 28
    return " ".join(t for t, _ in ocr.read(strip[top:top + 100], scale=2, paddle=True)).strip()


def _keep_walk(strips):
    """Save the strips of a hive walk that missed someone (settings/captures/<date>/hivewalk_<time>, never shared)."""
    from pathlib import Path
    from PIL import Image
    d = Path(__file__).resolve().parent.parent / "settings" / "captures" / time.strftime("%Y-%m-%d") / f"hivewalk_{time.strftime('%H%M%S')}"
    try:
        d.mkdir(parents=True, exist_ok=True)
        for i, (_, here, p, img) in enumerate(strips):
            Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(d / f"{i:03d}_{here:+.1f}_{p}.png")
    except Exception:
        pass  # only for finding out why: never in the way of ?players
    return d.name


def slot_diagram(owners):
    """A small picture of the six hive slots as you see them facing the hives (6 on the left ... 1 by the red
    cannon) with each owner's name."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    W, H = 960, 170
    im = Image.new("RGB", (W, H), (30, 30, 33))
    d = ImageDraw.Draw(im)
    try:
        big, small = ImageFont.truetype("segoeuib.ttf", 26), ImageFont.truetype("segoeui.ttf", 15)
    except OSError:
        big = small = ImageFont.load_default()
    for s in range(1, 7):
        x = 12 + (6 - s) * 158  # slot 6 on the left, 1 on the right
        who = owners.get(s)
        d.rounded_rectangle([x, 12, x + 146, 120], 10, fill=(232, 190, 70) if who else (70, 70, 76))
        d.text((x + 73, 50), str(s), font=big, fill=(30, 30, 33), anchor="mm")
        d.text((x + 73, 92), "claimed" if who else "empty", font=small, fill=(30, 30, 33), anchor="mm")
        d.text((x + 73, 143), who or "-", font=small, fill=(235, 235, 235) if who else (150, 150, 155), anchor="mm")
    return V.to_png(np.asarray(im))


def kick(g, ctl, username, ban=False):
    """Type "/kick name" (or "/ban name") into the game chat: Bee Swarm's private-server owner commands,
    which need the real username (the one over their hive), not the display name."""
    if not NAME.fullmatch("@" + username):
        raise ValueError(f"Not a Roblox username: {username!r}")
    return send_chat(g, ctl, f"/{'ban' if ban else 'kick'} {username}")


def send_chat(g, ctl, cmd):
    """Type one line into the Roblox chat and send it (Enter the first time). Returns True when sent."""
    g.refresh()
    g.focus()
    ctl.sleep(0.4)
    # OCR look-alikes: compare loosely (no spaces/_/-, and 0/O/o, 1/l/I, 5/S the same)
    norm = lambda t: re.sub(r"[\s_\-]", "", t.lower()).translate(str.maketrans("0o1li5", "001115"))
    read = lambda: [t.strip() for t, _ in ocr.read(g.shot(0, 0, g.w, int(g.h * 0.7)), scale=1.5)]

    def in_box(lines):  # the chat box line starts with the command ("@ /kick name"; history lines have "name:")
        # an empty box shows its hint ("To chat click here or press / key"): then it was sent, whatever echo of
        # the command the history shows (a /ban that worked was reported failed, 2026-12-09)
        if any("click here" in l.lower() or "press" in l.lower() for l in lines):
            return False
        for l in lines:
            i = l.find("/")
            if i >= 0 and ":" not in l[:i] and len(l[:i].strip()) <= 2 and ocr.similar(norm(l[i:]), norm(cmd), 0.8):
                return True
        return False

    # "/" only opens the chat box while the chat window is showing; typed into the game instead, the letters
    # would be game keys. So show the chat window first (the top-bar chat button; it toggles, so only if hidden).
    opened = not any(l in ("Here", "Friends") for l in read())
    if opened:
        g.click_at(138, 33)
        ctl.sleep(0.8)
    win.tap("/")
    ctl.sleep(0.5)
    win.type_text(cmd)
    ctl.sleep(0.3)
    # Send straight away (owner, 2026-12-08: it used to read the command back first, and OCR misreading a 0 as O
    # made it backspace instead). Enter is held: the chat box ignores a quick 0.05 s tap.
    win.tap("enter", hold=0.15)
    ctl.sleep(0.8)
    if in_box(read()):  # still sitting in the box: one more, longer press
        win.tap("enter", hold=0.3)
        ctl.sleep(0.8)
        if in_box(read()):
            raise RuntimeError(f"Typed {cmd} but the chat didn't send it")
    if opened:  # hide the chat window again if it was hidden before
        g.click_at(138, 33)
        ctl.sleep(0.3)
    return True


def restart_server(g, ctl, rounds=4, wait=10):
    """A fresh private server (owner 2026-12-21: Roblox removed Shut Down Server, and turning off joining resets the
    link). The server closes once nobody is in it, so: read every username in the Esc menu, /kick them all in a row
    (not your own: Roblox lists you first, and settings.robloxUsername), read the list again and kick whoever is
    still there, until you're the only one left; then leave (close Roblox), wait `wait` s and rejoin the same link
    (and claim the hive). Never leaves while anyone else is still in: that would keep the old server alive.
    Returns (True, what happened) or (False, why not)."""
    from . import reconnect
    if not reconnect.server_code(ctl.cfg("settings.privateServer", ""))[0]:
        return False, "Fill in your private server link first (Settings > Reconnect): it would join a public server"
    me = (ctl.cfg("settings.robloxUsername", "") or "").lower()
    kicked = set()
    for n in range(rounds + 1):
        for _ in range(2):  # a row that didn't read, or you not in the list: read it once more
            _, names = player_list(g, ctl)
            listed = {u.lower() for u, _ in names}
            unread = getattr(g, "unread_players", 0)
            if names and not unread and (not me or me in listed):
                break
        if not names:
            return False, "Couldn't read the player list"
        if me and me not in listed and not unread and len(names) == 1:
            break  # one name, all read: that's you (another account than the saved name)
        # you: your saved name; the first row only when that isn't known or didn't read (then it can be someone else)
        others = [u for u, _ in names if u.lower() != (me if me in listed else names[0][0].lower())]
        if not others and (unread or me and me not in listed):
            return False, "Couldn't read every name in the player list, so someone may still be in: nothing was left"
        if not others:
            break
        if n == rounds:
            return False, f"Still in the server after {rounds} rounds of kicks: {', '.join(others)}"
        ctl.log(f"Server restart: kicking {len(others)} player{'s' * (len(others) != 1)}"
                + (" again" if n else "") + f": {', '.join(others)}", "info")
        for u in others:
            try:
                kick(g, ctl, u)
            except ValueError as e:  # an OCR misread that isn't a username: the next read gets it right
                ctl.log(f"Server restart: {e}", "warn")
            kicked.add(u)
        ctl.sleep(3)  # let them drop out of the list
    ctl.log("Server restart: only you left; leaving and rejoining", "info")
    reconnect.close_roblox(ctl)
    ctl.sleep(wait)
    if not reconnect.rejoin(g, ctl):
        return False, "Left the server but couldn't rejoin (see the log)"
    if not reconnect.claim_hive(g, ctl):
        return False, "Rejoined a fresh server but couldn't claim a hive"
    return True, f"Kicked {len(kicked)}, left, and rejoined a fresh server" if kicked else "Left and rejoined a fresh server"
