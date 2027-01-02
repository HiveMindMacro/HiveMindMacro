"""Auto Progress, the doing: each round reads the quest log, lets progress.plan() pick the best job, does that one and
looks whether it worked. One job a round, so everything is decided again from what's true now. Nothing is spent in
practice mode (progress.dryRun): those jobs go up to the button and say what they would have pressed.

What's kept per profile is in progress.json: locked bees, badge queue, keep/never lists, answers, what failed, the log."""
import json
import re
import threading
import time
import traceback
from difflib import get_close_matches

import numpy as np

from . import crafting, misc, ocr, optimize, pickups, planters, progress, questbook, quests, scan, shop, tasks, vision as V, whatnext, win
from .game import Broken, Lost, NoRoblox, ResetFailed, Stop

FILE = None  # a file to use instead of the profile's (tests)
_LOCK = threading.RLock()  # the page and the macro both change the file
_PASS_ON = (Stop, NoRoblox, Broken, Lost, ResetFailed)  # the main loop knows what to do about these
PUT_ASIDE = (300, 1800, 7200, 21600)  # after the 1st, 2nd, 3rd... time in a row a job didn't work
SNAPSHOT_EVERY, HIVE_EVERY, BADGES_EVERY = 12 * 3600, 24 * 3600, 3 * 3600


# ------------------------------------------------------------------ what's remembered
def _file():
    return FILE or scan.folder() / "progress.json"


def _read(path, default):
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
        return got if isinstance(got, type(default)) else default
    except (OSError, ValueError):
        return default


def load():
    with _LOCK:  # (Windows can't replace a file that's being read)
        return _read(_file(), {})


def change(fn):
    """fn(store) under the lock, saved in one go (a crash halfway never leaves half a file)."""
    with _LOCK:
        st = load()
        was = json.dumps(st, sort_keys=True)
        out = fn(st)
        if json.dumps(st, sort_keys=True) != was:
            tmp = _file().with_suffix(".tmp")
            tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
            for n in range(8):
                try:
                    tmp.replace(_file())
                    break
                except PermissionError:  # a virus scanner or a backup is reading it
                    if n == 7:
                        raise
                    time.sleep(0.05 * 2 ** n)
        return out


def note(ctl, text, kind="info"):
    """Into the log, and into the Auto Progress history."""
    ctl.log(text, kind)
    change(lambda st: st.update(log=(st.get("log", []) + [{"t": round(time.time()), "text": text, "kind": kind}])[-300:]))


def edit(what, key, value):
    """The page's changes (progress_set). Anything that isn't a sensible value changes nothing. lock: also a list of slots."""
    keys = [str(k)[:120] for k in key[:50]] if isinstance(key, list) else [str(key)[:120]]
    key = keys[0] if keys else ""

    def lock(st):  # True: never change it, "free": may be swapped whatever it is, else automatic (with the bee's name: it may have moved to another slot since)
        cells = _read(scan.folder() / "hive.json", {}) if value else {}
        for k in keys:
            if k.isdecimal() and 1 <= int(k) <= 50:
                st.setdefault("locks", {}).pop(k, None)
                st.setdefault("free", {}).pop(k, None)
                name = (cells.get(k) or {}).get("name")
                if value == "free":
                    st["free"].update({k: name} if name else {})
                elif value:
                    st["locks"][k] = name or True

    def badge(st):
        q = st.setdefault("queue", {})
        n = progress.number(value, 0, 0, 5)
        if n and key in {b["key"] for b in progress.BADGES["badges"]}:
            q[key] = n  # (one already in the queue keeps its place)
        else:
            q.pop(key, None)

    def keep(st):
        st.setdefault("keep", {}).pop(key, None)
        n = None if value in (None, "") or isinstance(value, bool) else progress.number(value, -1, -1, 10 ** 12)
        if n is not None and n >= 0:
            st["keep"][key] = n

    def never(st):
        st["never"] = [x for x in st.get("never", []) if x != key] + ([key] if value else [])

    def pin(st):
        st["pin"] = [x for x in st.get("pin", []) if x != key] + ([key] if value else [])
        if value:
            aside(st, False)

    def aside(st, on=None):
        on = value if on is None else on
        st.setdefault("skip", {}).pop(key, None)
        st.setdefault("fails", {}).pop(key, None)
        if on:
            st["skip"][key] = time.time() + 6 * 3600
            st["pin"] = [x for x in st.get("pin", []) if x != key]

    def answer(st):
        st.setdefault("answers", {}).pop(key, None)
        if value is True:
            st["answers"][key] = [time.time(), ((st.get("numbers") or {}).get(key) or [0, 0, 1])[2]]  # for as much as was asked
            aside(st, False)
        else:
            st.setdefault("skip", {})[key] = time.time() + 86400

    def path(st):  # main, a kind of alt, one of your own, or the same as What Next?
        new = key if key != progress.SAME else None
        if new != st.get("path"):  # another path: a swap you agreed to there doesn't count any more
            st["altHive"] = st["altReady"] = None
        st["path"] = new

    def alt_hive(st):  # an alt goes back to its honey hive first (only your yes to the question starts a swap)
        st["altHive"] = st["altReady"] = None
        for k in ("answers", "fails", "skip"):
            for j in [j for j in st.get(k) or {} if j.startswith("alt:swap:")]:
                del st[k][j]

    def path_edit(st):  # value: the path, or None to delete it
        own = st["paths"] if isinstance(st.get("paths"), dict) else {}
        k, good = re.sub(r"[^a-z0-9]", "", key.lower())[:20], progress.clean_path(value)
        own.pop(k, None)
        if k and good and len(own) < 20:
            own[k] = good
            st["path"] = progress.OWN + k
        st["paths"] = own

    fn = {"path": path, "pathEdit": path_edit, "altHive": alt_hive, "lock": lock, "badge": badge, "keep": keep, "never": never, "pin": pin, "skip": aside, "answer": answer}.get(what)
    if fn:
        change(fn)
    return bool(fn)


# ------------------------------------------------------------------ the plan, from what's known now
def _timers(ctl, st):
    """Seconds until each thing is ready again."""
    now, t = time.time(), tasks._load()
    left = lambda name, cooldown: max(0, float(t.get(name, 0)) + cooldown - now)
    due = {f"mob:{m}": left(f"bug_{m}", tasks.respawn(m, ctl)) for m in tasks.BUGS}
    due.update({f"mob:{b}": left(b, tasks.boss_respawn(b, ctl)) for b in tasks.BOSSES})
    due.update({f"collect:{n}": left(n, c[1]) for n, c in tasks.COLLECT.items()})
    due.update({f"fetch:{k}": left(f"quest_{k}", 1800) == 0 for k in progress.GIVERS})
    due["blender"] = max(0, float(t.get("blender_done", 0)) - now)
    return due


def _link(app):
    from .link import read_code
    lk = getattr(app, "link", None)
    if not lk:
        return {"on": False, "ready": False, "why": ""}
    try:
        why = lk.status().get("text", "")
    except Exception:
        why = ""
    return {"on": bool(lk.cfg("on", False)), "ready": bool(read_code(lk.cfg("code", "") or "") and app.macro.cfg("discord.botToken", "")), "why": why}


def _first(app, st):
    """The first of this account's 99 question numbers. Linked accounts may share one Discord channel, and one ?yes 1 was
    a yes on both: the main has 1-99, the alts 101-199, 201-299... (one that made room for another keeps its place)."""
    lk = getattr(app, "link", None)
    if not lk or not lk.cfg("on", False) or lk.role != "Alt":
        return 1
    mine = lk._id()
    st["first"] = max(int(st.get("first") or 0), 101 + 100 * sum(o[0]["id"] < mine for o in list(lk.others.values()) if o[0]["role"] == "Alt"))
    return st["first"]


def _who(app):
    """" (name)" for messages, when there's more than one account."""
    lk, name = getattr(app, "link", None), app.macro.cfg("settings.robloxUsername", "")
    return f" ({name})" if lk and lk.cfg("on", False) and name else ""


