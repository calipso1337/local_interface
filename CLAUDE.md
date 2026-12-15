# Инструкции для Claude

Контент-завод: вертикальные нарезки (1080×1920) из записей Twitch-стримов для TikTok/Shorts.
Владелец пишет по-русски и не программист: отвечать по-русски и просто.
Ролики присылать прямо в чат (SendUserFile), а также класть в «Склад нарезок» (ниже).

## Правила владельца
- Ничего никуда не публиковать (TikTok, YouTube и т. п.).
- Расписание (проверка каналов каждые 20 мин) включать только после явного «ок» владельца.
- Заголовки придумывать самому по смыслу момента: до 6 слов, капсом, без мата, смешно и по делу.
  Для этого режим `plan` → Claude читает `plan.md` и пишет `picks.json` → режим `render`.
- Канал сейчас — DangerLyoha (`channels.txt`). Stintik владелец счёл скучным.

## Установка в новой сессии
```bash
pip install -r requirements.txt
```
Нужен ffmpeg с libass (`ffmpeg -filters | grep subtitles`). HF_HUB_DISABLE_XET=1 ставится в `factory/config.py`.
Сеть среды должна пускать: www.twitch.tv, gql.twitch.tv, usher.ttvnw.net, vod-secure/vod-metro/vod-pop-secure.twitch.tv,
production.assets.clips.twitchcdn.net, clips-media-assets2.twitch.tv и серверы `*.cloudfront.net`
(Twitch их меняет; маску добавляет владелец в настройках среды), huggingface.co.

## Запуск
```bash
python run.py plan          # кандидаты → work/КАНАЛ/VOD/plan.md (расшифровки 30 моментов)
python run.py render        # монтаж по work/КАНАЛ/VOD/picks.json
python run.py               # авто-режим (без Claude, заголовки хуже)
```
`picks.json`: список `{start, end, title, why, clip?}` (секунды в записи; clip — slug клипа зрителей).
Длинная расшифровка кэшируется по 20 минут (`transcript_partNNN.json`) — переживает перезапуск контейнера.
`FACTORY_WORK=...` — другая рабочая папка (для параллельных запусков), `KEEP_WORK=1` — не чистить work.

## Склад нарезок (программа для роликов)
Артефакт «Склад нарезок»: slug `8ab49a31-4ba5-4f2f-99e7-b8334a17e8bc`, https://claude.ai/artifact/J8RQMiiKAAG789AUR4RYmy
(страница — `vault/index.html`). Видео — ассеты (upload_asset, до 32 МБ на файл: больше — пережать двухпроходным
libx264 до ~29 МБ). Записи — db, коллекция `items`, документ на ролик:
`{folder:"Нарезки/КАНАЛ/ДАТА", type:"video", channel, date, title, caption (описание для TikTok с хэштегами),
why, source:"https://www.twitch.tv/videos/VOD?t=Ns", timecode:"Ч:ММ:СС", duration, url:"/_blob/ID", order, status:"готово", addedAt}`.
Папка — любой путь через «/», сюда можно складывать данные и из других задач (type:"note" — без видео).
Статус «опубликовано» владелец ставит сам кнопкой.

### Разработка интерфейса склада
Исходник страницы живёт только здесь — `vault/index.html` (артефакт — его копия). Порядок:
1. `get_artifact` → взять `version`; если живая версия новее файла (`read_artifact` и сравнить) — сначала
   перенести её изменения в `vault/index.html`, чтобы ничего не затереть.
2. Править `vault/index.html`.
3. Опубликовать: `publish_files` со slug выше, `base_version` = живая версия,
   `files: [{as:"index.html", path:"<абсолютный путь>/vault/index.html"}]`.
4. Закоммитить `vault/index.html` с понятным сообщением.
Данные (ролики, статусы) хранятся в базе артефакта, а не в репозитории: при правке страницы
сохранять формат документов `items` (см. выше) и не ломать `onSnapshot`/кнопку статуса.

## Известное
- Видео в репозиторий не коммитить (`out/**/*.mp4` в .gitignore), только `list.md`.
- Если в нижней части ролика меню игры/загрузка — момент лучше заменить.
- В режиме «вебка на весь кадр» заголовок может перекрывать алерты донатов.
