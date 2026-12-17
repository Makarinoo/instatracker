// #/ and #/p/{pk} — dashboard of a target (docs/SPEC.md §10.6 "Dashboard").
import { h, icon, instagramUrl } from '../h.js';
import * as api from '../api.js';
import { state, bind, patchTargetState, refreshTargets } from '../state.js';
import { links } from '../links.js';
import { num, count, relative, dateSmart, dateShort, nextRun, plural, approxDuration } from '../format.js';
import { listLabel, scanStatus, eventGroupLabel, EVENT_TONES, EVENT_ICONS, reasonInfo } from '../labels.js';
import { avatar } from '../components/avatar.js';
import { badge, button, callout, card, withBusy, segmented } from '../components/controls.js';
import { statCard } from '../components/statCard.js';
import { relationBar } from '../components/relationBar.js';
import { lineChart } from '../components/lineChart.js';
import { emptyState } from '../components/emptyState.js';
import { skDashboard } from '../components/skeleton.js';
import { scanAction, startScanFor } from '../components/scanButton.js';
import { verifiedMark } from '../components/userRow.js';
import { confirmDialog } from '../components/confirm.js';
import { showError, toast } from '../components/toast.js';
import { reconnect } from '../components/shell.js';
import { refreshView } from '../router.js';
import { errorPanel } from './common.js';

const CHANGE_TYPES = [
  ['followers_gained', 'follower_gained'],
  ['followers_lost', 'follower_lost'],
  ['following_added', 'following_added'],
  ['following_removed', 'following_removed'],
  ['username_changed', 'username_changed'],
];
const MAX_PER_GROUP = 6;
const RANGE_DAYS = { '30': 30, '90': 90, all: null };
let chartRange = '90';
const hiddenSeries = new Set();

/** Rough scan duration estimate from the list sizes and the speed preset. */
export function estimateScanSeconds(followers, following, speedKey) {
  const preset = state.speedPresets.find((p) => p.key === speedKey) || { min_delay: 1.2, max_delay: 3.2 };
  const pauses = { prudent: [8, 25], normal: [12, 14], rapide: [20, 7] }[speedKey] || [12, 14];
  const requests = 3 + Math.ceil((followers || 0) / 25) + Math.ceil((following || 0) / 25);
  const avg = (Number(preset.min_delay) + Number(preset.max_delay)) / 2 + 0.4;
  return requests * avg + Math.floor(requests / pauses[0]) * pauses[1];
}

function relationChips(t) {
  if (t.is_me) return null;
  const chip = (value, yes, no) => (value === null || value === undefined
    ? null
    : h('span', { class: ['rel-chip', value ? 'is-yes' : 'is-no'] }, icon(value ? 'check' : 'x', { size: 14, strokeWidth: 2.4 }), value ? yes : no));
  const chips = [chip(t.followed_by_viewer, 'Tu suis ce compte', 'Tu ne suis pas ce compte'), chip(t.follows_viewer, 'Te suit', 'Ne te suit pas')].filter(Boolean);
  return chips.length ? h('div', { class: 'rel-chips' }, chips) : null;
}

function lastScanLine(t, ov) {
  const last = t.last_scan;
  if (!last) return h('p', { class: 'hero-meta' }, icon('clock', { size: 16 }), h('span', {}, 'Aucun scan pour l’instant'));
  const st = scanStatus(last);
  const when = last.finished_at || last.started_at;
  const display = ov.scan;
  return h('p', { class: 'hero-meta' },
    icon('clock', { size: 16 }),
    h('span', {}, `Dernier scan : ${relative(when)}`),
    h('span', { class: 'dot-sep', 'aria-hidden': 'true' }, '·'),
    h('a', { class: ['hero-status', `tone-${st.tone}`], href: links.scan(t.pk, last.id) }, st.label, last.status === 'complete' && !last.suspicious ? ' ✓' : ''),
    display && display.id !== last.id
      ? h('span', { class: 'hero-meta-note' }, ` · listes du ${dateShort(display.finished_at || display.started_at)}`)
      : null);
}

