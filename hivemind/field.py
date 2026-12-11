"""Field model: which parts of the look-down view are Pine Tree's field and which are trees in front of it
(tools/label/train_field.py, trained on the owner's outlines; Ultralytics YOLO11n-seg start, AGPL-3.0).
models/field_hivemind.onnx, run with onnxruntime + DirectML.

    fm = load(log)                 # None if it can't run here (then the colour checks are used)
    lab = fm(img_rgb)              -> label map at 1/4 of the 1024x544 input: 0 outside, 1 field, 2 tree
    share(lab, box, w, h)          -> (outside, field, tree) shares inside a client-pixel box
    at(lab, x, y, w, h)            -> label at client pixel (x, y)"""
from pathlib import Path

import numpy as np
from PIL import Image

from . import tokens

MODEL = Path(__file__).resolve().parent.parent / "models" / "field_hivemind.onnx"


class FieldModel:
    def __init__(self, session):
        self.s = session
        self.inp = session.get_inputs()[0]
        self.ih, self.iw = self.inp.shape[2:]

    def __call__(self, img, conf=0.3):
        x = Image.fromarray(np.ascontiguousarray(img[..., :3]).astype("uint8")).resize((self.iw, self.ih),
                                                                                       Image.BILINEAR)
        with tokens.GPU:
            out, protos = self.s.run(None, {self.inp.name: (np.asarray(x, np.float32) / 255).transpose(2, 0, 1)[None]})
        out, protos = out[0], protos[0]  # [4 + kinds + 32, N], [32, h/4, w/4]
        nk = out.shape[0] - 4 - len(protos)
        ph, pw = protos.shape[1:]
        lab = np.zeros((ph, pw), np.uint8)
        sc, ci = out[4:4 + nk].max(0), out[4:4 + nk].argmax(0)
        yy, xx = np.mgrid[:ph, :pw]
        for kind in range(nk):  # field first, then trees painted over it (a tree in front hides the field)
            m = (sc > conf) & (ci == kind)
            if not m.any():
                continue
            cx, cy, bw, bh = out[:4, m]
            boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1) * (pw / self.iw)
            keep = tokens.nms(boxes, sc[m])
            coef = out[4 + nk:, m][:, keep].T
            masks = (coef @ protos.reshape(len(protos), -1)).reshape(-1, ph, pw) > 0  # sigmoid > 0.5
            for k, b in zip(range(len(keep)), boxes[keep]):
                inside = (xx >= b[0]) & (xx <= b[2]) & (yy >= b[1]) & (yy <= b[3])
                lab[masks[k] & inside] = kind + 1
        return lab


def share(lab, box, w, h):
    """(outside, field, tree) shares of the label map inside client box (x1, y1, x2, y2)."""
    ph, pw = lab.shape
    x1, y1, x2, y2 = box
    part = lab[int(y1 * ph / h):max(int(y1 * ph / h) + 1, int(y2 * ph / h)),
               int(x1 * pw / w):max(int(x1 * pw / w) + 1, int(x2 * pw / w))]
    return tuple(float((part == k).mean()) for k in (0, 1, 2))


def at(lab, x, y, w, h):
    ph, pw = lab.shape
    return int(lab[min(ph - 1, max(0, int(y * ph / h))), min(pw - 1, max(0, int(x * pw / w)))])


def load(log):
    """The field model, or None (logged why). DirectML only: on the CPU it's too slow to run while walking."""
    if not MODEL.exists():
        return None
    try:
        import onnxruntime as ort
        s = ort.InferenceSession(str(MODEL), providers=["DmlExecutionProvider", "CPUExecutionProvider"])
    except Exception as e:
        log(f"Couldn't load the field model ({e}); using the colour checks.")
        return None
    if "DmlExecutionProvider" not in s.get_providers():
        log("The field model would run on the CPU (too slow); using the colour checks.")
        return None
    return FieldModel(s)


if __name__ == "__main__":  # self-check: share() and at() on a made-up label map
    lab = np.zeros((10, 20), np.uint8)
    lab[5:, :10] = 1
    lab[5:, 10:] = 2
    assert share(lab, (0, 50, 100, 100), 200, 100) == (0.0, 1.0, 0.0)
    assert at(lab, 150, 80, 200, 100) == 2 and at(lab, 10, 10, 200, 100) == 0
    print("field self-check ok")
