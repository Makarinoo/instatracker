// Two-circle Venn diagram (areas roughly proportional) with a count in each
// region. The geometry always leaves room for every number; captions are only
// drawn where they fit.
import { h } from '../h.js';
import { num } from '../format.js';

const W = 360;
const H = 200;
const R_MIN = 52;
const R_MAX = 84;
const NUMBER_ROOM = 50;   // px needed to show a count inside a region
const CAPTION_ROOM = 72;  // px needed to also show its caption

export function venn({ onlyA = 0, common = 0, onlyB = 0, labelA = 'A', labelB = 'B', title = '' } = {}) {
  const sizeA = onlyA + common;
  const sizeB = onlyB + common;
  const maxSize = Math.max(sizeA, sizeB, 1);
  const rA = R_MIN + (R_MAX - R_MIN) * Math.sqrt(sizeA / maxSize);
  const rB = R_MIN + (R_MAX - R_MIN) * Math.sqrt(sizeB / maxSize);
  const minR = Math.min(rA, rB);

  // Lens width (overlap along the axis): grows with the share of common
  // accounts, but keeps room for the numbers of both "only" regions.
  let lens = 0;
  if (common) {
    const subset = !onlyA || !onlyB;
    const wanted = (common / Math.max(1, Math.min(sizeA, sizeB))) * 2 * minR;
    const maxLens = subset ? 2 * minR - 4 : 2 * minR - NUMBER_ROOM;
    // Prefer a lens wide enough for its caption while the smaller "only"
    // region keeps room for its own caption; never below a bare number.
    const preferred = Math.max(NUMBER_ROOM + 4, Math.min(CAPTION_ROOM + 4, 2 * minR - CAPTION_ROOM));
    lens = Math.min(maxLens, Math.max(preferred, wanted));
  }
  const d = common ? Math.max(Math.abs(rA - rB) + 2, rA + rB - lens) : rA + rB + 14;
  const total = rA + d + rB;
  const scale = Math.min(1, (W - 16) / total);
  const ra = rA * scale;
  const rb = rB * scale;
  const dd = d * scale;
  const cxA = (W - (ra + dd + rb)) / 2 + ra;
  const cxB = cxA + dd;
  const cy = H / 2;

  // Horizontal extent of each region along the axis.
  const aLeft = cxA - ra;
  const aRight = cxA + ra;
  const bLeft = cxB - rb;
  const bRight = cxB + rb;
  const regions = [];
  if (common) {
    const leftW = Math.max(0, bLeft - aLeft);
    const rightW = Math.max(0, bRight - aRight);
    const lensL = Math.max(aLeft, bLeft);
    const lensR = Math.min(aRight, bRight);
    regions.push({ x: aLeft + leftW / 2, w: leftW, value: onlyA, caption: 'seulement', show: onlyA > 0 || leftW > 0 });
    regions.push({ x: (lensL + lensR) / 2, w: lensR - lensL, value: common, caption: 'en commun', show: true });
    regions.push({ x: aRight + rightW / 2, w: rightW, value: onlyB, caption: 'seulement', show: onlyB > 0 || rightW > 0 });
  } else {
    regions.push({ x: cxA, w: 2 * ra, value: onlyA, caption: 'seulement', show: true });
    regions.push({ x: cxB, w: 2 * rb, value: onlyB, caption: 'seulement', show: true });
  }

  const label = (r) => {
    const withCaption = r.w >= CAPTION_ROOM;
    return h('g', { class: 'venn-region' },
      h('text', { x: r.x, y: withCaption ? cy - 2 : cy + 7, 'text-anchor': 'middle', class: 'venn-num' }, num(r.value)),
      withCaption ? h('text', { x: r.x, y: cy + 16, 'text-anchor': 'middle', class: 'venn-cap' }, r.caption) : null);
  };

  return h('figure', { class: 'venn' },
    h('svg', {
      viewBox: `0 0 ${W} ${H}`,
      class: 'venn-svg',
      role: 'img',
      'aria-label': `${title} : ${num(onlyA)} seulement chez @${labelA}, ${num(common)} en commun, ${num(onlyB)} seulement chez @${labelB}`,
    },
    h('circle', { cx: cxA, cy, r: ra, class: 'venn-a' }),
    h('circle', { cx: cxB, cy, r: rb, class: 'venn-b' }),
    regions.filter((r) => r.show).map(label)),
    h('figcaption', { class: 'venn-legend' },
      h('span', { class: 'venn-key' }, h('span', { class: 'venn-dot venn-dot-a' }), `@${labelA}`, h('strong', {}, num(sizeA))),
      h('span', { class: 'venn-key' }, h('span', { class: 'venn-dot venn-dot-b' }), `@${labelB}`, h('strong', {}, num(sizeB)))));
}
