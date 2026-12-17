// Hash router (docs/SPEC.md §10.5). Each view module exports
// {title, mount(page, ctx)} and mount() may return {refresh(), destroy()}.
// `#/compte/{pk}` opens the account card over the current view.
import { h, scope } from './h.js';
import { state, emit, mePk, targetByPk } from './state.js';

const ROUTES = [
  { re: /^\/connexion$/, view: 'onboarding', target: false },
  { re: /^\/$/, view: 'dashboard', me: true },
  { re: /^\/p\/([^/]+)$/, view: 'dashboard', keys: ['pk'] },
  { re: /^\/p\/([^/]+)\/listes(?:\/([^/]+))?$/, view: 'lists', keys: ['pk', 'list'] },
  { re: /^\/listes(?:\/([^/]+))?$/, view: 'lists', keys: ['list'], me: true },
  { re: /^\/p\/([^/]+)\/historique$/, view: 'history', keys: ['pk'] },
  { re: /^\/historique$/, view: 'history', me: true },
  { re: /^\/p\/([^/]+)\/scan\/(\d+)$/, view: 'scanDetail', keys: ['pk', 'id'] },
  { re: /^\/p\/([^/]+)\/comparer-scans$/, view: 'compareScans', keys: ['pk'] },
  { re: /^\/p\/([^/]+)\/analyses(?:\/([^/]+))?$/, view: 'analyses', keys: ['pk', 'tab'] },
  { re: /^\/analyses(?:\/([^/]+))?$/, view: 'analyses', keys: ['tab'], me: true },
  { re: /^\/profils$/, view: 'profiles', target: false },
  { re: /^\/comparer$/, view: 'compare', target: false },
  { re: /^\/parametres(?:\/([^/]+))?$/, view: 'settings', keys: ['section'], target: false },
  { re: /^\/compte\/([^/]+)$/, modal: 'account', keys: ['pk'] },
];

let views = {};
let fallbacks = {};
let openAccountModal = null;
let current = null;
let renderToken = 0;
let routeModal = null;
let modalBackable = false;

export function registerViews(map, { renderError, renderNoTarget, accountModal } = {}) {
  views = map;
  fallbacks = { renderError, renderNoTarget };
  openAccountModal = accountModal;
}

