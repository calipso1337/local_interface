"""Всё общение с Twitch: эфир, записи, клипы, ссылки на плейлисты."""
import json
import subprocess
import urllib.request

GQL = "https://gql.twitch.tv/gql"
CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"  # публичный id веб-плеера Twitch


def gql(query: str) -> dict:
    req = urllib.request.Request(
        GQL, data=json.dumps({"query": query}).encode(),
        headers={"Client-ID": CLIENT_ID, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if data.get("errors"):
        raise RuntimeError(f"Twitch GQL: {data['errors']}")
    return data["data"]


def channel_state(login: str) -> dict:
    """{'live': bool, 'videos': [последние записи, новые первыми]}"""
    q = """{user(login:%s){ stream{id createdAt}
      videos(first:5, type:ARCHIVE, sort:TIME){edges{node{
        id title createdAt lengthSeconds status }}}}}""" % json.dumps(login.lower())
    u = gql(q)["user"]
    if u is None:
        raise RuntimeError(f"канал {login} не найден")
    return {"live": u["stream"] is not None,
            "videos": [e["node"] for e in u["videos"]["edges"]]}


def clips_for_video(login: str, vod_id: str) -> list[dict]:
    """Клипы зрителей из этой записи, по просмотрам (больше — выше)."""
    seen = {}
    for period in ("LAST_DAY", "LAST_WEEK", "LAST_MONTH"):
        q = """{user(login:%s){clips(first:100, criteria:{period:%s, sort:VIEWS_DESC}){
          edges{node{slug title viewCount durationSeconds createdAt videoOffsetSeconds
          video{id}}}}}}""" % (json.dumps(login.lower()), period)
        for e in gql(q)["user"]["clips"]["edges"]:
            n = e["node"]
            if n["video"] and n["video"]["id"] == str(vod_id) and n["videoOffsetSeconds"] is not None:
                seen[n["slug"]] = n
        if seen:
            break
    return sorted(seen.values(), key=lambda c: -c["viewCount"])


class SubOnly(Exception):
    pass


def ytdlp_url(url: str, fmt: str) -> str:
    """Прямая ссылка (m3u8) нужного качества. Записи для подписчиков -> SubOnly."""
    p = subprocess.run(["yt-dlp", "-g", "-f", fmt, url], capture_output=True, text=True)
    if p.returncode != 0:
        err = p.stderr.lower()
        if "subscriber" in err or "sub-only" in err or "subscription" in err:
            raise SubOnly(p.stderr.strip())
        raise RuntimeError(p.stderr.strip()[-500:])
    return p.stdout.strip().splitlines()[-1]


def download(url: str, out: str, fmt: str = "best") -> None:
    subprocess.run(["yt-dlp", "-q", "--no-progress", "-N", "8", "-f", fmt,
                    "--force-overwrites", "-o", out, url], check=True)