function hero(t, ov) {
  const name = t.full_name || `@${t.username}`;
  // Without any scan, the big "first scan" call to action below is the only button.
  const showAction = Boolean(ov.scan) || (!t.is_me && !t.is_accessible);
  return h('section', { class: 'card hero' },
    h('div', { class: 'hero-main' },
      avatar(t, 72, { ring: true }),
      h('div', { class: 'hero-id' },
        h('h1', { class: 'hero-title' }, h('span', { class: 'truncate' }, name), t.is_verified ? verifiedMark(20) : null),
        h('div', { class: 'hero-sub' },
          t.full_name ? h('span', { class: 'hero-handle' }, `@${t.username}`) : null,
          t.is_me ? badge('Ton compte', 'accent', 'user') : null,
          t.is_private ? badge('Privé', 'neutral', 'lock') : null,
          !t.is_me ? h('a', { class: 'hero-ig', href: instagramUrl(t.username), target: '_blank', rel: 'noopener noreferrer' }, icon('external', { size: 14 }), 'Instagram') : null),
        relationChips(t),
        lastScanLine(t, ov))),
    showAction ? h('div', { class: 'hero-action' },
      scanAction(t.pk, { label: !t.is_me && !t.is_accessible ? 'Réessayer le scan' : 'Scanner maintenant' })) : null);
}

async function confirmScan(scanId, btn) {
  await withBusy(btn, async () => {
    try {
      await api.confirmScan(scanId);
      toast.success('Changements confirmés et enregistrés.');
      await refreshTargets().catch(() => {});
      refreshView();
    } catch (err) {
      showError(err);
    }
  });
}

async function forceScan(scanId, btn) {
  const ok = await confirmDialog({
    title: 'Valider ce scan incomplet ?',
    message: 'Les comptes absents de ce scan seront comptés comme partis. Fais-le seulement si tu es sûr que les listes sont justes.',
    confirmLabel: 'Valider quand même',
    iconName: 'alert',
  });
  if (!ok) return;
  await withBusy(btn, async () => {
    try {
      const scan = await api.forceScan(scanId);
      if (scan?.suspicious) toast.warning('Scan validé, mais il montre beaucoup de départs d’un coup : vérifie ces changements avant de les enregistrer.');
      else toast.success('Scan validé : il sert maintenant de référence.');
      await refreshTargets().catch(() => {});
      refreshView();
    } catch (err) {
      showError(err);
    }
  });
}

function warningCard(w, t) {
  const last = t.last_scan;
  const errorKind = last && last.id === w.scan_id ? last.error_kind : null;
  const rescan = () => {
    const b = button({ label: 'Relancer', icon: 'refresh', size: 'sm' });
    b.addEventListener('click', () => startScanFor(t.pk, b));
    return b;
  };
  switch (w.kind) {
    case 'suspicious': {
      const confirm = button({ label: 'Confirmer', icon: 'check', size: 'sm', variant: 'primary' });
      confirm.addEventListener('click', () => confirmScan(w.scan_id, confirm));
      return callout({
        tone: 'warning',
        title: 'Changements inhabituels à vérifier',
        message: w.message,
        actions: [w.scan_id ? button({ label: 'Voir les changements', icon: 'eye', size: 'sm', href: links.scan(t.pk, w.scan_id) }) : null, w.scan_id ? confirm : null],
      });
    }
    case 'incomplete': {
      const force = button({ label: 'Valider quand même', size: 'sm', variant: 'ghost' });
      force.addEventListener('click', () => forceScan(w.scan_id, force));
      return callout({ tone: 'warning', iconName: 'alertCircle', title: 'Scan incomplet', message: w.message, actions: [rescan(), w.scan_id ? force : null] });
    }
    case 'failed': {
      let action;
      if (errorKind === 'login_required') {
        action = button({ label: 'Se reconnecter', icon: 'login', size: 'sm', variant: 'primary' });
        action.addEventListener('click', () => reconnect('login', action));
      } else if (errorKind === 'checkpoint') {
        action = button({ label: 'Ouvrir Instagram', icon: 'external', size: 'sm', variant: 'primary' });
        action.addEventListener('click', () => reconnect('open', action));
      }
      return callout({ tone: 'danger', title: 'Le dernier scan a échoué', message: w.message, actions: [action, rescan()] });
    }
    case 'private':
      return callout({
        tone: 'warning',
        iconName: 'lock',
        title: 'Profil privé — abonne-toi pour le suivre',
        message: w.message,
        actions: [button({ label: 'Ouvrir sur Instagram', icon: 'external', size: 'sm', href: instagramUrl(t.username), external: true })],
      });
    default:
      return null;
  }
}

