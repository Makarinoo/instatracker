// #/profils — watched profiles: add form, cards with scan / auto-scan / remove.
import { h, icon, instagramUrl } from '../h.js';
import * as api from '../api.js';
import { state, bind, refreshTargets, watchedTargets, isConnected, mePk } from '../state.js';
import { links } from '../links.js';
import { num, relative, count } from '../format.js';
import { scanStatus } from '../labels.js';
import { pageHead, button, badge, switchToggle, withBusy } from '../components/controls.js';
import { avatar } from '../components/avatar.js';
import { verifiedMark } from '../components/userRow.js';
import { deltaChip } from '../components/deltaChip.js';
import { menuButton } from '../components/menu.js';
import { emptyState } from '../components/emptyState.js';
import { confirmDialog } from '../components/confirm.js';
import { scanAction } from '../components/scanButton.js';
import { showError, toast } from '../components/toast.js';

let highlightPk = null;

async function removeTarget(t) {
  const ok = await confirmDialog({
    title: `Ne plus surveiller @${t.username} ?`,
    message: 'Ses scans et son historique seront supprimés d’InstaTracker. Rien ne change sur Instagram.',
    confirmLabel: 'Retirer',
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteTarget(t.pk);
    toast.success(`@${t.username} ne fait plus partie de tes profils surveillés.`);
    await refreshTargets();
  } catch (err) {
    showError(err);
  }
}

function countLink(pk, list, value, label, delta, opts = {}) {
  return h('a', { class: 'pcard-count', href: links.list(pk, list) },
    h('span', { class: 'pcard-count-value' }, num(value)),
    h('span', { class: 'pcard-count-label' }, label),
    delta !== null && delta !== undefined ? deltaChip(delta, { size: 'sm', ...opts }) : null);
}

function profileCard(t, { onAutoChange } = {}) {
  const summary = t.display_scan?.summary;
  const followers = summary?.followers ?? t.followers_count;
  const following = summary?.following ?? t.following_count;
  const locked = !t.is_accessible;
  const last = t.last_scan;
  const st = last ? scanStatus(last) : null;
  const relChips = [
    t.followed_by_viewer === true ? badge('Tu suis ce compte', 'accent', 'userCheck') : null,
    t.follows_viewer === true ? badge('Te suit', 'success', 'userPlus') : null,
  ].filter(Boolean);

  const menu = menuButton({
    label: `Actions pour @${t.username}`,
    iconName: 'moreVertical',
    items: () => [
      { label: 'Voir le tableau de bord', icon: 'dashboard', href: links.dashboard(t.pk) },
      { label: 'Comparer avec mon compte', icon: 'compare', href: links.compare(mePk(), t.pk), disabled: !mePk() },
      { label: 'Ouvrir sur Instagram', icon: 'external', href: instagramUrl(t.username), external: true },
      'separator',
      { label: 'Retirer de mes profils', icon: 'trash', danger: true, onSelect: () => removeTarget(t) },
    ],
  });

  const autoSwitch = switchToggle({
    label: 'Scan auto',
    checked: Boolean(t.auto_scan),
    compact: true,
    disabled: locked,
    onChange: async (v) => {
      try {
        const updated = await api.patchTarget(t.pk, { auto_scan: v });
        t.auto_scan = Boolean(updated?.auto_scan ?? v);
        onAutoChange?.();
        toast.success(v ? `@${t.username} sera inclus dans le scan automatique.` : `@${t.username} ne sera plus scanné automatiquement.`, { duration: 3000 });
        return true;
      } catch (err) {
        showError(err);
        return false;
      }
    },
  });

  const body = locked
    ? h('div', { class: 'pcard-locked' },
      h('span', { class: 'pcard-lock-icon' }, icon('lock', { size: 22 })),
      h('p', { class: 'pcard-lock-title' }, 'Profil privé — abonne-toi pour le suivre'),
      h('p', { class: 'pcard-lock-text' }, 'Dès que ta demande sera acceptée sur Instagram, relance un scan.'))
    : h('div', { class: 'pcard-counts' },
      countLink(t.pk, 'followers', followers, 'abonnés', t.deltas?.followers),
      countLink(t.pk, 'following', following, 'abonnements', t.deltas?.following, { neutral: true }));

  return h('article', { class: ['card', 'pcard', locked && 'is-locked', highlightPk === t.pk && 'is-new'], 'data-pk': t.pk },
    h('div', { class: 'pcard-head' },
      h('a', { class: 'pcard-id', href: links.dashboard(t.pk) },
        avatar(t, 52, { ring: true }),
        h('span', { class: 'pcard-names' },
          h('span', { class: 'pcard-username' }, `@${t.username}`, t.is_verified ? verifiedMark(16) : null),
          t.full_name ? h('span', { class: 'pcard-fullname' }, t.full_name) : null)),
      menu),
    h('div', { class: 'pcard-badges' },
      t.is_private ? badge('Privé', 'neutral', 'lock') : badge('Public', 'neutral', 'eye'),
      relChips,
      t.new_events ? badge(`${num(t.new_events)} ${t.new_events > 1 ? 'changements à voir' : 'changement à voir'}`, 'accent', 'sparkles') : null),
    body,
    h('p', { class: 'pcard-last' },
      icon('clock', { size: 14 }),
      last
        ? h('span', {}, `Dernier scan ${relative(last.finished_at || last.started_at)} · `, h('span', { class: `tone-text-${st.tone}` }, st.label))
        : h('span', {}, 'Jamais scanné')),
    h('div', { class: 'pcard-foot' },
      autoSwitch,
      h('div', { class: 'pcard-actions' },
        scanAction(t.pk, {
          label: locked ? 'Réessayer' : last ? 'Scanner' : 'Premier scan',
          size: 'sm',
          variant: last || locked ? 'secondary' : 'primary',
        }),
        button({ label: 'Voir', icon: 'arrowRight', size: 'sm', variant: 'ghost', href: links.dashboard(t.pk) }))));
}

function addForm(onAdded) {
  const input = h('input', {
    type: 'text',
    class: 'input',
    placeholder: '@pseudo ou lien du profil',
    'aria-label': 'Pseudo ou lien du profil Instagram à surveiller',
    autocomplete: 'off',
    spellcheck: false,
    enterkeyhint: 'go',
  });
  const error = h('p', { class: 'field-error', role: 'alert', hidden: true });
  const submit = button({ label: 'Ajouter', icon: 'plus', variant: 'primary', type: 'submit' });
  const canAdd = isConnected();
  const form = h('form', { class: 'add-form', novalidate: true },
    h('div', { class: 'add-row' },
      h('label', { class: 'input-wrap add-input' }, icon('at', { size: 18 }), input),
      submit),
    error,
    h('p', { class: 'field-hint' }, canAdd
      ? 'Un profil public, ou un profil privé auquel tu es abonné. InstaTracker vérifie qu’il existe (une seule requête).'
      : 'Connecte-toi à Instagram pour ajouter un profil.'));
  input.disabled = !canAdd;
  submit.disabled = !canAdd;
  const clearError = () => { error.hidden = true; input.removeAttribute('aria-invalid'); };
  input.addEventListener('input', clearError);
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const value = input.value.trim();
    if (!value) {
      error.replaceChildren(icon('alertCircle', { size: 16 }), h('span', {}, 'Écris un pseudo (par exemple @lea.voyages) ou colle le lien du profil.'));
      error.hidden = false;
      input.setAttribute('aria-invalid', 'true');
      input.focus();
      return;
    }
    withBusy(submit, async () => {
      try {
        const t = await api.addTarget(value);
        input.value = '';
        clearError();
        highlightPk = t.pk;
        toast.success(`@${t.username} ajouté à tes profils surveillés.`, {
          action: t.is_accessible ? { label: 'Voir', href: links.dashboard(t.pk) } : null,
        });
        await refreshTargets();
        onAdded?.(t);
      } catch (err) {
        if (err.kind === 'unreachable') return;
        error.replaceChildren(icon('alertCircle', { size: 16 }), h('span', {}, err.message));
        error.hidden = false;
        input.setAttribute('aria-invalid', 'true');
        input.focus();
      }
    });
  });
  return h('section', { class: 'card add-card' },
    h('div', { class: 'add-card-text' },
      h('h2', { class: 'card-title' }, 'Surveiller un profil'),
      h('p', { class: 'card-sub' }, 'Suis l’évolution des abonnés d’un autre compte : qui le suit, qui le quitte, qui il suit.')),
    form);
}

