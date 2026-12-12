// Caches the app shell so it opens instantly; API calls always go to the network.
const CACHE = "fitapp-v7";
const SHELL = ["/", "/index.html", "/style.css", "/app.js", "/manifest.json", "/icons/icon.svg"];
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL))));
self.addEventListener("activate", e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))));
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (url.pathname.startsWith("/api/") || e.request.method !== "GET") return;
  // cache: "no-cache" = always ask the server (304 if unchanged), so a deploy shows up on the next open.
  e.respondWith(fetch(e.request, url.origin === location.origin ? { cache: "no-cache" } : {}).then(r => {
    // Only cache real pages, never a login redirect or an error from the proxy.
    if (url.origin === location.origin && r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
    return r;
  }).catch(() => caches.match(e.request)));
});
