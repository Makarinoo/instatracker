// #/p/{pk}/listes/{list} — relation lists with search, sort, filters and CSV.
import { h, icon, debounce, instagramUrl, mount } from '../h.js';
import * as api from '../api.js';
import { state, bind, refreshImport } from '../state.js';
import { links, navigate } from '../links.js';
import { num, count, plural, dateLong, dateSmart, fold } from '../format.js';
import { RELATION_LISTS, listLabel, listHelp, listRelation } from '../labels.js';
import { linkTabs } from '../components/tabs.js';
import { pageHead, chip, selectEl, button, withBusy, callout, badge, spinner } from '../components/controls.js';
import { userRow, accountBadges, igLink, flagToggle, rowList } from '../components/userRow.js';
import { emptyState } from '../components/emptyState.js';
import { skList, skRows } from '../components/skeleton.js';
import { scanAction } from '../components/scanButton.js';
import { showError, toast } from '../components/toast.js';
import { errorPanel, targetContext } from './common.js';

const PAGE_SIZE = 100;
const memory = new Map();
const SORTS = [
  { value: 'recent', label: 'Plus récents' },
  { value: 'oldest', label: 'Plus anciens' },
  { value: 'alpha', label: 'A → Z' },
  { value: 'since', label: "Date d'abonnement" },
];

function defaults(list) {
  const nfb = list === 'not_following_back';
  return {
    q: '',
    sort: 'recent',
    hideVerified: nfb ? Boolean(state.settings?.hide_verified_not_following_back ?? true) : false,
    hideWhitelisted: nfb,
    hideHandled: false,
    hideAccepted: false,
  };
}

function today() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function emptyFor(list, isMe, name) {
  switch (list) {
    case 'not_following_back':
      return { iconName: 'party', tone: 'success', title: isMe ? 'Tout le monde te suit en retour 🎉' : `Tout le monde suit ${name} en retour 🎉`, text: isMe ? 'Chaque compte que tu suis te suit aussi. Belle réciprocité !' : '' };
    case 'fans':
      return { iconName: 'heart', tone: 'success', title: isMe ? 'Tu suis tous tes abonnés en retour' : `${name} suit tous ses abonnés en retour`, text: '' };
    case 'mutuals':
      return { iconName: 'swap', tone: 'neutral', title: 'Aucun abonnement mutuel pour l’instant', text: '' };
    case 'followers':
      return { iconName: 'users', tone: 'neutral', title: 'Aucun abonné pour l’instant', text: '' };
    default:
      return { iconName: 'userCheck', tone: 'neutral', title: 'Aucun abonnement pour l’instant', text: '' };
  }
}

function dateMeta(item, list) {
  const rel = listRelation(list);
  if (item.since) {
    return h('span', { class: 'meta-date is-exact', title: 'Date exacte (export Instagram)' },
      icon('calendar', { size: 14 }),
      `${rel === 'following' ? 'Suivi' : 'Abonné'} depuis le ${dateLong(item.since)}`);
  }
  if (item.first_seen_at) {
    return h('span', { class: 'meta-date', title: 'Date du premier scan où il apparaît' },
      icon('eye', { size: 14 }),
      `Vu depuis le ${dateSmart(item.first_seen_at)}`);
  }
  return null;
}

