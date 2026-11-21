const CACHE_NAME = 'marzouqiflix-shell-v9';
const RUNTIME_CACHE = 'marzouqiflix-runtime-v6';
const STATIC_CACHE_URLS = [
  '/', '/live', '/football', '/football/competitions', '/football/tables', '/sports-news', '/watch-live', '/collections-actors', '/actor',
  '/static/manifest.webmanifest', '/static/offline.html', '/static/img/logo.png',
  '/static/css/fonts.css', '/static/css/mobile-brand.css',
  '/static/css/app-themes.css', '/static/css/responsive-polish.css',
  '/static/js/theme-runtime.js', '/static/js/pwa.js',
  '/static/js/content-refresh.js', '/static/js/tv-navigation.js',
  '/static/img/app-icon-96.png', '/static/img/app-icon-144.png',
  '/static/img/app-icon-180.png', '/static/img/app-icon-192.png',
  '/static/img/app-icon-384.png', '/static/img/app-icon-512.png'
];
const OFFLINE_NAVIGATION_PATHS = new Set(['/', '/live', '/football', '/football/competitions', '/football/tables', '/sports-news', '/watch-live', '/collections-actors', '/actor']);
const CACHEABLE_API_PATHS = new Set([
  '/api/live/config', '/api/live/tables', '/api/movie-collections',
  '/api/tmdb/popular-actors', '/api/actor'
]);

async function cacheOne(cache, url) {
  try {
    const response = await fetch(new Request(url, { cache: 'no-cache' }));
    if (response.ok) await cache.put(url, response);
  } catch (_) {
    // A missing asset must not abort installation of the whole worker.
  }
}

async function refreshShell() {
  const cache = await caches.open(CACHE_NAME);
  await Promise.all(STATIC_CACHE_URLS.map(url => cacheOne(cache, url)));
}

self.addEventListener('install', event => {
  event.waitUntil(refreshShell().then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(
        keys.filter(key => key.startsWith('marzouqiflix-') && ![CACHE_NAME, RUNTIME_CACHE].includes(key))
          .map(key => caches.delete(key))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('message', event => {
  if (event.data && event.data.type === 'refresh-shell') {
    const work = refreshShell();
    if (event.waitUntil) event.waitUntil(work);
  }
});

async function cacheApiResponse(request) {
  const cache = await caches.open(RUNTIME_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) await cache.put(request, response.clone());
    return response;
  } catch (_) {
    const cached = await cache.match(request);
    return cached || new Response(JSON.stringify({ error: 'لا يوجد اتصال بالشبكة ولا توجد نسخة محفوظة.' }), {
      status: 503,
      headers: { 'Content-Type': 'application/json; charset=utf-8' }
    });
  }
}

async function cacheNavigation(request) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const response = await fetch(request);
    const cacheControl = response.headers.get('Cache-Control') || '';
    const isPrivate = /(?:private|no-store)/i.test(cacheControl) || response.headers.has('Set-Cookie');
    if (response.ok && !isPrivate) await cache.put(request, response.clone());
    return response;
  } catch (_) {
    return (await cache.match(request, { ignoreSearch: true })) || (await cache.match('/static/offline.html'));
  }
}

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (CACHEABLE_API_PATHS.has(url.pathname)) {
    event.respondWith(cacheApiResponse(request));
    return;
  }
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/media/') ||
      url.pathname.startsWith('/hls/') || url.pathname.startsWith('/stream/') ||
      url.pathname.startsWith('/download/') || request.headers.has('range')) return;
  if (url.pathname === '/admin' || url.pathname.startsWith('/admin/') ||
      url.pathname === '/login' || url.pathname === '/logout') return;

  if (url.pathname.startsWith('/static/')) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      const cached = await cache.match(request, { ignoreSearch: true });
      try {
        const response = await fetch(request);
        if (response.ok && /\.(?:css|js|png|svg|webmanifest|woff2?)$/i.test(url.pathname)) {
          await cache.put(request, response.clone());
        }
        return response;
      } catch (_) {
        return cached || new Response('', { status: 504, statusText: 'Offline' });
      }
    })());
    return;
  }

  if (request.mode === 'navigate' && OFFLINE_NAVIGATION_PATHS.has(url.pathname)) {
    event.respondWith(cacheNavigation(request));
    return;
  }
  if (request.mode === 'navigate') event.respondWith(cacheNavigation(request));
});

self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; }
  catch (_) { data = { body: event.data ? event.data.text() : '' }; }
  const title = String(data.title || 'MarzouqiFlix').slice(0, 120);
  const body = String(data.body || 'لديك إشعار جديد.').slice(0, 500);
  const rawUrl = typeof data.url === 'string' ? data.url : '/';
  const url = rawUrl.startsWith('/') && !rawUrl.startsWith('//') && !rawUrl.includes('\\') ? rawUrl : '/';
  const rawIcon = typeof data.icon === 'string' ? data.icon : '/static/img/logo.png';
  const icon = rawIcon.startsWith('/static/img/') && !rawIcon.startsWith('//') && !rawIcon.includes('\\')
    ? rawIcon : '/static/img/logo.png';
  event.waitUntil(self.registration.showNotification(title, {
    body, icon, badge: icon,
    dir: 'rtl', lang: 'ar', tag: String(data.tag || 'marzouqiflix-notification').slice(0, 100), data: { url }
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const rawUrl = event.notification.data && event.notification.data.url;
  const target = typeof rawUrl === 'string' && rawUrl.startsWith('/') && !rawUrl.startsWith('//') && !rawUrl.includes('\\') ? rawUrl : '/';
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(openWindows => {
    const existing = openWindows.find(client => 'focus' in client);
    if (existing) return Promise.resolve(existing.navigate ? existing.navigate(target) : null).catch(() => null).then(() => existing.focus());
    return self.clients.openWindow(target);
  }));
});
