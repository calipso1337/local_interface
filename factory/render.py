"""Монтаж вертикального ролика 1080×1920: вебка сверху, игра снизу, заголовок, субтитры."""
import re
import shutil
import subprocess
from pathlib import Path

from . import config

W, H = config.W, config.H


# ---------- текст ----------
def chunks(segments, max_words=4, max_chars=24):
    """Слова с таймкодами -> короткие строки субтитров."""
    out, cur = [], []
    for s in segments:
        for w in s.get("words") or []:
            word = w["word"].strip()
            if not word:
                continue
            gap = cur and w["start"] - cur[-1]["end"] > 0.6
            long_ = cur and (len(cur) >= max_words or len(" ".join(x["word"] for x in cur)) + len(word) > max_chars)
            if gap or long_:
                out.append(cur)
                cur = []
            cur.append({"start": w["start"], "end": w["end"], "word": word})
        if cur:
            out.append(cur)
            cur = []
    return [{"start": c[0]["start"], "end": max(c[-1]["end"], c[0]["start"] + 0.5),
             "text": " ".join(x["word"] for x in c)} for c in out]


MAT_RE = re.compile(r"бля|пизд|хуй|хуя|хуе|хуё|ху[её]в|еба|ёба|еби|ёб|сук[аи]|нахер|пидор|пидр|залуп|муда|мудак|гандон|шлюх", re.I)


def censor(text: str) -> str:
    """Мат -> первая буква и звёздочки."""
    return re.sub(r"[\w-]+", lambda m: m.group(0)[0].upper() + "*" * (len(m.group(0)) - 1)
                  if MAT_RE.search(m.group(0)) else m.group(0), text)


def even_chunks(segments, max_words=4):
    """Для перевода: таймкодов слов нет — делим фразу равномерно по её времени."""
    out = []
    for s in segments:
        words = s["text"].split()
        if not words:
            continue
        parts = [words[i:i + max_words] for i in range(0, len(words), max_words)]
        d = (s["end"] - s["start"]) / len(parts)
        for i, p in enumerate(parts):
            out.append({"start": s["start"] + i * d, "end": s["start"] + (i + 1) * d, "text": " ".join(p)})
    return out


_tr = None


def translate_en_ru(texts: list[str]) -> list[str]:
    """Английская речь -> короткий разговорный русский (Helsinki-NLP/opus-mt-en-ru)."""
    global _tr
    if _tr is None:
        from transformers import MarianMTModel, MarianTokenizer
        name = "Helsinki-NLP/opus-mt-en-ru"
        _tr = (MarianTokenizer.from_pretrained(name), MarianMTModel.from_pretrained(name))
    tok, model = _tr
    res = []
    for t in texts:
        if not t.strip():
            res.append("")
            continue
        b = tok([t], return_tensors="pt", truncation=True)
        o = model.generate(**b, max_new_tokens=128, num_beams=4)
        r = tok.decode(o[0], skip_special_tokens=True)
        res.append(casual(r))
    return res


def casual(s: str) -> str:
    """Убираем книжность: точки в конце, «Вы» -> «ты» в простых случаях."""
    s = s.strip().rstrip(".")
    for a, b in (("Вы ", "Ты "), (" вы ", " ты "), ("Вам ", "Тебе "), (" вам ", " тебе "),
                 ("Ваш", "Твой"), ("Пожалуйста", "Плиз"), ("Что происходит", "Чё происходит"),
                 ("Что ", "Чё "), ("О боже мой", "Боже"), ("Святое дерьмо", "Охренеть")):
        s = s.replace(a, b)
    return s


