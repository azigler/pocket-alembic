/* Pocket Alembic: the "Surprise me" button on the Start form.
 * Fetches /static/examples.json (a plain list: label, goal, links) and fills
 * the idea and links boxes with one example. Each press shows the next one
 * from a shuffled deck, so nothing repeats until all have been seen.
 * The visitor still presses Start. No inline script, no library. */
(() => {
  var btn = document.getElementById('pa-random');
  var form = document.querySelector('form.pa-start');
  if (!btn || !form) return;
  var idea = form.querySelector('textarea[name=idea]');
  var links = form.querySelector('textarea[name=links]');
  var note = document.getElementById('pa-random-note');
  var deck = [];
  var all = null;
  var last = -1;

  function shuffle(n) {
    const a = Array.from({ length: n }, (_, i) => i);
    for (let j = n - 1; j > 0; j--) {
      const k = Math.floor(Math.random() * (j + 1));
      [a[j], a[k]] = [a[k], a[j]];
    }
    // never show the same one twice in a row across a reshuffle
    if (a.length > 1 && a[a.length - 1] === last) a.unshift(a.pop());
    return a;
  }

  function fill(ex) {
    idea.value = ex.goal;
    links.value = ex.links.join('\n');
    if (note)
      note.textContent =
        'Example: ' +
        (ex.label || 'an idea') +
        '. Press Start, or Surprise me again.';
  }

  function pick() {
    if (!deck.length) deck = shuffle(all.length);
    last = deck.pop();
    fill(all[last]);
  }

  function load() {
    if (all) return Promise.resolve();
    return fetch('/static/examples.json', { cache: 'no-cache' })
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then((j) => {
        all = (Array.isArray(j) ? j : []).filter(
          (x) => x && typeof x.goal === 'string' && Array.isArray(x.links),
        );
        if (!all.length) throw new Error('no examples');
      });
  }

  btn.addEventListener('click', () => {
    load()
      .then(pick)
      .catch(() => {
        if (note)
          note.textContent = 'Could not load the examples. Type your own idea.';
      });
  });
  btn.hidden = false;
})();
