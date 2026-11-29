/* Pocket Alembic kit: pa-sketch.js
   Draws a rough, hand-drawn line around every element with [data-sketch].
   data-sketch       = "box" (default) | "pill" | "underline" | "circle"
   data-sketch-color = ink | copper | mint | sky | butter | berry   (stroke colour, default ink)
   data-sketch-fill  = optional colour name: a light hachure fill behind the content
   It watches the DOM, so server re-renders get sketched too, and it redraws on resize.
   Exposes window.PAKit (shared loader) and window.PASketch { scan(root), draw(el), refresh() }. */
(() => {
  // ---- shared loader: vendor files resolve relative to the kit folder ----
  const here = document.currentScript?.src || '';
  const kitBase = here ? here.replace(/[^/]*$/, '') : '';
  const PAKit = window.PAKit || {
    base: kitBase,
    loads: {},
    load(file) {
      if (!this.loads[file]) {
        this.loads[file] = new Promise((resolve, reject) => {
          const s = document.createElement('script');
          s.src = this.base + file;
          s.onload = () => resolve();
          s.onerror = () => reject(new Error(`pa-kit: could not load ${file}`));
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
  if (!PAKit.base) PAKit.base = kitBase;
  window.PAKit = PAKit;

  const NS = 'http://www.w3.org/2000/svg';
  let rough = null;
  let seedCounter = 1;
  const observed = new WeakSet();
  const pending = new Set();
  let raf = 0;

  const ro =
    'ResizeObserver' in window
      ? new ResizeObserver((entries) => {
          for (const e of entries) queue(e.target);
        })
      : null;

  function queue(el) {
    pending.add(el);
    if (!raf) raf = requestAnimationFrame(flush);
  }
  function flush() {
    raf = 0;
    for (const el of pending) draw(el);
    pending.clear();
  }

  function draw(el) {
    if (!rough || !el.isConnected) return;
    const w = el.offsetWidth;
    const h = el.offsetHeight;
    if (!w || !h) return;
    const key = `${w}x${h}:${el.dataset.sketch}:${el.dataset.sketchColor}:${el.dataset.sketchFill}:${el.dataset.sketchSeed}`;
    if (el._paSketchKey === key && el.querySelector(':scope > .pa-sketch-svg'))
      return;
    el._paSketchKey = key;
    if (!el.dataset.sketchSeed)
      el.dataset.sketchSeed = String(seedCounter++ * 97);
    const seed = Number(el.dataset.sketchSeed);
    const kind = el.dataset.sketch || 'box';
    const stroke = PAKit.color(el.dataset.sketchColor || 'ink');
    const fillName = el.dataset.sketchFill;
    let svg = el.querySelector(':scope > .pa-sketch-svg');
    if (!svg) {
      svg = document.createElementNS(NS, 'svg');
      svg.setAttribute('class', 'pa-sketch-svg');
      svg.setAttribute('aria-hidden', 'true');
      el.prepend(svg);
    }
    svg.replaceChildren();
    // the svg sits on the element's padding box; the CSS border is 2px wide and transparent
    const bw = parseFloat(getComputedStyle(el).borderTopWidth) || 0;
    svg.style.inset = `${-bw}px`;
    svg.setAttribute('width', w);
    svg.setAttribute('height', h);
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
    const rc = rough.svg(svg);
    const big = Math.max(w, h) > 260;
    const o = {
      seed,
      stroke,
      strokeWidth: kind === 'underline' ? 2.6 : 1.9,
      roughness: big ? 0.9 : 1.1,
      bowing: big ? 0.6 : 1.2,
      fill: fillName ? PAKit.color(fillName) : undefined,
      fillStyle: 'hachure',
      hachureGap: 7,
      hachureAngle: -41,
      fillWeight: 1.2,
    };
    const p = 2;
    let node;
    if (kind === 'underline') {
      node = rc.path(`M2 ${h - 2} Q ${w * 0.5} ${h + 2} ${w - 2} ${h - 3}`, o);
    } else if (kind === 'circle') {
      node = rc.ellipse(w / 2, h / 2, w + 14, h + 10, o);
    } else if (kind === 'pill') {
      const r = Math.min(h / 2, 22);
      node = rc.path(roundRect(p, p, w - 2 * p, h - 2 * p, r), o);
    } else {
      const r = Math.min(14, h / 3);
      node = rc.path(roundRect(p, p, w - 2 * p, h - 2 * p, r), o);
    }
    svg.appendChild(node);
    el.classList.add('pa-sketched');
  }

  function roundRect(x, y, w, h, r) {
    return `M${x + r} ${y} L${x + w - r} ${y} Q${x + w} ${y} ${x + w} ${y + r} L${x + w} ${y + h - r} Q${x + w} ${y + h} ${x + w - r} ${y + h} L${x + r} ${y + h} Q${x} ${y + h} ${x} ${y + h - r} L${x} ${y + r} Q${x} ${y} ${x + r} ${y} Z`;
  }

  function watch(el) {
    if (observed.has(el)) return;
    observed.add(el);
    if (ro) ro.observe(el);
    queue(el);
    if (el.matches('button, a, .pa-btn') && !PAKit.reducedMotion()) {
      // a fresh wobble on hover: the line is redrawn by hand again
      el.addEventListener('pointerenter', () => {
        el.dataset.sketchSeed = String(Number(el.dataset.sketchSeed || 1) + 1);
        queue(el);
      });
    }
  }

  function scan(root = document) {
    if (root.nodeType === 1 && root.hasAttribute('data-sketch')) watch(root);
    if (root.querySelectorAll)
      for (const el of root.querySelectorAll('[data-sketch]')) watch(el);
  }

  function refresh() {
    for (const el of document.querySelectorAll('[data-sketch]')) {
      el._paSketchKey = '';
      queue(el);
    }
  }

  window.PASketch = { scan, draw: (el) => queue(el), refresh };

  function start() {
    PAKit.rough()
      .then((r) => {
        rough = r;
        scan(document);
        new MutationObserver((muts) => {
          for (const m of muts) {
            for (const n of m.addedNodes)
              if (n.nodeType === 1 && !n.classList.contains('pa-sketch-svg'))
                scan(n);
            if (m.type === 'attributes') {
              m.target._paSketchKey = '';
              watch(m.target);
              queue(m.target);
            }
          }
        }).observe(document.body, {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: [
            'data-sketch',
            'data-sketch-color',
            'data-sketch-fill',
          ],
        });
        // webfonts change sizes after first paint
        document.fonts?.ready.then(refresh);
      })
      .catch((e) => console.warn(e.message));
  }
  if (document.readyState === 'loading')
    document.addEventListener('DOMContentLoaded', start);
  else start();
})();
