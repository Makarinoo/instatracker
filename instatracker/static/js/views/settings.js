// #/parametres[/section] — account, scan speed, lost accounts, automatic scan,
// official export import, whitelist, display, data.
import { h, icon, debounce, mount } from '../h.js';
import * as api from '../api.js';
import {
  state, emit, bind, refreshSession, refreshSettings, refreshSchedule, refreshImport, refreshTargets,
  isConnected, isDemo, meTarget, addJob, setSessionProblem,
} from '../state.js';
import { links } from '../links.js';
import { replaceRoute } from '../router.js';
import { num, count, dateTime, nextRun, relative, approxDuration } from '../format.js';
import { applyTheme } from '../theme.js';
import {
  pageHead, button, badge, callout, switchToggle, segmented, withBusy, spinner,
} from '../components/controls.js';
import { avatar } from '../components/avatar.js';
import { userRow, igLink, rowList } from '../components/userRow.js';
import { emptyState } from '../components/emptyState.js';
import { dropzone } from '../components/dropzone.js';
import { confirmDialog } from '../components/confirm.js';
import { reconnect } from '../components/shell.js';
import { showError, toast } from '../components/toast.js';
import { pollSoon } from '../poll.js';
import { estimateScanSeconds } from './dashboard.js';

const SECTIONS = [
  { id: 'compte', label: 'Compte Instagram', icon: 'user' },
  { id: 'vitesse', label: 'Vitesse des scans', icon: 'gauge' },
  { id: 'comptes-perdus', label: 'Comptes perdus', icon: 'userMinus' },
  { id: 'scan-auto', label: 'Scan automatique', icon: 'calendarClock' },
  { id: 'export', label: 'Export Instagram', icon: 'archive' },
  { id: 'liste-blanche', label: 'Liste blanche', icon: 'star' },
  { id: 'affichage', label: 'Affichage', icon: 'monitor' },
  { id: 'donnees', label: 'Données', icon: 'database' },
];

const SPEED_INFO = {
  prudent: { icon: 'shield', text: 'Le plus discret. Idéal si Instagram t’a déjà demandé de ralentir.' },
  normal: { icon: 'gauge', text: 'L’équilibre recommandé entre rapidité et discrétion.' },
  rapide: { icon: 'zap', text: 'Plus rapide, mais un peu plus visible pour Instagram.' },
};

const EXPORT_KINDS = {
  follower: ['abonné', 'abonnés'],
  following: ['abonnement', 'abonnements'],
  pending_sent: ['demande envoyée', 'demandes envoyées'],
  recent_request: ['demande récente', 'demandes récentes'],
  recently_unfollowed: ['désabonnement récent', 'désabonnements récents'],
  close_friend: ['ami proche', 'amis proches'],
  blocked: ['compte bloqué', 'comptes bloqués'],
  restricted: ['compte restreint', 'comptes restreints'],
  hide_story_from: ['story masquée', 'stories masquées'],
};

const GUIDE = [
  ['Sur Instagram (appli ou instagram.com), ouvre ton profil → menu ☰ ', '« Paramètres et activité »', ' → ', '« Espace Comptes »', '.'],
  ['Va dans ', '« Vos informations et autorisations »', ' → ', '« Exporter vos informations »', ' (anciennement « Télécharger vos informations »).'],
  ['Touche ', '« Créer une exportation »', ', puis choisis ton profil Instagram.'],
  ['Choisis ', '« Exporter vers l’appareil »', '.'],
  ['', '« Personnaliser les informations »', ' : décoche tout et coche uniquement ', '« Abonnés et abonnements »', ' (rubrique « Connexions »). Pas besoin des photos ni des messages : l’export sera prêt bien plus vite.'],
  ['', '« Plage de dates »', ' : choisis ', '« Depuis le début »', ' — sinon il manquera des abonnés.'],
  ['', '« Format »', ' : choisis ', 'JSON', ' (pas HTML).'],
  ['Touche ', '« Lancer l’exportation »', '. Instagram te prévient (notification ou e-mail) quand c’est prêt : souvent quelques minutes, parfois quelques heures.'],
  ['Reviens dans « Exporter vos informations » et ', 'télécharge le fichier .zip', ' (le lien reste valable 4 jours ; Instagram peut redemander ton mot de passe).'],
  ['', 'Dépose le .zip tel quel ici', ' : pas besoin de le décompresser.'],
];

