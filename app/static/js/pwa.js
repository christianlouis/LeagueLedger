/*
 * LeagueLedger as an installable web app (#181).
 *
 * - registers the service worker (/sw.js)
 * - shows an "install app" button where the browser offers it, and a short
 *   hint on iPhone/iPad (Share -> Add to Home Screen), which has no prompt
 * - shows an offline banner while the network is gone
 * - inside the native store app (mobile/): push through the app instead of Web Push
 * - keeps QR codes scanned offline (window.LLScanQueue) and offers them as
 *   soon as the device is back online. A code leaves the list only once its
 *   redeem page was opened, so no scan is lost; redeeming twice is harmless
 *   because the server checks every code.
 */
(function () {
  'use strict';

  const QUEUE_KEY = 'll-scan-queue';
  const IOS_HINT_KEY = 'll-ios-install-hint-dismissed';
  const MAX_QUEUE = 50;

  /* ---------- scan queue ---------- */
  function readQueue() {
    try {
      const items = JSON.parse(localStorage.getItem(QUEUE_KEY) || '[]');
      return Array.isArray(items)
        ? items.filter((item) => item && typeof item.path === 'string' && !staleCheckin(item))
        : [];
    } catch (e) {
      return [];
    }
  }

  // A check-in always counts for the quiz night of the day it is sent. One that
  // was saved offline and is only finished on a later day would land on the
  // wrong night, so it is dropped instead of offered (codes keep: the server
  // checks their validity itself).
  function staleCheckin(item) {
    if (!item.path.startsWith('/checkin/')) return false;
    const saved = new Date(item.at);
    if (isNaN(saved)) return true;
    return saved.toDateString() !== new Date().toDateString();
  }

  function writeQueue(items) {
    try {
      localStorage.setItem(QUEUE_KEY, JSON.stringify(items.slice(-MAX_QUEUE)));
    } catch (e) { /* storage full or disabled: nothing we can do */ }
    renderQueue();
  }

  // Only our own redeem and check-in paths may ever be stored or opened.
  function safePath(path) {
    return typeof path === 'string' && /^\/(redeem|checkin)\/[^\s]+$/.test(path) && !path.startsWith('//');
  }

  const LLScanQueue = {
    add(path) {
      if (!safePath(path)) return false;
      const items = readQueue();
      if (!items.some((item) => item.path === path)) {
        items.push({ path: path, at: new Date().toISOString() });
        writeQueue(items);
      }
      return true;
    },
    remove(path) {
      const items = readQueue();
      const rest = items.filter((item) => item.path !== path);
      if (rest.length !== items.length) writeQueue(rest);
    },
    items: readQueue,
  };
  window.LLScanQueue = LLScanQueue;

  function currentPath() {
    return window.location.pathname + window.location.search;
  }

  function renderQueue() {
    const banner = document.getElementById('pwa-queue-banner');
    const list = document.getElementById('pwa-queue-list');
    if (!banner || !list) return;
    const items = readQueue();
    list.textContent = '';
    items.forEach((item) => {
      if (!safePath(item.path)) return;
      const li = document.createElement('li');
      const link = document.createElement('a');
      link.href = item.path;
      link.className = 'underline font-semibold';
      const when = new Date(item.at);
      const label = item.path.startsWith('/checkin/') ? banner.dataset.labelCheckin : banner.dataset.labelCode;
      link.textContent = label + (isNaN(when) ? '' : ' · ' + when.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }));
      li.appendChild(link);
      list.appendChild(li);
    });
    const count = document.getElementById('pwa-queue-count');
    if (count) count.textContent = String(items.length);
    banner.classList.toggle('hidden', items.length === 0 || !navigator.onLine);
  }

  /* ---------- online / offline ---------- */
  function renderOnline() {
    const offline = document.getElementById('pwa-offline-banner');
    if (offline) offline.classList.toggle('hidden', navigator.onLine);
    renderQueue();
  }

  /* ---------- install ---------- */
  let deferredPrompt = null;

  // The native store app (mobile/) is a web view that adds "LeagueLedgerApp/<version>"
  // to the user agent: it counts as installed, and push goes through the app.
  function isNativeApp() {
    return /LeagueLedgerApp\//.test(window.navigator.userAgent || '') && !!window.ReactNativeWebView;
  }

  function isStandalone() {
    return isNativeApp() || window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  }

  function isIos() {
    const ua = window.navigator.userAgent || '';
    return /iPad|iPhone|iPod/.test(ua) || (ua.includes('Macintosh') && navigator.maxTouchPoints > 1);
  }

  function showInstallButtons(show) {
    document.querySelectorAll('[data-pwa-install]').forEach((el) => el.classList.toggle('hidden', !show));
  }

  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    deferredPrompt = event;
    showInstallButtons(true);
  });

  window.addEventListener('appinstalled', () => {
    deferredPrompt = null;
    showInstallButtons(false);
  });

  document.addEventListener('click', async (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.closest('[data-pwa-install]') && deferredPrompt) {
      event.preventDefault();
      const prompt = deferredPrompt;
      deferredPrompt = null;
      prompt.prompt();
      try { await prompt.userChoice; } catch (e) { /* ignored */ }
      showInstallButtons(false);
    }
    if (target.closest('[data-pwa-ios-dismiss]')) {
      try { localStorage.setItem(IOS_HINT_KEY, '1'); } catch (e) { /* ignored */ }
      const hint = document.getElementById('pwa-ios-hint');
      if (hint) hint.classList.add('hidden');
    }
  });

  function renderIosHint() {
    const hint = document.getElementById('pwa-ios-hint');
    if (!hint) return;
    let dismissed = false;
    try { dismissed = localStorage.getItem(IOS_HINT_KEY) === '1'; } catch (e) { /* ignored */ }
    hint.classList.toggle('hidden', !(isIos() && !isStandalone() && !dismissed));
  }

  /* ---------- push notifications (#279) ---------- */
  function urlBase64ToUint8Array(value) {
    const padding = '='.repeat((4 - (value.length % 4)) % 4);
    const raw = atob((value + padding).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }

  async function postJson(url, body) {
    const response = await fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    return response.json();
  }

  /* ---------- push inside the native app ---------- */
  // The app asks the phone for permission and answers with its Expo push token
  // (event "llapp:push", detail {token, status}); the server keeps the token
  // for the signed-in user (app/mobile.py).
  function askNative(type) {
    return new Promise((resolve) => {
      const done = (event) => {
        window.removeEventListener('llapp:push', done);
        resolve((event && event.detail) || {});
      };
      window.addEventListener('llapp:push', done);
      window.setTimeout(() => done(null), 60000);
      window.ReactNativeWebView.postMessage(JSON.stringify({ type: type }));
    });
  }

  function nativeDevice(token) {
    const app = window.LLApp || {};
    return { token: token, platform: app.platform || '', appVersion: app.version || '' };
  }

  // Called by the app after sign-in when the phone already allows notifications.
  window.LLNativePush = {
    async register(token) {
      if (!isNativeApp() || typeof token !== 'string') return false;
      try { await postJson('/mobile/push', nativeDevice(token)); return true; } catch (e) { return false; }
    },
  };

  async function initNativePush(box) {
    const status = document.getElementById('push-status');
    const button = box.querySelector('[data-push-toggle]');
    const say = (key) => { if (status) status.textContent = box.dataset[key] || ''; };
    let token = (window.LLApp && window.LLApp.pushToken) || '';
    let state;
    try {
      state = await (await fetch('/mobile/push?token=' + encodeURIComponent(token),
        { credentials: 'same-origin' })).json();
    } catch (e) {
      return;
    }
    if (!state.enabled || !state.signedIn) return;
    box.classList.remove('hidden');
    let on = !!state.subscribed;

    function render() {
      if (button) button.textContent = on ? box.dataset.labelOff : box.dataset.labelOn;
      say(on ? 'on' : 'off');
    }
    render();
    if (!button) return;
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        if (on) {
          await postJson('/mobile/push/remove', { token: token });
          on = false;
        } else {
          const answer = await askNative('push:enable');
          if (answer.status === 'denied') {
            say('blocked');
            button.disabled = false;
            return;
          }
          if (!answer.token) throw new Error('no token');
          token = answer.token;
          await postJson('/mobile/push', nativeDevice(token));
          on = true;
        }
      } catch (error) {
        console.warn('App push settings failed', error);
        say('error');
        button.disabled = false;
        return;
      }
      button.disabled = false;
      render();
    });
  }

  async function initPush() {
    const box = document.getElementById('push-settings');
    if (!box) return;
    if (isNativeApp()) {
      await initNativePush(box);
      return;
    }
    const status = document.getElementById('push-status');
    const button = box.querySelector('[data-push-toggle]');
    const iosHint = document.getElementById('push-ios-hint');
    const say = (key) => { if (status) status.textContent = box.dataset[key] || ''; };
    let config;
    try {
      config = await (await fetch('/push/config', { credentials: 'same-origin' })).json();
    } catch (e) {
      return;
    }
    if (!config.enabled || !config.signedIn) return;
    box.classList.remove('hidden');
    const supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
    if (!supported) {
      if (isIos() && !isStandalone() && iosHint) iosHint.classList.remove('hidden');
      say('unsupported');
      if (button) button.classList.add('hidden');
      return;
    }
    const registration = await navigator.serviceWorker.ready;
    let subscription = await registration.pushManager.getSubscription();

    function render() {
      const on = !!subscription;
      if (button) button.textContent = on ? box.dataset.labelOff : box.dataset.labelOn;
      if (Notification.permission === 'denied') {
        say('blocked');
        if (button) button.disabled = true;
      } else {
        say(on ? 'on' : 'off');
      }
    }

    // The browser still has a subscription the server forgot (or vice versa): resync.
    if (subscription && !config.subscribed) {
      try { await postJson('/push/subscribe', subscription.toJSON()); } catch (e) { /* shown as on anyway */ }
    }
    render();

    if (button) {
      button.addEventListener('click', async () => {
        button.disabled = true;
        try {
          if (subscription) {
            const endpoint = subscription.endpoint;
            await subscription.unsubscribe();
            subscription = null;
            await postJson('/push/unsubscribe', { endpoint: endpoint });
          } else {
            const permission = await Notification.requestPermission();
            if (permission !== 'granted') {
              render();
              return;
            }
            subscription = await registration.pushManager.subscribe({
              userVisibleOnly: true,
              applicationServerKey: urlBase64ToUint8Array(config.publicKey),
            });
            await postJson('/push/subscribe', subscription.toJSON());
          }
        } catch (error) {
          console.warn('Push settings failed', error);
          say('error');
          button.disabled = false;
          return;
        }
        button.disabled = false;
        render();
      });
    }
  }

  /* ---------- start ---------- */
  document.addEventListener('DOMContentLoaded', () => {
    // Opening a remembered code's page settles it.
    LLScanQueue.remove(currentPath());
    renderOnline();
    renderIosHint();
    initPush();
  });
  window.addEventListener('online', renderOnline);
  window.addEventListener('offline', renderOnline);
  window.addEventListener('storage', (event) => { if (event.key === QUEUE_KEY) renderQueue(); });

  if ('serviceWorker' in navigator && window.isSecureContext && !isNativeApp()) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch((error) => {
        console.warn('Service worker registration failed', error);
      });
    });
  }
})();
