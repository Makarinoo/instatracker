// Topbar target switcher: my account + watched profiles. Switching keeps the
// current kind of view (dashboard, lists, history, analyses) when possible.
import { h, icon } from '../h.js';
import { state, on, meTarget, targetByPk, watchedTargets, isMePk } from '../state.js';
import { links, navigate } from '../links.js';
import { num } from '../format.js';
import { avatar } from './avatar.js';
import { openMenu, closePopover, popoverIsOpenFor } from './menu.js';

export function routeForTarget(pk) {
  const r = state.route;
  switch (r?.view) {
    case 'lists': {
      const list = r.params.list && !(r.params.list === 'pending' && !isMePk(pk)) ? r.params.list : 'not_following_back';
      return links.list(pk, list);
    }
    case 'history':
    case 'scanDetail':
    case 'compareScans':
      return links.history(pk);
    case 'analyses':
      return links.analyses(pk, r.params.tab || 'fantomes');
    default:
      return links.dashboard(pk);
  }
}

function itemContent(t) {
  const followers = t.display_scan?.summary?.followers ?? t.followers_count;
  return [
    avatar(t, 32),
    h('span', { class: 'switch-item-text' },
      h('span', { class: 'switch-item-name' }, `@${t.username}`),
      h('span', { class: 'switch-item-sub' },
        t.is_me ? 'Ton compte' : !t.is_accessible ? 'Profil privé' : followers !== null && followers !== undefined ? `${num(followers)} abonnés` : 'Jamais scanné')),
    !t.is_accessible ? icon('lock', { size: 16, className: 'switch-item-lock' }) : null,
    t.new_events ? h('span', { class: 'nav-badge', title: 'Nouveaux changements' }, num(t.new_events)) : null,
  ];
}

export function targetSwitcher() {
  const btn = h('button', {
    type: 'button',
    class: 'switcher',
    'aria-haspopup': 'menu',
    'aria-expanded': 'false',
    onClick: () => toggle(),
  });

  function render() {
    const t = targetByPk(state.currentPk) || meTarget();
    btn.replaceChildren(
      t ? avatar(t, 30) : h('span', { class: 'switcher-placeholder' }, icon('user', { size: 18 })),
      h('span', { class: 'switcher-text' },
        h('span', { class: 'switcher-label' }, t ? (t.is_me ? 'Ton compte' : 'Profil surveillé') : 'Profil'),
        h('span', { class: 'switcher-name' }, t ? `@${t.username}` : 'Aucun compte')),
      icon('chevronDown', { size: 16, className: 'switcher-chevron' }),
    );
    btn.disabled = !state.targets.length;
    btn.setAttribute('aria-label', t ? `Profil affiché : @${t.username}. Changer de profil` : 'Changer de profil');
  }

  function toggle() {
    if (popoverIsOpenFor(btn)) {
      closePopover();
      return;
    }
    const me = meTarget();
    const watched = watchedTargets();
    const choose = (pk) => navigate(routeForTarget(pk));
    const items = [];
    if (me) {
      items.push({ heading: 'Ton compte' });
      items.push({ content: itemContent(me), checked: me.pk === state.currentPk, onSelect: () => choose(me.pk) });
    }
    if (watched.length) {
      items.push({ heading: 'Profils surveillés' });
      watched.forEach((t) => items.push({ content: itemContent(t), checked: t.pk === state.currentPk, onSelect: () => choose(t.pk) }));
    }
    items.push('separator');
    items.push({ label: watched.length ? 'Gérer les profils surveillés' : 'Surveiller un autre profil', icon: watched.length ? 'users' : 'plus', href: links.profiles() });
    openMenu(btn, items, { align: 'start', className: 'switcher-menu', label: 'Choisir un profil' });
  }

  on('targets', render);
  on('route', render);
  render();
  return btn;
}
