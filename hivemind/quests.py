"""Quests: read the quest log with OCR, work out what each active quest needs (gather in a field, gather a
pollen colour, kill mobs), and walk to the quest giver to turn it in once every objective is done.

Quest giver paths are Natro Macro's gtq paths (GPL-3.0, see NOTICE.md), walking versions."""
import json
import re
import time
from pathlib import Path

from . import ocr, questbook, tasks, vision as V, win

GIVERS = {  # GUI key: (name as the game writes it, Natro walking path to stand at the giver)
    "polarBear": ("Polar Bear",
                  "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 3.375 a\nw 36 w\n"
                  "w 60 d\nw 60 s\nw 9 a\nw 9 w\nw 5 s\nw 2 d"),
    "blackBear": ("Black Bear", "ramp\nw 10 s\nw 13.5 d\nw 6 w\nw 6 s"),
    "brownBear": ("Brown Bear",
                  "ramp\nw 44.75 s a\nw 42.5 a\nw 8.5 s\nw 22.5 a\nrot l 2\nw 40 w\nw 1.2 s\nw 15 d"),
    "bucko": ("Bucko Bee",
              "ramp\nw 88.875 s a\nw 27 a\nwait 0.05\nrot l 2\nwait 0.05\nw 50 w\njump 0.1\nw 6 w\nw 5 d\n"
              "w 9 d s\nw 4 d\nw 2 a\nw 28 s\nw 1.75 w\nw 9.5 a\nw 6.5 w\nwait 0.1\njump 0.3\nw 5 w"),
    "riley": ("Riley Bee",
              "ramp\njump 0.1\nw 2 d\nw 1.8 w d\nw 32 d\njump 0.3\nw 2 d\nw 6 d w\nw 3 d\nrot r 2\nwait 0.1\n"
              "down w space\nwait 0.3\nup w space\nw 2 w\nwait 1\ndown space d\nwait 0.1\nup space\nwait 0.1\n"
              "jump 0.1\nwait 0.1\ntap space\nup d\nwait 1.1\nw 20 d\nw 2 w\nw 12 w d\nw 10 w\nw 6 s\nrot r 2\n"
              "wait 0.1\nw 5 w\nwait 0.1\njump 0.3\nw 6 w\nwait 0.3"),
    "honeyBee": ("Honey Bee",
                 "ramp\nw 67.5 s a\nrot r 4\nw 31.5 w\nw 9 a\nw 9 s\nw 58.5 a\nw 49.5 w\nw 2.25 s a\nw 36 a\n"
                 "rot l 2\ndown w space\nwait 0.3\nup space\nwait 0.5\nrot r 2\nwait 1\ndown space\nwait 0.3\n"
                 "up space\ngo 6\nup w\nw 6 d\nw 7 w\nw 6 a\nw 3 d\nw 32 w\nw 8.5 s"),
}
# Natro dev's cannon branches of its gtq paths (used with move method Cannon and a glider, as collect does).
# Black Bear and Riley have no cannon version. Polar's and Bucko's walking paths share their last part with these.
_POLAR_END = "\nw 5 s\nw 2 d"
_BUCKO_END = ("\njump 0.1\nw 6 w\nw 5 d\nw 9 d s\nw 4 d\nw 2 a\nw 28 s\nw 1.75 w\nw 9.5 a\nw 6.5 w\nwait 0.1\n"
              "jump 0.3\nw 5 w")
GIVERS_CANNON = {
    "polarBear": "cannon\nrot l 4\nwait 0.1\ndown e\nwait 0.1\nup e\ndown w\nwait 0.8\nup w\nglide\nwait 2.1\n"
                 "tap space\nwait 1\nw 7 s a\nw 9 a w\nw 5 w" + _POLAR_END,
    "brownBear": "cannon\ndown e\nwait 0.1\nup e\ndown w a\nwait 1.5\nglide\nwait 8\nup w a\nw 20 d\nw 8 a\n"
                 "w 3 d s\nw 2 s",
    "bucko": "cannon\ndown e\nwait 0.1\nup e\ndown a\nwait 0.7\nglide\nwait 4.45\nup a\ntap space\nwait 1\n"
             "rot l 2\nw 4 s a\nw 8 w a\nw 6 w\nw 5 s\nw 8 d\nw 30 w hops1" + _BUCKO_END,
    "honeyBee": "cannon\ndown e\nwait 0.1\nup e\ndown d s\nwait 1.15\nglide\nwait 4.05\nup s\nwait 1\nup d\n"
                "wait 2.2\nrot r 4\nhere talk\nw 14 a\nw 4 w\nw 7.5 s\nseek 13 d talk"  # Natro: w 3 s, w 11 d (past her behind her pad, 3 of 3 on 2026-12-31)
                # (here: it can land right at her, and never saw her prompt again after those steps, 2026-12-30)
}


