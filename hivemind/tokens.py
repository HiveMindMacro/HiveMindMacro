"""Token detector for "Zephyr: Duped", run with onnxruntime + DirectML. Models in models/ next to main.py, first found:
- tokens_hivemind.onnx: Hive Mind's own (tools/label/train.py, trained on the owner's checked frames; Ultralytics
  YOLO11n start, AGPL-3.0). Whole window in, 2 kinds: duped, smiley. Boxes the whole black-and-white ring.
- token_detection_standard.onnx: Fuzzy Team's 130-kind model (no licence shown: not shipped). Middle crop in.

    det = load(log)           # None if onnxruntime, the model or a GPU is missing (logs why)
    det(img_rgb)              -> [((x1, y1, x2, y2), name, conf), ...] in client pixels
    ring(img_rgb, box)        -> (black, white, pink) shares of the duped ring around a box

Research and measurements: research/notes/token_ai.md."""
import ast
import threading
from pathlib import Path

import numpy as np
from PIL import Image

MODELS = [Path(__file__).resolve().parent.parent / "models" / n
          for n in ("tokens_hivemind.onnx", "token_detection_standard.onnx")]
OURS = {"duped": "Duped token", "smiley": "Smiley"}
# one lock for every model on the graphics card: two threads running DirectML at once hung for minutes (2026-12-10)
GPU = threading.Lock()  # our kinds -> the names the chaser looks for
VW, VH, CROP = 1364, 732, (186, 128, 186, 124)  # Fuzzy's viewport and crop (left, top, right, bottom)
IW, IH = 992, 480

def nms(boxes, scores, thr=0.5):
    order, keep = scores.argsort()[::-1], []
    while order.size:
        i = order[0]
        keep.append(i)
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0]); yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2]); yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        area = lambda b: (b[..., 2] - b[..., 0]) * (b[..., 3] - b[..., 1])
        order = rest[inter / (area(boxes[i]) + area(boxes[rest]) - inter + 1e-9) < thr]
    return keep


class Detector:
    def __init__(self, session):
        self.s = session
        self.names = ast.literal_eval(session.get_modelmeta().custom_metadata_map["names"])
        self.names = {k: OURS.get(v, v) for k, v in self.names.items()}
        self.inp = session.get_inputs()[0]
        self.ih, self.iw = self.inp.shape[2:]
        self.crop = (self.iw, self.ih) == (IW, IH)  # Fuzzy's model: its middle crop; ours: the whole window

    def __call__(self, img, conf=0.6):
        h, w = img.shape[:2]
        l, t, r, b = 0, 0, w, h
        if self.crop:
            l, t = round(w * CROP[0] / VW), round(h * CROP[1] / VH)
            r, b = w - round(w * CROP[2] / VW), h - round(h * CROP[3] / VH)
        x = Image.fromarray(np.ascontiguousarray(img[t:b, l:r, :3]).astype("uint8")).resize((self.iw, self.ih),
                                                                                           Image.BILINEAR)
        with GPU:
            out = self.s.run(None, {self.inp.name: (np.asarray(x, np.float32) / 255).transpose(2, 0, 1)[None]})[0][0]
        sc, ci = out[4:].max(0), out[4:].argmax(0)  # classic YOLO head: [4 + classes, N]
        m = sc > conf
        if not m.any():
            return []
        cx, cy, bw, bh = out[:4, m]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1)
        sx, sy = (r - l) / self.iw, (b - t) / self.ih
        res = []
        for i in nms(boxes, sc[m]):
            # plain numbers: a wait worked out from 32-bit ones ends at once (time.time() + 0.11 is rounded to 128 s), so the
            # short steps onto a token never moved you (found 2026-12-25)
            x1, y1, x2, y2 = boxes[i].tolist()
            res.append(((l + x1 * sx, t + y1 * sy, l + x2 * sx, t + y2 * sy), self.names[int(ci[m][i])],
                        float(sc[m][i])))
        return res


def load(log):
    """The detector, or None (and a log line saying why). Only with a DirectML GPU: on the CPU one look takes
    ~1.8 s, far too slow to chase anything."""
    try:
        import onnxruntime as ort
    except ImportError:
        log("Zephyr: Duped needs onnxruntime-directml, which only exists for 64-bit Windows on Intel/AMD with Python "
            "3.11-3.14 (pip install onnxruntime-directml); gathering plain Zephyr.")
        return None
    model = next((m for m in MODELS if m.exists()), None)
    if model is None:
        log(f"Zephyr: Duped needs a token model in {MODELS[0].parent}; gathering plain Zephyr.")
        return None
    if "DmlExecutionProvider" not in ort.get_available_providers():
        log("Zephyr: Duped needs a DirectX 12 graphics card for the token model (too slow on the CPU); "
            "gathering plain Zephyr.")
        return None
    try:
        s = ort.InferenceSession(str(model), providers=["DmlExecutionProvider", "CPUExecutionProvider"])
    except Exception as e:
        log(f"Couldn't load the token model ({e}); gathering plain Zephyr.")
        return None
    if "DmlExecutionProvider" not in s.get_providers():
        log("The token model fell back to the CPU (too slow to chase tokens); gathering plain Zephyr.")
        return None
    return Detector(s)


def ring(img, box, lo=0.7, hi=1.05):
    """(black, white, pink) shares of the band around a token's box. A duped token has a black-and-white ring
    (half each). Standing under it flips one half, then the other (so for a moment the whole ring is one colour),
    and it turns pink when collected (owner, 2026-12-10)."""
    x1, y1, x2, y2 = box
    cx, cy, rx, ry = (x1 + x2) / 2, (y1 + y2) / 2, (x2 - x1) / 2, (y2 - y1) / 2
    X0, Y0 = max(0, int(cx - rx * hi)), max(0, int(cy - ry * hi))
    a = img[Y0:int(cy + ry * hi) + 1, X0:int(cx + rx * hi) + 1, :3].astype(np.int16)
    if a.size == 0 or rx < 4 or ry < 4:
        return 0.0, 0.0, 0.0
    yy, xx = np.mgrid[Y0:Y0 + a.shape[0], X0:X0 + a.shape[1]]
    d = np.hypot((xx - cx) / rx, (yy - cy) / ry)
    band = a[(d >= lo) & (d <= hi)]
    if not len(band):
        return 0.0, 0.0, 0.0
    r, g, b = band[:, 0], band[:, 1], band[:, 2]
    return (float((band.max(1) < 60).mean()), float((band.min(1) > 200).mean()),
            float(((r > 200) & (b > 150) & (g < 140)).mean()))


if __name__ == "__main__":  # self-check: ring() tells a black/white ring from a pink one and from plain ground
    img = np.full((200, 200, 3), (60, 140, 60), np.uint8)
    yy, xx = np.mgrid[:200, :200]
    band = (np.hypot(xx - 100, yy - 100) > 36) & (np.hypot(xx - 100, yy - 100) < 42)
    img[band & (xx < 100)] = (10, 10, 10)
    img[band & (xx >= 100)] = (250, 250, 250)
    k, w, p = ring(img, (60, 60, 140, 140), 0.85, 1.1)
    assert k > 0.2 and w > 0.2 and p == 0, (k, w, p)
    img[band] = (255, 105, 200)
    assert ring(img, (60, 60, 140, 140), 0.85, 1.1)[2] > 0.4
    assert max(ring(np.full((200, 200, 3), (60, 140, 60), np.uint8), (60, 60, 140, 140))) == 0
    print("tokens self-check ok")
