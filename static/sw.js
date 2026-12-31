/* Gemmer appen på telefonen, så den åbner hurtigt og også uden net. Nyt hentes først, når der er forbindelse. */
const RUNTIME = "__RUNTIME__", FIXED = "motor-" + RUNTIME, LIVE = "side";
// Siden er allerede hentet, når service workeren starter første gang, så skallen gemmes her.
const SHELL = ["./", "static/style.css", "static/app.js", "static/worker.js", "static/manifest.json", "static/icon-192.png", "data/start.json", "data/odds.json"];
self.addEventListener("install", e => {
  self.skipWaiting();
  e.waitUntil(caches.open(LIVE).then(c => Promise.allSettled(SHELL.map(f => c.add(new Request(f, {cache: "no-cache"}))))));
});
self.addEventListener("activate", e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith("motor-") && k !== FIXED) await caches.delete(k);
  await clients.claim();
})()));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || !u.href.startsWith(registration.scope)) return;
  e.respondWith(u.pathname.includes(`/${RUNTIME}/`) ? fixed(e.request) : live(e.request, e));
});
async function fixed(req) {
  const c = await caches.open(FIXED), hit = await c.match(req);
  if (hit) return hit;
  const r = await fetch(req);
  if (r.ok) await c.put(req, r.clone());
  return r;
}
async function live(req, e) {
  const c = await caches.open(LIVE), hit = await c.match(req, {ignoreSearch: true});
  const net = fetch(req, {cache: "no-cache"}).then(r => { if (r.ok) e.waitUntil(c.put(req, r.clone())); return r; });
  if (!hit) return net;
  net.catch(() => {});
  const slow = new Promise(r => setTimeout(r, 6000, hit.clone()));  // dårlig forbindelse: brug den gemte
  return Promise.race([net.catch(() => hit), slow]).then(r => r.ok ? r : hit);
}
/* Alarm: beskeden er krypteret til denne telefon og sendes fra GitHub, når der er et forslag med units. */
self.addEventListener("push", e => {
  let m = {};
  try { m = e.data.json(); } catch {}
  e.waitUntil(registration.showNotification(m.title || "Nyt forslag", {body: m.body || "Åbn appen for at se det.", tag: m.tag || "forslag", icon: "static/icon-192.png"}));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  e.waitUntil((async () => {
    const [open] = await clients.matchAll({type: "window"});
    if (!open) return clients.openWindow(registration.scope + "#/forslag");
    open.postMessage({forslag: true});
    return open.focus();
  })());
});
