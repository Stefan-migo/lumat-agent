import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AppShell } from './AppShell';
import type { User } from '../../types';
import { realtimeClient } from '../../realtime';
import { ToastProvider } from '../primitives/Toast';

const admin: User = { username: 'ana', role: 'admin' };
const operador: User = { username: 'vero', role: 'operador' };
const tecnico: User = { username: 'raul', role: 'tecnico' };

beforeEach(() => {
  window.history.replaceState({}, '', '/panel/app/');
});

afterEach(() => {
  window.history.replaceState({}, '', '/panel/app/');
});

/** Desktop sidebar landmark. In jsdom the `@media (min-width: 64rem)` rule is
 *  not applied, so the sidebar keeps its base `display: none` and role queries
 *  exclude it; text/attribute queries inside it still work. */
function sidebar(container: HTMLElement) {
  return within(container.querySelector('.panel-shell__sidebar') as HTMLElement);
}

/** Mobile shell trigger; jsdom does not apply the breakpoint styles that hide the tablet trigger. */
function mobileDrawerTrigger(container: HTMLElement) {
  return within(container.querySelector('.panel-shell__mobile-bar') as HTMLElement)
    .getByRole('button', { name: 'Abrir menú de navegación' });
}

/** Desktop header action group; jsdom does not apply the styles that hide it below the desktop tier, so the
 *  bell and account affordances also exist in the mobile bar and every query must be scoped. */
function headerActions(container: HTMLElement) {
  return within(container.querySelector('.panel-shell__header-actions') as HTMLElement);
}

async function finishBackgroundRun(permission: NotificationPermission, outcome: 'completed' | 'failed') {
  window.history.replaceState({}, '', '/panel/app/clients');
  const requestPermission = vi.fn();
  const webNotification = vi.fn();
  class TestNotification {
    constructor(title: string, options?: NotificationOptions) {
      webNotification(title, options);
    }
  }
  Object.defineProperty(TestNotification, 'permission', { value: permission });
  Object.defineProperty(TestNotification, 'requestPermission', { value: requestPermission });
  vi.stubGlobal('Notification', TestNotification);

  let activeRunRequests = 0;
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path === '/panel/api/chat/active-runs') {
      activeRunRequests += 1;
      return new Response(JSON.stringify({ active_runs: activeRunRequests === 1 ? [{
        thread_id: 42,
        run_id: 'run-background',
        title: 'Hilo de fondo',
        proyecto: 'default',
        agent: 'assistant',
        stage: 'streaming',
        updated_at: null,
      }] : [] }), { status: 200 });
    }
    if (path === '/panel/api/chat/threads/42') {
      return new Response(JSON.stringify({
        thread: { id: 42, title: 'Hilo de fondo', status: 'open', assistant_state: { execution_status: outcome } },
        messages: [],
      }), { status: 200 });
    }
    if (path === '/panel/api/clients') return new Response(JSON.stringify({ clients: [] }), { status: 200 });
    if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
    return new Response('{}', { status: 200 });
  });

  render(<ToastProvider><AppShell user={admin} /></ToastProvider>);
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5_000);
  });
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  // A live counter, not a snapshot: a captured number would assert the same value forever.
  return { requestPermission, webNotification, activeRunRequests: () => activeRunRequests };
}