function statsRow(ov, t) {
  const c = ov.counts || {};
  const d = ov.deltas || {};
  const isMe = t.is_me;
  const deltaTitle = ov.scan ? 'Par rapport au scan précédent' : undefined;
  const cards = [
    { key: 'followers', label: 'Abonnés', icon: 'users', tone: 'accent', opts: {} },
    { key: 'following', label: 'Abonnements', icon: 'userCheck', tone: 'accent', opts: { neutral: true } },
    { key: 'mutuals', label: 'Mutuels', icon: 'swap', tone: 'success', opts: {} },
    { key: 'not_following_back', label: listLabel('not_following_back', isMe, 'long'), icon: 'userX', tone: 'danger', opts: { invert: true } },
    { key: 'fans', label: listLabel('fans', isMe, 'long'), icon: 'userPlus', tone: 'info', opts: { neutral: true } },
  ];
  // Instagram's counters can exceed what it ever shows in the lists (hidden accounts).
  const expectedOf = { followers: ov.scan?.followers_expected, following: ov.scan?.following_expected };
  return h('div', { class: 'stats-grid' }, cards.map((cd) => {
    const expected = expectedOf[cd.key];
    const hidden = expected != null && c[cd.key] != null ? expected - c[cd.key] : 0;
    return statCard({
      label: cd.label,
      value: c[cd.key],
      delta: ov.deltas ? d[cd.key] ?? 0 : null,
      deltaOptions: { ...cd.opts, title: deltaTitle },
      hint: ov.deltas ? '' : 'Évolution au prochain scan',
      href: links.list(t.pk, cd.key),
      iconName: cd.icon,
      tone: cd.tone,
      note: hidden > 0 ? `sur ${num(expected)} selon Instagram` : undefined,
      noteTitle: hidden > 0 ? hiddenAccountsText(cd.key, hidden, isMe) : undefined,
    });
  }));
}

function hiddenAccountsText(key, hidden, isMe) {
  const what = key === 'followers' ? count(hidden, 'abonné', 'abonnés') : count(hidden, 'abonnement', 'abonnements');
  const who = isMe ? 'ton compte' : 'ce compte';
  return `Instagram compte ${what} de ${who} qu'il ne montre jamais dans la liste, même après plusieurs lectures : `
    + 'en général des comptes qui t\'ont bloqué, que tu as bloqués, ou désactivés. '
    + 'Ils ne faussent pas les changements détectés.';
}

function changeRow(ev, type) {
  const acc = ev.account || { pk: ev.account_pk, username: ev.username };
  const reason = reasonInfo(type, ev.reason);
  const label = type === 'username_changed'
    ? h('span', { class: 'chg-name' }, h('span', { class: 'chg-old' }, `@${ev.old_username}`), icon('arrowRight', { size: 14 }), h('span', {}, `@${ev.username}`))
    : h('span', { class: 'chg-name' }, `@${ev.username || acc.username}`, acc.is_verified ? verifiedMark(14) : null);
  const badges = [
    ev.is_new ? badge('Nouveau', 'accent', null, 'Nouveau depuis ta dernière visite') : null,
    reason ? badge(reason.label, reason.tone, null, reason.title) : null,
  ].filter(Boolean);
  return h('li', { class: 'chg-row' },
    h('a', { class: 'chg-link', href: links.account(acc.pk) },
      avatar(acc, 32),
      h('span', { class: 'chg-main' }, label, badges.length ? h('span', { class: 'chg-badges' }, badges) : null)));
}

