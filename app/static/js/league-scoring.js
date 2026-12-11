/**
 * League form: live preview of the placement points scheme and the
 * "this changes past nights" warning (#222). CSP-safe: no inline code,
 * all texts come from data attributes rendered by the template.
 *
 * The server validates the same rules (app/views/admin_leagues.py,
 * parse_points_scheme); this only gives instant feedback.
 */
(function () {
  'use strict';

  function parseScheme(text, max) {
    var parts = text.split(/[,;\s]+/).filter(function (part) { return part !== ''; });
    if (parts.length === 0) return { table: null };
    if (parts.length > max) return { error: 'too-many' };
    var table = [];
    for (var i = 0; i < parts.length; i += 1) {
      if (!/^[+-]?\d+$/.test(parts[i])) return { error: 'invalid' };
      var value = parseInt(parts[i], 10);
      if (value < 0) return { error: 'negative' };
      if (table.length && value > table[table.length - 1]) return { error: 'increasing' };
      table.push(value);
    }
    return { table: table };
  }

  function sameScheme(a, b, max) {
    var left = parseScheme(a, max);
    var right = parseScheme(b, max);
    if (left.error || right.error) return a.trim() === b.trim();
    return (left.table || []).join(',') === (right.table || []).join(',');
  }

  function renderPreview(preview, input) {
    var max = parseInt(input.dataset.max, 10) || 30;
    var text = input.value.trim() || preview.dataset.default;
    var result = parseScheme(text, max);
    while (preview.firstChild) preview.removeChild(preview.firstChild);

    if (result.error) {
      var message = document.createElement('p');
      message.className = 'text-red-700';
      var key = 'msg' + result.error.replace(/(^|-)(\w)/g, function (_m, _d, c) { return c.toUpperCase(); });
      message.textContent = preview.dataset[key] || preview.dataset.msgInvalid;
      preview.appendChild(message);
      input.setAttribute('aria-invalid', 'true');
      return;
    }
    input.removeAttribute('aria-invalid');

    var list = document.createElement('ol');
    list.className = 'flex flex-wrap gap-2';
    result.table.forEach(function (points, index) {
      var item = document.createElement('li');
      item.className = 'px-2 py-1 rounded bg-kdq-sage border border-kdq-rule';
      var label = preview.dataset.labelPlace + ' ' + (index + 1);
      if (index === result.table.length - 1) label += ' ' + preview.dataset.labelRest;
      item.textContent = label + ': ' + points + ' ' + preview.dataset.labelPoints;
      list.appendChild(item);
    });
    preview.appendChild(list);
  }

  function updateWarning(warning, input, radios) {
    if (!warning) return;
    if (warning.hasAttribute('data-force-show')) {
      warning.classList.remove('hidden');
      return;
    }
    var max = input ? parseInt(input.dataset.max, 10) || 30 : 30;
    var changed = false;
    if (input && input.dataset.original !== undefined) {
      changed = !sameScheme(input.value, input.dataset.original, max);
    }
    radios.forEach(function (radio) {
      if (radio.checked && radio.dataset.original && radio.value !== radio.dataset.original) changed = true;
    });
    warning.classList.toggle('hidden', !changed);
  }

  document.addEventListener('DOMContentLoaded', function () {
    var input = document.querySelector('[data-points-scheme]');
    var preview = document.querySelector('[data-points-preview]');
    var warning = document.querySelector('[data-scoring-warning]');
    var radios = Array.prototype.slice.call(document.querySelectorAll('[data-scoring-rule]'));

    function refresh() {
      if (input && preview) renderPreview(preview, input);
      updateWarning(warning, input, radios);
    }

    if (input) input.addEventListener('input', refresh);
    radios.forEach(function (radio) { radio.addEventListener('change', refresh); });
    refresh();
  });
}());
