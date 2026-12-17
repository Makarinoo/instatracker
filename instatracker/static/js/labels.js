// French wording of the domain: lists, events, reasons, scan states, triggers.
import { h } from './h.js';
import { count } from './format.js';

export const RELATION_LISTS = ['not_following_back', 'fans', 'mutuals', 'followers', 'following'];

const LIST_LABELS = {
  not_following_back: {
    me: { tab: 'Ne te suivent pas', long: 'Ne te suivent pas en retour' },
    target: { tab: 'Ne suivent pas en retour', long: 'Ne suivent pas en retour' },
  },
  fans: {
    me: { tab: 'Tu ne suis pas', long: 'Tu ne suis pas en retour' },
    target: { tab: 'Non suivis en retour', long: 'Non suivis en retour' },
  },
  mutuals: { me: { tab: 'Mutuels', long: 'Mutuels' }, target: { tab: 'Mutuels', long: 'Mutuels' } },
  followers: { me: { tab: 'Abonnés', long: 'Abonnés' }, target: { tab: 'Abonnés', long: 'Abonnés' } },
  following: { me: { tab: 'Abonnements', long: 'Abonnements' }, target: { tab: 'Abonnements', long: 'Abonnements' } },
  pending: { me: { tab: 'Demandes envoyées', long: 'Demandes envoyées' }, target: { tab: 'Demandes envoyées', long: 'Demandes envoyées' } },
};

export function listLabel(list, isMe, variant = 'tab') {
  const entry = LIST_LABELS[list];
  if (!entry) return list;
  return entry[isMe ? 'me' : 'target'][variant];
}

/** Explains a list in one sentence (list headers, tooltips). */
export function listHelp(list, isMe, name) {
  const who = isMe ? 'toi' : name;
  switch (list) {
    case 'not_following_back': return isMe ? "Les comptes que tu suis mais qui ne te suivent pas." : `Les comptes que ${name} suit mais qui ne suivent pas ${name} en retour.`;
    case 'fans': return isMe ? 'Les comptes qui te suivent mais que tu ne suis pas.' : `Les comptes qui suivent ${name} mais que ${name} ne suit pas en retour.`;
    case 'mutuals': return `Les comptes qui suivent ${who} et que ${isMe ? 'tu suis' : `${name} suit`} aussi.`;
    case 'followers': return isMe ? 'Tous les comptes qui te suivent.' : `Tous les comptes qui suivent ${name}.`;
    case 'following': return isMe ? 'Tous les comptes que tu suis.' : `Tous les comptes que ${name} suit.`;
    case 'pending': return "Les demandes d'abonnement envoyées à des comptes privés, d'après ton export Instagram.";
    default: return '';
  }
}

/** Which relationship date a list shows ("abonné depuis…" vs "suivi depuis…"). */
export function listRelation(list) {
  return list === 'following' || list === 'not_following_back' ? 'following' : 'followers';
}

// ------------------------------------------------------------------ events --
export const EVENT_TYPES = ['follower_gained', 'follower_lost', 'following_added', 'following_removed', 'username_changed'];

/** DiffLists keys (scan detail) -> event types. */
export const DIFF_KEYS = {
  followers_gained: 'follower_gained',
  followers_lost: 'follower_lost',
  following_added: 'following_added',
  following_removed: 'following_removed',
  username_changes: 'username_changed',
};

export const EVENT_TONES = {
  follower_gained: 'success',
  follower_lost: 'danger',
  following_added: 'success',
  following_removed: 'danger',
  username_changed: 'info',
};

export const EVENT_ICONS = {
  follower_gained: 'userPlus',
  follower_lost: 'userMinus',
  following_added: 'userCheck',
  following_removed: 'userX',
  username_changed: 'at',
};

/** Group titles ("Derniers changements", scan detail sections). */
export function eventGroupLabel(type, isMe) {
  switch (type) {
    case 'follower_gained': return 'Nouveaux abonnés';
    case 'follower_lost': return 'Abonnés perdus';
    case 'following_added': return isMe ? 'Tu as suivi' : 'Nouveaux abonnements';
    case 'following_removed': return isMe ? 'Tu ne suis plus' : 'Abonnements retirés';
    case 'username_changed': return 'Pseudos changés';
    default: return type;
  }
}

