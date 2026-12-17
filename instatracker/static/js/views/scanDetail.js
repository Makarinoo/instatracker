// #/p/{pk}/scan/{id} — one scan and its changes; #/p/{pk}/comparer-scans — any two scans.
import { h, icon } from '../h.js';
import * as api from '../api.js';
import { links, navigate } from '../links.js';
import { num, count, weekdayDate, time, dateShort, duration, secondsBetween } from '../format.js';
import {
  scanStatus, triggerInfo, eventGroupLabel, EVENT_TONES, EVENT_ICONS, DIFF_KEYS, reasonInfo,
} from '../labels.js';
import { pageHead, button, badge, card, callout, selectEl } from '../components/controls.js';
import { deltaChip } from '../components/deltaChip.js';
import { userRow, accountBadges, igLink, rowList } from '../components/userRow.js';
import { emptyState } from '../components/emptyState.js';
import { skeletonWrap, skBlock } from '../components/skeleton.js';
import { scanAction } from '../components/scanButton.js';
import { errorPanel, targetContext } from './common.js';
import { scanActionConfirm, scanActionForce, scanActionDelete } from './history.js';

const SECTION_KEYS = ['followers_gained', 'followers_lost', 'following_added', 'following_removed', 'username_changes'];
const STEP = 30;

function diffRow(item, type) {
  const reason = reasonInfo(type, item.reason);
  if (type === 'username_changed') {
    return userRow(item, {
      handle: `${item.old_username || item.username_then} → @${item.username}`,
      badges: accountBadges(item),
      actions: [igLink(item.username)],
    });
  }
  const then = item.username_then || item.username;
  const renamed = then !== item.username;
  return userRow(item, {
    handle: then,
    subtitle: renamed ? `aujourd’hui @${item.username}` : item.full_name,
    badges: [...accountBadges(item), reason ? badge(reason.label, reason.tone, reason.icon, reason.title) : null],
    actions: [igLink(item.username)],
  });
}

function diffSection(key, items, isMe) {
  const type = DIFF_KEYS[key];
  const list = rowList([], { label: eventGroupLabel(type, isMe) });
  let shown = 0;
  const more = button({ label: '', icon: 'chevronDown', variant: 'ghost', size: 'sm', className: 'section-more' });
  const showMore = () => {
    const next = items.slice(shown, shown + STEP);
    list.append(...next.map((it) => diffRow(it, type)));
    shown += next.length;
    more.hidden = shown >= items.length;
    const lbl = more.querySelector('.btn-label') || h('span', { class: 'btn-label' });
    lbl.textContent = `Afficher ${count(Math.min(STEP, items.length - shown), 'compte de plus', 'comptes de plus')} (${num(items.length - shown)} restants)`;
    if (!lbl.isConnected) more.append(lbl);
  };
  more.addEventListener('click', showMore);
  showMore();
  return card({
    title: eventGroupLabel(type, isMe),
    iconName: EVENT_ICONS[type],
    tone: EVENT_TONES[type],
    actions: h('span', { class: ['count-pill', `tone-${EVENT_TONES[type]}`] }, num(items.length)),
    className: ['diff-card', `tone-${EVENT_TONES[type]}`],
    children: [list, more],
  });
}

export function diffSections(diff, isMe) {
  const parts = SECTION_KEYS.map((key) => [key, diff?.[key] || []]).filter(([, items]) => items.length);
  if (!parts.length) {
    return emptyState({ iconName: 'checkCircle', tone: 'success', title: 'Aucun changement', text: 'Les deux listes sont identiques entre ces deux scans.' });
  }
  return h('div', { class: 'diff-sections' }, parts.map(([key, items]) => diffSection(key, items, isMe)));
}

function statLine(label, value, prevValue, opts = {}) {
  const delta = prevValue === null || prevValue === undefined || value === null || value === undefined ? null : value - prevValue;
  return h('div', { class: 'mini-stat' },
    h('span', { class: 'mini-stat-label' }, label),
    h('span', { class: 'mini-stat-value' }, num(value)),
    delta !== null ? deltaChip(delta, { size: 'sm', ...opts }) : null);
}

