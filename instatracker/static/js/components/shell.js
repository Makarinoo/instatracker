// App shell: sidebar (icons only < 1100 px), bottom tab bar (< 700 px) and
// the banners (server unreachable, session expired, security check, login).
import { h, icon } from '../h.js';
import * as api from '../api.js';
import { state, on, isConnected, isDemo, targetByPk, mePk } from '../state.js';
import { links, navigate } from '../links.js';
import { num } from '../format.js';
import { startLogin } from '../login.js';
import { avatar } from './avatar.js';
import { spinner, withBusy } from './controls.js';
import { openMenu } from './menu.js';
import { showError, toast } from './toast.js';

const NAV = [
  { key: 'dashboard', label: 'Tableau de bord', short: 'Accueil', icon: 'dashboard', views: ['dashboard'], href: (pk) => links.dashboard(pk) },
  { key: 'lists', label: 'Listes', short: 'Listes', icon: 'list', views: ['lists'], href: (pk) => (pk ? links.list(pk, state.lastList || 'not_following_back') : '#/') },
  { key: 'history', label: 'Historique', short: 'Historique', icon: 'history', views: ['history', 'scanDetail', 'compareScans'], href: (pk) => (pk ? links.history(pk) : '#/'), badge: true },
  { key: 'analyses', label: 'Analyses', short: 'Analyses', icon: 'analyses', views: ['analyses'], href: (pk) => (pk ? links.analyses(pk, 'fantomes') : '#/') },
  { key: 'profiles', label: 'Profils surveillés', short: 'Profils', icon: 'users', views: ['profiles'], href: () => links.profiles() },
  { key: 'compare', label: 'Comparer', short: 'Comparer', icon: 'compare', views: ['compare'], href: () => links.compare() },
  { key: 'settings', label: 'Paramètres', short: 'Réglages', icon: 'settings', views: ['settings'], href: () => links.settings() },
];

function contextPk() {
  // A watched profile may have been removed meanwhile: fall back to my account.
  const pk = state.currentPk;
  if (pk && (!state.targetsLoaded || targetByPk(pk))) return pk;
  return mePk();
}

function isActive(item) {
  return item.views.includes(state.route?.view);
}

function newEventsBadge() {
  const t = targetByPk(contextPk());
  return t && t.new_events ? t.new_events : 0;
}

// ------------------------------------------------------------------ login --
export async function reconnect(mode = 'login', btn = null) {
  const run = async () => {
    try {
      const login = await startLogin(mode);
      if (login?.state === 'success') toast.success(mode === 'open' ? 'Session Instagram mise à jour.' : 'Te revoilà connecté !');
      else if (login?.state === 'cancelled') toast.info('Fenêtre fermée : connexion annulée.');
      else if (login?.state === 'timeout') toast.warning('La fenêtre est restée ouverte trop longtemps. Réessaie quand tu veux.');
      else if (login?.state === 'error') toast.error(login.message || 'La connexion a échoué.');
      return login;
    } catch (err) {
      showError(err);
      return null;
    }
  };
  return btn ? withBusy(btn, run) : run();
}

// ---------------------------------------------------------------- sidebar --
export function initSidebar(root) {
  const nav = h('nav', { class: 'nav', 'aria-label': 'Navigation principale' });
  const foot = h('div', { class: 'sidebar-foot' });
  root.append(
    h('a', { class: 'brand', href: '#/', 'aria-label': 'InstaTracker — tableau de bord' },
      h('img', { class: 'brand-logo', src: '/static/img/logo.svg', alt: '', width: 32, height: 32 }),
      h('span', { class: 'brand-name' }, 'InstaTracker')),
    nav,
    foot,
  );

  function renderNav() {
    const pk = contextPk();
    const badge = newEventsBadge();
    nav.replaceChildren(...NAV.map((item) => {
      const active = isActive(item);
      return h('a', {
        class: ['nav-item', active && 'is-active'],
        href: item.href(pk),
        'aria-current': active ? 'page' : undefined,
        title: item.label,
      },
      icon(item.icon, { size: 20 }),
      h('span', { class: 'nav-label' }, item.label),
      item.badge && badge ? h('span', { class: 'nav-badge', title: `${num(badge)} nouveaux changements` }, num(badge)) : null);
    }));
  }

  function renderFoot() {
    const s = state.session;
    if (isConnected() && s?.user) {
      const problem = state.sessionProblem;
      foot.replaceChildren(h('a', { class: 'account-chip', href: links.settings('compte'), title: 'Compte Instagram' },
        h('span', { class: 'account-chip-avatar' }, avatar(s.user, 34), h('span', { class: ['status-dot', problem ? 'is-bad' : 'is-ok'] })),
        h('span', { class: 'account-chip-text' },
          h('span', { class: 'account-chip-name' }, `@${s.user.username}`),
          h('span', { class: 'account-chip-sub' }, problem ? 'Session expirée' : isDemo() ? 'Compte de démo' : 'Connecté'))));
    } else {
      foot.replaceChildren(h('a', { class: 'btn btn-primary btn-block sidebar-login', href: links.onboarding(), title: 'Se connecter' },
        icon('login', { size: 18 }), h('span', { class: 'btn-label' }, 'Se connecter')));
    }
  }

  const render = () => { renderNav(); renderFoot(); };
  on('route', render);
  on('targets', renderNav);
  on('session', renderFoot);
  on('sessionProblem', renderFoot);
  render();
}