describe('AppShell run alerts after an idle gap', () => {
  it('still alerts for a run that ends after the shell sat idle with no active runs', async () => {
    vi.useFakeTimers();
    try {
      window.history.replaceState({}, '', '/panel/app/clients');
      let activeRunRequests = 0;
      vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
        const path = new URL(String(input), 'http://localhost').pathname;
        if (path === '/panel/api/chat/active-runs') {
          activeRunRequests += 1;
          // Nothing, nothing, a run appears, then it is gone.
          const snapshot = activeRunRequests === 3
            ? [{ thread_id: 77, run_id: 'run-late', title: 'Hilo tardío', proyecto: 'default', agent: 'assistant', stage: 'streaming', updated_at: null }]
            : [];
          return new Response(JSON.stringify({ active_runs: snapshot }), { status: 200 });
        }
        if (path === '/panel/api/chat/threads/77') {
          return new Response(JSON.stringify({
            thread: { id: 77, title: 'Hilo tardío', status: 'open', assistant_state: { execution_status: 'completed' } },
            messages: [],
          }), { status: 200 });
        }
        if (path === '/panel/api/clients') return new Response(JSON.stringify({ clients: [] }), { status: 200 });
        if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
        return new Response('{}', { status: 200 });
      });

      render(<ToastProvider><AppShell user={admin} /></ToastProvider>);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      // Two idle heartbeats before the run ever appears.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(40_000);
      });
      expect(activeRunRequests).toBeGreaterThanOrEqual(3);
      expect(document.querySelector('.toast')).toBeNull();

      // The run starts while idle and then disappears.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5_000);
      });
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      const toast = document.querySelector('.toast');
      expect(toast).toHaveTextContent('Hilo tardío');
      expect(toast).toHaveClass('toast--success');
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('AppShell (T6.4)', () => {
  it('alerts when a background run disappears without requesting notification permission', async () => {
    vi.useFakeTimers();
    try {
      const { requestPermission, webNotification, activeRunRequests } = await finishBackgroundRun('default', 'failed');
      expect(activeRunRequests()).toBe(2);
      const toast = document.querySelector('.toast')!;
      expect(toast).toHaveTextContent('Hilo de fondo');
      expect(toast).toHaveClass('toast--danger');
      expect(requestPermission).not.toHaveBeenCalled();
      expect(webNotification).not.toHaveBeenCalled();
      // An idle panel keeps a slow heartbeat instead of going silent, so a run that
      // starts elsewhere can still be seen to end.
      for (let round = 0; round < 3; round += 1) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(20_000);
          await Promise.resolve();
          await Promise.resolve();
        });
      }
      expect(activeRunRequests()).toBeGreaterThan(2);
    } finally {
      vi.useRealTimers();
      vi.unstubAllGlobals();
      vi.restoreAllMocks();
    }
  });

  it('emits a web notification when permission was already granted', async () => {
    vi.useFakeTimers();
    try {
      const { requestPermission, webNotification } = await finishBackgroundRun('granted', 'completed');
      const toast = document.querySelector('.toast')!;
      expect(toast).toHaveTextContent('Hilo de fondo');
      expect(toast).toHaveClass('toast--success');
      expect(webNotification).toHaveBeenCalledWith('Asistente Lumat', { body: expect.stringContaining('Hilo de fondo') });
      expect(requestPermission).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
      vi.unstubAllGlobals();
      vi.restoreAllMocks();
    }
  });

  it('shows the authenticated user (username + role) and the app name', () => {
    const { container } = render(<AppShell user={admin} />);
    expect(sidebar(container).getByLabelText('Lumat, panel operativo').querySelector('.panel-shell__brand-image')).toHaveAttribute('src', '/panel/app/brand/lumat-logo.png');
    expect(sidebar(container).getByText('ana')).toBeInTheDocument();
    expect(sidebar(container).getByText('Administrador')).toBeInTheDocument();
  });

  it('renders admin sections for an admin, but hides them for an operador', async () => {
    const user = userEvent.setup();
    const { container, unmount } = render(<AppShell user={admin} />);
    await user.click(mobileDrawerTrigger(container));
    const adminDrawer = screen.getByRole('dialog', { name: 'Navegación' });
    expect(within(adminDrawer).getByRole('button', { name: /base de conocimientos/i })).toBeInTheDocument();
     expect(within(adminDrawer).getByRole('button', { name: /configuraci[oó]n/i })).toBeInTheDocument();
     expect(within(adminDrawer).getByRole('button', { name: 'Usuarios' })).toBeInTheDocument();
     expect(within(adminDrawer).getByRole('button', { name: 'Métricas del bot' })).toBeInTheDocument();
    unmount();

    const { container: operadorContainer } = render(<AppShell user={operador} />);
    await user.click(mobileDrawerTrigger(operadorContainer));
    const operadorDrawer = screen.getByRole('dialog', { name: 'Navegación' });
    expect(
      within(operadorDrawer).queryByRole('button', { name: /base de conocimientos/i }),
    ).not.toBeInTheDocument();
    expect(within(operadorDrawer).queryByRole('button', { name: /configuraci[oó]n/i })).not.toBeInTheDocument();
    expect(within(operadorDrawer).getByRole('button', { name: 'Asistente Lumat' })).toBeInTheDocument();
    expect(within(operadorDrawer).queryByRole('button', { name: 'Automatizaciones' })).not.toBeInTheDocument();
    expect(within(operadorDrawer).queryByRole('button', { name: 'Métricas del bot' })).not.toBeInTheDocument();
  });

   it('exposes approved destinations and keeps legacy routes out of navigation', async () => {
    const user = userEvent.setup();
    const { container } = render(<AppShell user={admin} />);
    await user.click(mobileDrawerTrigger(container));
    const drawer = screen.getByRole('dialog', { name: 'Navegación' });
       expect(drawer.querySelectorAll('.panel-shell__navigation-button')).toHaveLength(10);
    for (const label of [
      'Panel unificado', 'Asistente Lumat', 'Conversaciones', 'Clientes',
        'Agenda', 'Base de Conocimientos', 'Automatizaciones', 'Configuración', 'Métricas del bot', 'Usuarios',
     ]) {
       expect(within(drawer).getByRole('button', { name: label })).toBeInTheDocument();
     }
     expect(within(drawer).queryByRole('button', { name: 'Proyectos' })).not.toBeInTheDocument();
    for (const label of ['Notificaciones', 'Notificaciones push', 'Casos', 'Dashboard avanzado']) {
      expect(within(drawer).queryByRole('button', { name: label })).not.toBeInTheDocument();
    }
  });

  it('keeps the push deep link landing on the single standalone push settings page', async () => {
    window.history.replaceState({}, '', '/panel/app/push');
    // All three capabilities a browser needs before a subscription can exist:
    // the activation button only renders when push could actually be enabled.
    vi.stubGlobal('PushManager', vi.fn());
    vi.stubGlobal('Notification', { requestPermission: vi.fn() });
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: { ready: Promise.resolve({ pushManager: { subscribe: vi.fn() } }) } });
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ notifications: [] }), { status: 200 }));

    render(<AppShell user={operador} />);

    expect(await screen.findByRole('heading', { name: 'Notificaciones push', level: 1 })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Activar notificaciones' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/panel/app/push');
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('keeps the Cases deep link as the initial queue tab', async () => {
    window.history.replaceState({}, '', '/panel/app/cases');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ cases: [], users: [] }), { status: 200 }),
    );
    render(<AppShell user={operador} />);
    expect(screen.getByRole('tab', { name: /con caso/i })).toHaveAttribute('aria-selected', 'true');
    fetchMock.mockRestore();
  });

  it('switches views on nav click and marks the active view', async () => {
    const user = userEvent.setup();
    const { container } = render(<AppShell user={operador} />);
    expect(await screen.findByRole('heading', { name: 'Dashboard', level: 1 })).toBeInTheDocument();

    await user.click(mobileDrawerTrigger(container));
    const drawer = screen.getByRole('dialog', { name: 'Navegación' });
    const panelBtn = within(drawer).getByRole('button', { name: 'Panel unificado' });
    expect(panelBtn).toHaveAttribute('aria-current', 'page');
    const clientesBtn = within(drawer).getByRole('button', { name: 'Clientes' });
    expect(clientesBtn).not.toHaveAttribute('aria-current', 'page');

    await user.click(clientesBtn);

    // Drawer closes on navigate; the desktop sidebar nav marks the active view.
    expect(sidebar(container).getByText('Panel unificado').closest('button')).not.toHaveAttribute('aria-current', 'page');
    expect(sidebar(container).getByText('Clientes').closest('button')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('heading', { name: 'Clientes', level: 1 })).toBeInTheDocument();
  });

  it('renders the real dashboard page for the Panel view', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ contacts: 12, motivos: [['consulta', 3]], derived: 2, visit_requests: 1, window_days: 7, window_start: '2026-08-18' }), { status: 200 }),
    );

    render(<AppShell user={operador} />);
    expect(await screen.findByText('Contactos')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.queryByText('disponible en un batch posterior')).not.toBeInTheDocument();

    fetchMock.mockRestore();
  });

  it('renders live data pages for every navigation view', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = String(input);
      const bodies: Record<string, unknown> = {
        '/panel/api/clients': { clients: [{ id: 7, name: 'Cliente vivo', phone_e164: '+56911111111', state: 'activo', consent_status: true, created_at: '2026-08-25' }] },
        '/panel/api/cases': { cases: [], users: [] },
        '/panel/api/conversations': { conversations: [{ id: 9, customer_id: 7, wa_phone: '+56911111111', state: 'active', summary: 'Conversación viva', last_message_at: '2026-08-25', created_at: '2026-08-25', case_id: 4 }] },
        '/panel/api/kb': { docs: [] },
        '/panel/api/settings': { scope_rules: {}, keywords: [], tone: 'cercano', options: { tones: ['cercano'], tarifa_labels: {} }, messages: { greeting: 'Hola', cannot_answer: 'No disponible', clarification: 'Aclara' }, conversation_limit: 1, daily_limit: 2, meta_cost: 3, snapshot: null },
      };
      const body = bodies[new URL(path, 'http://localhost').pathname] ?? { contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' };
      return new Response(JSON.stringify(body), { status: 200 });
    });
    const user = userEvent.setup();
    const { container } = render(<AppShell user={admin} />);
    const drawer = async () => {
      await user.click(mobileDrawerTrigger(container));
      return screen.getByRole('dialog', { name: 'Navegación' });
    };

    await user.click(within(await drawer()).getByRole('button', { name: 'Clientes' }));
    expect(await within(await screen.findByRole('table')).findByText('Cliente vivo')).toBeInTheDocument();
    await user.click(within(await drawer()).getByRole('button', { name: 'Conversaciones' }));
    await user.click(screen.getByRole('tab', { name: /con caso/i }));
    expect((await screen.findAllByText('Conversación viva')).length).toBeGreaterThan(0);
    await user.click(within(await drawer()).getByRole('button', { name: 'Conversaciones' }));
    expect((await screen.findAllByText('Conversación viva')).length).toBeGreaterThan(0);
    await user.click(within(await drawer()).getByRole('button', { name: 'Base de Conocimientos' }));
    expect(await screen.findByText('No hay documentos')).toBeInTheDocument();
    await user.click(within(await drawer()).getByRole('button', { name: 'Configuración' }));
    await user.click(await screen.findByRole('tab', { name: 'Mensajes' }));
    expect(await screen.findByRole('button', { name: 'Tono' })).toHaveTextContent('Cercano');
    expect(container.querySelector('.panel-shell__content')).not.toHaveTextContent('Vista disponible en un batch posterior.');
    fetchMock.mockRestore();
  });

  it('deep-links to Agenda and exposes it to operadores with an active nav state', async () => {
    window.history.replaceState({}, '', '/panel/app/agenda');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ appointments: [] }), { status: 200 }));

    const { container } = render(<AppShell user={operador} />);
    expect(await screen.findByRole('heading', { name: 'Agenda', level: 1 })).toBeInTheDocument();
    expect(sidebar(container).getByText('Agenda').closest('button')).toHaveAttribute('aria-current', 'page');

    await userEvent.setup().click(mobileDrawerTrigger(container));
    expect(within(screen.getByRole('dialog', { name: 'Navegación' })).getByRole('button', { name: 'Agenda' })).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('renders the self-profile route for an operador', async () => {
    window.history.replaceState({}, '', '/panel/app/profile');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      return path === '/panel/api/me'
        ? new Response(JSON.stringify({ id: 2, username: 'vero', role: 'operador', email: null, name: 'Verónica', phone: null, position: null }), { status: 200 })
        : new Response(JSON.stringify({ notifications: [] }), { status: 200 });
    });
    render(<AppShell user={operador} />);
    expect(await screen.findByLabelText('Nombre')).toHaveValue('Verónica');
    expect(window.location.pathname).toBe('/panel/app/profile');
    vi.restoreAllMocks();
  });

  it('renders appointment details from the appointment route', async () => {
    window.history.replaceState({}, '', '/panel/app/agenda/7');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/appointments/7') return new Response(JSON.stringify({
        appointment: { id: 7, service: 'Reparación de calefón', customer_id: 2, case_id: 3, technician_id: 4, local_start: '2026-09-26T10:00:00', timezone: 'America/Santiago', starts_at: '2026-09-26T13:00:00Z', ends_at: '2026-09-26T14:00:00Z', duration_minutes: 60, status: 'booked', history: [] },
        customer: { id: 2, name: 'Ana' }, case: { id: 3, conversation_id: null }, conversation_summary: null,
      }), { status: 200 });
      if (path === '/panel/api/technicians') return new Response(JSON.stringify({ technicians: [] }), { status: 200 });
      return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
    });

    render(<AppShell user={operador} />);
    expect(await screen.findByRole('heading', { name: 'Reparación de calefón' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Ver ficha del cliente/ })).toHaveAttribute('href', '/panel/app/clients/2');
    expect(fetchMock).toHaveBeenCalledWith('/panel/api/appointments/7', expect.anything());
    fetchMock.mockRestore();
  });

  it('renders the technician visit detail from the appointment route without the operator affordances', async () => {
    window.history.replaceState({}, '', '/panel/app/agenda/7');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/technician/appointments/7') return new Response(JSON.stringify({
        appointment: { id: 7, service: 'Reparación de calefón', customer_id: 2, case_id: 3, technician_id: 4, local_start: '2026-09-26T10:00:00', timezone: 'America/Santiago', starts_at: '2026-09-26T13:00:00Z', ends_at: '2026-09-26T14:00:00Z', duration_minutes: 60, status: 'booked' },
        customer: { id: 2, name: 'Ana' }, case: { id: 3, conversation_id: null },
      }), { status: 200 });
      return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
    });

    render(<AppShell user={tecnico} />);
    expect(await screen.findByRole('heading', { name: 'Reparación de calefón' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Ver ficha del cliente/ })).not.toBeInTheDocument();
    // S4: closing is shared — the technician closes their own visit; rescheduling stays operator-only.
    expect(screen.getByRole('button', { name: 'Cerrar visita' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reprogramar' })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith('/panel/api/technician/appointments/7', expect.anything());
    expect(fetchMock).not.toHaveBeenCalledWith('/panel/api/appointments/7', expect.anything());
    fetchMock.mockRestore();
  });

  it('returns from a client detail route to its parent list using the header back action', async () => {
    window.history.replaceState({}, '', '/panel/app/clients/7');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      customer: { id: 7, name: 'Cliente vivo', phone_e164: '+56911111111', state: 'activo', consent_status: true, created_at: '2026-08-25' },
      memo: '', notes: [], history: { conversations: [], cases: [], messages: [] }, memories: [],
    }), { status: 200 }));
    const user = userEvent.setup();
    render(<AppShell user={admin} />);
    await user.click(await screen.findByRole('button', { name: 'Volver' }));
    expect(window.location.pathname).toBe('/panel/app/clients');
    vi.restoreAllMocks();
  });

  it('deep-links to AdvancedDashboard without exposing a visible navigation item', async () => {
    window.history.replaceState({}, '', '/panel/app/advanced-dashboard');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path.includes('/dashboard/')) return new Response(JSON.stringify({ period: { start: '2026-08-01', end: '2026-08-04', timezone: 'UTC' }, metrics: { contacts: 2, cases: 1, appointments: 0, notification_health: {}, automation_outcomes: {} }, trend: [{ start: '2026-08-01', count: 1 }], drilldown: [] }), { status: 200 });
      return new Response(JSON.stringify({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' }), { status: 200 });
    });

    const { container } = render(<AppShell user={operador} />);
    expect(await screen.findByText('Indicadores operacionales')).toBeInTheDocument();
    expect(sidebar(container).queryByText('Dashboard avanzado')).not.toBeInTheDocument();
    await userEvent.setup().click(mobileDrawerTrigger(container));
    expect(within(screen.getByRole('dialog', { name: 'Navegación' })).queryByRole('button', { name: 'Dashboard avanzado' })).not.toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('redirects a non-admin away from a direct user ficha URL without requesting user data', async () => {
    window.history.replaceState({}, '', '/panel/app/users/8');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ notifications: [] }), { status: 200 }));
    render(<AppShell user={operador} />);

    // `users` is not on the operator surface (S1): the router canonicalizes the
    // URL to the role's landing view and never requests the user's data.
    await waitFor(() => expect(window.location.pathname).toBe('/panel/app/'));
    expect(fetchMock).not.toHaveBeenCalledWith('/panel/api/users/8', expect.anything());
    vi.restoreAllMocks();
  });

  it('keeps the bookmarked cases path canonical in the unified conversations section', async () => {
    window.history.replaceState({}, '', '/panel/app/cases');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ items: [], total: 0, offset: 0, limit: 20, counts: { all: 0, human: 0, emergency: 0, case: 0, closed: 0 } }), { status: 200 }));
    render(<AppShell user={operador} />);

    expect(window.location.pathname).toBe('/panel/app/cases');
    expect(screen.getByRole('tab', { name: /con caso/i })).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByText('No encontramos conversaciones con estos filtros')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Casos' })).not.toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('routes each urgent case from Hoy to its own conversation without a dashboard shortcut', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/kpis') return new Response(JSON.stringify({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-09-27' }), { status: 200 });
      if (path === '/panel/api/dashboard/today') return new Response(JSON.stringify({ tz: 'America/Santiago', local_date: '2026-09-27', appointments_today: [], unanswered_conversations: [], urgent_cases: [{ id: 6, customer_id: 12, conversation_id: 44, customer_name: 'Lucía', service: 'calefont', summary: 'No enciende', emergency: true, escalated_at: '2026-09-27T10:00:00Z' }] }), { status: 200 });
      if (path === '/panel/api/dashboard/trend') return new Response(JSON.stringify({ buckets: [] }), { status: 200 });
      if (path === '/panel/api/conversations/44') return new Response(JSON.stringify({ conversation: { id: 44, customer_id: 12, wa_phone: '+56911112222', state: 'human', version: 0, created_at: '2026-09-27T10:00:00Z', customer: { id: 12, name: 'Lucía', phone_e164: '+56911112222' } }, messages: [], messages_total: 0 }), { status: 200 });
      return new Response(JSON.stringify({ notifications: [], items: [], total: 0, offset: 0, limit: 20, counts: { all: 0, human: 0, emergency: 0, case: 0, closed: 0 } }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<AppShell user={operador} />);
    await screen.findByRole('button', { name: 'Lucía' });
    expect(screen.queryByRole('button', { name: 'Abrir Casos' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Lucía' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Lucía' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/panel/app/conversations/44');
    expect(screen.queryByLabelText('Tono')).not.toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('updates the queue tab from explicit popstate routes and writes tab changes to the URL', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ notifications: [], items: [], total: 0, offset: 0, limit: 20, counts: { all: 0, human: 0, emergency: 0, case: 0, closed: 0 } }), { status: 200 }));
    window.history.replaceState({}, '', '/panel/app/conversations');
    const user = userEvent.setup();
    render(<AppShell user={operador} />);
    await user.click(screen.getByRole('tab', { name: /con caso/i }));
    expect(window.location.pathname).toBe('/panel/app/cases');
    expect(screen.getByRole('tab', { name: /con caso/i })).toHaveAttribute('aria-selected', 'true');
    await user.click(screen.getByRole('tab', { name: /cerradas/i }));
    expect(`${window.location.pathname}${window.location.search}`).toBe('/panel/app/conversations?tab=closed');
    expect(screen.getByRole('tab', { name: /cerradas/i })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: /todas/i })).toHaveAttribute('aria-selected', 'false');
    window.history.replaceState({}, '', '/panel/app/cases');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await waitFor(() => expect(screen.getByRole('tab', { name: /con caso/i })).toHaveAttribute('aria-selected', 'true'));
    window.history.replaceState({}, '', '/panel/app/conversations?tab=closed');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await waitFor(() => expect(screen.getByRole('tab', { name: /cerradas/i })).toHaveAttribute('aria-selected', 'true'));
    vi.restoreAllMocks();
  });

  it('pushes one history entry per change when leaving Casos', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ notifications: [], items: [], total: 0, offset: 0, limit: 20, counts: { all: 0, human: 0, emergency: 0, case: 0, closed: 0 } }), { status: 200 }));
    window.history.replaceState({}, '', '/panel/app/cases');
    const pushState = vi.spyOn(window.history, 'pushState');
    const user = userEvent.setup();
    render(<AppShell user={operador} />);

    await user.click(screen.getByRole('tab', { name: /cerradas/i }));
    expect(pushState).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('tab', { name: /cerradas/i })).toHaveAttribute('aria-selected', 'true');
    pushState.mockClear();
    await user.click(screen.getByRole('tab', { name: /atención humana/i }));
    expect(pushState).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('tab', { name: /atención humana/i })).toHaveAttribute('aria-selected', 'true');
    pushState.mockRestore();
    vi.restoreAllMocks();
  });

  it.each([
    ['/panel/app/conversations', 'case', 'Con caso'],
    ['/panel/app/conversations', 'human', 'Atención humana'],
  ])('keeps tab %s addressable after selection and remount', async (startPath, tab, label) => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ notifications: [], items: [], total: 0, offset: 0, limit: 20, counts: { all: 0, human: 0, emergency: 0, case: 0, closed: 0 } }), { status: 200 }));
    window.history.replaceState({}, '', startPath);
    const user = userEvent.setup();
    const first = render(<AppShell user={operador} />);
    await user.click(screen.getByRole('tab', { name: new RegExp(label, 'i') }));
    expect(screen.getByRole('tab', { name: new RegExp(label, 'i') })).toHaveAttribute('aria-selected', 'true');
    const selectedUrl = `${window.location.pathname}${window.location.search}`;
    expect(selectedUrl).toBe(tab === 'case' ? '/panel/app/cases' : '/panel/app/conversations?tab=human');
    first.unmount();

    window.history.replaceState({}, '', selectedUrl);
    render(<AppShell user={operador} />);
    expect(screen.getByRole('tab', { name: new RegExp(label, 'i') })).toHaveAttribute('aria-selected', 'true');
    vi.restoreAllMocks();
  });

  it('deep-links to the recipe catalog and renders a forbidden state for operadores', async () => {
    window.history.replaceState({}, '', '/panel/app/automation-rules');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ detail: 'Forbidden' }), { status: 403 }));

    const { container } = render(<AppShell user={operador} />);
    expect((await screen.findAllByText(/no tienes permiso/i)).length).toBeGreaterThan(0);
    expect(sidebar(container).queryByText('Automatizaciones')).not.toBeInTheDocument();
    await userEvent.setup().click(mobileDrawerTrigger(container));
    const drawer = screen.getByRole('dialog', { name: 'Navegación' });
    expect(within(drawer).queryByRole('button', { name: 'Automatizaciones' })).not.toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('does not retain the legacy automation rule detail route', async () => {
    window.history.replaceState({}, '', '/panel/app/automation-rules');
    window.history.replaceState({}, '', '/panel/app/automation-rules/12');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ notifications: [] }), { status: 200 }));
    render(<AppShell user={admin} />);
    expect(await screen.findByRole('heading', { name: 'Dashboard', level: 1 })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/panel/app/');
    vi.restoreAllMocks();
  });

  it('keeps client and conversation drill-downs inside D7 state navigation', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      const bodies: Record<string, unknown> = {
        '/panel/api/clients': { clients: [{ id: 7, name: 'Cliente vivo', phone_e164: '+56911111111', state: 'activo', consent_status: true, created_at: '2026-08-25' }] },
        '/panel/api/clients/7': { customer: { id: 7, name: 'Cliente vivo', phone_e164: '+56911111111', state: 'activo', consent_status: true, created_at: '2026-08-25' }, memo: '', notes: [], history: { conversations: [], cases: [], messages: [] } },
        '/panel/api/clients/7/memories': { memories: [] },
        '/panel/api/conversations': { conversations: [{ id: 9, customer_id: 7, wa_phone: '+56911111111', state: 'active', summary: 'Conversación viva', last_message_at: '2026-08-25', created_at: '2026-08-25' }] },
        '/panel/api/conversations/9': { conversation: { id: 9, customer_id: 7, state: 'active', created_at: '2026-08-25', summary: 'Conversación viva' }, messages: [{ id: 1, direction: 'inbound', msg_type: 'text', text: 'Hola', created_at: '2026-08-25' }] },
      };
      return new Response(JSON.stringify(bodies[path] ?? { contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' }), { status: 200 });
    });
    const user = userEvent.setup();
    const { container } = render(<AppShell user={admin} />);
    await user.click(mobileDrawerTrigger(container));
    await user.click(within(screen.getByRole('dialog', { name: 'Navegación' })).getByRole('button', { name: 'Clientes' }));
    await user.click(within(await screen.findByRole('table')).getByRole('link', { name: 'Cliente vivo' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Cliente vivo' })).toBeInTheDocument();

    await user.click(mobileDrawerTrigger(container));
    await user.click(within(screen.getByRole('dialog', { name: 'Navegación' })).getByRole('button', { name: 'Conversaciones' }));
    await user.click(await screen.findByRole('button', { name: 'Abrir conversación #9' }));
    expect(await screen.findByText(/#9/)).toBeInTheDocument();
    fetchMock.mockRestore();
  });
});

it('keeps the desktop conversation queue visible, selected and navigable alongside the thread', async () => {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  window.history.replaceState({}, '', '/panel/app/conversations/19');
  const conversation = (id: number, name: string) => ({
    id, state: 'human', customer_id: id, customer: { id, name }, summary: 'Consulta de prueba',
    reply_window_open: true,
  });
  const first = conversation(19, 'Ana');
  const second = conversation(20, 'Camila');
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), window.location.origin).pathname;
    const detail = path.endsWith('/19') ? first : path.endsWith('/20') ? second : null;
    return new Response(JSON.stringify(detail ? {
      conversation: detail, messages: [{ id: detail.id, direction: 'inbound', msg_type: 'text', text: 'Hola' }],
    } : path === '/panel/api/conversations' ? {
      items: [first, second], counts: { all: 2, human: 2 }, total: 2,
    } : {}));
  });
  try {
    render(<AppShell user={admin} />);
    expect(await screen.findByRole('heading', { name: 'Ana', level: 1 })).toBeInTheDocument();
    const queue = screen.getByRole('region', { name: 'Cola de conversaciones' });
    expect(within(queue).getByRole('button', { name: 'Abrir conversación #19' })).toHaveAttribute('aria-current', 'page');
    await userEvent.setup().click(within(queue).getByRole('button', { name: 'Abrir conversación #20' }));
    expect(await screen.findByRole('heading', { name: 'Camila', level: 1 })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/panel/app/conversations/20');
    expect(within(queue).getByRole('button', { name: 'Abrir conversación #20' })).toHaveAttribute('aria-current', 'page');
  } finally { vi.unstubAllGlobals(); }
});

