// #/p/{pk}/historique — scans (compare, confirm, force, delete) and events feed.
import { h, icon, mount } from '../h.js';
import * as api from '../api.js';
import { bind, refreshTargets, activeJobFor } from '../state.js';
import { links, navigate } from '../links.js';
import { count, weekdayDate, time, dateShort, duration, secondsBetween, calendarDays, capitalize } from '../format.js';
import {
  scanStatus, triggerInfo, scanCounts, EVENT_TYPES, EVENT_TONES, EVENT_ICONS, eventFilterLabel, eventSentence, reasonInfo,
} from '../labels.js';
import { buttonTabs, tabPanel } from '../components/tabs.js';
import { pageHead, button, badge, chip, selectEl, withBusy, spinner } from '../components/controls.js';
import { diffPair } from '../components/deltaChip.js';
import { menuButton } from '../components/menu.js';
import { avatar } from '../components/avatar.js';
import { emptyState } from '../components/emptyState.js';
import { skeletonWrap, skBlock, skLine } from '../components/skeleton.js';
import { confirmDialog } from '../components/confirm.js';
import { scanAction } from '../components/scanButton.js';
import { showError, toast } from '../components/toast.js';
import { errorPanel, targetContext } from './common.js';

const EVENT_PAGE = 60;

export async function scanActionConfirm(scan, btn, after) {
  await withBusy(btn, async () => {
    try {
      await api.confirmScan(scan.id);
      toast.success('Changements confirmés et enregistrés.');
      await refreshTargets().catch(() => {});
      after?.();
    } catch (err) { showError(err); }
  });
}

export async function scanActionForce(scan, btn, after) {
  const ok = await confirmDialog({
    title: 'Valider ce scan incomplet ?',
    message: 'Les comptes absents de ce scan seront comptés comme partis. Fais-le seulement si tu es sûr que les listes sont justes.',
    confirmLabel: 'Valider quand même',
    iconName: 'alert',
  });
  if (!ok) return;
  await withBusy(btn, async () => {
    try {
      const forced = await api.forceScan(scan.id);
      if (forced?.suspicious) toast.warning('Scan validé, mais il montre beaucoup de départs d’un coup : vérifie ces changements avant de les enregistrer.');
      else toast.success('Scan validé : il sert maintenant de référence.');
      await refreshTargets().catch(() => {});
      after?.();
    } catch (err) { showError(err); }
  });
}

export async function scanActionDelete(scan, btn, after) {
  const ok = await confirmDialog({
    title: 'Supprimer ce scan ?',
    message: `Le scan du ${weekdayDate(scan.finished_at || scan.started_at, { capital: false })} et ses listes seront supprimés définitivement. Les changements des scans suivants seront recalculés.`,
    confirmLabel: 'Supprimer',
    danger: true,
  });
  if (!ok) return;
  await withBusy(btn, async () => {
    try {
      await api.deleteScan(scan.id);
      toast.success('Scan supprimé.');
      await refreshTargets().catch(() => {});
      after?.();
    } catch (err) { showError(err); }
  });
}

function diffChips(scan) {
  const d = scan.summary?.diff;
  if (!d) {
    if (scan.status === 'complete' && !scan.suspicious && !scan.prev_scan_id) return [badge('Point de départ', 'neutral', 'flag')];
    return [];
  }
  const chips = [
    diffPair(d.followers_gained, d.followers_lost, { one: 'abonné', many: 'abonnés' }),
    diffPair(d.following_added, d.following_removed, { one: 'abonnement', many: 'abonnements' }),
    d.username_changes ? h('span', { class: 'diffpair is-info' }, count(d.username_changes, 'pseudo', 'pseudos')) : null,
  ].filter(Boolean);
  if (!chips.length) chips.push(h('span', { class: 'diffpair is-flat' }, 'Aucun changement'));
  return chips;
}

function scanCard(scan, pk, reload) {
  const st = scanStatus(scan);
  const trig = triggerInfo(scan.trigger);
  const when = scan.finished_at || scan.started_at;
  const took = secondsBetween(scan.started_at, scan.finished_at);
  const items = () => [
    { label: 'Voir le détail', icon: 'eye', href: links.scan(pk, scan.id) },
    scan.suspicious ? { label: 'Confirmer les changements', icon: 'check', onSelect: () => scanActionConfirm(scan, null, reload) } : null,
    scan.status === 'incomplete' ? { label: 'Valider quand même', icon: 'checkCircle', onSelect: () => scanActionForce(scan, null, reload) } : null,
    'separator',
    { label: 'Supprimer ce scan', icon: 'trash', danger: true, disabled: scan.status === 'running', onSelect: () => scanActionDelete(scan, null, reload) },
  ];
  const job = scan.status === 'running' ? activeJobFor(pk, 'scan') : null;
  const hasLists = scan.status === 'complete' || scan.status === 'incomplete';
  return h('article', { class: ['scan-card', `tone-${st.tone}`] },
    h('span', { class: 'scan-card-bar', 'aria-hidden': 'true' }),
    h('div', { class: 'scan-card-main' },
      h('div', { class: 'scan-card-top' },
        h('a', { class: 'scan-card-link', href: links.scan(pk, scan.id) },
          h('span', { class: 'scan-date' }, weekdayDate(when)),
          h('span', { class: 'scan-time' }, ` à ${time(when)}`)),
        badge(st.label, st.tone, st.icon)),
      h('p', { class: 'scan-meta' },
        h('span', { class: 'scan-trigger', title: `Déclenchement : ${trig.label.toLowerCase()}` }, icon(trig.icon, { size: 14 }), trig.label),
        took !== null && hasLists ? h('span', {}, `en ${duration(took)}`) : null,
        hasLists ? h('span', {}, scanCounts(scan)) : null),
      h('div', { class: 'scan-diff' }, scan.status === 'running' && job
        ? h('span', { class: 'diffpair is-info' }, spinner(12), `${Math.round(job.progress?.percent || 0)} %`)
        : diffChips(scan)),
      scan.error ? h('p', { class: 'scan-error' }, icon('info', { size: 14 }), scan.error) : null),
    menuButton({ items, label: `Actions pour le scan du ${dateShort(when)}`, iconName: 'moreVertical', className: 'scan-card-menu' }));
}

