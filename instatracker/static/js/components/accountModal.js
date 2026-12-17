// Account card (docs/SPEC.md §9.7): relationship with me, whitelist / handled
// toggles, personal note (autosave), timeline, old usernames, presence in
// watched profiles, engagement and follow/unfollow badge.
import { h, icon, instagramUrl } from '../h.js';
import * as api from '../api.js';
import { isMePk } from '../state.js';
import { links, openAccount } from '../links.js';
import { dateLong, dateSmart, relative, count } from '../format.js';
import { reasonInfo } from '../labels.js';
import { openModal } from './modal.js';
import { avatar } from './avatar.js';
import { badge, switchToggle, button, callout } from './controls.js';
import { verifiedMark } from './userRow.js';
import { skLine, skCircle, skBlock, skeletonWrap } from './skeleton.js';
import { emptyState } from './emptyState.js';
import { showError, toast } from './toast.js';

const TL_TONES = {
  first_seen: 'neutral',
  export_follower: 'accent',
  export_following: 'accent',
  follower_gained: 'success',
  follower_lost: 'danger',
  following_added: 'success',
  following_removed: 'danger',
  username_changed: 'info',
  pending_request: 'warning',
};
const TL_ICONS = {
  first_seen: 'eye',
  export_follower: 'file',
  export_following: 'file',
  follower_gained: 'userPlus',
  follower_lost: 'userMinus',
  following_added: 'userCheck',
  following_removed: 'userX',
  username_changed: 'at',
  pending_request: 'send',
};
const TIMELINE_STEP = 25;

function section(title, iconName, ...children) {
  return h('section', { class: 'acc-section' },
    h('h3', { class: 'acc-section-title' }, icon(iconName, { size: 16 }), h('span', {}, title)),
    children);
}

function closeButton(entry) {
  return h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Fermer la fiche', title: 'Fermer (Échap)', onClick: () => entry.close() }, icon('x'));
}

function skeletonView(entry) {
  return h('div', { class: 'acc' },
    h('div', { class: 'acc-head' },
      skeletonWrap(h('div', { class: 'sk-hero' }, skCircle(80), h('div', { class: 'sk-hero-text' }, skLine('180px', 22), skLine('140px', 12), skLine('220px', 12)))),
      h('div', { class: 'acc-head-actions' }, closeButton(entry))),
    h('div', { class: 'acc-grid' },
      h('div', { class: 'acc-col' }, skBlock(110, { radius: '12px' }), skBlock(150, { radius: '12px' })),
      h('div', { class: 'acc-col' }, skBlock(270, { radius: '12px' }))));
}

function header(card, entry) {
  const a = card.account;
  const flags = card.flags || {};
  const seen = a.first_seen_at
    ? `Repéré pour la première fois le ${dateLong(a.first_seen_at)}${a.last_seen_at ? ` · vu ${relative(a.last_seen_at)}` : ''}`
    : null;
  return h('div', { class: 'acc-head' },
    avatar(a, 80, { ring: true }),
    h('div', { class: 'acc-id' },
      h('h2', { class: 'acc-username' }, h('span', {}, `@${a.username}`), a.is_verified ? verifiedMark(18) : null),
      a.full_name ? h('p', { class: 'acc-fullname' }, a.full_name) : null,
      h('div', { class: 'acc-badges' },
        isMePk(a.pk) ? badge('Ton compte', 'accent', 'user') : null,
        a.is_private ? badge('Privé', 'neutral', 'lock') : null,
        a.status === 'not_found' ? badge('Introuvable', 'danger', 'alertCircle') : null,
        flags.whitelisted ? badge('Liste blanche', 'warning', 'star') : null,
        flags.handled ? badge('Traité', 'success', 'checkSquare') : null),
      seen ? h('p', { class: 'acc-seen' }, seen) : null),
    h('div', { class: 'acc-head-actions' },
      button({ label: 'Ouvrir sur Instagram', icon: 'external', href: instagramUrl(a.username), external: true, size: 'sm', className: 'acc-ig' }),
      closeButton(entry)));
}

