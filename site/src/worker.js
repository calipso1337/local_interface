// Рабочая база — отдельный сайт на Cloudflare Workers.
// Файлы и записи лежат в хранилище R2 (привязка FILES):
//   items/<id>.json        — запись (ролик, картинка, таблица, ссылка, папка…)
//   files/<id>/<имя файла> — сам файл, отдаётся по адресу /f/<id>/<имя файла>
// Секреты (задаются в настройках Worker): SITE_PASSWORD — пароль для входа на сайт,
// UPLOAD_TOKEN — ключ для Claude (загрузка через API и адрес коннектора /mcp/<UPLOAD_TOKEN>).
import PAGE from "./index.html";

const enc = new TextEncoder();
const TYPES = ["video", "image", "table", "text", "program", "file", "link", "note", "folder"];
const KIND = { video: "ролик", image: "картинка", table: "таблица", text: "текст", program: "программа", file: "файл", link: "ссылка", note: "заметка", folder: "папка" };
const MIME = { mp4: "video/mp4", mov: "video/quicktime", webm: "video/webm", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
  gif: "image/gif", webp: "image/webp", svg: "image/svg+xml", pdf: "application/pdf", txt: "text/plain; charset=utf-8",
  md: "text/markdown; charset=utf-8", csv: "text/csv; charset=utf-8", json: "application/json", html: "text/html; charset=utf-8",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  zip: "application/zip", py: "text/x-python; charset=utf-8", js: "text/javascript; charset=utf-8", mp3: "audio/mpeg" };
// Эти типы браузер мог бы выполнить как страницу сайта — отдаём их только как вложение
const RISKY = /^(text\/html|image\/svg|application\/xhtml|text\/xml|application\/xml)/;

const json = (d, status = 200, h = {}) => new Response(JSON.stringify(d), { status,
  headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...h } });
const err = (msg, status = 400) => json({ error: msg }, status);

async function hmac(secret, msg) {
  const k = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return [...new Uint8Array(await crypto.subtle.sign("HMAC", k, enc.encode(msg)))].map(b => b.toString(16).padStart(2, "0")).join("");
}
function same(a, b) {
  a = String(a); b = String(b);
  if (a.length !== b.length) return false;
  let r = 0; for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}
const cookie = (req, name) => {
  for (const c of (req.headers.get("cookie") || "").split(/;\s*/)) { const i = c.indexOf("="); if (c.slice(0, i) === name) return c.slice(i + 1); }
  return "";
};
const sessionValue = env => hmac(env.SITE_PASSWORD, "rabochaya-baza-session-v1");
async function isOwner(req, env) { const c = cookie(req, "rb"); return !!c && same(c, await sessionValue(env)); }
function isBot(req, env) {
  const a = req.headers.get("authorization") || "";
  return a.startsWith("Bearer ") && same(a.slice(7).trim(), env.UPLOAD_TOKEN);
}

