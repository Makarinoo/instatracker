// #/comparer?a=&b= — compare two profiles: Venn diagrams, who follows whom,
// common followers / followings.
import { h, icon, debounce } from '../h.js';
import * as api from '../api.js';
import { state, refreshTargets, mePk, targetByPk } from '../state.js';
import { links } from '../links.js';
import { count, dateSmart, fold } from '../format.js';
import { pageHead, button, card, callout, selectEl } from '../components/controls.js';
import { buttonTabs, tabPanel } from '../components/tabs.js';
import { venn } from '../components/venn.js';
import { avatar } from '../components/avatar.js';
import { userRow, accountBadges, igLink, rowList } from '../components/userRow.js';
import { emptyState } from '../components/emptyState.js';
import { skeletonWrap, skBlock } from '../components/skeleton.js';
import { scanAction } from '../components/scanButton.js';
import { errorPanel } from './common.js';

const ROW_STEP = 100;

function relMark(value) {
  if (value === null || value === undefined) return h('span', { class: 'rel-mark is-unknown', title: 'Impossible à savoir avec les listes disponibles' }, '?');
  return h('span', { class: ['rel-mark', value ? 'is-yes' : 'is-no'] }, icon(value ? 'check' : 'x', { size: 14, strokeWidth: 2.6 }));
}

function picker(label, value, onChange) {
  const options = state.targets.map((t) => ({ value: t.pk, label: t.is_me ? `@${t.username} (toi)` : `@${t.username}` }));
  const slot = h('span', { class: 'picker-avatar' });
  const sel = selectEl({ options, value, label, onChange: (v) => { sync(v); onChange(v); } });
  const sync = (pk) => {
    const t = targetByPk(pk);
    slot.replaceChildren(t ? avatar(t, 36) : '');
  };
  sync(value);
  const el = h('div', { class: 'picker' }, h('span', { class: 'picker-label' }, label), h('div', { class: 'picker-row' }, slot, sel));
  el.set = (pk) => { sel.value = pk; sync(pk); };
  return el;
}

function commonList(items, emptyText) {
  const search = h('input', { type: 'search', class: 'input input-search', placeholder: 'Rechercher…', 'aria-label': 'Rechercher dans la liste' });
  const slot = h('div', {});
  const render = () => {
    const q = fold(search.value.trim());
    const shown = q ? items.filter((a) => fold(a.username).includes(q) || fold(a.full_name).includes(q)) : items;
    if (!shown.length) {
      slot.replaceChildren(emptyState({ size: 'sm', iconName: q ? 'search' : 'users', tone: 'neutral', title: q ? 'Aucun compte ne correspond' : emptyText, text: '' }));
      return;
    }
    const list = rowList([]);
    const more = button({ label: 'Afficher plus', icon: 'chevronDown', variant: 'ghost', size: 'sm', className: 'section-more' });
    let n = 0;
    const step = () => {
      const next = shown.slice(n, n + ROW_STEP);
      list.append(...next.map((a) => userRow(a, { badges: accountBadges(a), actions: [igLink(a.username)] })));
      n += next.length;
      more.hidden = n >= shown.length;
    };
    more.addEventListener('click', step);
    step();
    slot.replaceChildren(list, more);
  };
  search.addEventListener('input', debounce(render, 150));
  render();
  return h('div', {}, h('div', { class: 'list-toolbar' }, h('label', { class: 'input-wrap search-field' }, icon('search', { size: 18 }), search)), slot);
}

