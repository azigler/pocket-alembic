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
      f.addEventListener('submit', (ev) => {
        ev.preventDefault();
        var data = new URLSearchParams(new FormData(f));
        var btn = f.querySelector('button');
        if (btn) btn.disabled = true;
        post(f.getAttribute('action'), data)
          .then(() => {
            f.querySelectorAll('textarea, input[type=url]').forEach((i) => {
              i.value = '';
            });
            say('Saved.');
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
    var last = {};
    var data = null;
    var busy = false;
    var again = false;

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

    function render(j) {
      data = j;
      var c;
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
            j.stage === 'locked' ? 'Unlock' : 'Lock the plan';
        }
        if (c === true) flash($('head'));
      }
      if ((c = changed('sources', [j.sources, j.details]))) {
        renderSources(j);
        if (c === true) flash($('sources'));
      }
      if ((c = changed('interview', j.interview))) {
        renderInterview(j);
        if (c === true) flash($('interview'));
      }
      if (
        (c = changed(
          'comments',
          j.sources.map((s) => s.comments),
        ))
      ) {
        renderComments(j);
        if (c === true) flash($('comments'));
      }
      if (
        (c = changed('plan', [
          j.plan.version,
          j.plan.text,
          j.plan.changed_since_prev,
        ]))
      ) {
        renderPlan(j);
        if (c === true) flash($('transmute'));
      }
      if ((c = changed('map', j.plan.graph))) {
        renderMap(j);
        if (c === true) flash($('map'));
      }
      if ((c = changed('versions', j.versions))) {
        renderVersions(j);
        renderEject(j);
        if (c === true) flash($('versions'));
      }
    }

    function renderSources(j) {
      var ol = clear($('pa-sources'));
      if (!j.sources.length) add(ol, el('li', 'pa-empty', 'No sources yet.'));
      j.sources.forEach((s) => {
        var li = el('li', 'pa-source status-' + String(s.status).split(' ')[0]);
        li.setAttribute('data-n', s.n);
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
        add(li, el('b', null, 'Changed'), ' (rev ' + x.rev + '): ');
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
          add(li, 'Why: ', el('span', null, x.why_changed), '. ');
        var u = safeUrl(x.by_source_url);
        if (u) add(li, 'From: ', link(u, u));
        add(ul, li);
      });
      return ul;
    }

    function renderInterview(j) {
      var iv = j.interview;
      var box = clear($('pa-current'));
      var cur = iv.current;
      var answeredN = iv.answered.length;
      add(
        box,
        el(
          'p',
          'pa-progress',
          'Question ' +
            Math.min(answeredN + (cur ? 1 : 0), iv.max) +
            ' of at most ' +
            iv.max,
        ),
      );
      if (cur) {
        var card = el('div', 'pa-question status-' + cur.status);
        if (cur.status === 'reopened')
          add(
            card,
            el(
              'p',
              'pa-reopened',
              'Reopened: something new changed this question.',
            ),
          );
        add(card, el('p', 'pa-q', cur.text));
        var opts = el('div', 'pa-options');
        cur.options.forEach((o) => {
          var b = el(
            'button',
            'pa-option' + (o.letter === cur.pick ? ' pa-pick' : ''),
          );
          add(
            b,
            el('span', 'pa-letter', o.letter),
            ' ',
            el('span', null, o.text),
          );
          if (o.letter === cur.pick)
            add(b, ' ', el('em', 'pa-pick-tag', "agent's pick"));
          if (role === 'owner' && j.stage !== 'locked') {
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
        add(card, el('p', 'pa-why', 'Why the pick: ' + cur.why));
        if (role === 'owner' && j.stage !== 'locked') {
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
              'pa-hint',
              'Only the owner answers. Contributors feed it sources and notes.',
            ),
          );
        }
        add(card, historyList(cur.history));
        add(box, card);
      } else if (iv.done) {
        add(box, el('p', 'pa-ready', 'Plan ready. The interview is complete.'));
      } else {
        add(
          box,
          el(
            'p',
            'pa-thinking',
            'The agent is reading the sources and choosing the next question',
          ),
        );
      }
      var ol = clear($('pa-answered'));
      iv.answered.forEach((q) => {
        var li = el('li', 'pa-answered-q status-' + q.status);
        add(li, el('p', 'pa-q', q.text));
        var a = el('p', 'pa-answer');
        add(
          a,
          el(
            'b',
            null,
            q.answer_letter ? q.answer_letter + ': ' : 'In their words: ',
          ),
          el('span', null, q.answer),
        );
        if (q.answer_letter && q.answer_letter === q.pick)
          add(a, ' ', el('em', 'pa-pick-tag', "(the agent's pick)"));
        add(li, a, historyList(q.history));
        add(ol, li);
      });
    }

    function renderComments(j) {
      var box = clear($('pa-comments'));
      var any = false;
      j.sources.forEach((s) => {
        if (!s.comments || !s.comments.length) return;
        any = true;
        var d = el('div', 'pa-thread');
        add(
          d,
          el('p', 'pa-thread-on', 'On S' + s.n + ': ' + (s.title || s.url)),
        );
        var ul = el('ul');
        s.comments.forEach((c) => {
          var li = el('li');
          add(
            li,
            el('span', 'pa-by', c.by),
            ' ',
            el('span', null, c.text),
            ' ',
            el('small', null, c.at),
          );
          add(ul, li);
        });
        add(d, ul);
        add(box, d);
      });
      if (!any) add(box, el('p', 'pa-empty', 'No comments yet.'));
    }

    function renderPlan(j) {
      var p = j.plan;
      $('pa-plan-meta').textContent =
        p.version >= 0
          ? 'Version v' +
            p.version +
            (j.interview.done ? ' · plan ready' : ' · still distilling')
          : '';
      $('pa-plan').textContent =
        p.text || 'No plan yet. It appears after the sources are captured.';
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

    var planView = null;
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
            j.interview.done
              ? "The plan's map is drawn from its steps."
              : 'The map appears as the plan takes shape.',
          ),
        );
        return;
      }
      if (window.PAPlan && window.PAPlan.mount) {
        if (planView && planView.update) planView.update(g);
        else {
          clear(box);
          planView = window.PAPlan.mount(box, g);
        }
        return;
      }
      clear(box);
      var ol = el('ol', 'pa-plan-nodes');
      g.nodes.forEach((n) => {
        var li = el('li', n.done ? 'done' : '');
        add(li, el('span', 'pa-node-label', n.label));
        if (n.check)
          add(li, ' ', el('small', 'pa-check', 'done when: ' + n.check));
        add(ol, li);
      });
      add(box, ol);
    }

    function renderEject(j) {
      var p = $('pa-eject');
      clear(p);
      if (j.plan.version >= 0)
        add(
          p,
          link(
            '/a/' + aid + '/plan/v' + j.plan.version + '.md',
            'Plan v' + j.plan.version + ' as plain text',
          ),
        );
      else add(p, 'Nothing to eject yet.');
    }

    function renderVersions(j) {
      var ol = clear($('pa-versions'));
      if (!j.versions.length) add(ol, el('li', 'pa-empty', 'No versions yet.'));
      j.versions.forEach((v) => {
        var li = el('li', v.current ? 'pa-version current' : 'pa-version');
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
      var ul = clear($('pa-public'));
      if (!j.nodes.length)
        add(ul, el('li', 'pa-empty', 'No public Alembics yet.'));
      j.nodes.forEach((n) => {
        var li = el('li', 'pa-node');
        li.style.setProperty('--weight', String(1 + n.sources + n.answers));
        add(
          li,
          link('/a/' + n.id, n.title),
          ' ',
          el('span', 'pa-id', n.id),
          ' ',
          el('small', null, n.sources + ' sources, ' + n.answers + ' answers'),
        );
        add(ul, li);
      });
      if (!first) flash($('public'));
    }
    wireForms(refresh);
    refresh();
    live('/events', refresh);
  }

  if (page === 'alembic') alembicPage();
  else if (page === 'index') indexPage();
  else wireForms(() => {});
})();