function scansPanel(pk, ctx, onCount) {
  const el = h('div', { class: 'history-scans' }, skeletonWrap(skBlock(84, { radius: '16px' }), skBlock(110, { radius: '16px' }), skBlock(110, { radius: '16px' })));
  async function load() {
    try {
      const res = await api.getScans(pk);
      if (!ctx.alive()) return;
      const scans = res?.items || [];
      onCount(scans.length);
      if (!scans.length) {
        el.replaceChildren(emptyState({
          size: 'lg',
          iconName: 'history',
          title: 'Aucun scan pour l’instant',
          text: 'Chaque scan enregistre les listes complètes : tu pourras comparer n’importe quels deux moments.',
          actions: [scanAction(pk, { label: 'Lancer un scan', size: 'md' })],
        }));
        return;
      }
      const comparable = scans.filter((s) => s.status === 'complete' || s.status === 'incomplete');
      mount(el,
        comparable.length >= 2 ? compareBox(pk, comparable) : null,
        h('div', { class: 'scan-list', role: 'list' }, scans.map((s) => h('div', { role: 'listitem' }, scanCard(s, pk, load)))),
      );
    } catch (err) {
      if (ctx.alive()) el.replaceChildren(errorPanel(err, load));
    }
  }
  load();
  el.reload = load;
  return el;
}

function compareBox(pk, scans) {
  const label = (s) => `${dateShort(s.finished_at || s.started_at)} · ${time(s.finished_at || s.started_at)} — ${scanStatus(s).label}`;
  const options = scans.map((s) => ({ value: s.id, label: label(s) }));
  const baselines = scans.filter((s) => s.is_baseline);
  const b = baselines[0] || scans[0];
  const a = baselines[1] || scans[1];
  const selA = selectEl({ options, value: a.id, label: 'Scan de départ' });
  const selB = selectEl({ options, value: b.id, label: 'Scan d’arrivée' });
  const go = button({ label: 'Comparer', icon: 'compare', variant: 'primary' });
  go.addEventListener('click', () => {
    if (selA.value === selB.value) {
      toast.info('Choisis deux scans différents.');
      return;
    }
    const [x, y] = [Number(selA.value), Number(selB.value)].sort((m, n) => m - n);
    navigate(links.compareScans(pk, x, y));
  });
  return h('section', { class: 'card compare-box' },
    h('div', { class: 'compare-box-text' },
      h('h2', { class: 'card-title' }, 'Comparer deux scans'),
      h('p', { class: 'card-sub' }, 'Vois exactement qui est arrivé et qui est parti entre deux dates.')),
    h('div', { class: 'compare-box-form' },
      h('label', { class: 'compact-field' }, h('span', {}, 'Du'), selA),
      h('label', { class: 'compact-field' }, h('span', {}, 'au'), selB),
      go));
}

function dayLabel(iso) {
  const days = calendarDays(iso);
  if (days === 0) return "Aujourd'hui";
  if (days === -1) return 'Hier';
  return capitalize(weekdayDate(iso, { capital: false }));
}

function eventRow(ev, ctx) {
  const tone = EVENT_TONES[ev.type];
  const reason = reasonInfo(ev.type, ev.reason);
  const t = ctx.target;
  return h('li', { class: ['ev-row', `tone-${tone}`] },
    h('span', { class: 'ev-icon' }, icon(EVENT_ICONS[ev.type], { size: 16 })),
    h('a', { class: 'ev-main', href: links.account(ev.account?.pk) },
      avatar(ev.account || { username: ev.username }, 32),
      h('span', { class: 'ev-text' }, eventSentence(ev, { isMe: ctx.isMe, targetName: t?.username }))),
    h('span', { class: 'ev-side' },
      ev.is_new ? badge('Nouveau', 'accent', null, 'Nouveau depuis ta dernière visite') : null,
      reason ? badge(reason.label, reason.tone, null, reason.title) : null,
      h('time', { class: 'ev-time', dateTime: ev.detected_at, title: weekdayDate(ev.detected_at) }, time(ev.detected_at))));
}