function guideStep(parts) {
  // Odd indexes are the labels shown in bold.
  return h('li', {}, parts.map((p, i) => (i % 2 ? h('strong', {}, p) : p)));
}

function savedFlash(el) {
  el.textContent = 'Enregistré ✓';
  el.classList.add('is-visible');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('is-visible'), 1800);
}

async function saveSettings(values, flashEl) {
  try {
    const res = await api.patchSettings(values);
    state.settings = res?.settings || { ...state.settings, ...values };
    if (res?.speed_presets) state.speedPresets = res.speed_presets;
    emit('settings', state.settings);
    if (flashEl) savedFlash(flashEl);
    return true;
  } catch (err) {
    showError(err);
    return false;
  }
}

function section(id, title, subtitle, children) {
  const flash = h('span', { class: 'saved-flash', 'aria-live': 'polite' });
  const meta = SECTIONS.find((s) => s.id === id);
  const el = h('section', { class: 'card set-section', id: `set-${id}`, 'aria-labelledby': `set-${id}-title` },
    h('div', { class: 'card-head' },
      h('span', { class: 'card-icon tone-accent' }, icon(meta?.icon || 'settings', { size: 18 })),
      h('div', { class: 'card-titles' },
        h('h2', { class: 'card-title', id: `set-${id}-title` }, title),
        subtitle ? h('p', { class: 'card-sub' }, subtitle) : null),
      flash),
    h('div', { class: 'card-body' }));
  const body = el.querySelector('.card-body');
  const fill = typeof children === 'function' ? children(flash, body) : children;
  if (fill) body.append(...[].concat(fill).filter(Boolean));
  return el;
}

// ------------------------------------------------------------- account --
function accountBody(flash, body) {
  const result = h('div', { class: 'check-result', 'aria-live': 'polite' });
  function render() {
    const s = state.session;
    if (!isConnected() || !s?.user) {
      const login = button({ label: 'Se connecter à Instagram', icon: 'login', variant: 'primary' });
      login.addEventListener('click', () => reconnect('login', login));
      body.replaceChildren(
        h('p', { class: 'set-text' }, 'Aucun compte connecté. Une fenêtre Instagram s’ouvrira : tu y tapes ton mot de passe, InstaTracker ne le voit jamais.'),
        h('div', { class: 'set-actions' }, login));
      return;
    }
    const u = s.user;
    const check = button({ label: 'Vérifier la connexion', icon: 'shield', variant: 'secondary' });
    const openIg = button({ label: 'Ouvrir Instagram', icon: 'external', variant: 'ghost', title: 'Pour valider une vérification de sécurité demandée par Instagram' });
    const out = button({ label: 'Se déconnecter', icon: 'logout', variant: 'danger-ghost' });
    check.addEventListener('click', () => withBusy(check, async () => {
      try {
        const r = await api.checkSession();
        if (r?.valid) {
          setSessionProblem(null);
          result.replaceChildren(callout({ tone: 'success', message: `Connexion valide${r.user ? ` : @${r.user.username}` : ''}. Tout fonctionne.` }));
        } else {
          const kind = r?.error?.kind;
          if (kind === 'login_required' || kind === 'checkpoint') setSessionProblem(kind);
          const fix = button({ label: kind === 'checkpoint' ? 'Ouvrir Instagram' : 'Se reconnecter', icon: kind === 'checkpoint' ? 'external' : 'login', size: 'sm', variant: 'primary' });
          fix.addEventListener('click', () => reconnect(kind === 'checkpoint' ? 'open' : 'login', fix));
          result.replaceChildren(callout({ tone: 'danger', title: 'La connexion ne fonctionne plus', message: r?.error?.message || 'Instagram a refusé la session.', actions: [fix] }));
        }
      } catch (err) {
        showError(err);
      }
    }));
    openIg.addEventListener('click', () => reconnect('open', openIg));
    out.addEventListener('click', async () => {
      const ok = await confirmDialog({
        title: 'Se déconnecter d’Instagram ?',
        message: 'InstaTracker oubliera ta session. Tes scans et ton historique restent sur ton ordinateur ; tu pourras te reconnecter quand tu veux.',
        confirmLabel: 'Se déconnecter',
        danger: true,
        iconName: 'logout',
      });
      if (!ok) return;
      await withBusy(out, async () => {
        try {
          await api.logout();
          await refreshSession();
          setSessionProblem(null);
          toast.success('Déconnecté. Tes données restent sur ton ordinateur.');
          render();
        } catch (err) {
          showError(err);
        }
      });
    });
    const problem = state.sessionProblem;
    mount(body,
      isDemo() ? callout({ tone: 'accent', iconName: 'sparkles', title: 'Mode démo', message: 'Compte fictif : aucune connexion à Instagram, rien ne sort de ton ordinateur.' }) : null,
      h('div', { class: 'account-card' },
        avatar(u, 56, { ring: true }),
        h('div', { class: 'account-card-text' },
          h('p', { class: 'account-card-name' }, `@${u.username}`),
          u.full_name ? h('p', { class: 'muted' }, u.full_name) : null,
          u.followers_count !== null && u.followers_count !== undefined
            ? h('p', { class: 'account-card-counts' }, `${count(u.followers_count, 'abonné', 'abonnés')} · ${count(u.following_count ?? 0, 'abonnement', 'abonnements')}`)
            : null),
        problem
          ? badge(problem === 'checkpoint' ? 'Vérification demandée' : 'Session expirée', 'danger', 'alertCircle')
          : badge('Connecté', 'success', 'checkCircle')),
      h('div', { class: 'set-actions' }, check, openIg, h('span', { class: 'spacer' }), out),
      result);
  }
  bind(body, 'session', render);
  bind(body, 'sessionProblem', render);
  render();
  return null;
}

