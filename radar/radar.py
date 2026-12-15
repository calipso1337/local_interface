#!/usr/bin/env python3
"""Радар заказов: FL.ru + Kwork -> фильтр по нише -> Telegram.

Запуск:
  python radar.py              один цикл проверки (его вызывает Планировщик каждые 5 минут;
                               реальная частота берётся из settings.txt)
  python radar.py --dry-run    пробный прогон: 10 последних подходящих заказов, ничего не отправляет
  python radar.py --chat-id    узнать chat id из getUpdates (сначала напишите боту /start)
  python radar.py --test       отправить пробное сообщение в Telegram
  python radar.py --now        проверить биржи прямо сейчас, не дожидаясь срока
  python radar.py --install    поставить на автозапуск (Windows, Планировщик заданий)
  python radar.py --uninstall  снять с автозапуска

Только стандартная библиотека Python 3.8+, ничего ставить не нужно.
"""
import html
import json
import os
import re
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda name: os.path.join(HERE, name)  # noqa: E731

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
FL_RSS = "https://www.fl.ru/rss/all.xml"
KWORK_URL = "https://kwork.ru/projects"
MIN_INTERVAL_MIN = 5          # не чаще раза в 5 минут, даже если в settings.txt меньше
ERROR_PAUSE = timedelta(hours=1)
TASK_NAME = "Радар заказов"


class SourceError(Exception):
    """Биржа ответила ошибкой или капчей: ничего не обходим, ждём час."""


# ---------------------------------------------------------------- файлы/настройки

