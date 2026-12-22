"""Рамка вебки. Стример = лицо, которое повторяется на разных кадрах в одном месте.
Рамка вокруг него (16:9, края уточняются по прямым линиям) сохраняется в layout.json;
для каждого момента то же лицо ищется заново — вебка может переезжать по экрану."""
import json
import subprocess
from datetime import date
from pathlib import Path

import cv2
import numpy as np

from . import config

_casc = None
BIG = 0.13  # лицо шире 13% кадра — это уже «вебка на весь экран» / чужое видео


def frame_at(media: Path, t: float, out: Path) -> np.ndarray | None:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{max(0, t):.2f}", "-i",
                    str(media), "-frames:v", "1", str(out)], check=False)
    return cv2.imread(str(out)) if out.exists() else None


def faces(img: np.ndarray):
    """Лица (x, y, w, h), крупные первыми. Нейросеть YuNet (models/), запасной вариант — Haar."""
    global _casc
    H, W = img.shape[:2]
    model = config.ROOT / "models" / "face_detection_yunet_2023mar.onnx"
    if model.exists():
        if _casc is None:
            _casc = cv2.FaceDetectorYN.create(str(model), "", (W, H), 0.75)
        _casc.setInputSize((W, H))
        _, f = _casc.detect(img)
        found = [tuple(int(v) for v in r[:4]) for r in (f if f is not None else [])]
    else:
        if _casc is None:
            _casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        g = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        found = [tuple(int(v) for v in f) for f in _casc.detectMultiScale(g, 1.08, 5, minSize=(28, 28))]
    found = [(max(0, x), max(0, y), w, h) for x, y, w, h in found]
    return sorted(found, key=lambda f: -f[2] * f[3])


def _snap(profile: np.ndarray, guess: float, rad: float, n: int, thr: float = 7.0) -> int:
    """Уточняет край: сильная прямая линия рядом с догадкой; у края кадра — прилипает к нему."""
    if guess < rad * 0.9:
        return 0
    if guess > n - rad * 0.9:
        return n
    lo, hi = int(max(1, guess - rad)), int(min(n - 1, guess + rad))
    seg = profile[lo:hi]
    if len(seg) and seg.max() > thr:
        return lo + int(np.argmax(seg)) + 1
    return int(round(guess))


def cam_from_face(img: np.ndarray, face, rel=None) -> list[int]:
    """Рамка вокруг лица. rel — пропорции рамки канала из layout.json (тогда края почти не двигаем)."""
    H, W = img.shape[:2]
    fx, fy, fw, fh = face
    rel = rel or {"w": 6.5, "ar": 16 / 9, "cx": 0.42, "cy": 0.55}
    cw = rel["w"] * fw
    ch = cw / rel["ar"]
    x0 = fx + fw / 2 - rel["cx"] * cw
    y0 = fy + fh / 2 - rel["cy"] * ch
    x1, y1 = x0 + cw, y0 + ch
    g = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32), (3, 3), 0)
    dx = np.abs(np.diff(g, axis=1))
    dy = np.abs(np.diff(g, axis=0))
    rows = slice(int(max(0, y0)), int(min(H, y1)))
    cols = slice(int(max(0, x0)), int(min(W, x1)))
    colp = np.median(dx[rows], axis=0)
    rowp = np.median(dy[:, cols], axis=1)
    r = (0.6 if rel else 1.3) * fw
    X0, X1 = _snap(colp, x0, r, W), _snap(colp, x1, r, W)
    Y0, Y1 = _snap(rowp, y0, r, H), _snap(rowp, y1, r, H)
    if not (X0 <= fx and X1 >= fx + fw and Y0 <= fy and Y1 >= fy + fh) \
            or (X1 - X0) < 3 * fw or (Y1 - Y0) < 2 * fh:
        X0, X1 = int(max(0, x0)), int(min(W, x1))
        Y0, Y1 = int(max(0, y0)), int(min(H, y1))
    return [X0, Y0, X1 - X0, Y1 - Y0]


def norm(b, W, H):
    return [round(b[0] / W, 4), round(b[1] / H, 4), round(b[2] / W, 4), round(b[3] / H, 4)]


def streamer_face(frames, hint=None):
    """(номер кадра, лицо) стримера или None. hint — сохранённое лицо канала (доли кадра)."""
    ok = [im for im in frames if im is not None]
    if not ok:
        return None
    H, W = ok[0].shape[:2]
    cand = [(i, f) for i, im in enumerate(frames) if im is not None for f in faces(im)]
    best, bs = None, -99
    for i, f in cand:
        if f[2] > BIG * W:
            continue
        same = {j for j, g in cand if abs(g[0] - f[0]) < 0.6 * f[2] and abs(g[1] - f[1]) < 0.6 * f[3]
                and 0.7 < g[2] / f[2] < 1.4}
        sc = len(same)
        if hint:
            ratio = (f[2] / W) / hint[2]
            if not 0.7 < ratio < 1.4:
                continue  # стример на вебке всегда примерно одного размера
            near = abs(f[0] / W - hint[0]) < 0.05 and abs(f[1] / H - hint[1]) < 0.08
            sc += 2 - 5 * abs(np.log(ratio)) + (1 if near else 0)
        if min(f[0], W - f[0] - f[2]) < 0.25 * W:  # вебки обычно у края
            sc += 0.5
        if sc > bs:
            best, bs = (i, f), sc
    if best is None or bs < 2:
        return None
    return best


