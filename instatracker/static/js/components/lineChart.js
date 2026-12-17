// Responsive SVG line chart (followers & following over time) with tooltip,
// keyboard navigation (arrow keys) and series toggles handled by the caller.
import { h, uid } from '../h.js';
import { num, dateShort, weekdayDate, signed } from '../format.js';

function niceStep(range, count) {
  const raw = Math.max(range / Math.max(1, count), 1);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10;
  return Math.max(1, step * mag);
}

function niceTicks(min, max, count = 4) {
  const step = niceStep(max - min, count);
  const start = Math.floor(min / step) * step;
  const end = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = start; v <= end + step / 2; v += step) ticks.push(Math.round(v));
  return ticks.length >= 2 ? ticks : [start, start + step];
}

const ts = (p) => new Date(p.date).getTime();

/**
 * lineChart({points: [{date, followers, following}], series: [{key, label, color}],
 *            hidden: Set<key>, height, ariaLabel})
 * Returns the element; call el.destroy() when it is removed, el.update({points, hidden}).
 */
export function lineChart({ points = [], series = [], hidden = new Set(), height = 260, ariaLabel = '' } = {}) {
  let data = points;
  let hiddenKeys = hidden;
  let width = 0;
  let active = null;
  let geo = null;
  const chartId = uid('chart');

  const svg = h('svg', { class: 'chart-svg', role: 'img', 'aria-label': ariaLabel, height: String(height) });
  const tip = h('div', { class: 'chart-tip', hidden: true, 'aria-hidden': 'true' });
  const root = h('div', {
    class: 'chart',
    style: { height: `${height}px` },
    tabindex: '0',
    'aria-label': `${ariaLabel}. Utilise les flèches gauche et droite pour parcourir les points.`,
  }, svg, tip);

  const ro = new ResizeObserver((entries) => {
    const w = Math.round(entries[0].contentRect.width);
    if (w && w !== width) {
      width = w;
      draw();
    }
  });
  ro.observe(root);

  function draw() {
    svg.replaceChildren();
    tip.hidden = true;
    geo = null;
    if (!width) return;
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('width', String(width));
    const visible = series.filter((s) => !hiddenKeys.has(s.key));
    const values = data.flatMap((p) => visible.map((s) => p[s.key])).filter((v) => v !== null && v !== undefined);
    if (!data.length || !values.length) return;

    const pad = { l: 48, r: 14, t: 16, b: 30 };
    let min = Math.min(...values);
    let max = Math.max(...values);
    const span = Math.max(max - min, 4);
    min = Math.max(0, min - span * 0.25);
    max += span * 0.25;
    const ticks = niceTicks(min, max, 4);
    min = ticks[0];
    max = ticks[ticks.length - 1];

    const innerW = width - pad.l - pad.r;
    const innerH = height - pad.t - pad.b;
    const t0 = ts(data[0]);
    const t1 = ts(data[data.length - 1]);
    const xs = data.map((p, i) => {
      if (data.length === 1) return pad.l + innerW / 2;
      if (t1 === t0) return pad.l + (i * innerW) / (data.length - 1);
      return pad.l + ((ts(p) - t0) / (t1 - t0)) * innerW;
    });
    const y = (v) => pad.t + (1 - (v - min) / (max - min || 1)) * innerH;

    // Grid + y labels
    const grid = h('g', { class: 'chart-grid' });
    for (const t of ticks) {
      const yy = Math.round(y(t)) + 0.5;
      grid.append(
        h('line', { x1: pad.l, x2: width - pad.r, y1: yy, y2: yy }),
        h('text', { x: pad.l - 10, y: yy + 4, 'text-anchor': 'end', class: 'chart-axis' }, num(t)),
      );
    }
    svg.append(grid);

    // X labels: first, last and up to 3 in between, without overlap.
    const labelCount = Math.min(data.length, Math.max(2, Math.floor(innerW / 110)));
    const idx = new Set();
    for (let k = 0; k < labelCount; k += 1) idx.add(Math.round((k * (data.length - 1)) / Math.max(1, labelCount - 1)));
    const xl = h('g', { class: 'chart-xlabels' });
    [...idx].forEach((i) => {
      const anchor = i === 0 && data.length > 1 ? 'start' : i === data.length - 1 && data.length > 1 ? 'end' : 'middle';
      xl.append(h('text', { x: xs[i], y: height - 8, 'text-anchor': anchor, class: 'chart-axis' }, dateShort(data[i].date)));
    });
    svg.append(xl);

    // Series: soft area under the first visible series, then the lines and dots.
    visible.forEach((s, si) => {
      const pts = data.map((p, i) => (p[s.key] === null || p[s.key] === undefined ? null : [xs[i], y(p[s.key])])).filter(Boolean);
      if (!pts.length) return;
      const d = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
      if (si === 0 && pts.length > 1) {
        const gid = `${chartId}-${s.key}`;
        svg.append(
          h('defs', {}, h('linearGradient', { id: gid, x1: '0', x2: '0', y1: '0', y2: '1' },
            h('stop', { offset: '0%', style: { stopColor: s.color, stopOpacity: '0.22' } }),
            h('stop', { offset: '100%', style: { stopColor: s.color, stopOpacity: '0' } }))),
          h('path', {
            d: `${d} L${pts[pts.length - 1][0].toFixed(1)},${(pad.t + innerH).toFixed(1)} L${pts[0][0].toFixed(1)},${(pad.t + innerH).toFixed(1)} Z`,
            fill: `url(#${gid})`,
            class: 'chart-area',
          }),
        );
      }
      svg.append(h('path', { d, class: 'chart-line', style: { stroke: s.color } }));
      if (pts.length <= 60) {
        const dots = h('g', { class: 'chart-dots' });
        pts.forEach((p) => dots.append(h('circle', { cx: p[0], cy: p[1], r: pts.length > 1 ? 2.6 : 4.5, style: { fill: s.color } })));
        svg.append(dots);
      }
    });

    const cursor = h('g', { class: 'chart-cursor', visibility: 'hidden' });
    svg.append(cursor);
    geo = { xs, y, pad, innerH, visible, cursor };

    const overlay = h('rect', { x: pad.l - 10, y: 0, width: innerW + 20, height, fill: 'transparent', class: 'chart-overlay' });
    overlay.addEventListener('pointermove', (e) => {
      const rect = svg.getBoundingClientRect();
      const px = ((e.clientX - rect.left) / rect.width) * width;
      let best = 0;
      xs.forEach((x, i) => { if (Math.abs(x - px) < Math.abs(xs[best] - px)) best = i; });
      show(best);
    });
    overlay.addEventListener('pointerleave', hide);
    svg.append(overlay);
    if (active !== null && active < data.length) show(active);
  }

  function show(i) {
    if (!geo) return;
    active = i;
    const { xs, y, pad, innerH, visible, cursor } = geo;
    const p = data[i];
    cursor.replaceChildren(h('line', { x1: xs[i], x2: xs[i], y1: pad.t, y2: pad.t + innerH, class: 'chart-cursor-line' }));
    visible.forEach((s) => {
      if (p[s.key] === null || p[s.key] === undefined) return;
      cursor.append(h('circle', { cx: xs[i], cy: y(p[s.key]), r: 5, style: { fill: s.color }, class: 'chart-cursor-dot' }));
    });
    cursor.setAttribute('visibility', 'visible');
    const prev = i > 0 ? data[i - 1] : null;
    tip.replaceChildren(
      h('p', { class: 'chart-tip-date' }, weekdayDate(p.date)),
      ...visible.map((s) => h('p', { class: 'chart-tip-row' },
        h('span', { class: 'chart-tip-dot', style: { background: s.color } }),
        h('span', { class: 'chart-tip-label' }, s.label),
        h('strong', {}, num(p[s.key])),
        prev && prev[s.key] !== null && prev[s.key] !== undefined && p[s.key] !== prev[s.key]
          ? h('span', { class: ['chart-tip-delta', p[s.key] > prev[s.key] ? 'is-up' : 'is-down'] }, signed(p[s.key] - prev[s.key]))
          : null)),
    );
    tip.hidden = false;
    const tw = tip.offsetWidth;
    let left = xs[i] + 14;
    if (left + tw > width - 4) left = xs[i] - tw - 14;
    tip.style.left = `${Math.max(4, left)}px`;
    tip.style.top = `${pad.t}px`;
  }

  function hide() {
    active = null;
    tip.hidden = true;
    geo?.cursor.setAttribute('visibility', 'hidden');
  }

  root.addEventListener('keydown', (e) => {
    if (!data.length) return;
    if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
      e.preventDefault();
      const base = active === null ? (e.key === 'ArrowRight' ? -1 : data.length) : active;
      show(Math.max(0, Math.min(data.length - 1, base + (e.key === 'ArrowRight' ? 1 : -1))));
    } else if (e.key === 'Escape') {
      hide();
    }
  });
  root.addEventListener('blur', hide);

  root.update = ({ points: nextPoints, hidden: nextHidden } = {}) => {
    if (nextPoints) data = nextPoints;
    if (nextHidden) hiddenKeys = nextHidden;
    active = null;
    draw();
  };
  root.destroy = () => ro.disconnect();
  return root;
}