function relationChip(value, yes, no, unknown) {
  if (value === null || value === undefined) return h('span', { class: 'rel-chip is-unknown' }, icon('question', { size: 15 }), unknown);
  return h('span', { class: ['rel-chip', value ? 'is-yes' : 'is-no'] }, icon(value ? 'check' : 'x', { size: 15, strokeWidth: 2.4 }), value ? yes : no);
}

function relationSection(card) {
  const a = card.account;
  const me = card.me;
  if (isMePk(a.pk)) return section('Avec toi', 'user', h('p', { class: 'acc-muted' }, "C'est ton compte Instagram."));
  if (!me) {
    return section('Avec toi', 'user', h('p', { class: 'acc-muted' }, 'Lance un scan de ton compte pour savoir si vous vous suivez.'));
  }
  const facts = [];
  if (me.follower_since) facts.push(['userPlus', `Te suit depuis le ${dateLong(me.follower_since)}`, 'date exacte (export Instagram)']);
  else if (me.follows_me && me.first_seen_follower_at) facts.push(['userPlus', `Te suit depuis au moins le ${dateLong(me.first_seen_follower_at)}`, 'premier scan où ce compte apparaît']);
  if (me.following_since) facts.push(['userCheck', `Tu suis ce compte depuis le ${dateLong(me.following_since)}`, 'date exacte (export Instagram)']);
  else if (me.i_follow && me.first_seen_following_at) facts.push(['userCheck', `Tu suis ce compte depuis au moins le ${dateLong(me.first_seen_following_at)}`, 'premier scan où ce compte apparaît']);
  if (me.pending_request_since) facts.push(['send', `Demande d'abonnement envoyée le ${dateLong(me.pending_request_since)}`, 'toujours en attente']);
  return section('Avec toi', 'user',
    h('div', { class: 'rel-chips' },
      relationChip(me.follows_me, 'Te suit', 'Ne te suit pas', 'Abonnement inconnu'),
      relationChip(me.i_follow, 'Tu suis ce compte', 'Tu ne suis pas ce compte', 'Suivi inconnu')),
    facts.length ? h('ul', { class: 'acc-facts' }, facts.map(([ic, text, hint]) => h('li', {},
      icon(ic, { size: 16 }), h('span', {}, text, h('span', { class: 'acc-fact-hint' }, ` · ${hint}`))))) : null);
}

function flagsSection(card) {
  const a = card.account;
  const flags = { whitelisted: false, handled: false, note: '', ...(card.flags || {}) };
  const status = h('span', { class: 'note-status', 'aria-live': 'polite' });
  let saved = flags.note || '';
  const note = h('textarea', {
    class: 'textarea',
    rows: 3,
    maxLength: 2000,
    placeholder: 'Une note pour toi : qui c’est, pourquoi tu le suis…',
    'aria-label': `Note personnelle sur @${a.username}`,
    value: flags.note || '',
  });
  async function saveNote() {
    const value = note.value.trim();
    if (value === saved) return;
    status.textContent = 'Enregistrement…';
    try {
      const res = await api.setFlags(a.pk, { note: value });
      saved = res?.note ?? value;
      status.textContent = 'Note enregistrée ✓';
      setTimeout(() => { if (status.textContent === 'Note enregistrée ✓') status.textContent = ''; }, 2500);
    } catch (err) {
      status.textContent = '';
      showError(err);
    }
  }
  note.addEventListener('blur', saveNote);
  note.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      saveNote();
    }
  });
  const setFlag = async (flag, value) => {
    try {
      const res = await api.setFlags(a.pk, { [flag]: value });
      if (flag === 'whitelisted') {
        toast.success(value ? `@${a.username} ajouté à ta liste blanche.` : `@${a.username} retiré de ta liste blanche.`, { duration: 3000 });
      }
      return Boolean(res?.[flag] ?? value) === value;
    } catch (err) {
      showError(err);
      return false;
    }
  };
  return section('Tes annotations', 'note',
    switchToggle({
      label: 'Liste blanche',
      hint: 'Il ne sera plus affiché dans « Ne te suivent pas en retour ».',
      checked: flags.whitelisted,
      onChange: (v) => setFlag('whitelisted', v),
    }),
    switchToggle({
      label: 'Traité',
      hint: 'Tu as déjà fait le tri pour ce compte.',
      checked: flags.handled,
      onChange: (v) => setFlag('handled', v),
    }),
    h('div', { class: 'note-field' },
      h('div', { class: 'note-head' }, h('span', { class: 'field-label' }, 'Note perso'), status),
      note,
      h('p', { class: 'field-hint' }, 'Enregistrée automatiquement quand tu quittes le champ.')));
}

