/* Pocket Alembic: the guided tour on the OWNER's page.
 * Loaded only when the viewer is the owner. One tip per section, in page
 * order. It opens by itself once per Alembic (localStorage key
 * "pa-tour-seen:<id>"), and the "Tour" link opens it again.
 * Esc closes; Left and Right arrows move. The box is a dialog: focus moves
 * to it on open and goes back on close. No library, no inline script. */
(() => {
  const body = document.body;
  const aid = body.getAttribute('data-id') || '';
  const KEY = `pa-tour-seen:${aid}`;
  const opener = document.getElementById('pa-tour-open');

  // [section id, title, tip]. A section that is not on the page is skipped.
  const STEPS = [
    [
      'keys',
      'Save your links',
      'These links are shown once. Copy the owner link now: it is how you get back in.',
    ],
    [
      'sources',
      'Sources and notes',
      'Your links are captured here, raw. Add more links or a note any time: each one feeds the plan.',
    ],
    [
      'interview',
      'Interview',
      'Answer one question at a time: tap an option or write your own. Each answer makes a new plan.',
    ],
    [
      'comments',
      'Comments',
      'Comment on a source or a step. The agent reads it and replies in the thread.',
    ],
    [
      'transmute',
      'The plan',
      'This is the plan so far. It changes after each answer, and it says what changed.',
    ],
    [
      'map',
      'Map',
      'The plan as steps. Tap a step to see its check and its sources, then tick it done.',
    ],
    ['eject', 'Eject', 'Take the plan with you as Markdown or JSON.'],
    [
      'versions',
      'Versions',
      'Every plan version is a checkpoint. Restore rewinds this Alembic, and only this one.',
    ],
    [
      'settings',
      'Owner settings',
      'Make it public or private, lock it, or make a new contributor link to share.',
    ],
  ];

  let steps = [];
  let at = 0;
  let box = null;
  let lit = null;
  let returnTo = null;

  function seen() {
    try {
      return window.localStorage.getItem(KEY) === '1';
    } catch {
      return false;
    }
  }
  function markSeen() {
    try {
      window.localStorage.setItem(KEY, '1');
    } catch {
      /* private mode: the tour may open again next visit */
    }
  }

  function build() {
    const b = document.createElement('div');
    b.className = 'pa-tour';
    b.setAttribute('role', 'dialog');
    b.setAttribute('aria-modal', 'false');
    b.setAttribute('aria-labelledby', 'pa-tour-title');
    b.setAttribute('aria-describedby', 'pa-tour-text');
    b.tabIndex = -1;
    const count = document.createElement('p');
    count.className = 'pa-tour-count';
    count.id = 'pa-tour-count';
    const title = document.createElement('h2');
    title.className = 'pa-tour-title';
    title.id = 'pa-tour-title';
    const text = document.createElement('p');
    text.className = 'pa-tour-text';
    text.id = 'pa-tour-text';
    const row = document.createElement('div');
    row.className = 'pa-tour-row';
    const skip = btn('Skip', 'pa-tour-skip', close);
    const back = btn('Back', 'pa-tour-back', () => go(at - 1));
    const next = btn('Next', 'pa-tour-next pa-primary', () => {
      if (at >= steps.length - 1) close();
      else go(at + 1);
    });
    row.append(skip, back, next);
    b.append(count, title, text, row);
    return b;
  }
  function btn(label, cls, fn) {
    const x = document.createElement('button');
    x.type = 'button';
    x.className = `pa-btn pa-small ${cls}`;
    x.textContent = label;
    x.addEventListener('click', fn);
    return x;
  }

  function unlight() {
    if (lit) lit.classList.remove('pa-tour-hl');
    lit = null;
  }

  function go(i) {
    if (!box || i < 0 || i >= steps.length) return;
    at = i;
    const s = steps[i];
    unlight();
    lit = document.getElementById(s[0]);
    box.querySelector('#pa-tour-count').textContent =
      `Tip ${i + 1} of ${steps.length}`;
    box.querySelector('#pa-tour-title').textContent = s[1];
    box.querySelector('#pa-tour-text').textContent = s[2];
    box.querySelector('.pa-tour-back').disabled = i === 0;
    const next = box.querySelector('.pa-tour-next');
    const last = i === steps.length - 1;
    next.textContent = last ? 'Done' : 'Next';
    box.querySelector('.pa-tour-skip').hidden = last;
    if (lit) {
      lit.classList.add('pa-tour-hl');
      const calm = window.matchMedia?.(
        '(prefers-reduced-motion: reduce)',
      ).matches;
      lit.scrollIntoView({
        block: 'start',
        behavior: calm ? 'auto' : 'smooth',
      });
    }
  }

  function onKey(ev) {
    if (!box) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      return close();
    }
    if (ev.key !== 'ArrowRight' && ev.key !== 'ArrowLeft') return;
    const t = ev.target;
    const typing =
      t &&
      (t.isContentEditable ||
        /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || ''));
    if (typing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    ev.preventDefault();
    if (ev.key === 'ArrowRight') {
      if (at < steps.length - 1) go(at + 1);
    } else go(at - 1);
  }

  function open() {
    if (box) return;
    steps = STEPS.filter((s) => document.getElementById(s[0]));
    if (!steps.length) return;
    returnTo = document.activeElement;
    box = build();
    body.appendChild(box);
    document.addEventListener('keydown', onKey);
    if (opener) opener.setAttribute('aria-expanded', 'true');
    go(0);
    box.focus({ preventScroll: true });
  }

  function close() {
    if (!box) return;
    markSeen();
    unlight();
    document.removeEventListener('keydown', onKey);
    box.remove();
    box = null;
    if (opener) opener.setAttribute('aria-expanded', 'false');
    const back =
      returnTo && returnTo !== body && document.contains(returnTo)
        ? returnTo
        : opener;
    if (back?.focus) back.focus({ preventScroll: true });
  }

  if (opener) {
    opener.hidden = false;
    opener.setAttribute('aria-haspopup', 'dialog');
    opener.setAttribute('aria-expanded', 'false');
    opener.addEventListener('click', open);
  }
  // Open by itself only on the first visit of a new Alembic (its one-time
  // keys are on the page), so the Sprite owner browsing seeds is not
  // interrupted; the Tour link opens it any time.
  if (!seen() && document.getElementById('keys')) {
    // Let the page draw its first render before the tip box arrives.
    window.setTimeout(open, 700);
  }
})();
