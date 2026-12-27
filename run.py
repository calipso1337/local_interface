#!/usr/bin/env python3
"""Контент-завод: после эфира делает вертикальные нарезки.

Режимы (--mode):
  auto   — всё само: моменты и заголовки выбираются по признакам (смех, крик, спор…)
  plan   — найти кандидатов и сохранить их с текстом в work/КАНАЛ/ЗАПИСЬ/plan.md;
           дальше Claude читает текст, выбирает смешные моменты, придумывает заголовки
           и пишет picks.json рядом (формат — в plan.md)
  render — смонтировать ролики по picks.json

  python3 run.py --mode plan                          — все каналы из channels.txt (для расписания)
  python3 run.py --channel DangerLyoha --vod 2950105008 --mode render
  --latest — последняя законченная запись, даже если эфир идёт;  --push — отправить ролики в GitHub
"""
import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from factory import audio, config, layout, moments, render, twitch, video


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def done_ids() -> set[str]:
    if not config.DONE.exists():
        return set()
    return {l.split()[0] for l in config.DONE.read_text().splitlines() if l.strip()}


def mark_done(channel, vod, note):
    with open(config.DONE, "a") as f:
        f.write(f"{vod['id']}\t{channel}\t{vod['createdAt'][:10]}\t{note}\n")


def fmt_t(s):
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def process(channel: str, vod: dict, mode: str = "auto") -> str:
    vid = vod["id"]
    url = f"https://www.twitch.tv/videos/{vid}"
    work = config.WORK / channel / vid
    work.mkdir(parents=True, exist_ok=True)
    log(f"[{channel}] запись {vid} «{vod['title']}», {fmt_t(vod['lengthSeconds'])}")

    try:  # и заодно проверка «только для подписчиков»
        m3u8 = twitch.ytdlp_url(url, config.VIDEO_FORMAT)
    except twitch.SubOnly:
        log("  запись только для подписчиков — пропускаю")
        return "sub-only"

    log("  1/5 звук записи (Audio_Only)")
    wav = audio.fetch_audio(url, work)
    loud = audio.loudness(wav)
    log("  2/5 распознавание речи всей записи")
    tr = audio.transcribe_full(wav)
    log(f"     фраз: {len(tr)}")
    clips = twitch.clips_for_video(channel, vid)
    log(f"  3/5 клипов зрителей: {len(clips)}; ищу моменты")
    length = float(vod["lengthSeconds"])
    cands = moments.find(tr, loud, clips, length)
    cands = [c for c in cands if not (c.get("clip") and moments.hits(c["clip"]["title"], moments.BAD_RE))]
    (work / "candidates.json").write_text(json.dumps(
        [{k: v for k, v in c.items() if k != "text"} for c in cands[:60]], ensure_ascii=False, indent=1))
    log(f"     кандидатов: {len(cands)}")
    if mode == "plan":
        banner_sheet(video.parse_playlist(m3u8), length, work)
        write_plan(work, channel, vod, cands, tr)
        log(f"  план для выбора моментов: {work / 'plan.md'}")
        return "plan"
    if mode in ("render", "covers"):
        picks = json.loads((work / "picks.json").read_text())
        cands = []
        for p in picks:
            c = {"kind": "pick", "start": float(p["start"]), "end": float(p["end"]),
                 "title": p["title"], "why": [p.get("why", "")], "cover": p.get("cover"),
                 "cam": p.get("cam"), "hook": p.get("hook"), "pops": p.get("pops"),
                 "cuts": p.get("cuts", True)}
            clip = next((x for x in clips if x["slug"] == p.get("clip")), None)
            if clip:
                c.update(kind="clip", clip=clip)
            cands.append(c)

    pl = video.parse_playlist(m3u8)
    # рамка вебки (один раз на канал)
    probe_at = [length * k for k in (0.15, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75, 0.85)]
    samples = []
    for i, t in enumerate(probe_at):
        p, off = video.cut_piece(pl, t, t + 1, work / f"probe{i}")
        samples.append((p, off))
    lay = layout.get_or_detect(channel, samples, work)
    log(f"  4/5 рамка вебки: {lay}")

    day = vod["createdAt"][:10]
    out_dir = config.OUT / channel / day
    if mode == "covers":            # только обложки к уже готовым роликам
        out_dir.mkdir(parents=True, exist_ok=True)
        for n, c in enumerate(cands, 1):
            try:
                make_cover_only(c, n, pl, lay, work, out_dir)
            except Exception as e:
                log(f"     обложка {n:02d} — ошибка: {e}")
        return "covers"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    made, rejected = [], []
    pool = list(cands)
    while len(made) < config.N_MOMENTS and pool:
        c = pool.pop(0)
        if any(not (c["start"] >= m["end"] + config.MIN_GAP or c["end"] <= m["start"] - config.MIN_GAP)
               for m in made):
            continue
        n = len(made) + 1
        try:
            r = make_one(c, n, pl, lay, work, out_dir)
        except Exception as e:
            log(f"     момент {fmt_t(c['start'])} — ошибка: {e}")
            traceback.print_exc()
            continue
        if r is None:
            rejected.append(c)
            continue

        made.append(r)
        log(f"     {n:02d}.mp4  {fmt_t(r['start'])}  {r['title']}")

    write_list(out_dir, channel, vod, made)
    log(f"  5/5 готово: {len(made)} роликов -> {out_dir.relative_to(config.ROOT)}")
    if not os.environ.get("KEEP_WORK"):
        shutil.rmtree(work, ignore_errors=True)  # большие временные файлы больше не нужны
    return f"ok {len(made)}"


