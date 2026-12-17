// Big clickable counter card: label, number, delta chip. The whole card is a link.
import { h, icon } from '../h.js';
import { num } from '../format.js';
import { deltaChip } from './deltaChip.js';

export function statCard({ label, value, delta, deltaOptions, href, iconName, tone = 'accent', hint, title,
  note, noteTitle } = {}) {
  return h(href ? 'a' : 'div', { class: ['stat-card', `tone-${tone}`], href, title },
    h('div', { class: 'stat-top' },
      iconName ? h('span', { class: 'stat-icon' }, icon(iconName, { size: 18 })) : null,
      h('span', { class: 'stat-label' }, label)),
    h('div', { class: 'stat-value' }, num(value)),
    note ? h('div', { class: 'stat-note', title: noteTitle }, icon('info', { size: 13 }), h('span', {}, note)) : null,
    h('div', { class: 'stat-foot' },
      delta !== undefined && delta !== null
        ? deltaChip(delta, deltaOptions)
        : h('span', { class: 'stat-hint' }, hint || ''),
      href ? icon('arrowRight', { size: 16, className: 'stat-go' }) : null));
}
