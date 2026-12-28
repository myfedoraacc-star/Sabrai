// Offline copy of the app, plus the two headers GitHub Pages cannot send (they unlock multi-threading).
const CACHE = 'sabr-1', BIG = /\/web\/vendor\//;     // bump CACHE when web/vendor changes
const FILES = ['./', 'web/style.css', 'web/app.js', 'web/match.js', 'web/listen.js', 'web/asr.js', 'web/vendor/ort.js',
  'web/vendor/ort-wasm-simd-threaded.mjs', 'web/vendor/ort-wasm-simd-threaded.wasm', 'web/icon-192.png', 'web/icon-512.png',
  'manifest.webmanifest', 'sabr/quran.json', 'sabr/AmiriQuran-Regular.ttf'];

self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => skipWaiting())));
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith('sabr-') && k !== CACHE) await caches.delete(k);
  await clients.claim();
})()));
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method === 'GET' && url.origin === location.origin) e.respondWith(answer(e.request, url));
});
async function answer(request, url) {
  const cache = await caches.open(CACHE);
  let res = BIG.test(url.pathname) && await cache.match(request);
  if (!res) {
    try {
      res = await fetch(request, { cache: 'no-cache' });
      if (res.ok) await cache.put(request, res.clone());
    } catch (err) {
      res = await cache.match(request, { ignoreSearch: true });
      if (!res) throw err;
    }
  }
  const headers = new Headers(res.headers);
  headers.set('Cross-Origin-Opener-Policy', 'same-origin');
  headers.set('Cross-Origin-Embedder-Policy', 'require-corp');
  return new Response(res.body, { status: res.status, statusText: res.statusText, headers });
}
