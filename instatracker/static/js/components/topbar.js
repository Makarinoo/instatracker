// Topbar: target switcher, account search, demo badge, job pill, theme toggle.
import { h, icon } from '../h.js';
import * as api from '../api.js';
import { state, on, isDemo } from '../state.js';
import { applyTheme, effectiveTheme } from '../theme.js';
import { targetSwitcher } from './targetSwitcher.js';
import { accountSearch, openSearchSheet } from './search.js';
import { jobPill } from './jobPill.js';
import { showError } from './toast.js';

function themeToggle() {
  const btn = h('button', { type: 'button', class: 'icon-btn theme-toggle' });
  const render = () => {
    const dark = effectiveTheme() === 'dark';
    btn.replaceChildren(icon(dark ? 'sun' : 'moon'));
    const label = dark ? 'Passer au thème clair' : 'Passer au thème sombre';
    btn.setAttribute('aria-label', label);
    btn.title = label;
  };
  btn.addEventListener('click', async () => {
    const next = effectiveTheme() === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    render();
    if (state.settings) state.settings.theme = next;
    try {
      await api.patchSettings({ theme: next });
    } catch (err) {
      showError(err);
    }
  });
  on('settings', render);
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', render);
  render();
  return btn;
}

export function initTopbar(root) {
  const search = accountSearch();
  const searchBtn = h('button', {
    type: 'button',
    class: 'icon-btn search-trigger',
    'aria-label': 'Rechercher un compte',
    title: 'Rechercher un compte',
    onClick: () => openSearchSheet(),
  }, icon('search'));
  const demo = h('span', { class: 'demo-badge', hidden: true, title: 'Données fictives : rien ne part vers Instagram.' },
    icon('sparkles', { size: 14 }), h('span', {}, 'Mode démo'));
  on('session', () => { demo.hidden = !isDemo(); });

  root.append(h('div', { class: 'topbar-inner' },
    h('a', { class: 'topbar-logo', href: '#/', 'aria-label': 'InstaTracker' },
      h('img', { src: '/static/img/logo.svg', alt: '', width: 28, height: 28 })),
    targetSwitcher(),
    search,
    h('div', { class: 'topbar-spacer' }),
    demo,
    jobPill(),
    searchBtn,
    themeToggle()));

  return {
    focusSearch() {
      if (search.offsetParent !== null) search.focus();
      else openSearchSheet();
    },
  };
}
