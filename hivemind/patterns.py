"""Gather patterns from Natro Macro's pattern files (AutoHotkey, GPL-3.0, see NOTICE.md), run by a small
interpreter instead of being hand-translated, so any Natro pattern file dropped into hivemind/patterns/ (or
imported from the GUI) just works.

A pattern file uses Natro's variables: size (XS..XL = 0.25..2), reps (the GUI's width), facingcorner, and the keys
TCFBKey/AFCFBKey (towards/away from the field centre, forward/back), TCLRKey/AFCLRKey (left/right), FwdKey,
BackKey, LeftKey, RightKey, RotLeft, RotRight, RotUp, RotDown. It holds keys with send "{key down}", walks with
Walk(tiles), and some use dy_Walk(tiles, key[, key]), nm_cameraRotation(dir, n), Sleep/HyperSleep, loop/if.

run(name, size, reps, fb, lr) -> [("walk", tiles, [keys]) | ("rot", +n/-n) | ("tap", key, n) | ("wait", secs)]"""
import math
import re
from pathlib import Path

DIR = Path(__file__).resolve().parent / "patterns"
# shipped with Hive Mind: an imported file never replaces one of these (an update would put it back); keep in step with
# the .ahk files in git
BUILTIN = ("Auryn", "CornerXSnake", "Diamonds", "Fork", "Kettle", "Lines", "Skillet", "Slimline", "Snake", "Squares",
           "Stationary", "SuperCat", "XSnake", "Zephyr", "e_lol")
SIZE = {"XS": 0.25, "S": 0.5, "M": 1, "L": 1.5, "XL": 2}
_FUNCS = {"sqrt": math.sqrt, "Sqrt": math.sqrt, "Abs": abs, "Min": min, "Max": max, "Floor": math.floor,
          "Ceil": math.ceil, "Round": round, "Mod": lambda a, b: a % b, "Log": math.log10, "Ln": math.log}


def names():
    out = sorted((p.stem for p in DIR.glob("*.ahk")), key=lambda n: (n != "Snake", n.lower()))
    if "Zephyr" in out:  # same path, also chases duped tokens; ":" can't be in a file name, so it shares Zephyr's
        out.insert(out.index("Zephyr") + 1, "Zephyr: Duped")
    return out


def _lines(src):
    out = []
    for raw in src.replace("﻿", "").splitlines():
        s, q = "", False
        for ch in raw:  # strip ; comments that aren't inside a string
            if ch == '"':
                q = not q
            if ch == ";" and not q:
                break
            s += ch
        s = s.strip()
        if s:
            out.append(s)
    return out


def _split_top(s, sep=","):
    """Split on `sep` outside quotes and brackets."""
    parts, depth, q, cur = [], 0, False, ""
    for ch in s:
        if ch == '"':
            q = not q
        elif not q and ch in "([":
            depth += 1
        elif not q and ch in ")]":
            depth -= 1
        if ch == sep and depth == 0 and not q:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


class _Run:
    def __init__(self, env):
        self.env, self.held, self.ops = env, [], []

    def ev(self, expr):
        e = expr.replace("&&", " and ").replace("||", " or ").replace(":=", "=")
        e = re.sub(r"!(?!=)", " not ", e)
        e = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", e, flags=re.I), flags=re.I)
        return eval(e, {"__builtins__": {}}, {**_FUNCS, **self.env})

    def keys_of(self, s):
        """send-string -> list of (key, action) with variables resolved."""
        s = s.strip()
        if s.startswith("(") and s.endswith(")"):
            s = s[1:-1]
        # AHK concatenation: "{" TCLRKey " down}" -> resolve bare names between string pieces
        text, i = "", 0
        for tok in re.findall(r'"[^"]*"|[A-Za-z_]\w*', s):
            text += tok[1:-1] if tok.startswith('"') else str(self.env.get(tok, tok))
        return re.findall(r"\{\s*([^\s}]+)\s*([^}]*)\}", text)

    def walk(self, tiles, keys=None):
        tiles = float(tiles)
        if tiles > 0:
            self.ops.append(("walk", tiles, list(keys if keys is not None else self.held)))

    def stmt(self, s):
        s = s.strip().rstrip(",")
        if not s:
            return
        parts = _split_top(s)
        if len(parts) > 1:
            for p in parts:
                self.stmt(p)
            return
        low = s.lower()
        m = re.match(r"^(\w+)\s*:=\s*(.+)$", s)
        if m:
            self.env[m.group(1)] = self.ev(m.group(2))
            return
        if low.startswith("send"):
            arg = s[4:].strip()
            for key, act in self.keys_of(arg):
                act = act.strip().lower()
                if act == "down":
                    if key not in self.held:
                        self.held.append(key)
                elif act == "up":
                    if key in self.held:
                        self.held.remove(key)
                else:
                    n = int(act) if act.isdigit() else 1
                    if key in (",", "."):
                        self.ops.append(("rot", n if key == "." else -n))
                    else:
                        self.ops.append(("tap", key, n))
            return
        m = re.match(r"^(\w+)\s*\((.*)\)$", s)
        if m:
            fn, args = m.group(1).lower(), _split_top(m.group(2))
            if fn == "walk":
                self.walk(self.ev(args[0]))
            elif fn in ("dy_walk", "nm_walk"):
                self.walk(self.ev(args[0]), [str(self.env.get(a, a)) for a in args[1:]])
            elif fn == "nm_camerarotation":
                n = int(self.ev(args[1])) if len(args) > 1 else 1
                self.ops.append(("rot", n if "right" in args[0].lower() else -n))
            elif fn in ("sleep", "hypersleep"):
                self.ops.append(("wait", float(self.ev(args[0])) / 1000))
            return
        m = re.match(r"^(sleep|hypersleep)\s+(.+)$", s, re.I)
        if m:
            self.ops.append(("wait", float(self.ev(m.group(2))) / 1000))