function countsOf(scan) {
  const s = scan?.summary || {};
  return {
    followers: s.followers ?? scan?.followers_fetched,
    following: s.following ?? scan?.following_fetched,
    mutuals: s.mutuals,
    not_following_back: s.not_following_back,
  };
}

function statsBlock(scan, prev, isMe) {
  const c = countsOf(scan);
  const p = prev ? countsOf(prev) : {};
  return h('div', { class: 'mini-stats' },
    statLine('Abonnés', c.followers, p.followers),
    statLine('Abonnements', c.following, p.following, { neutral: true }),
    c.mutuals !== undefined ? statLine('Mutuels', c.mutuals, p.mutuals) : null,
    c.not_following_back !== undefined ? statLine(isMe ? 'Ne te suivent pas' : 'Ne suivent pas en retour', c.not_following_back, p.not_following_back, { invert: true }) : null);
}

function fetchedLine(scan) {
  const part = (fetched, expected, one, many, complete) => {
    const txt = expected !== null && expected !== undefined ? `${num(fetched)} / ${num(expected)} ${many}` : count(fetched, one, many);
    return h('span', { class: ['fetched', complete ? 'is-ok' : 'is-ko'] }, icon(complete ? 'check' : 'alertCircle', { size: 14 }), txt);
  };
  return h('p', { class: 'scan-fetched' },
    h('span', { class: 'muted' }, 'Lus : '),
    part(scan.followers_fetched, scan.followers_expected, 'abonné', 'abonnés', scan.followers_complete),
    part(scan.following_fetched, scan.following_expected, 'abonnement', 'abonnements', scan.following_complete));
}

function stateCallout(scan, pk, reload, afterDelete) {
  const del = button({ label: 'Supprimer ce scan', icon: 'trash', variant: 'danger-ghost', size: 'sm' });
  del.addEventListener('click', () => scanActionDelete(scan, del, afterDelete));
  if (scan.suspicious) {
    const ok = button({ label: 'Confirmer ces changements', icon: 'check', variant: 'primary', size: 'sm' });
    ok.addEventListener('click', () => scanActionConfirm(scan, ok, reload));
    const d = scan.summary?.diff || {};
    const losses = [];
    if (d.followers_lost) losses.push(`−${num(d.followers_lost)} abonnés`);
    if (d.following_removed) losses.push(`−${num(d.following_removed)} abonnements`);
    return callout({
      tone: 'warning',
      title: 'Changements inhabituels : vérifie avant d’enregistrer',
      message: `Ce scan montre beaucoup plus de départs que d’habitude${losses.length ? ` (${losses.join(', ')})` : ''}. Ça arrive quand Instagram renvoie une liste tronquée. Si les changements ci-dessous te semblent réels, confirme-les ; sinon supprime ce scan et relance-en un.`,
      actions: [ok, del],
    });
  }
  if (scan.status === 'incomplete') {
    const force = button({ label: 'Valider quand même', icon: 'checkCircle', variant: 'secondary', size: 'sm' });
    force.addEventListener('click', () => scanActionForce(scan, force, reload));
    return callout({
      tone: 'warning',
      iconName: 'alertCircle',
      title: 'Scan incomplet',
      message: `${scan.error ? `${scan.error} ` : ''}Ses listes ne servent pas à détecter les désabonnements, pour ne jamais t’annoncer de faux départs. Relance un scan, ou valide celui-ci si tu sais que les listes sont justes.`,
      actions: [scanAction(pk, { label: 'Relancer un scan', size: 'sm', variant: 'primary' }), force, del],
    });
  }
  if (scan.status === 'failed') {
    return callout({ tone: 'danger', title: 'Ce scan a échoué', message: scan.error || 'Une erreur est survenue pendant le scan.', actions: [scanAction(pk, { label: 'Relancer un scan', size: 'sm', variant: 'primary' }), del] });
  }
  if (scan.status === 'cancelled') {
    return callout({ tone: 'neutral', iconName: 'stop', title: 'Scan annulé', message: 'Ce scan a été interrompu avant la fin : il n’a rien enregistré.', actions: [del] });
  }
  return null;
}