def make_title(text: str, clip_title: str | None = None) -> str:
    """Заголовок до 6 слов, капсом."""
    src = clip_title if clip_title and len(re.sub(r"\W", "", clip_title)) >= 3 else text
    words = re.findall(r"[\w!?'’-]+", src)
    words = [w for w in words if not re.fullmatch(r"(э+|м+|ну|ааа+|а|короче|типа)", w.lower())
             and not re.search(r"бля|пизд|хуй|хуя|хуе|ху[её]в|еба|ёба|еби|ёб|сук[аи]|нахер", w.lower())]
    return " ".join(words[:6]).upper() or "ЖЕСТЬ НА СТРИМЕ"


def best_line(segments) -> str:
    """Самая «яркая» короткая фраза момента (целое предложение 2–6 слов) — для заголовка."""
    from .moments import SIG_RE, hits
    sents = []
    for seg in segments:
        sents += [x.strip() for x in re.split(r"(?<=[.!?…])\s+", seg["text"]) if x.strip()]
    best, bs = "", -99.0
    for t in sents:
        n = len(re.findall(r"\w+", t))
        if n < 2:
            continue
        sc = sum(hits(t, SIG_RE).values()) * 2 + 2 * t.endswith("!") + 1.5 * t.endswith("?")
        sc -= 0 if n <= 6 else (n - 6) * 0.7  # длинные хуже: обрежутся
        if sc > bs:
            best, bs = t, sc
    return best


