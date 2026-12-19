/**
 * LeagueLedger Main JavaScript
 * Version: 1.0.0
 * Date: April 13, 2025
 */

// Initialize all components when document is ready
document.addEventListener('DOMContentLoaded', () => {
  initializeMobileMenu();
  initializeEmailLinks();
  setupModalHandlers();
  initializeTooltips();
  initializeDropdowns();
});

/*
 * Declarative replacements for inline event handlers, which the
 * Content-Security-Policy blocks (no 'unsafe-inline' for scripts):
 *   <form data-confirm="Sure?">            confirm before submitting
 *   <a|button data-confirm="Sure?">         confirm before following/clicking
 *   <select|input data-autosubmit>          submit the form on change
 *   <textarea|input data-select-on-click>   select the text on click
 *   <button data-print>                     window.print()
 *   <button data-copy-target="#id">         copy the text of #id, show #id-done
 *   <button data-embed-load>                load the third-party embeds (click-to-load)
 * Delegated on document, so they also work for markup added later.
 */
document.addEventListener('submit', (e) => {
  const form = e.target;
  if (form instanceof HTMLFormElement && form.dataset.confirm !== undefined) {
    if (!window.confirm(form.dataset.confirm)) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }
}, true);

document.addEventListener('click', (e) => {
  const target = e.target instanceof Element ? e.target : null;
  if (!target) return;
  const confirmEl = target.closest('a[data-confirm], button[data-confirm]');
  if (confirmEl && !window.confirm(confirmEl.dataset.confirm)) {
    e.preventDefault();
    e.stopImmediatePropagation();
    return;
  }
  const selectEl = target.closest('[data-select-on-click]');
  if (selectEl && typeof selectEl.select === 'function') {
    selectEl.select();
  }
  if (target.closest('[data-print]')) {
    window.print();
  }
  const copyEl = target.closest('[data-copy-target]');
  if (copyEl) {
    copyText(copyEl.dataset.copyTarget);
  }
  const embedEl = target.closest('[data-embed-load]');
  if (embedEl) {
    const remember = document.getElementById('embed-remember');
    if (remember && remember.checked) {
      try { window.localStorage.setItem(EMBED_CONSENT_KEY, '1'); } catch (err) { /* private mode */ }
    }
    loadEmbeds();
  }
  if (target.closest('[data-embed-forget]')) {
    // Withdraw the remembered consent: as easy as giving it (GDPR Art. 7(3)).
    try { window.localStorage.removeItem(EMBED_CONSENT_KEY); } catch (err) { /* private mode */ }
    window.location.reload();
  }
}, true);

/*
 * Copy the value/text of an element to the clipboard (social media captions).
 */
function copyText(selector) {
  const source = document.querySelector(selector);
  if (!source) return;
  const text = 'value' in source ? source.value : source.textContent;
  const done = () => {
    const note = document.querySelector(selector + '-done');
    if (note) note.classList.remove('hidden');
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done);
  } else if (typeof source.select === 'function') {
    source.select();
    document.execCommand('copy');
    done();
  }
}

/*
 * Third-party embeds (Instagram/Facebook) are only placeholders until the
 * visitor clicks "load": no request to Meta before that (GDPR). The choice can
 * be remembered in localStorage for this site.
 */
const EMBED_CONSENT_KEY = 'leagueledger-social-embeds';

function loadEmbeds() {
  document.querySelectorAll('[data-embed-src]').forEach((slot) => {
    if (slot.querySelector('iframe')) return;
    const frame = document.createElement('iframe');
    frame.src = slot.dataset.embedSrc;
    frame.title = slot.dataset.embedTitle || '';
    frame.loading = 'lazy';
    if (slot.dataset.embedScroll !== 'yes') frame.setAttribute('scrolling', 'no');
    frame.setAttribute('allowtransparency', 'true');
    frame.setAttribute('allow', 'encrypted-media; picture-in-picture; web-share');
    frame.style.border = '0';
    frame.style.width = '100%';
    frame.style.height = (slot.dataset.embedHeight || '600') + 'px';
    slot.replaceChildren(frame);
  });
  document.querySelectorAll('[data-embed-consent]').forEach((el) => el.classList.add('hidden'));
}

document.addEventListener('DOMContentLoaded', () => {
  let remembered = false;
  try { remembered = window.localStorage.getItem(EMBED_CONSENT_KEY) === '1'; } catch (err) { /* private mode */ }
  if (remembered && document.querySelector('[data-embed-src]')) {
    loadEmbeds();
    document.querySelectorAll('[data-embed-revoke]').forEach((el) => el.classList.remove('hidden'));
  }
});

document.addEventListener('change', (e) => {
  const el = e.target;
  if (el instanceof Element && el.matches('[data-autosubmit]') && el.form) {
    el.form.submit();  // same as the former onchange="this.form.submit()"
  }
});

/**
 * Mobile navigation toggle
 */
function initializeMobileMenu() {
  const button = document.getElementById('mobile-menu-button');
  const menu = document.getElementById('mobile-menu');
  if (!button || !menu) return;
  button.addEventListener('click', () => {
    menu.classList.toggle('hidden');
  });
}

/**
 * Turn obfuscated e-mail placeholders (.email-protection[data-email]) into mailto links
 */
function initializeEmailLinks() {
  document.querySelectorAll('.email-protection').forEach((element) => {
    const email = element.dataset.email;
    const link = document.createElement('a');
    link.href = 'mailto:' + email;
    link.textContent = email;
    link.className = element.className;
    element.parentNode.replaceChild(link, element);
  });
}

