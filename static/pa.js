/* Pocket Alembic: the live page. Vanilla JS, no build step, no CDN.
 *
 * Renders from /a/<id>.json (one Alembic) or /index.json (the index) and
 * re-renders a section only when its data changed. Updates arrive over
 * Server-Sent Events; if EventSource fails, it polls every 5 s. User and
 * model text is only ever set with textContent, never innerHTML.
 *
 * Studio's kit hooks: window.PAGraph.mount(el, {nodes, links}) on the
 * index and window.PAPlan.mount(el, {nodes, edges}) on the map, when the
 * kit is loaded. Without them, plain lists.
 */
(() => {
  var body = document.body;
  var page = body.getAttribute('data-page');

  // ---- tiny DOM helpers (text only) ----
  // An answer that repeats its own letter ("A. Six drinks") shows once: "A: Six drinks".
  function stripLetter(text, letter) {
    text = text == null ? '' : String(text);
    if (!letter) return text;
    var re = new RegExp('^\\s*' + String(letter).replace(/[^A-Za-z0-9]/g, '') + '\\s*[.):]\\s+');
    return text.replace(re, '');
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function add(parent) {
    for (var i = 1; i < arguments.length; i++) {
      var c = arguments[i];
      if (c === null || c === undefined || c === false) continue;
      parent.appendChild(
        typeof c === 'string' ? document.createTextNode(c) : c,
      );
    }
    return parent;
  }
  function clear(n) {
    while (n && n.firstChild) n.removeChild(n.firstChild);
    return n;
  }
  function link(href, text, cls) {
    var a = el('a', cls, text);
    a.setAttribute('href', href);
    if (/^https?:/.test(href))
      a.setAttribute('rel', 'noopener noreferrer nofollow');
    return a;
  }
  function $(id) {
    return document.getElementById(id);
  }
  function flash(n) {
    if (!n) return;
    n.classList.remove('pa-fresh');
    void n.offsetWidth;
    n.classList.add('pa-fresh');
  }
  function safeUrl(u) {
    return /^https?:\/\//i.test(u || '') ? u : null;
  }

  function post(url, data) {
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        'X-PA-Fetch': '1',
      },
      body: new URLSearchParams(data).toString(),
    }).then((r) => {
      if (!r.ok)
        return r.text().then((t) => {
          throw new Error(t || 'HTTP ' + r.status);
        });
      return r;
    });
  }

  function say(msg, bad) {
    var box = $('pa-toast');
    if (!box) {
      box = el('div', 'pa-toast');
      box.id = 'pa-toast';
      box.setAttribute('role', 'status');
      body.appendChild(box);
    }
    box.textContent = msg;
    box.className = 'pa-toast show' + (bad ? ' bad' : '');
    clearTimeout(say.t);
    say.t = setTimeout(() => {
      box.className = 'pa-toast';
    }, 3500);
  }

  // ---- the live channel: SSE, with a poll fallback ----
  function live(streamUrl, refresh) {
    var es = null;
    var pollTimer = null;
    var dot = $('pa-live');
    function setDot(state) {
      if (dot) dot.className = 'pa-live ' + state;
    }
    function startPoll() {
      if (pollTimer) return;
      setDot('polling');
      pollTimer = setInterval(refresh, 5000);
    }
    function stopPoll() {
      if (pollTimer) clearInterval(pollTimer);
      pollTimer = null;
    }
    function open() {
      if (!window.EventSource) return startPoll();
      try {
        es = new EventSource(streamUrl);
      } catch (e) {
        return startPoll();
      }
      es.addEventListener('open', () => {
        stopPoll();
        setDot('on');
      });
      es.addEventListener('update', (ev) => {
        var data = {};
        try {
          data = JSON.parse(ev.data);
        } catch (e) {}
        refresh(data);
      });
      es.addEventListener('error', () => {
        // EventSource retries by itself; poll meanwhile.
        setDot('off');
        startPoll();
      });
    }
    function close() {
      if (es) es.close();
      es = null;
      stopPoll();
    }
    // A hidden tab holds no stream, so an idle Sprite can pause.
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        close();
        setDot('off');
      } else {
        refresh();
        open();
      }
    });
    open();
  }

  // Forms marked pa-live-form post with fetch and stay on the page.
  function wireForms(after) {
    var forms = document.querySelectorAll('form.pa-live-form');
    Array.prototype.forEach.call(forms, (f) => {
      var byIn = f.querySelector('input[name=by]');
      if (byIn && !byIn.value) byIn.value = localStorage.getItem('pa-name') || '';
      f.addEventListener('submit', (ev) => {
        ev.preventDefault();
        if (byIn && byIn.value.trim()) localStorage.setItem('pa-name', byIn.value.trim());
        var data = new URLSearchParams(new FormData(f));
        var btn = f.querySelector('button');
        if (btn) btn.disabled = true;
        post(f.getAttribute('action'), data)
          .then(() => {
            f.querySelectorAll('textarea, input[type=url]').forEach((i) => {
              i.value = '';
            });
            say(f.getAttribute('data-done') || 'Saved.');
            after();
          })
          .catch((e) => {
            say(e.message, true);
          })
          .then(() => {
            if (btn) btn.disabled = false;
          });
      });
    });
    document.querySelectorAll('form.pa-confirm').forEach((f) => {
      f.addEventListener('submit', (ev) => {
        if (!window.confirm(f.getAttribute('data-confirm') || 'Sure?'))
          ev.preventDefault();
      });
    });
  }

  // =================== one Alembic ===================
  function alembicPage() {
    var aid = body.getAttribute('data-id');
    var role = body.getAttribute('data-role');
    var canAdd = role === 'owner' || role === 'contributor';
    var last = {};
    var data = null;
    var busy = false;
    var again = false;
    var selected = null; // the map node the panel shows
    var drafts = {}; // comment drafts survive a live re-render

    function changed(key, value) {
      var s = JSON.stringify(value);
      if (last[key] === s) return false;
      var first = !(key in last);
      last[key] = s;
      return first ? 'first' : true;
    }

    function refresh() {
      if (busy) {
        again = true;
        return;
      }
      busy = true;
      fetch('/a/' + aid + '.json', {
        credentials: 'same-origin',
        cache: 'no-store',
      })
        .then((r) => {
          if (r.status === 404) {
            say('This Alembic is no longer visible to you.', true);
            throw new Error('gone');
          }
          return r.json();
        })
        .then(render)
        .catch(() => {})
        .then(() => {
          busy = false;
          if (again) {
            again = false;
            refresh();
          }
        });
    }

    function locked() {
      return data && data.stage === 'locked';
    }

    function render(j) {
      data = j;
      var c;
      // The retry button shows only while a step is stuck, and names it.
      var rf = $('pa-retry');
      if (rf) {
        rf.hidden = !j.stuck;
        var rs = $('pa-retry-step');
        if (rs) rs.textContent = j.stuck || '';
      }
      if ((c = changed('head', [j.title, j.visibility, j.stage]))) {
        $('pa-title').textContent = j.title;
        var vis = $('pa-vis');
        vis.textContent = j.visibility;
        vis.className = 'pa-badge vis-' + j.visibility;
        var st = $('pa-stage');
        st.textContent = j.stage;
        st.className = 'pa-badge stage-' + j.stage;
        body.setAttribute('data-stage', j.stage);
        var vb = $('pa-vis-next');
        if (vb) {
          vb.value = j.visibility === 'public' ? 'private' : 'public';
          $('pa-vis-btn').textContent =
            j.visibility === 'public' ? 'Make it private' : 'Make it public';
        }
        var lb = $('pa-lock-next');
        if (lb) {
          lb.value = j.stage === 'locked' ? '0' : '1';
          $('pa-lock-btn').textContent =
            j.stage === 'locked' ? 'Unlock' : 'Lock the plan (final)';
        }
        if (c === true) flash($('head'));
      }
      if (j.notifications && (c = changed('bell', j.notifications))) {
        renderBell(j);
        if (c === true) flash($('bell'));
      }
      if ((c = changed('sources', [j.sources, j.details, j.stage]))) {
        renderSources(j);
        if (c === true) flash($('sources'));
      }
      if ((c = changed('interview', [j.interview, j.stage, j.paused]))) {
        renderInterview(j);
        if (c === true) flash($('interview'));
      }
      if ((c = changed('changes', j.changes))) {
        renderChanges(j);
        if (c === true) flash($('changes'));
      }
      if ((c = changed('comments', [j.comments, j.stage]))) {
        renderComments(j);
        if (c === true) flash($('comments'));
      }
      if (
        (c = changed('plan', [
          j.plan.version,
          j.plan.text,
          j.plan.changed_since_prev,
          j.loop,
          j.stage,
          j.paused,
        ]))
      ) {
        renderPlan(j);
        if (c === true) flash($('transmute'));
      }
      if ((c = changed('map', [j.plan.graph, j.plan.traverse, j.plan.node_comments, j.stage]))) {
        renderMap(j);
        renderNode(j);
        if (c === true) flash($('map'));
      }
      if ((c = changed('versions', [j.versions, j.plan.eject]))) {
        renderVersions(j);
        renderEject(j);
        if (c === true) flash($('versions'));
      }
    }

    // ---- notifications (owner only) ----
    function renderBell(j) {
      var n = j.notifications;
      $('pa-bell-count').textContent = String(n.unread);
      $('bell').classList.toggle('has-new', n.unread > 0);
      $('pa-bell-summary').textContent = n.unread ? n.summary : 'Nothing new.';
      var ul = clear($('pa-bell-list'));
      n.items.forEach((x) => {
        var li = el('li', 'pa-bell-item kind-' + x.kind + (x.read ? '' : ' unread'));
        add(li, el('small', 'pa-at', x.at), ' ', el('span', null, x.text));
        add(ul, li);
      });
      var btn = $('pa-bell-read');
      if (btn) btn.disabled = !n.unread;
    }

    // ---- comments: one thread per target, with a form ----
    function thread(list, on, label) {
      var box = el('div', 'pa-thread');
      box.setAttribute('data-on', on);
      var ul = el('ul', 'pa-comments');
      (list || []).forEach((c) => {
        var li = el('li', 'pa-comment' + (c.agent ? ' pa-agent' : ''));
        li.id = 'pa-' + c.id;
        add(
          li,
          el('b', 'pa-comment-by', c.by),
          c.reply_to ? el('small', 'pa-reply-to', ' replying') : null,
          ' ',
          el('span', 'pa-comment-text', c.text),
          ' ',
          el('small', 'pa-comment-at', c.at),
        );
        add(ul, li);
      });
      if (list && list.length) add(box, ul);
      if (canAdd && !locked()) {
        var f = el('form', 'pa-form pa-comment-form');
        var ta = el('input');
        ta.name = 'text';
        ta.maxLength = 1000;
        ta.required = true;
        ta.placeholder = 'Comment on ' + label;
        ta.value = drafts[on] || '';
        ta.addEventListener('input', () => {
          drafts[on] = ta.value;
        });
        ta.className = 'pa-comment-text-input';
        ta.setAttribute('aria-label', 'Comment on ' + label);
        var by = el('input', 'pa-comment-name');
        by.name = 'by';
        by.maxLength = 40;
        by.placeholder = 'optional';
        by.autocomplete = 'nickname';
        by.value = localStorage.getItem('pa-name') || '';
        var who = el('label', 'pa-comment-as', 'Comment as ');
        add(who, by, el('small', 'pa-comment-as-hint', ' (remembered in this browser)'));
        var b = el('button', 'pa-btn pa-small', 'Comment');
        add(f, who, el('span', 'pa-comment-row'));
        add(f.lastChild, ta, ' ', b);
        f.addEventListener('submit', (ev) => {
          ev.preventDefault();
          if (!ta.value.trim()) return;
          b.disabled = true;
          if (by.value) localStorage.setItem('pa-name', by.value);
          post('/a/' + aid + '/comment', { on: on, text: ta.value, by: by.value })
            .then(() => {
              ta.value = '';
              delete drafts[on];
              say('Comment posted. The Alembic is reading it.');
              refresh();
            })
            .catch((e) => say(e.message, true))
            .then(() => {
              b.disabled = false;
            });
        });
        add(box, f);
      }
      return box;
    }

    var WORKING = {
      capture: 'Working: capturing the sources',
      plan: 'Working: writing the next plan version',
      checkpoint: 'Working: saving a version',
      ask: 'Working: choosing the next question',
      reread: 'Working: re-reading its questions',
    };
    function workingCue(step) {
      var p = el('p', 'pa-thinking pa-working');
      p.setAttribute('role', 'status');
      add(
        p,
        el('span', 'pa-spinner'),
        ' ',
        (WORKING[step] || 'Working') +
          '. This can take a minute when it is busy; the page updates by itself',
      );
      return p;
    }

    function renderSources(j) {
      var ol = clear($('pa-sources'));
      if (!j.sources.length) add(ol, el('li', 'pa-empty', 'No sources yet.'));
      j.sources.forEach((s) => {
        var li = el('li', 'pa-source status-' + String(s.status).split(' ')[0]);
        li.setAttribute('data-n', s.n);
        li.id = 'pa-src-' + s.n;
        add(li, el('span', 'pa-sn', 'S' + s.n));
        var u = safeUrl(s.url);
        add(
          li,
          u
            ? link(u, s.title || s.url, 'pa-src-title')
            : el('span', 'pa-src-title', s.url),
        );
        var meta = el('small', 'pa-src-meta');
        var bits = [];
        if (s.status === 'pending') bits.push('capturing...');
        else bits.push('status ' + s.status);
        if (s.bytes) bits.push(s.bytes + ' bytes raw');
        if (s.fetched_at) bits.push(s.fetched_at);
        if (s.by && s.by !== 'owner') bits.push('added by ' + s.by);
        meta.textContent = ' ' + bits.join(' · ') + ' ';
        add(li, meta);
        if (s.raw && s.raw.html)
          add(
            li,
            link(s.raw.html, 'raw html', 'pa-raw'),
            ' ',
            link(s.raw.md, 'md', 'pa-raw'),
          );
        if (s.note) add(li, el('p', 'pa-src-note', s.note));
        add(li, thread(s.comments, 'source:' + s.n, 'S' + s.n));
        add(ol, li);
      });
      var ul = clear($('pa-details'));
      if (!j.details.length) add(ul, el('li', 'pa-empty', 'No notes yet.'));
      j.details.forEach((d) => {
        var li = el('li', 'pa-detail');
        add(
          li,
          el('span', 'pa-by', d.by),
          ' ',
          el('span', 'pa-text', d.text),
          ' ',
          el('small', 'pa-at', d.at),
        );
        add(ul, li);
      });
    }

    function historyList(h) {
      if (!h || !h.length) return null;
      var ul = el('ul', 'pa-history');
      h.forEach((x) => {
        var li = el('li', 'pa-change');
        var what =
          x.op === 'add' ? 'Added' : x.op === 'change' ? 'Changed' : 'Reopened';
        add(li, el('b', null, what), ' (rev ' + x.rev + '): ');
        if (x.text_before)
          add(li, 'was “', el('span', 'pa-was', x.text_before), '”. ');
        if (x.answer_before)
          add(
            li,
            'Earlier answer: “',
            el('span', 'pa-was', x.answer_before),
            '”. ',
          );
        if (x.why_changed)
          add(li, 'Why: ', el('span', 'pa-why-changed', x.why_changed), ' ');
        var u = safeUrl(x.by_source_url);
        if (x.by) add(li, el('small', 'pa-by', '(' + x.by + ') '));
        if (u) add(li, 'From: ', link(u, u));
        add(ul, li);
      });
      return ul;
    }

    function questionComments(j, q) {
      return thread(q.comments, 'question:' + q.qid, q.qid);
    }

    function renderInterview(j) {
      var iv = j.interview;
      var box = clear($('pa-current'));
      var cur = iv.current;
      var answeredN = iv.answered.length;
      var working = (j.loop && j.loop.working) || '';
      if (working && !cur && !iv.done) {
        add(box, workingCue(working));
      } else if (j.stage === 'sources' && !cur && !iv.answered.length) {
        add(
          box,
          el(
            'p',
            'pa-thinking',
            'Sources first. The interview starts when the owner is ready.',
          ),
        );
      }
      if (!(j.stage === 'sources' && !cur && !iv.answered.length)) {
        add(
          box,
          el(
            'p',
            'pa-progress',
            'Question ' +
              Math.min(answeredN + (cur ? 1 : 0), iv.max) +
              ' of ' +
              iv.max,
          ),
        );
      }
      if (cur) {
        var card = el('div', 'pa-question status-' + cur.status);
        if (cur.status === 'reopened')
          add(
            card,
            el(
              'p',
              'pa-reopened',
              'Reopened: something new changed this question. See why below.',
            ),
          );
        add(card, el('p', 'pa-q', cur.text));
        var opts = el('div', 'pa-options');
        var canAnswer = role === 'owner' && j.stage !== 'locked';
        cur.options.forEach((o) => {
          var b = el(
            'button',
            'pa-option' + (o.letter === cur.pick ? ' pa-pick is-pick' : ''),
          );
          add(
            b,
            el('span', 'pa-letter', o.letter),
            ' ',
            el('span', null, o.text),
          );
          if (o.letter === cur.pick)
            add(b, ' ', el('em', 'pa-pick-tag', "agent's pick"));
          if (canAnswer) {
            b.addEventListener('click', () => {
              opts.querySelectorAll('button').forEach((x) => {
                x.disabled = true;
              });
              post('/a/' + aid + '/answer', { qid: cur.qid, letter: o.letter })
                .then(() => {
                  say('Answered. The agent is rewriting the plan.');
                  refresh();
                })
                .catch((e) => {
                  say(e.message, true);
                  opts.querySelectorAll('button').forEach((x) => {
                    x.disabled = false;
                  });
                });
            });
          } else {
            b.disabled = true;
          }
          add(opts, b);
        });
        add(card, opts);
        if (cur.why) add(card, el('p', 'pa-why', 'Why the pick: ' + cur.why));
        if (canAnswer) {
          var f = el('form', 'pa-form pa-free');
          var ta = el('textarea');
          ta.name = 'text';
          ta.rows = 2;
          ta.maxLength = 2000;
          ta.placeholder = 'Or answer in your own words';
          var keep = sessionStorage.getItem('pa-draft-' + aid + '-' + cur.qid);
          if (keep) ta.value = keep;
          ta.addEventListener('input', () => {
            sessionStorage.setItem('pa-draft-' + aid + '-' + cur.qid, ta.value);
          });
          var sb = el('button', 'pa-btn', 'Answer');
          add(f, ta, sb);
          f.addEventListener('submit', (ev) => {
            ev.preventDefault();
            if (!ta.value.trim()) return;
            sb.disabled = true;
            post('/a/' + aid + '/answer', { qid: cur.qid, text: ta.value })
              .then(() => {
                sessionStorage.removeItem('pa-draft-' + aid + '-' + cur.qid);
                say('Answered.');
                refresh();
              })
              .catch((e) => {
                say(e.message, true);
                sb.disabled = false;
              });
          });
          add(card, f);
        } else if (role !== 'owner') {
          add(
            card,
            el(
              'p',
              'pa-hint pa-viewer-note',
              'Only the owner answers. Contributors add sources, notes and comments.',
            ),
          );
        }
        add(card, historyList(cur.history));
        add(card, questionComments(j, cur));
        add(box, card);
      } else if (iv.done) {
        add(box, el('p', 'pa-ready', 'Plan ready. The interview is complete.'));
      } else if (j.paused) {
        add(box, el('p', 'pa-paused', 'paused: ' + j.paused));
      } else if (
        !working &&
        (j.stage !== 'sources' || (j.loop && j.loop.pending.length))
      ) {
        add(
          box,
          el(
            'p',
            'pa-thinking',
            'The agent is reading the sources and choosing the next question',
          ),
        );
      }
      var qul = clear($('pa-queued'));
      (iv.queued || []).forEach((q) => {
        add(qul, el('li', 'pa-queued-q', 'Next: ' + q.text));
      });
      var ol = clear($('pa-answered'));
      iv.answered.forEach((q) => {
        var li = el('li', 'pa-answered-q status-' + q.status);
        li.id = 'pa-q-' + q.qid;
        add(li, el('p', 'pa-q', q.qid + ': ' + q.text));
        var a = el('p', 'pa-answer');
        add(
          a,
          el(
            'b',
            null,
            q.answer_letter ? q.answer_letter + ': ' : 'In their words: ',
          ),
          el('span', null, stripLetter(q.answer, q.answer_letter)),
        );
        if (q.answer_letter && q.answer_letter === q.pick)
          add(a, ' ', el('em', 'pa-pick-tag', "(the agent's pick)"));
        add(li, a, historyList(q.history));
        // Comments sit open under their question, with no drawer; a block
        // shows only when it has comments or the visitor can add one.
        var qt = questionComments(j, q);
        if (qt && qt.childNodes.length) {
          qt.classList.add('pa-q-thread');
          add(li, qt);
        }
        add(ol, li);
      });
    }

    // ---- the change feed: what changed, why, from where ----
    function renderChanges(j) {
      var ol = clear($('pa-changes'));
      if (!j.changes.length) {
        add(
          ol,
          el(
            'li',
            'pa-empty',
            'Nothing has changed a question yet. A new source or comment can.',
          ),
        );
        return;
      }
      j.changes.forEach((h) => {
        var li = el('li', 'pa-change-item op-' + (h.op || 'reopen'));
        var what =
          h.op === 'add' ? 'added' : h.op === 'change' ? 'changed' : 'reopened';
        add(li, el('b', null, h.qid + ' ' + what), ' ');
        if (h.at) add(li, el('small', 'pa-at', h.at), ' ');
        add(li, el('p', 'pa-why-changed', 'Why: ' + (h.why_changed || '')));
        if (h.text_before)
          add(li, el('p', 'pa-was', 'Before: ' + h.text_before + (h.answer_before ? ' Answer: ' + h.answer_before : '')));
        add(li, el('p', 'pa-now', 'Now: ' + h.text_now));
        var src = el('p', 'pa-from');
        if (h.by) add(src, 'From ' + h.by + '. ');
        var u = safeUrl(h.by_source_url);
        if (u) add(src, 'Source: ', link(u, u));
        add(li, src);
        add(ol, li);
      });
    }

    function targetLabel(j, on) {
      if (on.kind === 'source') {
        var s = j.sources.find((x) => String(x.n) === on.ref);
        return 'S' + on.ref + (s ? ': ' + (s.title || s.url) : '');
      }
      if (on.kind === 'question') return 'Question ' + on.ref;
      var nd = (j.plan.graph.nodes || []).find((x) => x.id === on.ref);
      return 'Step: ' + (nd ? nd.label : on.ref);
    }

    function renderComments(j) {
      var box = clear($('pa-comments'));
      if (!j.comments.length) {
        add(box, el('p', 'pa-empty', 'No comments yet.'));
        return;
      }
      var groups = [];
      var seen = {};
      j.comments.forEach((c) => {
        var k = c.on.kind + ':' + c.on.ref;
        if (!seen[k]) {
          seen[k] = { on: c.on, list: [] };
          groups.push(seen[k]);
        }
        seen[k].list.push(c);
      });
      groups.forEach((g) => {
        var d = el('div', 'pa-thread-group');
        add(d, el('p', 'pa-thread-on', 'On ' + targetLabel(j, g.on)));
        add(d, thread(g.list, g.on.kind + ':' + g.on.ref, targetLabel(j, g.on)));
        add(box, d);
      });
    }

    function renderPlan(j) {
      var p = j.plan;
      $('pa-plan-meta').textContent =
        p.text
          ? 'Version v' +
            p.version +
            (j.stage === 'locked'
              ? ' · locked: the plan is final'
              : j.interview.done
                ? ' · plan ready'
                : ' · still distilling')
          : '';
      $('pa-plan').textContent =
        p.text ||
        (j.stage === 'sources' || j.stage === 'interview' || j.stage === 'flux'
          ? 'No plan yet. This Alembic is still gathering: sources, answers, changes.'
          : 'No plan yet. It appears after the sources are captured.');
      var loop = clear($('pa-loop'));
      var l = j.loop || { unfolded: 0, pending: [] };
      if (j.paused && l.pending.length)
        add(loop, el('span', 'pa-paused', 'paused: ' + j.paused + '. '));
      else if (l.pending.indexOf('reread') >= 0)
        add(loop, el('span', 'pa-thinking', 'The agent is re-reading its questions. '));
      else if (l.pending.indexOf('plan') >= 0)
        add(loop, el('span', 'pa-thinking', 'The agent is writing the next plan version. '));
      if (l.unfolded) {
        add(
          loop,
          el(
            'span',
            'pa-unfolded',
            l.unfolded +
              ' new contribution' +
              (l.unfolded === 1 ? '' : 's') +
              ' not in the plan yet. ',
          ),
        );
        if (role === 'owner' && j.stage !== 'locked') {
          var b = el('button', 'pa-btn pa-small pa-primary', 'Fold them in');
          b.addEventListener('click', () => {
            b.disabled = true;
            post('/a/' + aid + '/fold', {})
              .then(() => {
                say('Folding: the agent writes the next plan version.');
                refresh();
              })
              .catch((e) => {
                say(e.message, true);
                b.disabled = false;
              });
          });
          add(loop, b);
        }
      }
      var diff = clear($('pa-diff'));
      var lines = (p.changed_since_prev || '').split('\n');
      if (!p.changed_since_prev)
        add(diff, el('span', 'ctx', 'Nothing to compare yet.'));
      lines.forEach((line) => {
        if (!p.changed_since_prev) return;
        var cls =
          line.indexOf('+') === 0 && line.indexOf('+++') !== 0
            ? 'add'
            : line.indexOf('-') === 0 && line.indexOf('---') !== 0
              ? 'del'
              : 'ctx';
        add(diff, el('span', cls, line), '\n');
      });
    }

    // ---- the map: PAPlan when the kit is there, else a list ----
    var planView = null;
    function select(id) {
      selected = id;
      if (data) renderNode(data);
      var panel = $('pa-node');
      if (panel && panel.scrollIntoView)
        panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      var box = $('pa-map');
      box.querySelectorAll('[data-id]').forEach((n) => {
        n.classList.toggle('is-selected', n.getAttribute('data-id') === id);
      });
    }
    function toggleDone(id) {
      if (role !== 'owner' || locked()) return;
      var nd = data.plan.graph.nodes.find((x) => x.id === id);
      if (!nd) return;
      post('/a/' + aid + '/node', { node: id, done: nd.done ? '0' : '1' })
        .then(refresh)
        .catch((e) => say(e.message, true));
    }
    function renderMap(j) {
      var box = $('pa-map');
      var g = j.plan.graph || { nodes: [], edges: [] };
      if (!g.nodes.length) {
        planView = null;
        clear(box);
        add(
          box,
          el(
            'p',
            'pa-empty',
            j.stage === 'map' || j.stage === 'locked'
              ? 'This plan came without a map.'
              : 'The map appears when the plan takes shape.',
          ),
        );
        return;
      }
      if (selected && !g.nodes.some((n) => n.id === selected)) selected = null;
      if (window.PAPlan && window.PAPlan.mount) {
        if (planView && planView.update) planView.update(g);
        else {
          clear(box);
          planView = window.PAPlan.mount(box, g, {
            interactive: role === 'owner' && j.stage !== 'locked',
          });
          if (planView && planView.on) planView.on('toggle', toggleDone);
          box.addEventListener('click', (ev) => {
            var t = ev.target;
            if (t.closest && t.closest('.pa-tick')) return;
            var card = t.closest ? t.closest('[data-id]') : null;
            if (card) select(card.getAttribute('data-id'));
          });
        }
        return;
      }
      clear(box);
      var byId = {};
      g.nodes.forEach((n) => {
        byId[n.id] = n;
      });
      var ol = el('ol', 'pa-plan-nodes');
      var group = null;
      (j.plan.order || g.nodes.map((n) => n.id)).forEach((id) => {
        var n = byId[id];
        if (!n) return;
        if (n.group && n.group !== group) {
          group = n.group;
          add(ol, el('li', 'pa-group', group));
        }
        var li = el('li', 'pa-plan-node' + (n.done ? ' done is-done' : '') + (id === selected ? ' is-selected' : ''));
        li.setAttribute('data-id', id);
        var btn = el('button', 'pa-node-btn');
        add(btn, el('span', 'pa-tick', n.done ? '✓' : '○'), ' ', el('span', 'pa-node-label', n.label));
        btn.addEventListener('click', () => select(id));
        add(li, btn, ' ', el('small', 'pa-check', 'done when: ' + n.check));
        add(ol, li);
      });
      add(box, ol);
    }

    function renderNode(j) {
      var panel = $('pa-node');
      if (!panel) return;
      clear(panel);
      var g = j.plan.graph || { nodes: [] };
      var n = selected && g.nodes.find((x) => x.id === selected);
      if (!n) {
        if (g.nodes.length)
          add(panel, el('p', 'pa-hint', 'Click a step on the map to walk the plan.'));
        return;
      }
      var t = (j.plan.traverse || {})[n.id] || {};
      var byId = {};
      g.nodes.forEach((x) => {
        byId[x.id] = x;
      });
      add(panel, el('h3', 'pa-node-title', n.label));
      add(
        panel,
        el(
          'p',
          'pa-node-meta',
          (n.group ? n.group + ' · ' : '') + (n.done ? 'done' : 'not done yet'),
        ),
      );
      add(panel, el('p', 'pa-node-check' + (n.check_missing ? ' pa-failing' : ''), 'How we know it is done: ' + n.check));
      if (role === 'owner' && !locked()) {
        var b = el('button', 'pa-btn pa-small', n.done ? 'Mark not done' : 'Mark done');
        if (n.check_missing && !n.done) b.disabled = true;
        b.addEventListener('click', () => toggleDone(n.id));
        add(panel, b);
      }
      function walk(title, ids) {
        var p = el('p', 'pa-walk');
        add(p, el('b', null, title + ': '));
        if (!ids || !ids.length) add(p, el('span', 'pa-muted', 'none'));
        (ids || []).forEach((id) => {
          var s = el('button', 'pa-btn pa-small pa-step-btn', byId[id] ? byId[id].label : id);
          s.addEventListener('click', () => select(id));
          add(p, s, ' ');
        });
        return p;
      }
      add(panel, walk('Comes after', t.parents), walk('Leads to', t.children));
      var sp = el('div', 'pa-node-sources');
      add(sp, el('b', null, 'Sources: '));
      if (!(t.sources || []).length) add(sp, el('span', 'pa-muted', 'none linked'));
      (t.sources || []).forEach((s) => {
        var u = safeUrl(s.url);
        var row = el('p', 'pa-node-src');
        add(row, el('span', 'pa-sn', s.n ? 'S' + s.n : 'S?'), ' ', u ? link(u, s.title || u) : s.url);
        if (s.raw && s.raw.html) add(row, ' ', link(s.raw.html, 'raw', 'pa-raw'));
        add(sp, row);
      });
      add(panel, sp);
      var ap = el('div', 'pa-node-answers');
      add(ap, el('b', null, 'Answers that shaped it: '));
      if (!(t.answers || []).length) add(ap, el('span', 'pa-muted', 'none named'));
      (t.answers || []).forEach((a) => {
        add(ap, el('p', 'pa-node-answer', a.qid + ': ' + a.text + ' → ' + (a.answer || '(open: ' + a.status + ')')));
      });
      add(panel, ap);
      add(panel, thread((j.plan.node_comments || {})[n.id], 'node:' + n.id, 'this step'));
    }

    function renderEject(j) {
      var p = clear($('pa-eject'));
      var e = j.plan.eject;
      if (!e) {
        add(p, 'Nothing to eject yet: no plan.');
        return;
      }
      var md = link(e.md, 'Download plan.md', 'pa-btn pa-primary');
      md.setAttribute('download', aid + '-plan.md');
      var js = link(e.json, 'Download plan.json (the graph)', 'pa-btn');
      js.setAttribute('download', aid + '-plan.json');
      add(p, md, ' ', js);
      if (j.plan.version >= 0 && j.plan.text)
        add(
          p,
          ' ',
          link(
            '/a/' + aid + '/plan/v' + j.plan.version + '.md',
            'v' + j.plan.version + ' as plain text',
          ),
        );
    }

    function renderVersions(j) {
      var ol = clear($('pa-versions'));
      if (!j.versions.length) add(ol, el('li', 'pa-empty', 'No versions yet.'));
      j.versions.forEach((v) => {
        var li = el('li', v.current ? 'pa-version current is-current' : 'pa-version');
        add(
          li,
          el('code', null, v.name),
          ' ',
          el('small', null, 'checkpoint ' + v.checkpoint + ' · ' + v.at),
        );
        if (v.current) add(li, ' ', el('span', 'pa-badge', 'current'));
        if (role === 'owner' && !v.current) {
          var b = el('button', 'pa-btn pa-small', 'Restore');
          b.addEventListener('click', () => {
            if (
              !window.confirm(
                'Rewind this Alembic to v' +
                  v.n +
                  '? Other Alembics are not touched.',
              )
            )
              return;
            post('/a/' + aid + '/restore', { n: v.n })
              .then(() => {
                say('Restored to v' + v.n + '.');
                refresh();
              })
              .catch((e) => {
                say(e.message, true);
              });
          });
          add(li, ' ', b);
        }
        add(ol, li);
      });
    }

    wireForms(refresh);
    refresh();
    live('/a/' + aid + '/events', refresh);
  }

  // =================== the index ===================
  function indexPage() {
    var graph = null;
    var lastS = '';
    function refresh() {
      fetch('/index.json', { cache: 'no-store' })
        .then((r) => r.json())
        .then(render)
        .catch(() => {});
    }
    function render(j) {
      var s = JSON.stringify([j.nodes, j.links]);
      if (s === lastS) return;
      var first = lastS === '';
      lastS = s;
      var box = $('pa-graph');
      if (window.PAGraph && window.PAGraph.mount && j.nodes.length) {
        box.removeAttribute('aria-hidden');
        box.classList.add('on');
        if (graph && graph.update)
          graph.update({ nodes: j.nodes, links: j.links });
        else {
          graph = window.PAGraph.mount(box, { nodes: j.nodes, links: j.links });
          if (graph && graph.on)
            graph.on('open', (id) => {
              if (/^[a-z]+-[a-z]+-\d+$/.test(id))
                window.location.href = '/a/' + id;
            });
        }
      }
      var titles = {};
      j.nodes.forEach((n) => {
        titles[n.id] = n.title;
      });
      var ul = clear($('pa-public'));
      if (!j.nodes.length)
        add(ul, el('li', 'pa-empty', 'No public Alembics yet.'));
      j.nodes.forEach((n) => {
        var li = el('li', 'pa-node stage-' + (n.stage || ''));
        li.style.setProperty('--weight', String(1 + n.sources + n.answers));
        add(
          li,
          link('/a/' + n.id, n.title),
          ' ',
          el('span', 'pa-id', n.id),
          ' ',
          n.stage ? el('span', 'pa-stage', n.stage) : null,
          ' ',
          el(
            'small',
            null,
            n.sources +
              ' sources, ' +
              n.answers +
              ' answers' +
              (n.steps ? ', ' + n.steps + ' steps' : ''),
          ),
        );
        var mine = j.links.filter((l) => l.source === n.id || l.target === n.id);
        if (mine.length) {
          var sub = el('ul', 'pa-links');
          mine.forEach((l) => {
            var other = l.source === n.id ? l.target : l.source;
            var why =
              l.kind === 'source'
                ? 'shares a source: ' + l.shared.join(', ')
                : 'same site: ' + l.shared.join(', ');
            var row = el('li', 'pa-link kind-' + l.kind);
            add(row, '↔ ', link('/a/' + other, titles[other] || other), ' ', el('small', null, why));
            add(sub, row);
          });
          add(li, sub);
        }
        add(ul, li);
      });
      if (!first) flash($('public'));
    }
    wireForms(refresh);
    refresh();
    live('/events', refresh);
  }

  // Copy buttons beside shown key links.
  Array.prototype.forEach.call(document.querySelectorAll('.pa-copy-key'), (b) => {
    b.addEventListener('click', () => {
      var text = b.getAttribute('data-copy') || '';
      var done = () => {
        b.textContent = 'Copied';
        setTimeout(() => {
          b.textContent = 'Copy';
        }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, () => say('Copy failed: select the link and copy it.', true));
      } else {
        var r = document.createRange();
        var code = b.previousElementSibling;
        if (code) {
          r.selectNodeContents(code);
          var s = window.getSelection();
          s.removeAllRanges();
          s.addRange(r);
        }
        say('Selected: press Ctrl+C or Cmd+C to copy.');
      }
    });
  });

  if (page === 'alembic') alembicPage();
  else if (page === 'index') indexPage();
  else wireForms(() => {});
})();
