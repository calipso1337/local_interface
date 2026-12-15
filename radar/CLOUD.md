# Облачная проверка бирж для «Радара заказов»

Запускается задачей по расписанию раз в час (новая сессия Claude). Ничего не публикует,
пишет только в базу артефакта «Радар заказов» (slug `0dfeaf37-124e-4662-978e-c18080ddf81e`).

Шаги:
1. `git clone --depth 1 -b radar https://github.com/calipso1337/local_inrerface radar_src`
2. db_list (slug выше, collection `orders`, as_file: true) — путь к файлу из ответа.
3. `python3 radar_src/radar/cloud_run.py <файл> /home/user/radar_out`
4. Файлы `radar_out/new/*.json` → db_write_files, op `set`, path `orders/<имя файла без .json>`
   (по 50 за вызов, файлы держать в рабочей папке, не в /tmp).
5. `radar_out/ops.json` → db_write, по 50 операций за вызов (op, path, ifVersion, data). При конфликте версии эту операцию пропустить.
6. `radar_out/meta.json` → db_write_files, op `set`, path `meta/last` (ifVersion — версия meta/last из db_get, если документ есть).

Фильтры: keywords.txt, stop.txt, settings.txt (бюджет от 4000 ₽, хранить 7 дней).
Если биржа ответила ошибкой или капчей — ничего не обходить, просто записать meta и закончить.