const newId = () => Date.now().toString(36) + "-" + crypto.randomUUID().slice(0, 8);
const goodId = id => /^[A-Za-z0-9_-]{1,80}$/.test(id);
const cleanFileName = n => String(n || "").replace(/[\/\\\u0000-\u001f<>:"|?*]/g, " ").replace(/\s+/g, " ").trim().replace(/^\.+/, "").slice(0, 120) || "файл";
const cleanFolder = f => String(f || "").split("/").map(s => s.trim()).filter(Boolean).join("/").slice(0, 300);
const mimeOf = name => MIME[String(name).split(".").pop().toLowerCase()] || "application/octet-stream";
const fileKey = (id, name) => `files/${id}/${name}`;
const fileUrl = (id, name) => `/f/${id}/${encodeURIComponent(name)}`;

async function listItems(env) {
  const keys = [];
  let cursor;
  do {
    const page = await env.FILES.list({ prefix: "items/", cursor });
    keys.push(...page.objects.map(o => o.key));
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  const out = [];
  for (let i = 0; i < keys.length; i += 50) {
    const part = await Promise.all(keys.slice(i, i + 50).map(async k => { const o = await env.FILES.get(k); return o ? o.json().catch(() => null) : null; }));
    out.push(...part.filter(Boolean));
  }
  return out;
}
async function getItem(env, id) { const o = await env.FILES.get(`items/${id}.json`); return o ? o.json() : null; }
const putItem = (env, it) => env.FILES.put(`items/${it.id}.json`, JSON.stringify(it), { httpMetadata: { contentType: "application/json" } });

// Поля записи, которые можно задавать снаружи
const FIELDS = ["folder", "type", "title", "caption", "why", "url", "fileName", "channel", "date", "source", "timecode",
  "duration", "order", "status", "addedAt", "cover"];
function pick(src) {
  const it = {};
  for (const f of FIELDS) if (src[f] !== undefined && src[f] !== null && src[f] !== "") it[f] = src[f];
  for (const f of ["title", "caption", "why", "channel", "date", "source", "timecode", "status", "addedAt", "fileName"])
    if (it[f] !== undefined) it[f] = String(it[f]).slice(0, f === "caption" ? 20000 : 2000);
  for (const f of ["order", "duration"]) if (it[f] !== undefined) { const n = Number(it[f]); n === n ? it[f] = n : delete it[f]; }
  if (it.folder !== undefined) it.folder = cleanFolder(it.folder);
  return it;
}
function checkUrl(u) {
  if (u === undefined) return true;
  return typeof u === "string" && (u.startsWith("https://") || /^\/f\/[A-Za-z0-9_-]+\/[^/]+$/.test(u));
}

async function createItem(env, body) {
  const it = pick(body);
  if (!TYPES.includes(it.type)) throw new Error("type должен быть одним из: " + TYPES.join(", "));
  if (!it.folder) throw new Error("нужна папка (folder), например «Данил/Итоги года»");
  if (it.type !== "folder" && !it.title && !it.fileName) throw new Error("нужен заголовок (title)");
  if (!checkUrl(it.url)) throw new Error("url должен начинаться с https:// или быть адресом загруженного файла /f/…");
  if (it.url?.startsWith("/f/")) {
    const [, , id, name] = it.url.split("/");
    if (!(await env.FILES.head(fileKey(id, decodeURIComponent(name))))) throw new Error("файл по адресу " + it.url + " не найден — сначала загрузите его");
    it.fileName ||= decodeURIComponent(name);
  }
  const id = body.id && goodId(String(body.id)) ? String(body.id) : newId();
  if (it.type === "video" && !it.status) it.status = "готово";
  it.addedAt ||= new Date().toISOString().slice(0, 10);
  it.id = id;
  await putItem(env, it);
  return it;
}

async function saveFile(env, id, name, body, type) {
  name = cleanFileName(name);
  await env.FILES.put(fileKey(id, name), body, { httpMetadata: { contentType: type && type !== "application/x-www-form-urlencoded" ? type : mimeOf(name) } });
  return { id, fileName: name, url: fileUrl(id, name) };
}

async function deleteItem(env, id) {
  const it = await getItem(env, id);
  if (!it) return false;
  // файлы, загруженные к этой записи
  const page = await env.FILES.list({ prefix: `files/${id}/` });
  for (const o of page.objects) await env.FILES.delete(o.key);
  if (it.url?.startsWith("/f/")) { const [, , fid, name] = it.url.split("/"); await env.FILES.delete(fileKey(fid, decodeURIComponent(name))); }
  await env.FILES.delete(`items/${id}.json`);
  return true;
}

async function serveFile(req, env, id, name, download) {
  const obj = await env.FILES.get(fileKey(id, name), { range: req.headers, onlyIf: req.headers });
  if (!obj) return new Response("Файл не найден", { status: 404 });
  const h = new Headers();
  obj.writeHttpMetadata(h);
  h.set("etag", obj.httpEtag);
  h.set("accept-ranges", "bytes");
  h.set("cache-control", "private, max-age=604800");
  h.set("x-content-type-options", "nosniff");
  const type = h.get("content-type") || "";
  if (download || RISKY.test(type)) h.set("content-disposition", `attachment; filename="${name.replace(/[^\x20-\x7e]/g, "_").replace(/["\\]/g, "_")}"; filename*=UTF-8''${encodeURIComponent(name)}`);
  if (!obj.body) return new Response(null, { status: 304, headers: h });
  if (req.headers.has("range") && obj.range) {
    const r = obj.range, size = obj.size;
    const start = "suffix" in r ? size - r.suffix : (r.offset ?? 0);
    const end = "suffix" in r ? size - 1 : (r.length != null ? start + r.length - 1 : size - 1);
    h.set("content-range", `bytes ${start}-${end}/${size}`);
    h.set("content-length", String(end - start + 1));
    return new Response(obj.body, { status: 206, headers: h });
  }
  h.set("content-length", String(obj.size));
  return new Response(obj.body, { headers: h });
}

/* ===== Коннектор для Claude (MCP) ===== */
const MCP_INSTRUCTIONS = `Рабочая база — сайт владельца, где хранятся материалы, сделанные вместе с Claude, по папкам.
ВСЕГДА, как только в задаче получился материал (ролики, картинки/PNG, таблица, текст, сайт или страница, файл программы), сразу в том же ответе спроси владельца вопросом с вариантами (всплывающей панелью, если она есть): «В какую папку Рабочей базы положить …?» — 1–2 подходящие папки (рекомендуемую первой; узнай их через list_folders), «Новая папка …» и обязательно «Не добавлять». Без ответа ничего не добавляй. Черновики, логи и мелкие ответы не предлагай.
Основные папки: Максим, Костя, Данил, Общее. Нарезки Twitch: Данил/ТикТок/Нарезки/КАНАЛ/ДАТА.
Как добавить: маленький файл (до ~3 МБ: картинка, таблица, текст) — add_item с file_base64 и file_name. Большой файл (видео) — get_upload_url, затем загрузить файл командой curl из её ответа, затем add_item с uploaded_url. Материалы сохраняй ФАЙЛАМИ, а не ссылками: сайт или страницу — одним HTML-файлом со стилями и скриптами внутри (type "program"), документ — файлом (DOCX/PDF, type "text"), картинки — PNG (type "image"). type "link" не используй, если владелец прямо не попросил ссылку.`;

const TOOLS = [
  { name: "list_folders", description: "Список папок Рабочей базы и сколько в каждой материалов. Вызывай перед тем, как предложить владельцу папку.",
    inputSchema: { type: "object", properties: {} }, annotations: { readOnlyHint: true } },
  { name: "list_items", description: "Материалы в папке (и вложенных), можно с поиском по заголовку и описанию.",
    inputSchema: { type: "object", properties: { folder: { type: "string", description: "Путь через «/», например Данил/Итоги года. Пусто — все." },
      query: { type: "string" } } }, annotations: { readOnlyHint: true } },
  { name: "add_item", description: "Добавить материал в папку. Только после того, как владелец выбрал папку. Файл передай либо в file_base64 (+ file_name), либо адресом uploaded_url из get_upload_url. Для сайта — link_url.",
    inputSchema: { type: "object", required: ["folder", "type", "title"], properties: {
      folder: { type: "string", description: "Путь через «/», например Данил/ТикТок/Нарезки/DangerLyoha/2026-12-16" },
      type: { type: "string", enum: TYPES.filter(t => t !== "folder"), description: "video — ролик, image — картинка, table — таблица, text — текст, program — файл программы, file — другой файл, link — ссылка на сайт, note — заметка без файла" },
      title: { type: "string" }, caption: { type: "string", description: "Описание или текст (для ролика — описание для TikTok с хэштегами)" },
      why: { type: "string", description: "Почему это сделано / в чём суть" },
      file_base64: { type: "string", description: "Содержимое небольшого файла в base64 (до ~3 МБ)" },
      file_name: { type: "string", description: "Имя файла с расширением, например «01 Обложка.png»" },
      uploaded_url: { type: "string", description: "Адрес /f/… из get_upload_url, после загрузки файла" },
      link_url: { type: "string", description: "Для type link: адрес сайта https://…" },
      order: { type: "number", description: "Порядковый номер в папке" },
      channel: { type: "string" }, date: { type: "string" }, source: { type: "string", description: "Ссылка на источник (например, запись стрима с ?t=)" },
      timecode: { type: "string" }, duration: { type: "number", description: "Длительность ролика в секундах" } } } },
  { name: "get_upload_url", description: "Получить адрес для загрузки большого файла (видео). Загрузи файл командой curl из ответа (адрес действует 2 часа), потом вызови add_item с uploaded_url.",
    inputSchema: { type: "object", required: ["file_name"], properties: { file_name: { type: "string" }, content_type: { type: "string" } } } },
  { name: "create_folder", description: "Создать пустую папку (например, чтобы задать порядок).",
    inputSchema: { type: "object", required: ["folder"], properties: { folder: { type: "string" }, order: { type: "number" } } } },
  { name: "update_item", description: "Изменить поля материала (заголовок, описание, папку, порядок, статус «готово»/«опубликовано»).",
    inputSchema: { type: "object", required: ["id"], properties: { id: { type: "string" }, title: { type: "string" }, caption: { type: "string" },
      why: { type: "string" }, folder: { type: "string" }, order: { type: "number" }, status: { type: "string" } } } },
  { name: "delete_item", description: "Удалить материал и его файл. Только если владелец прямо попросил.",
    inputSchema: { type: "object", required: ["id"], properties: { id: { type: "string" } } }, annotations: { destructiveHint: true } },
];

function b64bytes(s) {
  const bin = atob(String(s).replace(/^data:[^,]*,/, "").replace(/\s+/g, ""));
  const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}
const norm = f => cleanFolder(f || "Без папки");

async function callTool(name, a, env, origin) {
  a ||= {};
  if (name === "list_folders") {
    const items = await listItems(env), counts = {};
    for (const it of items) {
      const p = norm(it.folder).split("/");
      for (let i = 1; i <= p.length; i++) { const k = p.slice(0, i).join("/"); counts[k] = (counts[k] || 0) + (it.type === "folder" ? 0 : 1); }
    }
    const keys = Object.keys(counts).sort((x, y) => x.localeCompare(y, "ru"));
    return keys.length ? keys.map(k => `${k} — ${counts[k]}`).join("\n") : "Папок пока нет. Основные папки: Максим, Костя, Данил, Общее.";
  }
  if (name === "list_items") {
    const f = a.folder ? norm(a.folder) : "", q = String(a.query || "").toLowerCase();
    const list = (await listItems(env)).filter(it => it.type !== "folder" && (!f || norm(it.folder) === f || norm(it.folder).startsWith(f + "/"))
      && (!q || [it.title, it.caption, it.fileName].join(" ").toLowerCase().includes(q)))
      .sort((x, y) => norm(x.folder).localeCompare(norm(y.folder)) || (x.order ?? 0) - (y.order ?? 0)).slice(0, 200);
    return list.length ? list.map(it => JSON.stringify({ id: it.id, folder: it.folder, type: it.type, title: it.title, fileName: it.fileName,
      url: it.url?.startsWith("/f/") ? origin + it.url : it.url, status: it.status, addedAt: it.addedAt })).join("\n") : "Ничего не найдено";
  }
  if (name === "add_item") {
    const body = { folder: a.folder, type: a.type, title: a.title, caption: a.caption, why: a.why, order: a.order, channel: a.channel,
      date: a.date, source: a.source, timecode: a.timecode, duration: a.duration };
    const id = newId();
    if (a.file_base64) {
      const bytes = b64bytes(a.file_base64);
      if (bytes.length > 25 * 1024 * 1024) throw new Error("файл слишком большой для base64 — используйте get_upload_url");
      const f = await saveFile(env, id, a.file_name || a.title, bytes, mimeOf(a.file_name || ""));
      body.url = f.url; body.fileName = f.fileName;
    } else if (a.uploaded_url) {
      body.url = String(a.uploaded_url).replace(origin, "");
    } else if (a.link_url) {
      body.url = a.link_url;
    }
    if (a.type === "link" && !body.url) throw new Error("для ссылки нужен link_url");
    body.id = id;
    const it = await createItem(env, body);
    return `Добавлено в «${it.folder}»: ${it.title || it.fileName} (id ${it.id}). Рабочая база: ${origin}/`;
  }
  if (name === "get_upload_url") {
    const id = newId(), fname = cleanFileName(a.file_name), exp = Date.now() + 2 * 3600 * 1000;
    const sig = await hmac(env.UPLOAD_TOKEN, `${id}/${fname}|${exp}`);
    const up = `${origin}/api/up/${id}/${encodeURIComponent(fname)}?exp=${exp}&sig=${sig}`;
    return JSON.stringify({ upload_url: up, uploaded_url: fileUrl(id, fname),
      how: `curl -sS --fail -X PUT -H "content-type: ${a.content_type || mimeOf(fname).split(";")[0]}" --data-binary @"ПУТЬ_К_ФАЙЛУ" "${up}"`,
      then: "После загрузки вызови add_item с uploaded_url. Если curl не может достучаться до сайта, попроси владельца разрешить домен " + new URL(origin).host + " в настройках сети для кода." });
  }
  if (name === "create_folder") {
    const it = await createItem(env, { type: "folder", folder: a.folder, order: a.order, id: "folder-" + (await hmac("f", cleanFolder(a.folder))).slice(0, 16) });
    return `Папка «${it.folder}» есть`;
  }
  if (name === "update_item") {
    const it = await getItem(env, a.id);
    if (!it) throw new Error("нет материала с id " + a.id);
    const ch = pick({ title: a.title, caption: a.caption, why: a.why, folder: a.folder, order: a.order, status: a.status });
    await putItem(env, { ...it, ...ch });
    return "Изменено";
  }
  if (name === "delete_item") return (await deleteItem(env, a.id)) ? "Удалено" : "Нет такого материала";
  throw new Error("Нет такого инструмента: " + name);
}

async function mcp(req, env, origin) {
  if (req.method !== "POST") return new Response(null, { status: 405, headers: { allow: "POST" } });
  let msg; try { msg = await req.json(); } catch { return json({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }, 400); }
  const one = async m => {
    if (!m || m.id === undefined || m.id === null) return null;            // уведомление — ответа не нужно
    const ok = result => ({ jsonrpc: "2.0", id: m.id, result });
    switch (m.method) {
      case "initialize":
        return ok({ protocolVersion: m.params?.protocolVersion || "2025-06-18", capabilities: { tools: {} },
          serverInfo: { name: "rabochaya-baza", title: "Рабочая база", version: "1.0.0" }, instructions: MCP_INSTRUCTIONS });
      case "ping": return ok({});
      case "tools/list": return ok({ tools: TOOLS });
      case "tools/call":
        try { return ok({ content: [{ type: "text", text: await callTool(m.params?.name, m.params?.arguments, env, origin) }] }); }
        catch (e) { return ok({ content: [{ type: "text", text: "Ошибка: " + (e?.message || e) }], isError: true }); }
      default: return { jsonrpc: "2.0", id: m.id, error: { code: -32601, message: "Method not found" } };
    }
  };
  if (Array.isArray(msg)) { const r = (await Promise.all(msg.map(one))).filter(Boolean); return r.length ? json(r) : new Response(null, { status: 202 }); }
  const r = await one(msg);
  return r ? json(r) : new Response(null, { status: 202 });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url), p = url.pathname, origin = url.origin;
    if (!env.SITE_PASSWORD || !env.UPLOAD_TOKEN) {
      if (p === "/") return new Response(PAGE, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
      return err("Сайт ещё не настроен: добавьте секреты SITE_PASSWORD и UPLOAD_TOKEN в настройках Worker", 503);
    }
    if (p === "/" || p === "/index.html")
      return new Response(PAGE, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store",
        "x-content-type-options": "nosniff", "referrer-policy": "same-origin", "x-frame-options": "DENY" } });

    // коннектор Claude: /mcp/<UPLOAD_TOKEN>
    if (p.startsWith("/mcp/")) {
      if (!same(decodeURIComponent(p.slice(5).replace(/\/$/, "")), env.UPLOAD_TOKEN)) return new Response("Not found", { status: 404 });
      return mcp(req, env, origin);
    }

    // загрузка по подписанной ссылке (из get_upload_url)
    let m = p.match(/^\/api\/up\/([A-Za-z0-9_-]+)\/([^/]+)$/);
    if (m && req.method === "PUT") {
      const name = cleanFileName(decodeURIComponent(m[2])), exp = Number(url.searchParams.get("exp"));
      if (!(exp > Date.now()) || !same(url.searchParams.get("sig") || "", await hmac(env.UPLOAD_TOKEN, `${m[1]}/${name}|${exp}`)))
        return err("Ссылка для загрузки неверна или устарела — получите новую", 403);
      if (!req.body) return err("Пустой файл");
      return json(await saveFile(env, m[1], name, req.body, req.headers.get("content-type")));
    }

    // файлы
    m = p.match(/^\/f\/([A-Za-z0-9_-]+)\/([^/]+)$/);
    if (m && (req.method === "GET" || req.method === "HEAD")) {
      if (!(await isOwner(req, env)) && !isBot(req, env)) return new Response("Нужно войти на сайт", { status: 401 });
      return serveFile(req, env, m[1], decodeURIComponent(m[2]), url.searchParams.has("dl"));
    }

    // вход и выход
    if (p === "/api/login" && req.method === "POST") {
      let pw = ""; try { pw = (await req.json()).password; } catch {}
      if (!same(String(pw || ""), env.SITE_PASSWORD)) { await new Promise(r => setTimeout(r, 800)); return err("Неверный пароль", 401); }
      return json({ ok: true }, 200, { "set-cookie": `rb=${await sessionValue(env)}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=31536000` });
    }
    if (p === "/api/logout" && req.method === "POST")
      return json({ ok: true }, 200, { "set-cookie": "rb=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0" });

    if (!p.startsWith("/api/")) return new Response("Не найдено", { status: 404 });
    const owner = await isOwner(req, env), bot = isBot(req, env);
    if (!owner && !bot) return err("Нужно войти", 401);
    // защита от чужих сайтов: менять данные из браузера можно только со своей страницы
    if (owner && !bot && req.method !== "GET" && req.headers.get("origin") && req.headers.get("origin") !== origin) return err("Запрещено", 403);

    try {
      if (p === "/api/items" && req.method === "GET") return json({ items: await listItems(env) });
      if (p === "/api/items" && req.method === "POST") return json(await createItem(env, await req.json()));
      m = p.match(/^\/api\/items\/([A-Za-z0-9_-]+)$/);
      if (m && req.method === "PATCH") {
        const it = await getItem(env, m[1]); if (!it) return err("Нет такого материала", 404);
        const ch = pick(await req.json()); delete ch.type;
        if (!checkUrl(ch.url)) return err("Неверный url");
        const next = { ...it, ...ch }; await putItem(env, next); return json(next);
      }
      if (m && req.method === "DELETE") return (await deleteItem(env, m[1])) ? json({ ok: true }) : err("Нет такого материала", 404);
      // прямая загрузка файла с ключом: PUT /api/files/<имя файла>
      m = p.match(/^\/api\/files\/([^/]+)$/);
      if (m && req.method === "PUT") {
        if (!req.body) return err("Пустой файл");
        return json(await saveFile(env, newId(), decodeURIComponent(m[1]), req.body, req.headers.get("content-type")));
      }
      if (p === "/api/folders" && req.method === "GET") return json({ text: await callTool("list_folders", {}, env, origin) });
    } catch (e) { return err(String(e?.message || e)); }
    return err("Не найдено", 404);
  },
};