// --------------------------------------------------------------- speed --
function speedBody(flash) {
  const me = meTarget();
  const f = me?.display_scan?.summary?.followers ?? me?.followers_count ?? 0;
  const g = me?.display_scan?.summary?.following ?? me?.following_count ?? 0;
  const presets = state.speedPresets.length ? state.speedPresets : [
    { key: 'prudent', label: 'Prudent', min_delay: 2.5, max_delay: 6 },
    { key: 'normal', label: 'Normal', min_delay: 1.2, max_delay: 3.2 },
    { key: 'rapide', label: 'Rapide', min_delay: 0.6, max_delay: 1.6 },
  ];
  let current = state.settings?.scan_speed || 'normal';
  const cards = presets.map((p) => {
    const info = SPEED_INFO[p.key] || { icon: 'gauge', text: '' };
    const card = h('button', {
      type: 'button',
      role: 'radio',
      class: 'radio-card',
      'aria-checked': String(p.key === current),
      tabindex: p.key === current ? '0' : '-1',
    },
    h('span', { class: 'radio-card-head' }, h('span', { class: 'radio-card-icon' }, icon(info.icon, { size: 20 })), h('span', { class: 'radio-card-title' }, p.label), h('span', { class: 'radio-dot' })),
    h('span', { class: 'radio-card-text' }, info.text),
    h('span', { class: 'radio-card-meta' },
      icon('clock', { size: 14 }),
      f || g ? `${approxDuration(estimateScanSeconds(f, g, p.key))} pour ton compte` : `${p.min_delay}–${p.max_delay} s entre deux requêtes`));
    card.addEventListener('click', () => select(p.key, card));
    return card;
  });
  async function select(key, cardEl) {
    if (key === current) return;
    const prev = current;
    current = key;
    cards.forEach((c, i) => { c.setAttribute('aria-checked', String(presets[i].key === key)); c.tabIndex = presets[i].key === key ? 0 : -1; });
    const ok = await saveSettings({ scan_speed: key }, flash);
    if (!ok) {
      current = prev;
      cards.forEach((c, i) => { c.setAttribute('aria-checked', String(presets[i].key === prev)); c.tabIndex = presets[i].key === prev ? 0 : -1; });
    } else {
      cardEl?.focus();
    }
  }
  const group = h('div', { class: 'radio-cards', role: 'radiogroup', 'aria-label': 'Vitesse des scans' }, cards);
  group.addEventListener('keydown', (e) => {
    const dir = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (!dir) return;
    e.preventDefault();
    const i = presets.findIndex((p) => p.key === current);
    const next = (i + dir + presets.length) % presets.length;
    select(presets[next].key, cards[next]);
  });
  return [
    group,
    h('p', { class: 'set-note' }, icon('info', { size: 14 }), ' Des pauses aléatoires imitent quelqu’un qui fait défiler ses listes. Si Instagram demande de ralentir, InstaTracker attend tout seul puis reprend.'),
  ];
}

