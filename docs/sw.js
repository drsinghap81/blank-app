/* App shell opens from the phone's copy and updates in the background (11 Dec 2026); scan data always fetched fresh (falls back to the last copy in the page). */
const SHELL = 'td-shell-v9';
const FILES = ['./', 'index.html', 'styles.css', 'app.js', 'manifest.webmanifest', 'icons/icon-192.png', 'icons/icon-512.png',
  'https://unpkg.com/lightweight-charts@4.1.3/dist/lightweight-charts.standalone.production.js'];
self.addEventListener('install', (e) => e.waitUntil(caches.open(SHELL).then((c) => Promise.all(FILES.map((f) => c.add(f).catch(() => {}))))   // one file failing doesn't stop the install
  .then(() => self.skipWaiting())));
self.addEventListener('activate', (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith('td-shell') && k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', (e) => {
  const u = new URL(e.request.url);
  // 26 Nov 2026: calls to your server (POST, other hosts) go straight to the network - when one failed, the cache fallback returned
  // nothing and the phone showed "FetchEvent.respondWith received an error: Returned response is null" instead of the real error
  if (e.request.method !== 'GET' || (u.origin !== location.origin && u.hostname !== 'raw.githubusercontent.com' && u.hostname !== 'unpkg.com')) return;
  if (u.hostname === 'raw.githubusercontent.com') {
    // 28 Nov 2026 ("phone app is very slow"): keep offline copies of small files only - writing ~4 MB to the cache on every open cost time
    e.respondWith(fetch(e.request).then((r) => { const n = +r.headers.get('content-length') || 0; if (r.ok && n && n < 400000) { const cp = r.clone(); caches.open('td-data').then((c) => c.put(e.request, cp)); } return r; })
      .catch(() => caches.match(e.request)));
    return;
  }
  // app files. 11 Dec 2026 (Amritpal: "I need flash speed" for the store apps): the app opens from the copy on the phone at once and
  // checks for a newer version in the background (the app's own version check then shows "New version ready"). The version check
  // itself (index.html?ts=, no-store) and the ↻ button (it clears this cache first) always go to the network.
  if (u.search.includes('ts=') || e.request.cache === 'no-store') return;
  const nav = e.request.mode === 'navigate';
  // 12 Dec 2026: only the Trend Desk page itself opens from the saved copy - other pages under this site (e.g. /scanner/) load normally
  const root = new URL('./', location.href).pathname;
  if (nav && u.pathname !== root && u.pathname !== root + 'index.html') return;
  const key = nav ? new Request(new URL('./', location.href).href) : e.request;
  const net = () => fetch(nav ? new Request(u.href, { cache: 'no-store', credentials: 'same-origin' }) : u.origin === location.origin ? new Request(u.href, { cache: 'no-cache' }) : e.request)
    .then((r) => { if (r.ok) { const cp = r.clone(); caches.open(SHELL).then((c) => c.put(key, cp)); if (nav) warm(r.clone()); } return r; });
  e.respondWith(caches.open(SHELL).then((c) => c.match(key)).then((hit) => {
    if (hit) { e.waitUntil(net().catch(() => {})); return hit; }
    return net().catch(() => caches.match(e.request));
  }));
});
// a newer index.html names a newer app.js / styles.css: fetch them now so the next open is instant too
function warm(r) {
  r.text().then((t) => { (t.match(/(app\.js|styles\.css)\?v=\d+/g) || []).forEach((f) => caches.open(SHELL).then((c) => c.match(f).then((m) => m || fetch(f).then((x) => { if (x.ok) c.put(f, x); })))); }).catch(() => {});
}
/* phone alerts (11 Nov 2026): the server pushes stop hits, fills, sells, sell signals and stop raises */
self.addEventListener('push', (e) => {
  let d = {}; try { d = e.data ? e.data.json() : {}; } catch (x) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'Trend Desk', { body: d.body || '', tag: d.tag, icon: 'icons/icon-192.png', badge: 'icons/icon-192.png', data: { url: './' } }));
});
self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((cs) => { for (const c of cs) { if ('focus' in c) return c.focus(); } return self.clients.openWindow('./'); }));
});
