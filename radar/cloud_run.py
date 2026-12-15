#!/usr/bin/env python3
"""Облачный прогон радара для базы программы «Радар заказов».

  python3 cloud_run.py ТЕКУЩИЕ_ЗАКАЗЫ.txt ПАПКА_ВЫВОДА

ТЕКУЩИЕ_ЗАКАЗЫ.txt — выгрузка коллекции orders (db_list as_file: по JSON-объекту на строку,
поля id, data, version). Скрипт сам ничего в базу не пишет, а готовит:
  ПАПКА/new/<id>.json  — новые заказы (db_write_files, op "set", без ifVersion)
  ПАПКА/ops.json       — правки существующих: [{op: "delete"|"update", path, ifVersion, data?}]
  ПАПКА/meta.json      — итог прогона для шапки программы (doc "meta/last", op "set")
Фильтры, бюджет и правила очистки — из settings.txt, keywords.txt, stop.txt рядом со скриптом.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import radar  # noqa: E402

MAX_FL_DETAILS = 10   # новых заказов FL.ru, для которых открываем страницу за прогон
MAX_FL_CHECKS = 5     # проверок «не закрыт ли» FL.ru за прогон


def load_existing(path):
    docs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if isinstance(j.get("data"), dict) and j.get("id"):
                docs.append({"id": str(j["id"]), "data": j["data"], "version": j.get("version")})
    return docs


def to_doc(o, now):
    top = o.get("budget_max") or o.get("budget_min")
    desc = o["description"].strip()
    exp = 0
    if o.get("expires"):
        try:
            exp = int(datetime.strptime(o["expires"], radar.DT).timestamp() * 1000)
        except ValueError:
            pass
    return {"src": o["src"], "id": o["id"], "title": o["title"], "budget": o["budget_text"],
            "budgetNum": int(top) if top else 0, "deadline": o["deadline"],
            "client": o.get("client", ""), "clientInfo": o.get("client_info", ""), "clientUrl": o.get("client_url", ""),
            "contacts": radar.extract_contacts(f"{o['title']}\n{desc}"), "task": desc[:4000], "url": o["url"],
            "added": f"{now:{radar.DT}}", "addedAt": int(now.timestamp() * 1000), "expiresAt": exp,
            "status": "new", "note": ""}


def main(existing_path, out):
    os.makedirs(os.path.join(out, "new"), exist_ok=True)
    now = datetime.now()
    s = radar.read_settings()
    kw, stop = radar.compile_patterns("keywords.txt"), radar.compile_patterns("stop.txt")
    existing = load_existing(existing_path)
    have = {d["id"] for d in existing}

    # 1. Биржи. Ошибка или капча — ничего не обходим, эта биржа ждёт следующего часа.
    s["kwork_pages"] = max(s["kwork_pages"], 2)
    orders, notes = radar.collect(s, {}, now)
    errors = [n.split("\n")[0].replace("⚠️ ", "") for n in notes if n.startswith("⚠️")]

    # 2. Новые подходящие
    new = []
    for o in orders:
        doc_id = f"{o['src']}-{o['id']}"
        if doc_id in have or not radar.matches(o, kw, stop, s):
            continue
        new.append(o)
        have.add(doc_id)
    fl_left = MAX_FL_DETAILS
    for o in new:
        if o["src"] == "fl" and fl_left > 0 and not any("FL.ru" in e for e in errors):
            fl_left -= 1
            time.sleep(s["pause_sec"])
            try:
                radar.fl_details(o)
            except radar.SourceError as err:
                errors.append(f"FL.ru: страница заказа {o['id']}: {err}")
                fl_left = 0
        with open(os.path.join(out, "new", f"{o['src']}-{o['id']}.json"), "w", encoding="utf-8") as f:
            json.dump(to_doc(o, now), f, ensure_ascii=False)

    # 3. Неактуальные
    kwork_now = {o["id"]: o for o in orders if o["src"] == "kwork"}
    ms = lambda t: int(t.timestamp() * 1000)  # noqa: E731
    now_ms = ms(now)
    ops, removed, checks = [], 0, MAX_FL_CHECKS
    for d in existing:
        x, reason = d["data"], ""
        if x.get("addedAt") and now_ms - x["addedAt"] > s["keep_days"] * 86400000:
            reason = f"старше {s['keep_days']} дн."
        elif x.get("expiresAt") and x["expiresAt"] < now_ms:
            reason = "истёк срок приёма откликов на Kwork"
        elif x.get("src") == "kwork" and x.get("id") in kwork_now and not kwork_now[x["id"]].get("active", True):
            reason = "заказ закрыт на Kwork"
        elif (x.get("src") == "fl" and checks > 0 and not x.get("closed")
              and now_ms - (x.get("checkedAt") or x.get("addedAt") or 0) > s["recheck_hours"] * 3600000
              and not any("FL.ru" in e for e in errors)):
            checks -= 1
            time.sleep(s["pause_sec"])
            try:
                reason = radar.fl_is_closed({"Ссылка": x.get("url", ""), "Номер": x.get("id", "")})
                if not reason:
                    ops.append({"op": "update", "path": f"orders/{d['id']}", "ifVersion": d["version"],
                                "data": {"checkedAt": now_ms}})
            except radar.SourceError as err:
                errors.append(f"FL.ru: проверка заказа {x.get('id')}: {err}")
                checks = 0
        if not reason:
            continue
        if x.get("status") in ("wrote", "work"):
            if not x.get("closed"):
                ops.append({"op": "update", "path": f"orders/{d['id']}", "ifVersion": d["version"],
                            "data": {"closed": reason}})
        else:
            ops.append({"op": "delete", "path": f"orders/{d['id']}", "ifVersion": d["version"]})
            removed += 1
    with open(os.path.join(out, "ops.json"), "w", encoding="utf-8") as f:
        json.dump(ops, f, ensure_ascii=False)

    meta = {"at": f"{now:{radar.DT}}", "atMs": now_ms, "found": len(orders), "added": len(new),
            "removed": removed, "errors": errors[:5]}
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    print(json.dumps(meta, ensure_ascii=False))
    print(f"новых файлов: {len(new)}, правок: {len(ops)}")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    main(sys.argv[1], sys.argv[2])
