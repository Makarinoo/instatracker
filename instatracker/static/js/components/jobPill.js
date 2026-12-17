// Topbar pill showing the running job ("Scan de @x — 41 %", bar, cancel);
// a click opens a popover with the steps, the current label and the queue.
import { h, icon } from '../h.js';
import { state, on } from '../state.js';
import { links } from '../links.js';
import { spinner } from './controls.js';
import { openPopover, closePopover, popoverIsOpenFor } from './menu.js';
import { createJobProgress, jobTitle, isWaiting, cancelJob } from './jobProgress.js';
import { avatar } from './avatar.js';

function activeJob() {
  return state.jobs.current || state.jobs.queued?.[0] || null;
}

export function jobPill() {
  const iconSlot = h('span', { class: 'jobpill-icon' });
  const titleEl = h('span', { class: 'jobpill-title' });
  const sepEl = h('span', { class: 'jobpill-sep', 'aria-hidden': 'true' }, '—');
  const pctEl = h('span', { class: 'jobpill-pct' });
  const moreEl = h('span', { class: 'jobpill-more', hidden: true });
  const fill = h('span', { class: 'jobpill-fill' });
  const main = h('button', {
    type: 'button',
    class: 'jobpill',
    'aria-haspopup': 'dialog',
    'aria-expanded': 'false',
    onClick: () => togglePopover(),
  }, iconSlot, h('span', { class: 'jobpill-text' }, titleEl, sepEl, pctEl), moreEl, h('span', { class: 'jobpill-bar' }, fill));
  const cancel = h('button', {
    type: 'button',
    class: 'jobpill-cancel',
    onClick: () => { const job = activeJob(); if (job) cancelJob(job); },
  }, icon('x', { size: 16 }));
  const wrap = h('div', { class: 'jobpill-wrap', hidden: true }, main, cancel);

  let iconKey = '';
  let pop = null;
  let progress = null;
  let queueSlot = null;

  function render() {
    const job = activeJob();
    wrap.hidden = !job;
    if (!job) {
      if (pop) closePopover();
      return;
    }
    const waiting = isWaiting(job);
    const pct = Math.max(0, Math.min(100, Math.round(Number(job.progress?.percent) || 0)));
    const nextIconKey = waiting ? 'wait' : 'spin';
    if (nextIconKey !== iconKey) {
      iconKey = nextIconKey;
      iconSlot.replaceChildren(waiting ? icon('hourglass', { size: 16 }) : spinner(16));
    }
    titleEl.textContent = jobTitle(job);
    pctEl.textContent = waiting ? 'en attente' : `${pct} %`;
    fill.style.transform = `scaleX(${pct / 100})`;
    const queued = (state.jobs.queued || []).filter((j) => j.id !== job.id).length;
    moreEl.hidden = queued === 0;
    moreEl.textContent = `+${queued}`;
    moreEl.title = `${queued} autre(s) en attente`;
    main.setAttribute('aria-label', `${jobTitle(job)} : ${waiting ? 'en attente' : `${pct} %`}. Afficher le détail.`);
    cancel.setAttribute('aria-label', `Annuler : ${jobTitle(job)}`);
    cancel.title = 'Annuler';
    if (pop) updatePopover(job);
  }

  function queueList(job) {
    const others = [state.jobs.current, ...(state.jobs.queued || [])].filter((j) => j && j.id !== job.id);
    if (!others.length) return '';
    return h('div', { class: 'jobpop-queue' },
      h('p', { class: 'jobpop-queue-title' }, 'Ensuite'),
      others.map((j) => h('div', { class: 'jobpop-queue-item' },
        j.target ? avatar(j.target, 24) : icon('clock', { size: 18 }),
        h('span', { class: 'jobpop-queue-text' }, jobTitle(j)),
        h('button', { type: 'button', class: 'icon-btn', 'aria-label': `Retirer de la file : ${jobTitle(j)}`, title: 'Retirer de la file', onClick: () => cancelJob(j) }, icon('x', { size: 16 })))));
  }

  function updatePopover(job) {
    if (!progress || progress.jobId !== job.id) {
      progress = createJobProgress(job, { showCancel: true, showTitle: false });
      queueSlot = h('div', {});
      const target = job.target;
      pop.el.replaceChildren(h('div', { class: 'jobpop' },
        h('div', { class: 'jobpop-head' },
          target ? avatar(target, 36) : null,
          h('div', {},
            h('p', { class: 'jobpop-title' }, jobTitle(job)),
            target ? h('a', { class: 'jobpop-link', href: links.dashboard(target.pk), onClick: () => closePopover() }, 'Voir le profil') : null)),
        progress.el,
        queueSlot));
    } else {
      progress.update(job);
    }
    queueSlot.replaceChildren(queueList(job));
    pop.reposition();
  }

  function togglePopover() {
    if (popoverIsOpenFor(main)) {
      closePopover();
      return;
    }
    const job = activeJob();
    if (!job) return;
    pop = openPopover(main, h('div', {}), {
      align: 'end',
      className: 'popover-job',
      label: jobTitle(job),
      onClose: () => { pop = null; progress = null; },
    });
    updatePopover(job);
    pop.el.focus({ preventScroll: true });
  }

  on('jobs', render);
  render();
  return wrap;
}
