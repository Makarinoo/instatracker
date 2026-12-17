// Shared application state + a tiny event bus.
// Events: 'session', 'targets', 'jobs', 'job:finished', 'settings', 'schedule',
// 'import', 'route', 'reachability', 'sessionProblem', 'login'.
import * as api from './api.js';

const listeners = new Map();

export const state = {
  session: null,          // GET /api/session
  health: null,           // GET /api/health
  settings: null,         // settings dict
  speedPresets: [],
  dataDir: '',
  targets: [],            // [TargetSummary], me first
  targetsLoaded: false,
  importSummary: undefined, // ImportSummary | null (undefined = not loaded)
  schedule: null,         // GET /api/schedule
  jobs: { current: null, queued: [], recent: [] },
  currentPk: null,        // target shown by the target-scoped views
  route: null,
  reachable: true,
  sessionProblem: null,   // null | 'login_required' | 'checkpoint'
  login: null,            // LoginState while a login window is open
  lastList: 'not_following_back',
};

export function on(event, fn) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(fn);
  return () => listeners.get(event)?.delete(fn);
}

export function emit(event, payload) {
  for (const fn of [...(listeners.get(event) || [])]) {
    try { fn(payload); } catch (err) { console.error(err); }
  }
}

/**
 * Subscribe a component element: the handler only runs while `el` is in the
 * document and unsubscribes itself once the element has been removed.
 */
export function bind(el, event, fn) {
  const createdAt = Date.now();
  let seen = false;
  const off = on(event, (payload) => {
    if (el.isConnected) {
      seen = true;
      fn(payload);
    } else if (seen || Date.now() - createdAt > 10000) {
      off();
    }
  });
  return off;
}

// ---------------------------------------------------------------- getters --
export const isDemo = () => Boolean(state.session?.demo || state.health?.demo);
export const isConnected = () => Boolean(state.session?.connected);
export const meTarget = () => state.targets.find((t) => t.is_me) || null;
export const mePk = () => meTarget()?.pk || state.session?.user?.pk || null;
export const targetByPk = (pk) => state.targets.find((t) => t.pk === String(pk)) || null;
export const watchedTargets = () => state.targets.filter((t) => !t.is_me);
export const isMePk = (pk) => Boolean(pk) && String(pk) === String(mePk());

/** Queued or running job of `kind` for target `pk`, if any. */
export function activeJobFor(pk, kind = 'scan') {
  const jobs = [state.jobs.current, ...(state.jobs.queued || [])].filter(Boolean);
  return jobs.find((j) => j.kind === kind && j.target && String(j.target.pk) === String(pk)) || null;
}

export function hasActiveJobs() {
  return Boolean(state.jobs.current) || (state.jobs.queued || []).length > 0;
}

// ---------------------------------------------------------------- loaders --
export async function refreshSession() {
  const s = await api.getSession();
  state.session = s;
  state.login = s?.login || null;
  emit('session', s);
  return s;
}

export async function refreshTargets() {
  const data = await api.getTargets();
  const items = data?.items || [];
  items.sort((a, b) => Number(b.is_me) - Number(a.is_me));
  state.targets = items;
  state.targetsLoaded = true;
  emit('targets', items);
  return items;
}

export async function refreshSettings() {
  const data = await api.getSettings();
  state.settings = data?.settings || {};
  state.speedPresets = data?.speed_presets || [];
  state.dataDir = data?.data_dir || '';
  emit('settings', state.settings);
  return data;
}

export async function refreshImport() {
  const data = await api.getImport();
  state.importSummary = data?.import || null;
  emit('import', state.importSummary);
  return state.importSummary;
}

let schedulePromise = null;

/** GET /api/schedule (slow on Windows: one request at a time, shared by every caller). */
export function refreshSchedule() {
  if (!schedulePromise) {
    schedulePromise = api.getSchedule()
      .then((data) => {
        state.schedule = data;
        emit('schedule', data);
        return data;
      })
      .finally(() => { schedulePromise = null; });
  }
  return schedulePromise;
}

/** Replace one TargetSummary in place (after PATCH, mark-seen...). */
export function patchTargetState(pk, values) {
  const t = targetByPk(pk);
  if (!t) return;
  Object.assign(t, values);
  emit('targets', state.targets);
}

export function setJobs(jobs) {
  state.jobs = {
    current: jobs?.current || null,
    queued: jobs?.queued || [],
    recent: jobs?.recent || [],
  };
  emit('jobs', state.jobs);
}

/** Optimistically show a freshly enqueued job before the next poll. */
export function addJob(job) {
  if (!job || !job.id) return;
  const all = [state.jobs.current, ...state.jobs.queued].filter(Boolean);
  if (all.some((j) => j.id === job.id)) return;
  if (job.status === 'running' && !state.jobs.current) state.jobs.current = job;
  else state.jobs.queued = [...state.jobs.queued, job];
  emit('jobs', state.jobs);
}

export function setSessionProblem(kind) {
  if (state.sessionProblem === kind) return;
  state.sessionProblem = kind;
  emit('sessionProblem', kind);
}
