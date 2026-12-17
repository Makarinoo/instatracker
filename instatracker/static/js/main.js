// Bootstrap: theme, shell, session check, router, job polling, shortcuts.
import { h, isTypingTarget, sleep } from './h.js';
import * as api from './api.js';
import {
  state, emit, on, refreshSession, refreshTargets, refreshSettings, refreshImport, refreshSchedule, isDemo,
} from './state.js';
import { applyTheme, cachedTheme } from './theme.js';
import { registerViews, startRouter, refreshView, parseHash } from './router.js';
import { startPolling } from './poll.js';
import { watchLogin } from './login.js';
import { initSidebar, initTabbar, initBanners } from './components/shell.js';
import { initTopbar } from './components/topbar.js';
import { openAccountModal } from './components/accountModal.js';
import { hasOpenModal } from './components/modal.js';
import { closePopover } from './components/menu.js';
import { toast } from './components/toast.js';
import { emptyState } from './components/emptyState.js';
import { errorPanel, renderNoTarget } from './views/common.js';
import onboarding from './views/onboarding.js';
import dashboard from './views/dashboard.js';
import lists from './views/lists.js';
import historyView from './views/history.js';
import { scanDetailView, compareScansView } from './views/scanDetail.js';
import analyses from './views/analyses.js';
import profiles from './views/profiles.js';
import compare from './views/compare.js';
import settings from './views/settings.js';

applyTheme(cachedTheme());

function renderShell() {
  initSidebar(document.getElementById('sidebar'));
  initTabbar(document.getElementById('tabbar'));
  initBanners(document.getElementById('banners'));
  return initTopbar(document.getElementById('topbar'));
}

function installShortcuts(topbar) {
  // Popovers belong to the page they were opened from.
  on('route', () => closePopover());
  document.addEventListener('keydown', (e) => {
    if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && !isTypingTarget(document.activeElement) && !hasOpenModal()) {
      e.preventDefault();
      topbar.focusSearch();
    }
  });
  document.querySelector('.skip-link')?.addEventListener('click', (e) => {
    e.preventDefault();
    document.getElementById('main')?.focus();
  });
}

function bootScreen(text, failed = false) {
  const main = document.getElementById('main');
  main.replaceChildren(failed
    ? emptyState({
      size: 'lg',
      iconName: 'wifiOff',
      tone: 'danger',
      title: 'InstaTracker ne répond pas',
      text: 'Le serveur local ne répond pas. Relance start.bat (ou demo.bat) ; cette page se reconnectera toute seule.',
    })
    : h('div', { class: 'boot' }, h('img', { src: '/static/img/logo.svg', alt: '', width: 48, height: 48 }), h('p', {}, text)));
}

async function loadSession() {
  for (;;) {
    try {
      const [session, health] = await Promise.all([refreshSession(), api.getHealth().catch(() => null)]);
      state.health = health;
      return session;
    } catch {
      state.reachable = false;
      emit('reachability', false);
      bootScreen('', true);
      await sleep(3000);
    }
  }
}

function watchReachability() {
  api.onReachability(async (ok) => {
    const wasDown = !state.reachable;
    state.reachable = ok;
    emit('reachability', ok);
    if (ok && wasDown && !state.stopped) {
      toast.success('InstaTracker répond de nouveau.', { duration: 3000 });
      await Promise.allSettled([refreshSession(), refreshTargets()]);
      refreshView();
    }
  });
  // While the server is down, probe /api/health every 3 s.
  setInterval(() => {
    if (!state.reachable && !state.stopped) api.getHealth().catch(() => {});
  }, 3000);
}

async function boot() {
  const topbar = renderShell();
  installShortcuts(topbar);
  bootScreen('Chargement…');
  watchReachability();
  const session = await loadSession();
  // The schedule status asks Windows' Task Scheduler (PowerShell, 1-3 s): never block the first paint on it.
  refreshSchedule().catch(() => {});
  await Promise.allSettled([refreshTargets(), refreshSettings(), refreshImport()]);
  if (state.settings?.theme) applyTheme(state.settings.theme);

  registerViews({
    onboarding,
    dashboard,
    lists,
    history: historyView,
    scanDetail: scanDetailView,
    compareScans: compareScansView,
    analyses,
    profiles,
    compare,
    settings,
  }, {
    renderError: (page, err, retry) => page.replaceChildren(errorPanel(err, retry)),
    renderNoTarget,
    accountModal: openAccountModal,
  });

  const route = parseHash();
  if (!session?.connected && route?.view !== 'onboarding' && route?.view !== 'settings') {
    history.replaceState(null, '', '#/connexion');
  }
  if (session?.login?.state === 'running') watchLogin();
  startRouter();
  startPolling();
  document.documentElement.classList.add('is-ready');
  if (isDemo()) document.documentElement.dataset.demo = 'true';
}

boot().catch((err) => {
  console.error(err);
  bootScreen('', true);
});