// --------------------------------------------------------- lost checks --
function lostBody(flash) {
  const s = state.settings || {};
  const input = h('input', { type: 'number', class: 'input input-number', min: 1, max: 200, step: 1, value: s.lost_check_max ?? 40, 'aria-label': 'Nombre maximum de vérifications par scan' });
  const saveMax = debounce(async () => {
    const v = Math.max(1, Math.min(200, Math.round(Number(input.value) || 0)));
    input.value = String(v);
    if (v !== state.settings?.lost_check_max) await saveSettings({ lost_check_max: v }, flash);
  }, 600);
  input.addEventListener('input', saveMax);
  input.addEventListener('blur', () => saveMax());
  const field = h('div', { class: ['inline-field', !s.lost_check_enabled && 'is-disabled'] },
    h('label', { class: 'field-label' }, 'Vérifications au maximum par scan'),
    input,
    h('p', { class: 'field-hint' }, 'Une requête par compte perdu ; au-delà, ils sont marqués « non vérifié ».'));
  input.disabled = !s.lost_check_enabled;
  return [
    switchToggle({
      label: 'Vérifier si les comptes perdus existent encore',
      hint: 'Distingue « s’est désabonné » de « compte introuvable » (désactivé, supprimé, ou il t’a bloqué).',
      checked: Boolean(s.lost_check_enabled),
      onChange: async (v) => {
        const ok = await saveSettings({ lost_check_enabled: v }, flash);
        if (ok) {
          input.disabled = !v;
          field.classList.toggle('is-disabled', !v);
        }
        return ok;
      },
    }),
    field,
  ];
}

// -------------------------------------------------------------- schedule --
const SCHEDULE_KEYS = ['schedule_enabled', 'schedule_time', 'schedule_random_minutes', 'schedule_include_watched', 'notify_enabled', 'notify_only_changes'];

