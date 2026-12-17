// Avatar served by the local proxy (/api/avatar/{pk}); falls back to initials.
import { h } from '../h.js';
import { avatarUrl } from '../api.js';

function hue(seed) {
  let x = 7;
  for (const c of String(seed || '?')) x = (x * 31 + c.charCodeAt(0)) % 360;
  return x;
}

function initials(acc) {
  const source = (acc.full_name || acc.username || '?').trim();
  const words = source.replace(/[^\p{L}\p{N}\s]/gu, ' ').split(/\s+/).filter(Boolean);
  if (words.length >= 2) return (Array.from(words[0])[0] + Array.from(words[1])[0]).toUpperCase();
  const word = words[0] || acc.username || '?';
  return Array.from(word).slice(0, 2).join('').toUpperCase();
}

/** avatar(account, size, {ring}) — account needs pk (+ avatar url, username / full_name). */
export function avatar(acc, size = 40, { ring = false, className } = {}) {
  const account = acc || {};
  const wrap = h('span', {
    class: ['avatar', ring && 'avatar-ring', account.status === 'not_found' && 'is-gone', className],
    style: { '--size': `${size}px`, '--hue': hue(account.pk || account.username) },
  });
  const fallback = () => wrap.replaceChildren(h('span', { class: 'avatar-fallback', 'aria-hidden': 'true' }, initials(account)));
  const src = account.avatar || (account.pk ? avatarUrl(account.pk) : null);
  if (src) {
    const img = h('img', {
      class: 'avatar-img', src, alt: '', width: size, height: size, loading: 'lazy', decoding: 'async', draggable: false,
    });
    img.addEventListener('error', fallback, { once: true });
    wrap.append(img);
  } else {
    fallback();
  }
  return wrap;
}
