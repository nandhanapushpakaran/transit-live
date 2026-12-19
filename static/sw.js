/* Service Worker: offline support with three caching strategies.
 *
 *  App shell (HTML, JS, CSS, icons)  -> stale-while-revalidate: instant load, refreshed in background
 *  Network + timetable data (/api/network, /api/stops/{id}/timetable; a stop's timetable is saved when it is first opened) -> network-first with timeout, cache fallback
 *  Map tiles (OpenStreetMap)         -> cache-first, capped in size
 *  Live data (/ws, /api/vehicles, arrivals, metrics) -> never cached: stale positions must not look live
 */
const VERSION = 'v2';
const SHELL = `shell-${VERSION}`;
const DATA = `data-${VERSION}`;
const TILES = `tiles-${VERSION}`;
const SHELL_ASSETS = [
  '/',
  '/static/app.js',
  '/static/styles.css',
  '/static/vendor/leaflet/leaflet.js',
  '/static/vendor/leaflet/leaflet.css',
  '/manifest.webmanifest',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
];
const DATA_ASSETS = ['/api/network'];
const isTimetable = (path) => /^\/api\/stops\/[^/]+\/timetable$/.test(path);
const LIVE_PATHS = ['/ws', '/api/vehicles', '/api/metrics', '/api/health'];
const MAX_TILES = 400;
const NETWORK_TIMEOUT_MS = 3000;

const stats = { version: VERSION, hits: 0, misses: 0, fallbacks: 0, network: 0, failures: 0, byStrategy: {} };
const count = (strategy, key) => {
  stats[key] += 1;
  stats.byStrategy[strategy] ??= { hits: 0, misses: 0, fallbacks: 0, network: 0, failures: 0 };
  stats.byStrategy[strategy][key] += 1;
};

self.addEventListener('install', (event) => {
  event.waitUntil(Promise.all([
    caches.open(SHELL).then((c) => c.addAll(SHELL_ASSETS)),
    caches.open(DATA).then((c) => c.addAll(DATA_ASSETS)),
  ]).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  const keep = new Set([SHELL, DATA, TILES]);
  event.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => !keep.has(k)).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);

  if (url.origin === self.location.origin) {
    if (LIVE_PATHS.includes(url.pathname) || url.pathname.endsWith('/arrivals')) return; // network only
    if (DATA_ASSETS.includes(url.pathname) || isTimetable(url.pathname)) {
      event.respondWith(networkFirst(req, DATA));
      return;
    }
    event.respondWith(staleWhileRevalidate(event, req.mode === 'navigate' ? '/' : req));
    return;
  }
  if (url.hostname === 'tile.openstreetmap.org') {
    event.respondWith(cacheFirstTiles(req));
  }
});

function tagged(response, source) {
  const headers = new Headers(response.headers);
  headers.set('x-sw-source', source);
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

async function networkFirst(req, cacheName) {
  const cache = await caches.open(cacheName);
  try {
    const res = await Promise.race([
      fetch(req),
      new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), NETWORK_TIMEOUT_MS)),
    ]);
    if (res.ok) await cache.put(req, res.clone());
    count('network-first', 'network');
    return tagged(res, 'network');
  } catch {
    const cached = await cache.match(req, { ignoreSearch: true });
    if (cached) { count('network-first', 'fallbacks'); return tagged(cached, 'cache'); }
    count('network-first', 'failures');
    return new Response(JSON.stringify({ error: 'offline' }), {
      status: 503, headers: { 'Content-Type': 'application/json', 'x-sw-source': 'none' },
    });
  }
}

async function staleWhileRevalidate(event, key) {
  const cache = await caches.open(SHELL);
  const cached = await cache.match(key, { ignoreSearch: true });
  const refresh = fetch(event.request).then((res) => {
    if (res.ok) cache.put(key, res.clone());
    return res;
  });
  if (cached) {
    count('stale-while-revalidate', 'hits');
    event.waitUntil(refresh.catch(() => {}));
    return cached;
  }
  count('stale-while-revalidate', 'misses');
  try {
    return await refresh;
  } catch {
    count('stale-while-revalidate', 'failures');
    return new Response('Offline and not cached yet.', { status: 503, headers: { 'Content-Type': 'text/plain' } });
  }
}

async function cacheFirstTiles(req) {
  const cache = await caches.open(TILES);
  const cached = await cache.match(req);
  if (cached) { count('cache-first-tiles', 'hits'); return cached; }
  count('cache-first-tiles', 'misses');
  try {
    const res = await fetch(req);
    if (res.ok) {
      await cache.put(req, res.clone());
      const keys = await cache.keys();
      if (keys.length > MAX_TILES) await Promise.all(keys.slice(0, keys.length - MAX_TILES).map((k) => cache.delete(k)));
    }
    return res;
  } catch {
    count('cache-first-tiles', 'failures');
    return new Response('', { status: 504 });
  }
}

self.addEventListener('message', async (event) => {
  if (event.data?.type !== 'stats') return;
  const sizes = {};
  for (const name of [SHELL, DATA, TILES]) sizes[name] = (await (await caches.open(name)).keys()).length;
  event.ports[0]?.postMessage({ ...stats, cacheEntries: sizes });
});