function scheduleBody(flash, body) {
  async function save(values) {
    const current = state.schedule?.settings || {};
    const payload = {};
    SCHEDULE_KEYS.forEach((k) => { if (current[k] !== undefined) payload[k] = current[k]; });
    Object.assign(payload, values);
    try {
      const res = await api.putSchedule(payload);
      state.schedule = res;
      if (state.settings) Object.assign(state.settings, res?.settings || {});
      emit('schedule', res);
      savedFlash(flash);
      renderStatus();
      return true;
    } catch (err) {
      showError(err);
      return false;
    }
  }

  const status = h('div', { class: 'schedule-status' });
  function renderStatus() {
    const sch = state.schedule;
    if (!sch) return;
    const set = sch.settings || {};
    const task = sch.task;
    let node;
    if (!set.schedule_enabled) {
      node = h('p', { class: 'muted' }, icon('calendarClock', { size: 16 }), ' Désactivé : les scans se lancent seulement quand tu cliques sur « Scanner ».');
    } else if (task?.demo) {
      node = h('p', {}, icon('sparkles', { size: 16 }), ` Mode démo : réglage enregistré pour ${set.schedule_time}, sans tâche Windows.`);
    } else if (task && task.exists) {
      const last = task.last_run
        ? ` · dernier scan auto ${relative(task.last_run)} (${task.last_result === 0 || task.last_result === null ? 'réussi' : `code ${task.last_result}`})`
        : '';
      node = h('p', {}, icon('checkCircle', { size: 16, className: 'text-success' }), h('strong', {}, ` Prochain scan : ${task.next_run ? nextRun(task.next_run) : `chaque jour vers ${set.schedule_time}`}`), last);
    } else {
      node = h('p', { class: 'text-warning' }, icon('alert', { size: 16 }), ' La tâche Windows n’a pas été trouvée. Désactive puis réactive le scan automatique pour la recréer.');
    }
    status.replaceChildren(node);
  }

  function render() {
    const sch = state.schedule;
    if (!sch) {
      body.replaceChildren(h('p', { class: 'muted' }, spinner(16), ' Chargement…'));
      return;
    }
    if (!sch.supported) {
      body.replaceChildren(callout({ tone: 'info', message: 'Le scan automatique utilise le Planificateur de tâches de Windows : il n’est pas disponible sur ce système. Tu peux toujours scanner à la main.' }));
      return;
    }
    const set = sch.settings || {};
    const time = h('input', { type: 'time', class: 'input input-time', value: set.schedule_time || '19:00', 'aria-label': 'Heure du scan automatique' });
    time.addEventListener('change', () => { if (time.value) save({ schedule_time: time.value }); });
    const delay = segmented({
      label: 'Décalage aléatoire',
      size: 'sm',
      value: Number(set.schedule_random_minutes ?? 60),
      options: [{ value: 0, label: 'Aucun' }, { value: 30, label: '30 min' }, { value: 60, label: '1 h' }, { value: 120, label: '2 h' }],
      onChange: (v) => save({ schedule_random_minutes: v }),
    });
    const onlyChanges = switchToggle({
      label: 'Seulement s’il y a du nouveau',
      hint: 'Pas de notification quand rien n’a changé.',
      checked: Boolean(set.notify_only_changes),
      disabled: !set.notify_enabled,
      onChange: (v) => save({ notify_only_changes: v }),
    });
    const testBtn = button({ label: 'Tester la notification', icon: 'bell', variant: 'secondary', size: 'sm' });
    testBtn.addEventListener('click', () => withBusy(testBtn, async () => {
      try {
        const r = await api.testNotification();
        if (r?.ok) toast.success('Notification envoyée : regarde en bas à droite de ton écran.');
        else toast.warning(r?.message || 'La notification n’a pas pu s’afficher (notifications Windows désactivées ?).');
      } catch (err) { showError(err); }
    }));
    const runBtn = button({ label: 'Lancer maintenant', icon: 'play', variant: 'secondary', size: 'sm', title: 'Scanner ton compte et les profils en scan auto, tout de suite' });
    runBtn.addEventListener('click', () => withBusy(runBtn, async () => {
      try {
        const r = await api.runNow();
        const jobs = r?.jobs || [];
        jobs.forEach(addJob);
        pollSoon();
        toast.success(jobs.length ? `${count(jobs.length, 'scan lancé', 'scans lancés')}.` : 'Rien à scanner pour le moment.');
      } catch (err) { showError(err); }
    }));
    mount(body,
      sch.task?.demo ? callout({ tone: 'accent', iconName: 'sparkles', message: 'Mode démo : tes réglages sont enregistrés, mais aucune tâche Windows n’est créée.' }) : null,
      switchToggle({
        label: 'Scanner automatiquement chaque jour',
        hint: 'Une tâche Windows lance le scan à l’heure choisie, même si l’onglet est fermé (il faut juste que ta session Windows soit ouverte).',
        checked: Boolean(set.schedule_enabled),
        onChange: async (v) => { const ok = await save({ schedule_enabled: v }); if (ok) render(); return ok; },
      }),
      h('div', { class: ['schedule-grid', !set.schedule_enabled && 'is-disabled'] },
        h('div', { class: 'inline-field' }, h('label', { class: 'field-label' }, 'Heure'), time),
        h('div', { class: 'inline-field' }, h('span', { class: 'field-label' }, 'Décalage aléatoire'), delay,
          h('p', { class: 'field-hint' }, 'Le scan démarre un peu plus tard, au hasard : c’est plus naturel.'))),
      switchToggle({
        label: 'Inclure les profils surveillés',
        hint: 'Seulement ceux pour lesquels « Scan auto » est activé.',
        checked: Boolean(set.schedule_include_watched),
        onChange: (v) => save({ schedule_include_watched: v }),
      }),
      switchToggle({
        label: 'Notification Windows après le scan',
        hint: 'Exemple : « −2 abonnés : @x, @y ». Un clic ouvre InstaTracker.',
        checked: Boolean(set.notify_enabled),
        onChange: async (v) => {
          const ok = await save({ notify_enabled: v });
          if (ok) {
            onlyChanges.button.disabled = !v;
          }
          return ok;
        },
      }),
      onlyChanges,
      status,
      h('div', { class: 'set-actions' }, testBtn, runBtn));
    renderStatus();
  }
  bind(body, 'schedule', () => renderStatus());
  render();
  if (!state.schedule) refreshSchedule().then(render).catch((err) => { body.replaceChildren(callout({ tone: 'danger', message: err.message })); });
  return null;
}

