// Small reusable controls: buttons, badges, switches, segmented controls,
// chips, callouts, progress bars, selects, fields, spinners.
import { h, icon, uid, cx } from '../h.js';
import { num } from '../format.js';

export function spinner(size = 16, className = '') {
  return h('span', { class: cx('spinner', className), style: { '--size': `${size}px` }, 'aria-hidden': 'true' });
}

/** button({label, icon, variant: primary|secondary|ghost|danger|danger-ghost, size: sm|md|lg, href, onClick}) */
export function button({
  label, icon: iconName, iconRight, variant = 'secondary', size = 'md', onClick, href, external = false,
  disabled = false, title, className, block = false, ariaLabel, type = 'button',
} = {}) {
  const content = [
    iconName ? icon(iconName, { size: size === 'sm' ? 16 : 18 }) : null,
    label ? h('span', { class: 'btn-label' }, label) : null,
    iconRight ? icon(iconRight, { size: size === 'sm' ? 16 : 18 }) : null,
  ];
  const cls = ['btn', `btn-${variant}`, size !== 'md' && `btn-${size}`, block && 'btn-block', !label && 'btn-icon-only', className];
  if (href) {
    return h('a', {
      class: cls,
      href,
      target: external ? '_blank' : undefined,
      rel: external ? 'noopener noreferrer' : undefined,
      title,
      'aria-label': ariaLabel,
    }, content);
  }
  return h('button', { type, class: cls, onClick, disabled, title, 'aria-label': ariaLabel }, content);
}

/** Disable a button and show a spinner while fn() runs. */
export async function withBusy(btn, fn) {
  if (!btn) return fn();
  if (btn.classList.contains('is-busy')) return undefined;
  btn.classList.add('is-busy');
  btn.setAttribute('aria-busy', 'true');
  btn.setAttribute('aria-disabled', 'true');
  const spin = spinner(16, 'btn-spinner');
  btn.prepend(spin);
  try {
    return await fn();
  } finally {
    spin.remove();
    btn.classList.remove('is-busy');
    btn.removeAttribute('aria-busy');
    btn.removeAttribute('aria-disabled');
  }
}

export function iconButton({ iconName, label, onClick, href, external, className, pressed, size = 20, disabled }) {
  const common = {
    class: ['icon-btn', className],
    'aria-label': label,
    title: label,
  };
  if (href) {
    return h('a', { ...common, href, target: external ? '_blank' : undefined, rel: external ? 'noopener noreferrer' : undefined },
      icon(iconName, { size }));
  }
  return h('button', { ...common, type: 'button', onClick, disabled, 'aria-pressed': pressed === undefined ? undefined : String(Boolean(pressed)) },
    icon(iconName, { size }));
}

/** badge('Privé', 'neutral', 'lock') — tones: neutral, accent, success, danger, warning, info */
export function badge(label, tone = 'neutral', iconName = null, title = null) {
  return h('span', { class: ['badge', `badge-${tone}`], title },
    iconName ? icon(iconName, { size: 13, strokeWidth: 2.1 }) : null,
    h('span', {}, label));
}

/** On / off switch with an optional label and hint. Returns the wrapper (wrapper.setChecked(v)). */
export function switchToggle({
  checked = false, onChange, label, hint, disabled = false, ariaLabel, compact = false, className,
} = {}) {
  const id = uid('switch');
  const btn = h('button', {
    type: 'button',
    role: 'switch',
    class: 'switch',
    id,
    disabled,
    'aria-checked': String(Boolean(checked)),
    'aria-label': label ? undefined : ariaLabel,
    'aria-describedby': hint ? `${id}-hint` : undefined,
  }, h('span', { class: 'switch-thumb' }));
  const set = (value) => btn.setAttribute('aria-checked', String(Boolean(value)));
  let pending = false;
  btn.addEventListener('click', async () => {
    if (pending) return;
    const next = btn.getAttribute('aria-checked') !== 'true';
    set(next);
    pending = true;
    btn.setAttribute('aria-busy', 'true');
    try {
      const result = await onChange?.(next);
      if (result === false) set(!next);
    } catch {
      set(!next);
    } finally {
      pending = false;
      btn.removeAttribute('aria-busy');
    }
  });
  const wrap = h('div', { class: ['switch-field', compact && 'is-compact', className] },
    label || hint ? h('div', { class: 'switch-text' },
      label ? h('label', { class: 'switch-label', for: id }, label) : null,
      hint ? h('p', { class: 'switch-hint', id: `${id}-hint` }, hint) : null) : null,
    btn);
  wrap.setChecked = set;
  wrap.button = btn;
  return wrap;
}

/** Segmented control (radio group). options: [{value, label, icon, title}] */
export function segmented({ options, value, onChange, label, size = 'md', className } = {}) {
  let current = value;
  const group = h('div', { class: ['segmented', size !== 'md' && `segmented-${size}`, className], role: 'radiogroup', 'aria-label': label });
  const buttons = options.map((opt) => h('button', {
    type: 'button',
    role: 'radio',
    class: 'seg-option',
    title: opt.title,
    'aria-checked': String(opt.value === current),
    tabindex: '-1',
    onClick: () => select(opt.value, true),
  }, opt.icon ? icon(opt.icon, { size: 16 }) : null, h('span', {}, opt.label)));
  group.append(...buttons);

  function syncTabStops() {
    const idx = options.findIndex((o) => o.value === current);
    buttons.forEach((b, i) => { b.tabIndex = i === (idx >= 0 ? idx : 0) ? 0 : -1; });
  }
  function select(v, fire) {
    const changed = v !== current;
    current = v;
    buttons.forEach((b, i) => b.setAttribute('aria-checked', String(options[i].value === v)));
    syncTabStops();
    if (fire && changed) onChange?.(v);
  }
  group.addEventListener('keydown', (e) => {
    const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
    if (!(e.key in keys)) return;
    e.preventDefault();
    const idx = Math.max(0, options.findIndex((o) => o.value === current));
    const next = (idx + keys[e.key] + options.length) % options.length;
    select(options[next].value, true);
    buttons[next].focus();
  });
  syncTabStops();
  group.setValue = (v) => select(v, false);
  return group;
}

