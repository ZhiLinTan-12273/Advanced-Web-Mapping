const CACHE_NAME = "dublin-explorer-mobile-v3";
const ASSETS = ["./", "js/map.js", "css/styles.css", "manifest.json"];

self.addEventListener("install", (event) => {
    event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(ASSETS)));
    self.skipWaiting();
});

self.addEventListener("activate", (event) => {
    event.waitUntil(
        caches.keys().then((keys) =>
            Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
        ).then(() => self.clients.claim())
    );
});

self.addEventListener("fetch", (event) => {
    if (event.request.method !== "GET") return;
    event.respondWith(
        fetch(event.request)
            .then((res) => {
                if (res.ok || res.type === "opaque") {
                    const copy = res.clone();
                    caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
                }
                return res;
            })
            .catch(() =>
                caches.match(event.request).then(
                    (cached) => cached || new Response("", { status: 504, statusText: "Offline" })
                )
            )
    );
});
