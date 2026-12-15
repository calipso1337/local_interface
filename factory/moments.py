"""Поиск лучших моментов: клипы зрителей + текст + всплески громкости, минус мусор."""
import math
import re

import numpy as np

from . import config
from .audio import STEP

# --- что ищем в тексте (корни слов, нижний регистр) ---
SIGNALS = {
    "смех": [r"ха(ха)+", r"ах(ах)+", r"хе(хе)+", r"\bлол\b", r"\bкек\b", r"\bржу\b", r"угар", r"смешн",
             r"орн?у\b", r"ору\b", r"\bахах", r"\bхаха"],
    "крик/эмоции": [r"бля", r"сука", r"пизд", r"нахуй", r"ебат", r"ёб", r"еба[нл]", r"\bааа+", r"\bо+\s*нет",
                    r"\bнет+\s*нет", r"\bчто\?!", r"\bкак\?", r"\bвау\b", r"охренет", r"офиге", r"жесть",
                    r"\bбоже\b", r"\bгосподи\b", r"\bда ладно\b", r"\bнеее"],
    "спор": [r"\bты чё\b", r"\bты что\b", r"\bв смысле\b", r"\bда нет\b", r"\bне правда\b", r"\bнеправда\b",
             r"\bспорим\b", r"\bты не прав", r"\bда ты\b", r"\bзаткнись\b", r"\bхватит\b", r"\bдоказ"],
    "донат": [r"донат", r"задонат", r"\bрубл", r"спасибо за", r"\bсаб\b", r"подписк", r"\bфоллоу"],
    "оговорка": [r"\bя хотел сказать\b", r"\bто есть\b", r"\bоговор", r"\bой\b", r"\bблин\b",
                 r"\bне то\b", r"\bперепутал"],
}
# --- что выкидываем ---
BAD = {
    "реклама": [r"реклам", r"промокод", r"спонсор", r"интеграц", r"по ссылке", r"ссылка в описании",
                r"скидк", r"казино", r"\bставк", r"букмекер", r"\bбонус", r"\bфрибет", r"регистрир",
                r"переходи", r"\bкупон", r"партн[её]р"],
    "отошёл": [r"\bотош[её]л", r"\bотойду\b", r"\bсейчас вернусь\b", r"\bщас вернусь\b", r"\bперерыв\b",
               r"\bафк\b", r"\bпокурить\b", r"\bв туалет\b"],
    "меню/загрузка": [r"загруз", r"\bменю\b", r"\bлобби\b", r"\bнастройк", r"подключ", r"\bобновлен"],
}
SIG_RE = {k: [re.compile(p) for p in v] for k, v in SIGNALS.items()}
BAD_RE = {k: [re.compile(p) for p in v] for k, v in BAD.items()}
WEIGHT = {"смех": 2.0, "крик/эмоции": 1.2, "спор": 1.5, "донат": 1.3, "оговорка": 0.8}


def hits(text: str, table) -> dict:
    t = text.lower()
    return {k: sum(len(r.findall(t)) for r in rs) for k, rs in table.items() if any(r.search(t) for r in rs)}


def text_in(tr, a, b):
    return " ".join(s["text"] for s in tr if s["end"] > a and s["start"] < b)


def speech_share(tr, a, b):
    tot = sum(max(0, min(b, s["end"]) - max(a, s["start"])) for s in tr)
    return tot / max(1e-6, b - a)