function changesCard(ov, t) {
  const lc = ov.last_changes;
  const historyLink = h('a', { class: 'card-link', href: links.history(t.pk, 'events') }, 'Voir l’historique', icon('arrowRight', { size: 16 }));
  if (!lc) {
    return card({
      title: 'Derniers changements',
      iconName: 'sparkles',
      tone: 'accent',
      actions: historyLink,
      children: emptyState({
        size: 'sm',
        iconName: 'refresh',
        title: 'Les changements arrivent au prochain scan',
        text: 'InstaTracker compare chaque scan au précédent : relance un scan dans quelques heures pour voir qui est arrivé et qui est parti.',
      }),
    });
  }
  const groups = CHANGE_TYPES.map(([key, type]) => ({ type, events: lc.events?.[key] || [] })).filter((g) => g.events.length);
  const prevDate = lc.prev_scan_id ? (ov.series || []).find((p) => p.scan_id === lc.prev_scan_id)?.date : null;
  const subtitle = `Détectés ${relative(lc.detected_at)} · comparé au scan ${prevDate ? `du ${dateShort(prevDate)}` : 'précédent'}`;
  if (!groups.length) {
    return card({
      title: 'Derniers changements',
      subtitle: `Scan ${relative(lc.detected_at)}`,
      iconName: 'sparkles',
      tone: 'accent',
      actions: historyLink,
      children: emptyState({ size: 'sm', iconName: 'checkCircle', tone: 'success', title: 'Aucun changement', text: 'Personne n’est arrivé ni parti depuis le scan précédent. Tout est calme 😌' }),
    });
  }
  return card({
    title: 'Derniers changements',
    subtitle,
    iconName: 'sparkles',
    tone: 'accent',
    actions: historyLink,
    className: 'changes-card',
    children: h('div', { class: 'chg-groups' }, groups.map((g) => {
      const tone = EVENT_TONES[g.type];
      const extra = g.events.length - MAX_PER_GROUP;
      return h('div', { class: ['chg-group', `tone-${tone}`] },
        h('div', { class: 'chg-head' },
          h('span', { class: 'chg-icon' }, icon(EVENT_ICONS[g.type], { size: 16 })),
          h('span', { class: 'chg-title' }, eventGroupLabel(g.type, t.is_me)),
          h('span', { class: 'chg-count' }, num(g.events.length))),
        h('ul', { class: 'chg-list' }, g.events.slice(0, MAX_PER_GROUP).map((ev) => changeRow(ev, g.type))),
        extra > 0 ? h('a', { class: 'chg-more', href: links.scan(t.pk, lc.scan_id) }, `+ ${count(extra, 'autre', 'autres')}`) : null);
    })),
  });
}

function relationCard(ov, t) {
  const c = ov.counts || {};
  const total = (c.mutuals || 0) + (c.not_following_back || 0) + (c.fans || 0);
  return card({
    title: 'Qui suit qui ?',
    subtitle: `Sur ${count(total, 'compte lié', 'comptes liés')} à ${t.is_me ? 'toi' : `@${t.username}`}`,
    iconName: 'compare',
    tone: 'accent',
    children: relationBar(c, { pk: t.pk, isMe: t.is_me }),
  });
}

function insightTile({ iconName, tone, title, value, text, href, action }) {
  return h(href ? 'a' : 'div', { class: ['insight', `tone-${tone}`], href },
    h('span', { class: 'insight-icon' }, icon(iconName, { size: 20 })),
    h('span', { class: 'insight-body' },
      h('span', { class: 'insight-title' }, title),
      value !== undefined && value !== null ? h('span', { class: 'insight-value' }, value) : null,
      text ? h('span', { class: 'insight-text' }, text) : null),
    action ? h('span', { class: 'insight-action' }, action) : href ? icon('chevronRight', { size: 18, className: 'insight-go' }) : null);
}

