/*
 * Navigation for the installed app (standalone mode), see app/app_nav.py.
 *
 * An installed web app has no browser back arrow, no reload and no address
 * bar. In standalone mode this script
 *   - marks <html class="ll-standalone"> (CSS shows the app bar and tab bar),
 *   - makes "Back" go back in the app's own history, or to the page's parent
 *     when there is none (opened from a push message or a link),
 *   - reloads the page on "Reload",
 *   - opens "More" as a sheet,
 *   - opens file downloads (CSV, PDF, calendar, images, ZIP) in a separate
 *     viewer on iPhone/iPad: in a home-screen app iOS would otherwise show the
 *     file in place, with no way back into the app.
 * In a normal browser tab it does nothing.
 */
(function () {
  'use strict';

  const DEPTH_KEY = 'll-app-depth';

  // The store app (mobile/) is a web view with "LeagueLedgerApp/<version>" in the user agent.
  function isNativeApp() {
    return /LeagueLedgerApp\//.test(window.navigator.userAgent || '');
  }

  function isStandalone() {
    return isNativeApp() || window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  }

  function isIos() {
    const ua = window.navigator.userAgent || '';
    return /iPad|iPhone|iPod/.test(ua) || (ua.includes('Macintosh') && navigator.maxTouchPoints > 1);
  }

  if (!isStandalone()) return;
  document.documentElement.classList.add('ll-standalone');

  /* ---------- in-app history depth ----------
   * history.length also counts pages from before the app was opened and is
   * never reduced, so we count ourselves: +1 per new page inside the app,
   * -1 when we went back. Only with depth > 0 does "Back" use history.back().
   */
  const WENT_BACK_KEY = 'll-app-went-back';
  function flag(set) {
    try {
      if (set === true) { sessionStorage.setItem(WENT_BACK_KEY, '1'); return true; }
      const was = sessionStorage.getItem(WENT_BACK_KEY) === '1';
      sessionStorage.removeItem(WENT_BACK_KEY);
      return was;
    } catch (e) { return false; }
  }

  function readDepth() {
    try { return parseInt(sessionStorage.getItem(DEPTH_KEY) || '0', 10) || 0; } catch (e) { return 0; }
  }
  function writeDepth(value) {
    try { sessionStorage.setItem(DEPTH_KEY, String(Math.max(0, value))); } catch (e) { /* ignored */ }
  }

  function navigationType() {
    const entry = performance.getEntriesByType && performance.getEntriesByType('navigation')[0];
    return entry ? entry.type : 'navigate';
  }

  function sameOriginReferrer() {
    try { return !!document.referrer && new URL(document.referrer).origin === window.location.origin; } catch (e) { return false; }
  }

  (function trackDepth() {
    const type = navigationType();
    if (type === 'back_forward') {
      // Our button already counted it; a swipe back (iOS edge gesture) lands here uncounted.
      if (!flag()) writeDepth(readDepth() - 1);
      return;
    }
    if (type === 'reload') return;
    writeDepth(sameOriginReferrer() ? readDepth() + 1 : 0);
  })();

  // A page restored from the back/forward cache does not run the code above again.
  window.addEventListener('pageshow', (event) => {
    if (event.persisted && !flag()) writeDepth(readDepth() - 1);
  });

  function goBack(fallback) {
    if (readDepth() > 0 && window.history.length > 1) {
      writeDepth(readDepth() - 1);
      flag(true);
      window.history.back();
      return;
    }
    writeDepth(0);
    window.location.href = fallback || '/';
  }

  /* ---------- file downloads ---------- */
  const FILE_PATTERN = /\.(csv|pdf|ics|png|jpe?g|zip|json)(\?|#|$)/i;
  const FILE_PATHS = /^\/(auth\/export-data)(\?|$)/;

  function isFileLink(link) {
    if (!(link instanceof HTMLAnchorElement)) return false;
    if (isNativeApp()) return false; // the store app handles downloads itself
    if (link.dataset.appInline !== undefined) return false;
    let url;
    try { url = new URL(link.href, window.location.href); } catch (e) { return false; }
    if (url.origin !== window.location.origin) return false;
    if (url.pathname.startsWith('/static/')) return false;
    return link.hasAttribute('download') || link.dataset.file !== undefined
      || FILE_PATTERN.test(url.pathname) || FILE_PATHS.test(url.pathname);
  }

  /* ---------- clicks ---------- */
  function setSheet(open) {
    const sheet = document.querySelector('[data-app-sheet]');
    const button = document.querySelector('[data-app-more]');
    if (!sheet) return;
    sheet.classList.toggle('hidden', !open);
    if (button) button.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  document.addEventListener('click', (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const back = target.closest('[data-app-back]');
    if (back) {
      event.preventDefault();
      goBack(back.dataset.fallback);
      return;
    }
    if (target.closest('[data-app-reload]')) {
      event.preventDefault();
      window.location.reload();
      return;
    }
    if (target.closest('[data-app-more]')) {
      event.preventDefault();
      const sheet = document.querySelector('[data-app-sheet]');
      setSheet(sheet && sheet.classList.contains('hidden'));
      return;
    }
    if (target.closest('[data-app-more-close]') || target.matches('[data-app-sheet]')) {
      setSheet(false);
      return;
    }
    const link = target.closest('a[href]');
    if (link && isIos() && isFileLink(link) && !event.defaultPrevented) {
      // iOS opens a new window of a home-screen app as an in-app browser with
      // a "Done" button: the file shows there and "Done" returns to the app.
      event.preventDefault();
      window.open(link.href, '_blank', 'noopener');
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') setSheet(false);
  });

  document.addEventListener('DOMContentLoaded', () => {
    const title = document.querySelector('[data-app-title]');
    if (title) {
      const heading = document.querySelector('main h1, h1');
      title.textContent = (heading && heading.textContent.trim()) || document.title;
    }
  });
})();
