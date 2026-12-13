import { afterEach, describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import App, { appNavigation } from './app';

// App mounts → GET /panel/api/me via apiFetch (native fetch, credentials:include).
// All three SPA auth states are exercised by stubbing global fetch (PDW-AUTH-1/2).
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState({}, '', '/');
});

function stubMeOk() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify({ username: 'ana', role: 'admin' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })),
  );
}

function stubMeUnauthorized() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify({ detail: 'unauthorized' }), {
      status: 401,
      headers: { 'Content-Type': 'application/json' },
    })),
  );
}

function stubMePending() {
  // A fetch that never settles keeps /me in flight so the loading state stays
  // the current render (avoids an un-act'ed state update in the loader test).
  vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
}

// PanelShell renders three brand nodes (desktop sidebar, mobile bar, closed
// drawer), so app-name/username assertions are scoped to the sidebar.
function sidebar(container: HTMLElement) {
  return within(container.querySelector('.panel-shell__sidebar') as HTMLElement);
}

describe('App /me auth gate (T6.4)', () => {
  it('renders a loading state while /me is in flight', () => {
    stubMePending();
    render(<App />);
    expect(screen.getByText(/cargando|loading/i)).toBeInTheDocument();
  });

  it('renders AppShell after a 200 /me (PDW-AUTH-2)', async () => {
    stubMeOk();
    const { container } = render(<App />);
    await waitFor(() =>
      expect(container.querySelector('.panel-shell__sidebar .panel-shell__brand-image')).toBeInTheDocument(),
    );
    expect(sidebar(container).getByText('ana')).toBeInTheDocument();
  });

  it('lands a tecnico on the agenda inside the shared panel shell, with a role-scoped navigation', async () => {
    window.history.replaceState({}, '', '/panel/app/');
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path.endsWith('/panel/api/me')) {
        return new Response(JSON.stringify({ username: 'tech', role: 'tecnico' }), { status: 200 });
      }
      if (path.endsWith('/panel/api/technician/agenda')) {
        return new Response(JSON.stringify({ appointments: [{ id: 1, service: 'Calefont', local_start: '2026-01-02T10:00:00', starts_at: '2026-01-02T13:00:00Z', ends_at: '2026-01-02T14:00:00Z', timezone: 'America/Santiago', customer: { name: 'Técnico Cliente', address: 'Calle 1', comuna: 'Ñuñoa' }, case_summary: 'Revisar equipo' }] }), { status: 200 });
      }
      if (path.endsWith('/panel/api/notifications')) return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
      if (path.endsWith('/panel/api/logout')) return new Response(JSON.stringify({ ok: true }), { status: 200 });
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);
    const { container } = render(<App />);

    // The technician's landing is the agenda, not the operator dashboard, and it
    // renders inside the shared shell — the private technician shell is gone.
    expect(await screen.findByText('Técnico Cliente')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/panel/app/agenda');
    expect(container.querySelector('.panel-shell')).toBeInTheDocument();
    expect(container.querySelector('.technician-shell')).not.toBeInTheDocument();

    // The navigation is scoped to the technician surface (D1): no CRM, no admin.
    const rail = within(container.querySelector('.panel-shell__sidebar') as HTMLElement);
    expect(rail.getByRole('button', { name: 'Agenda' })).toBeInTheDocument();
    expect(rail.getByRole('button', { name: 'Asistente Lumat' })).toBeInTheDocument();
    for (const denied of ['Clientes', 'Conversaciones', 'Panel unificado', 'Base de Conocimientos']) {
      expect(rail.queryByRole('button', { name: denied }), denied).not.toBeInTheDocument();
    }
    const tabs = within(container.querySelector('.panel-shell__footer-nav') as HTMLElement);
    expect(tabs.getAllByRole('button').map((button) => button.getAttribute('aria-label'))).toEqual(['Agenda', 'Asistente', 'Avisos', 'Perfil']);
  });

  it('renders the sign-in placeholder after a 401 /me (PDW-AUTH-1)', async () => {
    stubMeUnauthorized();
    render(<App />);
    await waitFor(() =>
      expect(screen.getByText(/iniciar sesi[oó]n|sign in required/i)).toBeInTheDocument(),
    );
  });

  it('renders an error with retry after a network failure, and retry recovers', async () => {
    const fetchMock = vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch'));

    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const { container } = render(<App />);

    await waitFor(() => expect(screen.getByText(/no se pudo conectar|error/i)).toBeInTheDocument());

    // Second call succeeds → retry flips the SPA into the authed shell (PDW-AUTH-2)
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ username: 'vero', role: 'operador' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    await user.click(screen.getByRole('button', { name: /reintentar|retry/i }));

    await waitFor(() => expect(container.querySelector('.panel-shell__sidebar .panel-shell__brand-image')).toBeInTheDocument());
    expect(sidebar(container).getByText('vero')).toBeInTheDocument();
  });

  it('logs in successfully and renders the returned role', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'unauthorized' }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, role: 'admin' }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ username: 'ana', role: 'admin' }), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const { container } = render(<App />);

    await user.type(await screen.findByLabelText(/usuario/i), 'ana');
    await user.type(screen.getByLabelText(/contraseña/i), 'secret');
    await user.click(screen.getByRole('button', { name: /iniciar sesión/i }));

    await waitFor(() => expect(sidebar(container).getByText('ana')).toBeInTheDocument());
    expect(sidebar(container).getByText('Administrador')).toBeInTheDocument();
  });

  it('keeps the username and shows a generic error for invalid or locked login', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'unauthorized' }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'account locked' }), { status: 401 }));
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    render(<App />);

    const username = await screen.findByLabelText(/usuario/i);
    await user.type(username, 'ana');
    await user.type(screen.getByLabelText(/contraseña/i), 'secret');
    await user.click(screen.getByRole('button', { name: /iniciar sesión/i }));

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/cuenta bloqueada/i));
    expect((screen.getByLabelText(/usuario/i) as HTMLInputElement).value).toBe('ana');
    expect(screen.getByRole('alert')).not.toHaveTextContent(/no existe|no encontrado/i);
  });

  it('returns to the login gate after logout', async () => {
    // Dispatch by URL: the authed shell fires mount fetches (notifications,
    // active threads, dashboard) whose order is an implementation detail, so an
    // ordered mock chain would leave logout without a response and reject.
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path.endsWith('/panel/api/me')) {
        return new Response(JSON.stringify({ username: 'ana', role: 'admin' }), { status: 200 });
      }
      if (path.endsWith('/panel/api/notifications')) {
        return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
      }
      if (path.endsWith('/panel/api/conversations')) {
        return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      }
      if (path.endsWith('/panel/api/logout')) {
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      return new Response(JSON.stringify({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' }), { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const { container } = render(<App />);

    await waitFor(() => expect(sidebar(container).getByText('ana')).toBeInTheDocument());
    await user.click(within(container.querySelector('.panel-shell__mobile-bar') as HTMLElement)
      .getByRole('button', { name: 'Abrir menú de navegación' }));
    // Logout lives in the drawer footer's account options, not in a standing button (S7).
    const drawer = screen.getByRole('dialog', { name: 'Navegación' });
    await user.click(within(drawer).getByRole('button', { name: 'Más opciones de la cuenta' }));
    await user.click(within(drawer).getByRole('menuitem', { name: 'Cerrar sesión' }));

    expect(await screen.findByLabelText(/usuario/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/usuario/i)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenLastCalledWith('/panel/api/logout', expect.objectContaining({ method: 'POST' }));
  });
});

// lumat-mcp T10/A1: `GET /oauth/authorize` sends an unauthenticated browser to
// `/panel/login?next=<the whole authorize request>`, so the gate must resume it. The same
// parameter is an open-redirect surface, so both directions are pinned here.
describe('App login gate honours and vets `next` (T10, A1)', () => {
  const authorize = '/oauth/authorize?response_type=code&client_id=chatgpt&state=abc';

  function json(body: unknown, status = 200) {
    return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  }

  /** `/me` answers 401 until the login succeeds, then the shell's own requests get answers. */
  function stubGateFetch() {
    let loggedIn = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path.endsWith('/panel/api/login')) {
        loggedIn = true;
        return json({ ok: true, id: 7, role: 'admin' });
      }
      if (path.endsWith('/panel/api/me')) {
        return loggedIn ? json({ username: 'ana', role: 'admin' }) : json({ detail: 'unauthorized' }, 401);
      }
      if (path.endsWith('/panel/api/notifications')) return json({ notifications: [] });
      if (path.endsWith('/panel/api/conversations')) return json({ conversations: [] });
      return json({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' });
    });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  async function signIn() {
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText(/usuario/i), 'ana');
    await user.type(screen.getByLabelText(/contraseña/i), 'secret');
    await user.click(screen.getByRole('button', { name: /iniciar sesión/i }));
  }

  it('resumes the authorize request the gate was sent with', async () => {
    window.history.replaceState({}, '', `/panel/login?next=${encodeURIComponent(authorize)}`);
    // jsdom's `location.assign` is unforgeable (`Cannot redefine property: assign`), so the
    // gate navigates through `appNavigation`, whose body is the real `window.location.assign`.
    const resume = vi.spyOn(appNavigation, 'resume').mockImplementation(() => {});
    stubGateFetch();
    render(<App />);

    await signIn();

    await waitFor(() => expect(resume).toHaveBeenCalledWith(authorize));
    expect(resume).toHaveBeenCalledTimes(1);
  });

  it('does not navigate away when next points at another origin', async () => {
    window.history.replaceState({}, '', `/panel/login?next=${encodeURIComponent('https://evil.example/steal')}`);
    const resume = vi.spyOn(appNavigation, 'resume').mockImplementation(() => {});
    stubGateFetch();
    const { container } = render(<App />);

    await signIn();

    // The login completed (the panel shell replaced the gate) and no navigation was attempted.
    await waitFor(() => expect(sidebar(container).getByText('ana')).toBeInTheDocument());
    expect(resume).not.toHaveBeenCalled();
  });
});