def giver_path(ctl, key):
    """The route to a quest giver: Natro's cannon version when moving by cannon with a glider, else walking."""
    if (key in GIVERS_CANNON and ctl.cfg("settings.moveMethod", "Cannon") == "Cannon"
            and ctl.cfg("settings.glider", "Glider") != "None"):
        return GIVERS_CANNON[key]
    return GIVERS[key][1]


FIELDS = ("Sunflower", "Dandelion", "Mushroom", "Blue Flower", "Clover", "Strawberry", "Spider", "Bamboo",
          "Pineapple", "Stump", "Cactus", "Pumpkin", "Pine Tree", "Rose", "Mountain Top", "Coconut", "Pepper")
# a field for each pollen colour, used for "Collect N White/Red/Blue Pollen" (GUI can override)
COLOUR_FIELD = {"white": "Pineapple", "red": "Rose", "blue": "Pine Tree"}
# the best field for each bloom petal colour Polar Bear's quests ask for (owner's table, 2026-12-19)
PETAL_FIELD = {"white": "Dandelion", "cyan": "Pumpkin", "green": "Clover", "pink": "Strawberry"}
MOBS = {"ladybug": "ladybug", "rhino": "rhino", "spider": "spider", "mantis": "mantis", "scorpion": "scorpion",
        "werewol": "werewolf"}  # "Werewolves" / "Werewolfs" (both spellings are in the game)
_PROGRESS = re.compile(r"([\d,\.]+)\s*/\s*([\d,\.]+)")


def _num(s):
    s = re.sub(r"[^\d]", "", s)
    return int(s) if s else 0


def objective(line):
    """What an objective line asks for: {"field"|"colour"|"mob": ..., "done": bool, "text": line}."""
    t = line.lower()
    # Done only when the box says so: OCR'd progress numbers ("200.OOO.OOO") are too unreliable to compare.
    # Its last word, or before "Talk to ...": not the verb ("Complete 1 Polar Bear Quest", "Help Complete 25 Robo
    # Parties"), nor a line that got glued on behind it
    o = {"text": line, "done": bool(re.search(r"complete\W*(?:.{0,4}|talk\b.*)$", t))}
    for f in FIELDS:
        if f.lower() in t:
            o["field"] = f
            break
    else:
        for c in COLOUR_FIELD:
            if f"{c} pollen" in t:
                o["colour"] = c
                break
    for word, key in MOBS.items():
        if word in t and ("defeat" in t or "kill" in t or "slay" in t):
            o["mob"] = key
            o.pop("field", None)  # "Defeat 1 Spider" is a mob, not the Spider field
    if "pollen" not in t:
        named = o.pop("field", None)  # "Pop a Puffshroom in the Bamboo Field" etc. aren't gathering
        p = re.search(r"(\w+) bloom petal", t)  # "Catch 100 White Bloom Petals": gather where they drop most
        if p and (named or p.group(1) in PETAL_FIELD):
            o["field"], o["petal"] = named or PETAL_FIELD[p.group(1)], p.group(1)
    return o


# Words a quest objective starts with (the BSS wiki's Quests page, 2026-12-11: "Obtain 1 Red Drive" was glued onto
# the line above). "Complete" only with a word after it: the log's own "Complete!" ends an objective.
# The ones a wrapped line can also start with ("Boost Tokens", "Match Games") need a number or "a/the" behind them.
_VERB = re.compile(r"^\W*(c?ollect|catch|defeat|kill|use|pop|give|find|feed|craft|claim|talk|make|earn|"
                   r"gather|plant|harvest|hatch|open|buy|travel|visit|donate|reach|discover|raise|obtain|"
                   r"purchase|deliver|put|choose|discard|get|equip|grant|spawn|add|print|help|reroll|convert|chase|"
                   r"summon|admire|pollinate|apply|capture|destroy|gander|drink|activate|grow|level(?=\s+up)|"
                   r"(?:score|match|share|boost|check|stick|deal|die|dig)(?=\s+(?:\d|an?\b|the\b|any\b|your|in\b|at\b|for\b|to\b|mother\b))|"
                   r"complete(?=\s+\w))\b", re.I)