function presenceSection(card) {
  const items = card.in_targets || [];
  return section('Présent dans', 'users',
    items.length
      ? h('ul', { class: 'acc-presence' }, items.map((p) => h('li', {},
        h('a', { class: 'acc-presence-link', href: links.dashboard(p.target.pk) },
          avatar(p.target, 28),
          h('span', { class: 'acc-presence-name' }, `@${p.target.username}`),
          p.is_me ? h('span', { class: 'acc-muted' }, ' (toi)') : null),
        h('span', { class: 'acc-presence-chips' },
          p.in_followers ? badge(p.is_me ? "T'abonne" : 'Abonné', 'success') : null,
          p.in_following ? badge(p.is_me ? 'Tu suis ce compte' : 'Abonnement', 'accent') : null,
          !p.in_followers && !p.in_following ? badge('Plus présent', 'neutral') : null))))
      : h('p', { class: 'acc-muted' }, "Il n'apparaît dans aucune des listes que tu suis."));
}

function interactionsSection(card) {
  const e = card.engagement;
  const fu = card.follow_unfollow;
  const lines = [];
  if (e) {
    lines.push(h('p', { class: 'acc-engagement' },
      h('span', { class: 'eng-stat' }, icon('heart', { size: 16 }), count(e.likes || 0, "j'aime", "j'aime")),
      h('span', { class: 'eng-stat' }, icon('comment', { size: 16 }), count(e.comments || 0, 'commentaire', 'commentaires')),
      h('span', { class: 'acc-muted' }, ` sur ${count(e.posts_analyzed || 0, 'publication analysée', 'publications analysées')}${e.run_at ? ` (analyse du ${dateSmart(e.run_at)})` : ''}`)));
  } else {
    lines.push(h('p', { class: 'acc-muted' }, "Pas encore d'analyse des j'aime et commentaires."));
  }
  if (fu && fu.cycle_count) {
    lines.push(h('p', { class: 'acc-fu' },
      fu.cycle_count >= 2 ? badge('Récidiviste', 'danger', 'repeat') : badge('Follow / unfollow', 'warning', 'repeat'),
      h('span', {}, ` ${count(fu.cycle_count, 'fois', 'fois')} : il t’a suivi puis s’est désabonné peu après.`)));
  }
  return section('Interactions', 'heart', lines);
}

function timelineItem(item) {
  const tone = TL_TONES[item.kind] || 'neutral';
  const reason = reasonInfo(item.kind, item.reason);
  const showTarget = item.target && !isMePk(item.target.pk);
  return h('li', { class: ['tl-item', `tone-${tone}`] },
    h('span', { class: 'tl-dot' }, icon(TL_ICONS[item.kind] || 'dot', { size: 14, strokeWidth: 2.2 })),
    h('div', { class: 'tl-body' },
      h('p', { class: 'tl-text' }, item.text),
      h('p', { class: 'tl-meta' },
        h('time', { dateTime: item.date, title: dateLong(item.date) }, dateSmart(item.date)),
        showTarget ? h('a', { class: 'tl-target', href: links.dashboard(item.target.pk) }, `@${item.target.username}`) : null,
        reason ? badge(reason.label, reason.tone, null, reason.title) : null)));
}

