// "+3" / "−2" / "±0" chip. Green = good news, red = bad news (invert for lists
// where growth is bad, e.g. "ne te suivent pas en retour"), grey = neutral.
import { h, icon } from '../h.js';
import { signed } from '../format.js';

export function deltaChip(n, { invert = false, neutral = false, title, suffix, size = 'md' } = {}) {
  if (n === null || n === undefined) return null;
  const v = Number(n) || 0;
  let tone = 'flat';
  if (v !== 0 && !neutral) tone = (v > 0) !== invert ? 'good' : 'bad';
  if (v !== 0 && neutral) tone = 'info';
  return h('span', {
    class: ['delta', `delta-${tone}`, size === 'sm' && 'delta-sm'],
    title: title || (v === 0 ? 'Aucun changement' : undefined),
  },
  v !== 0 ? icon(v > 0 ? 'trendUp' : 'trendDown', { size: 13, strokeWidth: 2.2 }) : null,
  h('span', { class: 'delta-value' }, signed(v)),
  suffix ? h('span', { class: 'delta-suffix' }, suffix) : null);
}

/** "+3 −2 abonnés" as one compact chip with coloured parts (history cards, toasts...). */
export function diffPair(gained, lost, { one, many, title } = {}) {
  const g = Number(gained) || 0;
  const l = Number(lost) || 0;
  if (!g && !l) return null;
  const word = g + l > 1 ? many : one;
  return h('span', { class: 'diffpair', title },
    g ? h('span', { class: 'diffpair-up' }, signed(g)) : null,
    l ? h('span', { class: 'diffpair-down' }, signed(-l)) : null,
    word ? h('span', { class: 'diffpair-word' }, word) : null);
}
