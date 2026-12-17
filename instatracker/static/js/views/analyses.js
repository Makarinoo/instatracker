// #/p/{pk}/analyses/{fantomes|fans|follow-unfollow} — ghost followers, top fans,
// follow/unfollow detector.
import { h, icon, debounce } from '../h.js';
import * as api from '../api.js';
import { state, bind, activeJobFor, addJob, isConnected } from '../state.js';
import { links, navigate } from '../links.js';
import { num, count, plural, percent, relative, dateSmart, dateShort, dateLong, daysLabel, approxDuration, fold } from '../format.js';
import { linkTabs } from '../components/tabs.js';
import {
  pageHead, button, badge, card, callout, segmented, switchToggle, withBusy,
} from '../components/controls.js';
import { userRow, accountBadges, igLink, rowList, verifiedMark } from '../components/userRow.js';
import { avatar } from '../components/avatar.js';
import { emptyState } from '../components/emptyState.js';
import { skeletonWrap, skBlock } from '../components/skeleton.js';
import { createJobProgress } from '../components/jobProgress.js';
import { scanAction } from '../components/scanButton.js';
import { showError } from '../components/toast.js';
import { pollSoon } from '../poll.js';
import { errorPanel, targetContext } from './common.js';

const TABS = [
  { key: 'fantomes', label: 'Abonnés fantômes', icon: 'ghost' },
  { key: 'fans', label: 'Top fans', icon: 'trophy' },
  { key: 'follow-unfollow', label: 'Follow / unfollow', icon: 'repeat' },
];
const POST_CHOICES = [6, 12, 24, 36];
const FU_DAYS = [7, 14, 30];
const ROW_STEP = 100;
let includeRecent = false;

function estimateEngagementSeconds(posts) {
  const preset = state.speedPresets.find((p) => p.key === (state.settings?.scan_speed || 'normal')) || { min_delay: 1.2, max_delay: 3.2 };
  const requests = 2 + Math.ceil(posts / 12) + posts * 2.3;
  return requests * ((Number(preset.min_delay) + Number(preset.max_delay)) / 2 + 0.4);
}

function memberMeta(item) {
  if (item.since) return h('span', { class: 'meta-date is-exact', title: 'Date exacte (export Instagram)' }, icon('calendar', { size: 14 }), `Abonné depuis le ${dateLong(item.since)}`);
  if (item.first_seen_at) return h('span', { class: 'meta-date' }, icon('eye', { size: 14 }), `Vu depuis le ${dateSmart(item.first_seen_at)}`);
  return null;
}

/** Progressive list: renders ROW_STEP rows, then a "show more" button. */
function progressiveRows(items, renderRow, label) {
  const list = rowList([], { label });
  const more = button({ label: 'Afficher plus', icon: 'chevronDown', variant: 'ghost', size: 'sm', className: 'section-more' });
  let shown = 0;
  const step = () => {
    const next = items.slice(shown, shown + ROW_STEP);
    list.append(...next.map(renderRow));
    shown += next.length;
    more.hidden = shown >= items.length;
  };
  more.addEventListener('click', step);
  step();
  return h('div', {}, list, more);
}

