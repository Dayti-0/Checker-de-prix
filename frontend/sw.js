// PrixMalin service worker: makes the app installable and keeps the interface
// available offline. Prices (/api) are never cached here: they must be fresh.
const VERSION = "{{VERSION}}";
const CACHE = `prixmalin-${VERSION}`;
const SHELL = [
    "/",
    `/static/style.css?v=${VERSION}`,
    `/static/js/app.js?v=${VERSION}`,
    "/static/js/api.js",
    "/static/js/chart.js",
    "/static/js/dom.js",
    "/static/js/format.js",
    "/static/js/list.js",
    "/static/js/storage.js",
    "/static/icons/icon.svg",
    "/manifest.webmanifest",
];

self.addEventListener("install", (event) => {
    event.waitUntil(
        caches
            .open(CACHE)
            .then((cache) => Promise.allSettled(SHELL.map((url) => cache.add(url))))
            .then(() => self.skipWaiting()),
    );
});

self.addEventListener("activate", (event) => {
    event.waitUntil(
        caches
            .keys()
            .then((keys) => Promise.all(keys.filter((key) => key.startsWith("prixmalin-") && key !== CACHE).map((key) => caches.delete(key))))
            .then(() => self.clients.claim()),
    );
});

const offlineApiResponse = () =>
    new Response(JSON.stringify({ detail: "Vous êtes hors ligne : les prix ne peuvent pas être actualisés." }), {
        status: 503,
        headers: { "Content-Type": "application/json; charset=utf-8" },
    });

self.addEventListener("fetch", (event) => {
    const request = event.request;
    if (request.method !== "GET") return;
    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return; // product pictures: browser cache

    if (url.pathname.startsWith("/api/")) {
        event.respondWith(fetch(request).catch(offlineApiResponse));
        return;
    }

    // Network first (always the latest version online), cache as offline fallback.
    event.respondWith(
        fetch(request)
            .then((response) => {
                if (response.ok && response.type === "basic") {
                    const copy = response.clone();
                    caches.open(CACHE).then((cache) => cache.put(request, copy));
                }
                return response;
            })
            .catch(async () => {
                const cached = await caches.match(request, { ignoreSearch: request.mode === "navigate" });
                if (cached) return cached;
                if (request.mode === "navigate") return caches.match("/");
                return Response.error();
            }),
    );
});
