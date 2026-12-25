"""Настройки контент-завода. Всё, что стоит подкрутить, — здесь."""
import os
from pathlib import Path

# модели HuggingFace — обычным скачиванием (сервер xet бывает закрыт сетью)
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

ROOT = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("FACTORY_WORK", ROOT / "work"))   # временные файлы (не в git)
OUT = ROOT / "out"                                           # готовые ролики
CHANNELS = ROOT / "channels.txt"
DONE = ROOT / "done.txt"
LAYOUT = ROOT / "layout.json"
FONTS = ROOT / "fonts"

# --- выбор моментов ---
N_MOMENTS = int(os.environ.get("N_MOMENTS", 8))  # сколько роликов с одной записи
MIN_LEN, MAX_LEN = 20, 45  # длина ролика, секунды
MIN_GAP = 60             # моменты не ближе друг к другу, секунды
SKIP_START = 120         # первые минуты эфира обычно заставка
VIDEO_FORMAT = "1080p60/1080p/1080p30/best[height<=1080]/720p60"  # исходное качество эфира

# --- распознавание речи (faster-whisper) ---
WHISPER_FULL = os.environ.get("WHISPER_FULL", "base")   # вся запись: быстро
WHISPER_CLIP = os.environ.get("WHISPER_CLIP", "small")  # субтитры моментов: точнее
WHISPER_THREADS = os.cpu_count() or 4

# --- ролик ---
W, H, FPS = 1080, 1920, 30
FONT_NAME = "Montserrat ExtraBold"
TITLE_SIZE, SUB_SIZE = 84, 76
CENSOR = bool(os.environ.get("CENSOR"))  # мат в субтитрах -> «б***»
