// Single gateway to the InstaTracker server (docs/SPEC.md §9).
// Adds the anti-CSRF header, parses JSON and turns {"error": {kind, message}}
// into a thrown ApiError whose French message can be shown as-is.

export class ApiError extends Error {
  constructor(kind, message, status = 0) {
    super(message);
    this.name = 'ApiError';
    this.kind = kind;
    this.status = status;
  }
}

export const UNREACHABLE_MESSAGE = 'InstaTracker ne répond plus — relance start.bat.';

const reachabilityListeners = new Set();
let reachable = true;

/** fn(isReachable) is called whenever the server stops / starts answering. */
export function onReachability(fn) {
  reachabilityListeners.add(fn);
  return () => reachabilityListeners.delete(fn);
}

function setReachable(value) {
  if (reachable === value) return;
  reachable = value;
  for (const fn of reachabilityListeners) {
    try { fn(value); } catch (err) { console.error(err); }
  }
}

export function isReachable() {
  return reachable;
}

function queryString(query) {
  if (!query) return '';
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue;
    params.set(key, typeof value === 'boolean' ? (value ? 'true' : 'false') : String(value));
  }
  const s = params.toString();
  return s ? `?${s}` : '';
}

const STATUS_MESSAGES = {
  400: 'Requête invalide.',
  401: 'Connecte-toi à Instagram pour faire ça.',
  403: 'Action refusée.',
  404: 'Élément introuvable.',
  409: 'Action impossible pour le moment.',
  413: 'Fichier trop volumineux.',
  429: 'Instagram demande de patienter avant de continuer.',
  500: 'Erreur interne du serveur.',
};

async function errorFrom(res) {
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  const err = data && data.error;
  if (err && typeof err.message === 'string') return new ApiError(err.kind || 'error', err.message, res.status);
  const detail = data && typeof data.detail === 'string' ? data.detail : null;
  return new ApiError('http', detail || STATUS_MESSAGES[res.status] || `Erreur ${res.status}.`, res.status);
}

async function request(method, path, { query, json, form, raw = false } = {}) {
  const headers = { 'X-InstaTracker': '1' };
  let body;
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(json);
  } else if (form) {
    body = form;
  }
  if (!raw) headers.Accept = 'application/json';
  let res;
  try {
    res = await fetch(path + queryString(query), { method, headers, body, cache: 'no-store', credentials: 'same-origin' });
  } catch {
    setReachable(false);
    throw new ApiError('unreachable', UNREACHABLE_MESSAGE, 0);
  }
  setReachable(true);
  if (!res.ok) throw await errorFrom(res);
  if (raw) return res;
  if (res.status === 204) return null;
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError('bad_response', 'Réponse illisible du serveur.', res.status);
  }
}

const get = (path, query) => request('GET', path, { query });
const post = (path, json) => request('POST', path, json === undefined ? {} : { json });
const patch = (path, json) => request('PATCH', path, { json });
const put = (path, json) => request('PUT', path, { json });
const del = (path) => request('DELETE', path);
const enc = encodeURIComponent;

// ------------------------------------------------------------- downloads --
function filenameFrom(header) {
  if (!header) return null;
  const star = /filename\*\s*=\s*(?:UTF-8'')?([^;]+)/i.exec(header);
  if (star) {
    try { return decodeURIComponent(star[1].trim().replace(/^"|"$/g, '')); } catch { /* fall through */ }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header);
  return plain ? plain[1].trim() : null;
}

export function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/** fetch + Blob + temporary <a download>; returns the file name used. */
async function download(path, query, fallbackName) {
  const res = await request('GET', path, { query, raw: true });
  const blob = await res.blob();
  const name = filenameFrom(res.headers.get('Content-Disposition')) || fallbackName;
  saveBlob(blob, name);
  return name;
}