def manual_cam(cam: list) -> dict:
    x, y, w, h = cam
    return {"mode": "split", "cam": cam, "face": [x + w * 0.38, y + h * 0.2, w * 0.24, h * 0.35]}


def make_cover_only(c, n, pl, lay, work, out_dir):
    """Обложка к готовому ролику NN.mp4 (тот же момент и раскладка, без пересборки видео)."""
    tmp = work / f"c{n:02d}"
    tmp.mkdir(exist_ok=True)
    try:
        src, off = video.cut_piece(pl, c["start"], c["end"], tmp / "piece")
        dur = c["end"] - c["start"]
        sw, sh = render.probe(src)
        frames = [layout.frame_at(src, off + dur * k, tmp / f"frame{i}.png") for i, k in enumerate((0.2, 0.5, 0.8))]
        ml = layout.moment_layout(frames, lay)
        if c.get("cam"):
            ml = manual_cam(c["cam"])
        if c.get("fullcam"):  # вебка на весь кадр, а автоматика нашла «маленькую»
            ml = {"mode": "fullcam", "cam": [0, 0, 1, 1], "face": layout.big_face(frames)}
        blur = list(lay.get("blur") or [])
        if lay.get("logos"):
            blur += render.find_logos(src, off, dur, lay["logos"], sw, sh)
        render.make_cover(src, off, dur, ml["mode"], ml.get("cam"), ml.get("face"), blur, sw, sh,
                          c["title"].upper(), out_dir / f"{n:02d}_cover.jpg", c.get("cover"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def make_one(c, n, pl, lay, work, out_dir):
    tmp = work / f"m{n:02d}"
    tmp.mkdir(exist_ok=True)
    src = None
    cl = c.get("clip")
    fits = bool(cl) and c["start"] >= float(cl["videoOffsetSeconds"]) - 0.5 and \
        c["end"] <= float(cl["videoOffsetSeconds"]) + float(cl.get("durationSeconds") or 0) + 0.5
    if c["kind"] == "clip" and cl and fits:  # клип короче момента — берём запись, иначе ролик обрежется
        try:
            src = tmp / "clip.mp4"
            twitch.download(f"https://clips.twitch.tv/{c['clip']['slug']}", str(src),
                            "best[height<=1080]/best")
            off = max(0.0, c["start"] - float(c["clip"]["videoOffsetSeconds"]))
        except Exception as e:  # клип не скачался — тот же момент из записи
            log(f"     клип не скачался ({str(e)[:60]}), беру момент из записи")
            src = None
    if src is None:
        src, off = video.cut_piece(pl, c["start"], c["end"], tmp / "piece")
    dur = c["end"] - c["start"]
    sw, sh = render.probe(src)

    # точный текст момента + последняя проверка на мусор
    t = audio.transcribe_clip(src, off, dur)
    text = " ".join(s["text"] for s in t["segments"])
    bad = moments.hits(text, moments.BAD_RE)
    words = sum(len(s["text"].split()) for s in t["segments"])
    if c["kind"] != "pick" and (bad or (words < 6 and c["kind"] != "clip")):
        log(f"     отбросил {fmt_t(c['start'])}: {', '.join(bad) or 'почти без речи'}")
        shutil.rmtree(tmp, ignore_errors=True)
        return None

    if t["lang"] == "en":
        segs = t["segments"]
        ru = render.translate_en_ru([s["text"] for s in segs])
        segs = [dict(s, text=r) for s, r in zip(segs, ru)]
        subs = render.even_chunks(segs)
        text_for_title = render.best_line(segs)
        c["why"].append("английская речь — переведено")
    else:
        subs = render.chunks(t["segments"])
        text_for_title = render.best_line(t["segments"])
    if c.get("title"):  # заголовок придуман по смыслу (picks.json)
        title = c["title"].upper()
    else:
        title = render.make_title(text_for_title, c["clip"]["title"] if c.get("clip") else None)

    frames = [layout.frame_at(src, off + dur * k, tmp / f"frame{i}.png") for i, k in enumerate((0.2, 0.5, 0.8))]
    ml = layout.moment_layout(frames, lay)
    if c.get("cam"):  # рамка вебки задана руками в picks.json (автоматика ошиблась)
        ml = manual_cam(c["cam"])
    if c.get("fullcam"):  # вебка на весь кадр, а автоматика нашла «маленькую»
        ml = {"mode": "fullcam", "cam": [0, 0, 1, 1], "face": layout.big_face(frames)}
    mode = ml["mode"]
    out = out_dir / f"{n:02d}.mp4"
    rel = lambda x: float(x) - c["start"]   # в picks.json — секунды записи, в монтаже — от начала момента
    hook = [rel(c["hook"][0]), rel(c["hook"][1])] if c.get("hook") else None
    pops = [[rel(t_), txt] for t_, txt in c.get("pops") or []]
    final = render.render(src, off, dur, mode, ml.get("cam"), ml.get("face"), sw, sh, title, subs, out,
                          blur=lay.get("blur"), logos=lay.get("logos"), cover_t=c.get("cover"),
                          segments=t["segments"], hook=hook, pops=pops, cuts=c.get("cuts", True))
    shutil.rmtree(tmp, ignore_errors=True)
    return {"n": n, "start": c["start"], "end": c["end"], "title": title, "dur": final,
            "why": c["why"], "kind": c["kind"], "mode": mode, "quote": text[:160]}


def banner_sheet(pl, length, work):
    """6 полных кадров записи с сеткой в долях кадра (frames.jpg) — найти рекламные баннеры
    и вписать их в layout.json → КАНАЛ → blur: [[x, y, w, h], ...] (доли кадра)."""
    tiles = []
    for i, k in enumerate((0.1, 0.25, 0.4, 0.55, 0.7, 0.9)):
        try:
            p, off = video.cut_piece(pl, length * k, length * k + 1, work / f"bprobe{i}")
        except Exception as e:  # кадр не скачался — обойдёмся остальными
            log(f"     кадр для баннеров {i}: {e}")
            continue
        f = work / f"bframe{i}.png"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{off:.2f}", "-i", str(p),
                        "-frames:v", "1", "-vf", "scale=960:540,drawgrid=w=iw/10:h=ih/10:c=red@0.5", str(f)])
        if f.exists():
            tiles.append(f)
    if len(tiles) >= 2:
        n = len(tiles) // 2 * 2
        ins = sum((["-i", str(t)] for t in tiles[:n]), [])
        fc = "".join(f"[{i}]" for i in range(n)) + f"xstack=inputs={n}:grid=2x{n // 2}"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *ins, "-filter_complex", fc,
                        "-q:v", "3", str(work / "frames.jpg")])