// ----------------------------------------------------------- engagement --
function engagementControls(pk, ctx, hasBaseline) {
  const t = ctx.target;
  const def = Number(state.settings?.engagement_posts) || 12;
  let posts = POST_CHOICES.includes(def) ? def : 12;
  const estimate = h('span', { class: 'muted' });
  const updateEstimate = () => { estimate.textContent = `Durée estimée ${approxDuration(estimateEngagementSeconds(posts))}`; };
  updateEstimate();
  const go = button({ label: 'Analyser', icon: 'sparkles', variant: 'primary' });
  const sync = () => {
    const running = Boolean(activeJobFor(pk, 'engagement'));
    const noSession = !isConnected();
    go.disabled = running || !hasBaseline || noSession;
    go.title = noSession ? 'Connecte-toi à Instagram pour lancer une analyse.'
      : !hasBaseline ? 'Lance d’abord un scan complet de ce profil.' : running ? 'Analyse en cours…' : '';
  };
  go.addEventListener('click', () => withBusy(go, async () => {
    try {
      const job = await api.startEngagement(pk, posts);
      addJob(job);
      pollSoon();
    } catch (err) {
      showError(err);
    }
  }));
  bind(go, 'jobs', sync);
  bind(go, 'session', sync);
  sync();
  return card({
    className: 'analysis-intro',
    children: [
      h('div', { class: 'analysis-intro-text' },
        h('span', { class: 'analysis-art tone-accent' }, icon('ghost', { size: 28 })),
        h('div', {},
          h('h2', { class: 'card-title' }, 'Qui ne réagit jamais ?'),
          h('p', { class: 'card-sub' }, `Un abonné fantôme n’a laissé aucun j’aime ni commentaire sur les dernières publications ${ctx.isMe ? 'de ton compte' : `de @${t?.username || ''}`}. InstaTracker lit seulement les j’aime et les commentaires, sans rien publier.`))),
      h('div', { class: 'analysis-controls' },
        h('div', { class: 'control-group' },
          h('span', { class: 'field-label' }, 'Publications à analyser'),
          segmented({
            label: 'Nombre de publications à analyser',
            value: posts,
            options: POST_CHOICES.map((n) => ({ value: n, label: String(n) })),
            onChange: (v) => { posts = v; updateEstimate(); },
          })),
        h('div', { class: 'control-go' }, go, estimate)),
      hasBaseline ? null : callout({
        tone: 'info',
        message: 'Lance d’abord un scan complet de ce profil : l’analyse compare les j’aime à la liste des abonnés.',
        actions: [scanAction(pk, { label: 'Lancer un scan', size: 'sm', variant: 'secondary' })],
      }),
    ],
  });
}

function jobSlot(pk) {
  const slot = h('div', { class: 'job-slot' });
  let progress = null;
  const render = () => {
    const job = activeJobFor(pk, 'engagement');
    if (!job) {
      progress = null;
      slot.replaceChildren();
      return;
    }
    if (!progress || progress.jobId !== job.id) {
      progress = createJobProgress(job, { showCancel: true });
      slot.replaceChildren(card({ title: 'Analyse en cours', iconName: 'sparkles', tone: 'accent', className: 'job-card', children: progress.el }));
    } else {
      progress.update(job);
    }
  };
  bind(slot, 'jobs', render);
  render();
  return slot;
}

function postsStrip(posts) {
  if (!posts?.length) return null;
  const okHost = (url) => {
    try { return /(^|\.)(cdninstagram\.com|fbcdn\.net)$/.test(new URL(url).hostname); } catch { return false; }
  };
  return card({
    title: 'Publications analysées',
    subtitle: `${count(posts.length, 'publication', 'publications')}, de la plus récente à la plus ancienne`,
    iconName: 'image',
    tone: 'accent',
    children: h('div', { class: 'posts-strip', role: 'list' }, posts.map((p) => {
      const thumb = p.thumbnail_url && okHost(p.thumbnail_url)
        ? h('img', { src: p.thumbnail_url, alt: '', loading: 'lazy', decoding: 'async', referrerPolicy: 'no-referrer' })
        : null;
      const tile = h(p.url ? 'a' : 'div', {
        class: 'post-tile',
        role: 'listitem',
        href: p.url || undefined,
        target: p.url ? '_blank' : undefined,
        rel: p.url ? 'noopener noreferrer' : undefined,
        title: p.caption || undefined,
      },
      h('span', { class: 'post-thumb' }, thumb || icon('image', { size: 22 })),
      h('span', { class: 'post-date' }, dateShort(p.taken_at)),
      h('span', { class: 'post-stats' },
        h('span', {}, icon('heart', { size: 13 }), num(p.like_count ?? p.likers_fetched)),
        h('span', {}, icon('comment', { size: 13 }), num(p.comment_count ?? p.commenters_fetched))));
      if (thumb) thumb.addEventListener('error', () => thumb.replaceWith(icon('image', { size: 22 })), { once: true });
      return tile;
    })),
  });
}