// ----------------------------------------------------------------- export --
function importSummaryView(imp, onDeleted) {
  const counts = imp.counts || {};
  const chips = Object.entries(counts).filter(([, n]) => n).map(([kind, n]) => {
    const words = EXPORT_KINDS[kind] || [kind, kind];
    return h('span', { class: 'count-chip' }, h('strong', {}, num(n)), ` ${n > 1 ? words[1] : words[0]}`);
  });
  const del = button({ label: 'Supprimer les données importées', icon: 'trash', variant: 'danger-ghost', size: 'sm' });
  del.addEventListener('click', async () => {
    const ok = await confirmDialog({
      title: 'Supprimer les données de l’export ?',
      message: 'Les dates exactes et les demandes envoyées disparaîtront d’InstaTracker. Tes scans ne sont pas touchés.',
      confirmLabel: 'Supprimer',
      danger: true,
    });
    if (!ok) return;
    await withBusy(del, async () => {
      try {
        await api.deleteImport();
        state.importSummary = null;
        emit('import', null);
        toast.success('Données de l’export supprimées.');
        onDeleted?.();
      } catch (err) { showError(err); }
    });
  });
  const matched = imp.matched || {};
  return h('div', { class: 'import-summary' },
    h('div', { class: 'import-head' },
      h('span', { class: 'import-icon' }, icon('archive', { size: 22 })),
      h('div', {},
        h('p', { class: 'import-title' }, `Export importé ${relative(imp.imported_at)}`),
        h('p', { class: 'muted' }, `${imp.filename}${imp.owner_username ? ` · compte @${imp.owner_username}` : ''} · ${dateTime(imp.imported_at)}`))),
    imp.owner_matches === false
      ? callout({ tone: 'warning', message: `Cet export semble venir d’un autre compte (@${imp.owner_username}) que celui connecté. Les dates affichées pourraient être fausses.` })
      : null,
    chips.length ? h('div', { class: 'count-chips' }, chips) : null,
    (matched.follower || matched.following)
      ? h('p', { class: 'set-note' }, icon('checkCircle', { size: 14 }), ` ${num(matched.follower || 0)} abonnés et ${num(matched.following || 0)} abonnements retrouvés dans tes scans.`)
      : null,
    h('div', { class: 'set-actions' }, del));
}

function exportBody(flash, body) {
  const statusSlot = h('div', { class: 'import-slot' });
  const errorSlot = h('div', { class: 'import-slot', 'aria-live': 'polite' });
  const showImportError = (message) => errorSlot.replaceChildren(callout({ tone: 'danger', title: 'Import impossible', message }));
  const renderStatus = () => {
    statusSlot.replaceChildren(state.importSummary ? importSummaryView(state.importSummary, renderStatus) : '');
  };
  const zone = dropzone({
    accept: '.zip,.json',
    title: 'Dépose ton export Instagram ici',
    hint: 'Le fichier .zip tel quel (ou un fichier .json). Il est lu sur ton ordinateur, jamais envoyé ailleurs.',
    onReject: showImportError,
    onFile: async (file) => {
      errorSlot.replaceChildren();
      zone.setBusy(true, `Import de ${file.name}…`);
      try {
        const summary = await api.uploadImport(file);
        state.importSummary = summary;
        emit('import', summary);
        const c = summary?.counts || {};
        toast.success(`Export importé : ${count(c.follower || 0, 'abonné', 'abonnés')}, ${count(c.following || 0, 'abonnement', 'abonnements')}.`);
        savedFlash(flash);
        renderStatus();
        refreshTargets().catch(() => {});
      } catch (err) {
        if (err.kind !== 'unreachable') showImportError(err.message);
      } finally {
        zone.setBusy(false);
      }
    },
  });
  renderStatus();
  if (state.importSummary === undefined) refreshImport().then(renderStatus).catch(() => {});
  return [
    h('ul', { class: 'benefits' },
      h('li', {}, icon('calendar', { size: 16 }), h('span', {}, h('strong', {}, 'Dates exactes'), ' : « abonné depuis le 12 mars 2024 » au lieu de la date du premier scan.')),
      h('li', {}, icon('send', { size: 16 }), h('span', {}, h('strong', {}, 'Demandes envoyées'), ' : les comptes privés qui n’ont jamais accepté ta demande.')),
      h('li', {}, icon('repeat', { size: 16 }), h('span', {}, h('strong', {}, 'Follow / unfollow plus précis'), ' grâce aux vraies dates d’abonnement.'))),
    h('details', { class: 'guide' },
      h('summary', {}, icon('question', { size: 18 }), h('span', {}, 'Comment obtenir ton export (format JSON) ?'), icon('chevronDown', { size: 18, className: 'guide-chevron' })),
      h('ol', { class: 'guide-steps' }, GUIDE.map(guideStep)),
      h('p', { class: 'set-note' }, icon('info', { size: 14 }), ' Les libellés peuvent légèrement varier selon la version d’Instagram.')),
    zone,
    errorSlot,
    statusSlot,
  ];
}