def think(app, live=None, honey=None):
    """progress.plan() with this profile's files. live: a quest log read just now; else the last one that was read."""
    ctl = app.macro
    folder = scan.folder()
    acc, cells = _read(folder / "account.json", {}), _read(folder / "hive.json", {})
    if honey is None:
        honey = scan.last_honey(app)

    def make(st):
        dry = bool(ctl.cfg("progress.dryRun", True))
        if st.get("dry") not in (None, dry):  # a yes to practising something isn't one to doing it
            st["answers"] = {}
            st["fails"] = {k: f for k, f in (st.get("fails") or {}).items() if not str(f.get("why", "")).startswith("practised it")}
        st["dry"] = dry
        got, seen = st.get("quests"), acc
        if not live and isinstance(got, dict) and got.get("t", 0) > _when(acc) and len(got.get("log") or ()) == 2:
            seen = dict(acc, quests=got["log"][0], questTitles=got["log"][1])  # read after the snapshot
        p = progress.plan(app.settings, seen, cells, st, honey, due=_timers(ctl, st), link=_link(app), live=live, running=running(ctl))
        if live:
            st["quests"] = {"t": time.time(), "log": list(live)}
            for k in live[0]:
                st.get("fails", {}).pop(f"fetch:{k}", None)
        first = _first(app, st)
        nums = {k: v for k, v in (st.get("numbers") or {}).items() if time.time() - v[1] < 86400 and first <= v[0] < first + 99}
        for j in p["asks"]:  # ?yes 2 means the same thing however the list changes; a number isn't used again for a day
            if progress.size(j) > nums.get(j["id"], (0, 0, 10 ** 18))[2]:  # it has grown: the old number was for less
                nums[f"old {nums[j['id']][0]}"] = nums.pop(j["id"])
            n = nums.get(j["id"], (0,))[0] or next(n for n in range(first, first + 999) if n not in {v[0] for v in nums.values()})
            nums[j["id"]], j["n"] = [n, time.time(), progress.size(j)], n
        st["numbers"] = nums
        for k in p["kinds"]["new"]:
            st.setdefault("log", []).append({"t": time.time(), "text": f"New gifted kind: {k} ({p['kinds']['n']} of {len(progress.beerules.BEES)})", "kind": "ok"})
        p["account"] = app.state.get("profile", "") if p["ready"] else ""
        return p
    return change(make)


_SHOWN = {}


def page(app):
    """think() for the page, which asks every few seconds: worked out again when something changed, or after 30 s."""
    f = scan.folder()
    files = [x.stat().st_mtime if x.exists() else 0 for x in (f / "account.json", f / "hive.json")]
    st = {k: v for k, v in load().items() if k != "numbers"}  # (stamped by think itself)
    key = json.dumps([str(f), files, st, app.settings, running(app.macro)], sort_keys=True, default=str)
    if _SHOWN.get("key") != key or time.time() - _SHOWN["t"] > 30:
        p = think(app)
        st = {k: v for k, v in load().items() if k != "numbers"}
        key = json.dumps([str(f), files, st, app.settings, running(app.macro)], sort_keys=True, default=str)
        _SHOWN.update(key=key, t=time.time(), plan=p)
    return _SHOWN["plan"]