// ---------------------------------------------------------------- tab bar --
export function initTabbar(root) {
  const MAIN = NAV.slice(0, 4);
  const MORE = NAV.slice(4);
  function render() {
    const pk = contextPk();
    const badge = newEventsBadge();
    const moreActive = MORE.some(isActive);
    const moreBtn = h('button', {
      type: 'button',
      class: ['tabbar-item', moreActive && 'is-active'],
      'aria-haspopup': 'menu',
      'aria-expanded': 'false',
      onClick: () => openMenu(moreBtn, [
        ...MORE.map((item) => ({ label: item.label, icon: item.icon, href: item.href(pk), checked: isActive(item) })),
        'separator',
        isConnected()
          ? { label: `@${state.session?.user?.username || ''}`, icon: 'user', href: links.settings('compte') }
          : { label: 'Se connecter', icon: 'login', href: links.onboarding() },
      ], { align: 'end', label: 'Plus' }),
    }, icon('moreCircle', { size: 22 }), h('span', { class: 'tabbar-label' }, 'Plus'));
    root.replaceChildren(...MAIN.map((item) => {
      const active = isActive(item);
      return h('a', { class: ['tabbar-item', active && 'is-active'], href: item.href(pk), 'aria-current': active ? 'page' : undefined },
        h('span', { class: 'tabbar-icon' }, icon(item.icon, { size: 22 }), item.badge && badge ? h('span', { class: 'tabbar-dot', 'aria-label': `${badge} nouveaux` }) : null),
        h('span', { class: 'tabbar-label' }, item.short));
    }), moreBtn);
  }
  on('route', render);
  on('targets', render);
  on('session', render);
  render();
}

// ---------------------------------------------------------------- banners --
function banner(tone, iconNode, text, actions = []) {
  return h('div', { class: ['banner', `banner-${tone}`], role: tone === 'danger' ? 'alert' : 'status' },
    h('span', { class: 'banner-icon' }, iconNode),
    h('p', { class: 'banner-text' }, text),
    actions.length ? h('div', { class: 'banner-actions' }, actions) : null);
}

export function initBanners(root) {
  function render() {
    const items = [];
    if (!state.reachable) {
      const retry = h('button', {
        type: 'button',
        class: 'btn btn-sm banner-btn',
        onClick: () => withBusy(retry, async () => { try { await api.getHealth(); } catch { /* still down */ } }),
      }, 'Réessayer');
      items.push(banner('danger', icon('wifiOff'), `InstaTracker ne répond plus — relance ${isDemo() ? 'demo.bat' : 'start.bat'}.`, [retry]));
    } else {
      const onboarding = state.route?.view === 'onboarding';
      if (state.login?.state === 'running' && !onboarding) {
        items.push(banner('info', spinner(18),
          state.login.mode === 'open'
            ? 'Une fenêtre Instagram est ouverte : fais la vérification demandée, puis ferme-la.'
            : 'Une fenêtre Instagram est ouverte : connecte-toi normalement, elle se fermera toute seule.'));
      } else if (state.sessionProblem === 'login_required') {
        const btn = h('button', { type: 'button', class: 'btn btn-sm banner-btn', onClick: () => reconnect('login', btn) }, icon('login', { size: 16 }), 'Se reconnecter');
        items.push(banner('warning', icon('key'), 'Ta session Instagram a expiré. Reconnecte-toi pour relancer les scans.', [btn]));
      } else if (state.sessionProblem === 'checkpoint') {
        const btn = h('button', { type: 'button', class: 'btn btn-sm banner-btn', onClick: () => reconnect('open', btn) }, icon('external', { size: 16 }), 'Ouvrir Instagram');
        items.push(banner('warning', icon('shield'), 'Instagram demande une vérification de sécurité. Valide-la dans Instagram puis relance le scan.', [btn]));
      } else if (state.session && !isConnected() && !onboarding && state.targets.length) {
        items.push(banner('neutral', icon('info'), "Tu n'es pas connecté à Instagram : tu consultes tes données enregistrées.", [
          h('a', { class: 'btn btn-sm banner-btn', href: links.onboarding() }, 'Se connecter'),
        ]));
      }
    }
    root.replaceChildren(...items);
    document.body.classList.toggle('has-banner', items.length > 0);
  }
  ['reachability', 'sessionProblem', 'login', 'session', 'route', 'targets'].forEach((evt) => on(evt, render));
  render();
}

export { navigate };