/** Short labels for the filter chips of the events feed. */
export function eventFilterLabel(type) {
  return {
    follower_gained: 'Nouveaux abonnés',
    follower_lost: 'Abonnés perdus',
    following_added: 'Abonnements ajoutés',
    following_removed: 'Abonnements retirés',
    username_changed: 'Pseudos',
  }[type] || type;
}

/** Reason chip info for lost / removed accounts. */
export function reasonInfo(type, reason) {
  if (!reason) return null;
  if (reason === 'not_found') {
    return {
      label: 'Compte introuvable', tone: 'warning', icon: 'alertCircle',
      title: 'Désactivé, supprimé, ou il t’a bloqué.',
    };
  }
  if (reason === 'unchecked') {
    return {
      label: 'Non vérifié', tone: 'neutral', icon: 'question',
      title: "InstaTracker n'a pas vérifié si ce compte existe encore.",
    };
  }
  if (reason === 'unfollowed' && type === 'follower_lost') {
    return { label: 'Désabonnement', tone: 'danger', icon: 'userMinus', title: 'Le compte existe toujours : il a arrêté de suivre.' };
  }
  return null;
}

const strong = (text) => h('strong', { class: 'ev-name' }, text);

/** Sentence describing an event, as DOM nodes. */
export function eventSentence(ev, { isMe, targetName }) {
  const who = strong(`@${ev.username || ev.account?.username || '?'}`);
  const target = targetName ? strong(`@${targetName}`) : strong('ce profil');
  switch (ev.type) {
    case 'follower_gained':
      return isMe ? [who, ' a commencé à te suivre'] : [who, ' a commencé à suivre ', target];
    case 'follower_lost':
      if (ev.reason === 'not_found') return isMe ? [who, ' a disparu de tes abonnés'] : [who, ' a disparu des abonnés de ', target];
      return isMe ? [who, ' ne te suit plus'] : [who, ' ne suit plus ', target];
    case 'following_added':
      return isMe ? ['Tu suis désormais ', who] : [target, ' suit désormais ', who];
    case 'following_removed':
      if (ev.reason === 'not_found') return isMe ? [who, ' a disparu de tes abonnements'] : [who, ' a disparu des abonnements de ', target];
      return isMe ? ['Tu ne suis plus ', who] : [target, ' ne suit plus ', who];
    case 'username_changed':
      return [strong(`@${ev.old_username || '?'}`), ' s’appelle désormais ', strong(`@${ev.username}`)];
    default:
      return [who];
  }
}

// ------------------------------------------------------------------- scans --
export function scanStatus(scan) {
  if (!scan) return { label: 'Aucun scan', tone: 'neutral', icon: 'clock' };
  if (scan.status === 'running') return { label: 'En cours', tone: 'info', icon: 'refresh' };
  if (scan.status === 'complete' && scan.suspicious) return { label: 'À confirmer', tone: 'warning', icon: 'alert' };
  if (scan.status === 'complete') return scan.forced
    ? { label: 'Validé manuellement', tone: 'success', icon: 'checkCircle' }
    : { label: 'Complet', tone: 'success', icon: 'checkCircle' };
  if (scan.status === 'incomplete') return { label: 'Incomplet', tone: 'warning', icon: 'alertCircle' };
  if (scan.status === 'failed') return { label: 'Échec', tone: 'danger', icon: 'alertCircle' };
  if (scan.status === 'cancelled') return { label: 'Annulé', tone: 'neutral', icon: 'stop' };
  return { label: scan.status, tone: 'neutral', icon: 'info' };
}

export function triggerInfo(trigger) {
  if (trigger === 'scheduled') return { label: 'Automatique', icon: 'calendarClock' };
  if (trigger === 'demo') return { label: 'Démo', icon: 'sparkles' };
  return { label: 'Manuel', icon: 'user' };
}

/** "620 abonnés · 540 abonnements" from a scan. */
export function scanCounts(scan) {
  const s = scan?.summary;
  const followers = s?.followers ?? scan?.followers_fetched ?? 0;
  const following = s?.following ?? scan?.following_fetched ?? 0;
  return `${count(followers, 'abonné', 'abonnés')} · ${count(following, 'abonnement', 'abonnements')}`;
}
