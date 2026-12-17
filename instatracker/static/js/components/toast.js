// Toasts (bottom-right, 5 s, closable, pause on hover) + showError().
import { h, icon } from '../h.js';
import { navigate } from '../router.js';
import { setSessionProblem } from '../state.js';

const ICONS = { success: 'checkCircle', error: 'alertCircle', info: 'info', warning: 'alert' };
const MAX_VISIBLE = 4;

/**
 * toast('message') or toast({type, title, message, action: {label, href | onClick}, duration})
 */
export function toast(input, extra = {}) {
  const opts = typeof input === 'string' ? { message: input, ...extra } : { ...input, ...extra };
  const type = ICONS[opts.type] ? opts.type : 'info';
  const root = document.getElementById('toast-root');
  if (!root) return { close() {} };
  const life = opts.duration ?? (type === 'error' ? 9000 : type === 'warning' ? 7000 : 5000);

  let remaining = life;
  let startedAt = 0;
  let timer = null;
  let closed = false;

  const actionBtn = opts.action
    ? h('button', {
      type: 'button',
      class: 'toast-action',
      onClick: () => {
        close();
        if (opts.action.href) navigate(opts.action.href);
        else opts.action.onClick?.();
      },
    }, opts.action.label)
    : null;

  const el = h('div', { class: ['toast', `toast-${type}`], role: type === 'error' ? 'alert' : 'status' },
    h('span', { class: 'toast-icon' }, icon(ICONS[type])),
    h('div', { class: 'toast-body' },
      opts.title ? h('p', { class: 'toast-title' }, opts.title) : null,
      opts.message ? h('p', { class: 'toast-msg' }, opts.message) : null,
      actionBtn),
    h('button', { type: 'button', class: 'toast-close', 'aria-label': 'Fermer la notification', onClick: () => close() },
      icon('x', { size: 16 })),
    h('span', { class: 'toast-timer', style: { animationDuration: `${life}ms` } }));

  function start() {
    startedAt = Date.now();
    timer = setTimeout(close, remaining);
    el.classList.remove('is-paused');
  }
  function pause() {
    clearTimeout(timer);
    remaining -= Date.now() - startedAt;
    el.classList.add('is-paused');
  }
  function close() {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    el.classList.add('is-leaving');
    setTimeout(() => el.remove(), 200);
  }

  el.addEventListener('mouseenter', pause);
  el.addEventListener('mouseleave', start);
  el.addEventListener('focusin', pause);
  el.addEventListener('focusout', (e) => { if (!el.contains(e.relatedTarget)) start(); });

  root.append(el);
  const visible = [...root.querySelectorAll('.toast:not(.is-leaving)')];
  if (visible.length > MAX_VISIBLE) visible.slice(0, visible.length - MAX_VISIBLE).forEach((t) => t.querySelector('.toast-close')?.click());
  requestAnimationFrame(() => el.classList.add('is-in'));
  start();
  return { close };
}

toast.success = (message, opts = {}) => toast({ ...opts, type: 'success', message });
toast.error = (message, opts = {}) => toast({ ...opts, type: 'error', message });
toast.info = (message, opts = {}) => toast({ ...opts, type: 'info', message });
toast.warning = (message, opts = {}) => toast({ ...opts, type: 'warning', message });

/** Show an API error the friendly way (the unreachable banner covers network errors). */
export function showError(err, fallback = 'Une erreur est survenue. Réessaie dans un instant.') {
  if (!err) return;
  if (err.kind === 'unreachable') return;
  if (err.kind === 'login_required' || err.kind === 'checkpoint') setSessionProblem(err.kind);
  if (!err.kind) console.error(err);
  toast.error(err.message || fallback);
}