// -------------------------------------------------------------- whitelist --
function whitelistBody(flash, body) {
  async function load() {
    body.replaceChildren(h('p', { class: 'muted' }, spinner(16), ' Chargement…'));
    try {
      const res = await api.getWhitelist();
      const items = res?.items || [];
      if (!items.length) {
        body.replaceChildren(emptyState({
          size: 'sm',
          iconName: 'star',
          tone: 'neutral',
          title: 'Ta liste blanche est vide',
          text: 'Ajoute des comptes avec l’étoile ☆ dans les listes : ils n’apparaîtront plus dans « Ne te suivent pas en retour ».',
        }));
        return;
      }
      const list = rowList(items.map((acc) => {
        const remove = h('button', { type: 'button', class: 'icon-btn', 'aria-label': `Retirer @${acc.username} de la liste blanche`, title: 'Retirer de la liste blanche' }, icon('x', { size: 18 }));
        const row = userRow(acc, { actions: [igLink(acc.username), remove] });
        remove.addEventListener('click', async () => {
          try {
            await api.setFlags(acc.pk, { whitelisted: false });
            row.classList.add('is-removing');
            setTimeout(() => { row.remove(); if (!list.childElementCount) load(); }, 220);
            toast.success(`@${acc.username} retiré de la liste blanche.`, { duration: 3000 });
          } catch (err) { showError(err); }
        });
        return row;
      }), { label: 'Liste blanche' });
      body.replaceChildren(h('p', { class: 'set-text' }, `${count(items.length, 'compte', 'comptes')} que tu ne veux plus voir dans « Ne te suivent pas en retour ».`), list);
    } catch (err) {
      body.replaceChildren(callout({ tone: 'danger', message: err.message }));
    }
  }
  load();
  body.reload = load;
  return null;
}

// ---------------------------------------------------------------- display --
function displayBody(flash) {
  const s = state.settings || {};
  return [
    h('div', { class: 'inline-field' },
      h('span', { class: 'field-label' }, 'Thème'),
      segmented({
        label: 'Thème',
        value: s.theme || 'auto',
        options: [
          { value: 'auto', label: 'Automatique', icon: 'monitor' },
          { value: 'light', label: 'Clair', icon: 'sun' },
          { value: 'dark', label: 'Sombre', icon: 'moon' },
        ],
        onChange: (v) => { applyTheme(v); saveSettings({ theme: v }, flash); },
      }),
      h('p', { class: 'field-hint' }, 'Automatique suit le réglage de Windows.')),
    switchToggle({
      label: 'Masquer les comptes vérifiés dans « Ne te suivent pas en retour »',
      hint: 'Les célébrités et les marques ne suivent presque jamais en retour. Tu peux toujours les afficher depuis la liste.',
      checked: Boolean(s.hide_verified_not_following_back),
      onChange: (v) => saveSettings({ hide_verified_not_following_back: v }, flash),
    }),
  ];
}

// ------------------------------------------------------------------- data --
function showStopped() {
  document.body.append(h('div', { class: 'stopped' },
    h('div', { class: 'stopped-card' },
      h('img', { src: '/static/img/logo.svg', alt: '', width: 56, height: 56 }),
      h('h1', {}, 'InstaTracker est arrêté'),
      h('p', {}, 'Tu peux fermer cet onglet. Pour le relancer, double-clique sur start.bat.'))));
}