# ---------- ASS-субтитры ----------
def ass_time(t):
    t = max(0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def esc(s):
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(path: Path, title: str, subs, dur: float, title_y: int, sub_y: int, pops=()):
    f = config.FONT_NAME
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{f},{config.TITLE_SIZE},&H0000F0FF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,9,3,5,60,60,0,1
Style: Sub,{f},{config.SUB_SIZE},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,7,2,5,70,70,0,1
Style: Pop,{f},{int(config.TITLE_SIZE * 1.35)},&H00FFFFFF,&H000000FF,&H002020E0,&H80000000,1,0,0,0,100,100,0,0,1,11,4,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [f"Dialogue: 1,{ass_time(0)},{ass_time(dur)},Title,,0,0,0,,"
             f"{{\\pos({W // 2},{title_y})\\fad(150,0)}}{esc(title)}"]
    for s in subs:
        if s["end"] <= 0 or s["start"] >= dur:
            continue
        if config.CENSOR:
            s = dict(s, text=censor(s["text"]))
        lines.append(f"Dialogue: 0,{ass_time(s['start'])},{ass_time(min(dur, s['end']))},Sub,,0,0,0,,"
                     f"{{\\pos({W // 2},{sub_y})\\fscx105\\fscy105\\t(0,90,\\fscx100\\fscy100)}}{esc(s['text'])}")
    pop_y = title_y + 190 if title_y < H // 2 else title_y - 220
    for t, text in pops:  # «наклейки»-реакции: вылетают с отскоком на ~1.2 с
        if 0 <= t < dur:
            lines.append(f"Dialogue: 2,{ass_time(t)},{ass_time(min(dur, t + 1.2))},Pop,,0,0,0,,"
                         f"{{\\pos({W // 2},{pop_y})\\frz-5\\fscx30\\fscy30\\t(0,110,\\fscx118\\fscy118)"
                         f"\\t(110,220,\\fscx100\\fscy100)\\fad(0,150)}}{esc(text.upper())}")
    path.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


# ---------- видео ----------
def banner_blur(rects, src_w: int, src_h: int) -> str:
    """Цепочка фильтров: каждое место баннера сильно размывается (пикселизация + размытие), выход — [src].
    rects: [x, y, w, h] (доли кадра, всё время) или {"rect": [...], "t": [от, до]} (только в эти секунды)."""
    ev = lambda v: max(2, int(v) // 2 * 2)
    parts, cur = [], "0:v"
    for i, item in enumerate(rects):
        (x, y, w, h), when = (item["rect"], item.get("t")) if isinstance(item, dict) else (item, None)
        X, Y = ev(x * src_w), ev(y * src_h)
        Wd, Hd = ev(min(w * src_w, src_w - X)), ev(min(h * src_h, src_h - Y))
        r = max(1, min(Wd, Hd) // 4 - 1)  # у цвета (yuv420) радиус вдвое меньше
        en = f":enable='between(t,{when[0]:.2f},{when[1]:.2f})'" if when else ""
        parts.append(f"[{cur}]split=2[bm{i}][bc{i}];"
                     f"[bc{i}]crop={Wd}:{Hd}:{X}:{Y},scale={max(2, Wd // 24)}:{max(2, Hd // 24)}:flags=area,"
                     f"scale={Wd}:{Hd}:flags=bilinear,boxblur={min(r, 30)}:3[bb{i}];"
                     f"[bm{i}][bb{i}]overlay={X}:{Y}{en}[bo{i}];")
        cur = f"bo{i}"
    return "".join(parts).rsplit(f"[{cur}];", 1)[0] + "[src];"


def find_logos(src: Path, start: float, dur: float, templates, src_w: int, src_h: int,
               fps: float = 4, thr: float = 0.62) -> list[dict]:
    """Ищет логотипы-образцы (templates/*.png, сняты с кадра 1080p) в каждом 1/fps с ролика.
    Возвращает места для banner_blur с временем: {"rect": [...], "t": [от, до]} (секунды от начала ролика)."""
    import cv2
    import numpy as np
    k = 0.5                                     # ищем на половинном размере — быстрее
    fw, fh = int(src_w * k) // 2 * 2, int(src_h * k) // 2 * 2
    tpls = []
    for t in templates:
        im = cv2.imread(str(config.ROOT / t))
        if im is not None:
            sc = k * src_h / 1080
            tpls.append(cv2.resize(im, (max(4, int(im.shape[1] * sc)), max(4, int(im.shape[0] * sc))),
                                   interpolation=cv2.INTER_AREA))
    if not tpls:
        return []
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                          "-i", str(src), "-vf", f"fps={fps},scale={fw}:{fh}", "-f", "rawvideo",
                          "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
    n = len(raw) // (fw * fh * 3)
    frames = np.frombuffer(raw[:n * fw * fh * 3], np.uint8).reshape(n, fh, fw, 3)
    hits = []                                   # (время, x, y, w, h) в пикселях половинного кадра
    for i, fr in enumerate(frames):
        for tp in tpls:
            res = cv2.matchTemplate(fr, tp, cv2.TM_CCOEFF_NORMED)
            _, mx, _, (x, y) = cv2.minMaxLoc(res)
            if mx >= thr:
                hits.append((i / fps, x, y, tp.shape[1], tp.shape[0]))
    out = []
    for t, x, y, w, h in hits:                  # склеиваем (паузы до 6 с — логотип мигает) соседние попадания в одном месте
        g = out[-1] if out else None
        if g and t - g["_t1"] <= 6 and abs(x - g["_x"]) < 25 and abs(y - g["_y"]) < 25:
            g["_t1"] = t
            continue
        out.append({"_t0": t, "_t1": t, "_x": x, "_y": y, "_w": w, "_h": h})
    res = []
    for g in out:
        px, py = g["_w"] * 0.15, g["_h"] * 0.6   # запас вокруг логотипа
        res.append({"rect": [(g["_x"] - px) / fw, (g["_y"] - py) / fh, (g["_w"] + 2 * px) / fw, (g["_h"] + 2 * py) / fh],
                    "t": [max(0, g["_t0"] - 1.5), g["_t1"] + 1.5]})  # логотип въезжает/уезжает анимацией
    return res


def layout_vf(mode: str, cam, face, src_w: int, src_h: int):
    """Фильтры раскладки 1080×1920 (вход [0:v], без [v] в конце) и высоты заголовка/субтитров."""
    ev = lambda v: int(v) // 2 * 2
    if mode == "split" and cam:
        cx, cy, cw, ch = cam[0] * src_w, cam[1] * src_h, cam[2] * src_w, cam[3] * src_h
        ins = 0.025  # подрезаем края вебки: там бывает рамка оверлея
        cx, cy, cw, ch = cx + cw * ins, cy + ch * ins, cw * (1 - 2 * ins), ch * (1 - 2 * ins)
        top_h = ev(min(960, max(640, W * ch / cw)))
        bot_h = H - top_h
        gw = min(src_w, src_h * W / bot_h)
        gx = (src_w - gw) / 2           # игра — из центра, но в обход вебки
        cam_l, cam_r = cam[0] * src_w, (cam[0] + cam[2]) * src_w
        if cam_r > gx and cam_l < gx + gw:
            if (cam_l + cam_r) / 2 < src_w / 2:
                gx = min(cam_r, src_w - gw)
            else:
                gx = max(0, cam_l - gw)
        vf = (f"[0:v]split=2[a][b];"
              f"[a]crop={ev(cw)}:{ev(ch)}:{ev(cx)}:{ev(cy)},scale={W}:{top_h}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={W}:{top_h},unsharp=5:5:0.6:5:5:0,setsar=1[top];"
              f"[b]crop={ev(gw)}:{ev(src_h)}:{ev(gx)}:0,scale={W}:{bot_h}:flags=lanczos,setsar=1[bot];"
              f"[top][bot]vstack=2,fps={config.FPS}")
        title_y, sub_y = top_h, top_h + int(bot_h * 0.62)
    elif mode == "camonly" and cam:  # игры нет, вебка маленькая: крупно по центру, фон — она же размытая
        cx, cy, cw, ch = cam[0] * src_w, cam[1] * src_h, cam[2] * src_w, cam[3] * src_h
        fg_h = ev(W * ch / cw)
        vf = (f"[0:v]crop={ev(cw)}:{ev(ch)}:{ev(cx)}:{ev(cy)},split=2[c1][c2];"
              f"[c1]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,"
              f"eq=brightness=-0.08,setsar=1[bg];"
              f"[c2]scale={W}:{fg_h}:flags=lanczos,unsharp=5:5:0.6:5:5:0,setsar=1[fg];"
              f"[bg][fg]overlay=0:(H-h)/2,fps={config.FPS}")
        title_y, sub_y = (H - fg_h) // 2 - 110, (H + fg_h) // 2 + 150
    else:  # вебка на весь кадр: 9:16 вокруг лица
        cw = src_h * 9 / 16
        fxc = (face[0] + face[2] / 2) * src_w if face else src_w / 2
        x = min(max(0, fxc - cw / 2), src_w - cw)
        vf = (f"[0:v]crop={ev(cw)}:{ev(src_h)}:{ev(x)}:0,scale={W}:{H}:flags=lanczos,unsharp=5:5:0.6:5:5:0,setsar=1,fps={config.FPS}")
        title_y, sub_y = 330, int(H * 0.72)
    return vf, title_y, sub_y


def speech_keeps(segments, src: Path, start: float, dur: float, min_gap=0.8, pad=0.25):
    """Куски ролика без «мёртвых» пауз: между словами тишина дольше min_gap вырезается
    (только если там действительно тихо — крик, смех и звуки игры остаются). Секунды от начала ролика."""
    import numpy as np
    words = sorted((w["start"], w["end"]) for s in segments for w in s.get("words") or [])
    if len(words) < 3:
        return [(0.0, dur)]
    sr, win = 8000, 0.05
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                          "-i", str(src), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw[:len(raw) // 2 * 2], np.int16).astype(np.float32)
    n = int(sr * win)
    if len(a) < n * 10:
        return [(0.0, dur)]
    rms = np.sqrt((a[:len(a) // n * n].reshape(-1, n) ** 2).mean(1))
    def at(t0, t1):
        i0 = min(len(rms) - 1, max(0, int(t0 / win)))
        return rms[i0:max(i0 + 1, min(len(rms), int(t1 / win)))]
    speech = float(np.median(np.concatenate([at(s0, s1) for s0, s1 in words]))) or 1.0
    gaps = [(0.0, words[0][0])] + [(words[i][1], words[i + 1][0]) for i in range(len(words) - 1)] + [(words[-1][1], dur)]
    cuts = []
    for g0, g1 in gaps:
        if g1 - g0 < min_gap:
            continue
        c0 = g0 + (0.0 if g0 <= 0.01 else pad)
        c1 = g1 - (0.0 if g1 >= dur - 0.01 else pad)
        if c1 - c0 >= 0.35 and float(at(c0, c1).max()) < 0.4 * speech:
            cuts.append((c0, c1))
    keeps, t = [], 0.0
    for c0, c1 in cuts:
        if c0 - t >= 0.3:
            keeps.append((t, c0))
        t = c1
    if dur - t >= 0.3:
        keeps.append((t, dur))
    return keeps or [(0.0, dur)]


def remap(t: float, segs) -> list[float]:
    """Время исходного ролика -> где оно в смонтированном (может быть и в тизере, и в основной части)."""
    out, o = [], 0.0
    for a, b in segs:
        if a <= t < b:
            out.append(o + t - a)
        o += b - a
    return out


def remap_subs(subs, segs):
    res, o = [], 0.0
    for a, b in segs:
        for s in subs:
            s0, s1 = max(a, s["start"]), min(b, s["end"])
            if s1 - s0 >= 0.15:
                res.append(dict(s, start=o + s0 - a, end=o + s1 - a))
        o += b - a
    return sorted(res, key=lambda x: x["start"])


def render(src: Path, start: float, dur: float, mode: str, cam, face, src_w: int, src_h: int,
           title: str, subs, out: Path, blur=None, logos=None, cover_t=None,
           segments=None, hook=None, pops=None, cuts=True) -> float:
    """Возвращает длину готового ролика.
    segments — слова с таймкодами (для вырезания пауз), hook — [от, до] самый яркий кусок, он показывается
    в начале как тизер; pops — [[секунда, "ТЕКСТ"], ...] надписи-реакции с наездом камеры. Всё — секунды от начала ролика."""
    """cam/face — доли кадра. mode: split (вебка+игра) или fullcam.
    blur — места рекламных баннеров канала (доли кадра [x, y, w, h]), замазываются до любой обрезки."""
    vf, title_y, sub_y = layout_vf(mode, cam, face, src_w, src_h)
    blur = list(blur or [])
    if logos:
        found = find_logos(src, start, dur, logos, src_w, src_h)
        if found:
            print(f"      логотипы замазаны: {[(round(f['t'][0], 1), round(f['t'][1], 1)) for f in found]}", flush=True)
        blur += found
    pre = banner_blur(blur, src_w, src_h) if blur else "[0:v]null[src];"
    keeps = speech_keeps(segments, src, start, dur) if (cuts and segments) else [(0.0, dur)]
    segs = list(keeps)
    if hook and hook[1] - hook[0] >= 0.8:
        segs = [(max(0.0, hook[0]), min(dur, hook[1]))] + segs
    total = sum(b - a for a, b in segs)
    if len(segs) > 1:
        print(f"      монтаж: {dur:.1f} с -> {total:.1f} с, кусков {len(segs)}"
              f"{', тизер в начале' if hook else ''}", flush=True)
    n = len(segs)
    cv = f"[src]split={n}" + "".join(f"[s{i}]" for i in range(n)) + ";"
    ca = "[0:a]aresample=48000,asplit=" + str(n) + "".join(f"[r{i}]" for i in range(n)) + ";"
    for i, (a, b) in enumerate(segs):
        cv += f"[s{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[t{i}];"
        ca += (f"[r{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
               f"afade=t=in:d=0.03,afade=t=out:st={max(0, b - a - 0.04):.3f}:d=0.04[u{i}];")
    cv += "".join(f"[t{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[cat];"
    ca += "".join(f"[u{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[acat];"
    vf = pre + cv + vf.replace("[0:v]", "[cat]", 1)
    pops2 = []
    for t, txt in pops or []:  # время в основной части (если попало в вырезанную паузу — на следующий кусок)
        r = remap(float(t), segs)
        if not r:
            o = 0.0
            for i, (sa, sb) in enumerate(segs):
                if sa >= float(t) and not (hook and i == 0):
                    r = [o]
                    break
                o += sb - sa
        if r:
            pops2.append((r[-1], txt))
    zs = [nt for nt, _ in pops2]
    if zs:  # наезд камеры на 0.9 с в момент надписи
        z = "+".join(f"between(t,{t0:.2f},{t0 + 0.9:.2f})" for t0 in zs)
        vf += (f",scale=w='trunc({W}*(1+0.12*min(1,{z}))/2)*2':h='trunc({H}*(1+0.12*min(1,{z}))/2)*2'"
               f":eval=frame:flags=bicubic,crop={W}:{H}")
    ass = out.with_suffix(".ass")
    write_ass(ass, title, remap_subs(subs, segs), total, title_y, sub_y, pops2)
    vf += f",ass={ass}:fontsdir={config.FONTS}[v]"
    af = (ca + f"[acat]loudnorm=I=-14:TP=-1.5:LRA=11,"
          f"afade=t=in:st=0:d=0.2,afade=t=out:st={max(0, total - 0.7):.2f}:d=0.7[a]")
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
           "-i", str(src), "-filter_complex", vf + ";" + af, "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-maxrate", "16M", "-bufsize", "32M",
           "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p",
           "-r", str(config.FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    ass.unlink(missing_ok=True)
    try:
        make_cover(src, start, dur, mode, cam, face, blur, src_w, src_h, title,
                   out.with_name(out.stem + "_cover.jpg"), cover_t)
    except Exception as e:  # обложка не должна ломать ролик
        print(f"      обложка не получилась: {e}", flush=True)
    return total


# ---------- обложка ----------
def pick_cover_time(src: Path, start: float, dur: float, tmp: Path) -> float:
    """Самый «яркий» кадр: громкие места (крик/смех) с чётким лицом в кадре. Секунды от начала ролика."""
    import cv2
    import numpy as np
    from . import layout
    sr, win = 8000, 0.25
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                          "-i", str(src), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw[:len(raw) // 2 * 2], np.int16).astype(np.float32)
    n = int(sr * win)
    rms = np.sqrt((a[:len(a) // n * n].reshape(-1, n) ** 2).mean(1)) if len(a) >= n else np.zeros(1)
    order = np.argsort(-rms)
    cands = []
    for i in order:                      # до 8 громких мест, не ближе 1 с, не в первые/последние 0.8 с
        t = (i + 0.5) * win
        if 0.8 <= t <= dur - 0.8 and all(abs(t - c) >= 1.0 for c in cands):
            cands.append(t)
        if len(cands) >= 8:
            break
    cands += [dur * k for k in (0.3, 0.5, 0.7)]
    top = float(rms.max()) or 1.0
    best, bs = dur * 0.4, -1.0
    for k, t in enumerate(cands):
        img = layout.frame_at(src, start + t, tmp / f"cov{k}.png")
        if img is None:
            continue
        loud = float(rms[min(len(rms) - 1, int(t / win))]) / top
        fs = layout.faces(img)
        if fs:
            x, y, w, h = [int(v) for v in fs[0][:4]]
            roi = img[max(0, y):y + h, max(0, x):x + w]
            sharp = cv2.Laplacian(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var() if roi.size else 0
            sc = (0.5 + loud) * 2 * min(1.0, sharp / 120)
        else:
            sc = (0.5 + loud) * 0.6
        if sc > bs:
            best, bs = t, sc
    return best


def make_cover(src: Path, start: float, dur: float, mode: str, cam, face, blur, src_w: int, src_h: int,
               title: str, out: Path, cover_t=None):
    """Обложка 1080×1920 (jpg): лучший кадр, на нём крупно лицо стримера (игру не показываем),
    + крупный заголовок без субтитров. Вебка во весь экран (большое лицо) — кадр 9:16 вокруг лица,
    маленькая вебка — она крупно по центру на размытом фоне. Заголовок — в средней части
    (сетка профиля TikTok показывает центр обложки 3:4)."""
    tmp = out.parent / (out.stem + "_tmp")
    tmp.mkdir(exist_ok=True)
    try:
        t = float(cover_t) if cover_t is not None else pick_cover_time(src, start, dur, tmp)
        t = min(max(0.0, t), max(0.0, dur - 0.1))
        from . import layout
        img = layout.frame_at(src, start + t, tmp / "cover_src.png")
        fs = layout.faces(img) if img is not None else []
        ev = lambda v: int(v) // 2 * 2
        if fs and fs[0][2] / src_w >= 0.05:      # лицо крупное (вебка во весь экран) — 9:16 крупным планом
            fx, fy, fw, fh = [float(v) for v in fs[0][:4]]
            ch = src_h * 0.84
            cw = ch * 9 / 16
            x = min(max(0, fx + fw / 2 - cw / 2), src_w - cw)
            y = min(max(0, fy + fh / 2 - ch * 0.42), src_h - ch)
            base_vf = (f"[0:v]crop={ev(cw)}:{ev(ch)}:{ev(x)}:{ev(y)},scale={W}:{H}:flags=lanczos,"
                       f"unsharp=5:5:0.8:5:5:0,setsar=1")
            mode, title_y = "fullcam", int(H * 0.66)
        elif cam:                                # маленькая вебка — крупно по центру, вокруг найденного лица
            cw_, ch_ = cam[2], cam[3]
            if fs:
                fx, fy, fw, fh = [float(v) for v in fs[0][:4]]
                cx = (fx + fw / 2) / src_w - 0.40 * cw_
                cy = (fy + fh / 2) / src_h - 0.48 * ch_
                cam = [min(max(0, cx), 1 - cw_), min(max(0, cy), 1 - ch_), cw_, ch_]
            mode = "camonly"
            base_vf, title_y, _ = layout_vf(mode, cam, face, src_w, src_h)
        else:
            mode = "fullcam"
            base_vf, title_y, _ = layout_vf(mode, cam, face, src_w, src_h)
            title_y = int(H * 0.66)
        bl = []                          # логотипы с временем: берём те, что видны в этот момент
        for b in blur or []:
            if isinstance(b, dict):
                if b["t"][0] <= t <= b["t"][1]:
                    bl.append(b["rect"])
            else:
                bl.append(b)
        vf = base_vf
        if bl:
            vf = banner_blur(bl, src_w, src_h) + vf.replace("[0:v]", "[src]", 1)
        y = title_y
        y = min(max(y, 420), H - 480)
        ass = tmp / "cover.ass"
        size = int(config.TITLE_SIZE * 1.55)
        ass.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cover,{config.FONT_NAME},{size},&H0000F0FF,&H000000FF,&H00000000,&HA0000000,1,0,0,0,100,100,0,0,1,14,8,5,50,50,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:10.00,Cover,,0,0,0,,{{\\pos({W // 2},{y})\\frz-2}}{esc(title)}
""", encoding="utf-8")
        vf += f",eq=saturation=1.12:contrast=1.05,ass={ass}:fontsdir={config.FONTS}[v]"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{start + t:.3f}", "-i", str(src),
                        "-filter_complex", vf, "-map", "[v]", "-frames:v", "1", "-q:v", "2", str(out)], check=True)
        print(f"      обложка: кадр {t:.1f} с -> {out.name}", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probe(path: Path) -> tuple[int, int]:
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    w, h = p.stdout.strip().split("\n")[0].split(",")[:2]
    return int(w), int(h)
