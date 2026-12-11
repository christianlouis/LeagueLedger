// Score sheet photo (issue #223): send the current header fields along with the
// photo, show a busy state, and clear the "please check" mark of a field once
// the quizmaster corrects it.
(function () {
  'use strict';
  var resultsForm = document.getElementById('results-form');
  var scanForm = document.getElementById('scan-form');

  if (scanForm && resultsForm) {
    scanForm.addEventListener('submit', function () {
      scanForm.querySelectorAll('[data-mirror]').forEach(function (hidden) {
        var source = resultsForm.elements.namedItem(hidden.getAttribute('data-mirror'));
        if (source && typeof source.value === 'string') hidden.value = source.value;
      });
      var button = document.getElementById('scan-submit');
      if (button) {
        button.disabled = true;
        button.textContent = button.getAttribute('data-busy-label') || button.textContent;
      }
    });
  }

  var rows = document.getElementById('result-rows');
  if (!rows) return;

  function clearFlag(input) {
    var flag = input.getAttribute('data-scan-flag');
    input.classList.remove('scan-uncertain');
    input.removeAttribute('title');
    var row = input.closest('.result-row');
    var store = row && row.querySelector('.scan-flags');
    if (!store || !flag) return;
    store.value = store.value.split(',').filter(function (token) {
      return token && token !== flag && !(flag === 'name' && token === 'new');
    }).join(',');
    if (flag === 'name') {
      var badge = row.querySelector('.scan-new-badge');
      if (badge) badge.remove();
    }
  }

  rows.addEventListener('input', function (event) {
    var input = event.target;
    if (input.classList && input.classList.contains('scan-uncertain')) clearFlag(input);
  });

  // "Add team" clones the first row: the copy must not inherit its marks.
  var addRow = document.getElementById('add-row');
  if (addRow) {
    addRow.addEventListener('click', function () {
      var last = rows.lastElementChild;
      if (!last) return;
      last.querySelectorAll('.scan-uncertain').forEach(function (input) {
        input.classList.remove('scan-uncertain');
        input.removeAttribute('title');
      });
      last.querySelectorAll('.scan-new-badge').forEach(function (badge) { badge.remove(); });
    });
  }
})();