def detect(frames, hint=None, rel=None) -> dict:
    ok = [im for im in frames if im is not None]
    if not ok:
        return {"mode": "split", "cam": None, "face": None}
    H, W = ok[0].shape[:2]
    sf = streamer_face(frames, hint)
    if sf is None:
        return {"mode": "split", "cam": None, "face": None}
    i, f = sf
    return {"mode": "split", "cam": norm(cam_from_face(frames[i], f, rel), W, H), "face": norm(f, W, H)}


def big_face(frames):
    ok = [im for im in frames if im is not None]
    for im in ok:
        for f in faces(im):
            if f[2] > BIG * im.shape[1]:
                return norm(f, im.shape[1], im.shape[0])
    return None


def game_is_blank(frames, cam) -> bool:
    """Центр кадра без деталей и без движения (пустой/размытый экран, заставка) — игры нет.
    Тёмная игра тоже бывает без деталей (хоррор, смаз от движения), но картинка в ней меняется."""
    vals, rois = [], []
    for im in frames:
        if im is None:
            continue
        H, W = im.shape[:2]
        g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        x0, x1 = int(W * 0.3), int(W * 0.7)
        if cam and cam != [0, 0, 1, 1]:  # не смотрим на саму вебку
            cx0, cx1 = cam[0] * W, (cam[0] + cam[2]) * W
            if cx0 < x1 and cx1 > x0:
                x0, x1 = (int(cx1), int(W * 0.85)) if cx0 < W / 2 else (int(W * 0.15), int(cx0))
        roi = g[int(H * 0.15):int(H * 0.85), x0:x1]
        if roi.size:
            vals.append(cv2.Laplacian(roi, cv2.CV_64F).var())
            rois.append(cv2.resize(roi, (160, 90)).astype(np.float32))
    if not vals or float(np.median(vals)) >= 25:
        return False
    motion = max((float(np.abs(a - b).mean()) for a, b in zip(rois, rois[1:])), default=0.0)
    return motion < 3


def load() -> dict:
    return json.loads(config.LAYOUT.read_text()) if config.LAYOUT.exists() else {}


def get_or_detect(channel: str, samples: list[tuple[Path, float]], tmp: Path) -> dict:
    """Рамка канала из layout.json; если нет — ищем и сохраняем."""
    all_ = load()
    if all_.get(channel, {}).get("cam"):
        return all_[channel]
    frames = [frame_at(m, t, tmp / f"layout_{i}.png") for i, (m, t) in enumerate(samples)]
    d = detect(frames)
    if not d["cam"]:
        return d  # стримера не нашли — не запоминаем
    ok = next(im for im in frames if im is not None)
    H, W = ok.shape[:2]
    cx, cy, cw, ch = d["cam"]
    fx, fy, fw, fh = d["face"]
    d["rel"] = {"w": round(cw / fw, 3), "ar": round(cw * W / (ch * H), 3),
                "cx": round((fx + fw / 2 - cx) / cw, 3), "cy": round((fy + fh / 2 - cy) / ch, 3)}
    d["found"] = str(date.today())
    all_[channel] = d
    config.LAYOUT.write_text(json.dumps(all_, ensure_ascii=False, indent=2))
    return d


def moment_layout(frames, lay: dict) -> dict:
    """Рамка для конкретного момента (вебка могла переехать)."""
    if lay.get("face") and lay.get("rel"):
        sf = streamer_face(frames, hint=lay["face"])
        if sf:
            i, f = sf
            H, W = frames[i].shape[:2]
            fx, fy, fw, fh = norm(f, W, H)
            cw, ch = lay["cam"][2], lay["cam"][3]       # размер вебки канала постоянный
            x = fx + fw / 2 - lay["rel"]["cx"] * cw    # меняется только место
            y = fy + fh / 2 - lay["rel"]["cy"] * ch
            m = 0.04                                   # рядом с краем кадра — прилипает к нему
            x = 0 if x < m else (1 - cw if x + cw > 1 - m else x)
            y = 0 if y < m else (1 - ch if y + ch > 1 - m else y)
            cam = [round(x, 4), round(y, 4), cw, ch]
            mode = "camonly" if game_is_blank(frames, cam) else "split"
            return {"mode": mode, "cam": cam, "face": [fx, fy, fw, fh]}
    else:
        d = detect(frames)
        if d["cam"]:
            return d
    bf = big_face(frames)
    if bf:  # маленькой вебки нет, есть крупное лицо — вебка на весь кадр
        return {"mode": "fullcam", "cam": [0, 0, 1, 1], "face": bf}
    if lay.get("cam"):
        return {"mode": "split", "cam": lay["cam"], "face": lay["face"]}
    return {"mode": "fullcam", "cam": [0, 0, 1, 1], "face": None}