def find(transcript, loud: np.ndarray, clips, length: float) -> list[dict]:
    """Кандидаты моментов, лучшие первыми (с запасом — часть отсеется при монтаже)."""
    n = len(loud)
    # всплески громкости: насколько громче соседних 2 минут
    win = int(120 / STEP)
    pad = np.pad(loud, win // 2, mode="edge")
    base = np.array([np.median(pad[i:i + win]) for i in range(0, n, 20)])
    base = np.repeat(base, 20)[:n]
    k = int(3 / STEP)
    smooth = np.convolve(loud, np.ones(k) / k, mode="same")
    excess = smooth - base  # дБ над фоном

    cands = []
    # a) клипы зрителей
    for c in clips:
        st = float(c["videoOffsetSeconds"])
        cands.append({"kind": "clip", "center": st + c["durationSeconds"] / 2, "start": st,
                      "end": st + c["durationSeconds"], "clip": c,
                      "score": 10 + 3 * math.log10(1 + c["viewCount"]),
                      "why": [f"клип зрителей «{c['title']}» ({c['viewCount']} просм.)"]})
    # b) текст: окна по 30 с с шагом 10 с
    t = config.SKIP_START
    while t + 30 < length:
        txt = text_in(transcript, t, t + 30)
        if txt:
            h = hits(txt, SIG_RE)
            if h:
                sc = sum(WEIGHT[k] * min(v, 4) for k, v in h.items())
                i0, i1 = int(t / STEP), int((t + 30) / STEP)
                peak = float(excess[i0:i1].max()) if i1 > i0 else 0
                sc += min(max(0, peak - 4), 16) * 0.35
                why = [f"{k} ×{v}" for k, v in sorted(h.items(), key=lambda x: -x[1])]
                if peak > 6:
                    why.append(f"крик: +{peak:.0f} дБ")
                cands.append({"kind": "text", "center": t + 15, "score": sc, "why": why})
        t += 10
    # c) всплески громкости
    order = np.argsort(-excess)
    taken = []
    for i in order[:4000]:
        if excess[i] < 8 or len(taken) >= 40:
            break
        tc = i * STEP
        if tc < config.SKIP_START or any(abs(tc - x) < 30 for x in taken):
            continue
        taken.append(tc)
        cands.append({"kind": "loud", "center": tc, "score": 1 + min(excess[i] - 8, 16) * 0.4,
                      "why": [f"всплеск громкости +{excess[i]:.0f} дБ"]})

    # границы, проверка мусора, итоговая оценка
    out = []
    for c in cands:
        if c["kind"] != "clip":
            c["start"], c["end"] = bounds(transcript, c["center"], length)
        else:
            c["start"], c["end"] = clip_bounds(c, excess)
        a, b = c["start"], c["end"]
        txt = text_in(transcript, a, b)
        bad = hits(txt, BAD_RE)
        if bad:
            continue
        sp = speech_share(transcript, a, b)
        i0, i1 = int(a / STEP), max(int(a / STEP) + 1, int(b / STEP))
        if float(np.median(loud[i0:i1])) < -55 or (sp < 0.25 and c["kind"] != "clip"):
            continue  # тишина / почти без речи
        c["text"] = txt
        out.append(c)
    # объединяем совпадающие кандидаты разных видов
    out.sort(key=lambda c: -c["score"])
    merged = []
    for c in out:
        same = next((m for m in merged if overlap(m, c) > 0.5), None)
        if same:
            same["score"] += 0.5 * c["score"]
            cats = {w.split(" ×")[0].split(":")[0] for w in same["why"]}
            same["why"] += [w for w in c["why"] if w.split(" ×")[0].split(":")[0] not in cats]
        else:
            merged.append(c)
    merged.sort(key=lambda c: -c["score"])
    return merged


def overlap(a, b):
    i = max(0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    return i / min(a["end"] - a["start"], b["end"] - b["start"])


def bounds(tr, center, length):
    """Окно ~30 с вокруг центра, края подогнаны к границам фраз."""
    a, b = center - 17, center + 13
    starts = [s["start"] for s in tr if a - 6 < s["start"] < a + 6]
    ends = [s["end"] for s in tr if b - 6 < s["end"] < b + 8]
    if starts:
        a = min(starts, key=lambda x: abs(x - a)) - 0.3
    if ends:
        b = min(ends, key=lambda x: abs(x - b)) + 0.6
    a, b = max(0, a), min(length, b)
    if b - a < config.MIN_LEN:
        b = min(length, a + config.MIN_LEN)
    if b - a > config.MAX_LEN:
        b = a + config.MAX_LEN
    return round(a, 2), round(b, 2)


def clip_bounds(c, excess):
    a, b = c["start"], c["end"]
    if b - a > config.MAX_LEN:  # длинный клип: берём самые громкие 40 с
        best, ba = -1e9, a
        for s in np.arange(a, b - 40 + 0.1, 1.0):
            v = float(excess[int(s / STEP):int((s + 40) / STEP)].mean())
            if v > best:
                best, ba = v, s
        a, b = ba, ba + 40
    if b - a < config.MIN_LEN:
        a = max(0, a - (config.MIN_LEN - (b - a)))
    return round(a, 2), round(b, 2)


def pick(cands, n=None, gap=None, exclude=()):
    """Жадно берём лучших, не ближе gap секунд друг к другу."""
    n = n or config.N_MOMENTS
    gap = config.MIN_GAP if gap is None else gap
    res = []
    for c in cands:
        if c in exclude:
            continue
        if all(c["start"] >= r["end"] + gap or c["end"] <= r["start"] - gap for r in res):
            res.append(c)
        if len(res) >= n:
            break
    return res