function eventsPanel(pk, ctx) {
  const selected = new Set();
  let nextBefore = null;
  let token = 0;
  let lastDay = null;
  const feed = h('div', { class: 'ev-feed' });
  const more = button({ label: 'Charger plus', icon: 'chevronDown', variant: 'secondary', className: 'ev-more' });
  more.hidden = true;
  const chipAll = chip({ label: 'Tous', pressed: true, onToggle: () => { selected.clear(); syncChips(); load(true); } });
  const chips = EVENT_TYPES.map((type) => {
    const c = chip({
      label: eventFilterLabel(type),
      iconName: EVENT_ICONS[type],
      tone: EVENT_TONES[type],
      pressed: false,
      onToggle: (v) => { if (v) selected.add(type); else selected.delete(type); syncChips(); load(true); },
    });
    c.dataset.type = type;
    return c;
  });
  function syncChips() {
    chipAll.setPressed(selected.size === 0);
    chips.forEach((c) => c.setPressed(selected.has(c.dataset.type)));
  }

  function append(items) {
    let group = feed.lastElementChild?.querySelector('ul');
    for (const ev of items) {
      const day = (ev.detected_at || '').slice(0, 10);
      const localDay = new Date(ev.detected_at).toDateString();
      if (localDay !== lastDay || !group) {
        lastDay = localDay;
        group = h('ul', { class: 'ev-list' });
        feed.append(h('section', { class: 'ev-day', 'data-day': day },
          h('h3', { class: 'ev-day-title' }, dayLabel(ev.detected_at)),
          group));
      }
      group.append(eventRow(ev, ctx));
    }
  }

  async function load(reset) {
    const my = ++token;
    if (reset) {
      nextBefore = null;
      lastDay = null;
      feed.replaceChildren(skeletonWrap(skLine('140px', 14), skBlock(56, { radius: '12px' }), skBlock(56, { radius: '12px' }), skBlock(56, { radius: '12px' })));
    }
    try {
      const res = await api.getEvents(pk, { types: [...selected], limit: EVENT_PAGE, beforeId: reset ? undefined : nextBefore });
      if (my !== token || !ctx.alive()) return;
      if (reset) feed.replaceChildren();
      const items = res?.items || [];
      nextBefore = res?.next_before_id ?? null;
      if (reset && !items.length) {
        feed.replaceChildren(emptyState({
          size: 'md',
          iconName: 'inbox',
          tone: 'neutral',
          title: selected.size ? 'Aucun événement de ce type' : 'Aucun événement pour l’instant',
          text: selected.size ? 'Essaie un autre filtre.' : 'Les arrivées, départs et changements de pseudo apparaîtront ici après ton deuxième scan complet.',
        }));
      } else {
        append(items);
      }
      more.hidden = !nextBefore;
    } catch (err) {
      if (my === token && ctx.alive()) {
        if (reset) feed.replaceChildren(errorPanel(err, () => load(true)));
        else showError(err);
      }
    }
  }
  more.addEventListener('click', () => withBusy(more, () => load(false)));
  load(true);
  const el = h('div', { class: 'history-events' },
    h('div', { class: 'list-chips ev-filters', role: 'group', 'aria-label': 'Filtrer par type' }, chipAll, chips),
    feed,
    h('div', { class: 'ev-more-wrap' }, more));
  el.reload = () => load(true);
  return el;
}

export default {
  title: 'Historique',
  async mount(page, ctx) {
    const pk = ctx.pk;
    let tab = ctx.query.get('tab') === 'evenements' ? 'events' : 'scans';
    const panels = {};
    const tabs = buttonTabs({
      label: 'Historique',
      active: tab,
      items: [
        { key: 'scans', label: 'Scans', icon: 'history' },
        { key: 'events', label: 'Événements', icon: 'sparkles' },
      ],
      onChange: (key) => {
        tab = key;
        ctx.replaceQuery({ tab: key === 'events' ? 'evenements' : null });
        show();
      },
    });
    const panel = tabPanel(tabs, []);
    page.append(
      pageHead({ title: 'Historique', subtitle: 'Tous les scans, et tout ce qui a changé entre eux.' }),
      h('div', { class: 'list-context' }, targetContext(pk)),
      tabs,
      panel,
    );
    function show() {
      if (!panels[tab]) {
        panels[tab] = tab === 'events'
          ? eventsPanel(pk, ctx)
          : scansPanel(pk, ctx, (n) => tabs.setCount('scans', n));
      }
      panel.setAttribute('aria-labelledby', tabs.labelledBy());
      panel.replaceChildren(panels[tab]);
    }
    show();
    bind(page, 'targets', () => {
      const ctxEl = page.querySelector('.list-context');
      if (ctxEl) ctxEl.replaceChildren(targetContext(pk) || '');
    });
    return {
      refresh: () => { Object.values(panels).forEach((p) => p.reload?.()); },
    };
  },
};