// --------------------------------------------------------------- session --
export const getHealth = () => get('/api/health');
export const getSession = () => get('/api/session');
export const login = () => post('/api/session/login');
export const openInstagram = () => post('/api/session/open-instagram');
export const checkSession = () => post('/api/session/check');
export const logout = () => post('/api/session/logout');

// --------------------------------------------------------------- targets --
export const getTargets = () => get('/api/targets');
export const addTarget = (username) => post('/api/targets', { username });
export const getTarget = (pk) => get(`/api/targets/${enc(pk)}`);
export const patchTarget = (pk, values) => patch(`/api/targets/${enc(pk)}`, values);
export const deleteTarget = (pk) => del(`/api/targets/${enc(pk)}`);
export const getOverview = (pk) => get(`/api/targets/${enc(pk)}/overview`);
export const getRelations = (pk, filters) => get(`/api/targets/${enc(pk)}/relations`, filters);
export const downloadRelationsCsv = (pk, filters, fallbackName) =>
  download(`/api/targets/${enc(pk)}/relations.csv`, filters, fallbackName || 'instatracker.csv');
export const getScans = (pk) => get(`/api/targets/${enc(pk)}/scans`);
export const getEvents = (pk, { types, limit, beforeId } = {}) =>
  get(`/api/targets/${enc(pk)}/events`, { types: types && types.length ? types.join(',') : undefined, limit, before_id: beforeId });
export const compareScans = (pk, a, b) => get(`/api/targets/${enc(pk)}/compare-scans`, { a, b });
export const markSeen = (pk) => post(`/api/targets/${enc(pk)}/mark-seen`);
export const startScan = (pk) => post(`/api/targets/${enc(pk)}/scan`);
export const getFollowUnfollow = (pk, days) => get(`/api/targets/${enc(pk)}/follow-unfollow`, { days });
export const getEngagement = (pk) => get(`/api/targets/${enc(pk)}/engagement`);
export const startEngagement = (pk, posts) => post(`/api/targets/${enc(pk)}/engagement`, { posts });

// ------------------------------------------------------------ scans, jobs --
export const getScan = (id) => get(`/api/scans/${enc(id)}`);
export const confirmScan = (id) => post(`/api/scans/${enc(id)}/confirm`);
export const forceScan = (id) => post(`/api/scans/${enc(id)}/force`);
export const deleteScan = (id) => del(`/api/scans/${enc(id)}`);
export const getActiveJobs = () => get('/api/jobs/active');
export const getJob = (id) => get(`/api/jobs/${enc(id)}`);
export const cancelJob = (id) => post(`/api/jobs/${enc(id)}/cancel`);

// ------------------------------------------- accounts, analyses, compare --
export const compareTargets = (a, b) => get('/api/compare', { a, b });
export const getAccount = (pk) => get(`/api/accounts/${enc(pk)}`);
export const setFlags = (pk, flags) => patch(`/api/accounts/${enc(pk)}/flags`, flags);
export const getWhitelist = () => get('/api/whitelist');
export const search = (q) => get('/api/search', { q });
export const getPendingRequests = () => get('/api/pending-requests');

// ---------------------------------------------------------------- import --
export const getImport = () => get('/api/import');
export function uploadImport(file) {
  const form = new FormData();
  form.append('file', file, file.name);
  return request('POST', '/api/import', { form });
}
export const deleteImport = () => del('/api/import');

// ----------------------------------------------------- settings, schedule --
export const getSettings = () => get('/api/settings');
export const patchSettings = (values) => patch('/api/settings', values);
export const getSchedule = () => get('/api/schedule');
export const putSchedule = (values) => put('/api/schedule', values);
export const testNotification = () => post('/api/schedule/test-notification');
export const runNow = () => post('/api/schedule/run-now');

// ------------------------------------------------------------------ data --
export const downloadBackup = () => download('/api/data/backup', null, 'instatracker-sauvegarde.db');
export const shutdown = () => post('/api/shutdown');
export const avatarUrl = (pk) => `/api/avatar/${enc(pk)}`;