export default {
  title: 'Listes',
  async mount(page, ctx) {
    const pk = ctx.pk;
    const isMe = ctx.isMe;
    const list = ctx.params.list || 'not_following_back';
    if (![...RELATION_LISTS, 'pending'].includes(list) || (list === 'pending' && !isMe)) {
      navigate(links.list(pk, 'not_following_back'), { replace: true });
      return null;
    }
    state.lastList = list;
    page.append(skList());
    if (isMe && state.importSummary === undefined) await refreshImport().catch(() => null);
    if (!ctx.alive()) return null;

    const target = ctx.target;
    const name = target ? `@${target.username}` : 'ce profil';
    const summary = target?.display_scan?.summary || null;
    const showPending = isMe && Boolean(state.importSummary);
    const tabItems = RELATION_LISTS.map((key) => ({ key, label: listLabel(key, isMe), href: links.list(pk, key), count: summary ? summary[key] : null }));
    if (showPending) tabItems.push({ key: 'pending', label: listLabel('pending', true), href: links.list(pk, 'pending'), icon: 'send' });

    const csvBtn = list === 'pending' ? null : button({ label: 'Exporter CSV', icon: 'download', variant: 'secondary' });
    const head = pageHead({ title: listLabel(list, isMe, 'long'), subtitle: listHelp(list, isMe, name), actions: [csvBtn] });
    // The pending requests come from the export (dated in their own info line), not from a scan.
    const context = h('div', { class: 'list-context' }, targetContext(pk, list === 'pending' ? null : target?.display_scan));
    const tabs = linkTabs({ items: tabItems, active: list, label: 'Listes', className: 'list-tabs' });
    const panel = h('section', { class: 'card list-panel' });
    page.replaceChildren(head, context, tabs, panel);
    if (showPending) {
      api.getPendingRequests()
        .then((res) => { if (ctx.alive()) tabs.setCount('pending', (res?.items || []).filter((i) => i.status !== 'accepted').length); })
        .catch(() => {});
    }

    if (list === 'pending') return mountPending(panel, ctx);

    // ---------------------------------------------------------------- state
    const key = `${pk}:${list}`;
    const st = memory.get(key) || defaults(list);
    memory.set(key, st);
    let data = null;
    let loaded = 0;
    let loading = false;
    let token = 0;

    const filters = () => ({
      list,
      q: st.q.trim() || undefined,
      sort: st.sort,
      hide_verified: st.hideVerified,
      hide_whitelisted: st.hideWhitelisted,
      hide_handled: list === 'not_following_back' ? st.hideHandled : undefined,
    });

    // -------------------------------------------------------------- toolbar
    const searchInput = h('input', {
      type: 'search',
      class: 'input input-search',
      placeholder: 'Rechercher un pseudo ou un nom…',
      'aria-label': 'Rechercher dans la liste',
      value: st.q,
      autocomplete: 'off',
      spellcheck: false,
    });
    const onSearch = debounce(() => { st.q = searchInput.value; reload(); }, 250);
    searchInput.addEventListener('input', onSearch);
    searchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && searchInput.value) {
        e.stopPropagation();
        searchInput.value = '';
        st.q = '';
        reload();
      }
    });
    const sortSel = selectEl({ options: SORTS, value: st.sort, label: 'Trier la liste', onChange: (v) => { st.sort = v; reload(); } });
    const chipVerified = chip({ label: 'Masquer vérifiés', iconName: 'verified', pressed: st.hideVerified, onToggle: (v) => { st.hideVerified = v; reload(); } });
    const chipWhite = chip({ label: 'Masquer liste blanche', iconName: 'star', pressed: st.hideWhitelisted, onToggle: (v) => { st.hideWhitelisted = v; reload(); } });
    const chipHandled = list === 'not_following_back'
      ? chip({ label: 'Masquer traités', iconName: 'checkSquare', pressed: st.hideHandled, onToggle: (v) => { st.hideHandled = v; reload(); } })
      : null;

    const info = h('div', { class: 'list-info', 'aria-live': 'polite' });
    const notice = h('div', { class: 'list-notice' });
    const rows = rowList([], { className: 'list-rows', label: listLabel(list, isMe, 'long') });
    const sentinel = h('div', { class: 'list-sentinel' });
    // Skeleton rows until the first page arrives.
    const bodySlot = h('div', { class: 'list-body' }, skRows(8));

    panel.append(
      h('div', { class: 'list-toolbar' },
        h('label', { class: 'input-wrap search-field' }, icon('search', { size: 18 }), searchInput),
        h('label', { class: 'sort-field' }, icon('sort', { size: 16 }), h('span', { class: 'visually-hidden' }, 'Trier'), sortSel)),
      h('div', { class: 'list-chips', role: 'group', 'aria-label': 'Filtres' }, chipVerified, chipWhite, chipHandled),
      info,
      notice,
      bodySlot,
    );

    // ----------------------------------------------------------------- rows
    function removeRow(rowEl, hiddenKey) {
      rowEl.classList.add('is-removing');
      setTimeout(() => rowEl.remove(), 220);
      if (data) {
        data.total = Math.max(0, data.total - 1);
        data.hidden = { ...data.hidden, [hiddenKey]: (data.hidden?.[hiddenKey] || 0) + 1 };
        loaded = Math.max(0, loaded - 1);
        renderInfo();
      }
    }

    function rowFor(item) {
      let rowEl = null;
      const star = flagToggle(item, 'whitelisted', {
        onChange: (v) => { if (v && st.hideWhitelisted) removeRow(rowEl, 'whitelisted'); },
      });
      const check = list === 'not_following_back'
        ? flagToggle(item, 'handled', {
          onChange: (v) => {
            rowEl.classList.toggle('is-handled', v);
            if (v && st.hideHandled) removeRow(rowEl, 'handled');
          },
        })
        : null;
      rowEl = userRow(item, {
        badges: accountBadges(item, { isNew: item.is_new }),
        meta: dateMeta(item, list),
        actions: [igLink(item.username), star, check],
        className: item.handled ? 'is-handled' : null,
      });
      return rowEl;
    }

    function renderInfo() {
      if (!data) return;
      const hidden = data.hidden || {};
      const parts = [h('strong', {}, count(data.total, 'compte', 'comptes'))];
      const add = (n, label, turnOff) => {
        if (!n) return;
        parts.push(h('span', { class: 'info-sep', 'aria-hidden': 'true' }, '·'),
          h('span', {}, `${num(n)} ${label} —`),
          h('button', { type: 'button', class: 'link-btn', onClick: turnOff }, 'Afficher'));
      };
      add(hidden.verified, plural(hidden.verified, 'vérifié masqué', 'vérifiés masqués'), () => { st.hideVerified = false; chipVerified.setPressed(false); reload(); });
      add(hidden.whitelisted, `${plural(hidden.whitelisted, 'masqué', 'masqués')} (liste blanche)`, () => { st.hideWhitelisted = false; chipWhite.setPressed(false); reload(); });
      add(hidden.handled, plural(hidden.handled, 'traité masqué', 'traités masqués'), () => { st.hideHandled = false; chipHandled?.setPressed(false); reload(); });
      info.replaceChildren(...parts);
    }

    function renderEmpty() {
      const hidden = data.hidden || {};
      const hiddenTotal = (hidden.verified || 0) + (hidden.whitelisted || 0) + (hidden.handled || 0);
      let node;
      if (st.q.trim()) {
        node = emptyState({
          size: 'sm', iconName: 'search', tone: 'neutral',
          title: `Aucun compte ne correspond à « ${st.q.trim()} »`,
          text: 'Vérifie l’orthographe : la recherche ignore déjà les accents et les majuscules.',
          actions: [button({ label: 'Effacer la recherche', icon: 'x', size: 'sm', onClick: () => { searchInput.value = ''; st.q = ''; reload(); searchInput.focus(); } })],
        });
      } else if (hiddenTotal) {
        node = emptyState({
          size: 'sm', iconName: 'filter', tone: 'neutral',
          title: `${count(hiddenTotal, 'compte masqué', 'comptes masqués')} par tes filtres`,
          text: 'Tous les comptes de cette liste sont cachés par les filtres actifs.',
          actions: [button({
            label: 'Tout afficher', icon: 'eye', size: 'sm',
            onClick: () => {
              st.hideVerified = false; st.hideWhitelisted = false; st.hideHandled = false;
              chipVerified.setPressed(false); chipWhite.setPressed(false); chipHandled?.setPressed(false);
              reload();
            },
          })],
        });
      } else {
        node = emptyState({ size: 'md', ...emptyFor(list, isMe, name) });
      }
      rows.replaceChildren();
      bodySlot.replaceChildren(node, rows, sentinel);
    }

    function renderNotice() {
      const scan = data?.scan;
      notice.replaceChildren(scan && scan.status === 'incomplete'
        ? callout({ tone: 'warning', iconName: 'info', message: `Ces listes viennent d’un scan incomplet (${dateSmart(scan.finished_at || scan.started_at)}) : quelques comptes peuvent manquer.` })
        : '');
    }

    async function reload() {
      const my = ++token;
      loading = true;
      if (data) bodySlot.classList.add('is-loading');
      try {
        const res = await api.getRelations(pk, { ...filters(), offset: 0, limit: PAGE_SIZE });
        if (my !== token || !ctx.alive()) return;
        data = res;
        loaded = res.items?.length || 0;
        if (!res.scan) {
          bodySlot.replaceChildren(emptyState({
            size: 'md',
            iconName: 'sparkles',
            title: 'Pas encore de liste',
            text: isMe ? 'Lance ton premier scan pour remplir tes listes.' : `Lance le premier scan de ${name} pour voir ses listes.`,
            actions: [scanAction(pk, { label: 'Lancer un scan', size: 'md' })],
          }));
          info.replaceChildren();
          return;
        }
        renderInfo();
        renderNotice();
        if (!data.total) {
          renderEmpty();
        } else {
          rows.replaceChildren(...res.items.map(rowFor));
          bodySlot.replaceChildren(rows, sentinel);
        }
      } catch (err) {
        if (my !== token || !ctx.alive()) return;
        if (!data) panel.replaceChildren(errorPanel(err, reload));
        else showError(err);
      } finally {
        if (my === token) {
          loading = false;
          bodySlot.classList.remove('is-loading');
        }
      }
    }

    async function loadMore() {
      if (loading || !data || loaded >= data.total) return;
      const my = token;
      loading = true;
      const spin = h('div', { class: 'list-more' }, spinner(18), h('span', {}, 'Chargement…'));
      bodySlot.append(spin);
      try {
        const res = await api.getRelations(pk, { ...filters(), offset: loaded, limit: PAGE_SIZE });
        if (my !== token || !ctx.alive()) return;
        loaded += res.items?.length || 0;
        rows.append(...(res.items || []).map(rowFor));
        if (!res.items?.length) loaded = data.total;
      } catch (err) {
        showError(err);
      } finally {
        spin.remove();
        if (my === token) loading = false;
      }
    }

    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) loadMore();
    }, { rootMargin: '600px 0px' });
    io.observe(sentinel);
    ctx.scope.add(() => io.disconnect());

    csvBtn?.addEventListener('click', () => withBusy(csvBtn, async () => {
      try {
        const fallback = `instatracker-${target?.username || pk}-${list}-${today()}.csv`;
        const fname = await api.downloadRelationsCsv(pk, filters(), fallback);
        toast.success(`Fichier téléchargé : ${fname}`);
      } catch (err) {
        showError(err);
      }
    }));

    await reload();
    bind(page, 'targets', () => {
      const s = ctx.target?.display_scan?.summary;
      if (!s) return;
      RELATION_LISTS.forEach((key) => { if (s[key] !== undefined) tabs.setCount(key, s[key]); });
    });
    return { refresh: reload };
  },
};

