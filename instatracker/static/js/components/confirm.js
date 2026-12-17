// Confirmation dialog for destructive or important actions. Resolves true/false.
import { h, icon } from '../h.js';
import { openModal } from './modal.js';

export function confirmDialog({
  title, message, details, confirmLabel = 'Confirmer', cancelLabel = 'Annuler', danger = false, iconName,
} = {}) {
  return new Promise((resolve) => {
    let result = false;
    let entry = null;
    const cancelBtn = h('button', { type: 'button', class: 'btn btn-secondary', onClick: () => entry.close() }, cancelLabel);
    const okBtn = h('button', {
      type: 'button',
      class: ['btn', danger ? 'btn-danger' : 'btn-primary'],
      onClick: () => { result = true; entry.close(); },
    }, confirmLabel);
    entry = openModal({
      size: 'sm',
      header: false,
      className: 'confirm',
      ariaLabel: title,
      content: h('div', { class: 'confirm-body' },
        h('span', { class: ['confirm-icon', danger ? 'tone-danger' : 'tone-accent'] },
          icon(iconName || (danger ? 'trash' : 'question'), { size: 24 })),
        h('div', { class: 'confirm-text' },
          h('h2', { class: 'confirm-title' }, title),
          message ? h('p', { class: 'confirm-msg' }, message) : null,
          details || null)),
      footer: [cancelBtn, okBtn],
      initialFocus: danger ? cancelBtn : okBtn,
      onClose: () => resolve(result),
    });
  });
}
