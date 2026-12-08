"""The hourly report picture (laid out like Natro's StatMonitor): honey/sec and backpack over the last hour,
coloured by what the macro was doing, plus last-hour and session totals, nectar, planters and stats.
Drawn with PIL at 2x and scaled down, so lines come out smooth."""
import io
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

S = 2  # supersampling
W, H = 1400, 1060
BG, PANEL, PLOT, GRID, TXT, DIM = (17, 17, 19), (30, 30, 33), (24, 24, 26), (52, 52, 56), (235, 235, 235), (150, 150, 155)
PHASE = {"gather": (148, 226, 112), "convert": (232, 190, 70), "other": (130, 150, 170)}
NECTAR = {"Comforting": (130, 170, 200), "Motivating": (170, 140, 210), "Satisfying": (210, 160, 190),
          "Refreshing": (120, 200, 140), "Invigorating": (220, 110, 90)}
FONTS = Path("C:/Windows/Fonts")


def _font(size, bold=False):
    for n in (("segoeuib.ttf", "seguisb.ttf") if bold else ("segoeui.ttf",)):
        try:
            return ImageFont.truetype(str(FONTS / n), size * S)
        except OSError:
            pass
    return ImageFont.load_default()


def fmt(n):
    """1593000000000 -> 1.593 T (Natro's style)."""
    if n is None:
        return "-"
    a = abs(n)
    for div, suf in ((1e15, "Q"), (1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{n / div:.4g} {suf}"
    return f"{n:,.0f}"


def hms(s):
    s = int(max(0, s))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def phase_at(phases, t):
    cur = "other"
    for pt, name in phases:
        if pt > t:
            break
        cur = name
    return cur


def phase_totals(phases, a, b):
    """Seconds spent in each phase between times a and b."""
    out = {k: 0.0 for k in PHASE}
    pts = [(max(a, t), n) for t, n in phases if t < b]
    pts = [(a, phase_at(phases, a))] + [p for p in pts if p[0] > a]
    for (t0, n), (t1, _) in zip(pts, pts[1:] + [(b, None)]):
        out[n] += max(0, t1 - t0)
    return out


class _Canvas:
    def __init__(self):
        self.im = Image.new("RGB", (W * S, H * S), BG)
        self.d = ImageDraw.Draw(self.im)

    def rect(self, x, y, w, h, fill, r=10):
        self.d.rounded_rectangle([x * S, y * S, (x + w) * S, (y + h) * S], r * S, fill=fill)

    def text(self, x, y, s, size=14, fill=TXT, bold=False, anchor="la"):
        self.d.text((x * S, y * S), s, font=_font(size, bold), fill=fill, anchor=anchor)

    def line(self, pts, fill, width=1.5):
        self.d.line([(x * S, y * S) for x, y in pts], fill=fill, width=max(1, int(width * S)), joint="curve")

    def poly(self, pts, fill):
        self.d.polygon([(x * S, y * S) for x, y in pts], fill=fill)

    def png(self):
        b = io.BytesIO()
        self.im.resize((W, H), Image.LANCZOS).save(b, "PNG", optimize=True)
        return b.getvalue()


def _axes(c, x, y, w, h, t0, t1, ymax, yfmt, ticks=4):
    c.rect(x, y, w, h, PLOT, 4)
    for i in range(ticks + 1):
        yy = y + h - h * i / ticks
        c.line([(x, yy), (x + w, yy)], GRID, 1)
        c.text(x - 8, yy, yfmt(ymax * i / ticks), 11, DIM, anchor="rm")
    for i in range(7):
        xx = x + w * i / 6
        c.line([(xx, y), (xx, y + h)], GRID, 1)
        c.text(xx, y + h + 8, time.strftime("%H:%M", time.localtime(t0 + (t1 - t0) * i / 6)), 11, DIM, anchor="ma")


def _area(c, x, y, w, h, t0, t1, series, ymax, colour_at, gap=None):
    """Filled area chart; each slice takes its colour from colour_at(t, value). With `gap` (seconds), points
    further apart than that aren't joined (paused / disconnected: no data, not a straight line across)."""
    X = lambda t: x + w * (t - t0) / (t1 - t0)
    Y = lambda v: y + h - h * min(1, max(0, v / ymax if ymax else 0))
    pts = [(t, v) for t, v in series if t0 <= t <= t1]
    for (ta, va), (tb, vb) in zip(pts, pts[1:]):
        if gap and tb - ta > gap:
            continue
        col = colour_at((ta + tb) / 2, (va + vb) / 2)
        c.poly([(X(ta), Y(va)), (X(tb), Y(vb)), (X(tb), y + h), (X(ta), y + h)], tuple(int(v * 0.55) for v in col))
        c.line([(X(ta), Y(va)), (X(tb), Y(vb))], col, 1.6)


def _mix(v):
    """Backpack colour: green at 0%, orange at 50-80%, red when full."""
    stops = ((0, (90, 220, 110)), (50, (240, 150, 40)), (100, (230, 40, 40)))
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        if v <= b:
            f = (v - a) / (b - a)
            return tuple(int(x + (y - x) * f) for x, y in zip(ca, cb))
    return stops[-1][1]


def _pie(c, cx, cy, r, parts):
    total = sum(parts.values()) or 1
    a = -90
    for k, v in parts.items():
        b = a + 360 * v / total
        if v:
            c.d.pieslice([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], a, b, fill=PHASE[k])
        a = b


def _pie_legend(c, x, y, parts):
    total = sum(parts.values()) or 1
    for i, (k, v) in enumerate(parts.items()):
        yy = y + i * 26
        c.text(x, yy, k.title(), 15, TXT, True)
        c.rect(x + 76, yy + 4, 14, 14, PHASE[k], 2)
        c.text(x + 98, yy, hms(v), 15)
        c.text(x + 172, yy, f"{100 * v / total:.0f}%", 15)


def _line_chart(c, x, y, w, h, series, colour_at, t0, t1, ticks=6):
    vals = [v for _, v in series]
    lo, hi = (min(vals), max(vals)) if vals else (0, 1)
    if hi - lo < 1:
        hi = lo + 1
    c.rect(x, y, w, h, PLOT, 4)
    for i in range(5):
        yy = y + h - h * i / 4
        c.line([(x, yy), (x + w, yy)], GRID, 1)
        same = fmt(lo) == fmt(hi)  # gain too small to show at this size: label the rise instead
        c.text(x - 6, yy, ("+" + fmt((hi - lo) * i / 4)) if same and i else fmt(lo + (hi - lo) * i / 4), 10, DIM,
               anchor="rm")
    for i in range(ticks + 1):
        c.text(x + w * i / ticks, y + h + 6, time.strftime("%H:%M", time.localtime(t0 + (t1 - t0) * i / ticks)),
               10, DIM, anchor="ma")
    _area(c, x, y, w, h, t0, t1, [(t, v - lo) for t, v in series], hi - lo, colour_at)


def render(d):
    """d: now, start, honey [(t, honey)], bag [(t, %)], phases [(t, gather|convert|other)], nectar {name: %},
    planters [{type, field, harvest_at}], stats {name: n}, stats_hour {name: n gained this hour}."""
    now, start = d["now"], d["start"]
    t0 = now - 3600
    c = _Canvas()
    honey = d.get("honey", [])
    ph = d.get("phases", [])
    col = lambda t, v: PHASE[phase_at(ph, t)]

    # ---- left: honey/sec and backpack, last hour
    c.rect(20, 20, 900, 330, PANEL)
    c.text(470, 34, "HONEY/SEC", 18, TXT, True, "ma")
    rate = [((ta + tb) / 2, max(0, (hb - ha) / (tb - ta))) for (ta, ha), (tb, hb) in zip(honey, honey[1:])
            if tb > ta and tb >= t0]
    top = max([v for _, v in rate] + [1]) * 1.08
    _axes(c, 100, 70, 790, 230, t0, now, top, fmt)
    _area(c, 100, 70, 790, 230, t0, now, rate, top, col)

    c.rect(20, 370, 900, 260, PANEL)
    c.text(470, 384, "BACKPACK", 18, TXT, True, "ma")
    _axes(c, 100, 420, 790, 160, t0, now, 100, lambda v: f"{v:.0f}%", 2)
    bagcol = lambda t, v: _mix(v)
    _area(c, 100, 420, 790, 160, t0, now, d.get("bag", []), 100, bagcol, gap=30)  # points every 6 s

    # nectar + planters under the charts
    c.rect(20, 650, 440, 220, PANEL)
    c.text(240, 664, "NECTAR", 18, TXT, True, "ma")
    for i, (name, rgb) in enumerate(NECTAR.items()):
        cx, cy, r = 62 + i * 84, 750, 32
        v = (d.get("nectar") or {}).get(name)
        c.d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], outline=GRID, width=7 * S)
        if v:
            c.d.arc([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], -90, -90 + 3.6 * min(100, v),
                    fill=rgb, width=7 * S)
        c.text(cx, cy, "-" if v is None else f"{v:.0f}%", 15, rgb, True, "mm")
        c.text(cx, cy + r + 14, name[:3].upper(), 13, rgb, True, "ma")

    c.rect(480, 650, 440, 220, PANEL)
    c.text(700, 664, "PLANTERS", 18, TXT, True, "ma")
    pl = d.get("planters", [])
    if not pl:
        c.text(700, 750, "Nothing planted", 15, DIM, anchor="mm")
    for i, p in enumerate(pl[:3]):
        cx = 700 + (i - (min(3, len(pl)) - 1) / 2) * 140
        left = p["harvest_at"] - now
        c.text(cx, 720, p["type"], 16, TXT, True, "ma")
        c.text(cx, 745, p["field"], 15, DIM, anchor="ma")
        c.text(cx, 772, "ready" if left <= 0 else f"{int(left // 3600)}h {int(left % 3600 // 60)}m", 15,
               PHASE["gather"] if left <= 0 else TXT, anchor="ma")

    c.rect(20, 890, 900, 150, PANEL)
    c.text(470, 904, "STATS", 18, TXT, True, "ma")
    stats, gained = d.get("stats", {}), d.get("stats_hour", {})
    for i, (k, v) in enumerate(stats.items()):
        x, y = 70 + (i % 3) * 290, 945 + (i // 3) * 40
        c.text(x + 150, y, k, 16, TXT, True, "ra")
        c.text(x + 165, y, str(v), 16)
        g = gained.get(k, 0)
        c.text(x + 205, y + 2, f"▲ {g}" if g else "—", 13, PHASE["gather"] if g else DIM)

    # ---- right: last hour and session
    hour = [(t, h) for t, h in honey if t >= t0]
    earned = hour[-1][1] - hour[0][1] if len(hour) > 1 else None
    sess = honey[-1][1] - honey[0][1] if len(honey) > 1 else None
    span = (honey[-1][0] - honey[0][0]) if len(honey) > 1 else 0
    avg = sess / span * 3600 if sess is not None and span >= 60 else None

    c.rect(940, 20, 440, 500, PANEL)
    c.text(1160, 34, "LAST HOUR", 18, TXT, True, "ma")
    c.text(1150, 66, "Honey Earned", 16, TXT, True, "ra")
    c.text(1165, 66, fmt(earned), 16)
    c.text(1150, 92, "Hourly Average", 16, TXT, True, "ra")
    c.text(1165, 92, fmt(avg), 16)
    parts = phase_totals(ph, max(t0, start), now)
    _pie(c, 1030, 180, 58, parts)
    _pie_legend(c, 1110, 145, parts)
    _line_chart(c, 1010, 260, 350, 220, hour, col, t0, now)

    c.rect(940, 540, 440, 500, PANEL)
    c.text(1160, 554, "SESSION", 18, TXT, True, "ma")
    for i, (k, v) in enumerate((("Current Honey", fmt(honey[-1][1] if honey else None)),
                                ("Session Honey", fmt(sess)), ("Session Time", hms(now - start)))):
        c.text(1150, 586 + i * 26, k, 16, TXT, True, "ra")
        c.text(1165, 586 + i * 26, v, 16)
    parts = phase_totals(ph, start, now)
    _pie(c, 1030, 730, 58, parts)
    _pie_legend(c, 1110, 695, parts)
    _line_chart(c, 1010, 810, 350, 190, honey, lambda t, v: (70, 140, 220), start, now)
    c.text(1160, 1022, time.strftime("Hive Mind · %H:%M · %b %d, %Y", time.localtime(now)), 12, DIM, anchor="ma")
    return c.png()


def demo():
    """A made-up hour (gather 8 min, convert 3 min, repeat) so the layout can be checked by eye."""
    import math
    now = time.time()
    start = now - 5 * 3600
    phases, honey, bag, h = [], [], [], 8.7e14
    t = start
    while t < now:
        phases += [(t, "other"), (t + 60, "gather"), (t + 540, "convert"), (t + 720, "other")]
        t += 780
    for t in range(int(start), int(now), 15):
        p = phase_at(phases, t)
        h += (4e8 if p == "convert" else 3e7 if p == "gather" else 0) * 15 * (1 + 0.3 * math.sin(t / 50))
        honey.append((t, h))
    for t in range(int(now - 3600), int(now), 5):
        p, k = phase_at(phases, t), (t - start) % 780
        bag.append((t, min(100, max(0, (k - 60) / 480 * 100)) if p == "gather" else 0))
    return render({"now": now, "start": start, "honey": honey, "bag": bag, "phases": phases,
                   "nectar": {"Comforting": 66, "Motivating": 61, "Satisfying": 16, "Refreshing": 0, "Invigorating": 3},
                   "planters": [{"type": "Plastic", "field": "Dandelion", "harvest_at": now + 770}],
                   "stats": {"Bug Kills": 97, "Planters": 6, "Disconnects": 1, "Quests": 0, "Conversions": 23,
                             "Vicious Kills": 0},
                   "stats_hour": {"Bug Kills": 11}})


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "settings" / "report_demo.png"
    out.write_bytes(demo())
    print(out)
