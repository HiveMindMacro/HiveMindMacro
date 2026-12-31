"""PaddleOCR's PP-OCRv6 small models (Baidu, Apache-2.0, as bundled in RapidOCR 3.10.1) run with onnxruntime on
the CPU (the graphics card was slower: a new shape per text line), so no OpenCV/RapidOCR install is needed.
Same output as ocr.read: [(text, (x, y, w, h)), ...].

    read(img_rgb, scale=1.0, words=False) -> lines (or words) in img pixels; lines read below MIN_SCORE dropped
    load() -> True when the models and onnxruntime are there (else ocr.py stays on Windows OCR)"""
import math
import threading
from pathlib import Path

import numpy as np
from PIL import Image

DIR = Path(__file__).resolve().parent.parent / "models"
# reading model cut to English letters by tools/trim_ocr.py: no Chinese/accented look-alikes ("bée", "求")
DET, REC = DIR / "PP-OCRv6_det_small.onnx", DIR / "PP-OCRv6_rec_small_en.onnx"
# Hive Mind's own reader (tools/label/train_text.py, trained on the owner's checked BSS lines, 2026-12-13): reads
# the lines Paddle's detector finds, ~2x faster and more accurate on BSS text. 561 checked lines right (tools/ocr_bench,
# 2026-12-30): 78% at 76 ms, Paddle's reader 76% at 399 ms, with the own line finder 65% at 121 ms
OWN = DIR / "bss_rec.onnx"
# and its own line finder for areas taller than LINE px (popups, menus): as many lines right as with Paddle's in half the time
# (tools of 2026-12-30: 93% at 700 ms against 92% at 1591 ms); on a line or two Paddle's is better (98% against 90%)
OWN_DET, LINE = DIR / "bss_det.onnx", 110
OWN_ZOOM = 1.0  # the most it zooms an area by for finding the lines (1.5: 79% but twice as slow on prompts; the callers' zoom is meant for Windows OCR)
THRESH, BOX_THRESH, UNCLIP, MIN_SCORE = 0.3, 0.5, 1.6, 0.5  # RapidOCR's defaults
MAX_SIDE = 960  # Paddle's own limit for finding text; bigger costs ~0.7 s per look on a busy CPU
THREADS = 2  # CPU threads per model, not spin-waiting: on a CPU busy with Roblox that was the steadiest (2026-12-11)
_lock = threading.Lock()
_s = {}


def load():
    with _lock:
        if "det" not in _s:
            try:
                import onnxruntime as ort
                o = ort.SessionOptions()
                o.intra_op_num_threads = THREADS
                o.log_severity_level = 3
                o.add_session_config_entry("session.intra_op.allow_spinning", "0")
                mk = lambda p: ort.InferenceSession(str(p), o, providers=["CPUExecutionProvider"])
                letters = lambda s: ["\0"] + s.get_modelmeta().custom_metadata_map["character"].splitlines() + [" "]
                _s["det"], _s["rec"] = mk(DET), mk(REC)
                _s["chars"] = letters(_s["rec"])
                if OWN.exists():  # else the Hive Mind choice reads with Paddle's reader
                    _s["own"] = mk(OWN)
                    _s["own_chars"] = letters(_s["own"])
                    if OWN_DET.exists():
                        _s["own_det"] = mk(OWN_DET)
            except Exception as e:  # no onnxruntime (other Python/CPU) or no model files
                _s["det"] = None
                _s["why"] = f"{type(e).__name__}: {e}"
        return _s["det"] is not None


def _norm(img):  # RGB uint8 -> 1x3xHxW float, BGR order and -1..1 like Paddle's training
    return ((img[..., ::-1].astype(np.float32) / 127.5) - 1).transpose(2, 0, 1)[None]


def _boxes(prob):
    """Text boxes from the detector's map (x0, y0, x1, y1, score), by cutting it along empty rows and wide empty
    gaps between columns, again and again (XY-cut).  ponytail: no contours (OpenCV), so slanted or curved text
    would get one big box - game UI text is flat; use cv2.findContours like RapidOCR if that ever matters."""
    m = prob > THRESH
    m[:, 1:] |= m[:, :-1]  # Paddle's 2x2 dilation
    m[1:] |= m[:-1]
    out, todo = [], [(0, 0, m.shape[1], m.shape[0])]
    while todo:
        x0, y0, x1, y1 = todo.pop()
        sub = m[y0:y1, x0:x1]
        rows, cols = np.flatnonzero(sub.any(1)), np.flatnonzero(sub.any(0))
        if not rows.size:
            continue
        x0, x1, y0, y1 = x0 + cols[0], x0 + cols[-1] + 1, y0 + rows[0], y0 + rows[-1] + 1
        rows, cols = rows - rows[0], cols - cols[0]
        r = np.flatnonzero(np.diff(rows) > 1)  # an empty row: split
        if r.size:
            cut = y0 + rows[r[0]] + 1
            todo += [(x0, y0, x1, cut), (x0, cut, x1, y1)]
            continue
        c = np.flatnonzero(np.diff(cols) > max(4, y1 - y0))  # a gap wider than the line is tall: split
        if c.size:
            cut = x0 + cols[c[0]] + 1
            todo += [(x0, y0, cut, y1), (cut, y0, x1, y1)]
            continue
        w, h = x1 - x0, y1 - y0
        if min(w, h) < 3 or prob[y0:y1, x0:x1].mean() < BOX_THRESH:
            continue
        d = w * h * UNCLIP / (2 * (w + h))  # Paddle's unclip: the kernel is a shrunken text box
        out.append((x0 - d, y0 - d, x1 + d, y1 + d))
    return sorted(out, key=lambda b: (round(b[1] / 8), b[0]))


