// Accessible modal dialogs: focus trapped, Esc / backdrop close, stacked,
// background made inert while open. Toasts stay usable above them.
import { h, icon, uid } from '../h.js';

const stack = [];
const FOCUSABLE = [
  'a[href]', 'button:not([disabled])', 'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])', 'textarea:not([disabled])', '[tabindex]:not([tabindex="-1"])',
].join(',');

function focusables(root) {
  return [...root.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null || el === document.activeElement);
}

function syncInert() {
  const app = document.getElementById('app');
  if (app) app.inert = stack.length > 0;
  stack.forEach((m, i) => { m.backdrop.inert = i < stack.length - 1; });
  document.documentElement.classList.toggle('has-modal', stack.length > 0);
}

/**
 * openModal({title, subtitle, content, footer, size: 'sm'|'md'|'lg', header: true,
 *            ariaLabel, className, initialFocus, onClose})
 * `content` may be a function receiving the modal entry (to call entry.close()).
 * Returns {dialog, body, close({silent}), setContent(node)}.
 */
export function openModal(opts = {}) {
  const {
    title, subtitle, footer, size = 'md', header = true, ariaLabel, className, initialFocus, onClose,
  } = opts;
  const root = document.getElementById('modal-root');
  const titleId = uid('modal-title');
  const previousFocus = document.activeElement;
  let closed = false;

  const entry = {
    dialog: null,
    body: null,
    backdrop: null,
    close: (options = {}) => close(options),
    setContent: (node) => entry.body.replaceChildren(...[].concat(node).filter(Boolean)),
  };

  const body = h('div', { class: 'modal-body' });
  const dialog = h('div', {
    class: ['modal', `modal-${size}`, className],
    role: 'dialog',
    'aria-modal': 'true',
    'aria-labelledby': header && title ? titleId : undefined,
    'aria-label': header && title ? undefined : ariaLabel || title,
    tabindex: '-1',
  },
  header ? h('div', { class: 'modal-head' },
    h('div', { class: 'modal-titles' },
      title ? h('h2', { class: 'modal-title', id: titleId }, title) : null,
      subtitle ? h('p', { class: 'modal-sub' }, subtitle) : null),
    h('button', { type: 'button', class: 'icon-btn modal-close', 'aria-label': 'Fermer', onClick: () => close() }, icon('x'))) : null,
  body,
  footer ? h('div', { class: 'modal-foot' }, footer) : null);
  const backdrop = h('div', { class: 'modal-backdrop' }, dialog);
  backdrop.addEventListener('mousedown', (e) => {
    if (e.target === backdrop) close();
  });

  entry.dialog = dialog;
  entry.body = body;
  entry.backdrop = backdrop;
  const content = typeof opts.content === 'function' ? opts.content(entry) : opts.content;
  if (content) entry.setContent(content);

  root.append(backdrop);
  stack.push(entry);
  syncInert();
  requestAnimationFrame(() => backdrop.classList.add('is-open'));
  const target = typeof initialFocus === 'function' ? initialFocus() : initialFocus;
  (target || dialog).focus({ preventScroll: true });

  function close({ silent = false } = {}) {
    if (closed) return;
    closed = true;
    const index = stack.indexOf(entry);
    if (index >= 0) stack.splice(index, 1);
    backdrop.classList.remove('is-open');
    backdrop.classList.add('is-leaving');
    setTimeout(() => backdrop.remove(), 180);
    syncInert();
    if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === 'function') {
      previousFocus.focus({ preventScroll: true });
    }
    if (!silent) onClose?.();
  }

  return entry;
}

export function hasOpenModal() {
  return stack.length > 0;
}

document.addEventListener('keydown', (e) => {
  const top = stack[stack.length - 1];
  if (!top) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    top.close();
  } else if (e.key === 'Tab') {
    const items = focusables(top.dialog);
    if (!items.length) {
      e.preventDefault();
      top.dialog.focus();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || active === top.dialog || !top.dialog.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !top.dialog.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }
});