# Givers Hive Mind doesn't run quests for: shown in the Quests tab, and What Next? says which quest of each line
# you're on
OTHER_GIVERS = {"motherBear": "Mother Bear", "pandaBear": "Panda Bear", "scienceBear": "Science Bear",
                "spiritBear": "Spirit Bear", "dapperBear": "Dapper Bear", "onett": "Onett", "stickBug": "Stick Bug",
                "roboBear": "Robo Bear", "gummyBear": "Gummy Bear", "beeBear": "Bee Bear", "sunBear": "Sun Bear",
                "bubbleBeeMan": "Bubble Bee Man"}
# Story quests show in the log as just their title ("Subsidized Agriculture", no "Science Bear:" in front), so
# whose they are comes from every giver's quest names (the BSS wiki's Quests page, 2026-12-11)
QUEST_TITLES = json.loads((Path(__file__).parent / "data" / "quest_titles.json").read_text(encoding="utf-8"))
for _q in questbook.QUESTS:  # and the full quest library: later quests, repeating ones, Beesmas (2026-12-24)
    QUEST_TITLES.setdefault(_q["giver"], []).append(_q["name"])


def _title_giver(line, names):
    """The giver whose quest is titled `line` (OCR typos allowed), among `names`; None if it's no known title. The best
    match wins: "Polar Bear's Beesmas Feast" isn't Polar Bear's own quest."""
    t = _norm(line)
    best, who = 0.85, None
    for k, titles in QUEST_TITLES.items():
        if k.removeprefix(questbook.BEESMAS) in names:
            for title in titles:
                n = _norm(title)
                r = 1.0 if n == t else questbook._ratio(t, n) if len(t) > 3 and abs(len(t) - len(n)) <= 3 else 0
                if r > best:
                    best, who = r, k
    return who


def _named_giver(line, names):
    """The giver a header starts with ("Polar Bear: Candied Beetles", "Gifted Riley Bee"), not one it only mentions
    ("Quality Time With Polar Bear")."""
    t = _norm(line.split(":")[0]).removeprefix("gifted")
    for k, name in names.items():
        n = _norm(name)
        if t.startswith(n) or questbook._ratio(t[:len(n)], n) >= 0.85:
            # "Black Bear's Something", a title nobody knows yet: this year's decoration quest, not his own line
            return questbook.BEESMAS + k if ":" not in line and re.search(r"['\u2019`]s\s", line[:len(name) + 10]) and k in questbook.EVENT else k
    return None


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def parse(lines, all_givers=False, titles=None):
    """Quest log lines -> {giver key: [objectives]}. Lines are (text, kind) with kind "h" for a quest header
    (light background) or "o" for an objective box (green/red); plain strings are guessed. A header naming a
    giver starts its block; any other header ends it. Objectives wrap over lines: a line that doesn't start
    with a verb continues the one above. all_givers: every giver, not only the ones Hive Mind runs quests
    for. titles: a dict filled with each giver's quest title (the header after "Giver:")."""
    names = {k: n for k, (n, _) in GIVERS.items()}
    if all_givers:
        names.update(OTHER_GIVERS)
    out, cur = {}, None
    for item in lines:
        line, kind = item if isinstance(item, tuple) else (item, None)
        verb = _VERB.match(line)
        titled = None if verb and kind != "h" else _title_giver(line, names)  # ("Get Red-y" is a title, and a verb)
        giver = titled or _named_giver(line, names)
        if kind == "h" or (kind is None and giver and not verb):
            cur = giver
            if cur:
                out.setdefault(cur, [])
                if titles is not None:
                    titles[cur] = line.split(":", 1)[1].strip() if not titled and ":" in line else line.strip()
            continue
        if not cur:
            continue
        objs = out[cur]
        if objs and not _VERB.match(line):
            objs[-1] = objective(objs[-1]["text"] + " " + line)  # continuation of the line above
        else:
            objs.append(objective(line))
    return out


def _panel(g):
    """The Quests menu's log panel (below it the game doesn't scroll)."""
    oy = g.offset()
    return 0, oy + 140, 306, g.h - 120 - (oy + 140)