it('renders the five-column conversation table in the desktop queue', async () => {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: media === '(min-width: 64rem)', addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  window.history.replaceState({}, '', '/panel/app/conversations');
  const conversation = { id: 19, state: 'human', customer_id: 19, customer: { id: 19, name: 'Ana' }, summary: 'Consulta de prueba', reply_window_open: true };
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), window.location.origin).pathname;
    return new Response(JSON.stringify(path === '/panel/api/conversations' ? { items: [conversation], counts: { all: 1, human: 1 }, total: 1 } : {}));
  });
  try {
    render(<AppShell user={admin} />);
    const queue = await screen.findByRole('region', { name: 'Cola de conversaciones' });
    const table = await within(queue).findByRole('table');
    for (const heading of ['Cliente y conversación', 'Estado y prioridad', 'Caso', 'Última actividad', 'Acciones']) {
      expect(within(table).getByRole('columnheader', { name: heading })).toBeInTheDocument();
    }
  } finally { vi.unstubAllGlobals(); }
});

it('gives the thread its own screen with a back action between 64rem and 80rem', async () => {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: media === '(min-width: 64rem)', addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  window.history.replaceState({}, '', '/panel/app/conversations/19');
  const conversation = { id: 19, state: 'human', customer_id: 19, customer: { id: 19, name: 'Ana' }, summary: 'Consulta de prueba', reply_window_open: true };
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), window.location.origin).pathname;
    return new Response(JSON.stringify(path === '/panel/api/conversations' ? { items: [conversation], counts: { all: 1, human: 1 }, total: 1 }
      : path === '/panel/api/conversations/19' ? { conversation, messages: [], messages_total: 0 } : {}));
  });
  try {
    render(<AppShell user={admin} />);
    expect(await screen.findByRole('heading', { name: 'Ana', level: 1 })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Volver a conversaciones' })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Cola de conversaciones' })).toBeNull();
  } finally { vi.unstubAllGlobals(); }
});

