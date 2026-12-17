// Drag & drop zone (or click / keyboard) for the official Instagram export.
import { h, icon } from '../h.js';
import { spinner } from './controls.js';
import { toast } from './toast.js';

export function dropzone({ accept = '.zip,.json', title = 'Dépose ton fichier ici', hint, onFile, onReject } = {}) {
  const extensions = accept.split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  const input = h('input', { type: 'file', accept, class: 'visually-hidden', tabindex: '-1', 'aria-hidden': 'true' });
  const titleEl = h('p', { class: 'dropzone-title' }, title);
  const hintEl = h('p', { class: 'dropzone-hint' }, hint || '');
  const art = h('span', { class: 'dropzone-art' }, icon('upload', { size: 26 }));
  const zone = h('div', {
    class: 'dropzone',
    role: 'button',
    tabindex: '0',
    'aria-label': `${title}. Ou appuie sur Entrée pour choisir un fichier.`,
  }, art, titleEl, hintEl, h('span', { class: 'btn btn-secondary btn-sm dropzone-btn', 'aria-hidden': 'true' }, icon('file', { size: 16 }), 'Choisir un fichier'));

  let busy = false;

  function pick(file) {
    if (!file || busy) return;
    const name = file.name.toLowerCase();
    if (extensions.length && !extensions.some((ext) => name.endsWith(ext))) {
      const message = /\.html?$/.test(name)
        ? 'Ton export est au format HTML. Redemande-le au format JSON (voir le guide ci-dessus).'
        : `Ce fichier n'est pas au bon format : choisis un fichier ${extensions.join(' ou ')}.`;
      if (onReject) onReject(message);
      else toast.error(message);
      return;
    }
    onFile?.(file);
  }

  zone.addEventListener('click', () => { if (!busy) input.click(); });
  zone.addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && !busy) {
      e.preventDefault();
      input.click();
    }
  });
  input.addEventListener('change', () => {
    const file = input.files?.[0];
    input.value = '';
    pick(file);
  });
  let depth = 0;
  zone.addEventListener('dragenter', (e) => { e.preventDefault(); depth += 1; zone.classList.add('is-over'); });
  zone.addEventListener('dragover', (e) => { e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'; });
  zone.addEventListener('dragleave', () => { depth = Math.max(0, depth - 1); if (!depth) zone.classList.remove('is-over'); });
  zone.addEventListener('drop', (e) => {
    e.preventDefault();
    depth = 0;
    zone.classList.remove('is-over');
    pick(e.dataTransfer?.files?.[0]);
  });

  const wrap = h('div', { class: 'dropzone-wrap' }, zone, input);
  wrap.setBusy = (value, label = 'Import en cours…') => {
    busy = value;
    zone.classList.toggle('is-busy', value);
    zone.setAttribute('aria-busy', String(value));
    art.replaceChildren(value ? spinner(26) : icon('upload', { size: 26 }));
    titleEl.textContent = value ? label : title;
  };
  return wrap;
}
