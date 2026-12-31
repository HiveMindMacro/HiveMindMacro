"""Text reading with the OCR built into Windows 10/11 (Windows.Media.Ocr), so font changes in the game don't
need new templates.  read(img) -> list of (text, (x, y, w, h)) lines, in img pixel coordinates."""
import asyncio
import json
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

_engine = None
_LOCK = threading.Lock()


def _get_engine():
    global _engine
    if _engine is None:
        # the game is in English; None when Windows has no text reader for any of these languages
        _engine = (OcrEngine.try_create_from_language(Language("en-US"))
                   or OcrEngine.try_create_from_user_profile_languages())
    return _engine


def _bitmap(img):
    h, w = img.shape[:2]
    bgra = np.dstack([img[..., 2], img[..., 1], img[..., 0], np.full((h, w), 255)]).astype(np.uint8)
    dw = DataWriter()
    dw.write_bytes(bgra.tobytes())
    return SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)


async def _recognize(bmp):
    return await _get_engine().recognize_async(bmp)


# Which reader. The app always uses "Hive Mind" (the best one, see paddle.OWN; the choice left the page on 2026-12-30), the
# others are for tools and tests. It falls back to Windows OCR when it can't load (no onnxruntime on that Python).
#   "Windows"   every read with Windows OCR
#   "Optimized" Windows, plus Paddle where Windows' mistakes reach the result (Paddle is 3-10x slower): the reads
#               marked paddle=True (quest log, usernames: wrong digits there look valid), and a second read when
#               Windows' one can't be used (bee card that doesn't parse, honey, planter time: misc/planters/bar_number)
#   "Paddle"    every read with Paddle
#   "Hive Mind" every read with Hive Mind's own reader (models/bss_rec.onnx) on the lines Paddle's finder finds; an area where
#               it finds no text is read by Windows instead
#   "Compare"   every read with Windows, Paddle and Hive Mind's reader: acts on Windows, logs all to LOG_DIR
MODE = lambda: "Windows"
LOG_DIR = None
_seen = {}  # (caller, windows text, paddle text) -> crops saved, so a prompt polled 1000x isn't saved 1000x


def read(img, scale=2.0, invert=False, words=False, paddle=False):
    """OCR an RGB numpy image. Small game text reads much better scaled up; light-on-dark text sometimes
    reads better inverted. Returns [(text, (x, y, w, h)), ...] per line (per word with words=True), boxes in
    the original image. paddle=True: this read follows the Text reading setting (see MODE)."""
    img = np.asarray(img).astype(np.uint8)
    if img.ndim < 2 or min(img.shape[:2]) < 2:  # a crop off the screen's edge (prompt_text crashed a run, 2026-12-11)
        return []
    if invert:
        img = 255 - img
    mode = MODE()
    if mode == "Optimized":
        mode = "Paddle" if paddle else "Windows"
    if mode in ("Paddle", "Hive Mind", "Compare"):
        from . import paddle
        if paddle.load():
            if mode == "Hive Mind":  # nothing found -> Windows reads it instead
                # nothing found: a cleaned-up single line is read whole (words=True callers need word boxes)
                return (paddle.read(img, scale, words, own=True) or (not words and paddle.read_whole(img))
                        or _windows(img, scale, words))
            if mode != "Compare":
                return paddle.read(img, scale, words)
            t = time.time()
            win = _windows(img, scale, words)
            t1 = time.time()
            pad = paddle.read(img, scale, words)
            t2 = time.time()
            own = paddle.read(img, scale, words, own=True)
            _log(img, scale, words, win, pad, t1 - t, t2 - t1, own, time.time() - t2)
            return win
    return _windows(img, scale, words)


def button(text):
    """A button's word, small letters. "Yes" was read "Ves" on every look at a popup that stands still, so planters were dragged
    out again and again (owner, 2026-12-30)."""
    t = text.strip(" .!•·").lower()
    return "yes" if t == "ves" else t


def read_other(img, scale=2.0):
    """The same area with a different reader than the Text reading setting uses: Windows for the AI readers, Paddle for
    Windows. For text that's surely there but wasn't understood."""
    img = np.asarray(img).astype(np.uint8)
    if img.ndim < 2 or min(img.shape[:2]) < 2:
        return []
    if MODE() in ("Windows", "Optimized", "Compare"):
        from . import paddle
        if paddle.load():
            return paddle.read(img, scale)
    return _windows(img, scale, False)


