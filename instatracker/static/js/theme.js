// Light / dark theme: data-theme on <html> from the `theme` setting
// (auto follows prefers-color-scheme). The last choice is cached locally so
// the first paint already uses the right colours.
const STORAGE_KEY = 'instatracker.theme';
const media = window.matchMedia('(prefers-color-scheme: dark)');
let preference = 'auto';

function resolve(pref) {
  if (pref === 'dark' || pref === 'light') return pref;
  return media.matches ? 'dark' : 'light';
}

export function applyTheme(pref) {
  preference = ['auto', 'light', 'dark'].includes(pref) ? pref : 'auto';
  const root = document.documentElement;
  root.dataset.theme = resolve(preference);
  root.dataset.themePref = preference;
  try { localStorage.setItem(STORAGE_KEY, preference); } catch { /* private mode */ }
}

export function cachedTheme() {
  try { return localStorage.getItem(STORAGE_KEY) || 'auto'; } catch { return 'auto'; }
}

export function themePreference() {
  return preference;
}

export function effectiveTheme() {
  return resolve(preference);
}

media.addEventListener('change', () => {
  if (preference === 'auto') applyTheme('auto');
});
