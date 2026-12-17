// Skeleton placeholders shown while data loads (shimmer, aria-busy).
import { h } from '../h.js';

export function skLine(width = '100%', height = 12) {
  return h('span', { class: 'sk sk-line', style: { width, height: `${height}px` } });
}

export function skBlock(height = 120, { radius, width } = {}) {
  return h('div', { class: 'sk sk-block', style: { height: `${height}px`, borderRadius: radius, width } });
}

export function skCircle(size = 40) {
  return h('span', { class: 'sk sk-circle', style: { width: `${size}px`, height: `${size}px` } });
}

export function skRows(n = 6) {
  return h('div', { class: 'sk-rows' },
    Array.from({ length: n }, (_, i) => h('div', { class: 'sk-row' },
      skCircle(40),
      h('div', { class: 'sk-row-text' }, skLine(`${38 + ((i * 17) % 30)}%`, 12), skLine(`${22 + ((i * 11) % 20)}%`, 10)))));
}

export function skeletonWrap(...children) {
  return h('div', { class: 'skeleton', 'aria-busy': 'true' },
    h('span', { class: 'visually-hidden' }, 'Chargement…'),
    children);
}

export function skDashboard() {
  return skeletonWrap(
    h('div', { class: 'sk-hero' },
      skCircle(72),
      h('div', { class: 'sk-hero-text' }, skLine('220px', 22), skLine('160px', 12), skLine('260px', 12))),
    h('div', { class: 'stats-grid' }, Array.from({ length: 5 }, () => skBlock(128, { radius: '16px' }))),
    h('div', { class: 'dash-cols' },
      skBlock(320, { radius: '16px' }),
      h('div', { class: 'dash-side' }, skBlock(150, { radius: '16px' }), skBlock(150, { radius: '16px' }))),
  );
}

export function skList() {
  return skeletonWrap(
    h('div', { class: 'sk-head' }, skLine('200px', 26), skLine('320px', 12)),
    skBlock(44, { radius: '12px' }),
    h('div', { class: 'card sk-card' }, skRows(8)),
  );
}

export function skCards(n = 4, height = 180) {
  return skeletonWrap(
    h('div', { class: 'sk-head' }, skLine('200px', 26), skLine('320px', 12)),
    h('div', { class: 'cards-grid' }, Array.from({ length: n }, () => skBlock(height, { radius: '16px' }))),
  );
}