def _when(acc):
    try:
        return time.mktime(time.strptime(acc.get("time", ""), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError, OverflowError):
        return 0


def running(ctl):
    return ctl.state == "running" and bool(ctl.cfg("progress.on", False))


# ------------------------------------------------------------------ something new you have now
def got(ctl, name):
    """Bought or made: into the snapshot, the settings that say what you use, the log and the hourly report at once."""
    f = scan.account_file()
    acc = _read(f, {})
    if acc and "planter" not in name.lower():
        acc["bought"] = sorted({*(acc.get("bought") or ()), name})
        f.write_text(json.dumps(acc, indent=1), encoding="utf-8")
        scan.write_log(acc)
    slot = next((g["slot"] for g in whatnext.knowledge()["gear"] if g["name"] == name), "")
    key = {"tool": "settings.harvester", "bag": "whatnext.bag", "glider": "settings.glider"}.get(slot)
    if key:  # the game shows these nowhere, so the settings are what everything goes by
        ctl.set_setting(key, name)
    if "planter" in name.lower():
        pickups.record(name, 1, "Auto Progress")
        new_planters(ctl)
    pickups.event(f"Got {progress.the(name)}")
    note(ctl, f"You have {progress.the(name)} now: added to your snapshot" + (" and settings" if key or "planter" in name.lower() else ""), "ok")


def new_planters(ctl):
    """A planter you didn't have before gets switched on in the Planters tab (once: switched off by you, it stays off)."""
    items = pickups.live_items(_read(scan.account_file(), {}))
    mine = sorted(planters.owned_types({"items": items})) if items else []

    def look(st):
        known = st.get("planters")
        st["planters"] = sorted({*(known or ()), *mine})
        return [] if known is None else [p for p in mine if p not in known]
    for p in change(look):
        if p in planters.ONE_TIME:
            continue  # it's gone once planted: yours to switch on
        if p in {r["planter"] for r in planters.options("Sunflower")} and not ctl.cfg(f"planters.allow.{p}", False):
            ctl.set_setting(f"planters.allow.{p}", True)
            note(ctl, f"New planter: {planters.item_name(p)}, switched on in the Planters tab", "ok")


# ------------------------------------------------------------------ one round
def step(ctl):
    """The macro's round while Auto Progress is on: home, errands, then the best job."""
    g = ctl.game
    g.refresh()
    if not g.at_home:
        g.reset()
    ctl.convert_or_strike()
    ctl.maybe_empty_balloon(after_gather=False)
    ctl.run_extras()  # what's switched on in the other tabs: collecting, planters, bosses
    _refresh(ctl, g)
    new_planters(ctl)  # (also one a quest gave)
    p = think(ctl.app, _log(ctl, g), _honey(g))
    _ask(ctl, p)
    ctl.quest_planters = next((j["plant"] for j in p["jobs"] if j.get("plant") and not j["blocked"]
                               and (ctl.cfg("planters.enabled", False) or not ctl.cfg("progress.dryRun", True))), None)
    ctl.progress_mobs = {m for j in p["jobs"] if (j["do"] or {}).get("act") == "mobs" and not j["blocked"] and j.get("wait", 0) > 0
                         for m in j["do"]["mobs"]}  # (one that's up already lost to this job: it doesn't end the trip)
    j = progress.now_job(p)
    if not j:
        ctl.status("Auto Progress: nothing to do right now" if p["ready"] else p["why"])
        if not getattr(ctl, "told_idle", False):
            ctl.told_idle = True
            note(ctl, p["why"] or "Auto Progress has nothing it may do right now", "warn")
        ctl.stay_awake()
        ctl.sleep(10)
        return
    do_job(ctl, g, j)


# ------------------------------------------------------------------ the normal macro's quests
MAY = ("Free things only", "Also use cheap items", "Everything it can")  # Quests tab: what quests may use
DEAR = {"Cloud Vial", "Micro-Converter", "Tropical Drink"}  # boosts that aren't cheap
WORK = {"collect", "boss", "craft", "blender", "use", "feed", "ants"}  # (the Quests tab itself gathers, fights bugs and hands in)


def quest_work(ctl, log, titles, own=""):
    """What the normal macro may do for these quests ({giver: objectives}), besides what it always did: the jobs Auto Progress
    would make of them, best first, with "quests.may" instead of the Progress tab's switches (its never and keep lists count).
    own: the field it gathers in anyway. Returns (jobs, {giver: [(objective, why it's left to you)]}). Empty without a snapshot."""
    folder = scan.folder()
    acc, cells = _read(folder / "account.json", {}), _read(folder / "hive.json", {})
    if not log or not acc.get("items") or not acc.get("beeTotal"):
        return [], {}
    may = ctl.cfg("quests.may", MAY[0])
    may = MAY.index(may) if may in MAY else 0
    tab = ctl.cfg("progress", None) or {}
    p = dict(tab, quests=True, beesmas=True, mobs=True, giver={k: True for k in progress.GIVERS}, planters=bool(ctl.cfg("planters.enabled", False)),
             honeyField=own or tab.get("honeyField"), useItems=may > 0, craft=may > 0, level=may > 0, rare="Just do it",
             use={k: True for k in (("treats", "boosts") if may < 2 else progress.ITEMS)},
             make={"basic": True} if may < 2 else {**(tab.get("make") or {}), "basic": True})

    def make(st):
        c = progress.Ctx({**ctl.app.settings, "progress": p}, acc, cells, st, None, time.time(), _timers(ctl, st))
        c.acc = acc
        c.never |= DEAR if may == 1 else set()
        qs = [questbook.understand(k, titles.get(k), o) for k, o in log.items()]
        jobs = [j for j in progress.quest_jobs(c, qs, False) if j["kind"] != "turnin"]
        for j in jobs:
            do = j["do"] or {}
            if do.get("act") == "boss" and may < 2:
                j["blocked"] = "bosses are fought when they're on in the Kill tab"
            elif j["rare"] and do.get("act") != "ants" and tab.get("rare") != "Just do it":
                j["blocked"] = "it uses something rare, so that's yours to do"
            k, i = j.get("obj") or (None, 0)
            if j["blocked"] and k:
                next(q for q in qs if q["giver"] == k)["objs"][i]["blocked"] = j["blocked"]
        left = {k: [(o["text"], o["blocked"]) for o in q["objs"] if o.get("blocked") and not o["done"]] for k, q in zip(log, qs)}
        return progress.settle(c, progress.merge(jobs + (progress.blender_done(c) if may else []))), left
    return change(make)


def do_job(ctl, g, j):
    act = j["do"]["act"]
    who = "Quest" if j.get("real") else "Auto Progress"  # (real: from the Quests tab, which has no practice mode)
    stuck = _unmoved(j)
    if stuck:
        return _done(ctl, j, False, "3 tries and the quest log still says the same", tries=stuck + 1)
    ctl.log(f"{who}: {j['title']} ({j['why']})", "info")
    ctl.status(f"{who} · {j['title']}")
    dry = act in SPENDS and bool(ctl.cfg("progress.dryRun", True)) and not j.get("real")
    try:
        ok, why = ACTS[act](ctl, g, j, dry)
    except _PASS_ON:
        raise
    except Exception as e:  # one job going wrong must not end the night
        ok, why = False, f"{type(e).__name__}: {e}"
        with open(scan.SETTINGS / "debug.log", "a", encoding="utf-8") as f:
            f.write(traceback.format_exc())
        win.release_all()
    finally:
        if act != "gather":
            g.at_home = False  # wherever that ended, the next round starts with a reset
    if act != "gather":
        g.close_menus()
        g.leave_shop()
    if act in ("turnin", "mobs", "boss", "gather", "use", "ants", "feed", "craft", "blender", "collect"):
        g._quests = None  # the log says something new now
    _done(ctl, j, ok, why, dry)


def _unmoved(j):
    """True once the same job has been done 3 times and nothing it's for has gone up: a misread goal, or something that
    doesn't work here. It's then put aside, longer each time, instead of being done all night."""
    act = j["do"]["act"]
    if j["kind"] not in ("quest", "turnin", "mob", "claim") and not (act == "craft" and j["progress"] is not None):  # (a quest's craft)
        return False
    haves = {n["name"]: n["have"] for n in j["needs"] if n.get("have") is not None} if act != "turnin" else {j["why"]: 0}

    def look(st):
        w = st.setdefault("watch", {})
        was = w.get(j["id"]) or {}
        best = was.get("best") if isinstance(was.get("best"), dict) else {}
        moved = not was or any(h > best[k] for k, h in haves.items() if k in best) or haves and not set(haves) & set(best) \
            or time.time() - was.get("t", 0) > 12 * 3600
        if moved:
            was = {}
        n = 0 if moved else was.get("n", 0) + (1 if haves else 0.5)  # (nothing readable: it may well have gone up)
        stuck = was.get("stuck", 0) + (n >= 3)
        w[j["id"]] = {"best": {k: max(h, best.get(k, 0)) for k, h in haves.items()} or best, "n": 0 if n >= 3 else n, "stuck": stuck, "t": time.time()}
        if len(w) > 60:
            del w[min(w, key=lambda k: w[k].get("t", 0))]
        return stuck if n >= 3 else 0
    return change(look)


def _used_yes(j):
    """That yes is used up. Right when it's acted on: a Stop or a disconnect just after must not leave it for a second time."""
    change(lambda st: (st.get("answers") or {}).pop(j["id"], None))


def _done(ctl, j, ok, why, dry=False, tries=None):
    if ok is None:  # not now, nobody's fault: looked at again with the next plan
        return ctl.log(f"Auto Progress: {j['title']}: {why}", "info")

    def after(st):
        fails = st.setdefault("fails", {})
        for k in [k for k, f in fails.items() if time.time() - f.get("until", 0) > 86400]:
            del fails[k]  # long over: it starts counting again
        if ok and j["id"].startswith("fetch:"):  # a finished line has nothing to give: longer each time (see think)
            n = fails.get(j["id"], {}).get("n", 0) + 1
            fails[j["id"]] = {"n": n, "until": time.time() + PUT_ASIDE[min(n, len(PUT_ASIDE)) - 1], "why": "they had no quest for you"}
        elif ok and not dry:
            fails.pop(j["id"], None)
            st.get("answers", {}).pop(j["id"], None)  # a yes counts once
        elif ok:
            fails[j["id"]] = {"n": 0, "until": time.time() + 6 * 3600, "why": f"practised it: {why}"[:200]}
        else:
            n = tries or fails.get(j["id"], {}).get("n", 0) + 1
            fails[j["id"]] = {"n": n, "until": time.time() + PUT_ASIDE[min(n, len(PUT_ASIDE)) - 1], "why": str(why)[:200]}
    change(after)
    if ok:
        note(ctl, (f"Practice: {j['title']}: {why}" if dry else f"{j['title']}: {why}" if why else j["title"]), "info" if dry else "ok")
    else:
        note(ctl, f"{j['title']}: {why}", "warn")
    if not dry and ok and j["kind"] in ("gear", "slot", "ticket", "gift", "hive", "turnin") and ctl.cfg("progress.tellMe", True):
        ctl.notify(None, "Auto Progress", j["title"] + (f"\n{why}" if why else ""), "ok", shot=j["kind"] != "turnin")


def _ask(ctl, p):
    """A new question goes to Discord once a day; it also waits on the page."""
    now = time.time()

    def new(st):
        told = {k: t for k, t in st.get("asked", {}).items() if now - t < 86400}
        old = st.get("askedN") or {}  # (it got a new number, because it grew: asked again)
        out = [j for j in p["asks"] if j["id"] not in told or old.get(j["id"], j["n"]) != j["n"]]
        st["asked"] = {**told, **{j["id"]: now for j in out}}
        st["askedN"] = {**{k: v for k, v in (st.get("askedN") or {}).items() if k in st["asked"]}, **{j["id"]: j["n"] for j in out}}
        return out
    for j in change(new):
        n = j["n"]
        ctl.log(f"Auto Progress asks: {j['title']}?", "warn")
        if ctl.cfg("progress.tellMe", True):
            ctl.notify(None, f"May I?{_who(ctl.app)}", f"**{j['title']}**\n{j['why']}\n"
                       + "\n".join(f"{x['name']}: {progress.short(x['need'])} of your {progress.short(x['have'] or 0)}" for x in j["needs"] if x.get("need"))
                       + f"\nAnswer with `?yes {n}` or `?no {n}`, or on the Auto Progress page. I do other work until then.", "warn")


# ------------------------------------------------------------------ reading
def _honey(g):
    a = g.honey()
    return a if a and a == g.honey() else None


def _log(ctl, g):
    """(quests, titles) read now, or None when nothing could be read (that's a bad read, not "no quests")."""
    try:
        q = quests.state(g, ctl, 240)
        # nothing read, and the snapshot (its own reading) saw no quests either: a new player, who should fetch one
        none = not q and _when(_read(scan.account_file(), {})) and not _read(scan.account_file(), {}).get("quests")
        return (q or {}, getattr(g, "_titles", {})) if q or none else None
    except _PASS_ON:
        raise
    except Exception as e:
        ctl.log(f"Quest log: {e}", "warn")
        return None


def _refresh(ctl, g):
    """A new snapshot, hive picture and badge list when the ones there are old."""
    st, now = load(), time.time()
    tried = st.get("tried", {})
    acc = _read(scan.account_file(), {})
    on = lambda *k: any(ctl.cfg(f"progress.{x}", False) for x in k)

    def run(name, fn):
        change(lambda s: s.setdefault("tried", {}).update({name: now}))
        try:
            fn()
            return True
        except _PASS_ON:
            raise
        except Exception as e:
            ctl.log(f"Auto Progress couldn't read your {name}: {e}", "warn")
            g.close_menus()
    if (now - _when(acc) > SNAPSHOT_EVERY and now - tried.get("inventory", 0) > 3600
            or st.get("newItems") and now - tried.get("inventory", 0) > 600):
        if run("inventory", lambda: scan.scan(g, ctl)) and _when(_read(scan.account_file(), {})) > _when(acc):
            change(lambda s: (s.pop("newItems", None), s.pop("pressed", None)))
        g.reset()
    hive = scan.folder() / "hive.json"
    if on("hive", "gift", "starEgg", "starAmulet", "level", "jelly") and now - tried.get("hive", 0) > 3600 and (
            not hive.exists() or now - hive.stat().st_mtime > HIVE_EVERY or st.get("newHive")
            or sum(1 for c in _read(hive, {}).values() if c.get("name")) != _read(scan.account_file(), {}).get("beeTotal")):  # a bee was missed
        was = hive.stat().st_mtime if hive.exists() else 0
        if run("hive", lambda: ctl.log(misc.hive_picture(g, ctl, _read(scan.account_file(), {}).get("beeTotal"))["msg"], "info")) \
                and hive.exists() and hive.stat().st_mtime > was:
            change(lambda s: (s.pop("newHive", None), s.pop("fed", None), s.pop("noslot", None)))
        g.reset()
    if ctl.cfg("progress.badges", True) and now - tried.get("badges", 0) > (1800 if st.get("queue") else BADGES_EVERY):
        run("badges", lambda: read_badges(g, ctl))


_TITLE = re.compile(r"^(.+?)\s+Badge(?:\s*[-–—]\s*(\w+))?$", re.I)
TIERS = ("junior", "cadet", "hotshot", "ace", "master", "grandmaster")


def _digits(text):
    """O/o read for 0 and I/l for 1, only in things that look like numbers."""
    return re.sub(r"(?<![A-Za-z])[OoIl\d][OoIl\d.,]*(?![A-Za-z])", lambda m: m[0].translate(str.maketrans("OoIl", "0011")), text)


def badge_count(text, need):
    """N from "N / need" (the slash can be missing), or None. N must be whole groups of three: a lost digit would make it
    a different number, and unknown is better than wrong. What it needs is known already, so that only has to look alike."""
    m = re.search(r"(?<![\d.,])(\d{1,3}(?:\.\d+)?)\s*([KMBT])\s*/", _digits(text), re.I)  # "297B / 1T Pollen" (2026-12-25)
    if m:
        have = round(float(m[1]) * 1000 ** ("KMBT".index(m[2].upper()) + 1))
        return have if have <= need else None
    for m in re.finditer(r"(?<![\d.,])(?<![\d.,] )(\d{1,3}(?:[., ]\d{3})*|\d+)(?![\d.,])\s*/?\s*(?=(\d[\d., ]*))", _digits(text)):
        have, right = int(re.sub(r"\D", "", m[1])), re.sub(r"\D", "", m[2])
        if have <= need and abs(len(right) - len(str(need))) <= 2 and questbook._ratio(right, str(need)) >= 0.75:
            return have
    return None


def badge_lines(img):
    """[(text, y)] of the Badges menu, pieces of one row joined. The tooltip of the badge under the mouse (white on black)
    is left out, and so is what it cuts off: its total could end up on another badge."""
    img, dark, out = np.asarray(img), lambda a: a.size and np.median(a.max(-1)) < 60, []
    for t, (x, y, w, h) in sorted(ocr.read(img, scale=2, paddle=True), key=lambda l: l[1][1]):
        if dark(img[y:y + h, x:x + w]) or dark(img[y:y + h, x + w + 2:x + w + 8]):
            continue
        if out and y - out[-1][0][1] < 8 and x > 80 and out[-1][0][0] > 80:  # "Quest" and "Master" beside it
            out[-1].append((x, y, t))
        else:
            out.append([(x, y, t)])
    return [(" ".join(t for _, _, t in sorted(row)), row[0][1]) for row in out]


def _badge_title(text, below):
    """"Clover Grandmaster" above "Badge Bonus: ..." (the look since 2026-12-25) as "Clover Badge - grandmaster"."""
    if re.search(r"\d", text) or not re.match(r"\W*badge\s+bonus", below, re.I):
        return text  # ("92 / 100 Stickers in Stack" above a title under the tooltip was taken for Sticker Stack)
    name, _, last = text.rpartition(" ")
    tier = max(TIERS, key=lambda t: questbook._ratio(t, last.lower()))
    return f"{name} Badge - {tier}" if name and questbook._ratio(tier, last.lower()) >= 0.75 else f"{text} Badge"


def badge_rows(lines):
    """{badge key: {"tier", "have", "need"}} from the Badges menu's lines [(text, y)]. have: None when it wasn't clear."""
    names = {re.sub(r"[^a-z]", "", b["name"].lower()): b for b in progress.BADGES["badges"]}
    out, now, rest = {}, None, {}
    lines = [t.strip() for t, _ in sorted(lines, key=lambda l: l[1])]
    for text, below in zip(lines, lines[1:] + [""]):
        m = _TITLE.match(_badge_title(text, below))
        if m:
            t = re.sub(r"[^a-z]", "", m[1].lower())
            hit = names.get(t) or next((b for k, b in names.items() if len(k) > 4 and ocr.similar(k, t, 0.88)), None)
            tier = max(range(6), key=lambda i: questbook._ratio(TIERS[i], m[2].lower())) if m[2] else 0
            now = None
            if hit and (not m[2] or questbook._ratio(TIERS[tier], m[2].lower()) >= 0.75):
                now = hit["key"]
                out[now] = {"tier": tier, "have": None, "need": hit["need"][tier] if tier < 5 else None}
                rest[now] = ""
        elif now:
            rest[now] += "\n" + text
    for k, text in rest.items():
        r = out[k]
        if r["tier"] == 5:
            m = re.search(r"Complet[^\d]*(\d{1,3}(?:[., ]\d{3})*)(?![\d.,])", _digits(text))  # "Complete! (Total: N)"
            r["have"] = int(re.sub(r"\D", "", m[1])) if m else None
        elif k == "playtime":  # days:hours:minutes
            m = re.search(r"(?<!\d)(\d+?)[:., ]?([0-2]\d)[:., ]?([0-5]\d)\s*/", _digits(text))  # (its colons get lost)
            n = (int(m[1]) * 24 + int(m[2])) * 3600 + int(m[3]) * 60 if m else None
            r["have"] = n if n is not None and n <= r["need"] else None
        elif r["need"]:
            r["have"] = badge_count(text, r["need"])
    return out


def badge_list(g, ctl):
    """With the Badges menu open at its top: untick "Grid View" (new 2026-12-25). It shows rings, no names or counts."""
    x, y = int(15 * g.ui()), g.offset() + int(207 * g.ui())
    box = g.shot(x - 9, y - 9, 19, 19)[..., :3].astype(int)
    if (box.max(-1) < 110).sum() > 90 and (box.min(-1) > 200).sum() >= 8:  # the dark box with its white tick
        ctl.log("Switched your badges back to the list: Hive Mind can't read the Grid View", "info")
        g.click_at(x, y)
        ctl.sleep(0.5)


def read_badges(g, ctl):
    ctl.status("Reading your badges")
    top, bottom = g.offset() + 140, g.h - 120
    for _ in range(2):
        g.open_menu("Badges")
        if g.open_tab() == V.MENU_TABS.index("Badges"):
            break
    else:  # never scroll with no menu open: the wheel zooms the camera instead (as in scan.read_list)
        raise RuntimeError("the Badges menu didn't open")
    got, prev = {}, None
    try:
        scan.to_top(g, ctl, top, bottom)
        badge_list(g, ctl)
        for _ in range(24):
            img = g.shot(0, top, scan.PANEL_W, bottom - top)
            if prev is not None and abs(img.astype(int) - prev).mean() < 1.5:
                break
            prev = img.astype(int)
            for k, v in badge_rows(badge_lines(img)).items():
                # (the green bar can hide a count's first digit, "29M" for 129M, never add one: the larger of two)
                if k not in got or got[k]["have"] is None or v["tier"] == got[k]["tier"] and (v["have"] or 0) > got[k]["have"]:
                    got[k] = v
            scan.scroll(g, -3, top, bottom)  # (the tooltip in the middle hides a badge a page: each has to show twice)
            ctl.sleep(0.4)
    finally:
        g.close_menus()

    def keep(st):
        old, gains = st.setdefault("badges", {}), []
        for k, v in got.items():
            was = old.get(k) or {}
            if v["tier"] < was.get("tier", 0):
                continue  # a badge never goes down: a misread
            if v["tier"] == was.get("tier") and (v["have"] is None or v["have"] < (was.get("have") or 0)):
                v["have"] = was.get("have")  # nor does its count
            up = v["tier"] - was["tier"] if was else 0
            if up and st.get("queue", {}).get(k):
                left = st["queue"][k] - up
                st["queue"].update({k: left}) if left > 0 else st["queue"].pop(k)
            if up:
                gains.append(f"{k.replace('_', ' ').title()} Badge: {TIERS[v['tier']].title()}")
            old[k] = v
        if got:
            st.setdefault("tried", {})["badges"] = time.time()  # (Auto Progress needn't read them again right after a snapshot)
        return gains
    for text in change(keep):
        note(ctl, text, "ok")
    ctl.log(f"Read {len(got)} of {len(progress.BADGES['badges'])} badges", "info")
    return got


# ------------------------------------------------------------------ the jobs: each returns (worked, what happened)
def _gather(ctl, g, j, dry, items=None):
    do, field = j["do"], j["do"]["field"]
    n = next((k for k in (1, 2, 3) if ctl.cfg(f"gather.slot{k}.enabled") and ctl.cfg(f"gather.slot{k}.field") == field), 1)
    petals, minutes = bool(do.get("petals")), progress.number(ctl.cfg("progress.maxMinutes", 15), 15, 5, 60)
    who = (j.get("obj") or ("",))[0]
    if who and not petals:
        g.quest_watch = (who, field)  # ends the trip as soon as its part says Complete
    ctl.on_quest = j["kind"] == "quest"  # (hotbar)
    # said before leaving, so a linked main gets there about as soon as you do
    ctl.tell("going", field, {"petals": True} if petals else ctl.trip_slot(n, field) or ctl.cfg(f"gather.slot{n}"))
    if do.get("goo") and not ctl.cfg("progress.dryRun", True):
        ctl.goo = {"left": do.get("spare", 0), "t": 0}
    try:
        g.goto_field(field)
        if items:
            items()
        why = ctl.gather_in(n, field, minutes, petals)
    finally:
        ctl.goo = None
        ctl.tell("home")
    ctl.come_home(n, field, why)
    return True, why


def drop_goo(ctl):
    """Between pattern loops of a goo quest's trip: 10 Gumdrops about once a minute, never below what's kept."""
    d = getattr(ctl, "goo", None)
    if d and d["left"] >= 10 and time.time() - d["t"] > 50:
        from . import rbc
        d["t"], d["left"] = time.time(), d["left"] - 10
        if rbc.use_items(ctl.game, ctl, ["Gumdrops"], {"used_at": {}}):
            pickups.record("Gumdrops", -rbc.ITEMS["Gumdrops"][2], "goo for a quest")


def _turnin(ctl, g, j, dry):
    k = j["do"]["giver"]
    tasks.mark(f"quest_{k}")  # (fetching: not again for half an hour if they have none to give)
    ok = quests.visit(g, ctl, k)
    return bool(ok), "" if ok else f"couldn't find {questbook.giver_name(k)}"


def _mobs(ctl, g, j, dry):
    tasks.bug_run(g, ctl, j["do"]["mobs"])
    left = [m for m in j["do"]["mobs"] if tasks.mob_due(m, ctl)]
    return not left, "" if not left else "they weren't fought"


def _boss(ctl, g, j, dry):
    b = j["do"]["boss"]
    {"kingBeetle": tasks.king_beetle, "tunnelBear": tasks.tunnel_bear, "coconutCrab": tasks.coconut_crab}[b](g, ctl)
    won = time.time() - tasks.last(b) < 1200
    return True, "" if won else "not there or not beaten: again in 2 hours"  # (its own timer says when)


def _collect(ctl, g, j, dry):
    return True, "" if tasks.collect(g, ctl, j["do"]["name"]) else "not ready yet"  # (its own timer says when)


def _spent(cost, why):
    for k, n in cost.items():
        if k != "Honey":
            pickups.record(k, -n, why)


def _craft(ctl, g, j, dry):
    item, n = j["do"]["item"], j["do"]["n"]
    try:
        r = shop.craft(g, ctl, item, n, dry=dry)
    except _PASS_ON:
        if not dry:
            _used_yes(j)  # (it may be cooking already)
        raise
    if r["took"]:
        change(lambda st: (st.pop("blender", None), st.update(newItems=True)))  # (count what you have again)
    if r["busy"] and not r["ok"]:  # yours, or one from before
        tasks.mark("blender_done", time.time() + r["busy"])
        return None, f"the Blender is busy for {r['busy'] / 60:.0f} more min"
    if r["ok"] and not dry:
        _spent({k: v * n for k, v in crafting.RECIPES[item].items()}, "Blender")
        change(lambda st: st.update(blender={"item": item, "n": n, "t": time.time() + n * shop.CRAFT_SECS}))
    return r["ok"], r["why"] or f"done in {n * shop.CRAFT_SECS / 60:.0f} min"


def _blender(ctl, g, j, dry):
    r = shop.craft(g, ctl, j["do"]["item"], 1, collect_only=True)
    if r["busy"]:
        change(lambda st: st.get("blender", {}).update(t=time.time() + r["busy"]))
        tasks.mark("blender_done", time.time() + r["busy"])
        return True, "it needs a little longer"
    if r["ok"]:  # taken, or you took it yourself
        change(lambda st: (st.pop("blender", None), st.update(newItems=True)))
    return r["ok"], r["why"]


def remember(st, seen):
    """What a shop's buttons say about what you have ("locked" isn't kept: that changes)."""
    say = {"equip": "Equip", "equipped": "Equipped", "owned": "Equip", "buy": "Not yet", "craft": "Not yet", "afford": "Not yet"}
    st.setdefault("shop", {}).update({k: say[v] for k, v in seen.items() if v in say})


def _look(ctl, g, j, dry):
    place = j["do"]["shop"]
    why, items = shop.look(g, ctl, place)
    if why:
        return False, why
    known = [i["name"] for i in shop.SHOPS["shops"].get(place, {}).get("items", [])]
    items = [(next((k for k in known if shop.says(n, k)), n), t) for n, t in items]  # (a letter misread)

    def note_look(st):
        remember(st, {n: shop.button_kind(t)[0] for n, t in items})
        st.setdefault("looked", {})[place] = time.time()  # what couldn't be told isn't looked at again for half a day
    change(note_look)
    have = [n for n, t in items if shop.button_kind(t)[0] in ("equip", "equipped", "owned")]
    return bool(items), f"you have {', '.join(have) or 'none of it'}" if items else "couldn't read it"


def _buy(ctl, g, j, dry):
    do = j["do"]
    spare = lambda money: (do.get("spare") or {}).get(money, 0)

    def clicking():  # from here on it may be bought, also when a Stop or a disconnect comes next
        change(lambda st: (st.setdefault("pressed", {}).update({j["id"]: time.time()}), st.update(newItems=True)))
        _used_yes(j)
    r = shop.buy(g, ctl, do["shop"], do["item"], do["cost"], spare, dry, clicking=clicking, n=do.get("n", 1))
    slot = int(j["id"].split(":")[1]) if j["kind"] == "slot" else None

    def keep(st):
        remember(st, r["seen"])
        if r.get("pressed") or r["ok"] and not dry:  # look at what you have again before the next one
            st["newItems"] = True
        if not r.get("pressed"):  # (else it may have worked: nothing is bought before a new snapshot)
            (st.get("pressed") or {}).pop(j["id"], None)
        if j["kind"] == "buy" and not dry and (r["ok"] or r.get("pressed")):  # (counts for the most a day also when it's not sure)
            st["jellyBought"] = [x for x in st.get("jellyBought", []) if time.time() - x[0] < 86400] + [[time.time(), do["n"]]]
        if r["ok"] and not dry and slot:
            st["open"] = sorted({*st.get("open", []), slot})
            st.pop("noslot", None)
    change(keep)
    if r["ok"] and not dry and do.get("set"):  # a better sprinkler: gathering places more of them
        ctl.set_setting("settings.sprinkler", do["set"])
    if r["ok"] and not dry and r["why"] != "you have it already":
        if j["kind"] in ("ticket", "buy"):  # (so many more isn't a misread count)
            change(lambda st: st.get("trusted", {}).update({k: v + do.get("n", 1) for k, v in st.get("trusted", {}).items() if k == do["item"]}))
        _spent(do["cost"], do["shop"])
        if j["kind"] in ("ticket", "buy"):
            pickups.record(do["item"], do.get("n", 1), do["shop"])
        if j["kind"] == "gear":
            got(ctl, do["item"])
    return r["ok"], r["why"]


def _amulet(ctl, g, j, dry):
    """Roll a Star Amulet in the Star Hall: only when the generator, its price and any question are all the right ones."""
    do = j["do"]
    name, price, tier = do["item"], do["cost"]["Honey"], do["item"].split()[0].lower()

    def right(q, asked=True):  # this amulet and this price, and no other price (the Supreme has a 500B kind too)
        q = q.lower()
        nums = {int(n.replace(",", "")) for n in re.findall(r"\d{1,3}(?:,\d{3})+|\d{6,}", q)}
        nums |= {round(float(n) * shop.UNITS[u]) for n, u in re.findall(r"\b(\d+(?:\.\d+)?)\s?([mbt])\b", q)}
        return tier in q and "amulet" in q and (nums == {price} or asked and not nums)
    if not shop.go(g, ctl, "Star Hall", tier):
        says = g.banner_text()  # ("Discover 20 Gifted Bee Types to Generate a Gold Star Amulet. (13/20)")
        return False, f"the game says: {says}" if tier in says.lower() else f"didn't find the {name} Generator in the Star Hall"
    says = g.prompt_text()  # "Spend 50,000,000 Honey to Generate a Silver Star Amulet."
    if not right(says, asked=False):
        return False, f"the generator says {says!r}, not a {name} for {price:,} Honey: nothing pressed"
    if misc._find_choice(g):
        return False, "an amulet is still waiting for keep or replace"
    if dry:
        return True, f"practice: stood at the {name} Generator, pressed nothing"
    g.close_chat()
    before, now = g.honey(), time.time()
    change(lambda st: st.update(starRolls=[*(st.get("starRolls") or [])[-49:], now]))  # (before E: a Stop may follow)
    _used_yes(j)
    g.tap("e")
    ctl.sleep(1.2)
    said = shop.answer(g, ctl, right)
    if said is False:
        return False, "the game's question wasn't the one I expected: answered No"
    old = new = None  # (said None: it asked nothing, so E alone may have rolled it)
    for _ in range(12):
        ctl.sleep(1)
        old, new = misc._read_choice(g)
        if new:
            break
    if not new and not said and not (before and (g.honey() or before) <= before - price * 0.98):
        return False, "pressed E, but nothing was rolled"
    _spent(do["cost"], "Star Hall")
    if not new:  # your first one is simply put on
        change(lambda st: st.update(newItems=True))
        return True, "rolled; no keep or replace question showed, so a new snapshot will tell"
    again = misc._read_choice(g)[1]
    if not again or again["stats"] != new["stats"] or not new["stats"] or not old["stats"]:
        note(ctl, f"Rolled a {name}, but its stats didn't read the same twice: keep or replace is yours to pick in the game", "warn")
        change(lambda st: st.update(newItems=True))
        return True, "the choice is left open for you"
    judged = optimize.compare_amulets(old, new, do["colour"])
    take, at = judged["new"] - judged["old"] >= 0.15, misc._find_choice(g)
    spot = at and at["replace" if take else "keep"]
    if not spot:
        note(ctl, f"Rolled a {name}: I'd {'replace' if take else 'keep'} it, but didn't find that button. Please pick in the game", "warn")
        return True, "the choice is left open for you"
    g.click_at(*spot)
    ctl.sleep(1.5)
    q = shop.question(g)
    if q:  # "are you sure?": only ever about this choice
        shop.answer(g, ctl, lambda low: take and "amulet" in low or not take and "keep" in low)
        ctl.sleep(1)
    if misc._find_choice(g):
        note(ctl, f"Rolled a {name}: the {'Replace' if take else 'Keep Old'} click didn't take. Please pick in the game", "warn")
        return True, "the choice is left open for you"
    if take:
        change(lambda st: st.update(star={"t": now, "name": name, "stats": new["stats"], "passives": new["passives"]}, newItems=True))
    note(ctl, f"Rolled a {name}: " + (f"took the new one ({judged['new']} against {judged['old']})" if take else
                                      f"kept the old one ({judged['old']} against {judged['new']})"), "ok" if take else "info")
    return True, judged["verdict"]


def _row(g, item):
    """(count, y) of the row of exactly that item on the open Inventory page, None when it isn't there (any more)."""
    from . import rbc
    return next(((n, y) for t, n, y in rbc._rows_now(g) if shop.says(t, item)), None)


def _left(g, item, before, using):
    """The count after using some: a row that's gone means 0 when they were the last ones. None = not known."""
    r = _row(g, item)
    return r[0] if r else 0 if before == using else None


def _find(ctl, g, item):
    from . import rbc
    if not rbc._open_inventory(g, ctl, top=False):
        raise RuntimeError("the Inventory didn't open")
    y = scan.find_item(g, ctl, item, exact=True)
    r = _row(g, item) if y is not None else None
    if not r:
        raise RuntimeError(f"no {item} in your Inventory")
    return r


def _use(ctl, g, j, dry):
    """In the field, from the Inventory onto the middle of the screen, then gather there while it works."""
    do = j["do"]
    n = min(25, do["n"])
    out = {"used": 0}

    def items():
        try:
            row = _find(ctl, g, do["item"])
            before = row[0]
            while row and out["used"] < n and not dry:  # (its row is looked up before every one: the list moves up at the last)
                scan.drag_item(g, ctl, row[1], g.w // 2, g.h // 2)
                if shop.answer(g, ctl, do["item"].split()) is False:
                    break
                row = _row(g, do["item"])
                gone = before - row[0] if row and None not in (before, row[0]) else out["used"] + 1  # what the Inventory says counts
                if gone <= out["used"]:
                    break
                out["used"] = gone
                _used_yes(j)
        finally:
            if out["used"]:
                pickups.record(do["item"], -out["used"], "used for a quest")
            g.close_menus()
    if dry:
        g.reset()
        items()
        return True, f"would have used {n} {do['item']}"
    ok, why = _gather(ctl, g, dict(j, kind="quest"), dry, items)
    return out["used"] > 0, f"used {out['used']}; {why}" if out["used"] else f"{do['item']} couldn't be used here"


def _at_bee(ctl, g, slot, expect):
    """Where that hive cell is and its card, checked: it still holds the bee that was planned for. RuntimeError if not."""
    g.reset()
    g.shift_lock(False)
    cell = misc.front_cell(g, slot)
    card = None
    for _ in range(3):  # a bee flying past can block the click
        if not cell:
            break
        g.click_at(*cell)
        ctl.sleep(0.6)
        card = misc.read_bee_card(g)
        g.close_bee_card()
        if card and card["gifted_card"] is not None:
            break
    if expect and (not card or card["name"] != expect):
        change(lambda st: st.update(newHive=True))
        raise RuntimeError(f"slot {slot} holds {card['name'] if card else 'nothing I can read'}, not your {expect}: nothing was done")
    if not cell:
        raise RuntimeError(f"there's no hive slot {slot}")
    return cell, card


def _feed(ctl, g, j, dry):
    do = j["do"]
    cell, _ = _at_bee(ctl, g, do["slot"], do["expect"])
    before, y = _find(ctl, g, do["item"])
    try:
        if before is not None and before < do["n"]:
            return False, f"there are only {before:,} {do['item']}"
        if dry:
            return True, f"would have fed {do['n']:,} {do['item']}"
        box, feed = (g.w // 2 - 420, g.h // 2 - 180, 760, 360), None
        for n in range(3 * 6):
            if n % 6 == 0:  # a drop doesn't always take (2026-12-24), as with planters: again
                scan.drag_item(g, ctl, y, *cell)
            feed = next((t for t in shop.texts(g, box) if shop.says(t[0], "Feed")), None)
            if feed:
                break
            ctl.sleep(0.25)
        if not feed:
            return False, "the game didn't ask how many to feed"
        g.click_at(feed[1] + 140, feed[2] + 5)
        ctl.sleep(0.15)
        win.type_text(str(do["n"]))
        ctl.sleep(0.3)
        typed = shop._amount(g.shot(feed[1] + 80, feed[2] - 20, 130, 50))
        if typed != do["n"]:
            shop.press(g, ctl, "Cancel", box)
            return False, f"the box says {'something I cannot read' if typed is None else typed}, not {do['n']}"
        g.click_at(feed[1], feed[2])
        ctl.sleep(1)
        _used_yes(j)
        shop.answer(g, ctl, right_question(do["item"], do["expect"], True))
        after = _left(g, do["item"], before, do["n"])
        fed = before - after if before is not None and after is not None else None
        if fed is not None and fed <= 0:
            return False, "nothing was fed"
        pickups.record(do["item"], -(fed or do["n"]), "fed to a bee")

        def note_fed(st):  # its level isn't seen again before the next hive picture (see progress.level_job)
            f = st.setdefault("fed", {})
            was = f.get(str(do["slot"]))
            same = isinstance(was, list) and was[:2] == [do["expect"], do.get("level")]
            f[str(do["slot"])] = [do["expect"], do.get("level"), (was[2] if same else 0) + (fed or do["n"])]
            st["newHive"] = True
        if do["item"] == "Treat" and do.get("level"):
            change(note_fed)
        return True, f"fed {fed or do['n']:,} {do['item']}"
    finally:
        shop.press(g, ctl, "Cancel", (g.w // 2 - 420, g.h // 2 - 180, 760, 360))
        g.close_menus()


def _on_bee(ctl, g, j, dry):
    """An egg, jelly or Star Treat on one hive slot, or a series of jellies until the bee is good. This replaces the bee for
    good, so the slot has to hold the very bee that was planned, and anything unclear ends it."""
    do, slot = j["do"], j["do"]["slot"]
    if str(slot) in load().get("locks", {}):
        return False, f"slot {slot} is locked"
    expect, tries = do.get("expect"), progress.number(do.get("max"), 1, 1, 100) if do["act"] == "roll" else 1
    free = do["act"] != "star_treat" and (bool(do.get("swap")) or progress.freed(load(), slot, expect))

    def used():  # the first one taken uses up your yes, and what you said about the bee that was there
        _used_yes(j)
        change(lambda st: (st.get("free") or {}).pop(str(slot), None))
    for n in range(1, tries + 1):
        no = n > 1 and _no_more(ctl, slot, do["item"])
        if no:
            return True, f"stopped after {n - 1} {do['item']}: {no}"
        ok, new = _one_on_bee(ctl, g, do["act"], slot, do["item"], expect, dry, used, free and n == 1)
        if not ok or dry:
            return ok or n > 1, new if n == 1 else f"stopped after {n - 1} {do['item']}: {new}"
        if do["act"] != "roll" or good_bee(new, do.get("stop_at") or {}):
            break
        expect = new["name"]
    return True, f"slot {slot} is now a {'gifted ' if new['gifted'] else ''}{new['name']}" + (f" after {n} {do['item']}" if n > 1 else "")


def _no_more(ctl, slot, item):
    """Why a series of jellies has to end now (settings can change while it runs), or ""."""
    st, jelly = load(), item in ("Royal Jelly", "Star Jelly")
    if str(slot) in (st.get("locks") or {}):
        return f"slot {slot} is locked"
    if ctl.cfg("progress.dryRun", True) or not ctl.cfg("progress.on", False):
        return "practice mode is on" if ctl.cfg("progress.on", False) else "Auto Progress is off"
    if jelly and not ctl.cfg("progress.jelly", False) or item in (st.get("never") or ()):
        return f"{item} is switched off"
    keep = max(progress.number(ctl.cfg("progress.jellyKeep", 100), 100, 0, 10 ** 9) if item == "Royal Jelly" else 0, (st.get("keep") or {}).get(item, 0))
    left = pickups.live_items(_read(scan.account_file(), {})).get(item)
    return f"keeping {keep:,} {item}" if left is not None and left <= keep else ""


def good_bee(card, stop):
    """Whether a roll series ends here. Any gifted and any Mythic is always kept, whatever was being looked for."""
    r = progress.beerules.rarity(card["name"]) if card["name"] in progress.beerules.BEES else "Mythic"  # unknown: keep it
    order = progress.beerules.RANK
    return card["gifted"] or r in ("Mythic", "Event") or card["name"] in stop.get("wanted", ()) and (
        stop.get("rarity") not in order or order.index(r) >= order.index(stop["rarity"]))


# The words a question about one item on one bee may have besides their names. Its exact text was never seen, but one word
# more (breaks, combo, tickets, a number) makes it a question nobody planned for, like the Hive Combo warning (2026-12-25)
ASKS = ("are you sure want to do use feed hatch place put replace transform turn change into on onto in of with for will be "
        "the a an this that your it new existing current random gifted bee slot hive here").split()


def right_question(item, expect, treat=False):
    """What a Yes/No box may say when `item` goes on the slot of your `expect` (None: an empty slot): it names one of them
    and has no word that isn't in ASKS. Another bee's name, a gifted one, or replacing something in an empty slot is a No."""
    mine = [w for w in f"{item} {expect or ''}".lower().split() if w not in ASKS]
    alike = lambda w, words: w in words or len(w) > 4 and any(ocr.similar(w, k, 0.8) for k in words if len(k) > 4)  # (a letter misread)

    def ok(q):
        words = re.findall(r"[^\W_]+", q)
        if not any(alike(w, mine) for w in words) or not all(alike(w, mine + ASKS) for w in words):
            return False
        q = q.replace(item.lower(), " ")
        bees = [w for w in re.findall(r"([\w']+) bee\b", q) if w == "gifted" or w not in ASKS]
        if not expect:
            return not bees and "replac" not in q
        kind = lambda w: get_close_matches(f"{w.capitalize()} Bee", {expect, *progress.beerules.BEES}, 1, 0.85)  # (Bumble isn't a misread Bubble)
        return all(kind(w) == [expect] for w in bees) and (treat or "gifted" not in q)
    return ok


def _one_on_bee(ctl, g, act, slot, item, expect, dry, used=lambda: None, free=False):
    """(True, the bee that's there now) or (False, why). dry: (True, what it would have done). used(): it was taken.
    free: you said this bee may go, also a gifted or Mythic one."""
    cell, card = _at_bee(ctl, g, slot, expect)
    if card and card["gifted_card"] is None:
        return False, f"couldn't see if your {card['name']} in slot {slot} is gifted: left alone"
    if card and (not expect or not free and (card["gifted"] or act != "star_treat" and good_bee(card, {}))):
        change(lambda st: st.update(newHive=True))
        return False, f"your {card['name']} in slot {slot} is " + ("gifted or Mythic: left alone" if expect else "already there: that slot isn't empty")
    before, y = _find(ctl, g, item)
    try:
        if dry:
            return True, f"would have used {item} on slot {slot}" + (f" ({expect})" if expect else "")
        said = None
        try:
            for _ in range(2):
                scan.drag_item(g, ctl, y, *cell)
                for _ in range(8):
                    said = shop.answer(g, ctl, right_question(item, expect, act == "star_treat" or free))
                    if said is not None:
                        break
                    ctl.sleep(0.25)
                ctl.sleep(1)
                if said is not None or before is None or _left(g, item, before, 1) != before:
                    break  # (dropped again only when it asked nothing and you surely still have them all)
        except _PASS_ON:  # stopped or cut off right here: it may have been taken
            used()
            change(lambda st: st.update(newHive=True, newItems=True))
            raise
        after = _left(g, item, before, 1)
        if said and None not in (before, after) and after >= before:  # (as if it worked, it'd be done again right away, all night)
            used()  # (a misread count: it may have been taken)
            change(lambda st: st.update(newHive=True, newItems=True))
            return False, f"answered Yes, but you still have all {before:,} {item}"
        if said is False or said is None and (before is None or after is None or after >= before):
            if not expect and said is None:  # an empty slot that takes no egg isn't one: the next cell of that row
                change(lambda st: st.update(noslot=sorted({*(st.get("noslot") or ()), slot})))
            return False, "the game didn't take it" if said is None else "the game's question wasn't the one I expected: answered No"
        pickups.record(item, -1, "hive")
        used()
    finally:
        g.close_menus()
    _, new = _at_bee(ctl, g, slot, None)
    if not new or new["gifted_card"] is None:  # (it could be a gifted one: another roll would replace it)
        change(lambda st: st.update(newHive=True))
        return False, "couldn't read the bee afterwards: a new hive picture comes first"
    f = scan.folder() / "hive.json"
    cells = _read(f, {})
    cells[str(slot)] = new
    f.write_text(json.dumps(cells, indent=1), encoding="utf-8")
    if not expect:
        change(lambda st: st.update(open=st.get("open", [])[1:]))
    acc = _read(scan.account_file(), {})
    if acc and (not expect or new["gifted"]):
        if not expect and isinstance(acc.get("beeTotal"), int):
            acc["beeTotal"] += 1
        if new["gifted"] and new["name"] not in (acc.get("gifted") or []):
            acc["gifted"] = [*(acc.get("gifted") or []), new["name"]]
        scan.account_file().write_text(json.dumps(acc, indent=1), encoding="utf-8")
    return True, new


def _swap(ctl, g, j, dry):
    """Your yes to an alt's own hive: from now on the plan builds that one. Nothing changes in the game right here."""
    if dry:
        return True, "would have started it"
    _used_yes(j)
    change(lambda st: st.update(altHive=j["do"]["swap"]))
    return True, "it changes your hive bee by bee from now on"


def _ants(ctl, g, j, dry):
    """The Ant Challenge (Natro's nm_Ant): walk to the pass machine (a free pass if one is ready), to the start, use a pass,
    stand still while the bees fight. The amulet card at the end is answered with Keep Old."""
    g.reset()
    g.run_path(tasks.COLLECT["antpass"][3])
    if g.e_key() and "ant pass" in g.prompt_text().lower() and tasks.prompt_ok(g.prompt_text(), ("ant", "pass")):
        g.tap("e")  # the free one
        tasks.mark("antpass")
        ctl.sleep(0.6)
    g.run_path("w 12 w d\nw 4 w", glide=False)
    ctl.sleep(0.5)
    text = g.prompt_text() if g.e_key() else ""
    if "challenge" not in text.lower() or "buy" in text.lower():
        return False, f"didn't get to the Ant Challenge (the prompt says {text!r})"
    if dry:
        return True, f"would have pressed E at {text!r}"
    g.tap("e")
    _used_yes(j)
    ctl.sleep(0.8)
    shop.answer(g, ctl, ("ant", "challenge", "pass"))
    pickups.record("Ant Pass", -1, "Ant Challenge")
    g.tap("1")
    g.run_path("w 9 s\nw 3 d w\nw 1 w", glide=False)
    win.mouse_move(g.x + 350, g.y + g.offset() + 100)
    win.mouse_button(True)
    end = time.time() + 320
    try:
        while time.time() < end:
            ctl.sleep(1.5)
            if misc._find_choice(g):
                win.mouse_button(False)
                misc.answer_amulet_prompt(g, ctl)
                return True, "played it to the end"
            if g.at_hive():
                return True, "back at the hive: it's over"
    finally:
        win.mouse_button(False)
    return True, "5 minutes are over"


ACTS = {"gather": _gather, "turnin": _turnin, "mobs": _mobs, "boss": _boss, "collect": _collect, "craft": _craft, "blender": _blender,
        "look": _look, "buy": _buy, "use": _use, "feed": _feed, "hatch": _on_bee, "roll": _on_bee, "star_treat": _on_bee, "ants": _ants, "amulet": _amulet, "swap": _swap}
SPENDS = {"swap", "craft", "buy", "use", "feed", "hatch", "roll", "star_treat", "ants", "amulet"}


# ------------------------------------------------------------------ Discord: ?progress, ?yes, ?no
def command(app, cmd, arg):
    """(title, text, kind) for a Discord command."""
    if not app.macro.cfg("progress.on", False) and cmd != "progress":
        return "Auto Progress is off", "Turn it on first: in its tab, or in `?panel` under Auto Progress.", "warn"
    p = think(app)
    if cmd in ("yes", "no"):
        first = _first(app, load())
        if str(arg or "").strip().isdecimal() and not first <= int(arg) < first + 99 and _who(app):
            return None, "", "info"  # one of the other account's
        if not p["asks"]:
            return "Nothing to answer", "Auto Progress isn't waiting for you.", "info"
        only = p["asks"][0] if len(p["asks"]) == 1 else None
        told = (load().get("askedN") or {}).get(only["id"]) if only else None  # (a bare ?yes: only for what the message said)
        n = str(arg or "").strip() or (str(only["n"]) if only and told in (None, only["n"]) else "")
        j = next((j for j in p["asks"] if str(j["n"]) == n), None)
        if not j:
            return "Which one?", "\n".join(f"`?{cmd} {j['n']}` {j['title']}" for j in p["asks"]), "warn"
        edit("answer", j["id"], cmd == "yes")
        return ("OK, doing it" if cmd == "yes" else "OK, not now") + _who(app), j["title"] + ("" if cmd == "yes" else "\nI'll ask again tomorrow."), "ok"
    if not p["ready"]:
        return "Auto Progress", p["why"], "warn"
    jobs = [j for j in p["jobs"] if j["state"] in ("now", "next")]
    text = "\n".join(f"{'**Now:** ' if j['state'] == 'now' else '• '}{j['title']}" for j in jobs[:7]) or "Nothing to do right now."
    if p["asks"]:
        text += "\n\n**Waiting for your yes:**\n" + "\n".join(f"{j['title']} (`?yes {j['n']}` / `?no {j['n']}`)" for j in p["asks"])
    return f"Auto Progress{_who(app)}" + ("" if app.macro.cfg("progress.on", False) else " (off)"), text, "info"
