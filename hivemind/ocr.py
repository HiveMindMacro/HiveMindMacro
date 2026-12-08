"""Text reading with the OCR built into Windows 10/11 (Windows.Media.Ocr), so font changes in the game don't
need new templates.  read(img) -> list of (text, (x, y, w, h)) lines, in img pixel coordinates."""
import asyncio
import re
import threading

import numpy as np
from PIL import Image

from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

_engine = None
_LOCK = threading.Lock()


def _get_engine():
    global _engine
    if _engine is None:
        _engine = OcrEngine.try_create_from_user_profile_languages()
    return _engine


def _bitmap(img):
    h, w = img.shape[:2]
    bgra = np.dstack([img[..., 2], img[..., 1], img[..., 0], np.full((h, w), 255)]).astype(np.uint8)
    dw = DataWriter()
    dw.write_bytes(bgra.tobytes())
    return SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)


async def _recognize(bmp):
    return await _get_engine().recognize_async(bmp)


def read(img, scale=2.0, invert=False, words=False):
    """OCR an RGB numpy image. Small game text reads much better scaled up; light-on-dark text sometimes
    reads better inverted. Returns [(text, (x, y, w, h)), ...] per line (per word with words=True), boxes in
    the original image."""
    img = np.asarray(img).astype(np.uint8)
    if invert:
        img = 255 - img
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
    background shifts its shade. Only a properly grouped result ("894,538,122") is accepted."""
    g = np.asarray(img).astype(int).max(-1)
    for th in (150, 180, 120, 200):
        b = np.where(g >= th, 0, 255).astype(np.uint8)
        rgb = np.pad(np.dstack([b] * 3), ((10, 10), (10, 10), (0, 0)), constant_values=255)
        for t, _ in read(rgb, scale=2):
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
