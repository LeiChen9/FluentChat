// Service worker: static shell cache + Web Push.
// API and private media stay network-only; only same-origin static files are cached.
const CACHE_PREFIX = "fluentchat-static-";
const CACHE = `${CACHE_PREFIX}20261218-03`;

const SHELL = [
  "/index.html",
  "/manifest.json",
  "/css/app.css?v=20261218-02",
  "/js/app.js?v=20261218-04",
  "/js/net.js?v=2",
  "/js/live.js?v=20261218-02",
  "/js/moments.js?v=20261218-02",
  "/js/personas.js?v=20261218-01",
  "/js/calls.js?v=20261218-01",
  "/js/class.js?v=20261218-01",
  "/js/intro.js?v=13",
  "/js/platform.js?v=2",
  "/js/dom.js?v=1",
  "/js/time.js?v=1",
  "/assets/FluentChat.png",
  "/assets/npc-cat.webp",
  "/assets/install-guide.png",
  "/assets/contacts/leo/contact.json",
  "/assets/contacts/chole/contact.json",
  "/assets/contacts/sam/contact.json",
  "/assets/contacts/Fiona/contact.json",
];

self.addEventListener("install", (e) => {
  e.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    // 单个资源失败不拖垮整个 SW（弱网下仍要能收推送、下次再补缓存）。
    await Promise.all(SHELL.map(async (url) => {
      try {
        const res = await fetch(url, { cache: "reload" });
        if (res.ok) await cache.put(url, res);
      } catch {}
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys
      .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE)
      .map((key) => caches.delete(key)));
    await self.clients.claim();
  })());
});

function fetchWithTimeout(request, ms) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  return fetch(request, { signal: ctl.signal }).finally(() => clearTimeout(timer));
}

async function networkFirst(request, cacheKey, ms) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(cacheKey);
  try {
    const res = await fetchWithTimeout(request, cached ? ms : 12000);
    if (res.ok) await cache.put(cacheKey, res.clone());
    if (res.ok) return res;
    return cached || res;
  } catch {
    return cached || Response.error();
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE);
  const hit = await cache.match(request);
  if (hit) return hit;
  const res = await fetch(request);
  if (res.status === 200 && res.type === "basic") await cache.put(request, res.clone());
  return res;
}

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || url.pathname === "/sw.js") return;

  if (req.mode === "navigate") {
    e.respondWith(networkFirst(req, "/index.html", 3500));
    return;
  }
  if (url.pathname === "/manifest.json") {
    e.respondWith(networkFirst(req, "/manifest.json", 5000));
    return;
  }
  if (url.pathname.startsWith("/css/") || url.pathname.startsWith("/js/")
      || url.pathname.startsWith("/assets/")) {
    e.respondWith(cacheFirst(req));
  }
});

// Web Push: 通知体全来自服务端签发+加密的 push payload（VAPID + aes128gcm）。
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch {}
  e.waitUntil(self.registration.showNotification(d.title || "FluentChat", {
    body: d.body || "New message for you.",
    tag: d.unit || "fluentchat", // 同一会话连着来只刷横幅，不堆角标
    renotify: true,
    icon: "/assets/FluentChat.png",
    badge: "/assets/FluentChat.png",
    data: { unit: d.unit || "" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const unit = (e.notification.data && e.notification.data.unit) || "";
  e.waitUntil((async () => {
    const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of list) {
      await c.focus?.();
      if (unit) c.postMessage({ kind: "open-chat", unit });
      return;
    }
    await self.clients.openWindow(unit ? `/?unit=${encodeURIComponent(unit)}` : "/");
  })());
});
