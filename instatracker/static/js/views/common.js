// Shared bits for views: error panel, "no account" state, target header line.
import { h } from '../h.js';
import { isConnected, targetByPk } from '../state.js';
import { links } from '../links.js';
import { dateSmart } from '../format.js';
import { emptyState } from '../components/emptyState.js';
import { button } from '../components/controls.js';
import { avatar } from '../components/avatar.js';

export function errorPanel(err, retry) {
  const missing = err?.status === 404;
  return emptyState({
    size: 'lg',
    iconName: missing ? 'userX' : err?.kind === 'unreachable' ? 'wifiOff' : 'alertCircle',
    tone: missing ? 'neutral' : 'danger',
    title: missing ? 'Introuvable' : 'Impossible de charger cette page',
    text: missing
      ? (err?.message && err.message !== 'Élément introuvable.' ? err.message : 'Ce profil ou ce scan n’existe plus dans InstaTracker.')
      : err?.message || 'Une erreur est survenue.',
    actions: [
      missing ? null : retry ? button({ label: 'Réessayer', icon: 'refresh', variant: 'primary', onClick: retry }) : null,
      button({ label: 'Tableau de bord', icon: 'dashboard', href: '#/' }),
    ],
  });
}

export function renderNoTarget(page) {
  page.replaceChildren(isConnected()
    ? emptyState({
      size: 'lg',
      iconName: 'user',
      title: 'Ton compte arrive…',
      text: 'InstaTracker prépare ton profil. Recharge la page dans un instant.',
      actions: [button({ label: 'Recharger', icon: 'refresh', onClick: () => location.reload() })],
    })
    : emptyState({
      size: 'lg',
      iconName: 'login',
      title: 'Connecte ton compte Instagram',
      text: 'Pour voir tes abonnés et tes abonnements, connecte d’abord ton compte. Ton mot de passe ne passe jamais par InstaTracker.',
      actions: [button({ label: 'Se connecter', icon: 'login', variant: 'primary', size: 'lg', href: links.onboarding() })],
    }));
}

/** Small "@username · scan du …" context line under page titles. */
export function targetContext(pk, scan) {
  const t = targetByPk(pk);
  if (!t) return null;
  return h('span', { class: 'context-line' },
    avatar(t, 22),
    h('a', { href: links.dashboard(pk), class: 'context-name' }, t.is_me ? 'Ton compte' : `@${t.username}`),
    scan ? h('span', { class: 'context-sep', 'aria-hidden': 'true' }, '·') : null,
    scan ? h('span', {}, `d’après le scan du ${dateSmart(scan.finished_at || scan.started_at)}`) : null);
}