function ghostsContent(report, ctx) {
  const s = report.stats || {};
  const ghosts = report.ghosts || [];
  const recent = report.recent_followers || [];
  const run = report.run;
  const who = ctx.isMe ? 'de tes abonnés' : `des abonnés de @${ctx.target?.username || ''}`;
  const engaged = s.engaged_followers || 0;
  const total = Math.max(1, (s.followers || 0));
  const seg = (value, tone, label) => (value > 0 ? h('span', { class: ['meter-seg', `tone-${tone}`], style: { flexGrow: String(value) }, title: `${label} : ${num(value)}` }) : null);
  const posts = report.posts || [];
  const oldest = posts.length ? posts[posts.length - 1].taken_at : null;

  const summary = h('section', { class: 'card ghost-summary' },
    h('div', { class: 'ghost-big' },
      h('span', { class: 'ghost-num' }, num(s.ghosts)),
      h('span', { class: 'ghost-label' }, `${plural(s.ghosts, 'fantôme', 'fantômes')} sur ${count(s.followers, 'abonné', 'abonnés')}`)),
    h('p', { class: 'ghost-rate' }, `${percent(s.engagement_rate)} ${who} ont aimé ou commenté au moins une publication.`),
    h('div', { class: 'meter', role: 'img', 'aria-label': `${num(engaged)} ont interagi, ${num(s.ghosts)} fantômes, ${num(s.recent_excluded)} nouveaux abonnés exclus` },
      seg(engaged, 'success', 'Ont interagi'), seg(s.ghosts || 0, 'accent', 'Fantômes'), seg(s.recent_excluded || 0, 'info', 'Nouveaux')),
    h('div', { class: 'meter-legend' },
      h('span', {}, h('i', { class: 'legend-dot tone-success' }), `Ont interagi · ${num(engaged)} (${percent(engaged / total)})`),
      h('span', {}, h('i', { class: 'legend-dot tone-accent' }), `Fantômes · ${num(s.ghosts)}`),
      s.recent_excluded ? h('span', {}, h('i', { class: 'legend-dot tone-info' }), `Nouveaux, exclus · ${num(s.recent_excluded)}`) : null),
    h('p', { class: 'ghost-run' }, icon('clock', { size: 14 }),
      ` Analyse ${relative(run.finished_at || run.started_at)} · ${count(run.posts_analyzed, 'publication', 'publications')}${oldest ? ` depuis le ${dateSmart(oldest)}` : ''}`));

  const search = h('input', { type: 'search', class: 'input input-search', placeholder: 'Rechercher un fantôme…', 'aria-label': 'Rechercher dans les fantômes' });
  const listSlot = h('div', {});
  const renderList = () => {
    const q = fold(search.value.trim());
    const base = includeRecent ? [...ghosts.map((g) => ({ ...g, _recent: false })), ...recent.map((r) => ({ ...r, _recent: true }))] : ghosts;
    const items = q ? base.filter((g) => fold(g.username).includes(q) || fold(g.full_name).includes(q)) : base;
    if (!items.length) {
      listSlot.replaceChildren(emptyState(q
        ? { size: 'sm', iconName: 'search', tone: 'neutral', title: 'Aucun fantôme ne correspond', text: '' }
        : { size: 'md', iconName: 'party', tone: 'success', title: 'Aucun abonné fantôme 🎉', text: 'Tous tes abonnés ont réagi au moins une fois.' }));
      return;
    }
    listSlot.replaceChildren(progressiveRows(items, (g) => userRow(g, {
      badges: [...accountBadges(g), g._recent ? badge('Nouvel abonné', 'info', 'sparkles', 'Abonné après la plus ancienne publication analysée') : null],
      meta: memberMeta(g),
      actions: [igLink(g.username)],
    }), 'Abonnés fantômes'));
  };
  search.addEventListener('input', debounce(renderList, 150));
  renderList();

  const listCard = card({
    title: 'Abonnés fantômes',
    subtitle: 'Ni j’aime ni commentaire sur les publications analysées.',
    iconName: 'ghost',
    tone: 'accent',
    className: 'ghost-list',
    children: [
      h('div', { class: 'list-toolbar' },
        h('label', { class: 'input-wrap search-field' }, icon('search', { size: 18 }), search),
        recent.length ? switchToggle({
          label: `Inclure les nouveaux abonnés (${num(recent.length)})`,
          checked: includeRecent,
          compact: true,
          onChange: (v) => { includeRecent = v; renderList(); },
        }) : null),
      recent.length ? h('p', { class: 'list-help' }, icon('info', { size: 14 }), ` ${count(recent.length, 'abonné récent n’est pas compté', 'abonnés récents ne sont pas comptés')} : ${plural(recent.length, 'il est arrivé', 'ils sont arrivés')} après la plus ancienne publication analysée.`) : null,
      listSlot,
    ],
  });
  return [summary, postsStrip(report.posts), listCard];
}