function timelineSection(card) {
  const items = card.timeline || [];
  if (!items.length) return section('Chronologie', 'history', h('p', { class: 'acc-muted' }, 'Rien à signaler pour le moment.'));
  const list = h('ol', { class: 'timeline' });
  let shown = 0;
  const more = h('button', { type: 'button', class: 'btn btn-ghost btn-sm tl-more' });
  const showMore = () => {
    const next = items.slice(shown, shown + TIMELINE_STEP);
    list.append(...next.map(timelineItem));
    shown += next.length;
    more.hidden = shown >= items.length;
    more.textContent = `Afficher la suite (${items.length - shown})`;
  };
  more.addEventListener('click', showMore);
  showMore();
  return section('Chronologie', 'history', list, more);
}

function usernamesSection(card) {
  const names = card.usernames || [];
  if (names.length < 2) return null;
  const current = card.account.username;
  const sorted = [...names].sort((x, y) => String(y.last_seen_at).localeCompare(String(x.last_seen_at)));
  return section('Pseudos', 'at',
    h('ul', { class: 'acc-names' }, sorted.map((n) => h('li', {},
      h('span', { class: 'acc-name' }, `@${n.username}`),
      n.username === current ? badge('Actuel', 'info') : null,
      h('span', { class: 'acc-muted' }, n.first_seen_at === n.last_seen_at
        ? `vu le ${dateSmart(n.first_seen_at)}`
        : `du ${dateSmart(n.first_seen_at)} au ${dateSmart(n.last_seen_at)}`)))));
}

function render(card, entry) {
  const a = card.account;
  return h('div', { class: 'acc' },
    header(card, entry),
    a.status === 'not_found'
      ? callout({
        tone: 'warning',
        title: 'Compte introuvable',
        message: `Ce compte a été désactivé, supprimé, ou il t’a bloqué${a.status_checked_at ? ` (vérifié ${relative(a.status_checked_at)})` : ''}.`,
      })
      : null,
    h('div', { class: 'acc-grid' },
      h('div', { class: 'acc-col' }, relationSection(card), flagsSection(card), presenceSection(card), interactionsSection(card)),
      h('div', { class: 'acc-col' }, timelineSection(card), usernamesSection(card))));
}

function errorView(err, entry, retry) {
  return h('div', { class: 'acc' },
    h('div', { class: 'acc-head acc-head-error' }, h('div', {}), h('div', { class: 'acc-head-actions' }, closeButton(entry))),
    emptyState({
      iconName: err?.status === 404 ? 'userX' : 'alertCircle',
      tone: err?.status === 404 ? 'neutral' : 'danger',
      title: err?.status === 404 ? 'Compte inconnu' : 'Impossible de charger cette fiche',
      text: err?.status === 404 ? "InstaTracker n'a jamais vu ce compte dans tes scans." : err?.message,
      actions: err?.status === 404 ? [] : [button({ label: 'Réessayer', icon: 'refresh', onClick: retry })],
    }));
}

/** Opens the account card. Returns {close({silent}), load(pk)}. */
export function openAccountModal(pk, { onClose } = {}) {
  let token = 0;
  let entry = null;
  entry = openModal({ size: 'lg', header: false, className: 'account-modal', ariaLabel: 'Fiche du compte', onClose });

  async function load(nextPk) {
    const my = ++token;
    entry.setContent(skeletonView(entry));
    try {
      const card = await api.getAccount(nextPk);
      if (my !== token) return;
      entry.setContent(render(card, entry));
      entry.dialog.setAttribute('aria-label', `Fiche de @${card.account.username}`);
      entry.dialog.scrollTop = 0;
      entry.body.scrollTop = 0;
    } catch (err) {
      if (my !== token) return;
      entry.setContent(errorView(err, entry, () => load(nextPk)));
    }
  }

  // Links to other accounts inside the card replace the current card.
  entry.dialog.addEventListener('click', (e) => {
    const a = e.target.closest('a[href^="#/compte/"]');
    if (!a) return;
    e.preventDefault();
    openAccount(decodeURIComponent(a.getAttribute('href').slice('#/compte/'.length)));
  });

  load(pk);
  return { close: (opts) => entry.close(opts), load };
}
