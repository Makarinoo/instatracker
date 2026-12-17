// Friendly empty state: icon, title, explanation and the obvious next action.
import { h, icon } from '../h.js';

export function emptyState({
  iconName = 'sparkles', title, text, actions = [], tone = 'accent', size = 'md', className, children,
} = {}) {
  const acts = (actions || []).filter(Boolean);
  return h('div', { class: ['empty', `empty-${size}`, `tone-${tone}`, className] },
    h('div', { class: 'empty-art', 'aria-hidden': 'true' },
      h('span', { class: 'empty-ring' }),
      icon(iconName, { size: size === 'lg' ? 34 : size === 'sm' ? 22 : 28 })),
    title ? h(size === 'sm' ? 'p' : 'h2', { class: 'empty-title' }, title) : null,
    text ? h('p', { class: 'empty-text' }, text) : null,
    children || null,
    acts.length ? h('div', { class: 'empty-actions' }, acts) : null);
}
