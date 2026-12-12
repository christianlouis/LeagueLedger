/*
 * LeagueLedger service worker (#181). Served as /sw.js by app/views/pwa.py,
 * which fills in the placeholders below.
 *
 * - Pages always come from the network. Only when the network is gone does the
 *   worker answer with a cached offline page (/offline/scan for the scanner).
 *   No personal page (dashboard, profile, admin) is ever stored.
 * - Static files (/static/...) come from the cache. Versioned URLs (?v=hash)
 *   never change, so cache-first is safe; unversioned ones are refreshed in
 *   the background (stale-while-revalidate). Uploads (profile pictures) are
 *   not cached.
 * - Anything that is not a same-origin GET is left alone.
 */
const VERSION = '__SW_VERSION__';
const CACHE = `leagueledger-${VERSION}`;
const PRECACHE_STATIC = __PRECACHE_STATIC__;
const OFFLINE_PAGES = __OFFLINE_PAGES__;
const SCAN_PATHS = ['/dashboard/scan', '/scan', '/redeem/scan'];

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    // Offline pages are fetched without cookies: they must never hold user data.
    await Promise.all(OFFLINE_PAGES.map(async (path) => {
      const response = await fetch(path, { credentials: 'omit', cache: 'no-store' });
      if (response.ok) await cache.put(path, response);
    }));
    // One missing asset must not block the install; the rest is cached on use.
    await Promise.all(PRECACHE_STATIC.map((url) => cache.add(url).catch(() => undefined)));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(names
      .filter((name) => name.startsWith('leagueledger-') && name !== CACHE)
      .map((name) => caches.delete(name)));
    await self.clients.claim();
  })());
});

async function offlineFallback(url) {
  const cache = await caches.open(CACHE);
  const page = SCAN_PATHS.includes(url.pathname) ? '/offline/scan' : '/offline';
  return (await cache.match(page)) || (await cache.match('/offline')) ||
    new Response('Offline', { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
}

async function staticResponse(request, url) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(request);
  const refresh = fetch(request).then((response) => {
    if (response.ok && response.type === 'basic') cache.put(request, response.clone());
    return response;
  });
  if (cached) {
    if (!url.searchParams.has('v')) refresh.catch(() => undefined);
    return cached;
  }
  return refresh;
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => offlineFallback(url)));
    return;
  }
  if (url.pathname.startsWith('/static/') && !url.pathname.startsWith('/static/uploads/')) {
    event.respondWith(staticResponse(request, url));
  }
});

self.addEventListener('message', (event) => {
  if (event.data === 'skipWaiting') self.skipWaiting();
});

/* Web Push (#279): the server sends {title, body, url, tag}. Only our own
 * paths are opened on click. */
self.addEventListener('push', (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = {}; }
  const url = typeof data.url === 'string' && data.url.startsWith('/') && !data.url.startsWith('//') ? data.url : '/';
  event.waitUntil(self.registration.showNotification(data.title || 'LeagueLedger', {
    body: data.body || '',
    tag: data.tag || undefined,
    icon: '/static/images/favicon/android-chrome-192x192.png',
    badge: '/static/images/favicon/android-chrome-192x192.png',
    data: { url },
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin);
  if (target.origin !== self.location.origin) return;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of windows) {
      if (new URL(client.url).origin === self.location.origin && 'focus' in client) {
        await client.focus();
        if ('navigate' in client) return client.navigate(target.href);
        return undefined;
      }
    }
    return self.clients.openWindow(target.href);
  })());
});