def _log(img, scale, words, win, pad, s_win, s_pad, own=(), s_own=0.0):
    """Compare mode: one line per read in LOG_DIR/<date>/log.jsonl; the crop is saved (first 3 times per
    caller + answers) when the readers differ, and 1 read in 20 when they agree (to spot all of them wrong)."""
    if LOG_DIR is None:
        return
    f = sys._getframe(2)
    while f and Path(f.f_code.co_filename).stem in ("ocr", "paddle"):
        f = f.f_back
    caller = f"{Path(f.f_code.co_filename).stem}.{f.f_code.co_name}:{f.f_lineno}" if f else "?"
    w, p, o = (" | ".join(t for t, _ in r) for r in (win, pad, own))
    same = _norm(w) == _norm(p) == _norm(o)
    key = (caller, w, p, o)
    n = _seen[key] = _seen.get(key, 0) + 1
    day = LOG_DIR / time.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    name = None
    if (not same and n <= 3) or (same and n == 1 and len(_seen) % 20 == 0):
        name = f"{time.strftime('%H%M%S')}_{len(_seen):05d}_{'same' if same else 'diff'}.png"
        Image.fromarray(img).save(day / name)
    with open(day / "log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.strftime("%H:%M:%S"), "caller": caller, "scale": scale, "words": words,
                             "win": w, "pad": p, "own": o, "same": same, "ms_win": round(s_win * 1000),
                             "ms_pad": round(s_pad * 1000), "ms_own": round(s_own * 1000), "img": name}) + "\n")


def _windows(img, scale, words):
    if scale < 1:  # that's to find the lines quicker with the AI readers; this one reads small text badly
        scale = 1.2
    if _get_engine() is None:
        from . import paddle
        if paddle.load():
            return paddle.read(img, scale, words)
        raise RuntimeError("Windows has no text reader for your language: add English (United States) under "
                           "Settings > Time & language > Language")
    if scale != 1:
        h, w = img.shape[:2]
        img = np.asarray(Image.fromarray(img).resize((int(w * scale), int(h * scale)), Image.LANCZOS))
    # One recognition at a time: the macro, the GUI monitor and the Discord bot all read text, and Windows OCR
    # throws "Another RecognizeAsync operation is already running!" when two overlap (debug.log 2026-12-06).
    with _LOCK:
        result = asyncio.run(_recognize(_bitmap(img)))
    lines = []
    for line in result.lines:
        ws = list(line.words)
        if words:
            for w in ws:
                r = w.bounding_rect
                lines.append((w.text, tuple(int(round(v / scale)) for v in (r.x, r.y, r.width, r.height))))
            continue
        if not ws:
            continue
        xs = [w.bounding_rect.x for w in ws]
        ys = [w.bounding_rect.y for w in ws]
        x2 = [w.bounding_rect.x + w.bounding_rect.width for w in ws]
        y2 = [w.bounding_rect.y + w.bounding_rect.height for w in ws]
        box = (min(xs) / scale, min(ys) / scale, (max(x2) - min(xs)) / scale, (max(y2) - min(ys)) / scale)
        lines.append((line.text, tuple(int(round(v)) for v in box)))
    return lines


def text(img, **kw):
    return "\n".join(t for t, _ in read(img, **kw))


_GROUPED = re.compile(r"^\d{1,3}(,\d{3})+$")  # at least one comma group, so stray "20"s don't count


def bar_number(img):
    """A comma-grouped number in light text on the top bar's dark box (Honey). Binarised (light = text)
    and scaled 2x, it reads reliably; a few thresholds are tried because the box is see-through and the
    background shifts its shade. Only a properly grouped result ("894,538,122") is accepted.
    If none of them reads, Paddle reads the box as it is (unless Text reading is Windows): 59 of 59 saved frames
    vs 52 for the four cut-offs (2026-12-11)."""
    g = np.asarray(img).astype(int).max(-1)
    for th in (150, 180, 120, 200) + ((None,) if MODE() != "Windows" else ()):
        if th is None:
            rgb = np.asarray(img)
        else:
            b = np.where(g >= th, 0, 255).astype(np.uint8)
            rgb = np.pad(np.dstack([b] * 3), ((10, 10), (10, 10), (0, 0)), constant_values=255)
        for t, _ in read(rgb, scale=2, paddle=th is None):
            t = t.replace(" ", "").replace(".", ",")
            if _GROUPED.match(t):
                return int(t.replace(",", ""))
    return None


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def similar(a, b, threshold=0.8):
    """Loose text match for OCR output: "Make Honev" ~ "Make Honey". Also true if b appears inside a."""
    from difflib import SequenceMatcher
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if b in a:
        return True
    return SequenceMatcher(None, a, b).ratio() >= threshold


_NUM = re.compile(r"\d[\d,\.\s]*")


def number(img, **kw):
    """The first whole number in the image ("894,538,122,906,322" -> 894538122906322), or None.
    OCR sometimes reads commas as dots or adds spaces; digits are all that's kept."""
    for t, _ in read(img, **kw):
        t = t.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
        m = _NUM.search(t)
        if m:
            digits = re.sub(r"\D", "", m.group(0))
            if digits:
                return int(digits)
    return None
