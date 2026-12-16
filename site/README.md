# Рабочая база — отдельный сайт (Cloudflare)

Сайт с паролем. Файлы и записи хранятся в вашем хранилище Cloudflare R2, а не у Claude.
Claude загружает материалы через коннектор: адрес `https://АДРЕС-САЙТА/mcp/КЛЮЧ`.

- `src/worker.js` — сервер: вход, файлы, API, коннектор для Claude.
- `src/index.html` — страница сайта (правится здесь, Cloudflare выкладывает сама после пуша).
- `wrangler.jsonc` — настройки: имя `rabochaya-baza`, хранилище R2 `rabochaya-baza`.

## Настройка (один раз)
1. Зарегистрироваться на https://dash.cloudflare.com.
2. **R2 Object Storage** → включить R2 (бесплатный план, нужна карта) → **Create bucket** → имя `rabochaya-baza`.
3. **Workers & Pages** → **Create** → **Import a repository** → подключить GitHub → репозиторий `local_interface`.
   - Project name: `rabochaya-baza`
   - Path (Root directory): `site`
   - Deploy command: `npx wrangler deploy` (Build command — пусто)
   - Ветка: та, где лежит папка `site` (сейчас `claude/funny-babbage-ujl7l6`, позже — `main`).
4. Открыть созданный Worker → **Settings → Variables and Secrets** → добавить два **Secret**:
   - `SITE_PASSWORD` — пароль для входа на сайт;
   - `UPLOAD_TOKEN` — ключ для Claude (длинная случайная строка).
5. Сайт: `https://rabochaya-baza.<ваш-поддомен>.workers.dev`.
6. claude.ai → **Настройки → Коннекторы → Добавить свой коннектор**: имя «Рабочая база»,
   адрес `https://rabochaya-baza.<ваш-поддомен>.workers.dev/mcp/<UPLOAD_TOKEN>`.
7. Для больших файлов из чатов: **Настройки → Возможности** → сеть для выполнения кода → разрешить домен сайта.

## API (для скриптов и Claude Code)
Все запросы с заголовком `Authorization: Bearer <UPLOAD_TOKEN>`.
- `PUT /api/files/<имя файла>` (тело — файл) → `{url:"/f/ID/имя"}`
- `POST /api/items` — запись `{folder, type, title, caption?, why?, url?, order?, channel?, date?, source?, timecode?, duration?}`
- `GET /api/items`, `PATCH /api/items/<id>`, `DELETE /api/items/<id>`
Типы: video, image, table, text, program, file, link, note, folder (пустая папка с `order`).

## Проверка у себя
```bash
cd site && npm install
printf 'SITE_PASSWORD=test\nUPLOAD_TOKEN=tok\n' > .dev.vars
npx wrangler dev
```
