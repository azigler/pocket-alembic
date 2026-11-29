/* Pocket Alembic kit: pa-graph.js — the index graph of public Alembics.
   const g = PAGraph.mount(el, {nodes:[{id,title,sources,answers,public}], links:[{source,target}]}, opts?)
   g.update(data)      animates new nodes and size changes, keeps positions (no full redraw)
   g.on('open', id => ...)   tap or click on a node, or Enter on its hidden list button
   g.fit()  g.zoom(f)  g.stats()  g.destroy()
   opts: { emptyTitle, emptyText, labelMax, onOpen }
   Labels: only the biggest nodes (labelMax, default by canvas area: 5 on a phone, ~25 on a desktop)
   plus the hovered or tapped one. Each label tries below, above, right, left of its node and is
   dropped if it would touch another label or another node. On touch, the first tap picks a node
   (label + tip), a second tap opens it; a mouse click opens at once.
   Canvas 2D, one requestAnimationFrame loop that sleeps when the layout is at rest.
   Vendor files (d3-force + deps, rough.js) load on demand from the kit's vendor/ folder. */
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

  function loadDeps() {
    const d3 =
      window.d3?.forceSimulation && window.d3.forceLink
        ? Promise.resolve()
        : Promise.all(
            ['dispatch', 'quadtree', 'timer'].map((m) =>
              PAKit.load(`vendor/d3-${m}-min.js`),
            ),
          ).then(() => PAKit.load('vendor/d3-force-min.js'));
    return Promise.all([d3, PAKit.rough()]).then(([, rough]) => ({
      d3: window.d3,
      rough,
    }));
  }

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const easeOut = (t) => 1 - (1 - t) ** 3;
  const weight = (d) => (Number(d.sources) || 0) + (Number(d.answers) || 0);
  const radiusOf = (d) => clamp(8 + 5.2 * Math.sqrt(weight(d)), 9, 46);
  const BORN_MS = 700;
  const PULSE_MS = 1300;

  function mount(el, data = {}, opts = {}) {
    if (!el) throw new Error('PAGraph.mount: no element');
    el.classList.add('pa-graph');
    // keep a hand-drawn border that pa-sketch may already have drawn
    el.replaceChildren(
      ...[...el.children].filter((c) => c.classList.contains('pa-sketch-svg')),
    );
    const canvas = document.createElement('canvas');
    canvas.tabIndex = 0;
    canvas.setAttribute('role', 'img');
    canvas.setAttribute(
      'aria-label',
      'Graph of public Alembics. Use the list below it to open one.',
    );
    const tip = document.createElement('div');
    tip.className = 'pa-graph-tip';
    tip.setAttribute('aria-hidden', 'true');
    const tools = document.createElement('div');
    tools.className = 'pa-graph-tools';
    tools.innerHTML =
      '<button type="button" class="pa-btn pa-btn--small" data-pa-zoom="in" aria-label="Zoom in">+</button>' +
      '<button type="button" class="pa-btn pa-btn--small" data-pa-zoom="out" aria-label="Zoom out">&minus;</button>' +
      '<button type="button" class="pa-btn pa-btn--small" data-pa-zoom="fit">fit</button>';
    const empty = document.createElement('div');
    empty.className = 'pa-empty';
    empty.hidden = true;
    empty.innerHTML = `<img src="${PAKit.base}art/seed.svg" alt="" width="88" height="88"><div class="pa-empty-title"></div><p></p>`;
    empty.querySelector('.pa-empty-title').textContent =
      opts.emptyTitle || 'No public Alembics yet';
    empty.querySelector('p').textContent =
      opts.emptyText || 'Send an idea and the first one sprouts here.';
    const list = document.createElement('ul');
    list.className = 'pa-sr';
    list.setAttribute('aria-label', 'Public Alembics');
    el.append(canvas, tip, tools, empty, list);
    const ctx = canvas.getContext('2d');

    const listeners = { open: [] };
    if (opts.onOpen) listeners.open.push(opts.onOpen);
    const C = {
      ink: PAKit.color('ink'),
      inkSoft: PAKit.color('ink-soft'),
      paper: PAKit.color('card'),
      butter: PAKit.color('butter'),
      berry: PAKit.color('berry'),
      fills: [
        'copper-tint',
        'mint-tint',
        'sky-tint',
        'butter-tint',
        'berry-tint',
      ].map((c) => PAKit.color(c)),
    };
    const labelMaxOpt = opts.labelMax;
    let d3 = null;
    let rough = null;
    let gen = null;
    let sim = null;
    let nodes = [];
    let links = [];
    let W = 0;
    let H = 0;
    let dpr = 1;
    const view = { k: 1, x: 0, y: 0 };
    let userMoved = false;
    let raf = 0;
    let hover = null;
    let picked = null;
    let destroyed = false;
    let queued = data;
    const pathCache = new Map();
    const widthCache = new Map();
    const perf = { draws: [], frames: [], last: 0 };

    // ---------- helpers ----------
    function emit(type, id) {
      for (const fn of listeners[type] || []) fn(id);
      el.dispatchEvent(
        new CustomEvent(`pa:${type}`, { detail: { id }, bubbles: true }),
      );
    }
    function sketchPath(seed) {
      let p = pathCache.get(seed);
      if (!p) {
        p = new Path2D();
        const d = gen.circle(0, 0, 100, { seed, roughness: 1.4, bowing: 1.2 });
        for (const sp of gen.toPaths(d)) p.addPath(new Path2D(sp.d));
        pathCache.set(seed, p);
      }
      return p;
    }
    function label(n) {
      const t = String(n.title || n.id);
      return t.length > 26 ? `${t.slice(0, 25).trimEnd()}…` : t;
    }
    function textWidth(s) {
      let w = widthCache.get(s);
      if (w === undefined) {
        w = ctx.measureText(s).width;
        widthCache.set(s, w);
      }
      return w;
    }
    function toWorld(sx, sy) {
      return [(sx - view.x) / view.k, (sy - view.y) / view.k];
    }
    function hit(sx, sy) {
      const [wx, wy] = toWorld(sx, sy);
      let best = null;
      let bd = Infinity;
      for (const n of nodes) {
        const dx = n.x - wx;
        const dy = n.y - wy;
        const d = Math.sqrt(dx * dx + dy * dy);
        if (d < n.rd + 6 / view.k && d < bd) {
          best = n;
          bd = d;
        }
      }
      return best;
    }
    function makeNode(d) {
      const seed = PAKit.hash(String(d.id));
      return {
        ...d,
        seed,
        fill: C.fills[seed % C.fills.length],
        r: radiusOf(d),
        rd: 0,
        born: 0,
        pulse: 0,
      };
    }
    function linkData(raw, ids) {
      return (raw || [])
        .map((l) => ({
          source: typeof l.source === 'object' ? l.source.id : l.source,
          target: typeof l.target === 'object' ? l.target.id : l.target,
        }))
        .filter(
          (l) =>
            ids.has(l.source) && ids.has(l.target) && l.source !== l.target,
        )
        .map((l) => ({
          ...l,
          bow: (PAKit.hash(`${l.source}>${l.target}`) % 2 ? 1 : -1) * 0.09,
        }));
    }
    function renderList() {
      list.replaceChildren(
        ...nodes.map((n) => {
          const li = document.createElement('li');
          const b = document.createElement('button');
          b.type = 'button';
          b.textContent = `${n.title || n.id} (${n.sources || 0} sources, ${n.answers || 0} answers)`;
          b.addEventListener('click', () => emit('open', n.id));
          li.append(b);
          return li;
        }),
      );
      // the empty state shows only once the graph is ready: before that the
      // data may still be queued, and an early "No public Alembics" is false
      empty.hidden = !sim || nodes.length > 0;
      canvas.style.visibility = nodes.length ? 'visible' : 'hidden';
      tools.hidden = nodes.length === 0;
      // a host page hides its plain fallback list while this is set
      el.classList.toggle('is-drawn', !!sim && nodes.length > 0);
    }

    // ---------- size + view ----------
    function resize() {
      W = Math.max(1, el.clientWidth);
      H = Math.max(1, el.clientHeight);
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
      if (!userMoved) fit(false);
      wake();
    }
    function fit(animate = true) {
      if (!nodes.length) {
        view.k = 1;
        view.x = W / 2;
        view.y = H / 2;
        return;
      }
      let x0 = Infinity;
      let y0 = Infinity;
      let x1 = -Infinity;
      let y1 = -Infinity;
      for (const n of nodes) {
        x0 = Math.min(x0, n.x - n.r);
        y0 = Math.min(y0, n.y - n.r);
        x1 = Math.max(x1, n.x + n.r);
        y1 = Math.max(y1, n.y + n.r + 18);
      }
      const pad = 28;
      const k = clamp(
        Math.min(
          (W - pad * 2) / (x1 - x0 || 1),
          (H - pad * 2 - 40) / (y1 - y0 || 1),
        ),
        0.25,
        1.8,
      );
      const target = {
        k,
        x: W / 2 - ((x0 + x1) / 2) * k,
        y: (H - 40) / 2 - ((y0 + y1) / 2) * k,
      };
      if (!animate || PAKit.reducedMotion()) Object.assign(view, target);
      else tweenView(target);
      if (animate) userMoved = false;
      wake();
    }
    let viewTween = null;
    function tweenView(target) {
      viewTween = {
        from: { ...view },
        to: target,
        t0: performance.now(),
        dur: 450,
      };
      wake();
    }
    function zoomAt(f, sx = W / 2, sy = H / 2) {
      const k = clamp(view.k * f, 0.2, 4);
      const [wx, wy] = toWorld(sx, sy);
      view.k = k;
      view.x = sx - wx * k;
      view.y = sy - wy * k;
      userMoved = true;
      wake();
    }

    // ---------- loop ----------
    function wake() {
      if (!raf && !destroyed) raf = requestAnimationFrame(frame);
    }
    function frame(now) {
      raf = 0;
      if (perf.last) perf.frames.push(now - perf.last);
      perf.last = now;
      if (perf.frames.length > 400) perf.frames.shift();
      let active = false;
      if (sim && sim.alpha() > sim.alphaMin()) {
        sim.tick();
        active = true;
      }
      if (viewTween) {
        const t = clamp((now - viewTween.t0) / viewTween.dur, 0, 1);
        const e = easeOut(t);
        for (const k of ['k', 'x', 'y'])
          view[k] =
            viewTween.from[k] + (viewTween.to[k] - viewTween.from[k]) * e;
        if (t >= 1) viewTween = null;
        active = true;
      }
      for (const n of nodes) {
        if (Math.abs(n.r - n.rd) > 0.05) {
          n.rd += (n.r - n.rd) * 0.14;
          active = true;
        } else n.rd = n.r;
        if (now - n.born < BORN_MS || now - n.pulse < PULSE_MS) active = true;
      }
      const t0 = performance.now();
      draw(now);
      perf.draws.push(performance.now() - t0);
      if (perf.draws.length > 400) perf.draws.shift();
      if (active || drag) wake();
      else perf.last = 0;
    }

    function draw(now) {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (!nodes.length) return;
      const k = view.k;
      ctx.setTransform(dpr * k, 0, 0, dpr * k, dpr * view.x, dpr * view.y);
      // links: a soft pencil line plus a fainter second pass
      ctx.lineCap = 'round';
      for (const pass of [0, 1]) {
        ctx.beginPath();
        for (const l of links) {
          const s = l.source;
          const t = l.target;
          if (!s.rd || !t.rd) continue;
          const mx = (s.x + t.x) / 2;
          const my = (s.y + t.y) / 2;
          const b = l.bow * (pass ? 1.5 : 1);
          ctx.moveTo(s.x, s.y);
          ctx.quadraticCurveTo(
            mx - (t.y - s.y) * b,
            my + (t.x - s.x) * b,
            t.x,
            t.y,
          );
        }
        ctx.strokeStyle = C.ink;
        ctx.globalAlpha = pass ? 0.12 : 0.32;
        ctx.lineWidth = (pass ? 1 : 1.5) / k;
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      // nodes
      const lw = clamp(1.9 * k, 1.1, 2.6);
      for (const n of nodes) {
        let s = 1;
        let rot = 0;
        const age = now - n.born;
        if (age < 0) continue;
        if (age < BORN_MS) {
          const t = age / BORN_MS;
          s =
            t < 0.55
              ? easeOut(t / 0.55) * 1.14
              : 1.14 - 0.14 * easeOut((t - 0.55) / 0.45);
          rot = Math.sin(t * 14) * 0.35 * (1 - t);
        }
        const r = Math.max(0.01, n.rd * s);
        // pulse ring (new or grown)
        const pa = now - n.pulse;
        if (pa < PULSE_MS) {
          const t = pa / PULSE_MS;
          ctx.beginPath();
          ctx.arc(n.x, n.y, r + 4 + easeOut(t) * 22, 0, Math.PI * 2);
          ctx.strokeStyle = C.butter;
          ctx.globalAlpha = 1 - t;
          ctx.lineWidth = 4 / k;
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        // flat colour, a little off the line like a misregistered print
        ctx.beginPath();
        ctx.arc(n.x + 1.6 / k, n.y + 1.6 / k, r * 0.97, 0, Math.PI * 2);
        ctx.fillStyle = n.fill;
        ctx.fill();
        ctx.save();
        ctx.translate(n.x, n.y);
        ctx.rotate(rot);
        const sc = r / 50;
        ctx.scale(sc, sc);
        ctx.lineWidth = lw / (k * sc);
        ctx.strokeStyle = n.public === false ? C.berry : C.ink;
        ctx.stroke(sketchPath(n.seed));
        ctx.restore();
        if (n === hover) {
          ctx.beginPath();
          ctx.arc(n.x, n.y, r + 5 / k, 0, Math.PI * 2);
          ctx.strokeStyle = C.ink;
          ctx.setLineDash([4 / k, 4 / k]);
          ctx.lineWidth = 1.5 / k;
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }
      // screen-space text: counts in big nodes, then labels for the biggest nodes plus the
      // hovered/picked one. A label never touches another label or another node's circle.
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      const vis = [];
      for (const n of nodes) {
        if (now - n.born < 0) continue;
        const sx = n.x * k + view.x;
        const sy = n.y * k + view.y;
        const sr = n.rd * k;
        if (sx < -60 || sx > W + 60 || sy < -40 || sy > H + 40) continue;
        vis.push({ n, sx, sy, sr });
        if (sr >= 15 && now - n.born >= BORN_MS * 0.6) {
          ctx.font = `700 ${Math.round(clamp(sr * 0.62, 11, 22))}px "PA Hand", system-ui, sans-serif`;
          ctx.fillStyle = C.ink;
          ctx.fillText(String(weight(n)), sx, sy + 1);
        }
      }
      const labelMax = labelMaxOpt ?? clamp(Math.round((W * H) / 42000), 5, 30);
      const focus = (n) => n === hover || n === picked;
      const order = vis
        .filter((v) => now - v.n.born >= BORN_MS * 0.6 || focus(v.n))
        .sort((a, b) => focus(b.n) - focus(a.n) || b.n.r - a.n.r);
      const placed = [];
      const hitsCircle = (bx, v0) => {
        for (const v of vis) {
          if (v === v0) continue;
          const cx = clamp(v.sx, bx[0], bx[0] + bx[2]);
          const cy = clamp(v.sy, bx[1], bx[1] + bx[3]);
          const dx = v.sx - cx;
          const dy = v.sy - cy;
          if (dx * dx + dy * dy < (v.sr + 2) * (v.sr + 2)) return true;
        }
        return false;
      };
      const hitsLabel = (bx) =>
        placed.some(
          (p) =>
            bx[0] < p[0] + p[2] &&
            bx[0] + bx[2] > p[0] &&
            bx[1] < p[1] + p[3] &&
            bx[1] + bx[3] > p[1],
        );
      ctx.font = '700 12.5px "PA Body", system-ui, sans-serif';
      let count = 0;
      for (const v of order) {
        const f = focus(v.n);
        if (!f && count >= labelMax) break;
        const text = f ? String(v.n.title || v.n.id) : label(v.n);
        const w = textWidth(text) + 10;
        const h = 18;
        const g = 3;
        const tries = [
          [v.sx - w / 2, v.sy + v.sr + g],
          [v.sx - w / 2, v.sy - v.sr - g - h],
          [v.sx + v.sr + g, v.sy - h / 2],
          [v.sx - v.sr - g - w, v.sy - h / 2],
        ];
        let box = null;
        for (const [x, y] of tries) {
          const bx = [clamp(x, 2, W - w - 2), clamp(y, 2, H - h - 2), w, h];
          if (!hitsLabel(bx) && !hitsCircle(bx, v)) {
            box = bx;
            break;
          }
        }
        if (!box) continue;
        placed.push(box);
        if (!f) count++;
        const cx = box[0] + w / 2;
        const cy = box[1] + h / 2 + 0.5;
        if (f) {
          ctx.fillStyle = C.paper;
          ctx.strokeStyle = C.ink;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(box[0], box[1], w, h, 7);
          else ctx.rect(box[0], box[1], w, h);
          ctx.fill();
          ctx.stroke();
        } else {
          ctx.lineJoin = 'round';
          ctx.lineWidth = 4;
          ctx.strokeStyle = C.paper;
          ctx.strokeText(text, cx, cy);
        }
        ctx.fillStyle = f ? C.ink : C.inkSoft;
        ctx.fillText(text, cx, cy);
      }
      perf.labels = placed;
    }

    // ---------- input: pan, pinch, wheel, tap ----------
    const pts = new Map();
    let drag = null;
    let engaged = false;
    function local(e) {
      const r = canvas.getBoundingClientRect();
      return [e.clientX - r.left, e.clientY - r.top];
    }
    function startGesture() {
      const p = [...pts.values()];
      if (p.length === 1) {
        drag = {
          mode: 'pan',
          p0: p[0],
          v0: { ...view },
          moved: drag?.moved || false,
        };
      } else if (p.length >= 2) {
        const [a, b] = p;
        const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
        drag = {
          mode: 'pinch',
          d0: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1,
          mid0: mid,
          v0: { ...view },
          moved: true,
        };
      }
    }
    canvas.addEventListener('pointerdown', (e) => {
      canvas.setPointerCapture(e.pointerId);
      pts.set(e.pointerId, local(e));
      engaged = true;
      viewTween = null;
      if (pts.size === 1) drag = null;
      startGesture();
    });
    canvas.addEventListener('pointermove', (e) => {
      const p = local(e);
      if (!pts.has(e.pointerId)) {
        if (e.pointerType === 'mouse') {
          const n = hit(p[0], p[1]);
          if (n !== hover) {
            hover = n;
            canvas.classList.toggle('is-hover', !!n);
            showTip(n);
            wake();
          }
        }
        return;
      }
      pts.set(e.pointerId, p);
      if (!drag) return;
      if (drag.mode === 'pan') {
        const dx = p[0] - drag.p0[0];
        const dy = p[1] - drag.p0[1];
        if (!drag.moved && Math.hypot(dx, dy) > 5) {
          drag.moved = true;
          canvas.classList.add('is-dragging');
          showTip(null);
        }
        if (drag.moved) {
          view.x = drag.v0.x + dx;
          view.y = drag.v0.y + dy;
          userMoved = true;
          wake();
        }
      } else {
        const [a, b] = [...pts.values()];
        const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
        const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
        const k = clamp((drag.v0.k * d) / drag.d0, 0.2, 4);
        const wx = (drag.mid0[0] - drag.v0.x) / drag.v0.k;
        const wy = (drag.mid0[1] - drag.v0.y) / drag.v0.k;
        view.k = k;
        view.x = mid[0] - wx * k;
        view.y = mid[1] - wy * k;
        userMoved = true;
        wake();
      }
    });
    function endPointer(e) {
      if (!pts.has(e.pointerId)) return;
      const p = local(e);
      const wasTap =
        drag && drag.mode === 'pan' && !drag.moved && pts.size === 1;
      pts.delete(e.pointerId);
      if (wasTap) {
        const n = hit(p[0], p[1]);
        if (e.pointerType === 'mouse' || (n && n === picked)) {
          if (n) emit('open', n.id);
        } else {
          picked = n;
          showTip(n, true);
          wake();
        }
      }
      if (pts.size) startGesture();
      else {
        drag = null;
        canvas.classList.remove('is-dragging');
      }
    }
    canvas.addEventListener('pointerup', endPointer);
    canvas.addEventListener('pointercancel', endPointer);
    canvas.addEventListener('pointerleave', (e) => {
      if (e.pointerType === 'mouse' && hover) {
        hover = null;
        showTip(null);
        wake();
      }
    });
    canvas.addEventListener(
      'wheel',
      (e) => {
        if (!(e.ctrlKey || e.metaKey || engaged)) return;
        e.preventDefault();
        const [sx, sy] = local(e);
        zoomAt(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), sx, sy);
      },
      { passive: false },
    );
    canvas.addEventListener('keydown', (e) => {
      const step = 40;
      const keys = {
        ArrowLeft: () => (view.x += step),
        ArrowRight: () => (view.x -= step),
        ArrowUp: () => (view.y += step),
        ArrowDown: () => (view.y -= step),
        '+': () => zoomAt(1.25),
        '=': () => zoomAt(1.25),
        '-': () => zoomAt(0.8),
        0: () => fit(),
      };
      if (keys[e.key]) {
        e.preventDefault();
        keys[e.key]();
        userMoved = true;
        wake();
      }
    });
    tools.addEventListener('click', (e) => {
      const z = e.target.closest('[data-pa-zoom]')?.dataset.paZoom;
      if (z === 'in') zoomAt(1.3);
      else if (z === 'out') zoomAt(1 / 1.3);
      else if (z === 'fit') fit();
    });
    function showTip(n, tapped) {
      if (!n) {
        tip.classList.remove('is-on');
        return;
      }
      tip.innerHTML = '<b></b><span></span>';
      tip.querySelector('b').textContent = n.title || n.id;
      tip.querySelector('span').textContent =
        `${n.sources || 0} sources · ${n.answers || 0} answers${tapped ? ' · tap again to open' : ''}`;
      tip.style.left = `${n.x * view.k + view.x}px`;
      tip.style.top = `${(n.y - n.rd) * view.k + view.y}px`;
      tip.classList.add('is-on');
    }

    // ---------- data ----------
    function update(next) {
      if (!sim) {
        // not ready yet (the vendor files load on demand): keep the newest
        // data; the first draw uses it as soon as the graph is ready
        queued = next;
        return api;
      }
      const now = performance.now();
      const calm = PAKit.reducedMotion();
      const byId = new Map(nodes.map((n) => [n.id, n]));
      const incoming = (next?.nodes || []).filter((d) => d && d.id != null);
      const ids = new Set(incoming.map((d) => d.id));
      const ls = linkData(next?.links, ids);
      const first = nodes.length === 0;
      const out = incoming.map((d, i) => {
        let n = byId.get(d.id);
        if (n) {
          const grew = weight(d) !== weight(n);
          Object.assign(n, d);
          n.r = radiusOf(n);
          if (grew && !calm) n.pulse = now;
          return n;
        }
        n = makeNode(d);
        const nb = ls.find(
          (l) =>
            (l.source === d.id && byId.has(l.target)) ||
            (l.target === d.id && byId.has(l.source)),
        );
        const anchor = nb
          ? byId.get(nb.source === d.id ? nb.target : nb.source)
          : null;
        const a = (PAKit.hash(String(d.id)) % 628) / 100;
        if (anchor) {
          n.x = anchor.x + Math.cos(a) * (anchor.r + n.r + 20);
          n.y = anchor.y + Math.sin(a) * (anchor.r + n.r + 20);
        } else if (!first) {
          n.x = Math.cos(a) * 160;
          n.y = Math.sin(a) * 160;
        }
        n.born = calm ? -1e9 : first ? now + Math.min(i * 18, 900) : now;
        n.pulse = first || calm ? -1e9 : now;
        n.rd = calm ? n.r : 0;
        return n;
      });
      nodes = out;
      links = ls;
      sim.nodes(nodes);
      sim.force('link').links(links);
      if (first && nodes.length) {
        sim.alpha(1);
        for (let i = 0; i < 160; i++) sim.tick();
        for (const n of nodes) if (calm) n.rd = n.r;
        fit(false);
        sim.alpha(0.05);
      } else {
        sim.alpha(Math.max(sim.alpha(), 0.28));
      }
      renderList();
      wake();
      return api;
    }

    const api = {
      update,
      on(type, fn) {
        if (!listeners[type]) listeners[type] = [];
        listeners[type].push(fn);
        return api;
      },
      fit: () => fit(true),
      pick(id) {
        picked = nodes.find((n) => n.id === id) || null;
        showTip(picked, true);
        wake();
        return api;
      },
      zoom: (f) => zoomAt(f),
      stats() {
        const q = (a, p) => {
          const s = a.slice().sort((x, y) => x - y);
          return s.length
            ? s[Math.min(s.length - 1, Math.floor(s.length * p))]
            : 0;
        };
        const mean = (a) =>
          a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0;
        return {
          nodes: nodes.length,
          links: links.length,
          drawMsMean: +mean(perf.draws).toFixed(2),
          drawMsP95: +q(perf.draws, 0.95).toFixed(2),
          frameMsMean: +mean(perf.frames).toFixed(2),
          frameMsP95: +q(perf.frames, 0.95).toFixed(2),
          samples: perf.draws.length,
          labels: (perf.labels || []).map((b) => b.map((x) => +x.toFixed(1))),
        };
      },
      // CPU cost of one frame (a force tick plus a full draw), measured back to back
      bench(frames = 120) {
        if (!sim) return null;
        const t = [];
        for (let i = 0; i < frames; i++) {
          const t0 = performance.now();
          sim.alpha(Math.max(sim.alpha(), 0.3));
          sim.tick();
          draw(performance.now() + 1e4);
          t.push(performance.now() - t0);
        }
        t.sort((x, y) => x - y);
        const mean = t.reduce((x, y) => x + y, 0) / t.length;
        return {
          frames,
          nodes: nodes.length,
          meanMs: +mean.toFixed(2),
          p50Ms: +t[Math.floor(frames / 2)].toFixed(2),
          p95Ms: +t[Math.floor(frames * 0.95)].toFixed(2),
        };
      },
      resetStats() {
        perf.draws.length = 0;
        perf.frames.length = 0;
        perf.last = 0;
      },
      reheat(alpha = 0.6) {
        sim?.alpha(alpha);
        wake();
      },
      destroy() {
        destroyed = true;
        cancelAnimationFrame(raf);
        ro?.disconnect();
        sim?.stop();
        el.replaceChildren();
        el.classList.remove('is-drawn', 'is-loading', 'is-failed');
      },
      get ready() {
        return ready;
      },
    };

    const ro =
      'ResizeObserver' in window ? new ResizeObserver(() => resize()) : null;
    const ready = loadDeps()
      .then((deps) => {
        if (destroyed) return api;
        d3 = deps.d3;
        rough = deps.rough;
        gen = rough.generator();
        sim = d3
          .forceSimulation([])
          .stop()
          .alphaDecay(0.035)
          .velocityDecay(0.42)
          .force(
            'link',
            d3
              .forceLink([])
              .id((d) => d.id)
              .distance((l) => l.source.r + l.target.r + 34)
              .strength(0.35),
          )
          .force(
            'charge',
            d3
              .forceManyBody()
              .strength((d) => -60 - d.r * 4)
              .distanceMax(420),
          )
          .force('collide', d3.forceCollide((d) => d.r + 10).iterations(2))
          .force('x', d3.forceX(0).strength(0.055))
          .force('y', d3.forceY(0).strength(0.075));
        resize();
        ro?.observe(el);
        el.classList.remove('is-loading');
        update(queued);
        document.fonts?.ready.then(() => {
          widthCache.clear();
          wake();
        });
        return api;
      })
      .catch((e) => {
        // no graph: leave the host's fallback list in view
        el.classList.remove('is-loading');
        el.classList.add('is-failed');
        console.warn(e.message);
        return api;
      });
    el.classList.add('is-loading');
    el.classList.remove('is-drawn', 'is-failed');
    renderList();
    return api;
  }

  window.PAGraph = { mount };
})();