class _Return(Exception):
    pass


def _block(lines, i):
    """Index past the block starting at lines[i] (a '{...}' block or a single statement)."""
    if lines[i].endswith("{") or lines[i] == "{":
        depth = 0
        while i < len(lines):
            depth += lines[i].count("{") - lines[i].count("}") if not lines[i].lower().startswith("send") else 0
            i += 1
            if depth <= 0:
                return i
        return i
    return i + 1


def _exec(r, lines, a, b):
    i = a
    while i < b:
        s = lines[i]
        low = s.lower()
        if s in ("{", "}"):
            i += 1
            continue
        if low.startswith("return"):
            raise _Return()
        m = re.match(r"^loop\s*(.*?)\s*\{?$", s, re.I)
        if m and not low.startswith("loop("):
            head = s if s.endswith("{") else None
            body_start = i + 1 if head else i + 1
            if not head and i + 1 < b and lines[i + 1] == "{":
                body_start = i + 1
            end = _block(lines, i if head else body_start)
            count = int(r.ev(m.group(1))) if m.group(1) else 1
            saved = r.env.get("A_Index")
            for n in range(1, count + 1):
                r.env["A_Index"] = n
                _exec(r, lines, body_start if head else body_start, end - (1 if lines[end - 1] == "}" else 0))
            r.env["A_Index"] = saved
            i = end
            continue
        m = re.match(r"^if\s*(.*?)\s*\{?$", s, re.I)
        if m and (low.startswith("if ") or low.startswith("if(")):
            cond = m.group(1)
            if s.endswith("{"):
                end = _block(lines, i)
                body = (i + 1, end - 1)
            else:
                # "if cond" then the next line; Skillet puts two calls on it separated by commas
                body, end = (i + 1, i + 2), i + 2
            ok = bool(r.ev(cond))
            if ok:
                _exec(r, lines, *body)
            if end < b and lines[end].lower().startswith("else"):
                e_end = _block(lines, end) if lines[end].endswith("{") else end + 2
                if not ok:
                    _exec(r, lines, end + 1, e_end - (1 if lines[e_end - 1] == "}" else 0))
                end = e_end
            i = end
            continue
        r.stmt(s)
        i += 1


def run(name, size="M", reps=3, fb=("w", "s"), lr=("a", "d"), facing_corner=False, src=None):
    if src is None:
        src = (DIR / f"{name.split(':')[0]}.ahk").read_text(encoding="utf-8-sig")  # "Zephyr: Duped" -> Zephyr
    env = {"size": SIZE.get(size, size if isinstance(size, (int, float)) else 1), "reps": int(reps),
           "facingcorner": int(bool(facing_corner)), "A_Index": 0,
           "TCFBKey": fb[0], "AFCFBKey": fb[1], "TCLRKey": lr[0], "AFCLRKey": lr[1],
           "FwdKey": "w", "BackKey": "s", "LeftKey": "a", "RightKey": "d", "SC_Space": "space", "SC_space": "space",
           "RotLeft": ",", "RotRight": ".", "RotUp": "pgup", "RotDown": "pgdn", "SC_E": "e"}
    r = _Run(env)
    lines = _lines(src)
    try:
        _exec(r, lines, 0, len(lines))
    except _Return:
        pass
    return r.ops


_DIR = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}


def trace(ops):
    """Where a pattern walks, as (x, y) tiles from the start, with the camera turns applied (45 deg each)."""
    x = y = 0.0
    ang = 0
    pts = [(0.0, 0.0)]
    for op in ops:
        if op[0] == "rot":
            ang = (ang + 45 * op[1]) % 360
        elif op[0] == "walk":
            dx = sum(_DIR[k][0] for k in op[2] if k in _DIR)
            dy = sum(_DIR[k][1] for k in op[2] if k in _DIR)
            n = math.hypot(dx, dy)
            if not n:
                continue
            c, s_ = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            dx, dy = (dx * c - dy * s_) / n, (dx * s_ + dy * c) / n
            x, y = x + dx * op[1], y + dy * op[1]
            pts.append((x, y))
    return pts


def preview(name, size="M", reps=2):
    """SVG path (60x44 box) of the pattern's walk, for the GUI's picker."""
    try:
        pts = trace(run(name, size, reps))
    except Exception:
        pts = [(0, 0)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    w, h = max(xs) - min(xs) or 1, max(ys) - min(ys) or 1
    k = min(44 / w, 30 / h)
    ox, oy = 30 - (min(xs) + w / 2) * k, 22 - (min(ys) + h / 2) * k
    if len(pts) < 2:
        return "M30 22m-5 0a5 5 0 1 0 10 0a5 5 0 1 0-10 0"
    return "M" + "L".join(f"{ox + px * k:.1f} {oy + py * k:.1f}" for px, py in pts)


if __name__ == "__main__":  # self-check: every bundled pattern parses, releases its keys, and returns home
    for n in names():
        ops = run(n, "M", 3)
        end = trace(ops)[-1]
        walks = sum(1 for o in ops if o[0] == "walk")
        rots = sum(o[1] for o in ops if o[0] == "rot")
        print(f"{n:14} {len(ops):4} ops {walks:4} walks  end=({end[0]:6.1f},{end[1]:6.1f})  net turn={rots}")