def write_plan(work, channel, vod, cands, tr, n=30):
    """Кандидаты с текстом вокруг них — чтобы выбрать смешное по смыслу."""
    picked = moments.pick(cands, n=n, gap=20)
    picked.sort(key=lambda c: c["start"])
    L = [f"# План: {channel} — {vod['createdAt'][:10]} — «{vod['title']}»", "",
         f"Запись {vod['id']}, длина {fmt_t(vod['lengthSeconds'])}. Ниже {len(picked)} кандидатов "
         "(по признакам: клипы, смех, крик, споры, донаты). Текст распознан автоматически — с ошибками.",
         "", "Нужно: выбрать до 8 самых смешных/ярких моментов (готовый ролик 15–35 с, паузы вырежутся сами;",
         "не ближе 60 с друг к другу), начинать сразу с сути, без долгой подводки; придумать заголовок",
         "до 6 слов по смыслу; hook — 1–3 с самой смешной фразы/реакции (покажется в начале тизером);",
         "pops — 1–3 надписи-реакции (2–3 слова) в смешные секунды, с наездом камеры. Записать picks.json:", "",
         '```json\n[{"start": 1234.5, "end": 1268.0, "title": "ЛЁХА ПРОИГРАЛ СПОР ЧАТУ", '
         '"why": "почему смешно", "clip": "slug клипа или null",\n  "hook": [1262.0, 1264.5], '
         '"pops": [[1250.0, "ЧТО?!"], [1263.0, "ПРОВАЛ"]]}]\n```', ""]
    for i, c in enumerate(picked, 1):
        L.append(f"## {i}. {fmt_t(c['start'])}–{fmt_t(c['end'])} ({c['end'] - c['start']:.0f} с), "
                 f"{c['kind']}, оценка {c['score']:.1f}")
        L.append("Признаки: " + "; ".join(c["why"][:4]))
        if c.get("clip"):
            L.append(f"Клип: slug `{c['clip']['slug']}`")
        for sg in tr:
            if sg["end"] > c["start"] - 20 and sg["start"] < c["end"] + 20:
                mark = "  " if sg["end"] < c["start"] or sg["start"] > c["end"] else "> "
                L.append(f"{mark}[{sg['start']:.1f}] {sg['text']}")
        L.append("")
    (work / "plan.md").write_text("\n".join(L), encoding="utf-8")


