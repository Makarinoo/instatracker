// Route builders (docs/SPEC.md §10.5) and navigation shortcuts.
import { mePk } from './state.js';
import { navigate, isModalRoute } from './router.js';

const enc = encodeURIComponent;

export const links = {
  onboarding: () => '#/connexion',
  dashboard: (pk) => (!pk || String(pk) === String(mePk()) ? '#/' : `#/p/${enc(pk)}`),
  list: (pk, list = 'not_following_back') => (pk ? `#/p/${enc(pk)}/listes/${list}` : `#/listes/${list}`),
  history: (pk, tab) => `${pk ? `#/p/${enc(pk)}/historique` : '#/historique'}${tab === 'events' ? '?tab=evenements' : ''}`,
  scan: (pk, id) => `#/p/${enc(pk)}/scan/${enc(id)}`,
  compareScans: (pk, a, b) => {
    const q = new URLSearchParams();
    if (a) q.set('a', a);
    if (b) q.set('b', b);
    const s = q.toString();
    return `#/p/${enc(pk)}/comparer-scans${s ? `?${s}` : ''}`;
  },
  analyses: (pk, tab = 'fantomes') => (pk ? `#/p/${enc(pk)}/analyses/${tab}` : `#/analyses/${tab}`),
  profiles: () => '#/profils',
  compare: (a, b) => {
    const q = new URLSearchParams();
    if (a) q.set('a', a);
    if (b) q.set('b', b);
    const s = q.toString();
    return `#/comparer${s ? `?${s}` : ''}`;
  },
  settings: (section) => (section ? `#/parametres/${section}` : '#/parametres'),
  account: (pk) => `#/compte/${enc(pk)}`,
};

/** Open the account card; switching card inside the modal replaces the history entry. */
export function openAccount(pk) {
  navigate(links.account(pk), { replace: isModalRoute() });
}

export { navigate };