// ------------------------------------------------------------- pending list --
async function mountPending(panel, ctx) {
  const st = memory.get('pending') || { q: '', hideAccepted: false };
  memory.set('pending', st);
  let data = null;

  const input = h('input', {
    type: 'search', class: 'input input-search', placeholder: 'Rechercher un pseudo…', 'aria-label': 'Rechercher une demande', value: st.q,
  });
  const chipAccepted = chip({ label: 'Masquer les acceptées', iconName: 'check', pressed: st.hideAccepted, onToggle: (v) => { st.hideAccepted = v; render(); } });
  const info = h('div', { class: 'list-info', 'aria-live': 'polite' });
  const body = h('div', { class: 'list-body' });
  input.addEventListener('input', debounce(() => { st.q = input.value; render(); }, 150));

  function row(item) {
    const acc = item.account || { pk: null, username: item.username, full_name: '', is_private: true, avatar: null };
    const accepted = item.status === 'accepted';
    return userRow(acc, {
      href: item.account ? undefined : null,
      handle: item.account ? undefined : item.username,
      badges: [accepted ? badge('Acceptée', 'success', 'check') : badge('En attente', 'warning', 'hourglass')],
      meta: item.requested_at ? h('span', { class: 'meta-date' }, icon('send', { size: 14 }), `Demandée le ${dateLong(item.requested_at)}`) : null,
      actions: [h('a', {
        class: 'icon-btn', href: instagramUrl(item.username), target: '_blank', rel: 'noopener noreferrer', title: 'Ouvrir sur Instagram', 'aria-label': `Ouvrir @${item.username} sur Instagram`,
      }, icon('external', { size: 18 }))],
      className: accepted ? 'is-accepted' : null,
    });
  }

  function render() {
    if (!data) return;
    const items = [...(data.items || [])].sort((a, b) => (a.status === b.status ? String(b.requested_at).localeCompare(String(a.requested_at)) : a.status === 'pending' ? -1 : 1));
    const pending = items.filter((i) => i.status !== 'accepted').length;
    const accepted = items.length - pending;
    mount(info,
      h('strong', {}, `${num(pending)} ${plural(pending, 'demande en attente', 'demandes en attente')}`),
      accepted ? h('span', { class: 'info-sep', 'aria-hidden': 'true' }, '·') : null,
      accepted ? h('span', {}, `${num(accepted)} ${plural(accepted, 'acceptée depuis', 'acceptées depuis')}`) : null,
      data.import ? h('span', { class: 'info-sep', 'aria-hidden': 'true' }, '·') : null,
      data.import ? h('span', { class: 'muted' }, `export du ${dateSmart(data.import.imported_at)}`) : null,
    );
    const q = fold(st.q.trim());
    const shown = items.filter((i) => (!st.hideAccepted || i.status !== 'accepted') && (!q || fold(i.username).includes(q) || fold(i.account?.full_name).includes(q)));
    if (!items.length) {
      body.replaceChildren(emptyState({ iconName: 'party', tone: 'success', title: 'Aucune demande en attente', text: 'Toutes les demandes que tu as envoyées ont reçu une réponse.' }));
    } else if (!shown.length) {
      body.replaceChildren(emptyState({ size: 'sm', iconName: 'search', tone: 'neutral', title: 'Aucune demande ne correspond', text: '' }));
    } else {
      body.replaceChildren(rowList(shown.map(row), { className: 'list-rows', label: 'Demandes envoyées' }));
    }
  }

  async function load() {
    try {
      data = await api.getPendingRequests();
      if (!ctx.alive()) return;
      if (!data?.import) {
        panel.replaceChildren(emptyState({
          size: 'lg',
          iconName: 'send',
          title: 'Importe ton export Instagram',
          text: "Les demandes d'abonnement restées sans réponse ne sont visibles que dans l'export officiel de tes données Instagram.",
          actions: [button({ label: 'Importer mon export', icon: 'upload', variant: 'primary', href: links.settings('export') })],
        }));
        return;
      }
      render();
    } catch (err) {
      if (ctx.alive()) panel.replaceChildren(errorPanel(err, load));
    }
  }

  panel.append(
    h('div', { class: 'list-toolbar' },
      h('label', { class: 'input-wrap search-field' }, icon('search', { size: 18 }), input)),
    h('div', { class: 'list-chips' }, chipAccepted),
    info,
    body,
  );
  await load();
  return { refresh: load };
}
