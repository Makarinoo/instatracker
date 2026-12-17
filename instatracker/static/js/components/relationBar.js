// Stacked bar: mutuals / not following back / fans, with clickable legend.
import { h } from '../h.js';
import { num, percent } from '../format.js';
import { listLabel } from '../labels.js';
import { links } from '../links.js';

const SEGMENTS = [
  { key: 'mutuals', tone: 'success' },
  { key: 'not_following_back', tone: 'danger' },
  { key: 'fans', tone: 'info' },
];

export function relationBar(counts, { pk, isMe }) {
  const total = SEGMENTS.reduce((s, seg) => s + (Number(counts?.[seg.key]) || 0), 0);
  const parts = SEGMENTS.map((seg) => {
    const value = Number(counts?.[seg.key]) || 0;
    return { ...seg, value, ratio: total ? value / total : 0, label: listLabel(seg.key, isMe, 'long'), href: links.list(pk, seg.key) };
  });
  const bar = h('div', { class: 'relbar', role: 'img', 'aria-label': parts.map((p) => `${p.label} : ${num(p.value)} (${percent(p.ratio)})`).join(', ') },
    total
      ? parts.filter((p) => p.value > 0).map((p) => h('a', {
        class: ['relbar-seg', `tone-${p.tone}`],
        href: p.href,
        style: { flexGrow: String(p.value) },
        title: `${p.label} : ${num(p.value)} (${percent(p.ratio)})`,
        tabindex: '-1',
        'aria-hidden': 'true',
      }))
      : h('span', { class: 'relbar-empty' }));
  const legend = h('div', { class: 'relbar-legend' },
    parts.map((p) => h('a', { class: 'relbar-item', href: p.href },
      h('span', { class: ['relbar-dot', `tone-${p.tone}`] }),
      h('span', { class: 'relbar-label' }, p.label),
      h('span', { class: 'relbar-value' }, num(p.value)),
      h('span', { class: 'relbar-pct' }, percent(p.ratio)))));
  return h('div', { class: 'relation' }, bar, legend);
}