function resultView(data) {
  const A = data.a;
  const B = data.b;
  const rel = data.relation || {};
  const f = data.followers || {};
  const g = data.following || {};
  let tab = 'followers';
  const tabs = buttonTabs({
    label: 'Comptes en commun',
    active: tab,
    items: [
      { key: 'followers', label: 'Abonnés en commun', count: (data.common_followers || []).length },
      { key: 'following', label: 'Abonnements en commun', count: (data.common_following || []).length },
    ],
    onChange: (k) => { tab = k; renderPanel(); },
  });
  const panel = tabPanel(tabs, []);
  const panels = {};
  function renderPanel() {
    if (!panels[tab]) {
      panels[tab] = tab === 'followers'
        ? commonList(data.common_followers || [], 'Aucun abonné en commun')
        : commonList(data.common_following || [], 'Aucun abonnement en commun');
    }
    panel.setAttribute('aria-labelledby', tabs.labelledBy());
    panel.replaceChildren(panels[tab]);
  }
  renderPanel();
  const scanNote = (s, who) => (s ? `@${who} : scan du ${dateSmart(s.finished_at || s.started_at)}` : '');
  return [
    h('section', { class: 'card rel-line' },
      h('div', { class: 'rel-line-item' }, avatar(A, 28), h('strong', {}, `@${A.username}`), h('span', {}, 'suit'), h('strong', {}, `@${B.username}`), relMark(rel.a_follows_b)),
      h('span', { class: 'rel-line-sep', 'aria-hidden': 'true' }),
      h('div', { class: 'rel-line-item' }, avatar(B, 28), h('strong', {}, `@${B.username}`), h('span', {}, 'suit'), h('strong', {}, `@${A.username}`), relMark(rel.b_follows_a))),
    h('div', { class: 'venn-grid' },
      card({
        title: 'Abonnés',
        subtitle: `${count(f.common || 0, 'abonné', 'abonnés')} en commun`,
        iconName: 'users',
        tone: 'accent',
        children: venn({ onlyA: f.only_a || 0, common: f.common || 0, onlyB: f.only_b || 0, labelA: A.username, labelB: B.username, title: 'Abonnés' }),
      }),
      card({
        title: 'Abonnements',
        subtitle: `${count(g.common || 0, 'abonnement', 'abonnements')} en commun`,
        iconName: 'userCheck',
        tone: 'accent',
        children: venn({ onlyA: g.only_a || 0, common: g.common || 0, onlyB: g.only_b || 0, labelA: A.username, labelB: B.username, title: 'Abonnements' }),
      })),
    h('section', { class: 'card common-card' },
      tabs,
      panel,
      h('p', { class: 'card-note' }, icon('info', { size: 14 }), ` ${[scanNote(data.scans?.a, A.username), scanNote(data.scans?.b, B.username)].filter(Boolean).join(' · ')}`)),
  ];
}

export default {
  title: 'Comparer',
  async mount(page, ctx) {
    if (!state.targetsLoaded) await refreshTargets().catch(() => {});
    if (!ctx.alive()) return null;
    const head = pageHead({ title: 'Comparer deux profils', subtitle: 'Abonnés et abonnements en commun, et qui suit qui.' });
    if (state.targets.length < 2) {
      page.replaceChildren(head, emptyState({
        size: 'lg',
        iconName: 'compare',
        title: 'Ajoute un profil à comparer',
        text: 'Pour comparer, il faut au moins deux profils : le tien et un profil surveillé.',
        actions: [button({ label: 'Surveiller un profil', icon: 'plus', variant: 'primary', href: links.profiles() })],
      }));
      return null;
    }
    const watched = state.targets.filter((t) => !t.is_me);
    let a = ctx.query.get('a') || mePk() || state.targets[0].pk;
    let b = ctx.query.get('b') || (watched.find((t) => t.pk !== a) || state.targets.find((t) => t.pk !== a)).pk;
    if (!targetByPk(a)) a = state.targets[0].pk;
    if (!targetByPk(b)) b = state.targets.find((t) => t.pk !== a).pk;

    const result = h('div', { class: 'compare-result' });
    let reload = () => {};
    const pa = picker('Profil A', a, (v) => { a = v; reload(); });
    const pb = picker('Profil B', b, (v) => { b = v; reload(); });
    const swap = button({ icon: 'swap', variant: 'ghost', ariaLabel: 'Inverser les profils', title: 'Inverser' });
    swap.addEventListener('click', () => {
      [a, b] = [b, a];
      pa.set(a);
      pb.set(b);
      reload();
    });
    page.replaceChildren(head, h('section', { class: 'card pickers' }, pa, swap, pb), result);

    let token = 0;
    async function load() {
      ctx.replaceQuery({ a, b });
      if (a === b) {
        result.replaceChildren(callout({ tone: 'info', message: 'Choisis deux profils différents.' }));
        return;
      }
      const my = ++token;
      if (!result.childElementCount) result.replaceChildren(skeletonWrap(skBlock(60, { radius: '16px' }), h('div', { class: 'venn-grid' }, skBlock(260, { radius: '16px' }), skBlock(260, { radius: '16px' }))));
      result.classList.add('is-loading');
      try {
        const data = await api.compareTargets(a, b);
        if (my !== token || !ctx.alive()) return;
        result.replaceChildren(...resultView(data));
      } catch (err) {
        if (my !== token || !ctx.alive()) return;
        if (err.status === 400) {
          const missing = [targetByPk(a), targetByPk(b)].filter((t) => t && !t.display_scan);
          result.replaceChildren(emptyState({
            iconName: 'history',
            tone: 'neutral',
            title: 'Il manque un scan',
            text: err.message,
            actions: missing.map((t) => scanAction(t.pk, { label: `Scanner @${t.username}`, size: 'md', variant: 'primary' })),
          }));
        } else {
          result.replaceChildren(errorPanel(err, load));
        }
      } finally {
        if (my === token) result.classList.remove('is-loading');
      }
    }
    reload = debounce(load, 30);
    await load();
    return { refresh: load };
  },
};

