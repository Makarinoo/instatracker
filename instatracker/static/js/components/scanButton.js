// "Scanner maintenant" button that turns into a live progress block while
// this target is being scanned (or waits in the queue).
import { h, icon } from '../h.js';
import * as api from '../api.js';
import { state, bind, activeJobFor, addJob, isConnected } from '../state.js';
import { pollSoon } from '../poll.js';
import { withBusy } from './controls.js';
import { createJobProgress } from './jobProgress.js';
import { showError } from './toast.js';

export async function startScanFor(pk, btn) {
  return withBusy(btn, async () => {
    try {
      const job = await api.startScan(pk);
      addJob(job);
      pollSoon();
      return job;
    } catch (err) {
      showError(err);
      return null;
    }
  });
}

export function scanAction(pk, {
  label = 'Scanner maintenant', size = 'lg', variant = 'primary', block = false, compact = true, disabled = false, disabledReason,
} = {}) {
  const el = h('div', { class: ['scan-action', block && 'is-block'] });
  let progress = null;

  function render() {
    const job = activeJobFor(pk, 'scan');
    if (!job) {
      progress = null;
      const noSession = !isConnected();
      const reason = disabled ? disabledReason : noSession ? 'Connecte-toi à Instagram pour lancer un scan.' : null;
      const otherBusy = Boolean(state.jobs.current);
      const btn = h('button', {
        type: 'button',
        class: ['btn', `btn-${variant}`, size !== 'md' && `btn-${size}`, block && 'btn-block'],
        disabled: Boolean(reason),
        title: reason || (otherBusy ? 'Un autre scan est en cours : celui-ci attendra son tour.' : undefined),
        onClick: () => startScanFor(pk, btn),
      }, icon('refresh', { size: size === 'sm' ? 16 : 18 }), h('span', { class: 'btn-label' }, label));
      el.replaceChildren(btn);
      return;
    }
    if (!progress || progress.jobId !== job.id) {
      progress = createJobProgress(job, { compact, showCancel: true });
      el.replaceChildren(progress.el);
    } else {
      progress.update(job);
    }
  }

  bind(el, 'jobs', render);
  bind(el, 'session', render);
  render();
  return el;
}
