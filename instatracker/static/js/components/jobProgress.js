// Live view of a Job's progress (steps, label, bar, rate-limit countdown, ETA).
// Built once and patched in place so focus and transitions survive polling.
import { h, icon } from '../h.js';
import * as api from '../api.js';
import { num, approxDuration } from '../format.js';
import { state, setJobs } from '../state.js';
import { progressBar, spinner, button, withBusy } from './controls.js';
import { showError, toast } from './toast.js';

export function jobTitle(job) {
  const who = job?.target ? `@${job.target.username}` : 'ton compte';
  return job?.kind === 'engagement' ? `Analyse de ${who}` : `Scan de ${who}`;
}

export function isWaiting(job) {
  const phase = job?.progress?.phase;
  return job?.status === 'queued' || phase === 'queued' || phase === 'waiting_lock';
}

function clock(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, '0')}`;
}

/** Live "1:52" countdown to an ISO date; stops itself once detached. */
export function countdown(untilIso) {
  const el = h('span', { class: 'countdown', 'aria-live': 'off' });
  const update = () => {
    el.textContent = clock((Date.parse(untilIso) - Date.now()) / 1000);
  };
  update();
  let ticks = 0;
  const timer = setInterval(() => {
    ticks += 1;
    if (!el.isConnected && ticks > 2) {
      clearInterval(timer);
      return;
    }
    update();
  }, 1000);
  return el;
}

export async function cancelJob(job) {
  try {
    const updated = await api.cancelJob(job.id);
    // A cancelled job is announced by the poller; a running one stops at its next step.
    if (updated?.status !== 'cancelled') toast.info('Annulation demandée…', { duration: 3000 });
    if (updated?.status === 'cancelled') {
      setJobs({
        current: state.jobs.current?.id === job.id ? null : state.jobs.current,
        queued: (state.jobs.queued || []).filter((j) => j.id !== job.id),
        recent: state.jobs.recent,
      });
    }
  } catch (err) {
    showError(err);
  }
}

function stepper(steps) {
  return h('ol', { class: 'stepper' }, steps.map((s) => h('li', { class: ['step', `is-${s.state}`] },
    h('span', { class: 'step-dot' },
      s.state === 'done' ? icon('check', { size: 12, strokeWidth: 3 }) : s.state === 'active' ? spinner(12) : null),
    h('span', { class: 'step-label' }, s.label))));
}

/**
 * createJobProgress(job, {compact, showCancel, showTitle}) -> {el, jobId, update(job)}
 */
export function createJobProgress(job, { compact = false, showCancel = true, showTitle = false } = {}) {
  const titleEl = h('p', { class: 'jobprog-title' });
  const stepsSlot = h('div', { class: 'jobprog-steps' });
  const labelText = h('span', { class: 'jobprog-label-text' });
  const countText = h('span', { class: 'jobprog-count' });
  const bar = progressBar(0, { label: jobTitle(job) });
  const pctText = h('span', { class: 'jobprog-pct' });
  const etaText = h('span', { class: 'jobprog-eta' });
  const waitSlot = h('div', { class: 'jobprog-wait-slot' });
  let currentJob = job;
  const cancelBtn = showCancel
    ? button({
      label: currentJob.status === 'queued' ? 'Retirer de la file' : 'Annuler',
      icon: 'x',
      variant: 'ghost',
      size: 'sm',
      className: 'jobprog-cancel',
      onClick: (e) => withBusy(e.currentTarget, () => cancelJob(currentJob)),
    })
    : null;

  const el = h('div', { class: ['jobprog', compact && 'is-compact'], role: 'group', 'aria-label': jobTitle(job) },
    showTitle ? titleEl : null,
    compact ? null : stepsSlot,
    h('div', { class: 'jobprog-label' }, spinner(14, 'jobprog-spin'), labelText, countText),
    bar,
    h('div', { class: 'jobprog-meta' }, pctText, etaText, cancelBtn),
    waitSlot);

  let stepsKey = '';
  let waitKey = '';

  function update(next) {
    currentJob = next;
    const p = next.progress || {};
    const waiting = isWaiting(next);
    titleEl.textContent = jobTitle(next);
    const key = JSON.stringify((p.steps || []).map((s) => [s.key, s.state]));
    if (!compact && key !== stepsKey) {
      stepsKey = key;
      stepsSlot.replaceChildren(p.steps && p.steps.length ? stepper(p.steps) : '');
    }
    labelText.textContent = p.label || (next.status === 'queued' ? 'En attente de son tour…' : 'Préparation…');
    countText.textContent = p.total ? `${num(p.current || 0)} / ${num(p.total)}` : '';
    const pct = Math.max(0, Math.min(100, Math.round(Number(p.percent) || 0)));
    bar.set(pct, waiting);
    pctText.textContent = waiting ? 'En file d’attente' : `${pct} %`;
    etaText.textContent = !waiting && p.eta_seconds ? `Encore ${approxDuration(p.eta_seconds)}` : '';
    const wk = `${p.message || ''}|${p.wait_until || ''}`;
    if (wk !== waitKey) {
      waitKey = wk;
      waitSlot.replaceChildren(p.message
        ? h('div', { class: 'jobprog-wait' },
          icon('hourglass', { size: 16 }),
          h('span', {}, p.message),
          p.wait_until && Date.parse(p.wait_until) > Date.now() ? countdown(p.wait_until) : null)
        : '');
    }
    if (cancelBtn) {
      const lbl = cancelBtn.querySelector('.btn-label');
      if (lbl) lbl.textContent = next.status === 'queued' ? 'Retirer de la file' : 'Annuler';
    }
    el.classList.toggle('is-waiting', waiting);
  }

  update(job);
  return { el, jobId: job.id, update };
}