function headerCard(scan, prev, target, pk, isMe) {
  const st = scanStatus(scan);
  const trig = triggerInfo(scan.trigger);
  const when = scan.finished_at || scan.started_at;
  const took = secondsBetween(scan.started_at, scan.finished_at);
  // A failed / cancelled scan stored no lists: no counters to show (the callout below explains why).
  const hasLists = scan.status === 'complete' || scan.status === 'incomplete';
  return h('section', { class: 'card scan-head' },
    h('div', { class: 'scan-head-top' },
      h('div', {},
        h('h1', { class: 'page-title' }, `Scan du ${weekdayDate(when, { capital: false })}`),
        h('p', { class: 'scan-head-meta' },
          h('span', {}, icon('clock', { size: 14 }), ` ${time(scan.started_at)}${took !== null ? ` · ${duration(took)}` : ''}`),
          h('span', {}, icon(trig.icon, { size: 14 }), ` ${trig.label}`),
          prev
            ? h('a', { href: links.scan(pk, prev.id) }, icon('arrowLeft', { size: 14 }), ` comparé au scan du ${dateShort(prev.finished_at || prev.started_at)}`)
            : hasLists
              ? h('span', {}, icon('flag', { size: 14 }), scan.status === 'complete' ? ' premier scan de référence' : ' pas de scan de référence')
              : null)),
      badge(st.label, st.tone, st.icon)),
    hasLists ? statsBlock(scan, prev, isMe) : null,
    hasLists && (scan.status !== 'complete' || scan.forced) ? fetchedLine(scan) : null);
}

export const scanDetailView = {
  title: 'Détail du scan',
  async mount(page, ctx) {
    const pk = ctx.pk;
    const id = ctx.params.id;
    const back = { href: links.history(pk), label: 'Historique' };
    page.append(skeletonWrap(skBlock(150, { radius: '16px' }), skBlock(220, { radius: '16px' })));

    async function load() {
      try {
        const data = await api.getScan(id);
        if (!ctx.alive()) return;
        const { scan, prev, diff } = data;
        const isMe = ctx.isMe;
        const afterDelete = () => navigate(links.history(pk));
        const parts = [
          h('a', { class: 'back-link', href: back.href }, icon('arrowLeft', { size: 16 }), h('span', {}, back.label)),
          h('div', { class: 'list-context' }, targetContext(pk)),
          headerCard(scan, prev, data.target, pk, isMe),
          stateCallout(scan, pk, load, afterDelete),
        ];
        if (diff) {
          parts.push(h('h2', { class: 'section-title' }, scan.suspicious ? 'Ce que la confirmation enregistrera' : 'Ce qui a changé'), diffSections(diff, isMe));
        } else if (scan.status === 'complete') {
          parts.push(emptyState({
            iconName: 'flag',
            tone: 'accent',
            title: 'Premier scan de référence',
            text: 'Ce scan sert de point de départ : les prochains scans lui seront comparés pour détecter les arrivées et les départs.',
            actions: [button({ label: 'Voir les listes', icon: 'list', href: links.list(pk, 'not_following_back') })],
          }));
        }
        if (scan.status === 'complete' && !scan.suspicious) {
          const del = button({ label: 'Supprimer ce scan', icon: 'trash', variant: 'danger-ghost', size: 'sm' });
          del.addEventListener('click', () => scanActionDelete(scan, del, afterDelete));
          parts.push(h('div', { class: 'page-foot-actions' }, del));
        }
        page.replaceChildren(...parts.filter(Boolean));
      } catch (err) {
        if (ctx.alive()) page.replaceChildren(errorPanel(err, load));
      }
    }
    await load();
    return { refresh: load };
  },
};