/**
 * Initialize modal handlers
 */
function setupModalHandlers() {
  // Find all elements meant to open modals
  const modalOpeners = document.querySelectorAll('[data-modal-target]');
  const modalClosers = document.querySelectorAll('[data-modal-close]');
  
  modalOpeners.forEach(opener => {
    opener.addEventListener('click', (e) => {
      e.preventDefault();
      const modalId = opener.getAttribute('data-modal-target');
      const modal = document.getElementById(modalId);
      
      if (modal) {
        modal.classList.remove('hidden');
      }
    });
  });
  
  modalClosers.forEach(closer => {
    closer.addEventListener('click', (e) => {
      e.preventDefault();
      const modal = closer.closest('.modal');
      
      if (modal) {
        modal.classList.add('hidden');
      }
    });
  });
  
  // Close modal when clicking outside
  document.addEventListener('click', (e) => {
    const modals = document.querySelectorAll('.modal:not(.hidden)');
    modals.forEach(modal => {
      if (e.target === modal) {
        modal.classList.add('hidden');
      }
    });
  });
}

/**
 * Initialize tooltips
 */
function initializeTooltips() {
  const tooltips = document.querySelectorAll('[data-tooltip]');
  
  tooltips.forEach(tooltip => {
    tooltip.addEventListener('mouseenter', (e) => {
      const text = tooltip.getAttribute('data-tooltip');
      
      // Create tooltip element
      const tooltipEl = document.createElement('div');
      tooltipEl.classList.add('tooltip');
      tooltipEl.textContent = text;
      
      // Position the tooltip
      const rect = tooltip.getBoundingClientRect();
      tooltipEl.style.top = (rect.top - 30) + 'px';
      tooltipEl.style.left = (rect.left + rect.width/2) + 'px';
      
      // Add to DOM
      document.body.appendChild(tooltipEl);
      
      // Save reference to remove it later
      tooltip._tooltipElement = tooltipEl;
    });
    
    tooltip.addEventListener('mouseleave', () => {
      if (tooltip._tooltipElement) {
        tooltip._tooltipElement.remove();
        tooltip._tooltipElement = null;
      }
    });
  });
}

/**
 * Initialize dropdown menus
 */
function initializeDropdowns() {
  const dropdowns = document.querySelectorAll('.dropdown-toggle');
  
  dropdowns.forEach(dropdown => {
    dropdown.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      
      const menu = dropdown.nextElementSibling;
      if (menu && menu.classList.contains('dropdown-menu')) {
        menu.classList.toggle('hidden');
      }
    });
  });
  
  // Close dropdowns when clicking elsewhere
  document.addEventListener('click', () => {
    const openDropdowns = document.querySelectorAll('.dropdown-menu:not(.hidden)');
    openDropdowns.forEach(menu => {
      menu.classList.add('hidden');
    });
  });
}
// Showcase inside an <iframe> on the pub's own website (/embed/pubs/<slug>): report the
// page height to the parent so the WordPress plugin / embed snippet can size the frame.
// Only a number is sent, nothing about the visitor.
document.addEventListener('DOMContentLoaded', () => {
  if (!document.body.hasAttribute('data-embed-resize') || window.parent === window) return;
  let last = 0;
  const report = () => {
    const height = Math.ceil(document.body.getBoundingClientRect().height);
    if (height === last) return;
    last = height;
    window.parent.postMessage({ type: 'leagueledger:height', height }, '*');
  };
  report();
  if ('ResizeObserver' in window) new ResizeObserver(report).observe(document.body);
  window.addEventListener('load', report);
});

/**
 * List filter: <input data-filter="#list-id"> hides the entries of that list whose
 * data-filter-text does not contain what was typed; [data-filter-empty] inside the
 * list shows when nothing is left.
 */
document.addEventListener('input', (e) => {
  const el = e.target;
  if (!(el instanceof HTMLInputElement) || !el.dataset.filter) return;
  const list = document.querySelector(el.dataset.filter);
  if (!list) return;
  const needle = el.value.trim().toLowerCase();
  let shown = 0;
  list.querySelectorAll('[data-filter-text]').forEach((row) => {
    const hit = !needle || row.dataset.filterText.toLowerCase().includes(needle);
    row.classList.toggle('hidden', !hit);
    if (hit) shown += 1;
  });
  const empty = list.querySelector('[data-filter-empty]');
  if (empty) empty.classList.toggle('hidden', shown > 0);
});

/** A link to something inside a folded <details> opens it (e.g. /auth/profile#connected-logins). */
function openDetailsForHash() {
  if (!window.location.hash) return;
  let target = null;
  try { target = document.querySelector(window.location.hash); } catch (err) { return; }
  for (let el = target; el; el = el.parentElement) {
    if (el.tagName === 'DETAILS') el.open = true;
  }
  if (target) target.scrollIntoView();
}
document.addEventListener('DOMContentLoaded', openDetailsForHash);
window.addEventListener('hashchange', openDetailsForHash);

/** <button data-show-older="#list"> reveals the [data-older] entries of that list and removes itself. */
document.addEventListener('click', (e) => {
  const button = e.target instanceof Element ? e.target.closest('[data-show-older]') : null;
  if (!button) return;
  const list = document.querySelector(button.dataset.showOlder);
  if (list) list.querySelectorAll('[data-older]').forEach((el) => { el.hidden = false; });
  (button.closest('p') || button).remove();
});