/** Toggle chip (aria-pressed). */
export function chip({ label, pressed = false, onToggle, iconName, count, tone, title } = {}) {
  const el = h('button', {
    type: 'button',
    class: ['chip', tone && `chip-${tone}`],
    'aria-pressed': String(Boolean(pressed)),
    title,
    onClick: () => {
      const next = el.getAttribute('aria-pressed') !== 'true';
      el.setAttribute('aria-pressed', String(next));
      onToggle?.(next);
    },
  },
  iconName ? icon(iconName, { size: 15 }) : null,
  h('span', {}, label),
  count !== undefined && count !== null ? h('span', { class: 'chip-count' }, num(count)) : null);
  el.setPressed = (v) => el.setAttribute('aria-pressed', String(Boolean(v)));
  return el;
}

const CALLOUT_ICONS = { info: 'info', warning: 'alert', danger: 'alertCircle', success: 'checkCircle', accent: 'sparkles', neutral: 'info' };

export function callout({ tone = 'info', iconName, title, message, actions = [], className, children } = {}) {
  const acts = (actions || []).filter(Boolean);
  return h('div', { class: ['callout', `callout-${tone}`, className] },
    h('span', { class: 'callout-icon' }, icon(iconName || CALLOUT_ICONS[tone] || 'info')),
    h('div', { class: 'callout-body' },
      title ? h('p', { class: 'callout-title' }, title) : null,
      message ? h('p', { class: 'callout-msg' }, message) : null,
      children || null,
      acts.length ? h('div', { class: 'callout-actions' }, acts) : null));
}

export function progressBar(percent = 0, { label, size = 'md', indeterminate = false, className } = {}) {
  const clamp = (p) => Math.max(0, Math.min(1, (Number(p) || 0) / 100));
  const fill = h('span', { class: 'progress-fill', style: { transform: `scaleX(${clamp(percent)})` } });
  const el = h('div', {
    class: ['progress', size !== 'md' && `progress-${size}`, indeterminate && 'is-indeterminate', className],
    role: 'progressbar',
    'aria-label': label,
    'aria-valuemin': '0',
    'aria-valuemax': '100',
    'aria-valuenow': indeterminate ? undefined : String(Math.round(Number(percent) || 0)),
  }, fill);
  el.set = (p, indet = false) => {
    fill.style.transform = `scaleX(${clamp(p)})`;
    el.classList.toggle('is-indeterminate', indet);
    if (indet) el.removeAttribute('aria-valuenow');
    else el.setAttribute('aria-valuenow', String(Math.round(Number(p) || 0)));
  };
  return el;
}

export function selectEl({ options, value, onChange, label, className, id, disabled } = {}) {
  const sel = h('select', {
    class: ['select', className],
    id,
    disabled,
    'aria-label': label,
    onChange: () => onChange?.(sel.value),
  }, options.map((o) => h('option', { value: String(o.value), disabled: o.disabled }, o.label)));
  if (value !== undefined && value !== null) sel.value = String(value);
  return sel;
}

export function field({ label, hint, control, error, id, className } = {}) {
  if (id && control && !control.id) control.id = id;
  return h('div', { class: ['field', className] },
    label ? h('label', { class: 'field-label', for: control?.id || id }, label) : null,
    control,
    hint ? h('p', { class: 'field-hint' }, hint) : null,
    error ? h('p', { class: 'field-error', role: 'alert' }, icon('alertCircle', { size: 16 }), h('span', {}, error)) : null);
}

export function kbd(text) {
  return h('kbd', { class: 'kbd' }, text);
}

/** A card with a header (title, subtitle, actions) and a body. */
export function card({ title, subtitle, actions, iconName, tone, children, className, id, bodyClass, headingLevel = 'h2' } = {}) {
  const acts = [].concat(actions || []).filter(Boolean);
  return h('section', { class: ['card', className], id },
    title ? h('div', { class: 'card-head' },
      iconName ? h('span', { class: ['card-icon', tone && `tone-${tone}`] }, icon(iconName, { size: 18 })) : null,
      h('div', { class: 'card-titles' },
        h(headingLevel, { class: 'card-title' }, title),
        subtitle ? h('p', { class: 'card-sub' }, subtitle) : null),
      acts.length ? h('div', { class: 'card-actions' }, acts) : null) : null,
    h('div', { class: ['card-body', bodyClass] }, children));
}

/** Page header with title, subtitle and actions. */
export function pageHead({ title, subtitle, actions, back } = {}) {
  const acts = [].concat(actions || []).filter(Boolean);
  return h('header', { class: 'page-head' },
    h('div', { class: 'page-titles' },
      back ? h('a', { class: 'back-link', href: back.href }, icon('arrowLeft', { size: 16 }), h('span', {}, back.label)) : null,
      h('h1', { class: 'page-title' }, title),
      subtitle ? h('p', { class: 'page-sub' }, subtitle) : null),
    acts.length ? h('div', { class: 'page-actions' }, acts) : null);
}

export function visuallyHidden(text) {
  return h('span', { class: 'visually-hidden' }, text);
}
