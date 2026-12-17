// Anchored popovers and dropdown menus (positioned in the viewport, above modals).
import { h, icon, listen } from '../h.js';

let openEntry = null;

function position(el, anchor, align, offset, matchWidth) {
  const r = anchor.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const vh = window.innerHeight;
  if (matchWidth) el.style.minWidth = `${Math.round(r.width)}px`;
  el.style.maxHeight = `${Math.max(160, vh - 24)}px`;
  const w = el.offsetWidth;
  const ht = el.offsetHeight;
  let left = align === 'start' ? r.left : r.right - w;
  left = Math.max(8, Math.min(left, vw - w - 8));
  let top = r.bottom + offset;
  if (top + ht > vh - 8 && r.top - offset - ht > 8) top = r.top - offset - ht;
  top = Math.max(8, Math.min(top, vh - ht - 8));
  el.style.left = `${Math.round(left)}px`;
  el.style.top = `${Math.round(top)}px`;
}

/**
 * openPopover(anchor, content, {align: 'end'|'start', className, label, role, onClose, matchWidth})
 * Only one popover is open at a time. Returns {el, close(), reposition()}.
 */
export function openPopover(anchor, content, opts = {}) {
  const { align = 'end', className, label, role = 'dialog', onClose, matchWidth = false, offset = 8 } = opts;
  closePopover();
  const el = h('div', { class: ['popover', className], role, 'aria-label': label, tabindex: '-1' }, content);
  document.body.append(el);
  position(el, anchor, align, offset, matchWidth);
  let closed = false;
  const offs = [
    listen(document, 'pointerdown', (e) => {
      if (!el.contains(e.target) && !anchor.contains(e.target)) close();
    }, true),
    listen(window, 'resize', () => close()),
    listen(window, 'scroll', (e) => {
      if (el.contains(e.target)) return;
      if (!anchor.isConnected) close();
      else position(el, anchor, align, offset, matchWidth);
    }, true),
    listen(el, 'keydown', (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        close();
        anchor.focus?.({ preventScroll: true });
      }
    }),
  ];
  anchor.setAttribute('aria-expanded', 'true');
  requestAnimationFrame(() => el.classList.add('is-open'));

  function close() {
    if (closed) return;
    closed = true;
    offs.forEach((off) => off());
    anchor.setAttribute('aria-expanded', 'false');
    el.remove();
    if (openEntry && openEntry.el === el) openEntry = null;
    onClose?.();
  }
  openEntry = { el, anchor, close, reposition: () => position(el, anchor, align, offset, matchWidth) };
  return openEntry;
}

export function closePopover() {
  openEntry?.close();
}

export function popoverIsOpenFor(anchor) {
  return Boolean(openEntry && openEntry.anchor === anchor);
}

/**
 * openMenu(anchor, items) — items: {label, icon, onSelect, href, external, danger,
 * disabled, content (custom node), checked} | 'separator' | {heading}
 */
export function openMenu(anchor, items, opts = {}) {
  const buttons = [];
  let entry = null;
  const nodes = items.filter(Boolean).map((it) => {
    if (it === 'separator') return h('div', { class: 'menu-sep', role: 'separator' });
    if (it.heading) return h('div', { class: 'menu-heading', role: 'presentation' }, it.heading);
    const isLink = Boolean(it.href);
    const el = h(isLink ? 'a' : 'button', {
      type: isLink ? undefined : 'button',
      href: it.href,
      target: it.external ? '_blank' : undefined,
      rel: it.external ? 'noopener noreferrer' : undefined,
      class: ['menu-item', it.danger && 'is-danger', it.checked && 'is-checked'],
      role: 'menuitem',
      'aria-current': it.checked ? 'true' : undefined,
      'aria-disabled': it.disabled ? 'true' : undefined,
      tabindex: '-1',
      onClick: (e) => {
        if (it.disabled) { e.preventDefault(); return; }
        entry?.close();
        it.onSelect?.(e);
      },
    },
    it.content || [
      it.icon ? icon(it.icon, { size: 18 }) : null,
      h('span', { class: 'menu-label' }, it.label),
      it.hint ? h('span', { class: 'menu-hint' }, it.hint) : null,
    ],
    it.checked ? icon('check', { size: 16, className: 'menu-check' }) : null);
    buttons.push(el);
    return el;
  });
  const list = h('div', { class: 'menu', role: 'menu', 'aria-label': opts.label }, nodes);
  entry = openPopover(anchor, list, { ...opts, role: 'presentation', className: ['popover-menu', opts.className] });
  list.addEventListener('keydown', (e) => {
    const enabled = buttons.filter((b) => b.getAttribute('aria-disabled') !== 'true');
    if (!enabled.length) return;
    const i = enabled.indexOf(document.activeElement);
    let next = null;
    if (e.key === 'ArrowDown') next = enabled[(i + 1) % enabled.length];
    else if (e.key === 'ArrowUp') next = enabled[(i - 1 + enabled.length) % enabled.length];
    else if (e.key === 'Home') next = enabled[0];
    else if (e.key === 'End') next = enabled[enabled.length - 1];
    else if (e.key === 'Tab') { entry.close(); return; }
    if (next) {
      e.preventDefault();
      next.focus();
    }
  });
  const first = buttons.find((b) => b.classList.contains('is-checked')) || buttons.find((b) => b.getAttribute('aria-disabled') !== 'true');
  first?.focus({ preventScroll: true });
  return entry;
}

/** Kebab / "more" button opening a menu built lazily by items(). */
export function menuButton({ items, label = "Plus d'actions", iconName = 'more', className, align = 'end' }) {
  const btn = h('button', {
    type: 'button',
    class: ['icon-btn', className],
    'aria-label': label,
    title: label,
    'aria-haspopup': 'menu',
    'aria-expanded': 'false',
    onClick: (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (popoverIsOpenFor(btn)) { closePopover(); return; }
      openMenu(btn, typeof items === 'function' ? items() : items, { align, label });
    },
  }, icon(iconName));
  return btn;
}
