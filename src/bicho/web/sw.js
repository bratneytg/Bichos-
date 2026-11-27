"use strict";
// Service worker mínimo: guarda la "cáscara" de la app para que abra al instante y
// muestre algo si el servidor no responde. NUNCA guarda /api, /ws ni /agent
// (datos de tu red y tokens no deben quedar en caché).
const CACHE = "bicho-shell-v1";
const SHELL = ["/", "/static/style.css", "/static/app.js", "/static/icon-192.png", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  const isShell = SHELL.includes(url.pathname);
  if (e.request.method !== "GET" || url.origin !== self.location.origin || !isShell) return;
  // red primero (siempre la versión nueva); la caché solo si no hay conexión
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy));
        return res;
      })
      .catch(() => caches.match(e.request))
  );
});