function scoreBars(item, maxLikes, maxComments) {
  const w = (v, max) => `${max && v ? Math.max(4, (v / max) * 100) : 0}%`;
  return h('div', { class: 'fan-bars' },
    h('div', { class: 'fan-bar is-likes', title: `${num(item.likes)} j’aime` },
      icon('heart', { size: 14 }), h('span', { class: 'fan-track' }, h('span', { class: 'fan-fill', style: { width: w(item.likes, maxLikes) } })), h('span', { class: 'fan-num' }, num(item.likes))),
    h('div', { class: 'fan-bar is-comments', title: `${num(item.comments)} commentaires` },
      icon('comment', { size: 14 }), h('span', { class: 'fan-track' }, h('span', { class: 'fan-fill', style: { width: w(item.comments, maxComments) } })), h('span', { class: 'fan-num' }, num(item.comments))));
}

function fanRow(item, rank, maxLikes, maxComments) {
  return h('div', { class: 'fan-row', role: 'listitem' },
    rank ? h('span', { class: ['fan-rank', rank <= 3 && `is-top${rank}`] }, String(rank)) : null,
    h('a', { class: 'urow-main', href: links.account(item.pk) },
      avatar(item, 40),
      h('span', { class: 'urow-names' },
        h('span', { class: 'urow-handle' }, h('span', { class: 'urow-username' }, `@${item.username}`), item.is_verified ? verifiedMark() : null),
        item.full_name ? h('span', { class: 'urow-name' }, item.full_name) : null)),
    scoreBars(item, maxLikes, maxComments),
    h('span', { class: 'fan-score', title: 'Score = j’aime + 2 × commentaires' }, num(item.score)));
}

function fansContent(report, ctx) {
  const fans = report.top_fans || [];
  const others = report.engaged_non_followers || [];
  const maxL = Math.max(1, ...fans.map((f) => f.likes || 0), ...others.map((f) => f.likes || 0));
  const maxC = Math.max(1, ...fans.map((f) => f.comments || 0), ...others.map((f) => f.comments || 0));
  const n = report.run?.posts_analyzed || 0;
  return [
    card({
      title: 'Top fans',
      subtitle: `${ctx.isMe ? 'Tes abonnés' : 'Ses abonnés'} les plus actifs sur ${n > 1 ? `les ${num(n)} dernières publications` : 'la dernière publication'} · score = j’aime + 2 × commentaires`,
      iconName: 'trophy',
      tone: 'warning',
      className: 'fans-card',
      children: fans.length
        ? h('div', { class: 'fan-list', role: 'list' }, fans.map((f, i) => fanRow(f, i + 1, maxL, maxC)))
        : emptyState({ size: 'sm', iconName: 'heart', tone: 'neutral', title: 'Pas encore de fan', text: 'Aucun abonné n’a réagi aux publications analysées.' }),
    }),
    card({
      title: ctx.isMe ? 'Ils interagissent sans te suivre' : 'Ils interagissent sans le suivre',
      subtitle: 'Des comptes qui aiment ou commentent sans être abonnés.',
      iconName: 'sparkles',
      tone: 'info',
      children: others.length
        ? h('div', { class: 'fan-list', role: 'list' }, others.map((f) => fanRow(f, null, maxL, maxC)))
        : emptyState({ size: 'sm', iconName: 'users', tone: 'neutral', title: 'Personne pour l’instant', text: 'Tous ceux qui réagissent sont déjà abonnés.' }),
    }),
  ];
}

