// LeagueLedger service worker (issue #181). Served as /sw.js by app/views/pwa.py,
// which fills in the version and the app-shell lists below.
//
// Caching rules:
// * Static files (/static/...): cache first, filled on install and on first use.
// * Pages: always from the network. Only when the network fails, an anonymous
//   copy of the scan page (for scan links) or the offline page is shown. Both
//   are fetched WITHOUT cookies on install, so the cache never holds personal
//   HTML and nothing leaks between accounts on a shared phone.
// * Everything else (POST, JSON, other hosts): untouched.
// The cache name carries the version: a new deploy installs a fresh cache and
// deletes the old ones.
'use strict';

var VERSION = '__SW_VERSION__';
var CACHE = 'll-shell-' + VERSION;
var CACHE_PREFIX = 'll-shell-';
var SHELL_PAGES = __SHELL_PAGES__;
var SHELL_ASSETS = __SHELL_ASSETS__;
var SCAN_SHELL = '/dashboard/scan';
var OFFLINE_PAGE = '/offline';

SHELL_ASSETS.forEach(function (url) {
  if (url.indexOf('/static/js/scan-queue.js') === 0) importScripts(url);
});

self.addEventListener('install', function (event) {
  event.waitUntil(caches.open(CACHE).then(function (cache) {
    var pages = SHELL_PAGES.map(function (path) {
      return fetch(new Request(path, { credentials: 'omit', redirect: 'follow' })).then(function (response) {
        if (response.ok && !response.redirected && response.type === 'basic') return cache.put(path, response);
      });
    });
    return Promise.all([cache.addAll(SHELL_ASSETS)].concat(pages));
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener('activate', function (event) {
  event.waitUntil(caches.keys().then(function (names) {
    return Promise.all(names.filter(function (name) {
      return name.indexOf(CACHE_PREFIX) === 0 && name !== CACHE;
    }).map(function (name) { return caches.delete(name); }));
  }).then(function () { return self.clients.claim(); }));
});

function isScanPath(path) {
  return path === '/dashboard/scan' || /^\/redeem\/[^/]+$/.test(path);
}

function offlineNavigation(url) {
  return caches.open(CACHE).then(function (cache) {
    var key = isScanPath(url.pathname) ? SCAN_SHELL : OFFLINE_PAGE;
    return cache.match(key).then(function (hit) {
      return hit || cache.match(OFFLINE_PAGE);
    }).then(function (hit) {
      return hit || new Response('Offline', { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
    });
  });
}

function staticFirst(request) {
  return caches.open(CACHE).then(function (cache) {
    return cache.match(request).then(function (hit) {
      if (hit) return hit;
      return fetch(request).then(function (response) {
        if (response.ok && response.type === 'basic') cache.put(request, response.clone());
        return response;
      });
    });
  });
}

self.addEventListener('fetch', function (event) {
  var request = event.request;
  if (request.method !== 'GET') return;
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === 'navigate') {
    // Network only; the cache is just the fallback and never stores pages.
    event.respondWith(fetch(request).catch(function () { return offlineNavigation(url); }));
    return;
  }
  if (url.pathname.indexOf('/static/') === 0 && url.pathname.indexOf('/static/uploads/') !== 0) {
    event.respondWith(staticFirst(request));
  }
});

// Background Sync: replay the offline scan queue once the connection is back.
self.addEventListener('sync', function (event) {
  if (event.tag === self.LLScanQueue.SYNC_TAG) {
    // A rejected promise (still offline) makes the browser retry later.
    event.waitUntil(self.LLScanQueue.sync());
  }
});

self.addEventListener('message', function (event) {
  if (event.data && event.data.type === 'sync-scans') {
    event.waitUntil(self.LLScanQueue.sync().catch(function () { /* still offline */ }));
  }
});

// Push notifications (opt-in, app/web_push.py).
self.addEventListener('push', function (event) {
  var data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = {}; }
  var title = data.title || 'LeagueLedger';
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || '',
    icon: '/static/images/pwa/icon-192.png',
    badge: '/static/images/pwa/icon-192.png',
    tag: data.tag || undefined,
    data: { url: typeof data.url === 'string' && data.url.charAt(0) === '/' && data.url.charAt(1) !== '/' ? data.url : '/' }
  }));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var target = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin).href;
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (windows) {
    for (var i = 0; i < windows.length; i++) {
      if (windows[i].url === target && 'focus' in windows[i]) return windows[i].focus();
    }
    return self.clients.openWindow(target);
  }));
});
