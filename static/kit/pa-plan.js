/* Pocket Alembic kit: pa-plan.js — the plan graph for one Alembic.
   const p = PAPlan.mount(el, {nodes:[{id,label,done,check}], edges:[{source,target}]}, opts?)
   p.update(data)   moves cards to their new place, pops in new nodes, draws the tick on newly done nodes
   p.on('toggle', id => ...)  (only when opts.interactive is true: a click on a node's tick)
   p.on('open', id => ...)    (only when opts.selectable is true: a click, Enter or Space on a card)
   p.select(id, {scroll})     marks one card .is-selected (the map's current step)
   p.destroy()
   Layout: top-down layers (longest path from the roots), parents' order steers each layer,
   a layer wider than the box wraps into rows. Cards are HTML (readable, wrap text);
   edges are rough.js lines in one SVG under them.  opts: { emptyTitle, emptyText, interactive, selectable } */
(() => {
  const here = document.currentScript?.src || '';
  if (!window.PAKit) {
    window.PAKit = {
      base: here.replace(/[^/]*$/, ''),
      loads: {},
      load(file) {
        if (!this.loads[file]) {
          this.loads[file] = new Promise((resolve, reject) => {
            const s = document.createElement('script');
            s.src = this.base + file;
            s.onload = () => resolve();
            s.onerror = () =>
              reject(new Error(`pa-kit: could not load ${file}`));
            document.head.appendChild(s);
          });
        }
        return this.loads[file];
      },
      rough() {
        return window.rough
          ? Promise.resolve(window.rough)
          : this.load('vendor/rough.js').then(() => window.rough);
      },
      reducedMotion() {
        return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      },
      color(name, fallback) {
        const v = getComputedStyle(document.documentElement)
          .getPropertyValue(`--pa-${name}`)
          .trim();
        return v || fallback || '#1f2540';
      },
      hash(str) {
        let h = 2166136261;
        for (let i = 0; i < str.length; i++) {
          h ^= str.charCodeAt(i);
          h = Math.imul(h, 16777619);
        }
        return (h >>> 0) % 2147483647 || 7;
      },
    };
  }
  const PAKit = window.PAKit;
  const NS = 'http://www.w3.org/2000/svg';
  const TICK =
    '<svg class="pa-tick" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path d="M3.6 4.3 C9 3.7 15 3.9 20.4 3.5 C20.9 9 20.5 15 20.8 20.4 C15 20.9 9 20.6 3.2 20.8 C3.5 15 3.2 9 3.6 4.3Z" fill="var(--pa-card)" stroke="var(--pa-ink)" stroke-width="1.8" stroke-linejoin="round"/>' +
    '<path class="pa-tick-mark" d="M6.2 12.6 L10.4 17 L19.8 5.2" fill="none" stroke="var(--pa-mint-deep)" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>' +
    '</svg>';

  function layers(nodes, edges) {
    const ids = new Set(nodes.map((n) => n.id));
    const es = edges.filter(
      (e) => ids.has(e.source) && ids.has(e.target) && e.source !== e.target,
    );
    const indeg = new Map(nodes.map((n) => [n.id, 0]));
    const out = new Map(nodes.map((n) => [n.id, []]));
    const parents = new Map(nodes.map((n) => [n.id, []]));
    for (const e of es) {
      indeg.set(e.target, indeg.get(e.target) + 1);
      out.get(e.source).push(e.target);
      parents.get(e.target).push(e.source);
    }
    const level = new Map();
    const q = nodes.filter((n) => indeg.get(n.id) === 0).map((n) => n.id);
    for (const id of q) level.set(id, 0);
    const deg = new Map(indeg);
    while (q.length) {
      const id = q.shift();
      for (const t of out.get(id)) {
        level.set(t, Math.max(level.get(t) ?? 0, level.get(id) + 1));
        deg.set(t, deg.get(t) - 1);
        if (deg.get(t) === 0) q.push(t);
      }
    }
    // nodes left in a cycle go one layer below everything else
    let max = 0;
    for (const v of level.values()) max = Math.max(max, v);
    for (const n of nodes) if (!level.has(n.id)) level.set(n.id, max + 1);
    const byLayer = [];
    for (const n of nodes) {
      const l = level.get(n.id);
      if (!byLayer[l]) byLayer[l] = [];
      byLayer[l].push(n.id);
    }
    const rows = byLayer.filter(Boolean);
    // barycentre pass: order each layer by its parents' places
    const pos = new Map();
    rows.forEach((row, li) => {
      if (li > 0) {
        const bc = (id) => {
          const ps = parents.get(id).filter((p) => pos.has(p));
          return ps.length
            ? ps.reduce((s, p) => s + pos.get(p), 0) / ps.length
            : 1e6;
        };
        row.sort((a, b) => bc(a) - bc(b));
      }
      row.forEach((id, i) => {
        pos.set(id, i);
      });
    });
    return { rows, edges: es };
  }

  function mount(el, data = {}, opts = {}) {
    if (!el) throw new Error('PAPlan.mount: no element');
    el.classList.add('pa-plan');
    el.replaceChildren();
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('class', 'pa-plan-edges');
    svg.setAttribute('aria-hidden', 'true');
    const list = document.createElement('ol');
    list.className = 'pa-plan-cards';
    list.style.cssText = 'list-style:none;margin:0;padding:0';
    list.setAttribute('aria-label', 'Plan steps');
    const empty = document.createElement('div');
    empty.className = 'pa-empty';
    empty.hidden = true;
    empty.innerHTML = `<img src="${PAKit.base}art/seed.svg" alt="" width="88" height="88"><div class="pa-empty-title"></div><p></p>`;
    empty.querySelector('.pa-empty-title').textContent =
      opts.emptyTitle || 'No plan yet';
    empty.querySelector('p').textContent =
      opts.emptyText ||
      'Answer a question or add a source, and the plan sprouts here.';
    el.append(svg, list, empty);

    const listeners = { toggle: [], open: [] };
    let selected = null;
    const cards = new Map();
    let rough = null;
    let state = { nodes: [], edges: [] };
    let laid = null;
    let lastW = 0;
    let moveTimer = 0;
    let destroyed = false;

    function card(n) {
      let c = cards.get(n.id);
      if (!c) {
        c = document.createElement('li');
        c.className = 'pa-plan-node';
        c.dataset.id = n.id;
        c.dataset.sketch = 'box';
        c.innerHTML = `<div class="pa-plan-label"></div>${TICK}<div class="pa-plan-check"></div>`;
        if (opts.selectable) {
          c.tabIndex = 0;
          c.setAttribute('role', 'button');
          c.addEventListener('click', (e) => {
            if (e.target.closest('.pa-tick') && opts.interactive) return;
            for (const fn of listeners.open) fn(n.id);
          });
          c.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            e.preventDefault();
            for (const fn of listeners.open) fn(n.id);
          });
        }
        if (opts.interactive) {
          const t = c.querySelector('.pa-tick');
          t.style.cursor = 'pointer';
          t.addEventListener('click', () => {
            for (const fn of listeners.toggle) fn(n.id);
          });
        }
        cards.set(n.id, c);
        list.append(c);
      }
      c.querySelector('.pa-plan-label').textContent = n.label ?? n.id;
      const chk = c.querySelector('.pa-plan-check');
      chk.textContent = n.check || '';
      chk.hidden = !n.check;
      const wasDone = c.classList.contains('is-done');
      c.classList.toggle('is-done', !!n.done);
      c.setAttribute(
        'aria-label',
        `${n.label ?? n.id}${n.done ? ', done' : ''}`,
      );
      c.dataset.sketchColor =
        n.id === selected ? 'copper' : n.done ? 'mint' : 'ink';
      return { c, justDone: !wasDone && !!n.done };
    }

    function layout(animate) {
      const W = el.clientWidth;
      lastW = W;
      const { rows, edges } = layers(state.nodes, state.edges);
      const gap = 14;
      const vgap = 46;
      const maxLayer = Math.max(1, ...rows.map((r) => r.length));
      const minCard = W < 520 ? 140 : 180;
      const cols = Math.max(
        1,
        Math.min(maxLayer, Math.floor((W + gap) / (minCard + gap))),
      );
      const cw = Math.floor(Math.min(250, (W - gap * (cols - 1)) / cols));
      for (const c of cards.values()) c.style.width = `${cw}px`;
      const place = new Map();
      let y = 0;
      rows.forEach((layer, li) => {
        for (let i = 0; i < layer.length; i += cols) {
          const row = layer.slice(i, i + cols);
          const rw = row.length * cw + (row.length - 1) * gap;
          let x = Math.round((W - rw) / 2);
          let h = 0;
          for (const id of row) {
            const c = cards.get(id);
            const ch = c.offsetHeight;
            place.set(id, { x, y, w: cw, h: ch });
            h = Math.max(h, ch);
            x += cw + gap;
          }
          y +=
            h +
            (i + cols < layer.length ? gap : li < rows.length - 1 ? vgap : 0);
        }
      });
      el.style.height = state.nodes.length ? `${Math.ceil(y + 6)}px` : '';
      for (const [id, p] of place) {
        const c = cards.get(id);
        if (!animate) c.style.transition = 'none';
        c.style.transform = `translate(${p.x}px, ${p.y}px)`;
        if (!animate) {
          c.offsetHeight;
          c.style.transition = '';
        }
      }
      laid = { place, edges, W, H: y };
      if (animate && !PAKit.reducedMotion()) {
        el.classList.add('is-moving');
        clearTimeout(moveTimer);
        moveTimer = setTimeout(() => {
          drawEdges();
          el.classList.remove('is-moving');
        }, 620);
      } else drawEdges();
    }

    function drawEdges() {
      if (!rough || !laid || destroyed) return;
      const { place, edges, W, H } = laid;
      svg.setAttribute('width', W);
      svg.setAttribute('height', Math.max(1, H));
      svg.setAttribute('viewBox', `0 0 ${W} ${Math.max(1, H)}`);
      svg.replaceChildren();
      const rc = rough.svg(svg);
      const done = new Set(state.nodes.filter((n) => n.done).map((n) => n.id));
      for (const e of edges) {
        const a = place.get(e.source);
        const b = place.get(e.target);
        if (!a || !b) continue;
        const x1 = a.x + a.w / 2;
        const y1 = a.y + a.h;
        const x2 = b.x + b.w / 2;
        const y2 = b.y - 3;
        const dy = Math.max(28, (y2 - y1) * 0.55);
        const seed = PAKit.hash(`${e.source}>${e.target}`);
        const o = {
          seed,
          stroke: PAKit.color(done.has(e.source) ? 'mint-deep' : 'ink-soft'),
          strokeWidth: 1.7,
          roughness: 0.9,
          bowing: 1.4,
        };
        svg.appendChild(
          rc.path(
            `M${x1} ${y1 + 2} C${x1} ${y1 + dy} ${x2} ${y2 - dy} ${x2} ${y2}`,
            o,
          ),
        );
        svg.appendChild(
          rc.path(
            `M${x2 - 5.5} ${y2 - 8} L${x2} ${y2} L${x2 + 5.5} ${y2 - 8.5}`,
            { ...o, roughness: 0.5 },
          ),
        );
      }
    }

    function update(next) {
      const calm = PAKit.reducedMotion();
      const nodes = (next?.nodes || []).filter((n) => n && n.id != null);
      const edges = (next?.edges || []).map((e) => ({
        source: typeof e.source === 'object' ? e.source.id : e.source,
        target: typeof e.target === 'object' ? e.target.id : e.target,
      }));
      const first = state.nodes.length === 0;
      const keep = new Set(nodes.map((n) => n.id));
      for (const [id, c] of cards) {
        if (!keep.has(id)) {
          cards.delete(id);
          c.remove();
        }
      }
      const fresh = [];
      const flips = [];
      for (const n of nodes) {
        const isNew = !cards.has(n.id);
        const { c, justDone } = card(n);
        if (isNew && !first) fresh.push(c);
        if (justDone && !isNew) flips.push(c);
      }
      // keep DOM order = data order so reading order follows the plan
      for (const n of nodes) list.append(cards.get(n.id));
      state = { nodes, edges };
      empty.hidden = nodes.length > 0;
      layout(!first);
      if (!calm) {
        for (const c of fresh) {
          c.classList.remove('is-new');
          c.offsetWidth;
          c.classList.add('is-new');
        }
        for (const c of flips) {
          c.classList.remove('pa-flash');
          c.offsetWidth;
          c.classList.add('pa-flash');
        }
      }
      return api;
    }

    const ro =
      'ResizeObserver' in window
        ? new ResizeObserver(() => {
            if (Math.abs(el.clientWidth - lastW) > 1) layout(false);
          })
        : null;
    ro?.observe(el);

    const api = {
      update,
      on(type, fn) {
        if (!listeners[type]) listeners[type] = [];
        listeners[type].push(fn);
        return api;
      },
      relayout: () => layout(false),
      select(id, o = {}) {
        selected = id ?? null;
        for (const [cid, c] of cards) {
          const on = cid === selected;
          c.classList.toggle('is-selected', on);
          if (opts.selectable) c.setAttribute('aria-pressed', String(on));
          const want = on
            ? 'copper'
            : c.classList.contains('is-done')
              ? 'mint'
              : 'ink';
          if (c.dataset.sketchColor !== want) c.dataset.sketchColor = want;
          if (on && o.scroll)
            c.scrollIntoView({
              block: 'nearest',
              behavior: PAKit.reducedMotion() ? 'auto' : 'smooth',
            });
        }
        return api;
      },
      destroy() {
        destroyed = true;
        ro?.disconnect();
        el.replaceChildren();
      },
      ready: null,
    };
    api.ready = PAKit.rough()
      .then((r) => {
        rough = r;
        drawEdges();
        document.fonts?.ready.then(() => layout(false));
        return api;
      })
      .catch((e) => {
        console.warn(e.message);
        return api;
      });
    update(data);
    return api;
  }

  window.PAPlan = { mount };
})();
