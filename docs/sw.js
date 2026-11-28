// DAYBREAK Service Worker(P4、P5 で settings を追加)
// - news.json と画面(HTML)はネット優先。つながらないときだけ前回の内容を返す
// - CSS・JS・アイコンはキャッシュを先に返し、裏で更新する
// 画面のファイルを変えたら VERSION を上げる(古いキャッシュが消える)
const VERSION = "daybreak-v2";
const SHELL = [
  "./",
  "index.html",
  "style.css",
  "app.js",
  "settings.js",
  "manifest.webmanifest",
  "icons/icon-192.png",
  "icons/favicon-32.png",
  "icons/icon.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(VERSION).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// キャッシュから返したことを画面に伝えるためのヘッダーを付ける
async function markCached(response) {
  const headers = new Headers(response.headers);
  headers.set("x-daybreak-cache", "1");
  return new Response(await response.blob(), { status: response.status, statusText: response.statusText, headers });
}

async function networkFirst(request, cacheKey) {
  const cache = await caches.open(VERSION);
  try {
    const fresh = await fetch(request);
    if (fresh.ok) cache.put(cacheKey, fresh.clone());
    return fresh;
  } catch (err) {
    const cached = await cache.match(cacheKey);
    if (cached) return markCached(cached);
    throw err;
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(VERSION);
  const cached = await cache.match(request);
  const update = fetch(request)
    .then((res) => { if (res.ok) cache.put(request, res.clone()); return res; })
    .catch(() => null);
  return cached || (await update) || Response.error();
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return; // 記事リンクなど外部には触らない

  if (url.pathname.endsWith("/news.json") || url.pathname.endsWith("/settings.json")) {
    // ?t=... の付いた URL でも同じキーで保存する
    const name = url.pathname.endsWith("/news.json") ? "news.json" : "settings.json";
    event.respondWith(networkFirst(req, new URL(name, self.registration.scope).href));
  } else if (req.mode === "navigate") {
    event.respondWith(networkFirst(req, new URL("./", self.registration.scope).href));
  } else {
    event.respondWith(staleWhileRevalidate(req));
  }
});