def read_whole(img):
    """Hive Mind's own reader on the whole picture as one line, for a single line the macro already cut out and
    cleaned up (counts: black on white, zoomed; tooltip lines) where the line finder sees nothing (it learned on
    raw game screens): 18/21 counts right, ~20 ms (2026-12-14). Only for a picture with one line-shaped patch
    of text in it; [] otherwise."""
    if "own" not in _s:
        return []
    a = np.ascontiguousarray(np.asarray(img)[..., :3]).astype(np.uint8)
    g = a.astype(int).min(-1)
    border = np.median(np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]]))  # the background colour
    ys, xs = np.nonzero(np.abs(g - border) > 60)
    if not len(ys):
        return []
    y0, y1, x0, x1 = max(0, ys.min() - 3), ys.max() + 4, max(0, xs.min() - 4), xs.max() + 5
    if y1 - y0 > 140 or (x1 - x0) < (y1 - y0) * 1.2:
        return []  # tall or square: not a single line
    c = a[y0:y1, x0:x1]
    cw = max(8, math.ceil(48 * c.shape[1] / c.shape[0]))
    with _lock:
        p = _s["own"].run(None, {"x": _norm(np.asarray(Image.fromarray(c).resize((cw, 48), Image.BILINEAR)))})[0][0]
    idx, conf = p.argmax(1), p.max(1)
    keep = [t for t in range(len(idx)) if idx[t] and (t == 0 or idx[t] != idx[t - 1])]
    if not keep or conf[keep].mean() < MIN_SCORE:
        return []
    text = "".join(_s["own_chars"][idx[t]] for t in keep).strip()
    return [(text, (int(x0), int(y0), int(x1 - x0), int(y1 - y0)))] if text else []


def read(img, scale=1.0, words=False, with_conf=False, own=False):
    """scale: the caller's Windows-OCR zoom, used for finding text only (capped at MAX_SIDE); reading always
    zooms each line to 48 px tall from the original pixels. with_conf=True: lines are (text, box, how sure 0-1),
    for labelling training crops (tools/label/ocr_lines.py). own=True: the lines are read by Hive Mind's own
    reader (OWN) instead of Paddle's."""
    rec, chars = (_s["own"], _s["own_chars"]) if own and "own" in _s else (_s["rec"], _s["chars"])
    img = np.ascontiguousarray(np.asarray(img)[..., :3]).astype(np.uint8)
    h, w = img.shape[:2]
    k = min(min(scale, OWN_ZOOM) if own else scale, MAX_SIDE / max(h, w))
    H, W = max(32, round(h * k / 32) * 32), max(32, round(w * k / 32) * 32)
    x = np.asarray(Image.fromarray(img).resize((W, H), Image.BILINEAR)) if (H, W) != (h, w) else img
    with _lock:
        prob = _s["own_det" if own and "own_det" in _s and h > LINE else "det"].run(None, {"x": _norm(x)})[0][0, 0]
    sx, sy = w / W, h / H
    crops = []
    for bx0, by0, bx1, by1 in _boxes(prob):
        a, b = max(0, int(bx0 * sx)), max(0, int(by0 * sy))
        c, d = min(w, math.ceil(bx1 * sx)), min(h, math.ceil(by1 * sy))
        if c - a >= 2 and d - b >= 2:
            crops.append((a, b, c, d))
    if not crops:
        return []
    res = []
    for a, b, c, d in crops:  # one line at a time, 48 px tall (a padded batch cost 2-3x on mixed widths)
        cw = max(8, math.ceil(48 * (c - a) / (d - b)))
        with _lock:
            p = rec.run(None, {"x": _norm(np.asarray(Image.fromarray(img[b:d, a:c]).resize((cw, 48),
                                                                                              Image.BILINEAR)))})[0][0]
        step = cw / len(p)  # T x classes
        idx, conf = p.argmax(1), p.max(1)
        keep = [t for t in range(len(idx)) if idx[t] and (t == 0 or idx[t] != idx[t - 1])]  # CTC: drop repeats, blanks
        if not keep or conf[keep].mean() < MIN_SCORE:
            continue
        xs = lambda t: a + (t * step) * (c - a) / cw  # timestep -> x in img
        if not words:
            line = ("".join(chars[idx[t]] for t in keep).strip(), (a, b, c - a, d - b))
            res.append(line + (float(conf[keep].mean()),) if with_conf else line)
            continue
        word = []
        for t in keep + [None]:
            if t is None or chars[idx[t]] == " ":
                if word:
                    l, r = xs(word[0]), min(c, xs(word[-1] + 1))
                    res.append(("".join(chars[idx[u]] for u in word), (int(l), b, max(1, int(r - l)), d - b)))
                word = []
            else:
                word.append(t)
    return [r for r in res if r[0]]
