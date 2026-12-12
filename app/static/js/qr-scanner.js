// QR scanner page (issue #181): in-page camera scan with the browser's own
// BarcodeDetector, the bundled html5-qrcode as fallback (iPhone/Firefox), and
// "use your camera app" as the last resort. Online, a scan opens the normal
// redeem page. Offline, the code goes into the queue (scan-queue.js) and is
// sent automatically once the phone is back online.
(function () {
  'use strict';

  var root = document.getElementById('qr-scan');
  if (!root || !window.LLScanQueue) return;
  var queue = window.LLScanQueue;
  var t = (window.LLPwa && window.LLPwa.t) || function (key) { return key; };

  var video = document.getElementById('qr-video');
  var reader = document.getElementById('qr-reader');
  var overlay = document.getElementById('scanner-overlay');
  var startButton = document.getElementById('scan-start');
  var message = document.getElementById('scan-message');
  var list = document.getElementById('scan-queue');
  var listBox = document.getElementById('scan-queue-box');
  var syncButton = document.getElementById('scan-sync');
  var manualForm = document.getElementById('manual-code-form');
  var fallbackUrl = root.getAttribute('data-html5-qrcode');

  var stream = null;
  var html5 = null;
  var busy = false;

  function say(text, tone) {
    message.textContent = text || '';
    message.className = 'mt-4 text-sm font-semibold ' + (tone === 'bad' ? 'text-red-700' : 'text-irish-green');
  }

  function owner() { return window.LLPwa && window.LLPwa.scanOwner ? window.LLPwa.scanOwner() : null; }

  // --- A code was read ----------------------------------------------------------
  function handle(text) {
    if (busy) return;
    var code = queue.extractCode(text);
    if (!code) { say(t('not_a_code'), 'bad'); return; }
    busy = true;
    if (navigator.onLine) {
      stop();
      say(t('opening'));
      window.location.href = '/redeem/' + encodeURIComponent(code);
      return;
    }
    queue.add(code, owner()).then(function () {
      say(t('saved_offline'));
      queue.requestBackgroundSync();
      return renderQueue();
    }, function () { say(t('not_a_code'), 'bad'); }).then(function () {
      setTimeout(function () { busy = false; }, 1500);
    });
  }

  // --- Camera ---------------------------------------------------------------------
  function cameraAppHint() {
    overlay.classList.remove('hidden');
    overlay.textContent = t('camera_app');
  }

  function supportsDetector() {
    if (!('BarcodeDetector' in window) || !window.BarcodeDetector.getSupportedFormats) return Promise.resolve(false);
    return window.BarcodeDetector.getSupportedFormats().then(function (formats) {
      return formats.indexOf('qr_code') !== -1;
    }, function () { return false; });
  }

  function startDetector() {
    var detector = new window.BarcodeDetector({ formats: ['qr_code'] });
    return navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false }).then(function (media) {
      stream = media;
      video.srcObject = media;
      video.classList.remove('hidden');
      overlay.classList.add('hidden');
      return video.play();
    }).then(function () {
      function tick() {
        if (!stream) return;
        detector.detect(video).then(function (codes) {
          if (codes && codes.length) handle(codes[0].rawValue);
        }).catch(function () { /* frame not ready */ }).then(function () {
          if (stream) setTimeout(tick, 250);
        });
      }
      tick();
    });
  }

  function loadFallback() {
    if (window.Html5Qrcode) return Promise.resolve(true);
    if (!fallbackUrl) return Promise.resolve(false);
    return new Promise(function (resolve) {
      var script = document.createElement('script');
      script.src = fallbackUrl;
      script.onload = function () { resolve(!!window.Html5Qrcode); };
      script.onerror = function () { resolve(false); };
      document.head.appendChild(script);
    });
  }

  function startFallback() {
    return loadFallback().then(function (ok) {
      if (!ok) throw new Error('no-scanner');
      reader.classList.remove('hidden');
      overlay.classList.add('hidden');
      html5 = new window.Html5Qrcode('qr-reader');
      return html5.start({ facingMode: 'environment' }, { fps: 10, qrbox: { width: 220, height: 220 } },
        function (decoded) { handle(decoded); }, function () { /* no code in this frame */ });
    });
  }

  function stop() {
    if (stream) { stream.getTracks().forEach(function (track) { track.stop(); }); stream = null; }
    if (html5 && html5.isScanning) { html5.stop().catch(function () {}); }
  }

  function start() {
    say('');
    startButton.disabled = true;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      cameraAppHint();
      return;
    }
    supportsDetector().then(function (native) {
      return native ? startDetector() : startFallback();
    }).then(function () {
      startButton.classList.add('hidden');
    }, function () {
      stop();
      startButton.disabled = false;
      cameraAppHint();
    });
  }

  startButton.addEventListener('click', start);
  window.addEventListener('pagehide', stop);

  // Manual entry: offline it goes into the queue instead of a failing page load.
  if (manualForm) {
    manualForm.addEventListener('submit', function (event) {
      if (navigator.onLine) return;
      event.preventDefault();
      var input = manualForm.querySelector('input[name="code"]');
      handle(input ? input.value : '');
      if (input) input.value = '';
    });
  }

  // --- The queue --------------------------------------------------------------------
  function label(item) {
    var r = item.result || {};
    if (item.state === 'pending') {
      if (item.status === 'login_required') return t('state_login');
      if (item.status === 'other_user') return t('state_other_user');
      return t('state_waiting');
    }
    if (item.state === 'done') {
      // own: this account booked it already (e.g. the answer to the first send got lost).
      if (item.status === 'already_redeemed' && !r.own) return t('state_already');
      return r.team ? t('state_redeemed', { points: r.points || 0, team: r.team }) : t('state_redeemed_short');
    }
    if (item.state === 'action') return t('state_choose_team');
    return t('state_failed_' + item.status) !== 'state_failed_' + item.status ? t('state_failed_' + item.status) : t('state_failed');
  }

  function when(iso) {
    try {
      return new Date(iso).toLocaleString(document.documentElement.lang || undefined,
        { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
    } catch (e) { return ''; }
  }

  function renderQueue() {
    return queue.all().then(function (items) {
      items.sort(function (a, b) { return (b.scanned_at || '').localeCompare(a.scanned_at || ''); });
      list.textContent = '';
      listBox.classList.toggle('hidden', items.length === 0);
      var pending = 0;
      items.forEach(function (item) {
        if (item.state === 'pending') pending += 1;
        var row = document.createElement('li');
        row.className = 'scan-item scan-item-' + item.state;
        var head = document.createElement('div');
        head.className = 'flex justify-between gap-2';
        var code = document.createElement('span');
        code.className = 'font-mono font-semibold';
        code.textContent = item.code;
        var time = document.createElement('span');
        time.className = 'text-xs text-gray-500';
        time.textContent = when(item.scanned_at);
        head.appendChild(code);
        head.appendChild(time);
        row.appendChild(head);
        var state = document.createElement('div');
        state.className = 'text-sm';
        state.textContent = label(item);
        row.appendChild(state);

        var actions = document.createElement('div');
        actions.className = 'mt-1 flex gap-3 text-sm';
        if (item.state === 'pending' && item.status === 'login_required') {
          var login = document.createElement('a');
          login.href = '/auth/login?next=/dashboard/scan';
          login.className = 'underline text-irish-green font-semibold';
          login.textContent = t('sign_in');
          actions.appendChild(login);
        }
        if (item.state === 'action' && item.result && item.result.url) {
          var choose = document.createElement('a');
          choose.href = item.result.url;
          choose.className = 'underline text-irish-green font-semibold';
          choose.textContent = t('choose_team');
          choose.addEventListener('click', function () { queue.remove(item.id); });
          actions.appendChild(choose);
        }
        if (item.state !== 'pending') {
          var dismiss = document.createElement('button');
          dismiss.type = 'button';
          dismiss.className = 'underline text-gray-600';
          dismiss.textContent = t('dismiss');
          dismiss.addEventListener('click', function () { queue.remove(item.id).then(renderQueue); });
          actions.appendChild(dismiss);
        }
        if (actions.childNodes.length) row.appendChild(actions);
        list.appendChild(row);
      });
      syncButton.classList.toggle('hidden', pending === 0 || !navigator.onLine);
    }).catch(function () { listBox.classList.add('hidden'); });
  }

  syncButton.addEventListener('click', function () {
    syncButton.disabled = true;
    var run = window.LLPwa && window.LLPwa.syncNow ? window.LLPwa.syncNow() : queue.sync();
    Promise.resolve(run).then(renderQueue).then(function () { syncButton.disabled = false; });
  });
  window.addEventListener('online', function () { setTimeout(renderQueue, 500); });
  window.addEventListener('offline', renderQueue);
  if (window.BroadcastChannel) {
    var channel = new BroadcastChannel(queue.CHANNEL);
    channel.onmessage = renderQueue;
  }

  // Opened from a /redeem/<code> link while offline: the service worker showed
  // this page instead. Keep the code; a reload once online opens the real page.
  var linked = window.location.pathname.match(/^\/redeem\/([^/]+)$/);
  if (linked && linked[1] !== 'scan') {
    var code = null;
    try { code = queue.extractCode(decodeURIComponent(linked[1])); } catch (e) { code = null; }
    if (code) {
      queue.add(code, owner()).then(function () {
        say(t('saved_offline'));
        queue.requestBackgroundSync();
        renderQueue();
      });
    }
  }
  renderQueue();
})();