it('keeps the queue beside the thread without a back action at 80rem and above', async () => {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  window.history.replaceState({}, '', '/panel/app/conversations');
  const conversation = { id: 19, state: 'human', customer_id: 19, customer: { id: 19, name: 'Ana' }, summary: 'Consulta de prueba', reply_window_open: true };
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), window.location.origin).pathname;
    return new Response(JSON.stringify(path === '/panel/api/conversations' ? { items: [conversation], counts: { all: 1, human: 1 }, total: 1 } : {}));
  });
  try {
    render(<AppShell user={admin} />);
    expect(await screen.findByRole('heading', { name: 'Selecciona una conversación' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Volver a conversaciones' })).toBeNull();
  } finally { vi.unstubAllGlobals(); }
});

it('restores the conversation search and tab after returning from a mobile thread', async () => {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  window.history.replaceState({}, '', '/panel/app/conversations');
  const conversation = { id: 19, state: 'human', customer_id: 19, customer: { id: 19, name: 'Ana Prueba' }, summary: 'Consulta de prueba', reply_window_open: true };
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), window.location.origin).pathname;
    if (path === '/panel/api/conversations') return new Response(JSON.stringify({ items: [conversation], counts: { all: 1, human: 1 }, total: 1, offset: 0, limit: 10 }));
    if (path === '/panel/api/conversations/19') return new Response(JSON.stringify({ conversation, messages: [], messages_total: 0 }));
    if (path === '/panel/api/chat/active-runs') return new Response(JSON.stringify({ active_runs: [] }));
    return new Response(JSON.stringify({ notifications: [] }));
  });
  try {
    const user = userEvent.setup();
    render(<AppShell user={admin} />);
    const search = await screen.findByRole('searchbox', { name: 'Buscar conversaciones' });
    await user.type(search, 'Ana');
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes('q=Ana'))).toBe(true));
    await user.click(screen.getByRole('tab', { name: /atención humana/i }));
    await user.click(await screen.findByRole('button', { name: 'Abrir conversación de Ana Prueba' }));
    await screen.findByRole('heading', { name: 'Ana Prueba', level: 1 });
    await user.click(screen.getByRole('button', { name: 'Volver a conversaciones' }));
    expect(await screen.findByRole('searchbox', { name: 'Buscar conversaciones' })).toHaveValue('Ana');
    expect(screen.getByRole('tab', { name: /atención humana/i })).toHaveAttribute('aria-selected', 'true');
  } finally { vi.unstubAllGlobals(); }
});

