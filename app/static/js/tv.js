/**
 * Pub TV (/leagues/<slug>/tv, #224).
 * Rotates the slides every data-interval seconds, shows the time in
 * Europe/Berlin, polls data-poll-url every 60 s and reloads the page when its
 * version changed. A full reload every 30 minutes keeps a TV that runs for
 * days fresh (new day, new code) even if a poll was missed.
 */
(function () {
  'use strict';
  const body = document.body;
  const slides = Array.prototype.slice.call(document.querySelectorAll('.tv-slide'));
  const dotsList = document.querySelector('.tv-dots');
  const seconds = Math.min(120, Math.max(8, parseInt(body.dataset.interval, 10) || 20));
  const POLL_MS = 60 * 1000;
  const RELOAD_MS = 30 * 60 * 1000;
  let current = 0;

  const dots = slides.map(function () {
    const dot = document.createElement('li');
    if (dotsList && slides.length > 1) dotsList.appendChild(dot);
    return dot;
  });

  function show(index) {
    slides.forEach(function (slide, i) { slide.classList.toggle('is-active', i === index); });
    dots.forEach(function (dot, i) { dot.classList.toggle('is-active', i === index); });
  }

  show(0);
  if (slides.length > 1) {
    setInterval(function () {
      current = (current + 1) % slides.length;
      show(current);
    }, seconds * 1000);
  }

  // Clock in the pub's time zone.
  const clock = document.getElementById('tv-clock');
  if (clock && window.Intl) {
    let format;
    try {
      format = new Intl.DateTimeFormat(body.dataset.lang || 'de', {
        timeZone: 'Europe/Berlin', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
      });
    } catch (e) {
      format = null;
    }
    const tick = function () { if (format) clock.textContent = format.format(new Date()); };
    tick();
    setInterval(tick, 10 * 1000);
  }

  // Reload when the data behind the page changed.
  const pollUrl = body.dataset.pollUrl;
  const version = body.dataset.version;
  if (pollUrl && version && window.fetch) {
    setInterval(function () {
      fetch(pollUrl, { cache: 'no-store', credentials: 'same-origin' })
        .then(function (response) { return response.ok ? response.json() : null; })
        .then(function (data) {
          if (data && data.version && data.version !== version) window.location.reload();
        })
        .catch(function () { /* offline for a moment: try again next time */ });
    }, POLL_MS);
  }
  setTimeout(function () { window.location.reload(); }, RELOAD_MS);
}());
