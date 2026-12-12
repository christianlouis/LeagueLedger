// Installable app (issue #181): service worker, online/offline notice, the
// offline scan queue badge, the install button and the push opt-in.
// Texts come from the JSON block #pwa-i18n (partials/pwa_i18n.html).
(function () {
  'use strict';

  var strings = {};
  try {
    var block = document.getElementById('pwa-i18n');
    if (block) strings = JSON.parse(block.textContent || '{}');
  } catch (e) { strings = {}; }
  function t(key, params) {
    var text = strings[key] || key;
    if (params) {
      Object.keys(params).forEach(function (name) {
        text = text.split('%(' + name + ')s').join(String(params[name]));
      });
    }
    return text;
  }
  window.LLPwa = { t: t };

  // --- Who scanned: the account signed in on this phone ------------------------
  var LAST_USER_KEY = 'll-last-user';
  var meta = document.querySelector('meta[name="ll-user-id"]');
  var currentUser = meta ? meta.getAttribute('content') : '';
  try {
    if (currentUser) localStorage.setItem(LAST_USER_KEY, currentUser);
  } catch (e) { /* private mode */ }
  document.addEventListener('click', function (event) {
    var link = event.target.closest && event.target.closest('a[href="/auth/logout"]');
    if (link) { try { localStorage.removeItem(LAST_USER_KEY); } catch (e) { /* ignore */ } }
  });
  window.LLPwa.scanOwner = function () {
    if (currentUser) return currentUser;
    try { return localStorage.getItem(LAST_USER_KEY) || null; } catch (e) { return null; }
  };

  // --- Service worker -------------------------------------------------------------
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () { /* no PWA, site still works */ });
    });
  }

  // --- Status bar: offline notice and waiting scans ---------------------------------
  var bar = document.createElement('div');
  bar.id = 'pwa-status';
  bar.setAttribute('role', 'status');
  bar.setAttribute('aria-live', 'polite');
  bar.className = 'pwa-status hidden';
  document.addEventListener('DOMContentLoaded', function () { document.body.appendChild(bar); render(); });

  var waiting = 0;
  function render() {
    if (!document.body.contains(bar)) return;
    var parts = [];
    if (!navigator.onLine) parts.push(t('offline'));
    if (waiting > 0 && location.pathname !== '/dashboard/scan' && location.pathname !== '/redeem/scan') {
      parts.push(waiting === 1 ? t('one_waiting') : t('n_waiting', { count: waiting }));
    }
    bar.textContent = '';
    if (!parts.length) { bar.classList.add('hidden'); return; }
    bar.appendChild(document.createTextNode(parts.join(' ')));
    if (waiting > 0 && location.pathname !== '/dashboard/scan') {
      var link = document.createElement('a');
      link.href = '/dashboard/scan';
      link.className = 'pwa-status-link';
      link.textContent = t('show_scans');
      bar.appendChild(link);
    }
    bar.classList.remove('hidden');
  }

  function refreshCount() {
    if (!window.LLScanQueue) return Promise.resolve();
    return window.LLScanQueue.pendingCount().then(function (count) {
      waiting = count;
      render();
    }).catch(function () { /* no IndexedDB */ });
  }

  function syncNow() {
    if (!window.LLScanQueue || !navigator.onLine) return refreshCount();
    return window.LLScanQueue.sync().catch(function () { /* still offline */ }).then(refreshCount);
  }
  window.LLPwa.syncNow = syncNow;

  window.addEventListener('online', function () { render(); syncNow(); });
  window.addEventListener('offline', render);
  document.addEventListener('DOMContentLoaded', syncNow);
  if (window.BroadcastChannel && window.LLScanQueue) {
    var channel = new BroadcastChannel(window.LLScanQueue.CHANNEL);
    channel.onmessage = refreshCount;
  }

  // --- Install button (Chrome/Edge/Android; iOS: "Zum Home-Bildschirm") ----------
  var deferredPrompt = null;
  window.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    deferredPrompt = event;
    document.querySelectorAll('[data-pwa-install]').forEach(function (button) { button.classList.remove('hidden'); });
  });
  document.addEventListener('click', function (event) {
    var button = event.target.closest && event.target.closest('[data-pwa-install]');
    if (!button || !deferredPrompt) return;
    deferredPrompt.prompt();
    deferredPrompt.userChoice.finally(function () {
      deferredPrompt = null;
      button.classList.add('hidden');
    });
  });

  // --- Push opt-in (profile page) ------------------------------------------------
  function base64ToBytes(value) {
    var padded = (value + '==='.slice((value.length + 3) % 4)).replace(/-/g, '+').replace(/_/g, '/');
    var raw = atob(padded);
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }

  function postJson(url, body) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (response) {
      if (!response.ok) throw new Error('http-' + response.status);
      return response.json();
    });
  }

  function setupPush(box) {
    var status = box.querySelector('[data-push-status]');
    var button = box.querySelector('[data-push-toggle]');
    function say(text) { if (status) status.textContent = text; }
    var standalone = window.matchMedia && window.matchMedia('(display-mode: standalone)').matches;
    var supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

    fetch('/push/config', { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (config) {
      if (!config.enabled || !config.public_key) return;  // push not configured on this server
      box.classList.remove('hidden');
      if (!supported) {
        var ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
        say(ios && !standalone ? t('push_ios_hint') : t('push_unsupported'));
        return;
      }
      if (Notification.permission === 'denied') { say(t('push_blocked')); return; }
      navigator.serviceWorker.ready.then(function (registration) {
        return registration.pushManager.getSubscription().then(function (subscription) {
          var on = !!subscription;
          function show() {
            say(on ? t('push_on') : t('push_off'));
            button.textContent = on ? t('push_disable') : t('push_enable');
            button.classList.remove('hidden');
            button.disabled = false;
          }
          show();
          button.addEventListener('click', function () {
            button.disabled = true;
            var work;
            if (on) {
              work = registration.pushManager.getSubscription().then(function (current) {
                if (!current) return null;
                var endpoint = current.endpoint;
                return current.unsubscribe().then(function () { return postJson('/push/unsubscribe', { endpoint: endpoint }); });
              }).then(function () { on = false; });
            } else {
              work = Notification.requestPermission().then(function (permission) {
                if (permission !== 'granted') throw new Error('denied');
                return registration.pushManager.subscribe({
                  userVisibleOnly: true, applicationServerKey: base64ToBytes(config.public_key)
                });
              }).then(function (subscription) {
                return postJson('/push/subscribe', { subscription: subscription.toJSON() });
              }).then(function () { on = true; });
            }
            work.then(show, function (error) {
              show();
              say(error && error.message === 'denied' ? t('push_blocked') : t('push_failed'));
            });
          });
        });
      });
    }).catch(function () { /* offline or push off: keep the box hidden */ });
  }

  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-push-settings]').forEach(setupPush);
  });
})();