def write_list(out_dir, channel, vod, made):
    lines = [f"# {channel} — {vod['createdAt'][:10]} — «{vod['title']}»", "",
             f"Запись: https://www.twitch.tv/videos/{vod['id']}  ",
             f"Сделано: {datetime.now():%Y-%m-%d %H:%M}  ",
             "Обложка к каждому ролику — `NN_cover.jpg` (в TikTok: «Выбрать обложку» → «Загрузить»).", "",
             "| Файл | Таймкод в записи | Заголовок | Длит. | Почему смешно |",
             "|---|---|---|---|---|"]
    for m in made:
        link = f"https://www.twitch.tv/videos/{vod['id']}?t={int(m['start'])}s"
        why = "; ".join(w for w in m["why"][:4] if w)
        lines.append(f"| {m['n']:02d}.mp4 | [{fmt_t(m['start'])}]({link}) | {m['title']} | "
                     f"{m['dur']:.0f} с | {why} |")
    lines += ["", "## Что говорят", ""]
    for m in made:
        lines.append(f"- **{m['n']:02d}** ({ {'fullcam': 'вебка на весь кадр', 'camonly': 'только вебка, игры нет'}.get(m['mode'], 'вебка + игра') }): "
                     f"«{m['quote']}…»")
    (out_dir / "list.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def git_push():
    root = str(config.ROOT)
    subprocess.run(["git", "-C", root, "add", "out", "done.txt", "layout.json"], check=False)
    if subprocess.run(["git", "-C", root, "diff", "--cached", "--quiet"]).returncode == 0:
        return
    subprocess.run(["git", "-C", root, "commit", "-q", "-m", "Новые нарезки"], check=True)
    for i in range(4):
        if subprocess.run(["git", "-C", root, "push", "-q"]).returncode == 0:
            log("отправлено в GitHub")
            return
        time.sleep(2 ** (i + 1))
    log("не удалось отправить в GitHub")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel")
    ap.add_argument("--vod")
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--mode", choices=["auto", "plan", "render", "covers"], default="auto")
    a = ap.parse_args()

    config.WORK.mkdir(parents=True, exist_ok=True)
    lock = open(config.WORK / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("предыдущий запуск ещё работает — выхожу")
        return

    chans = [a.channel] if a.channel else [
        l.strip() for l in config.CHANNELS.read_text().splitlines() if l.strip() and not l.startswith("#")]
    done = done_ids()
    for ch in chans:
        try:
            st = twitch.channel_state(ch)
            vods = st["videos"]
            if a.vod:
                vod = next((v for v in vods if v["id"] == a.vod), None) or {
                    "id": a.vod, "title": "", "createdAt": datetime.now().isoformat(), "lengthSeconds": 0}
            else:
                if st["live"] and not a.latest:
                    log(f"[{ch}] эфир идёт — жду окончания")
                    continue
                vod = next((v for v in vods if v["status"] == "RECORDED"), None)
                if not vod:
                    log(f"[{ch}] законченных записей нет")
                    continue
                if vod["id"] in done:
                    log(f"[{ch}] последняя запись {vod['id']} уже обработана")
                    continue
            note = process(ch, vod, a.mode)
            if note != "plan" and (not a.vod or vod["id"] not in done):
                mark_done(ch, vod, note)
        except Exception as e:
            log(f"[{ch}] ошибка: {e}")
            traceback.print_exc()
    if a.push:
        git_push()


if __name__ == "__main__":
    sys.exit(main())