def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    path = P("radar.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
            os.replace(path, path + ".old")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_json(name, default):
    try:
        with open(P(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(name, data):
    tmp = P(name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, P(name))


def load_env():
    env = {}
    try:
        with open(P(".env"), encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


def set_env_value(key, value):
    lines, found = [], False
    if os.path.exists(P(".env")):
        with open(P(".env"), encoding="utf-8-sig") as f:
            for line in f.read().splitlines():
                if line.split("=", 1)[0].strip() == key:
                    line, found = f"{key}={value}", True
                lines.append(line)
    if not found:
        lines.append(f"{key}={value}")
    with open(P(".env"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def read_settings():
    raw = {}
    with open(P("settings.txt"), encoding="utf-8-sig") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                raw[" ".join(k.lower().split())] = v.strip().lower()

    def num(key, default):
        v = raw.get(key, "")
        v = re.sub(r"[^\d]", "", v)
        return int(v) if v else default

    def yes(key, default):
        v = raw.get(key)
        if v is None:
            return default
        return v.startswith(("да", "присыла", "вкл", "yes", "on", "1"))

    exchanges = set()
    ex = raw.get("биржи", "fl, kwork")
    if "fl" in ex or "фл" in ex:
        exchanges.add("fl")
    if "kwork" in ex or "кворк" in ex:
        exchanges.add("kwork")

    quiet = None
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*[-–—]\s*(\d{1,2})(?::(\d{2}))?", raw.get("тихие часы", ""))
    if m:
        quiet = (int(m.group(1)) * 60 + int(m.group(2) or 0),
                 int(m.group(3)) * 60 + int(m.group(4) or 0))

    return {
        "budget_from": num("бюджет от", 0),
        "budget_to": num("бюджет до", 0),
        "no_budget": yes("заказы без бюджета", True),
        "exchanges": exchanges,
        "interval": max(MIN_INTERVAL_MIN, num("проверять раз в, минут", 10)),
        "quiet": quiet,
        "pause_sec": max(3, num("пауза между запросами, секунд", 5)),
        "kwork_pages": min(5, max(1, num("страниц kwork за проверку", 1))),
        "telegram": yes("отправлять в telegram", False),
        "keep_days": max(1, num("хранить заказы в таблице, дней", 7)),
        "recheck_hours": max(1, num("проверять, не закрыт ли заказ fl.ru, раз в часов", 6)),
    }


def in_quiet_hours(quiet, now=None):
    if not quiet:
        return False
    now = now or datetime.now()
    t = now.hour * 60 + now.minute
    start, end = quiet
    return start <= t < end if start < end else (t >= start or t < end)


# ---------------------------------------------------------------- фильтр

def norm(text):
    return text.lower().replace("ё", "е")


def compile_patterns(name):
    """Каждая строка: начало слова (ловит все окончания).
    Несколько слов подряд = фраза. «!» в конце слова = только точное слово.
    «слово + слово» = оба должны встретиться в тексте, в любом месте."""
    pats = []
    with open(P(name), encoding="utf-8-sig") as f:
        for line in f:
            line = norm(line.split("#", 1)[0].strip())
            if not line:
                continue
            group = []
            for piece in line.split(" + "):
                parts = []
                for w in re.split(r"[\s\-]+", piece.strip()):
                    exact = w.endswith("!")
                    w = re.escape(w.rstrip("!"))
                    parts.append(w + (r"(?!\w)" if exact else r"\w*"))
                group.append(re.compile(r"(?<!\w)" + r"[\s\-–—,./]+".join(parts)))
            pats.append((line, group))
    return pats


def first_hit(pats, text):
    for word, group in pats:
        if all(rx.search(text) for rx in group):
            return word
    return None


def budget_ok(order, s):
    lo, hi = order.get("budget_min"), order.get("budget_max")
    if lo is None and hi is None:
        return s["no_budget"]
    top = hi if hi is not None else lo
    low = lo if lo is not None else hi
    if s["budget_from"] and top < s["budget_from"]:
        return False
    if s["budget_to"] and low > s["budget_to"]:
        return False
    return True


def matches(order, kw, stop, s):
    text = norm(f"{order['title']}\n{order['description']}\n{order.get('category', '')}")
    hit = first_hit(kw, text)
    if not hit:
        return None
    if first_hit(stop, text):
        return None
    if not budget_ok(order, s):
        return None
    return hit


# ---------------------------------------------------------------- биржи

def http_get(url, accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", errors="replace")
            code = r.status
    except urllib.error.HTTPError as e:
        raise SourceError(f"HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise SourceError(f"нет связи ({getattr(e, 'reason', e)})")
    if code != 200:
        raise SourceError(f"HTTP {code}")
    return body


def why_no_data(body, what):
    """Данных нет: отличаем капчу от смены формата страницы."""
    low = body.lower()
    if any(m in low for m in ("captcha", "капч", "ddos-guard", "servicepipe",
                              "checking your browser", "проверка браузера")):
        return SourceError("капча / проверка браузера")
    return SourceError(f"нет {what} (изменилась страница?)")


def clean(text):
    text = html.unescape(html.unescape(text or ""))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return text.replace("\r", "").strip()


def rub(x):
    return f"{int(x):,}".replace(",", " ") + " ₽"


def fetch_fl():
    body = http_get(FL_RSS, accept="application/rss+xml,application/xml;q=0.9,*/*;q=0.8")
    try:
        root = ET.fromstring(body.encode("utf-8"))
    except ET.ParseError:
        raise why_no_data(body, "RSS-ленты")
    orders = []
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        m = re.search(r"/projects/(\d+)", link)
        if not m:
            continue
        budget_min = budget_max = None
        budget_text = "не указан"
        bm = re.search(r"\s*\(Бюджет:\s*([^)]*)\)\s*$", title)
        if bm:
            title = title[:bm.start()].strip()
            raw_b = " ".join(bm.group(1).split())
            budget_text = raw_b
            digits = re.sub(r"[^\d]", "", raw_b)
            if digits and "₽" in raw_b:
                budget_min = budget_max = int(digits)
                budget_text = rub(digits)
        orders.append({
            "src": "fl", "id": m.group(1), "title": title,
            "description": clean(it.findtext("description")),
            "category": clean(it.findtext("category")),
            "budget_min": budget_min, "budget_max": budget_max, "budget_text": budget_text,
            "deadline": "не указан",
            "url": link,
        })
    if not orders and "<item" not in body:
        raise SourceError("лента пустая или изменился формат")
    return orders


def _kwork_json(body):
    i = body.find('"wantsListData":')
    if i < 0:
        raise why_no_data(body, "блока wantsListData")
    try:
        data, _ = json.JSONDecoder().raw_decode(body[i + len('"wantsListData":'):])
        return data["pagination"]["data"]
    except (ValueError, KeyError, TypeError):
        raise SourceError("не разобрал wantsListData")


def fetch_kwork(pages, pause_sec):
    orders = []
    for page in range(1, pages + 1):
        if page > 1:
            time.sleep(pause_sec)
        url = KWORK_URL if page == 1 else f"{KWORK_URL}?page={page}"
        for w in _kwork_json(http_get(url)):
            want = to_float(w.get("priceLimit"))
            maxp = to_float(w.get("possiblePriceLimit"))
            if want and maxp and maxp > want:
                btxt = f"до {rub(want)} (допустимо до {rub(maxp)})"
            elif want or maxp:
                btxt = f"до {rub(want or maxp)}"
            else:
                btxt = "не указан"
            days = str(w.get("max_days") or "").strip()
            orders.append({
                "src": "kwork", "id": str(w.get("id")),
                "title": clean(w.get("name")),
                "description": clean(w.get("description")),
                "category": "",
                "budget_min": want or maxp or None,
                "budget_max": max(want, maxp) or None,
                "budget_text": btxt,
                "deadline": f"{days} {plural(days, 'день', 'дня', 'дней')}" if days.isdigit() else "не указан",
                "url": f"https://kwork.ru/projects/{w.get('id')}",
                "expires": kwork_expires(w),
                "active": bool(w.get("isWantActive", True)) and str(w.get("status", "active")) == "active",
                **kwork_client(w),
            })
    return orders


def kwork_expires(w):
    try:
        return datetime.strptime(str(w.get("date_expire")), "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return ""


def kwork_client(w):
    u = w.get("user") or {}
    d = u.get("data") or {}
    info = []
    if d.get("wants_count"):
        info.append(f"заказов на Kwork: {d['wants_count']}")
    if d.get("wants_hired_percent"):
        info.append(f"нанимает в {d['wants_hired_percent']}% случаев")
    url = str(w.get("wantUserGetProfileUrl") or "")
    return {"client": str(u.get("username") or ""),
            "client_info": ", ".join(info),
            "client_url": url if url.startswith("https://") else ""}


def fl_details(order):
    """Полный текст заказа FL.ru (в RSS он обрезан) и срок регистрации заказчика.
    Имя заказчика FL.ru гостям не показывает."""
    body = http_get(order["url"])
    m = re.search(r'id="projectp\d+"[^>]*>(.*?)</div>', body, re.S)
    if m:
        order["description"] = clean(m.group(1))
    m = re.search(r"Зарегистрирован:</span>\s*<span[^>]*>([^<]+)<", body)
    if m:
        order["client_info"] = "на FL.ru " + " ".join(m.group(1).split())
    order.setdefault("client", "")
    order.setdefault("client_url", "")


CONTACT_PATTERNS = [
    r"(?:https?://)?(?:t\.me|telegram\.me)/[A-Za-z0-9_+/]{3,}",
    r"(?:https?://)?wa\.me/\d{6,}",
    r"(?:https?://)?(?:vk\.com|vk\.ru)/[A-Za-z0-9_.]{2,}",
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    r"(?<![\w@.])@[A-Za-z][A-Za-z0-9_]{4,31}\b",
    r"(?<!\d)(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)",
]


def extract_contacts(text):
    """Контакты, которые заказчик сам написал в тексте: @telegram, t.me, почта, телефон, wa.me, vk."""
    found = []
    for pat in CONTACT_PATTERNS:
        for m in re.finditer(pat, text or ""):
            c = m.group(0).strip()
            if pat.startswith("(?<![\\w@.])@") and any(c[1:] in f for f in found):
                continue  # часть уже найденной почты/ссылки
            if c not in found:
                found.append(c)
    return found


def to_float(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def plural(n, one, few, many):
    n = int(n) % 100
    if 11 <= n <= 14:
        return many
    return {1: one, 2: few, 3: few, 4: few}.get(n % 10, many)


# ---------------------------------------------------------------- Telegram

def tg_call(token, method, params):
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except ValueError:
            return {"ok": False, "description": f"HTTP {e.code}"}


def tg_send(env, text):
    token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise RuntimeError("В .env нет TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID")
    res = tg_call(token, "sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                         "disable_web_page_preview": "true"})
    if not res.get("ok"):
        retry = (res.get("parameters") or {}).get("retry_after")
        if retry:
            time.sleep(int(retry) + 1)
            res = tg_call(token, "sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                                 "disable_web_page_preview": "true"})
    if not res.get("ok"):
        raise RuntimeError(f"Telegram: {res.get('description')}")


def three_lines(desc, width=110):
    out = []
    for para in desc.split("\n"):
        para = " ".join(para.split())
        if para:
            out.extend(textwrap.wrap(para, width) or [""])
        if len(out) >= 3:
            break
    lines = out[:3]
    if len(out) > 3 or (lines and len(" ".join(lines)) < len(" ".join(desc.split())) - 3):
        if lines and not lines[-1].endswith("…"):
            lines[-1] = lines[-1].rstrip(".") + "…"
    return lines


def format_order(o):
    e = html.escape
    name = "FL.ru" if o["src"] == "fl" else "Kwork"
    lines = [f"<b>{e(o['title'])}</b>  ·  {name}",
             f"💰 {e(o['budget_text'])}",
             f"⏳ {e(o['deadline'])}",
             ""]
    lines += [e(x) for x in three_lines(o["description"])]
    lines += ["", e(o["url"])]
    return "\n".join(lines)


def format_plain(o, hit):
    name = "FL.ru" if o["src"] == "fl" else "Kwork"
    body = "\n".join("   " + x for x in three_lines(o["description"]))
    return (f"[{name}] {o['title']}\n"
            f"   Бюджет: {o['budget_text']}   Срок: {o['deadline']}   (слово: «{hit}»)\n"
            f"{body}\n   {o['url']}")


# ---------------------------------------------------------------- основной цикл

def collect(s, state, now, dry=False):
    """Опрос бирж. Возвращает заказы и список сообщений об ошибках/восстановлении."""
    orders, notes = [], []
    pauses = state.setdefault("pause_until", {})
    first = True
    for src in ("fl", "kwork"):
        if src not in s["exchanges"]:
            continue
        name = "FL.ru" if src == "fl" else "Kwork"
        until = pauses.get(src)
        if until and now < datetime.fromisoformat(until):
            log(f"{name}: пауза после ошибки до {until[11:16]}")
            continue
        if not first:
            time.sleep(s["pause_sec"])
        first = False
        try:
            got = fetch_fl() if src == "fl" else fetch_kwork(
                5 if dry else s["kwork_pages"], s["pause_sec"])
            log(f"{name}: получено {len(got)} заказов")
            orders += got
            if until:
                pauses.pop(src, None)
                notes.append(f"✅ {name} снова отвечает, радар продолжает работу.")
        except SourceError as err:
            resume = now + ERROR_PAUSE
            pauses[src] = resume.isoformat(timespec="minutes")
            log(f"{name}: {err}. Пауза до {resume:%H:%M}")
            notes.append(f"⚠️ {name} ответил ошибкой: {err}.\n"
                         f"Ничего не обхожу, следующая попытка в {resume:%H:%M}.")
    return orders, notes


def run_once(force=False):
    s = read_settings()
    env = load_env()
    state = load_json("state.json", {})
    now = datetime.now()

    last = state.get("last_run")
    if not force and last and now - datetime.fromisoformat(last) < timedelta(minutes=s["interval"]) - timedelta(seconds=30):
        return  # ещё рано: Планировщик стучится каждые 5 минут, частоту решает settings.txt
    state["last_run"] = now.isoformat(timespec="seconds")
    save_json("state.json", state)

    seen = load_json("seen.json", {})
    kw, stop = compile_patterns("keywords.txt"), compile_patterns("stop.txt")
    orders, notes = collect(s, state, now)

    queue = state.setdefault("queue", [])
    if s["telegram"]:
        queue += notes
    new, rows = 0, []
    for o in reversed(orders):  # от старых к новым
        ids = seen.setdefault(o["src"], [])
        if o["id"] in ids:
            continue
        ids.append(o["id"])
        if not matches(o, kw, stop, s):
            continue
        rows.append(o)  # в таблицу попадают и заказы первого запуска
        new += 1
        if s["telegram"] and state.get("seeded", {}).get(o["src"]):
            queue.append(format_order(o))
    for o in rows:
        if o["src"] == "fl":
            time.sleep(s["pause_sec"])
            try:
                fl_details(o)
            except SourceError as err:
                log(f"FL.ru: не открыл страницу заказа {o['id']}: {err}")
    try:
        removed = update_table(rows, orders, s, state, now)
    except PermissionError:
        log("orders.csv открыт в Excel — не могу дописать, попробую в следующий раз")
        save_json("state.json", state)
        return  # seen.json не сохраняем, чтобы эти заказы не потерялись
    for src in s["exchanges"]:
        if seen.get(src):
            state.setdefault("seeded", {})[src] = True
        seen[src] = seen.get(src, [])[-5000:]
    save_json("seen.json", seen)
    log(f"Новых подходящих: {new}, убрано неактуальных: {removed}")

    if not s["telegram"]:
        queue = []
    elif queue and not in_quiet_hours(s["quiet"], now):
        sent = 0
        try:
            for msg in queue:
                tg_send(env, msg)
                sent += 1
                time.sleep(1)
        except Exception as err:  # noqa: BLE001
            log(f"Не удалось отправить в Telegram: {err}")
        queue = queue[sent:]
        log(f"Отправлено в Telegram: {sent}")
    elif queue:
        log("Тихие часы: сообщения ждут в очереди")
    state["queue"] = queue[-200:]
    save_json("state.json", state)


TABLE_HEAD = ["Добавлен", "Биржа", "Номер", "Задание", "Бюджет", "Бюджет, ₽ (число)", "Срок",
              "Заказчик", "О заказчике", "Профиль заказчика", "Контакты из текста",
              "Что сделать", "Ссылка", "Актуален до"]
CLOSED_HEAD = ["Убран", "Биржа", "Номер", "Задание", "Причина", "Ссылка"]
DT = "%d.%m.%Y %H:%M"


def _read_csv(name):
    import csv
    path = P(name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _write_csv(name, head, rows):
    """Целиком переписываем через временный файл (Excel открывает orders.csv двойным щелчком)."""
    import csv
    tmp = P(name + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(head)
        for r in rows:
            w.writerow([r.get(h, "") for h in head])
    os.replace(tmp, P(name))  # PermissionError, если файл открыт в Excel


def order_row(o, now):
    top = o.get("budget_max") or o.get("budget_min")
    desc = o["description"].strip()
    return {"Добавлен": f"{now:{DT}}", "Биржа": "FL.ru" if o["src"] == "fl" else "Kwork", "Номер": o["id"],
            "Задание": o["title"], "Бюджет": o["budget_text"], "Бюджет, ₽ (число)": int(top) if top else "",
            "Срок": o["deadline"], "Заказчик": o.get("client", ""), "О заказчике": o.get("client_info", ""),
            "Профиль заказчика": o.get("client_url", ""),
            "Контакты из текста": "; ".join(extract_contacts(f"{o['title']}\n{desc}")),
            "Что сделать": desc[:4000], "Ссылка": o["url"], "Актуален до": o.get("expires", "")}


def fl_is_closed(row):
    """Открываем страницу заказа FL.ru: удалён (404) или нет кнопки «Откликнуться» — закрыт."""
    req = urllib.request.Request(row["Ссылка"], headers={"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return "заказ удалён с FL.ru"
        raise SourceError(f"HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise SourceError(f"нет связи ({getattr(e, 'reason', e)})")
    if f'projectp{row["Номер"]}' not in body:
        raise why_no_data(body, "текста заказа")
    if "Откликнуться" not in body:
        return "заказ закрыт на FL.ru"
    return ""


def update_table(new_orders, seen_orders, s, state, now):
    """Добавляет новые заказы и убирает неактуальные. Убранные пишутся в closed.csv —
    по нему программа «Радар заказов» удаляет их из своей таблицы."""
    rows = _read_csv("orders.csv")
    if rows and set(TABLE_HEAD) - set(rows[0].keys()) - {"Актуален до", "Номер"}:
        os.replace(P("orders.csv"), P("orders_old.csv"))  # совсем старый формат — откладываем
        rows = []
    have = {(r.get("Биржа"), r.get("Номер")) for r in rows}
    for o in new_orders:
        r = order_row(o, now)
        if (r["Биржа"], r["Номер"]) not in have:
            rows.append(r)
    kwork_now = {o["id"]: o for o in seen_orders if o["src"] == "kwork"}

    checks = state.setdefault("fl_checked", {})
    fl_budget = 5  # не больше 5 проверок страниц FL.ru за запуск — бережём биржу
    keep, closed = [], []
    for r in rows:
        reason = ""
        try:
            added = datetime.strptime(r.get("Добавлен", ""), DT)
        except ValueError:
            added = now
        if now - added > timedelta(days=s["keep_days"]):
            reason = f"старше {s['keep_days']} дн."
        elif r.get("Биржа") == "Kwork":
            k = kwork_now.get(r.get("Номер"))
            if k is not None and not k.get("active", True):
                reason = "заказ закрыт на Kwork"
            exp = r.get("Актуален до") or (k or {}).get("expires", "")
            if not reason and exp:
                try:
                    if datetime.strptime(exp, DT) < now:
                        reason = "истёк срок приёма откликов на Kwork"
                except ValueError:
                    pass
        elif r.get("Биржа") == "FL.ru" and "fl" in s["exchanges"] and fl_budget > 0:
            last = checks.get(r.get("Номер"))
            if not last or now - datetime.fromisoformat(last) > timedelta(hours=s["recheck_hours"]):
                fl_budget -= 1
                time.sleep(s["pause_sec"])
                try:
                    reason = fl_is_closed(r)
                    checks[r.get("Номер")] = now.isoformat(timespec="minutes")
                except SourceError as err:
                    log(f"FL.ru: не проверил заказ {r.get('Номер')}: {err}")
                    fl_budget = 0  # биржа недовольна — остальные проверим в другой раз
        if reason:
            closed.append({"Убран": f"{now:{DT}}", "Биржа": r.get("Биржа"), "Номер": r.get("Номер"),
                           "Задание": r.get("Задание"), "Причина": reason, "Ссылка": r.get("Ссылка")})
        else:
            keep.append(r)

    _write_csv("orders.csv", TABLE_HEAD, keep)
    if closed:
        old = _read_csv("closed.csv")
        cutoff = now - timedelta(days=30)
        def recent(r):
            try:
                return datetime.strptime(r.get("Убран", ""), DT) > cutoff
            except ValueError:
                return False
        _write_csv("closed.csv", CLOSED_HEAD, [r for r in old if recent(r)] + closed)
        for c in closed:
            checks.pop(c["Номер"], None)
            log(f"Убран из таблицы: {c['Задание'][:60]} — {c['Причина']}")
    live = {r.get("Номер") for r in keep}
    state["fl_checked"] = {k: v for k, v in checks.items() if k in live}
    return len(closed)


def dry_run():
    s = read_settings()
    kw, stop = compile_patterns("keywords.txt"), compile_patterns("stop.txt")
    orders, notes = collect(s, {}, datetime.now(), dry=True)
    for n in notes:
        print(n)
    hits = [(o, h) for o in orders for h in [matches(o, kw, stop, s)] if h]
    print(f"\nВсего заказов: {len(orders)}, подходящих: {len(hits)}. Показываю до 10 последних:\n")
    for o, h in hits[:10]:
        print(format_plain(o, h) + "\n")
    print("Это пробный прогон: в Telegram ничего не отправлено, seen.json не изменён.")


def find_chat_id():
    env = load_env()
    token = env.get("TELEGRAM_BOT_TOKEN")
    if not token:
        sys.exit("Сначала впишите TELEGRAM_BOT_TOKEN в .env")
    res = tg_call(token, "getUpdates", {"limit": 100})
    if not res.get("ok"):
        sys.exit(f"Telegram: {res.get('description')}")
    chats = [u["message"]["chat"] for u in res["result"]
             if "message" in u and (u["message"].get("text") or "").startswith("/start")]
    if not chats:
        sys.exit("Не вижу /start. Напишите боту /start и запустите ещё раз.")
    chat = chats[-1]
    set_env_value("TELEGRAM_CHAT_ID", str(chat["id"]))
    print(f"chat id = {chat['id']} ({chat.get('first_name', '')} @{chat.get('username', '')}) — записан в .env")
    tg_send(load_env(), "🛰 Радар заказов подключён. Сюда будут приходить новые заказы.")


# ---------------------------------------------------------------- автозапуск Windows

def install_windows():
    if os.name != "nt":
        sys.exit("--install рассчитан на Windows (Планировщик заданий).")
    py = sys.executable
    pyw = os.path.join(os.path.dirname(py), "pythonw.exe")
    if os.path.exists(pyw):
        py = pyw  # без чёрного окна каждые 5 минут
    start = (datetime.now() + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:00")
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Радар заказов FL.ru + Kwork</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
      <Repetition><Interval>PT{MIN_INTERVAL_MIN}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </TimeTrigger>
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{html.escape(py)}</Command>
      <Arguments>"{html.escape(os.path.abspath(__file__))}"</Arguments>
      <WorkingDirectory>{html.escape(HERE)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""
    xml_path = P("radar_task.xml")
    with open(xml_path, "w", encoding="utf-16") as f:
        f.write(xml)
    r = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", xml_path, "/F"],
                       capture_output=True, text=True)
    os.remove(xml_path)
    print(r.stdout or r.stderr)
    if r.returncode == 0:
        print(f"Готово: задача «{TASK_NAME}» запускается каждые {MIN_INTERVAL_MIN} минут, "
              "частота проверок берётся из settings.txt. Журнал: radar.log")


def uninstall_windows():
    r = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True)
    print(r.stdout or r.stderr)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--dry-run":
        dry_run()
    elif arg == "--chat-id":
        find_chat_id()
    elif arg == "--test":
        tg_send(load_env(), "🛰 Проверка связи: радар заказов на месте.")
        print("Отправлено.")
    elif arg == "--install":
        install_windows()
    elif arg == "--uninstall":
        uninstall_windows()
    elif arg == "--now":
        run_once(force=True)
    else:
        run_once()
