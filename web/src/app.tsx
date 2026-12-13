import { useCallback, useEffect, useState } from 'react';
import { apiFetch, ApiError, fetchMe, postJson } from './api';
import type { LoginResponse, User } from './types';
import { AppShell } from './components/domain/AppShell';
import { LoginAuth } from './components/pages/LoginAuth';
import { ToastProvider } from './components/primitives/Toast';

/** Auth gate for the panel SPA (B6/T6.4; PDW-AUTH-1/2, D4).
 *
 * On mount: GET /panel/api/me (same-origin, credentials cookie).
 *   200       → authenticated → AppShell (role-gated nav).
 *   401 JSON  → unauthenticated → inline "sign in required" stub. LoginForm
 *               replaces it in T11.1 (B11).
 *   network   → EmptyState-with-retry equivalent (inline until the EmptyState
 *               primitive lands in T10.1); the retry re-runs the /me probe.
 */

type GateState =
  | { kind: 'loading' }
  | { kind: 'authed'; user: User }
  | { kind: 'anon'; error?: string }
  | { kind: 'error'; detail: string };

/** Absolute same-origin path a `next` parameter may resume, or `null` (lumat-mcp T10, A1).
 *
 * `GET /oauth/authorize` sends an unauthenticated browser to
 * `/panel/login?next=<the whole authorize request>`. Ignoring `next` dead-ended every
 * connector flow on the panel home, so the gate resumes it after a successful login.
 *
 * Only a same-origin absolute path survives, which is the open-redirect guard: a scheme
 * (`https://host`), a protocol-relative `//host`, and the backslash variant all resolve to
 * another origin and are refused; the login page itself is refused too, so a stale `next`
 * cannot loop the gate.
 */
export function safeNextPath(raw: string | null): string | null {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return null;
  let target: URL;
  try {
    target = new URL(raw, window.location.origin);
  } catch {
    return null;
  }
  if (target.origin !== window.location.origin) return null;
  if (target.pathname === '/panel/login') return null;
  return `${target.pathname}${target.search}${target.hash}`;
}

/** The `next` carried by a login URL's query string, already vetted for resumption. */
export function loginNextPath(search: string): string | null {
  return safeNextPath(new URLSearchParams(search).get('next'));
}

/** Where the gate sends the browser once a login resumes a `next` (A1).
 *
 * An object with one method, not a bare `window.location.assign` call, so the navigation is
 * observable from a test: jsdom's `location.assign` is an unforgeable, unimplemented method
 * (`Cannot redefine property: assign`), so it cannot be spied on. Production runs the real
 * assign from inside this method.
 */
export const appNavigation = {
  resume(path: string): void {
    window.location.assign(path);
  },
};

export default function App() {
  return (
    <ToastProvider>
      <AppGate />
    </ToastProvider>
  );
}

function AppGate() {
  const [state, setState] = useState<GateState>({ kind: 'loading' });

  const probe = useCallback(async () => {
    setState({ kind: 'loading' });
    try {
      const user = await apiFetch<User>('/panel/api/me');
      setState({ kind: 'authed', user });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setState({ kind: 'anon' });
      } else {
        const detail = e instanceof Error ? e.message : String(e);
        setState({ kind: 'error', detail });
      }
    }
  }, []);

  const login = async ({ username, password }: { username: string; password: string }) => {
    setState({ kind: 'anon' });
    try {
      const result = await postJson<LoginResponse>('/panel/api/login', { username, password });
      const user: User = { id: result.id, username, role: result.role };
      setState({ kind: 'authed', user });
      // A connector flow (`/oauth/authorize`) arrives here with its own request as `next`;
      // resuming it is what makes the OAuth round trip finish without a manual re-navigation.
      const resume = loginNextPath(window.location.search);
      if (resume) {
        appNavigation.resume(resume);
        return;
      }
      void fetchMe().then((profile) => setState({ kind: 'authed', user: { ...user, name: profile.name } })).catch(() => {});
    } catch (e) {
      const detail = e instanceof ApiError ? e.detail.toLowerCase() : '';
      setState({ kind: 'anon', error: detail.includes('locked') ? 'Cuenta bloqueada. Intenta más tarde.' : 'Credenciales inválidas' });
    }
  };

  const logout = async () => {
    await postJson('/panel/api/logout');
    setState({ kind: 'anon' });
  };

  useEffect(() => {
    void probe();
  }, [probe]);

  if (state.kind === 'loading') {
    return <p>Cargando…</p>;
  }

  if (state.kind === 'authed') {
    return <AppShell user={state.user} onLogout={logout} />;
  }

  if (state.kind === 'anon') {
    return <LoginAuth error={state.error} onSubmit={login} />;
  }

  return (
    <main role="alert">
      <h1>Lumat Panel</h1>
      <p>No se pudo conectar con el servidor: {state.detail}</p>
      <button type="button" onClick={() => void probe()}>
        Reintentar
      </button>
    </main>
  );
}
