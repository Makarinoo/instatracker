// Polls GET /api/jobs/active (1 s while something runs, 5 s otherwise) and
// announces finished jobs with a toast, then refreshes targets + current view.
import * as api from './api.js';
import { state, setJobs, emit, refreshTargets, setSessionProblem } from './state.js';
import { refreshView } from './router.js';
import { links } from './links.js';
import { count, num } from './format.js';
import { toast } from './components/toast.js';

let timer = null;
let started = false;
let knownFinished = null;
let activeIds = new Set();
let refreshTimer = null;

export function startPolling() {
  if (started) return;
  started = true;
  tick();
}

/** Poll right away (after enqueuing a job). */
export function pollSoon(delay = 200) {
  if (!started) return;
  clearTimeout(timer);
  timer = setTimeout(tick, delay);
}

async function tick() {
  clearTimeout(timer);
  let data;
  try {
    data = await api.getActiveJobs();
  } catch {
    timer = setTimeout(tick, state.reachable ? 5000 : 3000);
    return;
  }
  const previous = activeIds;
  setJobs(data);
  activeIds = new Set([data?.current, ...(data?.queued || [])].filter(Boolean).map((j) => j.id));
  const recent = data?.recent || [];
  if (knownFinished === null) {
    knownFinished = new Set(recent.map((j) => j.id));
  } else {
    const finished = [];
    for (const job of recent) {
      if (!knownFinished.has(job.id) && !activeIds.has(job.id)) {
        knownFinished.add(job.id);
        finished.push(job);
      }
    }
    for (const id of previous) {
      if (activeIds.has(id) || knownFinished.has(id)) continue;
      knownFinished.add(id);
      try {
        const job = await api.getJob(id);
        if (job && ['done', 'failed', 'cancelled'].includes(job.status)) finished.push(job);
        else knownFinished.delete(id);
      } catch { /* the job may have been deleted with its target */ }
    }
    if (finished.length) onFinished(finished);
  }
  timer = setTimeout(tick, activeIds.size ? 1000 : 5000);
}

function onFinished(jobs) {
  for (const job of jobs) {
    emit('job:finished', job);
    announce(job);
  }
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => {
    try { await refreshTargets(); } catch { /* banner handles it */ }
    refreshView();
  }, 150);
}

async function announce(job) {
  const who = job.target ? `@${job.target.username}` : 'ton compte';
  const pk = job.target?.pk;
  const isScan = job.kind !== 'engagement';
  if (job.status === 'cancelled') {
    toast.info(isScan ? `Scan de ${who} annulé.` : `Analyse de ${who} annulée.`);
    return;
  }
  if (job.status === 'failed') {
    if (job.error_kind === 'login_required' || job.error_kind === 'checkpoint') setSessionProblem(job.error_kind);
    toast.error(job.error || 'Une erreur est survenue.', {
      title: isScan ? `Le scan de ${who} n'a pas abouti` : `L'analyse de ${who} n'a pas abouti`,
      action: pk ? { label: 'Détails', href: isScan ? links.history(pk) : links.analyses(pk, 'fantomes') } : null,
    });
    return;
  }
  if (state.sessionProblem) setSessionProblem(null);
  if (!isScan) {
    let message = `Analyse de ${who} terminée.`;
    try {
      const report = await api.getEngagement(pk);
      const s = report?.stats;
      if (s) message = `Analyse de ${who} terminée : ${count(s.ghosts, 'fantôme', 'fantômes')} sur ${count(s.followers, 'abonné', 'abonnés')}.`;
    } catch { /* keep the generic message */ }
    toast.success(message, { action: pk ? { label: 'Voir', href: links.analyses(pk, 'fantomes') } : null });
    return;
  }
  const scanId = job.result?.scan_id;
  let detail = null;
  if (scanId) {
    try { detail = await api.getScan(scanId); } catch { /* generic message */ }
  }
  toast(scanToast(detail?.scan, who, pk, scanId));
}

function scanToast(scan, who, pk, scanId) {
  const href = pk && scanId ? links.scan(pk, scanId) : null;
  if (!scan) return { type: 'success', message: `Scan de ${who} terminé.` };
  const s = scan.summary;
  if (scan.status === 'incomplete') {
    return {
      type: 'warning',
      title: `Scan de ${who} incomplet`,
      message: scan.error || "Instagram n'a pas renvoyé toutes les listes.",
      action: href ? { label: 'Détails', href } : null,
    };
  }
  if (s?.pending_confirmation) {
    return {
      type: 'warning',
      title: `Scan de ${who} à vérifier`,
      message: "Beaucoup de changements d'un coup : vérifie-les avant de les enregistrer.",
      action: href ? { label: 'Vérifier', href } : null,
    };
  }
  const d = s?.diff;
  if (!d) {
    return {
      type: 'success',
      message: `Premier scan de ${who} terminé : ${count(s?.followers ?? 0, 'abonné', 'abonnés')}, ${count(s?.following ?? 0, 'abonnement', 'abonnements')}.`,
      action: pk ? { label: 'Voir', href: links.dashboard(pk) } : null,
    };
  }
  const gained = d.followers_gained || 0;
  const lost = d.followers_lost || 0;
  const others = (d.following_added || 0) + (d.following_removed || 0) + (d.username_changes || 0);
  if (!gained && !lost && !others) return { type: 'success', message: `Scan de ${who} terminé : aucun changement.` };
  return {
    type: 'success',
    message: `Scan de ${who} terminé : +${num(gained)} / −${num(lost)} abonnés`,
    action: href ? { label: 'Voir', href } : null,
  };
}
