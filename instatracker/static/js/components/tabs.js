// Tabs: route tabs (links, aria-current) and in-page tabs (role=tab, arrow keys).
import { h, icon, uid } from '../h.js';
import { num } from '../format.js';

function tabContent(it) {
  return [
    it.icon ? icon(it.icon, { size: 17 }) : null,
    h('span', { class: 'tab-label' }, it.label),
    it.count !== undefined && it.count !== null ? h('span', { class: 'tab-count' }, num(it.count)) : null,
  ];
}

function scrollActiveIntoView(track) {
  requestAnimationFrame(() => {
    const el = track.querySelector('.is-active');
    if (el && track.scrollWidth > track.clientWidth) {
      track.scrollLeft = el.offsetLeft - (track.clientWidth - el.offsetWidth) / 2;
    }
  });
}

/** linkTabs({items: [{key, label, href, count, icon}], active, label}) */
export function linkTabs({ items, active, label, className } = {}) {
  const links = items.map((it) => h('a', {
    class: ['tab', it.key === active && 'is-active'],
    href: it.href,
    'aria-current': it.key === active ? 'page' : undefined,
  }, tabContent(it)));
  const track = h('div', { class: 'tabs-track' }, links);
  scrollActiveIntoView(track);
  const el = h('nav', { class: ['tabs', className], 'aria-label': label }, track);
  el.setCount = (key, value) => {
    const i = items.findIndex((it) => it.key === key);
    if (i < 0) return;
    items[i].count = value;
    links[i].replaceChildren(...tabContent(items[i]).filter(Boolean));
  };
  return el;
}

/** buttonTabs({items, active, onChange, label}) — returns el with el.select(key) and el.panelId. */
export function buttonTabs({ items, active, onChange, label, className, panelId = uid('panel') } = {}) {
  let current = active;
  const ids = items.map(() => uid('tab'));
  const buttons = items.map((it, i) => h('button', {
    type: 'button',
    role: 'tab',
    id: ids[i],
    class: ['tab', it.key === current && 'is-active'],
    'aria-selected': String(it.key === current),
    'aria-controls': panelId,
    tabindex: it.key === current ? '0' : '-1',
    onClick: () => select(it.key, true),
  }, tabContent(it)));
  const track = h('div', { class: 'tabs-track', role: 'tablist', 'aria-label': label }, buttons);
  const el = h('div', { class: ['tabs', className] }, track);

  function select(key, fire) {
    const changed = key !== current;
    current = key;
    buttons.forEach((b, i) => {
      const on = items[i].key === key;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', String(on));
      b.tabIndex = on ? 0 : -1;
    });
    scrollActiveIntoView(track);
    if (fire && changed) onChange?.(key);
  }
  track.addEventListener('keydown', (e) => {
    const dir = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!dir) return;
    e.preventDefault();
    const i = items.findIndex((it) => it.key === current);
    const next = (i + dir + items.length) % items.length;
    select(items[next].key, true);
    buttons[next].focus();
  });
  el.select = (key) => select(key, false);
  el.panelId = panelId;
  el.labelledBy = () => ids[items.findIndex((it) => it.key === current)];
  el.setCount = (key, value) => {
    const i = items.findIndex((it) => it.key === key);
    if (i < 0) return;
    items[i].count = value;
    buttons[i].replaceChildren(...tabContent(items[i]).filter(Boolean));
  };
  scrollActiveIntoView(track);
  return el;
}

/** The panel controlled by buttonTabs. */
export function tabPanel(tabs, children) {
  return h('div', { id: tabs.panelId, role: 'tabpanel', class: 'tab-panel', 'aria-labelledby': tabs.labelledBy() }, children);
}
