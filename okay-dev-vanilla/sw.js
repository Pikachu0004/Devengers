/**
 * Devengers App Service Worker (v20261216)
 * - Fast shell asset caching for instant page switches on desktop & mobile
 * - Network-First for HTML navigations so content is always up to date
 * - Zero interference with /api/, /admin-*, or Firebase auth requests
 */
const SHELL_CACHE = 'devengers-shell-v20261216';
const SHELL_ASSETS = [
  '/style.css',
  '/theme.js',
  '/auth.js',
  '/pwa.js',
  '/script.js',
  '/favicon.png',
  '/Assest/app/icon-192.png',
  '/Assest/app/icon-512.png',
  '/Assest/devengers-official-logo.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL_ASSETS).catch(() => {}))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/__/') || url.pathname.startsWith('/admin-')) {
    return;
  }

  // HTML page navigations: network-first, quick cache fallback if offline
  if (req.mode === 'navigate' || (req.headers.get('accept') || '').includes('text/html')) {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.status === 200) {
            const copy = resp.clone();
            caches.open(SHELL_CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
          }
          return resp;
        })
        .catch(() => caches.match(req).then((cached) => cached || caches.match('/index.html')))
    );
    return;
  }

  // Static app assets (CSS, JS, images): stale-while-revalidate for smooth instant loads
  event.respondWith(
    caches.match(req).then((cached) => {
      const networkFetch = fetch(req)
        .then((resp) => {
          if (resp && resp.status === 200) {
            const copy = resp.clone();
            caches.open(SHELL_CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
          }
          return resp;
        })
        .catch(() => cached);
      return cached || networkFetch;
    })
  );
});
