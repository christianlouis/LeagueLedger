// Results form (quizmaster): nothing gets lost and nothing is sent twice.
// * the league select reloads the form for the chosen league
// * Enter in a field moves to the same field of the next row instead of
//   sending the form (the first submit button would save a draft)
// * the form is sent once; the pressed button shows what is happening
// * the x at the end of a row removes that team (the last row is only emptied)
// * a folded section with a missing required field opens before the browser complains
(function () {
  var form = document.getElementById('results-form');
  if (!form) return;

  var league = form.querySelector('select[data-league-switch]');
  if (league) {
    league.addEventListener('change', function () {
      window.location = '/quizmaster/results/new?league_id=' + encodeURIComponent(league.value);
    });
  }

  form.addEventListener('keydown', function (event) {
    if (event.key !== 'Enter' || event.isComposing) return;
    var field = event.target;
    if (!field.matches || !field.matches('input:not([type=checkbox]):not([type=submit]):not([type=file])')) return;
    event.preventDefault();
    var row = field.closest('.result-row');
    if (!row) return;
    var next = row.nextElementSibling;
    while (next && !next.classList.contains('result-row')) next = next.nextElementSibling;
    if (!next) {
      var add = document.getElementById('add-row');
      if (add) add.click();  // focuses the team name of the new row
      next = row.parentNode.lastElementChild;
    }
    var target = next && field.name ? next.querySelector('input[name="' + field.name + '"]') : null;
    if (target) { target.focus(); if (target.select) target.select(); }
  });

  var rows = document.getElementById('result-rows');
  if (rows) {
    rows.addEventListener('click', function (event) {
      var button = event.target.closest ? event.target.closest('.remove-row') : null;
      if (!button) return;
      var row = button.closest('.result-row');
      if (!row) return;
      var all = rows.querySelectorAll('.result-row');
      var neighbour = row.nextElementSibling || row.previousElementSibling;
      if (all.length > 1) {
        row.parentNode.removeChild(row);
      } else {
        row.querySelectorAll('input').forEach(function (input) { input.value = ''; });
        neighbour = row;
      }
      var focus = neighbour && neighbour.querySelector('input[name="team_name"]');
      if (focus) focus.focus();
    });
  }

  // Required fields inside a closed <details> cannot be focused: open it first.
  form.addEventListener('invalid', function (event) {
    var folded = event.target.closest ? event.target.closest('details:not([open])') : null;
    if (folded) folded.open = true;
  }, true);

  var buttons = form.querySelectorAll('button[type=submit]');
  form.addEventListener('submit', function (event) {
    if (form.dataset.sent === '1') { event.preventDefault(); return; }
    form.dataset.sent = '1';
    var pressed = event.submitter;
    // Lock after the browser has collected the form data (a disabled button would not be sent).
    setTimeout(function () {
      buttons.forEach(function (button) {
        button.disabled = true;
        button.classList.add('opacity-60', 'cursor-not-allowed');
      });
      if (pressed && pressed.getAttribute('data-busy-label')) {
        pressed.textContent = pressed.getAttribute('data-busy-label');
      }
    }, 0);
  });
  // Back from the next page (bfcache): the form must be usable again.
  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    window.location.reload();
  });
})();
