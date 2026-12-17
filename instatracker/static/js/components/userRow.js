// Account row (avatar, @username, name, badges, meta, actions) + row actions.
import { h, icon, instagramUrl } from '../h.js';
import * as api from '../api.js';
import { links } from '../links.js';
import { avatar } from './avatar.js';
import { badge } from './controls.js';
import { showError, toast } from './toast.js';

export function verifiedMark(size = 15) {
  return icon('verified', { size, className: 'verified', label: 'Compte vérifié' });
}

/** Standard badges: privé, nouveau, introuvable. */
export function accountBadges(acc, { isNew = false, showPrivate = true } = {}) {
  return [
    showPrivate && acc.is_private ? badge('Privé', 'neutral', 'lock') : null,
    isNew ? badge('Nouveau', 'success', 'sparkles') : null,
    acc.status === 'not_found' ? badge('Introuvable', 'danger', 'alertCircle', 'Compte désactivé, supprimé, ou il t’a bloqué') : null,
  ].filter(Boolean);
}

/**
 * userRow(account, {meta, badges, actions, href, size, subtitle, extra, handle, className})
 * The avatar + names block is a link to the account card (href: null to disable).
 */
export function userRow(acc, opts = {}) {
  const {
    meta, badges = [], actions = [], href, size = 40, subtitle, extra, handle, className, leading,
  } = opts;
  const link = href === null ? null : href || links.account(acc.pk);
  const name = subtitle !== undefined ? subtitle : acc.full_name;
  const main = h(link ? 'a' : 'div', { class: 'urow-main', href: link || undefined },
    avatar(acc, size),
    h('span', { class: 'urow-names' },
      h('span', { class: 'urow-handle' },
        h('span', { class: 'urow-username' }, `@${handle || acc.username}`),
        acc.is_verified ? verifiedMark() : null),
      name ? h('span', { class: 'urow-name' }, name) : null));
  const acts = actions.filter(Boolean);
  const bdg = badges.filter(Boolean);
  return h('div', { class: ['urow', acc.status === 'not_found' && 'is-gone', className], role: 'listitem' },
    leading || null,
    main,
    bdg.length ? h('div', { class: 'urow-badges' }, bdg) : null,
    meta ? h('div', { class: 'urow-meta' }, meta) : null,
    extra || null,
    acts.length ? h('div', { class: 'urow-actions' }, acts) : null);
}

export function igLink(username, { size = 18, label } = {}) {
  return h('a', {
    class: 'icon-btn',
    href: instagramUrl(username),
    target: '_blank',
    rel: 'noopener noreferrer',
    'aria-label': label || `Ouvrir @${username} sur Instagram`,
    title: 'Ouvrir sur Instagram',
  }, icon('external', { size }));
}

/**
 * Star (liste blanche) or check (traité) toggle. flag: 'whitelisted' | 'handled'.
 * onChange(newValue, flags) is called after the server saved it.
 */
export function flagToggle(acc, flag, { value, onChange, size = 18 } = {}) {
  const conf = flag === 'whitelisted'
    ? { on: 'Retirer de la liste blanche', off: 'Ajouter à la liste blanche', icon: 'star', cls: 'is-star' }
    : { on: 'Marquer comme non traité', off: 'Marquer comme traité', icon: 'checkSquare', cls: 'is-check' };
  let current = Boolean(value ?? acc[flag]);
  const btn = h('button', { type: 'button', class: ['icon-btn', 'flag-toggle', conf.cls] }, icon(conf.icon, { size }));
  const sync = () => {
    btn.setAttribute('aria-pressed', String(current));
    btn.setAttribute('aria-label', `${current ? conf.on : conf.off} : @${acc.username}`);
    btn.title = current ? conf.on : conf.off;
  };
  sync();
  let pending = false;
  btn.addEventListener('click', async (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (pending) return;
    pending = true;
    const next = !current;
    current = next;
    sync();
    try {
      const flags = await api.setFlags(acc.pk, { [flag]: next });
      current = Boolean(flags?.[flag] ?? next);
      acc[flag] = current;
      sync();
      onChange?.(current, flags);
      if (flag === 'whitelisted') {
        toast.success(current ? `@${acc.username} est dans ta liste blanche.` : `@${acc.username} n'est plus dans ta liste blanche.`, { duration: 3000 });
      }
    } catch (err) {
      current = !next;
      sync();
      showError(err);
    } finally {
      pending = false;
    }
  });
  btn.setValue = (v) => { current = Boolean(v); sync(); };
  return btn;
}

/** Wraps rows in a list container. */
export function rowList(rows, { className, label } = {}) {
  return h('div', { class: ['rows', className], role: 'list', 'aria-label': label }, rows);
}