function dataBody() {
  const backup = button({ label: 'Télécharger une sauvegarde', icon: 'download', variant: 'secondary' });
  backup.addEventListener('click', () => withBusy(backup, async () => {
    try {
      const name = await api.downloadBackup();
      toast.success(`Sauvegarde téléchargée : ${name}`);
    } catch (err) { showError(err); }
  }));
  const copy = h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Copier le chemin du dossier', title: 'Copier' }, icon('copy', { size: 18 }));
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(state.dataDir || '');
      toast.success('Chemin copié.', { duration: 2500 });
    } catch {
      toast.info(state.dataDir || '');
    }
  });
  const quit = button({ label: 'Quitter InstaTracker', icon: 'power', variant: 'danger-ghost' });
  quit.addEventListener('click', async () => {
    const ok = await confirmDialog({
      title: 'Quitter InstaTracker ?',
      message: 'Le serveur s’arrête et cette page ne répondra plus. Pour le relancer, double-clique sur start.bat.',
      confirmLabel: 'Quitter',
      danger: true,
      iconName: 'power',
    });
    if (!ok) return;
    try {
      await api.shutdown();
      state.stopped = true;
      showStopped();
    } catch (err) { showError(err); }
  });
  return [
    h('div', { class: 'data-row' },
      h('div', {}, h('p', { class: 'data-title' }, 'Sauvegarde'), h('p', { class: 'muted' }, 'Une copie de ta base : scans, historique, notes et liste blanche.')),
      backup),
    h('div', { class: 'data-row' },
      h('div', { class: 'data-grow' }, h('p', { class: 'data-title' }, 'Dossier des données'), h('code', { class: 'path' }, state.dataDir || '—')),
      copy),
    h('div', { class: 'data-row' },
      h('div', {}, h('p', { class: 'data-title' }, 'Version'), h('p', { class: 'muted' }, `InstaTracker ${state.health?.version || ''}${isDemo() ? ' · mode démo' : ''}`))),
    h('div', { class: 'data-row' },
      h('div', {}, h('p', { class: 'data-title' }, 'Arrêter l’application'), h('p', { class: 'muted' }, 'Ferme le serveur local (comme fermer la fenêtre noire).')),
      quit),
  ];
}

export default {
  title: 'Paramètres',
  async mount(page, ctx) {
    if (!state.settings) await refreshSettings().catch(() => {});
    if (!ctx.alive()) return null;
    const nav = h('nav', { class: 'set-nav', 'aria-label': 'Sections des paramètres' },
      SECTIONS.map((s) => h('a', {
        class: 'set-nav-item',
        href: links.settings(s.id),
        'data-id': s.id,
        onClick: (e) => {
          e.preventDefault();
          replaceRoute(links.settings(s.id));
          document.getElementById(`set-${s.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          setActive(s.id);
        },
      }, icon(s.icon, { size: 18 }), h('span', {}, s.label))));
    const setActive = (id) => nav.querySelectorAll('.set-nav-item').forEach((a) => a.classList.toggle('is-active', a.dataset.id === id));

    const sections = [
      section('compte', 'Compte Instagram', 'La session utilisée pour lire tes listes.', accountBody),
      section('vitesse', 'Vitesse des scans', 'Plus c’est lent, plus c’est discret.', speedBody),
      section('comptes-perdus', 'Comptes perdus', 'Savoir pourquoi un compte a disparu de tes listes.', lostBody),
      section('scan-auto', 'Scan automatique', 'Un scan par jour, sans y penser, avec une notification.', scheduleBody),
      section('export', 'Export officiel Instagram', 'Ce que les scans ne peuvent pas voir.', exportBody),
      section('liste-blanche', 'Liste blanche', 'Les comptes que tu ne veux plus voir dans « Ne te suivent pas en retour ».', whitelistBody),
      section('affichage', 'Affichage', null, displayBody),
      section('donnees', 'Données', 'Tout est stocké sur ton ordinateur.', dataBody),
    ];
    page.append(
      pageHead({ title: 'Paramètres', subtitle: 'Règle InstaTracker à ton goût. Les changements sont enregistrés tout de suite.' }),
      h('div', { class: 'settings-layout' }, nav, h('div', { class: 'set-sections' }, sections)));

    const initial = ctx.params.section;
    if (initial && SECTIONS.some((s) => s.id === initial)) {
      setActive(initial);
      requestAnimationFrame(() => document.getElementById(`set-${initial}`)?.scrollIntoView({ block: 'start' }));
    } else {
      setActive('compte');
    }
    // Highlight the section in view.
    const io = new IntersectionObserver((entries) => {
      const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
      if (visible) setActive(visible.target.id.replace('set-', ''));
    }, { rootMargin: '-80px 0px -60% 0px' });
    sections.forEach((s) => io.observe(s));
    ctx.scope.add(() => io.disconnect());
    return {
      refresh: () => {
        page.querySelector('#set-liste-blanche .card-body')?.reload?.();
      },
    };
  },
};