export default {
  title: 'Profils surveillés',
  async mount(page) {
    const grid = h('div', { class: 'cards-grid profiles-grid' });
    const counter = h('p', { class: 'section-lead' });
    function renderCounter() {
      const watched = watchedTargets();
      counter.replaceChildren(watched.length
        ? h('span', {}, h('strong', {}, count(watched.length, 'profil surveillé', 'profils surveillés')), ` · ${watched.filter((t) => t.auto_scan).length} en scan automatique`)
        : '');
    }
    function render() {
      const watched = watchedTargets();
      renderCounter();
      if (!watched.length) {
        grid.replaceChildren(emptyState({
          size: 'lg',
          iconName: 'users',
          title: 'Aucun profil surveillé pour l’instant',
          text: 'Ajoute un compte ci-dessus : une amie, une marque, un concurrent… Tu verras ses abonnés arriver et partir, comme pour ton compte.',
          className: 'grid-span',
        }));
        return;
      }
      grid.replaceChildren(...watched.map((t) => profileCard(t, { onAutoChange: renderCounter })));
      if (highlightPk) {
        const el = grid.querySelector(`[data-pk="${CSS.escape(highlightPk)}"]`);
        el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        setTimeout(() => { highlightPk = null; }, 2500);
      }
    }
    page.append(
      pageHead({ title: 'Profils surveillés', subtitle: 'Les comptes dont InstaTracker suit les abonnés et les abonnements, en plus du tien.' }),
      addForm(),
      counter,
      grid,
    );
    if (!state.targetsLoaded) await refreshTargets().catch(() => {});
    render();
    bind(page, 'targets', render);
    return { refresh: render };
  },
};