it('restores the client search and consent filter without restoring bulk selection after a ficha', async () => {
  window.history.replaceState({}, '', '/panel/app/clients');
  const client = { id: 7, name: 'Ana Prueba', phone_e164: '+56911111111', state: 'nuevo', consent_status: true, created_at: '2026-08-25', archived_at: null };
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = new URL(String(input), window.location.origin).pathname;
    if (path === '/panel/api/clients') return new Response(JSON.stringify({ clients: [client] }));
    if (path === '/panel/api/clients/7') return new Response(JSON.stringify({ customer: client, memo: '', notes: [], history: { conversations: [], cases: [], messages: [] } }));
    if (path === '/panel/api/clients/7/memories') return new Response(JSON.stringify({ memories: [] }));
    if (path === '/panel/api/chat/active-runs') return new Response(JSON.stringify({ active_runs: [] }));
    return new Response(JSON.stringify({ notifications: [] }));
  });
  try {
    const user = userEvent.setup();
    render(<AppShell user={admin} />);
    const search = await screen.findByRole('searchbox', { name: 'Buscar clientes' });
    await user.type(search, 'Ana');
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes('q=Ana'))).toBe(true));
    await user.selectOptions(screen.getByRole('combobox', { name: 'Consentimiento' }), 'true');
    const rowSelection = await screen.findAllByRole('checkbox', { name: 'Seleccionar Ana Prueba' });
    await user.click(rowSelection[0]);
    await user.click(screen.getByRole('link', { name: /Ana Prueba.*\+56911111111/ }));
    await screen.findByRole('heading', { name: 'Ana Prueba', level: 1 });
    await user.click(screen.getByRole('button', { name: 'Volver' }));
    expect(await screen.findByRole('searchbox', { name: 'Buscar clientes' })).toHaveValue('Ana');
    expect(screen.getByRole('combobox', { name: 'Consentimiento' })).toHaveValue('true');
    expect(screen.getAllByRole('checkbox', { name: 'Seleccionar Ana Prueba' })[0]).not.toBeChecked();
  } finally { vi.unstubAllGlobals(); }
});