export function parseHash(hash = location.hash) {
  let raw = String(hash || '').replace(/^#/, '');
  if (!raw.startsWith('/')) raw = `/${raw}`;
  const qi = raw.indexOf('?');
  let path = qi >= 0 ? raw.slice(0, qi) : raw;
  const query = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
  if (path.length > 1 && path.endsWith('/')) path = path.slice(0, -1);
  for (const r of ROUTES) {
    const m = r.re.exec(path);
    if (!m) continue;
    const params = {};
    (r.keys || []).forEach((k, i) => {
      if (m[i + 1] !== undefined) {
        try { params[k] = decodeURIComponent(m[i + 1]); } catch { params[k] = m[i + 1]; }
      }
    });
    const qs = query.toString();
    return { ...r, path, query, params, key: path + (qs ? `?${qs}` : '') };
  }
  return null;
}

export function currentRoute() {
  return current;
}

export function isModalRoute(hash = location.hash) {
  return Boolean(parseHash(hash)?.modal);
}

export function navigate(hash, { replace = false } = {}) {
  const target = hash.startsWith('#') ? hash : `#${hash}`;
  if (replace) {
    history.replaceState(history.state, '', target);
    handle(parseHash(target), null);
  } else if (location.hash === target) {
    handle(parseHash(target), null);
  } else {
    location.hash = target;
  }
}

/** Update the query of the current view without re-rendering it. */
export function replaceQuery(values) {
  if (!current) return;
  const q = new URLSearchParams(current.query);
  for (const [k, v] of Object.entries(values)) {
    if (v === undefined || v === null || v === '') q.delete(k);
    else q.set(k, String(v));
  }
  const qs = q.toString();
  current.query = q;
  current.key = current.path + (qs ? `?${qs}` : '');
  if (!routeModal) history.replaceState(history.state, '', `#${current.key}`);
}

/** Change the URL of the current view (same view, e.g. a settings anchor) without re-rendering. */
export function replaceRoute(hash) {
  const route = parseHash(hash);
  if (!route || !current || route.view !== current.view) return;
  Object.assign(current, { path: route.path, query: route.query, params: route.params, key: route.key });
  if (!routeModal) history.replaceState(history.state, '', hash.startsWith('#') ? hash : `#${hash}`);
}

/** Re-load the data of the current view (after a job finished, an import...). */
export function refreshView() {
  if (!current) return;
  if (current.controller && typeof current.controller.refresh === 'function') {
    current.controller.refresh();
  } else {
    renderRoute(current, { keepScroll: true });
  }
}

export function startRouter() {
  window.addEventListener('hashchange', (event) => {
    let prev = null;
    try { prev = parseHash(new URL(event.oldURL).hash); } catch { /* ignore */ }
    handle(parseHash(), prev);
  });
  handle(parseHash(), null);
}

async function handle(route, prev) {
  if (!route) {
    navigate('#/', { replace: true });
    return;
  }
  if (route.modal) {
    if (!current) await renderRoute(parseHash('#/'));
    if (!routeModal) modalBackable = Boolean(prev && !prev.modal && current && prev.key === current.key);
    showRouteModal(route.params.pk);
    return;
  }
  closeRouteModal();
  if (current && current.key === route.key) return;
  await renderRoute(route);
}

function showRouteModal(pk) {
  if (!openAccountModal) return;
  if (routeModal) {
    routeModal.load(pk);
    return;
  }
  routeModal = openAccountModal(pk, { onClose: onRouteModalClosed });
}

function onRouteModalClosed() {
  routeModal = null;
  if (isModalRoute()) {
    if (modalBackable) {
      history.back();
    } else {
      history.replaceState(history.state, '', current ? `#${current.key}` : '#/');
    }
  }
  modalBackable = false;
}

function closeRouteModal() {
  if (!routeModal) return;
  const m = routeModal;
  routeModal = null;
  m.close({ silent: true });
}

async function renderRoute(route, { keepScroll = false } = {}) {
  const token = ++renderToken;
  if (current) {
    current.scope.destroy();
    try { current.controller?.destroy?.(); } catch (err) { console.warn(err); }
  }
  const main = document.getElementById('main');
  const pk = route.me ? mePk() : route.params.pk || null;
  const viewScope = scope();
  const page = h('div', { class: ['page', `page-${route.view}`] });
  main.replaceChildren(page);
  current = { ...route, page, scope: viewScope, controller: null, pk };
  document.body.classList.toggle('is-onboarding', route.view === 'onboarding');
  if (route.target !== false && pk) state.currentPk = String(pk);
  state.route = current;
  emit('route', current);
  if (!keepScroll) window.scrollTo(0, 0);

  if (route.target !== false && !pk) {
    document.title = 'InstaTracker';
    fallbacks.renderNoTarget?.(page);
    return;
  }
  const view = views[route.view];
  if (!view) {
    fallbacks.renderError?.(page, new Error(`Vue inconnue : ${route.view}`));
    return;
  }
  const ctx = {
    route,
    params: route.params,
    query: route.query,
    pk: pk ? String(pk) : null,
    get target() { return pk ? targetByPk(pk) : null; },
    get isMe() { return Boolean(pk) && String(pk) === String(mePk()); },
    alive: () => token === renderToken,
    scope: viewScope,
    replaceQuery,
  };
  const title = typeof view.title === 'function' ? view.title(ctx) : view.title;
  document.title = title ? `${title} · InstaTracker` : 'InstaTracker';
  try {
    const controller = await view.mount(page, ctx);
    if (token !== renderToken) {
      controller?.destroy?.();
      return;
    }
    current.controller = controller || null;
  } catch (err) {
    console.error(err);
    if (token === renderToken) fallbacks.renderError?.(page, err, () => renderRoute(route, { keepScroll: true }));
  }
}