async function mountEngagement(panel, ctx, tab) {
  const pk = ctx.pk;
  const hasBaseline = Boolean(ctx.target?.display_scan?.is_baseline ?? ctx.target?.display_scan);
  const content = h('div', { class: 'analysis-content' }, skeletonWrap(skBlock(160, { radius: '16px' }), skBlock(260, { radius: '16px' })));
  const intro = tab === 'fantomes' ? engagementControls(pk, ctx, hasBaseline) : null;
  panel.replaceChildren(...[intro, jobSlot(pk), content].filter(Boolean));

  // Without any analysis yet: an invitation, hidden while the first analysis runs (its progress is shown above).
  let emptyShown = null;          // null: a report (or an error) is displayed; else whether a job was running
  function renderNoRun() {
    const running = Boolean(activeJobFor(pk, 'engagement'));
    if (emptyShown === running) return;
    emptyShown = running;
    content.replaceChildren(running ? '' : emptyState({
      size: tab === 'fans' ? 'lg' : 'md',
      iconName: tab === 'fans' ? 'trophy' : 'ghost',
      title: tab === 'fans' ? 'Découvre tes plus grands fans' : 'Aucune analyse pour l’instant',
      text: tab === 'fans'
        ? 'Lance l’analyse des j’aime et commentaires pour classer les abonnés les plus actifs.'
        : 'Choisis le nombre de publications puis lance l’analyse : compte une à deux minutes.',
      actions: tab === 'fans' ? [button({ label: 'Lancer l’analyse', icon: 'sparkles', variant: 'primary', href: links.analyses(pk, 'fantomes') })] : [],
    }));
  }

  async function load() {
    try {
      const report = await api.getEngagement(pk);
      if (!ctx.alive()) return;
      if (!report?.run) {
        emptyShown = null;
        renderNoRun();
        return;
      }
      emptyShown = null;
      content.replaceChildren(...(tab === 'fans' ? fansContent(report, ctx) : ghostsContent(report, ctx)).filter(Boolean));
    } catch (err) {
      emptyShown = null;
      if (ctx.alive()) content.replaceChildren(errorPanel(err, load));
    }
  }
  await load();
  bind(content, 'jobs', () => { if (emptyShown !== null) renderNoRun(); });
  return { refresh: load };
}

// ------------------------------------------------------- follow/unfollow --
function cycleView(c) {
  return h('li', { class: 'fu-cycle' },
    h('div', { class: 'fu-steps' },
      h('span', { class: 'fu-point is-in' }, h('span', { class: 'fu-dot' }), h('span', {}, `a suivi le ${dateShort(c.followed_at)}`)),
      h('span', { class: 'fu-point is-out' }, h('span', { class: 'fu-dot' }), h('span', {}, `s’est désabonné le ${dateShort(c.unfollowed_at)}`))),
    h('div', { class: 'fu-side' },
      h('span', { class: 'fu-dur', title: 'Temps entre l’abonnement et le désabonnement' }, daysLabel(c.duration_days)),
      c.source === 'export' ? badge('date exacte', 'neutral', 'calendar', 'Date d’abonnement exacte, tirée de ton export Instagram') : null));
}

function fuCard(item, ctx) {
  const a = item.account || {};
  return h('article', { class: ['fu-card', item.serial && 'is-serial'] },
    h('div', { class: 'fu-head' },
      h('a', { class: 'urow-main', href: links.account(a.pk) },
        avatar(a, 44),
        h('span', { class: 'urow-names' },
          h('span', { class: 'urow-handle' }, h('span', { class: 'urow-username' }, `@${a.username}`), a.is_verified ? verifiedMark() : null),
          a.full_name ? h('span', { class: 'urow-name' }, a.full_name) : null)),
      igLink(a.username)),
    h('div', { class: 'fu-badges' },
      item.serial ? badge('Récidiviste', 'danger', 'repeat') : null,
      item.cycle_count > 1 ? badge(`${item.cycle_count} cycles`, 'neutral') : null,
      item.follows_now ? badge(ctx.isMe ? 'Te suit à nouveau' : 'Le suit à nouveau', 'success', 'userPlus') : null,
      item.followed_by_target ? badge(ctx.isMe ? 'Tu suis ce compte' : 'Suivi en retour', 'accent', 'userCheck') : null,
      ...accountBadges(a)),
    h('ol', { class: 'fu-cycles' }, (item.cycles || []).map(cycleView)));
}

