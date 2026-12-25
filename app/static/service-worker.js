// SocietyByLaw service worker.
// This app is server-rendered with live data (bills, grievances, etc.), so
// we deliberately do NOT cache full pages — stale bill/payment data shown
// offline would be actively misleading. Instead this worker does the
// minimum needed to make the app installable as a PWA, plus caches static
// assets (icons, manifest) and shows a friendly offline page if the network
// is unreachable during navigation.

const CACHE_NAME = "societybylaw-shell-v1";
const APP_SHELL = [
  "/static/manifest.json",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/offline.html",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(APP_SHELL))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const { request } = event;

  // Only handle GET requests; let POST/PUT/DELETE (forms, payments, etc.)
  // go straight to the network untouched.
  if (request.method !== "GET") return;

  // Page navigations: try the network (always-fresh data); fall back to a
  // simple offline page only if the network is genuinely unreachable.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request).catch(() => caches.match("/static/offline.html"))
    );
    return;
  }

  // Static assets (icons, manifest, css/js): cache-first for speed.
  if (request.url.includes("/static/")) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request))
    );
  }
});