def read_log(g, ctl):
    """Open the Quests menu, OCR it (scrolling down a few times), close it. Returns the text lines."""
    g.open_menu("Quests")
    lines = []
    panel = _panel(g)
    from .scan import scroll as scan_scroll, to_top
    to_top(g, ctl, panel[1], panel[1] + panel[3])  # the log remembers where it was scrolled to
    prev, new_from = None, 0
    for _ in range(25):  # 20 quests filled 12 pages (2026-12-25)
        img = g.shot(*panel)
        if prev is not None:
            dy = _shift(prev, img)
            if dy == 0:
                break  # didn't move: the end of the log
            new_from = img.shape[0] - dy - 4  # only rows that scrolled into view are new
        for t, (x, y, w, h) in ocr.read(img, scale=1.5, paddle=True):  # Windows dropped digits: ".000.000 Goo"
            if y + h // 2 >= new_from:
                lines.append((t, _kind(img, y + h // 2)))
        prev = img
        # same scroll as every other menu: the mouse stays parked on the panel (moving it off after each scroll
        # made every next scroll slide back onto the menu first, owner 2026-12-08)
        scan_scroll(g, -6, panel[1], panel[1] + panel[3])  # ~600 of the ~730 px panel
        ctl.sleep(0.4)
    g.close_menus()
    return lines


def _shift(a, b):
    """How many pixels the list moved up between screenshots a and b (0 = didn't move)."""
    import numpy as np
    a, b = a[:, ::4].astype(np.int16).mean(-1), b[:, ::4].astype(np.int16).mean(-1)  # every 4th column: as good, 4x faster
    h = a.shape[0]
    best, best_dy = None, 0
    # Every pixel step, and the share of pixels that differ: the boxes repeat every 50 px, so at 499 px moved the mean
    # difference liked "didn't move" as much and the rest of the log was never read (new look, 2026-12-25)
    for dy in range(0, h - 60):
        d = (np.abs(a[dy:] - b[:h - dy]) > 20).mean()
        if best is None or d < best:
            best, best_dy = d, dy
    return best_dy


def _kind(img, y):
    """"h" if the quest log line at row y sits on a header (light; green for Beesmas quests), "o" on an objective.
    Sampled at the panel's very edge: since 2026-12-25 the giver's head covers the header from x 4 to 40."""
    r, gg, b = (int(v) for v in img[min(y, img.shape[0] - 1), 2])
    if min(r, gg, b) >= 190 and max(r, gg, b) - min(r, gg, b) < 40:
        return "h"
    if gg >= 150 and r <= 90 and b <= 120:  # (59, 176, 88)
        return "h"
    return "o"


BULLET = r"(?:\w{1,2}\s|e)?\W*"  # the dot in front of an answer, which the AI readers take for a letter ("e Leave", "eLeave")
STUCK = 12  # clicks in a row with nothing new said, about 12 seconds


def talk(g, ctl, press=True):
    """At a giver: press E on its "Talk to ..." prompt, then click through the dialogue as fast as the screen can be
    read (owner 2026-12-21: "just spam the next dialog button"): a click right after each read, also while a box is
    still typing (at the spot "Click to continue" showed last). Every click comes after a fresh read, so a yes/no
    question is always seen first and answered No: nothing gets bought or traded, and no Present given. press=False: only click through a
    dialogue that is open already.
    STUCK clicks with nothing new said: the conversation goes round in circles or takes no clicks (Bucko Bee's
    Translator menu, 2026-12-29: over 2 minutes). Then g.talk_stuck, and out of it with a reset (which rejoins if it must)."""
    g.talk_stuck = False
    pressed = press and g.e_key() and "talk" in g.prompt_text().lower()
    if pressed:
        g.tap("e")
        ctl.sleep(0.6)
    said, miss, spot, heard, old = [], 0, None, [], 0
    for _ in range(120):
        x0, y0 = g.w // 2 - 500, int(g.h * 0.4)
        # 0.7: these lines are big, found as well in a smaller picture and 1.5x as fast (one read a click; 2026-12-30)
        lines = ocr.read(g.shot(x0, y0, 1000, g.h - y0 - 40), scale=0.7)
        # The dialogue box (speaker name, text, "Click to continue" in its corner); click on it to go on.
        cont = next(((x, y, w, h) for t, (x, y, w, h) in lines if ocr.similar(t, "Click to continue", 0.75)), None)
        no = next(((x, y, w, h) for t, (x, y, w, h) in lines if t.strip().lower() in ("no", "no!")), None)
        chat = next(((x, y, w, h) for t, (x, y, w, h) in lines if re.match(BULLET + r"talk to \w", t, re.I)), None)
        # Bucko and Riley without a Translator: only "Give Translator to ..." and "Leave", and no other click does anything
        # there, not even on its "Click to continue" (2026-12-29)
        leave = None if chat else next((b for t, b in lines if re.fullmatch(BULLET + r"leave\W*", t, re.I)), None)
        if cont or no or chat:
            new = [t for t, _ in lines if len(t) > 12 and not any(ocr.similar(t, s, 0.75) for s in heard)]
            heard += new
            old = 0 if new else old + 1
            if old >= STUCK:
                return _stuck(g, ctl, lines, press)
        if no is not None:  # a yes/no question: answer No so nothing is bought or traded
            x, y, w, h = no
            g.click_at(x0 + x + w // 2, y0 + y + h // 2)
            ctl.sleep(0.4)
            continue
        # Beesmas 2026: "Give Present to Dapper Bear." / "Talk to Dapper Bear.": nothing goes on until one is clicked
        if chat is not None:
            x, y, w, h = chat
            g.click_at(x0 + x + w // 2, y0 + y + h // 2)
            miss = 0
            ctl.sleep(0.4)
            continue
        if leave is not None:
            if any("translator" in t.lower() for t, _ in lines):
                ctl.log("They want a Translator first: no quests from them until you have one", "info")
            x, y, w, h = leave
            g.click_at(x0 + x + w // 2, y0 + y + h // 2)
            said.append("(left)")
            miss = 0
            ctl.sleep(0.4)
            continue
        if cont is None:
            if miss > 1 and g.e_key():
                break  # "Talk to ..." is back: over (a leaderboard behind the giver kept this reading 12 s more, 2026-12-25)
            if spot and (pressed or said) and miss < (10 if lines else 4):
                # the next box is still typing its text out ("Click to continue" only shows once it's done): click
                # on anyway. Giving up there left Polar Bear's last box open, and every reset after it failed
                # (2026-12-19); 10 reads (~3 s) with no box = the dialogue is over. No text at all: 4 reads; one was
                # enough once and Panda Bear's last box stayed open between two boxes (2026-12-25)
                miss += 1
                if lines:
                    g.click_at(*spot)
                ctl.sleep(0.05 if lines else 0.15)
                continue
            break
        miss = 0
        said += [t for t, _ in lines if len(t) > 12 and not ocr.similar(t, "Click to continue", 0.75)]
        x, y, w, h = cont
        spot = (x0 + x + w // 2, y0 + y + h // 2)
        g.click_at(*spot)
        ctl.sleep(0.05)
    else:
        return _stuck(g, ctl, lines, press)
    if words := [s for s in dict.fromkeys(said) if s != "(left)"]:
        ctl.log("Dialogue: " + " / ".join(words)[:300], "info")
    return bool(pressed or said)


def _stuck(g, ctl, lines, press):
    ctl.log("Stuck in a conversation, getting out of it. It says: " + " / ".join(t for t, _ in lines)[:300], "warn")
    g.save_miss("talk")
    g.talk_stuck = True
    if press:
        g.reset(convert=False)
    return True


def turn_in(g, ctl, key):
    name = GIVERS[key][0]
    ctl.status(f"Quest · going to {name}")
    # (Brown Bear: the Wealth Clock's flight. Once landed in the corner a glide on the way to him goes far past, 2026-12-25)
    from . import chain
    from .game import PathFailed
    try:
        straight = g.trip(f"giver:{key}", giver_path(ctl, key), glide=key != "brownBear")
    except PathFailed as e:  # (as if they weren't there: it stopped the whole round, and the next one began with the same walk)
        ctl.log(f"{name}: {e}", "warn")
        return False
    for attempt in range(2):
        if attempt:  # not there: look around nearby for the "Talk to ..." prompt (jumping ledges)
            tasks._search(g, ctl, ("talk",))
        for _ in range(3):
            if talk(g, ctl):
                ctl.log(f"Talked to {name}", "ok")
                ctl.sleep(0.5)
                talk(g, ctl)  # Natro talks twice: the first hands the quest in, the second takes the next one
                return True
            ctl.sleep(0.4)
    chain.missed(g)
    if straight:  # came straight from the last job: once more, from the hive
        return turn_in(g, ctl, key)
    ctl.log(f"Couldn't find {name}'s prompt", "warn")
    g.save_miss(name)
    g.missed_walk()
    return False


def visit(g, ctl, key):
    """Walk to a giver and talk twice (the first hands a quest in, the second takes the next one). True if they were found."""
    if key in GIVERS:
        return turn_in(g, ctl, key)
    from . import shop
    ctl.status(f"Quest · going to {questbook.giver_name(key)}")
    if not ((shop.go(g, ctl, key, "talk") or tasks._search(g, ctl, ("talk",))) and talk(g, ctl)):
        ctl.log(f"Couldn't find {questbook.giver_name(key)}'s prompt", "warn")
        g.save_miss(questbook.giver_name(key))
        g.missed_walk()
        return False
    ctl.log(f"Talked to {questbook.giver_name(key)}", "ok")
    ctl.sleep(0.5)
    talk(g, ctl)
    return True


# Who is asked for a Beesmas quest. Not Robo Bear (his talk can start a challenge), Gummy Bear (his lair kills you without
# Gummy gear), Stick Bug and Bubble Bee Man (no route).
BEESMAS_GIVERS = ("beeBear", "blackBear", "motherBear", "brownBear", "pandaBear", "bucko", "scienceBear", "dapperBear",
                  "riley", "polarBear", "honeyBee", "onett", "spiritBear")


def get_beesmas(g, ctl):
    """Beesmas: go to every giver for their Beesmas quest (owner, 2026-12-25). Each one is visited until their quest was
    seen in the log once, at most every 6 hours; Bee Bear again whenever he has none in the log (his line goes on)."""
    today = time.strftime("%Y-%m-%d")
    bees = int(ctl.cfg("settings.beeCount", 0) or 0)
    left = [k for k in BEESMAS_GIVERS if today <= questbook.BEESMAS_ENDS and today >= questbook.EVENT[k].get("from", "")
            and bees >= questbook.EVENT[k]["gate"]["bees"]
            and tasks.due(f"beesmas_got_{k}", 200 * 86400) and tasks.due(f"beesmas_{k}", 6 * 3600)]
    if not left:
        return
    if not state(g, ctl):
        left = left[:1]  # nothing in the log at all: most likely not read, so no tour of everybody for it

    def has(k):
        q = state(g, ctl)
        got = questbook.BEESMAS + k in q or (k == "beeBear" and k in q)
        if got and k != "beeBear":
            tasks.mark(f"beesmas_got_{k}")
        return got

    went = []
    for k in [k for k in left if not has(k)]:  # (one read of the log for all of them)
        tasks.mark(f"beesmas_{k}")
        there = False
        try:
            there = visit(g, ctl, k)
            if there:
                ctl.sleep(0.5)
                talk(g, ctl)  # one more: their own quest may have come first
                went.append(k)
        finally:  # not reached (or stopped on the way): asked again in 2 hours, not in 6
            if not there and not getattr(g, "talk_stuck", False):
                tasks.mark(f"beesmas_{k}", time.time() - 4 * 3600)
    if went:
        g._quests = None
        got = [questbook.giver_name(k) for k in went if has(k)]
        no = [questbook.giver_name(k) for k in went if not has(k)]
        ctl.log("Beesmas quests: " + "; ".join(x for x in ("got one from " + ", ".join(got) if got else "",
                "none seen from " + ", ".join(no) + " (asked again in 6 hours)" if no else "") if x), "ok" if got else "info")


def state(g, ctl, max_age=300):
    """The parsed quest log, re-read at most every `max_age` seconds (opening menus costs a few seconds)."""
    cached = getattr(g, "_quests", None)
    if cached and time.time() - cached[0] < max_age:
        return cached[1]
    g._titles = {}
    q = parse(read_log(g, ctl), all_givers=True, titles=g._titles)  # every giver for the Quests tab; runs only use the enabled ones
    g._quests = (time.time(), q)
    app = getattr(ctl, "app", None)
    if app:  # Quests tab: each objective with its progress
        app.js("setObjectives", for_gui(q, getattr(g, "left_for_you", {})))
    return q


def for_gui(q, left={}):
    """The Quests tab's objectives from a parsed quest log (a live read or the Player Snapshot's): giver, the
    objective's words, and its progress from the "164/292" at the end (done = full). left: why a part is yours to do (work)."""
    names = {**{k: n for k, (n, _) in GIVERS.items()}, **OTHER_GIVERS}
    names.update({questbook.BEESMAS + k: n + " (Beesmas)" for k, n in names.items()})
    out = []
    for k, objs in (q or {}).items():
        if k not in names:
            continue
        for o in objs:
            text = o.get("text", "")
            words = re.split(r"\s*(?:Complete!|[\d.,O]+\s*/\s*[\d.,O?]+)", text)[0].strip().rstrip(".")
            m = re.search(r"([\d.,O]+)\s*/\s*([\d.,O?]+)\s*$", text.split("Complete!")[0])
            said = re.search(r"\d[\d.,O]*", words)  # "Collect 292 Rage Tokens": the amount the words ask for
            said = _num(said.group(0).replace("O", "0")) if said else 0
            need = _num(m.group(2)) if m and "?" not in m.group(2) else said or 1  # "164/29?": a misread total
            have = _num(m.group(1)) if m else 0
            if o.get("done") or not need:
                have = need = said or need or 1
            you = max(((questbook._ratio(_norm(t), _norm(words)), why) for t, why in left.get(k, ())), default=(0, ""))
            out.append({"giver": names[k], "giverKey": k, "text": words or text, "current": min(have, need),
                        "required": need, **({"you": you[1]} if you[0] > 0.7 and have < need else {})})
    return out


def show(g, ctl, key):
    """Open the Quests menu with `key`'s quest at the top and leave it open: gathering for a quest keeps it in view
    and watches it (view) to stop as soon as its part is done (owner 2026-12-21). True if its header was found."""
    from .scan import scroll as scan_scroll, to_top
    name = questbook.giver_name(key)
    g.open_menu("Quests")
    panel = _panel(g)
    top, bottom = panel[1], panel[1] + panel[3]
    to_top(g, ctl, top, bottom)
    prev = None
    for _ in range(25):  # 20 quests filled 12 pages (2026-12-25)
        img = g.shot(*panel)
        for t, (x, y, w, h) in ocr.read(img, scale=1.5, paddle=True):
            if (_title_giver(t, {key: name}) or _named_giver(t, {key: name})) == key:
                if y >= 100:  # its header near the top, so its objectives show below it (~100 px a notch)
                    scan_scroll(g, -int(y // 100), top, bottom)
                    ctl.sleep(0.4)
                return True
        if prev is not None and _shift(prev, img) == 0:
            break  # the end of the log
        prev = img
        scan_scroll(g, -6, top, bottom)
        ctl.sleep(0.4)
    return False


def view(g, key):
    """`key`'s objectives as the open Quests menu shows them now (one read, no scrolling), or None when the menu
    isn't open or its quest isn't in view."""
    if g.open_tab() != V.MENU_TABS.index("Quests"):
        return None
    img = g.shot(*_panel(g))
    lines = [(t, _kind(img, y + h // 2)) for t, (x, y, w, h) in ocr.read(img, scale=1.5, paddle=True)]
    return parse(lines, all_givers=True).get(key) or None


def wants(ctl, o, field):
    """Objective `o` is gathered for in `field` (by its field, or its pollen colour's field)."""
    return o.get("field") == field or (
        "colour" in o and ctl.cfg(f"quests.colourField.{o['colour']}", COLOUR_FIELD[o["colour"]]) == field)


# Everybody it knows the way to. Not Robo Bear (his own tab), Gummy Bear (his lair kills you without Gummy gear), Stick Bug,
# Sun Bear and Bubble Bee Man (no route)
DOES = (*GIVERS, "motherBear", "pandaBear", "scienceBear", "spiritBear", "dapperBear", "onett")


def _list(ctl):
    """Whose list counts: the one under the link while the other account's macro runs (owner, 2026-12-30), else the Quests tab's."""
    lk = getattr(getattr(ctl, "app", None), "link", None)
    return "link.quests" if ctl.cfg("link.quests.on", False) and not ctl.cfg("progress.on", False) and lk and lk.alive() else "quests"


def beesmas_on(ctl):
    """"Do Beesmas quests": gets them (get_beesmas) and works on them."""
    return bool(ctl.cfg("link.quests.beesmas" if _list(ctl) == "link.quests" else "quests.beesmasGet", False))


def enabled(ctl):
    here = _list(ctl)
    return [k for k in DOES if ctl.cfg(f"{here}.{k}.enabled", False)] + (
        ["beeBear", *(questbook.BEESMAS + k for k in BEESMAS_GIVERS)] if beesmas_on(ctl) else [])


def work(g, ctl, own=""):
    """autoplay.quest_work for the enabled givers' unfinished quests. Tells once what each of them leaves to you."""
    from . import autoplay
    q = state(g, ctl)
    log = {k: q[k] for k in enabled(ctl) if q.get(k) and not all(o["done"] for o in q[k])}
    try:
        jobs, left = autoplay.quest_work(ctl, log, getattr(g, "_titles", {}), own)
    except Exception as e:  # the rest of the quests goes on without it
        ctl.log(f"Quest plan: {type(e).__name__}: {e}", "warn")
        return []
    if left != getattr(g, "left_for_you", {}):
        for k, parts in left.items():
            if parts and parts != getattr(g, "left_for_you", {}).get(k):
                ctl.log(f"{questbook.giver_name(k)}'s quest, left for you: " + "; ".join(f"{t} ({why})" for t, why in parts)[:400], "info")
        g.left_for_you = left
        if getattr(ctl, "app", None):
            ctl.app.js("setObjectives", for_gui(q, left))
    return jobs


def gather_field(g, ctl, own=""):
    """The field an unfinished quest wants pollen from, or None. The givers take turns, trip by trip (the repeating ones always
    want something: Beesmas quests, last in the list, would never get theirs); a higher priority still goes first. "tokens":
    a field for a quest's tokens or goo (g.quest_goo: how many Gumdrops that may take). own: your gather field, where the
    rest comes along by itself."""
    from .optimize import zone_bees
    rank = {"High": 0, "Normal": 1, "Low": 2}
    keys, was, bees = [*enabled(ctl), "tokens"], getattr(g, "quest_turn", None), int(ctl.cfg("settings.beeCount", 0) or 0) or 50
    n = keys.index(was) + 1 if was in keys else 0
    g.quest_goo = 0
    for k in sorted(keys[n:] + keys[:n], key=lambda k: rank.get(ctl.cfg(f"quests.{k}.priority", "Normal"), 1)):
        if k == "tokens":
            for j in work(g, ctl, own):
                do = j["do"] or {}
                if j["state"] != "blocked" and do.get("act") == "gather" and j["kind"] == "quest" and not do.get("petals") \
                        and ("pollen" not in j["title"] and do["field"] != own or do.get("goo")):
                    g.quest_turn, g.quest_goo = k, do.get("spare", 0) if do.get("goo") else 0
                    return do["field"]
            continue
        for o in state(g, ctl).get(k, []):
            if o["done"]:
                continue
            f = o.get("field") or ("colour" in o and ctl.cfg(f"quests.colourField.{o['colour']}",
                                                            COLOUR_FIELD[o["colour"]]))
            if f and zone_bees(f) <= bees:
                g.quest_turn, g.quest_watch = k, (k, f)  # gather() shows this quest in the Quests menu and watches it
                return f
    return None


def wants_petals(g, ctl, field):
    """An unfinished quest wants bloom petals from `field` (from the quest log gather_field just read)."""
    return any(not o["done"] and o.get("petal") and o.get("field") == field
               for k in enabled(ctl) for o in state(g, ctl).get(k, []))


def run_due(g, ctl):
    """Turn in finished quests; make the bug run hunt mobs that quests need; one job of another kind (a machine, an item...)."""
    keys = enabled(ctl)
    ctl.quest_planters = None
    if not keys:
        return
    q = state(g, ctl)
    if not q:
        return  # nothing read at all: likely a bad read, not "no quests anywhere"
    mobs, bees = [], int(ctl.cfg("settings.beeCount", 0) or 0)
    for k in keys:
        objs = q.get(k)
        if objs and all(o["done"] for o in objs) and tasks.due(f"turnin_{k}", 1800):
            reached = visit(g, ctl, k.removeprefix(questbook.BEESMAS))
            g._quests = None  # re-read after talking
            left = state(g, ctl).get(k)
            if reached is False or left and all(o["done"] for o in left):
                # not reached, or still there: it asks for an item or sticker and got a No. Again in half an hour, not every round
                tasks.mark(f"turnin_{k}")
        elif not objs and k in DOES and tasks.due(f"quest_{k}", 1800) and (  # (Beesmas ones: get_beesmas)
                k in GIVERS or bees >= (questbook.LIB[k]["gate"]["bees"] or 0)):
            # no quest from this giver in the log: go and get one (at most every 30 min, in case it has none to give)
            tasks.mark(f"quest_{k}")
            visit(g, ctl, k)
            g._quests = None
            if k not in GIVERS and state(g, ctl) and k not in state(g, ctl):  # their line may be over: again in 6 hours
                tasks.mark(f"quest_{k}", time.time() + 6 * 3600 - 1800)
        elif objs:
            mobs += [o["mob"] for o in objs if not o["done"] and "mob" in o and o["mob"] not in mobs]
    if mobs:
        tasks.bug_run(g, ctl, mobs)  # kills the due ones only, even with the Kill tab off (as Natro does)
    from . import autoplay
    jobs = [j for j in work(g, ctl) if j["state"] != "blocked"]
    ctl.quest_planters = next((dict(j["plant"], mine=True) for j in jobs if j.get("plant")), None)
    j = next((j for j in jobs if (j["do"] or {}).get("act") in autoplay.WORK and j.get("wait", 0) <= 0), None)
    if j:
        autoplay.do_job(ctl, g, dict(j, real=True))
