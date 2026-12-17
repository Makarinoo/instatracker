// Tiny DOM toolkit. Every piece of dynamic text goes through textContent /
// text nodes; the only markup ever injected is the constant icon set.
import { ICONS } from './icons.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const SVG_TAGS = new Set([
  'svg', 'g', 'path', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'rect',
  'text', 'tspan', 'defs', 'linearGradient', 'radialGradient', 'stop', 'clipPath', 'mask',
]);

/** classNames: string | array | {name: bool} -> "a b c" */
export function cx(...values) {
  const out = [];
  for (const v of values) {
    if (!v) continue;
    if (typeof v === 'string') out.push(v);
    else if (Array.isArray(v)) { const s = cx(...v); if (s) out.push(s); }
    else if (typeof v === 'object') for (const [k, on] of Object.entries(v)) if (on) out.push(k);
  }
  return out.join(' ');
}

function setProp(el, key, value, isSvg) {
  if (value === undefined || value === null) return;
  switch (key) {
    case 'class':
    case 'className': {
      const c = cx(value);
      if (c) el.setAttribute('class', c);
      return;
    }
    case 'style':
      if (typeof value === 'string') { el.style.cssText = value; return; }
      for (const [k, v] of Object.entries(value)) {
        if (v === undefined || v === null || v === false) continue;
        if (k.startsWith('--')) el.style.setProperty(k, String(v));
        else el.style[k] = v;
      }
      return;
    case 'dataset':
      for (const [k, v] of Object.entries(value)) if (v !== undefined && v !== null) el.dataset[k] = String(v);
      return;
    case 'text':
      el.textContent = String(value);
      return;
    case 'ref':
      value(el);
      return;
    case 'for':
      el.setAttribute('for', value);
      return;
    default:
  }
  if (key.startsWith('on') && typeof value === 'function') {
    el.addEventListener(key.slice(2).toLowerCase(), value);
    return;
  }
  const isAria = key.startsWith('aria-');
  if (isSvg || isAria || key.startsWith('data-') || key === 'role' || key === 'list') {
    if (value === false && !isAria) return;
    el.setAttribute(key, value === true && !isAria ? '' : String(value));
    return;
  }
  if (typeof value === 'boolean') {
    if (key in el) el[key] = value;
    else if (value) el.setAttribute(key, '');
    return;
  }
  if (key in el) {
    try { el[key] = value; return; } catch { /* read-only property: fall back to the attribute */ }
  }
  el.setAttribute(key, String(value));
}

export function append(el, children) {
  for (const c of children) {
    if (c === null || c === undefined || c === false || c === true) continue;
    if (Array.isArray(c)) append(el, c);
    else if (c instanceof Node) el.appendChild(c);
    else el.appendChild(document.createTextNode(String(c)));
  }
  return el;
}

function isProps(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) && !(value instanceof Node);
}

/** h('div', {class: 'card', onClick}, 'text', child, [more]) */
export function h(tag, props, ...children) {
  if (!isProps(props)) {
    children.unshift(props);
    props = {};
  }
  const isSvg = SVG_TAGS.has(tag);
  const el = isSvg ? document.createElementNS(SVG_NS, tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(props)) setProp(el, key, value, isSvg);
  return append(el, children);
}

/** Constant icon from icons.js (unknown names render a dot). */
export function icon(name, { size = 20, className = '', label = null, strokeWidth = null } = {}) {
  const el = document.createElementNS(SVG_NS, 'svg');
  el.setAttribute('viewBox', '0 0 24 24');
  el.setAttribute('width', String(size));
  el.setAttribute('height', String(size));
  el.setAttribute('fill', 'none');
  el.setAttribute('stroke', 'currentColor');
  el.setAttribute('stroke-width', String(strokeWidth || 1.75));
  el.setAttribute('stroke-linecap', 'round');
  el.setAttribute('stroke-linejoin', 'round');
  el.setAttribute('focusable', 'false');
  el.setAttribute('class', cx('icon', `icon-${name}`, className));
  if (label) {
    el.setAttribute('role', 'img');
    el.setAttribute('aria-label', label);
  } else {
    el.setAttribute('aria-hidden', 'true');
  }
  el.innerHTML = ICONS[name] || ICONS.dot; // constant markup only (see icons.js)
  return el;
}

export function clear(el) {
  el.replaceChildren();
  return el;
}

export function mount(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

let counter = 0;
export function uid(prefix = 'it') {
  counter += 1;
  return `${prefix}-${counter}`;
}

export function listen(target, type, fn, options) {
  target.addEventListener(type, fn, options);
  return () => target.removeEventListener(type, fn, options);
}

export function debounce(fn, ms = 250) {
  let timer = null;
  const wrapped = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
  wrapped.cancel = () => clearTimeout(timer);
  return wrapped;
}

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Collects teardown callbacks of a view or component. */
export function scope() {
  const fns = [];
  let alive = true;
  return {
    get alive() { return alive; },
    add(fn) { if (typeof fn === 'function') fns.push(fn); return fn; },
    destroy() {
      alive = false;
      while (fns.length) {
        try { fns.pop()(); } catch (err) { console.warn(err); }
      }
    },
  };
}

export function isTypingTarget(el) {
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
}

export function instagramUrl(username) {
  return `https://www.instagram.com/${encodeURIComponent(username || '')}/`;
}
