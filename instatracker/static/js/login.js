// Login window flow: POST /api/session/login (or open-instagram), then poll
// GET /api/session until the LoginState leaves "running".
import * as api from './api.js';
import { state, emit, refreshSession, refreshTargets, refreshImport, setSessionProblem } from './state.js';
import { sleep } from './h.js';

let watcher = null;
const MAX_WAIT_MS = 15 * 60 * 1000;

function setLogin(login) {
  state.login = login || null;
  emit('login', state.login);
}

/** Opens the Instagram window. Resolves with the final LoginState. */
export async function startLogin(mode = 'login') {
  const res = mode === 'open' ? await api.openInstagram() : await api.login();
  setLogin(res?.login);
  if (res?.login && res.login.state !== 'running') return finish(await refreshSession());
  return watchLogin();
}

/** Follows a login already running (e.g. after a page reload). */
export function watchLogin() {
  if (watcher) return watcher;
  watcher = (async () => {
    const started = Date.now();
    try {
      while (Date.now() - started < MAX_WAIT_MS) {
        await sleep(1000);
        let session;
        try {
          session = await refreshSession();
        } catch {
          continue;
        }
        setLogin(session?.login);
        if (!session?.login || session.login.state !== 'running') return finish(session);
      }
      return state.login;
    } finally {
      watcher = null;
    }
  })();
  return watcher;
}

async function finish(session) {
  const login = session?.login || null;
  setLogin(login);
  if (session?.connected && (!login || login.state === 'success' || login.state === 'idle')) {
    setSessionProblem(null);
    await Promise.allSettled([refreshTargets(), refreshImport()]);
  }
  return login;
}

export function loginRunning() {
  return state.login?.state === 'running';
}