export const compareScansView = {
  title: 'Comparer deux scans',
  async mount(page, ctx) {
    const pk = ctx.pk;
    page.append(skeletonWrap(skBlock(120, { radius: '16px' }), skBlock(220, { radius: '16px' })));
    let scans = [];
    try {
      scans = (await api.getScans(pk))?.items || [];
    } catch (err) {
      if (ctx.alive()) page.replaceChildren(errorPanel(err));
      return null;
    }
    if (!ctx.alive()) return null;
    const usable = scans.filter((s) => s.status === 'complete' || s.status === 'incomplete');
    let a = Number(ctx.query.get('a')) || null;
    let b = Number(ctx.query.get('b')) || null;
    if (!a || !b) {
      const base = usable.filter((s) => s.is_baseline);
      b = b || (base[0] || usable[0])?.id || null;
      a = a || (base[1] || usable[1])?.id || null;
    }
    const head = pageHead({
      title: 'Comparer deux scans',
      subtitle: 'Qui est arrivé, qui est parti, entre deux dates de ton choix.',
      back: { href: links.history(pk), label: 'Historique' },
    });
    const result = h('div', { class: 'compare-result' });
    if (usable.length < 2) {
      page.replaceChildren(head, emptyState({
        iconName: 'history',
        title: 'Il faut au moins deux scans',
        text: 'Lance un autre scan plus tard pour pouvoir comparer deux moments.',
        actions: [scanAction(pk, { label: 'Lancer un scan', size: 'md' })],
      }));
      return null;
    }
    const label = (s) => `${dateShort(s.finished_at || s.started_at)} · ${time(s.finished_at || s.started_at)} — ${scanStatus(s).label}`;
    const options = usable.map((s) => ({ value: s.id, label: label(s) }));
    const selA = selectEl({ options, value: a, label: 'Scan de départ', onChange: (v) => { a = Number(v); load(); } });
    const selB = selectEl({ options, value: b, label: 'Scan d’arrivée', onChange: (v) => { b = Number(v); load(); } });
    const swap = button({ icon: 'swap', variant: 'ghost', ariaLabel: 'Inverser les deux scans', title: 'Inverser' });
    swap.addEventListener('click', () => {
      [a, b] = [b, a];
      selA.value = String(a);
      selB.value = String(b);
      load();
    });
    page.replaceChildren(head,
      h('div', { class: 'list-context' }, targetContext(pk)),
      h('section', { class: 'card compare-box' },
        h('div', { class: 'compare-box-form is-wide' },
          h('label', { class: 'compact-field' }, h('span', {}, 'Du'), selA),
          swap,
          h('label', { class: 'compact-field' }, h('span', {}, 'au'), selB))),
      result);

    let token = 0;
    async function load() {
      ctx.replaceQuery({ a, b });
      if (a === b) {
        result.replaceChildren(callout({ tone: 'info', message: 'Choisis deux scans différents pour les comparer.' }));
        return;
      }
      const my = ++token;
      result.classList.add('is-loading');
      try {
        const data = await api.compareScans(pk, a, b);
        if (my !== token || !ctx.alive()) return;
        const older = data.a;
        const newer = data.b;
        result.replaceChildren(
          h('section', { class: 'card compare-summary' },
            h('p', { class: 'compare-period' },
              h('strong', {}, weekdayDate(older.finished_at || older.started_at)),
              icon('arrowRight', { size: 16 }),
              h('strong', {}, weekdayDate(newer.finished_at || newer.started_at))),
            statsBlock(newer, older, ctx.isMe)),
          h('h2', { class: 'section-title' }, 'Ce qui a changé'),
          diffSections(data.diff, ctx.isMe));
      } catch (err) {
        if (my === token && ctx.alive()) {
          result.replaceChildren(errorPanel(err, load));
        }
      } finally {
        if (my === token) result.classList.remove('is-loading');
      }
    }
    await load();
    return { refresh: load };
  },
};

