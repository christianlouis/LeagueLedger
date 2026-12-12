// Offline scan queue (issue #181). Shared by the pages and the service worker.
//
// A code scanned (or a /redeem/<code> link opened) without a connection is
// stored in IndexedDB with its scan time and the id of the account that was
// signed in. Once the phone is online again the queue is replayed against
// POST /redeem/sync, one code after another: by the page on load and on the
// "online" event, and by the service worker via Background Sync where the
// browser supports it. A Web Lock keeps page and worker from replaying at the
// same time; the server is idempotent anyway (a second replay answers
// "already_redeemed"), so nothing is ever booked twice and no scan is dropped
// before the server gave a definite answer.
(function (global) {
  'use strict';

  var DB_NAME = 'leagueledger';
  var DB_VERSION = 1;
  var STORE = 'scans';
  var LOCK_NAME = 'll-scan-queue';
  var SYNC_TAG = 'll-scan-sync';
  var CHANNEL = 'll-scan-queue';
  var CODE_PATTERN = /^[A-Za-z0-9_-]{4,128}$/;

  // Server answers -> what happens with the entry.
  var DONE = { redeemed: 1, already_redeemed: 1 };
  var ACTION = { needs_team: 1 };
  var FAILED = { invalid: 1, expired: 1, cancelled: 1, used_up: 1 };
  // Keep the entry and stop for now (try again later).
  var STOP = { login_required: 1, rate_limited: 1, bad_request: 1, retry: 1 };

  function openDb() {
    return new Promise(function (resolve, reject) {
      if (!global.indexedDB) { reject(new Error('no-indexeddb')); return; }
      var request = global.indexedDB.open(DB_NAME, DB_VERSION);
      request.onupgradeneeded = function () {
        var db = request.result;
        if (!db.objectStoreNames.contains(STORE)) {
          db.createObjectStore(STORE, { keyPath: 'id', autoIncrement: true });
        }
      };
      request.onsuccess = function () { resolve(request.result); };
      request.onerror = function () { reject(request.error); };
    });
  }

  function tx(mode, work) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var transaction = db.transaction(STORE, mode);
        var store = transaction.objectStore(STORE);
        var result;
        Promise.resolve(work(store, function (value) { result = value; })).catch(reject);
        transaction.oncomplete = function () { db.close(); resolve(result); };
        transaction.onerror = function () { db.close(); reject(transaction.error); };
        transaction.onabort = function () { db.close(); reject(transaction.error); };
      });
    });
  }

  function all() {
    return tx('readonly', function (store, done) {
      var request = store.getAll();
      request.onsuccess = function () { done(request.result || []); };
    });
  }

  function put(item) {
    item.updated_at = new Date().toISOString();
    return tx('readwrite', function (store, done) {
      var request = store.put(item);
      request.onsuccess = function () { item.id = request.result; done(item); };
    });
  }

  function remove(id) {
    return tx('readwrite', function (store) { store.delete(id); }).then(notify);
  }

  function notify() {
    try {
      if (global.BroadcastChannel) {
        var channel = new global.BroadcastChannel(CHANNEL);
        channel.postMessage({ type: 'changed' });
        channel.close();
      }
    } catch (e) { /* older browsers: pages refresh on their own events */ }
  }

  // "https://host/redeem/ABC123" or plain "ABC123" -> "ABC123"; anything else -> null.
  function extractCode(text) {
    if (typeof text !== 'string') return null;
    var value = text.trim();
    var match = value.match(/\/redeem\/([^/?#\s]+)/);
    if (match) {
      try { value = decodeURIComponent(match[1]); } catch (e) { return null; }
    }
    if (value === 'scan' || value === 'sync' || value === 'manual') return null;
    return CODE_PATTERN.test(value) ? value : null;
  }

  // Store a scan. The same code of the same account is kept only once.
  function add(code, userId) {
    var clean = extractCode(code);
    if (!clean) return Promise.reject(new Error('invalid-code'));
    var owner = userId ? String(userId) : null;
    return all().then(function (items) {
      for (var i = 0; i < items.length; i++) {
        var item = items[i];
        if (item.code === clean && item.user_id === owner && item.state !== 'failed') return item;
      }
      return put({
        code: clean, user_id: owner, scanned_at: new Date().toISOString(),
        state: 'pending', status: 'waiting', attempts: 0
      });
    }).then(function (item) { notify(); return item; });
  }

  function pendingCount() {
    return all().then(function (items) {
      return items.filter(function (item) { return item.state === 'pending'; }).length;
    });
  }

  function send(item) {
    return global.fetch('/redeem/sync', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify({ code: item.code, scanned_at: item.scanned_at, expected_user_id: item.user_id })
    }).then(function (response) {
      var type = response.headers.get('Content-Type') || '';
      if (type.indexOf('application/json') === -1) {
        // e.g. the CSRF origin check (403, plain text) or a proxy error page
        return { status: 'retry', http: response.status };
      }
      return response.json().then(function (body) {
        body = body || {};
        if (!body.status) body.status = response.status >= 500 ? 'retry' : 'bad_request';
        return body;
      }, function () { return { status: 'retry', http: response.status }; });
    });
    // A rejected fetch (no connection) propagates: the caller stops and keeps everything.
  }

  function replay() {
    return all().then(function (items) {
      var pending = items.filter(function (item) { return item.state === 'pending'; });
      var summary = { sent: 0, remaining: pending.length, stopped: null };
      var index = 0;

      function next() {
        if (index >= pending.length) return summary;
        var item = pending[index++];
        item.attempts = (item.attempts || 0) + 1;
        return send(item).then(function (answer) {
          item.status = answer.status;
          item.result = { team: answer.team || null, points: answer.points || 0,
                          achievement: answer.achievement || null, url: answer.url || null,
                          own: !!answer.own };
          if (DONE[answer.status]) item.state = 'done';
          else if (ACTION[answer.status]) item.state = 'action';
          else if (FAILED[answer.status]) item.state = 'failed';
          return put(item).then(function () {
            if (item.state !== 'pending') { summary.sent += 1; summary.remaining -= 1; }
            if (STOP[answer.status] || (item.state === 'pending' && answer.status !== 'other_user')) {
              summary.stopped = answer.status;
              return summary;
            }
            return next();
          });
        });
      }
      return next();
    });
  }

  // Replay the queue (one runner at a time). Rejects when the network is gone.
  function sync() {
    var locks = global.navigator && global.navigator.locks;
    var run = function () { return replay().then(function (summary) { notify(); return summary; }); };
    if (locks && locks.request) return locks.request(LOCK_NAME, run);
    return run();
  }

  // Ask the service worker to replay once the connection is back (Background Sync).
  function requestBackgroundSync() {
    var nav = global.navigator;
    if (!nav || !nav.serviceWorker || !nav.serviceWorker.ready) return Promise.resolve(false);
    return nav.serviceWorker.ready.then(function (registration) {
      if (registration.sync && registration.sync.register) {
        return registration.sync.register(SYNC_TAG).then(function () { return true; });
      }
      return false;
    }).catch(function () { return false; });
  }

  global.LLScanQueue = {
    SYNC_TAG: SYNC_TAG,
    CHANNEL: CHANNEL,
    add: add,
    all: all,
    remove: remove,
    pendingCount: pendingCount,
    sync: sync,
    extractCode: extractCode,
    requestBackgroundSync: requestBackgroundSync
  };
})(typeof self !== 'undefined' ? self : this);
