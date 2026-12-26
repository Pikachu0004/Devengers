/**
 * Devengers App Service Worker (v20261221ah)
 * - Fast shell asset caching (Stale-While-Revalidate) for zero-delay switches
 * - Timeout-guarded Network-First (1.8s) for HTML navigations so mobile tabs never stall
 * - Zero interference with /api/, /admin-*, or Firebase auth requests
 */
const SHELL_CACHE = 'devengers-shell-v20261226za31';
const MEDIA_CACHE = 'devengers-media-v1';
const SHELL_ASSETS = [
  '/tailwind.min.css?v=20261226a',
  '/style.css',
  '/theme.js',
  '/auth.js',
  '/pwa.js',
  '/script.js',
  '/favicon.png',
  '/Assets/app/icon-192.png?v=2',
  '/Assets/app/icon-512.png?v=2',
  '/Assets/devengers-official-logo.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL_ASSETS).catch(() => { }))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== SHELL_CACHE && k !== MEDIA_CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/__/') || url.pathname.startsWith('/admin-') || url.pathname.startsWith('/dvg-studio-k9x2-') || url.pathname.startsWith('/o/') || url.pathname.startsWith('/r/') || url.pathname.endsWith('.json')) {
    return;
  }

  // HTML page navigations: network-first with 1.8s race fallback to cached HTML if network stalls
  if (req.mode === 'navigate' || (req.headers.get('accept') || '').includes('text/html')) {
    event.respondWith(
      new Promise((resolve) => {
        let settled = false;
        const timer = setTimeout(() => {
          caches.match(req).then((cached) => {
            if (!settled && cached) {
              settled = true;
              resolve(cached);
            }
          });
        }, 1800);

        fetch(req)
          .then((resp) => {
            clearTimeout(timer);
            const cc = (resp && resp.headers && resp.headers.get('Cache-Control')) || '';
            const xr = (resp && resp.headers && resp.headers.get('X-Robots-Tag')) || '';
            if (resp && resp.status === 200 && !cc.includes('no-store') && !xr.includes('noindex')) {
              const copy = resp.clone();
              caches.open(SHELL_CACHE).then((cache) => cache.put(req, copy)).catch(() => { });
            }
            if (!settled) {
              settled = true;
              resolve(resp);
            }
          })
          .catch(() => {
            clearTimeout(timer);
            caches.match(req).then((cached) => {
              if (!settled) {
              settled = true;
              if (cached) {
                resolve(cached);
              } else if (req.mode === 'navigate') {
                caches.match('/').then((home) => resolve(home || caches.match('/index.html')));
              } else {
                resolve(Response.error());
              }
            }
            });
          });
      })
    );
    return;
  }

  // Static images under /Assets/: Cache-First in dedicated MEDIA_CACHE (survives CSS/JS deploys!)
  if (url.pathname.startsWith('/Assets/') || /\.(?:webp|png|jpe?g|svg|ico|woff2)$/i.test(url.pathname)) {
    event.respondWith(
      caches.open(MEDIA_CACHE).then((cache) =>
        cache.match(req).then((cached) => {
          if (cached) return cached;
          return fetch(req).then((resp) => {
            if (resp && resp.status === 200) {
              cache.put(req, resp.clone()).catch(() => { });
            }
            return resp;
          }).catch(() => cached);
        })
      )
    );
    return;
  }

  // Static app assets (CSS, JS): stale-while-revalidate with ignoreSearch fallback for precached shell files
  event.respondWith(
    caches.open(SHELL_CACHE).then((cache) =>
      cache.match(req).then((exact) =>
        exact || cache.match(req, { ignoreSearch: true })
      ).then((cached) => {
        const networkFetch = fetch(req)
          .then((resp) => {
            if (resp && resp.status === 200) {
              cache.put(req, resp.clone()).catch(() => { });
            }
            return resp;
          })
          .catch(() => cached);
        return cached || networkFetch;
      })
    )
  );
});
