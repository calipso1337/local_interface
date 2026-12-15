"""Звук записи: скачать только аудио, громкость по времени, распознавание речи."""
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from . import config, twitch

STEP = 0.5  # шаг шкалы громкости, секунды


def fetch_audio(vod_url: str, work: Path) -> Path:
    wav = work / "audio16k.wav"
    if wav.exists():
        return wav
    src = work / "audio.mp4"
    if not src.exists():
        twitch.download(vod_url, str(src), "Audio_Only")
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
                    "-ac", "1", "-ar", "16000", str(wav)], check=True)
    return wav


def loudness(wav: Path) -> np.ndarray:
    """Громкость (дБ) каждые STEP секунд."""
    cache = wav.with_suffix(".loud.npy")
    if cache.exists():
        return np.load(cache)
    with wave.open(str(wav)) as w:
        sr = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    hop = int(sr * STEP)
    n = len(a) // hop
    rms = np.sqrt((a[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-9)
    db = np.maximum(20 * np.log10(rms / 32768 + 1e-9), -60.0)  # тишина = -60 дБ, не ниже
    np.save(cache, db)
    return db


def read_wav(wav: Path) -> np.ndarray:
    """WAV 16 кГц моно -> float32 (передаём в whisper массивом, без PyAV)."""
    with wave.open(str(wav)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def transcribe_full(wav: Path) -> list[dict]:
    """Вся запись -> [{start, end, text}] (быстрая модель, русский)."""
    cache = wav.parent / "transcript.json"
    if cache.exists():
        return json.loads(cache.read_text())
    from faster_whisper import WhisperModel
    m = WhisperModel(config.WHISPER_FULL, device="cpu", compute_type="int8",
                     cpu_threads=config.WHISPER_THREADS)
    a = read_wav(wav)
    sr, chunk = 16000, 20 * 60  # по 20 минут: целиком 5 часов не влезают в память
    out = []
    for k, c0 in enumerate(range(0, len(a), sr * chunk)):
        part_cache = wav.parent / f"transcript_part{k:03d}.json"  # переживает перезапуск
        if part_cache.exists():
            out += json.loads(part_cache.read_text())
            continue
        part = a[c0:c0 + sr * chunk]
        off = c0 / sr
        segs, _ = m.transcribe(part, language="ru", beam_size=1, vad_filter=True,
                               condition_on_previous_text=False)
        got = [{"start": round(off + s.start, 2), "end": round(off + s.end, 2), "text": s.text.strip()}
               for s in segs]
        part_cache.write_text(json.dumps(got, ensure_ascii=False))
        out += got
        print(f"    распознано {min(len(a), c0 + sr * chunk) / sr / 3600:.2f} ч из {len(a) / sr / 3600:.2f}",
              flush=True)
    cache.write_text(json.dumps(out, ensure_ascii=False))
    return out


_clip_model = None


def transcribe_clip(media: Path, start: float, dur: float) -> dict:
    """Точное распознавание одного момента: слова с таймкодами + язык."""
    global _clip_model
    from faster_whisper import WhisperModel
    if _clip_model is None:
        _clip_model = WhisperModel(config.WHISPER_CLIP, device="cpu", compute_type="int8",
                                   cpu_threads=config.WHISPER_THREADS)
    wav = media.with_suffix(".clip.wav")
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{start:.3f}",
                    "-t", f"{dur:.3f}", "-i", str(media), "-vn", "-ac", "1", "-ar", "16000",
                    str(wav)], check=True)
    segs, info = _clip_model.transcribe(read_wav(wav), beam_size=5, word_timestamps=True,
                                        vad_filter=True)
    segs = list(segs)
    lang = info.language if info.language_probability > 0.6 else "ru"
    if lang not in ("ru", "en", "uk"):
        lang = "ru"
    out = []
    for s in segs:
        words = [{"start": w.start, "end": w.end, "word": w.word} for w in (s.words or [])]
        out.append({"start": s.start, "end": s.end, "text": s.text.strip(), "words": words})
    return {"lang": lang, "segments": out}
