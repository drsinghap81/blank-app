/* Scanner shell: opens from the phone's copy, updates in the background (12 Dec 2026) */
const SHELL = 'sc-shell-v1';
const FILES = ['./', 'index.html', 'scanner.js?v=1', 'manifest.webmanifest', 'icon.svg'];
self.addEventListener('install', (e) => e.waitUntil(caches.open(SHELL).then((c) => Promise.all(FILES.map((f) => c.add(f).catch(() => {})))).then(() => self.skipWaiting())));
self.addEventListener('activate', (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith('sc-shell') && k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', (e) => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || (u.origin !== location.origin && u.hostname !== 'unpkg.com')) return;
  const nav = e.request.mode === 'navigate'; const key = nav ? new URL('./', location.href).href : e.request;
  const net = () => fetch(nav ? new Request(u.href, { cache: 'no-cache' }) : e.request).then((r) => { if (r.ok) { const cp = r.clone(); caches.open(SHELL).then((c) => c.put(key, cp)); } return r; });
  e.respondWith(caches.open(SHELL).then((c) => c.match(key)).then((hit) => { if (hit) { e.waitUntil(net().catch(() => {})); return hit; } return net(); }));
});
