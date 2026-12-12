/*
 * QR scanner for /dashboard/scan and its offline copy (#181).
 *
 * The cards and posters carry full URLs (https://app.leagueledger.net/redeem/<code>,
 * .../checkin/<league>?venue=..&sig=..). Only our own redeem and check-in paths
 * are followed; a bare code is treated as a redeem code. Anything else (a
 * foreign website) is refused, so a planted QR code cannot send players away.
 *
 * Without a network the scan is remembered (window.LLScanQueue from pwa.js)
 * and offered again once the phone is back online.
 */
(function () {
  'use strict';

  const OWN_HOSTS = /(^|\.)leagueledger\.net$/i;
  const BARE_CODE = /^[A-Za-z0-9_-]{4,128}$/;

  function targetPath(text) {
    const value = (text || '').trim();
    if (BARE_CODE.test(value)) return '/redeem/' + encodeURIComponent(value);
    let url;
    try {
      url = new URL(value, window.location.origin);
    } catch (e) {
      return null;
    }
    const ownHost = url.origin === window.location.origin || (url.protocol === 'https:' && OWN_HOSTS.test(url.hostname));
    if (!ownHost) return null;
    const redeem = url.pathname.match(/^\/redeem\/([^/]+)\/?$/);
    if (redeem && redeem[1] !== 'scan') return '/redeem/' + redeem[1];
    if (/^\/checkin\/[^/]+\/?$/.test(url.pathname)) return url.pathname + url.search;
    return null;
  }
  window.LLTargetPath = targetPath;

  document.addEventListener('DOMContentLoaded', () => {
    const reader = document.getElementById('qr-reader');
    const root = document.getElementById('qr-scan');
    if (!reader || !root) return;
    const overlay = document.getElementById('scanner-overlay');
    const status = document.getElementById('scan-status');
    const cameraSelect = document.getElementById('camera-select');
    const text = root.dataset;

    function showStatus(message, tone) {
      if (!status) return;
      status.textContent = message;
      status.className = 'mt-4 rounded-md px-3 py-2 text-sm font-semibold ' +
        (tone === 'ok' ? 'bg-kdq-forest text-kdq-paper' : 'bg-kdq-gold text-kdq-deep');
      status.classList.remove('hidden');
    }

    function rememberOrGo(path) {
      if (navigator.onLine) {
        if (overlay) {
          overlay.textContent = '';
          const box = document.createElement('div');
          box.className = 'text-white text-center';
          box.textContent = text.detected;
          overlay.appendChild(box);
          overlay.style.backgroundColor = 'rgba(18, 60, 48, 0.85)';
          overlay.style.display = 'flex';
        }
        window.location.href = path;
        return true;
      }
      if (window.LLScanQueue && window.LLScanQueue.add(path)) {
        showStatus(text.saved, 'ok');
        return false;
      }
      showStatus(text.unknown, 'warn');
      return false;
    }

    // Manual entry: offline it is remembered like a scan.
    const manual = document.getElementById('manual-code-form');
    if (manual) {
      manual.addEventListener('submit', (event) => {
        if (navigator.onLine) return;
        event.preventDefault();
        const input = manual.querySelector('input[name="code"]');
        const path = targetPath(input ? input.value : '');
        if (path && window.LLScanQueue && window.LLScanQueue.add(path)) {
          showStatus(text.saved, 'ok');
          if (input) input.value = '';
        } else {
          showStatus(text.unknown, 'warn');
        }
      });
    }

    if (typeof Html5Qrcode === 'undefined' || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (overlay) overlay.textContent = text.noCamera;
      return;
    }

    const scanner = new Html5Qrcode('qr-reader');
    const config = { fps: 10, qrbox: { width: 250, height: 250 } };
    let busy = false;
    let lastPath = null;

    async function onScan(decodedText) {
      if (busy) return;
      const path = targetPath(decodedText);
      if (!path) {
        showStatus(text.unknown, 'warn');
        return;
      }
      if (!navigator.onLine && path === lastPath) return; // same card still in view
      busy = true;
      lastPath = path;
      if (rememberOrGo(path)) {
        try { await scanner.stop(); } catch (e) { /* ignored */ }
        return;
      }
      // Offline: keep scanning, so a whole stack of cards can be read in one go.
      setTimeout(() => { busy = false; }, 1500);
    }

    async function start(camera) {
      try {
        if (scanner.isScanning) await scanner.stop();
        await scanner.start(camera, config, onScan, () => undefined);
        if (overlay) overlay.style.display = 'none';
      } catch (error) {
        if (overlay) {
          overlay.style.display = 'flex';
          overlay.textContent = text.noCamera;
        }
        console.warn('Camera could not be started', error);
      }
    }

    start({ facingMode: 'environment' });

    if (cameraSelect) {
      Html5Qrcode.getCameras().then((devices) => {
        cameraSelect.textContent = '';
        const auto = document.createElement('option');
        auto.value = '';
        auto.textContent = text.backCamera;
        cameraSelect.appendChild(auto);
        devices.forEach((device, index) => {
          const option = document.createElement('option');
          option.value = device.id;
          option.textContent = device.label || ('Camera ' + (index + 1));
          cameraSelect.appendChild(option);
        });
      }).catch(() => {
        cameraSelect.textContent = '';
        const none = document.createElement('option');
        none.value = '';
        none.textContent = text.noCamera;
        cameraSelect.appendChild(none);
      });
      cameraSelect.addEventListener('change', () => {
        start(cameraSelect.value ? { deviceId: { exact: cameraSelect.value } } : { facingMode: 'environment' });
      });
    }
  });
})();
