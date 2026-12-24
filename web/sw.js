/* Gensh service worker: instant shell, smart API cache, never cache streams */
const SHELL = 'gensh-shell-v16';
const API_CACHE = 'gensh-api-v1';
const ASSETS = [
  '/',
  '/css/app.css?v=16',
  '/js/api.js?v=16',
  '/js/player.js?v=16',
  '/js/app.js?v=16',
  '/js/bg3d.js?v=16',
  '/fonts/alexandria-arabic.woff2',
  '/fonts/alexandria-latin.woff2',
  '/vendor/three.min.js',
  '/vendor/hls.min.js',
  '/vendor/artplayer.js',
  '/img/logo.svg',
  '/img/icon-192.png'
];
const API_OK = /^\/api\/(home|item\/|continue|browse|search|updates|status|categories)/;

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(ASSETS)).catch(() => {}).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== SHELL && k !== API_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function netFirst(req, timeoutMs) {
  return new Promise((resolve, reject) => {
    let done = false;
    const t = setTimeout(() => { if (!done) { done = true; reject(new Error('timeout')); } }, timeoutMs);
    fetch(req).then((r) => {
      if (done) return;
      done = true; clearTimeout(t); resolve(r);
    }, (e) => {
      if (done) return;
      done = true; clearTimeout(t); reject(e);
    });
  });
}

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/stream') || url.pathname.startsWith('/img/') || url.pathname === '/gensh.apk' || url.pathname === '/version.json') return;
  if (url.pathname.startsWith('/api/')) {
    if (!API_OK.test(url.pathname)) return;
    // API: fast network first (local server), fall back to cached copy when slow/offline
    e.respondWith((async () => {
      const cache = await caches.open(API_CACHE);
      try {
        const r = await netFirst(e.request, 3500);
        if (r && r.ok) { try { cache.put(e.request, r.clone()); } catch (_) {} }
        return r;
      } catch (_) {
        const hit = await cache.match(e.request);
        if (hit) return hit;
        try { return await fetch(e.request); } catch (err) { return new Response('{"error":"offline"}', { status: 503, headers: { 'Content-Type': 'application/json' } }); }
      }
    })());
    return;
  }

  const immutable = url.pathname.startsWith('/vendor/') || url.pathname.startsWith('/img/') || url.pathname.startsWith('/fonts/');

  if (e.request.mode === 'navigate') {
    e.respondWith(
      netFirst(e.request, 4000)
        .then((r) => {
          const copy = r.clone();
          caches.open(SHELL).then((c) => c.put('/', copy)).catch(() => {});
          return r;
        })
        .catch(() => caches.match('/'))
    );
    return;
  }

  if (immutable) {
    e.respondWith(
      caches.match(e.request).then((hit) => hit || fetch(e.request).then((r) => {
        if (r && r.ok) {
          const copy = r.clone();
          caches.open(SHELL).then((c) => c.put(e.request, copy)).catch(() => {});
        }
        return r;
      }))
    );
    return;
  }

  // app code/css: network first (always fresh), cache fallback
  e.respondWith(
    netFirst(e.request, 3000)
      .then((r) => {
        if (r && r.ok) {
          const copy = r.clone();
          caches.open(SHELL).then((c) => c.put(e.request, copy)).catch(() => {});
        }
        return r;
      })
      .catch(() => caches.match(e.request))
  );
});