function insightsCard(ov, t) {
  const ins = ov.insights || {};
  const tiles = [];
  const fu = ins.follow_unfollow || 0;
  tiles.push(insightTile({
    iconName: 'repeat',
    tone: fu ? 'warning' : 'neutral',
    title: 'Follow / unfollow',
    value: fu ? num(fu) : null,
    text: fu
      ? `${plural(fu, 'compte a', 'comptes ont')} suivi puis lâché ${t.is_me ? 'ton compte' : `@${t.username}`}`
      : 'Personne n’a joué au follow / unfollow 👌',
    href: links.analyses(t.pk, 'follow-unfollow'),
  }));
  tiles.push(ins.ghosts !== null && ins.ghosts !== undefined
    ? insightTile({
      iconName: 'ghost',
      tone: 'accent',
      title: 'Abonnés fantômes',
      value: num(ins.ghosts),
      text: `${plural(ins.ghosts, 'abonné ne réagit', 'abonnés ne réagissent')} jamais · analyse ${relative(ins.engagement_run_at)}`,
      href: links.analyses(t.pk, 'fantomes'),
    })
    : insightTile({
      iconName: 'ghost',
      tone: 'accent',
      title: 'Abonnés fantômes',
      text: 'Découvre qui ne réagit jamais aux publications.',
      href: links.analyses(t.pk, 'fantomes'),
      action: h('span', { class: 'btn btn-secondary btn-sm' }, 'Lancer l’analyse'),
    }));
  if (t.is_me) {
    const pending = ov.counts?.pending_requests;
    tiles.push(pending !== null && pending !== undefined
      ? insightTile({ iconName: 'send', tone: 'info', title: 'Demandes envoyées', value: num(pending), text: `${plural(pending, 'demande toujours', 'demandes toujours')} en attente`, href: links.list(t.pk, 'pending') })
      : insightTile({ iconName: 'send', tone: 'info', title: 'Demandes envoyées', text: 'Importe ton export Instagram pour voir les demandes restées sans réponse.', href: links.settings('export') }));
    const sch = state.schedule;
    let schText = 'Configure un scan quotidien automatique.';
    let schValue = null;
    if (sch && !sch.supported) schText = 'Disponible uniquement sous Windows.';
    else if (sch?.task?.demo) {
      schValue = sch.settings?.schedule_enabled ? 'Activé' : 'Désactivé';
      schText = 'Mode démo : aucune tâche Windows n’est créée.';
    } else if (sch?.settings?.schedule_enabled) {
      schValue = 'Activé';
      schText = sch.task?.next_run ? `Prochain scan ${nextRun(sch.task.next_run)}` : `Chaque jour vers ${sch.settings.schedule_time}`;
    } else if (sch) {
      schValue = 'Désactivé';
    }
    tiles.push(insightTile({ iconName: 'calendarClock', tone: schValue === 'Activé' ? 'success' : 'neutral', title: 'Scan automatique', value: schValue, text: schText, href: links.settings('scan-auto') }));
  }
  return card({ title: 'En un coup d’œil', iconName: 'sparkles', tone: 'accent', className: 'insights-card', children: h('div', { class: 'insights' }, tiles) });
}

function chartCard(ov, t) {
  const series = [
    { key: 'followers', label: 'Abonnés', color: 'var(--chart-1)' },
    { key: 'following', label: 'Abonnements', color: 'var(--chart-2)' },
  ];
  const all = (ov.series || []).filter((p) => p.date);
  const filtered = () => {
    const days = RANGE_DAYS[chartRange];
    if (!days) return all;
    const from = Date.now() - days * 86400000;
    const pts = all.filter((p) => new Date(p.date).getTime() >= from);
    return pts.length ? pts : all.slice(-1);
  };
  if (all.length < 2) {
    return card({
      title: 'Évolution',
      iconName: 'trendUp',
      tone: 'accent',
      children: emptyState({ size: 'sm', iconName: 'trendUp', title: 'La courbe arrive bientôt', text: 'Il faut au moins deux scans complets pour tracer l’évolution de tes abonnés.' }),
    });
  }
  const chart = lineChart({
    points: filtered(),
    series,
    hidden: new Set(hiddenSeries),
    height: 260,
    ariaLabel: `Évolution des abonnés et abonnements de @${t.username}`,
  });
  const legend = h('div', { class: 'chart-legend' }, series.map((s) => {
    const b = h('button', {
      type: 'button',
      class: 'legend-toggle',
      'aria-pressed': String(!hiddenSeries.has(s.key)),
      title: 'Afficher / masquer cette courbe',
      onClick: () => {
        if (hiddenSeries.has(s.key)) hiddenSeries.delete(s.key);
        else if (hiddenSeries.size < series.length - 1) hiddenSeries.add(s.key);
        legend.querySelectorAll('.legend-toggle').forEach((el, i) => el.setAttribute('aria-pressed', String(!hiddenSeries.has(series[i].key))));
        chart.update({ hidden: new Set(hiddenSeries) });
      },
    }, h('span', { class: 'legend-swatch', style: { background: s.color } }), s.label);
    return b;
  }));
  const range = segmented({
    label: 'Période',
    size: 'sm',
    value: chartRange,
    options: [{ value: '30', label: '30 j' }, { value: '90', label: '90 j' }, { value: 'all', label: 'Tout' }],
    onChange: (v) => { chartRange = v; chart.update({ points: filtered() }); },
  });
  const el = card({
    title: 'Évolution',
    subtitle: `${count(all.length, 'scan complet', 'scans complets')} depuis le ${dateSmart(all[0].date)}`,
    iconName: 'trendUp',
    tone: 'accent',
    actions: range,
    className: 'chart-card',
    children: [legend, chart],
  });
  el.destroyChart = () => chart.destroy();
  return el;
}

