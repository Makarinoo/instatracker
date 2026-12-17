// Account search (topbar). "/" focuses it; results open the account card.
// Combobox pattern: arrow keys move, Enter opens, Esc closes.
import { h, icon, uid, debounce } from '../h.js';
import * as api from '../api.js';
import { openAccount } from '../links.js';
import { avatar } from './avatar.js';
import { verifiedMark } from './userRow.js';
import { badge, spinner } from './controls.js';
import { openModal } from './modal.js';

function relationBadges(item) {
  return [
    item.follows_me ? badge('Te suit', 'success') : null,
    item.i_follow ? badge('Tu suis ce compte', 'accent') : null,
    item.status === 'not_found' ? badge('Introuvable', 'danger') : null,
  ].filter(Boolean);
}

/** accountSearch({onPick, autofocus, inOverlay}) -> element with .focus() */
export function accountSearch({ onPick, inOverlay = false } = {}) {
  const listId = uid('search-list');
  const input = h('input', {
    type: 'search',
    class: 'search-input',
    placeholder: 'Rechercher un compte…',
    'aria-label': 'Rechercher un compte',
    autocomplete: 'off',
    spellcheck: false,
    role: 'combobox',
    'aria-expanded': 'false',
    'aria-controls': listId,
    'aria-autocomplete': 'list',
    enterkeyhint: 'search',
  });
  const results = h('div', { class: 'search-results', id: listId, role: 'listbox', 'aria-label': 'Résultats', hidden: true });
  const wrap = h('div', { class: ['search', inOverlay && 'is-overlay'] },
    icon('search', { size: 18, className: 'search-icon' }),
    input,
    inOverlay ? null : h('kbd', { class: 'kbd search-kbd', title: 'Raccourci : /' }, '/'),
    results);

  let items = [];
  let active = -1;
  let lastQuery = '';
  let token = 0;

  function open(v) {
    results.hidden = !v;
    input.setAttribute('aria-expanded', String(v));
    wrap.classList.toggle('is-open', v);
  }

  function pick(item) {
    open(false);
    input.value = '';
    input.blur();
    onPick?.(item);
    openAccount(item.pk);
  }

  function setActive(i) {
    active = i;
    [...results.querySelectorAll('[role="option"]')].forEach((el, k) => {
      el.setAttribute('aria-selected', String(k === i));
      if (k === i) {
        input.setAttribute('aria-activedescendant', el.id);
        el.scrollIntoView({ block: 'nearest' });
      }
    });
    if (i < 0) input.removeAttribute('aria-activedescendant');
  }

  function renderResults(q) {
    if (!items.length) {
      results.replaceChildren(h('div', { class: 'search-empty' }, icon('search', { size: 18 }), h('span', {}, `Aucun compte trouvé pour « ${q} »`)));
    } else {
      results.replaceChildren(...items.map((it, i) => h('div', {
        class: 'search-option',
        role: 'option',
        id: `${listId}-${i}`,
        'aria-selected': 'false',
        onMousedown: (e) => e.preventDefault(),
        onClick: () => pick(it),
        onMousemove: () => { if (active !== i) setActive(i); },
      },
      avatar(it, 32),
      h('span', { class: 'search-option-text' },
        h('span', { class: 'search-option-name' }, `@${it.username}`, it.is_verified ? verifiedMark(14) : null),
        it.full_name ? h('span', { class: 'search-option-sub' }, it.full_name) : null),
      h('span', { class: 'search-option-badges' }, relationBadges(it)))));
    }
    open(true);
    setActive(items.length ? 0 : -1);
  }

  const run = debounce(async () => {
    const q = input.value.trim();
    if (!q) {
      items = [];
      open(false);
      return;
    }
    if (q === lastQuery && !results.hidden) return;
    lastQuery = q;
    const my = ++token;
    results.replaceChildren(h('div', { class: 'search-empty' }, spinner(16), h('span', {}, 'Recherche…')));
    open(true);
    try {
      const data = await api.search(q);
      if (my !== token) return;
      items = (data?.items || []).slice(0, 20);
      renderResults(q);
    } catch (err) {
      if (my !== token) return;
      results.replaceChildren(h('div', { class: 'search-empty' }, icon('alertCircle', { size: 18 }), h('span', {}, err.message || 'Recherche impossible.')));
    }
  }, 200);

  input.addEventListener('input', () => { lastQuery = ''; run(); });
  input.addEventListener('focus', () => { if (input.value.trim() && items.length) open(true); });
  input.addEventListener('blur', () => setTimeout(() => open(false), 120));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' && items.length) {
      e.preventDefault();
      open(true);
      setActive((active + 1) % items.length);
    } else if (e.key === 'ArrowUp' && items.length) {
      e.preventDefault();
      setActive((active - 1 + items.length) % items.length);
    } else if (e.key === 'Enter') {
      if (items[active]) {
        e.preventDefault();
        pick(items[active]);
      }
    } else if (e.key === 'Escape') {
      e.stopPropagation();
      if (!results.hidden) open(false);
      else { input.value = ''; input.blur(); }
    }
  });

  wrap.focus = () => input.focus();
  wrap.input = input;
  return wrap;
}

/** Full-screen search sheet used on small screens. */
export function openSearchSheet() {
  let entry = null;
  const search = accountSearch({ inOverlay: true, onPick: () => entry?.close({ silent: true }) });
  entry = openModal({
    title: 'Rechercher un compte',
    size: 'md',
    className: 'search-sheet',
    content: h('div', { class: 'search-sheet-body' },
      search,
      h('p', { class: 'search-sheet-hint' }, 'Cherche par pseudo ou par nom, avec ou sans accents.')),
    initialFocus: () => search.input,
  });
  return entry;
}