async function mountFollowUnfollow(panel, ctx) {
  const pk = ctx.pk;
  const def = Number(state.settings?.follow_unfollow_days) || 14;
  let days = FU_DAYS.includes(def) ? def : 14;
  const content = h('div', { class: 'analysis-content' });
  const note = h('div', {});
  const controls = card({
    className: 'analysis-intro',
    children: [
      h('div', { class: 'analysis-intro-text' },
        h('span', { class: 'analysis-art tone-warning' }, icon('repeat', { size: 28 })),
        h('div', {},
          h('h2', { class: 'card-title' }, 'Follow / unfollow'),
          h('p', { class: 'card-sub' }, `Les comptes qui ${ctx.isMe ? 't’ont suivi' : `ont suivi @${ctx.target?.username || ''}`} puis se sont désabonnés peu après — souvent pour gagner des abonnés en retour.`))),
      h('div', { class: 'analysis-controls' },
        h('div', { class: 'control-group' },
          h('span', { class: 'field-label' }, 'Désabonnement en moins de'),
          segmented({
            label: 'Fenêtre de détection',
            value: days,
            options: FU_DAYS.map((d) => ({ value: d, label: `${d} jours` })),
            onChange: (v) => { days = v; load(); },
          }))),
      note,
    ],
  });
  panel.replaceChildren(controls, content);

  let token = 0;
  async function load() {
    const my = ++token;
    content.classList.add('is-loading');
    if (!content.childElementCount) content.replaceChildren(skeletonWrap(skBlock(120, { radius: '16px' }), skBlock(120, { radius: '16px' })));
    try {
      const res = await api.getFollowUnfollow(pk, days);
      if (my !== token || !ctx.alive()) return;
      note.replaceChildren(callout({
        tone: 'info',
        message: `${res.note || 'La précision dépend de la fréquence des scans.'} Analyse basée sur ${count(res.scans_count || 0, 'scan', 'scans')}.`,
      }));
      const items = res.items || [];
      if (!items.length) {
        content.replaceChildren(emptyState({
          size: 'md',
          iconName: 'checkCircle',
          tone: 'success',
          title: `Personne n’a joué au follow / unfollow en moins de ${days} jours 👌`,
          text: (res.scans_count || 0) < 3 ? 'Plus tu fais de scans, plus la détection est précise : active le scan automatique quotidien.' : '',
          actions: (res.scans_count || 0) < 3 ? [button({ label: 'Scan automatique', icon: 'calendarClock', href: links.settings('scan-auto') })] : [],
        }));
        return;
      }
      const serial = items.filter((i) => i.serial).length;
      content.replaceChildren(
        h('p', { class: 'section-lead' },
          h('strong', {}, count(items.length, 'compte', 'comptes')),
          ` ${plural(items.length, 'a suivi puis lâché', 'ont suivi puis lâché')} ${ctx.isMe ? 'ton compte' : `@${ctx.target?.username || ''}`} en moins de ${days} jours`,
          serial ? h('span', {}, ' · ', h('strong', { class: 'text-danger' }, `${num(serial)} ${plural(serial, 'récidiviste', 'récidivistes')}`)) : null),
        h('div', { class: 'fu-grid' }, items.map((it) => fuCard(it, ctx))));
    } catch (err) {
      if (my === token && ctx.alive()) content.replaceChildren(errorPanel(err, load));
    } finally {
      if (my === token) content.classList.remove('is-loading');
    }
  }
  await load();
  return { refresh: load };
}

export default {
  title: 'Analyses',
  async mount(page, ctx) {
    const pk = ctx.pk;
    const tab = ctx.params.tab || 'fantomes';
    if (!TABS.some((t) => t.key === tab)) {
      navigate(links.analyses(pk, 'fantomes'), { replace: true });
      return null;
    }
    const panel = h('div', { class: 'analysis-panel' });
    page.append(
      pageHead({ title: 'Analyses', subtitle: 'Fantômes, fans et follow / unfollow : ce que les listes seules ne disent pas.' }),
      h('div', { class: 'list-context' }, targetContext(pk)),
      linkTabs({ items: TABS.map((t) => ({ ...t, href: links.analyses(pk, t.key) })), active: tab, label: 'Analyses' }),
      panel,
    );
    if (tab === 'follow-unfollow') return mountFollowUnfollow(panel, ctx);
    return mountEngagement(panel, ctx, tab);
  },
};