function noScanState(t, ov) {
  if (!t.is_me && !t.is_accessible) {
    return emptyState({
      size: 'lg',
      iconName: 'lock',
      tone: 'neutral',
      title: 'Profil privé — abonne-toi pour le suivre',
      text: `Abonne-toi à @${t.username} sur Instagram. Dès que ta demande sera acceptée, relance un scan : InstaTracker pourra lire ses listes.`,
      actions: [
        button({ label: 'Ouvrir sur Instagram', icon: 'external', href: instagramUrl(t.username), external: true }),
      ],
    });
  }
  const sizes = t.followers_count || t.following_count
    ? `Avec ${count(t.followers_count || 0, 'abonné', 'abonnés')} et ${count(t.following_count || 0, 'abonnement', 'abonnements')}, compte ${approxDuration(estimateScanSeconds(t.followers_count, t.following_count, state.settings?.scan_speed || 'normal')).replace('≈ ', 'environ ')}.`
    : 'Compte environ deux minutes.';
  return emptyState({
    size: 'lg',
    iconName: 'sparkles',
    title: t.is_me ? 'Lance ton premier scan pour voir qui te suit (ou pas)' : `Lance le premier scan de @${t.username}`,
    text: `InstaTracker va lire les listes d’abonnés et d’abonnements tranquillement, comme si tu les faisais défiler. ${sizes}`,
    actions: [scanAction(t.pk, { label: t.is_me ? 'Lancer mon premier scan' : 'Lancer le premier scan', compact: false })],
    className: 'first-scan',
  });
}

function scheduleMarkSeen(ov, t, ctx) {
  const hasNew = (ov.insights?.new_events || 0) > 0
    || Object.values(ov.last_changes?.events || {}).some((list) => list.some((e) => e.is_new));
  if (!hasNew) return;
  const timer = setTimeout(async () => {
    if (!ctx.alive()) return;
    try {
      await api.markSeen(t.pk);
      patchTargetState(t.pk, { new_events: 0 });
    } catch { /* not important */ }
  }, 1500);
  ctx.scope.add(() => clearTimeout(timer));
}

export default {
  title: (ctx) => (ctx.isMe ? 'Tableau de bord' : ctx.target ? `@${ctx.target.username}` : 'Tableau de bord'),
  async mount(page, ctx) {
    page.append(skDashboard());
    let chartEl = null;
    let insightsEl = null;
    let lastOv = null;

    function render(ov) {
      chartEl?.destroyChart?.();
      chartEl = null;
      insightsEl = null;
      lastOv = ov;
      const t = ov.target;
      // Without any scan, the big empty state already explains no_scan / private.
      const warnings = (ov.warnings || [])
        .filter((w) => w.kind !== 'no_scan' && !(w.kind === 'private' && !ov.scan))
        .map((w) => warningCard(w, t))
        .filter(Boolean);
      const parts = [hero(t, ov), warnings.length ? h('div', { class: 'warnings' }, warnings) : null];
      if (!ov.scan) {
        parts.push(noScanState(t, ov));
      } else {
        chartEl = chartCard(ov, t);
        insightsEl = insightsCard(ov, t);
        parts.push(
          statsRow(ov, t),
          h('div', { class: 'dash-cols' },
            changesCard(ov, t),
            h('div', { class: 'dash-side' }, relationCard(ov, t), insightsEl)),
          chartEl,
        );
      }
      page.replaceChildren(...parts.filter(Boolean));
      scheduleMarkSeen(ov, t, ctx);
    }

    async function load(initial) {
      try {
        const ov = await api.getOverview(ctx.pk);
        if (!ctx.alive()) return;
        render(ov);
      } catch (err) {
        if (!ctx.alive()) return;
        if (initial) page.replaceChildren(errorPanel(err, () => load(true)));
        else showError(err);
      }
    }

    await load(true);
    // The automatic-scan tile only needs the schedule status, which may arrive after the overview.
    bind(page, 'schedule', () => {
      if (!ctx.isMe || !insightsEl || !lastOv) return;
      const next = insightsCard(lastOv, lastOv.target);
      insightsEl.replaceWith(next);
      insightsEl = next;
    });
    return {
      refresh: () => load(false),
      destroy: () => chartEl?.destroyChart?.(),
    };
  },
};

