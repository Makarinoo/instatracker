// #/connexion — connect the Instagram account through the login window.
import { h, icon, mount } from '../h.js';
import { state, bind, isConnected, isDemo } from '../state.js';
import { links, navigate } from '../links.js';
import { startLogin, watchLogin } from '../login.js';
import { button, callout, spinner } from '../components/controls.js';
import { showError } from '../components/toast.js';

const BULLETS = [
  ['home', 'Tout reste sur ton ordinateur', 'Tes listes et ton historique sont enregistrés dans le dossier d’InstaTracker, nulle part ailleurs.'],
  ['shield', 'Ton mot de passe ne passe pas par InstaTracker', 'Tu te connectes directement sur la page d’Instagram, dans une fenêtre de ton navigateur.'],
  ['eye', 'Lecture seule', 'InstaTracker regarde tes listes, sans jamais suivre, liker ni désabonner personne.'],
];

const FAIL_TEXT = {
  cancelled: ['Connexion annulée', 'La fenêtre Instagram a été fermée avant la fin. Tu peux réessayer quand tu veux.'],
  timeout: ['Délai dépassé', 'La fenêtre est restée ouverte trop longtemps sans connexion. Réessaie quand tu es prêt.'],
  error: ['La connexion a échoué', null],
};

export default {
  title: 'Connexion',
  async mount(page) {
    const actions = h('div', { class: 'onb-actions' });
    const card = h('div', { class: 'onb-card' },
      h('img', { class: 'onb-logo', src: '/static/img/logo.svg', alt: '', width: 64, height: 64 }),
      h('p', { class: 'onb-kicker' }, 'InstaTracker'),
      h('h1', { class: 'onb-title' }, 'Connecte ton compte Instagram'),
      h('p', { class: 'onb-lead' }, 'Découvre qui te suit, qui ne te suit plus et qui ne te suit pas en retour — avec l’historique complet, scan après scan.'),
      h('ul', { class: 'onb-bullets' }, BULLETS.map(([ic, title, text]) => h('li', {},
        h('span', { class: 'onb-bullet-icon' }, icon(ic, { size: 20 })),
        h('span', {}, h('strong', {}, title), h('span', { class: 'onb-bullet-text' }, text))))),
      actions);
    page.append(h('div', { class: 'onb' }, h('div', { class: 'onb-glow', 'aria-hidden': 'true' }), card));

    function idle(failure) {
      const fail = failure && FAIL_TEXT[failure.state];
      const startBtn = button({ label: fail ? 'Réessayer' : 'Se connecter à Instagram', icon: fail ? 'refresh' : 'login', variant: 'primary', size: 'lg', block: true });
      startBtn.addEventListener('click', () => begin());
      mount(actions,
        fail ? callout({ tone: failure.state === 'error' ? 'danger' : 'warning', title: fail[0], message: failure.message || fail[1] }) : null,
        startBtn,
        h('p', { class: 'onb-note' }, icon('info', { size: 16 }), h('span', {}, isDemo()
          ? 'Mode démo : la connexion au compte fictif est immédiate, aucune fenêtre ne s’ouvre.'
          : 'Une fenêtre Microsoft Edge (ou Chrome) va s’ouvrir sur la page de connexion d’Instagram.')),
        state.targets.length ? h('a', { class: 'onb-skip', href: '#/' }, 'Parcourir mes données sans me connecter', icon('arrowRight', { size: 16 })) : null,
      );
      if (failure) startBtn.focus();
    }

    function running(mode) {
      actions.replaceChildren(h('div', { class: 'onb-running', role: 'status' },
        h('div', { class: 'onb-running-head' }, spinner(22), h('strong', {}, 'Une fenêtre Instagram s’est ouverte')),
        h('p', {}, mode === 'open'
          ? 'Fais la vérification demandée par Instagram, puis ferme la fenêtre.'
          : 'Connecte-toi normalement (code 2FA compris) : elle se fermera toute seule.'),
        h('p', { class: 'onb-hint' }, icon('info', { size: 16 }), h('span', {}, 'Pour annuler, ferme simplement la fenêtre Instagram.'))));
    }

    function success() {
      const user = state.session?.user;
      actions.replaceChildren(h('div', { class: 'onb-success', role: 'status' },
        h('span', { class: 'onb-success-badge' }, icon('check', { size: 34, strokeWidth: 2.6 })),
        h('p', { class: 'onb-success-title' }, user ? `Bienvenue, @${user.username} !` : 'C’est tout bon !'),
        h('p', { class: 'onb-success-text' }, 'Ton compte est connecté. On lance ton premier scan ?'),
        button({ label: 'Continuer', icon: 'arrowRight', variant: 'primary', size: 'lg', href: '#/' })));
      card.classList.add('is-celebrating');
      setTimeout(() => { if (page.isConnected && location.hash.startsWith('#/connexion')) navigate('#/'); }, 2200);
    }

    async function begin() {
      running('login');
      try {
        const login = await startLogin('login');
        if (!page.isConnected) return;
        if (login?.state === 'success' || isConnected()) success();
        else idle(login);
      } catch (err) {
        showError(err);
        if (page.isConnected) idle({ state: 'error', message: err.message });
      }
    }

    // Already connected: nothing to do here. (A logged-out demo logs in like the real app, instantly.)
    if (isConnected() && state.login?.state !== 'running') {
      actions.replaceChildren(
        callout({
          tone: 'success',
          title: isDemo() ? 'Mode démo' : 'Déjà connecté',
          message: isDemo()
            ? `Tu es connecté au compte fictif @${state.session?.user?.username || 'demo.utilisateur'} : rien n’est envoyé à Instagram.`
            : `Tu es connecté en tant que @${state.session?.user?.username}.`,
        }),
        button({ label: 'Aller au tableau de bord', icon: 'arrowRight', variant: 'primary', size: 'lg', block: true, href: links.dashboard() }),
      );
    } else if (state.login?.state === 'running') {
      running(state.login.mode);
      watchLogin().then((login) => {
        if (!page.isConnected) return;
        if (login?.state === 'success' || isConnected()) success();
        else idle(login);
      });
    } else {
      idle(null);
    }

    bind(page, 'login', (login) => {
      if (login?.state === 'running' && !actions.querySelector('.onb-running')) running(login.mode);
    });
  },
};
