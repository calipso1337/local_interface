"""Видео без скачивания записи целиком: только нужные 10-секундные куски плейлиста."""
import concurrent.futures as cf
import urllib.parse
import urllib.request
from pathlib import Path


def _get(url: str, tries: int = 4) -> bytes:
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise
    return b""


def _get_seg(url: str) -> bytes:
    """Куски с заглушённой музыкой Twitch отдаёт под именем -muted."""
    try:
        return _get(url, 2)
    except Exception:
        if "-unmuted" in url:
            return _get(url.replace("-unmuted", "-muted"))
        raise


def parse_playlist(m3u8_url: str) -> dict:
    """{'map': url заголовочного куска или None, 'segs': [(start, dur, url)], 'ext'}"""
    text = _get(m3u8_url).decode()
    init, segs, t, dur = None, [], 0.0, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MAP:"):
            uri = line.split('URI="', 1)[1].split('"', 1)[0]
            init = urllib.parse.urljoin(m3u8_url, uri)
        elif line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            segs.append((t, dur, urllib.parse.urljoin(m3u8_url, line)))
            t += dur
            dur = None
    ext = ".mp4" if init else ".ts"
    return {"map": init, "segs": segs, "ext": ext, "length": t}


def cut_piece(pl: dict, start: float, end: float, out: Path) -> tuple[Path, float]:
    """Скачивает куски, покрывающие [start, end], + EXT-X-MAP, склеивает.
    Возвращает (файл, смещение начала момента внутри файла)."""
    need = [s for s in pl["segs"] if s[0] + s[1] > start - 0.5 and s[0] < end + 0.5]
    if not need:
        raise RuntimeError("момент вне записи")
    urls = ([pl["map"]] if pl["map"] else []) + [u for _, _, u in need]
    with cf.ThreadPoolExecutor(8) as ex:
        parts = list(ex.map(_get_seg, urls))
    path = out.with_suffix(pl["ext"])
    with open(path, "wb") as f:
        for p in parts:
            f.write(p)
    return path, start - need[0][0]