describe('AppShell — notification destinations and shared state', () => {
  it('opens a visit notification and marks it read from the popover', async () => {
    window.history.replaceState({}, '', '/panel/app/');
    const calls: string[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      calls.push(path);
      if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [{ id: 31, user_id: 1, operation_id: 9, title: 'Visita reagendada', content: 'Una visita cambió de horario.', source: 'appointment', source_entity: 'appointment', source_id: '7', channel: 'panel', status: 'sent', read_at: null, created_at: null }] }), { status: 200 });
      if (path === '/panel/api/notifications/31/read') return new Response(JSON.stringify({ notification: { id: 31, read_at: '2026-09-03T12:00:01Z' } }), { status: 200 });
      if (path === '/panel/api/appointments/7') return new Response(JSON.stringify({ appointment: { id: 7, service: 'Visita técnica', customer_id: 2, case_id: 3, technician_id: 4, local_start: '2026-09-26T10:00:00', timezone: 'America/Santiago', starts_at: '2026-09-26T13:00:00Z', ends_at: '2026-09-26T14:00:00Z', duration_minutes: 60, status: 'booked', history: [] }, customer: { id: 2, name: 'Ana' }, case: { id: 3, conversation_id: null }, conversation_summary: null }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    const { container } = render(<AppShell user={operador} />);
    await headerActions(container).findByRole('button', { name: 'Notificaciones (1 sin leer)' });
    const user = userEvent.setup();
    await user.click(headerActions(container).getByRole('button', { name: 'Notificaciones (1 sin leer)' }));
    await user.click(await screen.findByRole('button', { name: /Visita reagendada/i }));
    expect(window.location.pathname).toBe('/panel/app/agenda/7');
    expect(calls).toContain('/panel/api/notifications/31/read');
    expect(await screen.findByRole('heading', { name: 'Visita técnica' })).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('opens a conversation notification and marks it read from the center', async () => {
    window.history.replaceState({}, '', '/panel/app/notifications');
    const calls: string[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      calls.push(path);
      if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [{ id: 41, user_id: 1, operation_id: 11, title: 'Emergencia en curso', content: 'Atiende la conversación.', source: 'emergencia', source_entity: 'conversation', source_id: '19', channel: 'panel', status: 'sent', read_at: null, created_at: null }] }), { status: 200 });
      if (path === '/panel/api/notifications/41/read') return new Response(JSON.stringify({ notification: { id: 41, read_at: '2026-09-03T12:00:01Z' } }), { status: 200 });
      if (path === '/panel/api/conversations/19') return new Response(JSON.stringify({ conversation: { id: 19, customer_id: 2, state: 'human', created_at: '2026-09-03T12:00:00Z', customer: { id: 2, name: 'Cliente' } }, messages: [], messages_total: 0 }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    render(<AppShell user={admin} />);
    await userEvent.setup().click(await screen.findByRole('button', { name: /Emergencia en curso/ }));
    expect(window.location.pathname).toBe('/panel/app/conversations/19');
    expect(calls).toContain('/panel/api/notifications/41/read');
    expect(await screen.findByRole('heading', { name: 'Cliente', level: 1 })).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('reflects mark-all from the popover in the center and rolls back visibly on failure', async () => {
    window.history.replaceState({}, '', '/panel/app/');
    let markAllCalls = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/notifications/read-all') {
        markAllCalls += 1;
        return markAllCalls === 1 ? new Response('failure', { status: 500 }) : new Response(JSON.stringify({ ok: true, read: 1 }), { status: 200 });
      }
      if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [{ id: 32, user_id: 1, operation_id: 10, title: 'Alerta de costo', content: 'Límite cercano.', source: 'cost_alert', source_entity: null, source_id: null, channel: 'panel', status: 'sent', read_at: null, created_at: null }] }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    const { container } = render(<AppShell user={admin} />);
    const user = userEvent.setup();
    await headerActions(container).findByRole('button', { name: 'Notificaciones (1 sin leer)' });
    await user.click(headerActions(container).getByRole('button', { name: 'Notificaciones (1 sin leer)' }));
    await user.click(screen.getByRole('button', { name: 'Marcar todas como leídas' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('No pudimos marcar todas las notificaciones como leídas');
    expect(headerActions(container).getByRole('button', { name: 'Notificaciones (1 sin leer)' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Marcar todas como leídas' }));
    expect(await headerActions(container).findByRole('button', { name: 'Notificaciones' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Ver todas las notificaciones' }));
    expect(await screen.findByText('Leída')).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('debounces realtime bursts and refreshes on socket recovery and window focus', async () => {
    vi.useFakeTimers();
    try {
      let requestCount = 0;
      const recoveryListeners: Array<() => Promise<void>> = [];
      vi.spyOn(realtimeClient, 'subscribe').mockImplementation(() => () => true);
      vi.spyOn(realtimeClient, 'registerRecovery').mockImplementation((listener) => { recoveryListeners.push(listener); return () => true; });
      vi.spyOn(realtimeClient, 'connect').mockImplementation(() => undefined);
      vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
        const path = new URL(String(input), 'http://localhost').pathname;
        if (path === '/panel/api/notifications') {
          requestCount += 1;
          return new Response(JSON.stringify({ notifications: [] }), { status: 200 });
        }
        return new Response('{}', { status: 200 });
      });
      render(<AppShell user={admin} />);
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(requestCount).toBe(1);
      const subscriber = vi.mocked(realtimeClient.subscribe).mock.calls.at(-1)?.[0];
      subscriber?.({ type: 'notification', data: {} });
      subscriber?.({ type: 'notification', data: {} });
      subscriber?.({ type: 'notification', data: {} });
      await act(async () => { await vi.advanceTimersByTimeAsync(599); });
      expect(requestCount).toBe(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); await Promise.resolve(); });
      expect(requestCount).toBe(2);
      await act(async () => { await recoveryListeners[0](); });
      expect(requestCount).toBe(3);
      await act(async () => { window.dispatchEvent(new Event('focus')); await Promise.resolve(); await Promise.resolve(); });
      expect(requestCount).toBe(4);
    } finally {
      vi.useRealTimers();
      vi.restoreAllMocks();
    }
  });

  it('keeps a confirmed read when an older notification fetch resolves afterwards', async () => {
    window.history.replaceState({}, '', '/panel/app/notifications');
    let resolveOld!: (response: Response) => void;
    let listCount = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/notifications') {
        listCount += 1;
        if (listCount === 1) return await new Promise<Response>((resolve) => { resolveOld = resolve; });
        return new Response(JSON.stringify({ notifications: [{ id: 55, user_id: 1, operation_id: 2, title: 'Emergencia', content: 'Revisar.', source: 'emergencia', source_entity: null, source_id: null, channel: 'panel', status: 'sent', read_at: null, created_at: null }] }), { status: 200 });
      }
      if (path === '/panel/api/notifications/55/read') return new Response(JSON.stringify({ notification: { id: 55, read_at: '2026-09-03T12:00:01Z' } }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    render(<AppShell user={admin} />);
    await act(async () => { window.dispatchEvent(new Event('focus')); await Promise.resolve(); await Promise.resolve(); });
    // The page opens on "No leídas", where a read row leaves the list. Switch to every
    // notification so the confirmed read stays visible for the race this test pins.
    await userEvent.setup().click(screen.getByRole('tab', { name: 'Todas' }));
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Marcar como leída' }));
    expect(await screen.findByText('Leída')).toBeInTheDocument();
    await act(async () => { resolveOld(new Response(JSON.stringify({ notifications: [{ id: 55, user_id: 1, operation_id: 2, title: 'Emergencia', content: 'Revisar.', source: 'emergencia', source_entity: null, source_id: null, channel: 'panel', status: 'sent', read_at: null, created_at: null }] }), { status: 200 })); await Promise.resolve(); });
    expect(screen.getByText('Leída')).toBeInTheDocument();
    expect(headerActions(document.body).getByRole('button', { name: 'Notificaciones' })).toBeInTheDocument();
    vi.restoreAllMocks();
  });
});

describe('AppShell — desktop sidebar collapse (icon-only ⇄ full nav)', () => {
  /** Nav button lookup by aria-label; the sidebar keeps its base
   *  `display: none` in jsdom (no ≥64rem media query), so role queries
   *  exclude it — attribute queries only, same as the `sidebar()` helper. */
  const navButtonByLabel = (container: HTMLElement, label: string) =>
    Array.from(
      container.querySelectorAll<HTMLButtonElement>('.panel-shell__sidebar .panel-shell__navigation-button'),
    ).find((button) => button.getAttribute('aria-label') === label);

  /** Desktop collapse toggle lives beside the content heading. */
  const collapseButton = (container: HTMLElement) =>
    container.querySelector<HTMLButtonElement>('.panel-shell__collapse-button')!;

  it('toggles aria-expanded, hides labels and keeps icon-only buttons named via aria-label', async () => {
    const user = userEvent.setup();
    const { container } = render(<AppShell user={admin} />);
    const s = sidebar(container);

    // Expanded by default: full labels and a named panel control.
    const toggle = collapseButton(container);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveAttribute('aria-label', 'Colapsar panel lateral');
    expect(toggle.querySelector('svg')).toHaveAttribute('stroke', 'currentColor');
    expect(s.getByText('Clientes')).toBeInTheDocument();
    expect(s.getByText('Conversaciones')).toBeInTheDocument();

    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveAttribute('aria-label', 'Expandir panel lateral');
    // Labels are gone, but the icon-only buttons keep an accessible name.
    expect(s.queryByText('Clientes')).not.toBeInTheDocument();
    expect(s.queryByText('Conversaciones')).not.toBeInTheDocument();
    expect(navButtonByLabel(container, 'Clientes')).toHaveAttribute('aria-label', 'Clientes');
    expect(navButtonByLabel(container, 'Clientes')).toHaveAttribute('title', 'Clientes');
    // The compact brand mark is decorative; the Brand container keeps its accessible name.
    expect(s.getByLabelText('Lumat, panel operativo')).toBeInTheDocument();
    expect(s.getByLabelText('ana — Administrador')).toBeInTheDocument();

    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(s.getByText('Clientes')).toBeInTheDocument();
  });

  it('keeps nav reachable and the active state marked while collapsed', async () => {
    const user = userEvent.setup();
    const { container } = render(<AppShell user={operador} />);
    await user.click(collapseButton(container));

    const panelBtn = navButtonByLabel(container, 'Panel unificado');
    expect(panelBtn).toHaveAttribute('aria-current', 'page');
    const clientesBtn = navButtonByLabel(container, 'Clientes')!;
    expect(clientesBtn).not.toHaveAttribute('aria-current', 'page');

    await user.click(clientesBtn);
    expect(screen.getByRole('heading', { name: 'Clientes', level: 1 })).toBeInTheDocument();
    expect(panelBtn).not.toHaveAttribute('aria-current', 'page');
    expect(clientesBtn).toHaveAttribute('aria-current', 'page');
  });

  it('keeps long navigation labels available instead of clipping them', () => {
    const { container } = render(<AppShell user={admin} />);
    const label = within(container.querySelector('.panel-shell__sidebar') as HTMLElement).getByText('Base de Conocimientos');
    expect(label).toHaveTextContent('Base de Conocimientos');
  });
});

describe('AppShell — native History API routing', () => {
  it('derives the initial view from the URL and updates clean paths on navigation', async () => {
    window.history.replaceState({}, '', '/panel/app/clients');
    const user = userEvent.setup();
    const { container } = render(<AppShell user={operador} />);

    expect(screen.getByRole('heading', { name: 'Clientes', level: 1 })).toBeInTheDocument();
    expect(sidebar(container).getByText('Clientes').closest('button')).toHaveAttribute('aria-current', 'page');

    await user.click(mobileDrawerTrigger(container));
    await user.click(within(screen.getByRole('dialog', { name: 'Navegación' })).getByRole('button', { name: 'Conversaciones' }));
    expect(window.location.pathname).toBe('/panel/app/conversations');
    expect(screen.getByRole('heading', { name: 'Conversaciones', level: 1 })).toBeInTheDocument();
  });

  it('supports popstate navigation and falls back unknown paths without leaking listeners', async () => {
    const user = userEvent.setup();
    const addSpy = vi.spyOn(window, 'addEventListener');
    const removeSpy = vi.spyOn(window, 'removeEventListener');
    const { container, unmount } = render(<AppShell user={operador} />);

    await user.click(mobileDrawerTrigger(container));
    await user.click(within(screen.getByRole('dialog', { name: 'Navegación' })).getByRole('button', { name: 'Clientes' }));
    window.history.pushState({}, '', '/panel/app/conversations');
    window.dispatchEvent(new PopStateEvent('popstate'));
    expect(await screen.findByRole('heading', { name: 'Conversaciones', level: 1 })).toBeInTheDocument();

    window.history.pushState({}, '', '/panel/app/not-a-view');
    window.dispatchEvent(new PopStateEvent('popstate'));
    expect(window.location.pathname).toBe('/panel/app/');
    expect(await screen.findByRole('heading', { name: 'Dashboard', level: 1 })).toBeInTheDocument();

    unmount();
    expect(addSpy.mock.calls.some(([type]) => type === 'popstate')).toBe(true);
    expect(removeSpy.mock.calls.some(([type]) => type === 'popstate')).toBe(true);
    addSpy.mockRestore();
    removeSpy.mockRestore();
  });
});

describe('AppShell — agent shell grammar', () => {
  it('decrements the shell unread badge when a notification is read on the full page', async () => {
    window.history.replaceState({}, '', '/panel/app/notifications');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/notifications/1/read') return new Response(JSON.stringify({ notification: { id: 1, read_at: '2026-09-03T12:00:01Z' } }), { status: 200 });
      if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [{ id: 1, user_id: 1, operation_id: 1, title: 'Aviso urgente', content: 'Caso nuevo', source: 'case', channel: 'email', status: 'sent', read_at: null, created_at: null }] }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    const { container } = render(<AppShell user={admin} />);

    expect(await headerActions(container).findByRole('button', { name: 'Notificaciones (1 sin leer)' })).toBeInTheDocument();
    // Same as above: observe the badge under the "Todas" filter, which the page offers on demand.
    await userEvent.setup().click(screen.getByRole('tab', { name: 'Todas' }));
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Marcar como leída' }));
    expect(await headerActions(container).findByRole('button', { name: 'Notificaciones' })).toBeInTheDocument();
    expect(screen.getByText('Leída')).toBeInTheDocument();
  });

  it('opens the full notification page on the unread filter when something is unread', async () => {
    window.history.replaceState({}, '', '/panel/app/notifications');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [
        { id: 1, user_id: 1, operation_id: 1, title: 'Aviso urgente', content: 'Caso nuevo', source: 'case', channel: 'panel', status: 'sent', read_at: null, created_at: null },
        { id: 2, user_id: 1, operation_id: 2, title: 'Aviso ya resuelto', content: 'Caso viejo', source: 'case', channel: 'panel', status: 'sent', read_at: '2026-09-01T10:00:00Z', created_at: null },
      ] }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    render(<AppShell user={admin} />);

    const filter = await screen.findByRole('tab', { name: /No leídas/ });
    await waitFor(() => expect(filter).toHaveAttribute('aria-selected', 'true'));
    expect(await screen.findByText('Aviso urgente')).toBeInTheDocument();
    expect(screen.queryByText('Aviso ya resuelto')).not.toBeInTheDocument();
  });

  it('keeps mark-all working from the notification popover', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path === '/panel/api/notifications/read-all') return new Response(JSON.stringify({ ok: true, read: 1 }), { status: 200 });
      if (path === '/panel/api/notifications') return new Response(JSON.stringify({ notifications: [{ id: 1, user_id: 1, operation_id: 1, title: 'Aviso', content: 'Caso', source: 'case', channel: 'email', status: 'sent', read_at: null, created_at: null }] }), { status: 200 });
      return new Response('{}', { status: 200 });
    });
    const { container } = render(<AppShell user={admin} />);
    await headerActions(container).findByRole('button', { name: 'Notificaciones (1 sin leer)' });
    await userEvent.setup().click(headerActions(container).getByRole('button', { name: 'Notificaciones (1 sin leer)' }));
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Marcar todas como leídas' }));
    expect(await headerActions(container).findByRole('button', { name: 'Notificaciones' })).toBeInTheDocument();
  });

  it('opens the notification popover and navigates to the full center', async () => {
    const user = userEvent.setup();
    const logout = vi.fn();
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => String(input).includes('/notifications')
      ? new Response(JSON.stringify({ notifications: [{ id: 1, title: 'Aviso', content: 'Caso', source: 'case', channel: 'email', status: 'sent', read_at: null, created_at: null }] }), { status: 200 })
      : new Response(JSON.stringify({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' }), { status: 200 }));
    const { container } = render(<AppShell user={admin} onLogout={logout} />);

    const bell = await headerActions(container).findByRole('button', { name: 'Notificaciones (1 sin leer)' });

    await user.click(bell);
    const popover = screen.getByRole('dialog', { name: 'Notificaciones' });
    expect(popover).toBeInTheDocument();
    expect(headerActions(container).getByRole('button', { name: /notificaciones \(1 sin leer\)/i })).toBeInTheDocument();
    expect(headerActions(container).getByRole('button', { name: /abrir menú de usuario/i })).toBeInTheDocument();
    await user.click(within(popover).getByRole('button', { name: 'Ver todas las notificaciones' }));
    expect(window.location.pathname).toBe('/panel/app/notifications');
    expect(await screen.findByRole('heading', { name: 'Notificaciones' })).toBeInTheDocument();
    expect(logout).not.toHaveBeenCalled();
  });

  it('closes an open account menu when notifications are opened', async () => {
    const user = userEvent.setup();
    const { container } = render(<AppShell user={admin} />);
    const header = headerActions(container);
    await user.click(header.getByRole('button', { name: /abrir menú de usuario/i }));
    expect(header.getByRole('menu', { name: 'Cuenta de ana' })).toBeInTheDocument();
    await user.click(header.getByRole('button', { name: /notificaciones/i }));
    expect(screen.getByRole('dialog', { name: 'Notificaciones' })).toBeInTheDocument();
    expect(header.queryByRole('menu', { name: 'Cuenta de ana' })).not.toBeInTheDocument();
    expect(header.getByRole('button', { name: /abrir menú de usuario/i })).toBeInTheDocument();
  });

  it('shows a truthful notification loading and error state without polling', async () => {
    const requests: string[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      requests.push(String(input));
      if (String(input).includes('/notifications')) return new Response('failure', { status: 500 });
      return new Response(JSON.stringify({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' }), { status: 200 });
    });
    const { container } = render(<AppShell user={admin} />);

    expect(headerActions(container).getByRole('button', { name: /cargando notificaciones/i })).toBeInTheDocument();
    expect(await headerActions(container).findByRole('button', { name: /notificaciones no disponibles/i })).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(requests.filter((path) => path.includes('/notifications'))).toHaveLength(1);
  });

  it('refreshes notification data and unread count on a realtime notification envelope', async () => {
    const subscribe = vi.spyOn(realtimeClient, 'subscribe');
    vi.spyOn(realtimeClient, 'connect').mockImplementation(() => undefined);
    let notificationRequests = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input).includes('/notifications')) {
        notificationRequests += 1;
        const notifications = notificationRequests === 1 ? [] : [{ id: 1, user_id: 1, operation_id: 1, title: 'Emergencia detectada', content: 'Caso urgente', source: 'emergencia', channel: 'panel', status: 'sent', read_at: null, created_at: null }];
        return new Response(JSON.stringify({ notifications }), { status: 200 });
      }
      return new Response(JSON.stringify({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-08-25' }), { status: 200 });
    });
    const { container } = render(<AppShell user={admin} />);
    await waitFor(() => expect(notificationRequests).toBe(1));

    subscribe.mock.calls[0][0]({ type: 'notification', data: {} });

    expect(await headerActions(container).findByRole('button', { name: 'Notificaciones (1 sin leer)' })).toBeInTheDocument();
    expect(notificationRequests).toBe(2);
    vi.restoreAllMocks();
  });

  it('renders the five approved mobile destinations and keeps notifications reachable in the header', async () => {
    const user = userEvent.setup();
    const { container, rerender } = render(<AppShell user={admin} />);
    const footer = within(container.querySelector('.panel-shell__footer-nav') as HTMLElement);
    expect(footer.getAllByRole('button').map((button) => button.getAttribute('aria-label'))).toEqual([
      'Panel', 'Chats', 'Asistente', 'Agenda', 'Clientes',
    ]);
    expect(footer.getByRole('button', { name: 'Panel' })).toHaveAttribute('aria-current', 'page');
    expect(footer.getByRole('button', { name: 'Asistente' })).toHaveClass('panel-shell__footer-nav--primary');
    const notificationButton = headerActions(container).getByRole('button', { name: /notificaciones/i });
    expect(notificationButton).toBeInTheDocument();
    await user.click(notificationButton);
    expect(screen.getByRole('dialog', { name: 'Notificaciones' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Cerrar notificaciones' }));
    rerender(<AppShell user={operador} />);
    expect(within(container.querySelector('.panel-shell__footer-nav') as HTMLElement)
      .getAllByRole('button').map((button) => button.getAttribute('aria-label'))).toEqual([
        'Panel', 'Chats', 'Asistente', 'Agenda', 'Clientes',
      ]);
  });

  it('renders the optional inspector without active-thread chrome', () => {
    render(
      <AppShell
        user={admin}
        inspector={<div>Contexto del cliente</div>}
      />,
    );

    expect(screen.getByRole('complementary', { name: 'Inspector operacional' })).toHaveTextContent('Contexto del cliente');
    expect(screen.queryByRole('region', { name: 'Conversaciones activas' })).not.toBeInTheDocument();
  });
});

describe('AppShell — emergency acknowledgement gate across entry points', () => {
  const pendingEmergency = {
    id: 22,
    summary: 'Fuga de gas en la cocina',
    service: 'Gasfitería',
    escalated_at: '2026-09-27T17:00:00Z',
    created_at: '2026-09-27T16:50:00Z',
  };
  const pendingConversation = {
    id: 44,
    customer_id: 12,
    wa_phone: '+56911112222',
    state: 'human',
    version: 1,
    summary: 'No enciende',
    latest_inbound_at: null,
    reply_window_open: true,
    delivery_summary: { failed: 0, pending: 0, sending: 0, sent: 0, unknown: 0 },
    last_message_at: null,
    created_at: '2026-09-27T10:00:00Z',
    closed_at: null,
    customer: { id: 12, name: 'Lucía', phone_e164: '+56911112222' },
    case: { id: 22, service: 'Gasfitería', priority: 'high', status: 'open', emergency: true, summary: 'Fuga de gas en la cocina', acknowledged_at: null, closed_at: null, ack_by: null },
    case_id: 22,
    emergency: true,
    acknowledged_at: null,
  };
  const pendingThreadPayload = { conversation: pendingConversation, messages: [], messages_total: 0, pending_emergencies: [pendingEmergency], content_locked: true };
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  const stubAllTiers = (matches: boolean) => vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  const localTime = (iso: string) => new Intl.DateTimeFormat('es-CL', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(iso));

  it('gates a direct conversation URL and returns to the queue on Volver without acknowledging', async () => {
    stubAllTiers(false);
    window.history.replaceState({}, '', '/panel/app/conversations/44');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/panel/api/conversations/44') return json(pendingThreadPayload);
      if (url.pathname === '/panel/api/conversations') return json({ items: [pendingConversation], total: 1, offset: 0, limit: 10, counts: { all: 1, human: 0, emergency: 1, case: 1, closed: 0 } });
      if (url.pathname === '/panel/api/notifications') return json({ notifications: [] });
      if (url.pathname === '/panel/api/chat/active-runs') return json({ active_runs: [] });
      return json({});
    });
    try {
      render(<AppShell user={operador} />);
      const dialog = await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' });
      expect(screen.queryByText('Hola')).not.toBeInTheDocument();
      expect(screen.queryByRole('region', { name: 'Mensajes de la conversación' })).not.toBeInTheDocument();
      expect(screen.queryByRole('textbox', { name: /respuesta/i })).not.toBeInTheDocument();

      await userEvent.setup().click(within(dialog).getByRole('button', { name: 'Volver' }));

      await waitFor(() => expect(window.location.pathname).toBe('/panel/app/conversations'));
      expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument();
      expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/ack'))).toHaveLength(0);
    } finally {
      vi.unstubAllGlobals();
      vi.restoreAllMocks();
    }
  });

  it('gates a conversation opened from the list queue', async () => {
    stubAllTiers(false);
    window.history.replaceState({}, '', '/panel/app/conversations');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/panel/api/conversations') return json({ items: [pendingConversation], total: 1, offset: 0, limit: 10, counts: { all: 1, human: 0, emergency: 1, case: 1, closed: 0 } });
      if (url.pathname === '/panel/api/conversations/44') return json(pendingThreadPayload);
      if (url.pathname === '/panel/api/notifications') return json({ notifications: [] });
      if (url.pathname === '/panel/api/chat/active-runs') return json({ active_runs: [] });
      return json({});
    });
    try {
      render(<AppShell user={operador} />);
      await userEvent.setup().click(await screen.findByRole('button', { name: 'Abrir conversación #44' }));
      expect(await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' })).toBeInTheDocument();
      expect(screen.queryByRole('region', { name: 'Mensajes de la conversación' })).not.toBeInTheDocument();
      expect(window.location.pathname).toBe('/panel/app/conversations/44');
    } finally {
      vi.unstubAllGlobals();
      vi.restoreAllMocks();
    }
  });

  it('gates a conversation opened from the dashboard, refreshes detail and queue after ack, and shows the indicator', async () => {
    stubAllTiers(true);
    window.history.replaceState({}, '', '/panel/app/');
    const ackedAt = '2026-09-27T17:32:00Z';
    let acknowledged = false;
    let threadGets = 0;
    let listGets = 0;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/panel/api/cases/22/ack') {
        acknowledged = true;
        return json({ ok: true, acknowledged: true, case: { id: 22, acknowledged_at: ackedAt, ack_by: 'Stefan', emergency: true } });
      }
      if (url.pathname === '/panel/api/conversations/44') {
        threadGets += 1;
        if (!acknowledged) return json(pendingThreadPayload);
        return json({
          conversation: {
            ...pendingConversation,
            acknowledged_at: ackedAt,
            case: { ...pendingConversation.case, acknowledged_at: ackedAt, ack_by: 'Stefan' },
          },
          messages: [{ id: 1, conversation_id: 44, direction: 'inbound', msg_type: 'text', text: 'Hola', media_url: null, created_at: '2026-09-27T17:30:00Z' }],
          messages_total: 1,
          pending_emergencies: [],
          content_locked: false,
        });
      }
      if (url.pathname === '/panel/api/conversations') {
        listGets += 1;
        const emergency = acknowledged ? 0 : 1;
        return json({
          items: [{ ...pendingConversation, acknowledged_at: acknowledged ? ackedAt : null }],
          total: 1,
          offset: 0,
          limit: 10,
          counts: { all: 1, human: 0, emergency, case: 1, closed: 0 },
        });
      }
      if (url.pathname === '/panel/api/kpis') return json({ contacts: 0, motivos: [], derived: 0, visit_requests: 0, window_days: 7, window_start: '2026-09-27' });
      if (url.pathname === '/panel/api/dashboard/today') return json({
        tz: 'America/Santiago',
        local_date: '2026-09-27',
        appointments_today: [],
        unanswered_conversations: [],
        urgent_cases: [{ id: 6, customer_id: 12, conversation_id: 44, customer_name: 'Lucía', service: 'calefont', summary: 'No enciende', emergency: true, escalated_at: '2026-09-27T10:00:00Z' }],
        urgent_cases_total: 1,
      });
      if (url.pathname === '/panel/api/dashboard/trend') return json({ buckets: [] });
      if (url.pathname === '/panel/api/notifications') return json({ notifications: [] });
      if (url.pathname === '/panel/api/chat/active-runs') return json({ active_runs: [] });
      return json({});
    });
    try {
      const user = userEvent.setup();
      render(<AppShell user={admin} />);
      await user.click(await screen.findByRole('button', { name: 'Lucía' }));

      const dialog = await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' });
      expect(screen.queryByText('Hola')).not.toBeInTheDocument();
      await user.click(within(dialog).getByRole('button', { name: 'Reconocer emergencia' }));

      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument());
      expect(await screen.findByText('Hola')).toBeInTheDocument();
      expect(await screen.findByRole('tab', { name: /emergencias.*0/i })).toBeInTheDocument();
      await waitFor(() => expect(listGets).toBeGreaterThanOrEqual(2));
      expect(threadGets).toBeGreaterThanOrEqual(2);
      expect(fetchMock).toHaveBeenCalledWith('/panel/api/cases/22/ack', expect.objectContaining({ method: 'POST' }));
      expect(window.location.pathname).toBe('/panel/app/conversations/44');

      await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
      expect(screen.getAllByText(`Emergencia reconocida por Stefan · ${localTime(ackedAt)}`).length).toBeGreaterThan(0);
      expect(document.querySelector(".conversation-thread__ack-note")).not.toBeNull();
    } finally {
      vi.unstubAllGlobals();
      vi.restoreAllMocks();
    }
  });
});
