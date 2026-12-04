import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { NotificationCenter } from './NotificationCenter';
import type { PanelNotification } from '../../types';

const notifications: PanelNotification[] = [
  { id: 1, user_id: 1, operation_id: 1, title: 'Nueva visita', content: 'Caso 9', source: 'appointment', source_entity: 'appointment', source_id: '9', channel: 'panel', status: 'sent', read_at: null, created_at: '2026-09-03T12:00:00Z' },
  { id: 2, user_id: 1, operation_id: 2, title: 'Emergencia', content: 'Revisar conversación', source: 'emergencia', source_entity: 'conversation', source_id: '22', channel: 'panel', status: 'sent', read_at: null, created_at: null },
  { id: 3, user_id: 1, operation_id: 3, title: 'Costo cercano', content: 'Límite próximo', source: 'cost_alert', source_entity: null, source_id: null, channel: 'panel', status: 'sent', read_at: null, created_at: null },
  { id: 4, user_id: 1, operation_id: 4, title: 'Falló el envío', content: 'Entrega permanente fallida', source: 'notification_failure', source_entity: null, source_id: null, channel: 'panel', status: 'sent', read_at: null, created_at: null },
];

function renderCenter(overrides: Partial<React.ComponentProps<typeof NotificationCenter>> = {}) {
  const props: React.ComponentProps<typeof NotificationCenter> = {
    notifications,
    state: { status: 'ready', unread: 4 },
    unreadOnly: false,
    onUnreadOnlyChange: vi.fn(),
    onMarkRead: vi.fn(),
    pendingReadIds: [],
    readErrors: {},
    onOpenNotification: vi.fn(),
    ...overrides,
  };
  return { ...render(<NotificationCenter {...props} />), props };
}

describe('NotificationCenter', () => {
  it('renders source labels and makes only known destination rows actionable', () => {
    const { props } = renderCenter();
    expect(screen.getByRole('heading', { name: 'Notificaciones' })).toBeInTheDocument();
    expect(screen.getByText('Origen: Agenda')).toBeInTheDocument();
    expect(screen.getByText('Origen: Emergencias')).toBeInTheDocument();
    expect(screen.getByText('Origen: Alertas de costo')).toBeInTheDocument();
    expect(screen.getByText('Origen: Fallos de notificación')).toBeInTheDocument();
    for (const icon of ['lucide-calendar-days', 'lucide-shield-alert', 'lucide-circle-dollar-sign', 'lucide-circle-alert']) {
      expect(document.querySelector(`.${icon}`)).toBeInTheDocument();
    }
    expect(screen.getByRole('button', { name: /Nueva visita\. Ir a la visita/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Emergencia\. Ir a la conversación/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Costo cercano' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Falló el envío' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Nueva visita\. Ir a la visita/ }));
    expect(props.onOpenNotification).toHaveBeenCalledWith(notifications[0]);
  });

  it('resolves the initial unread filter once when the unread count is known', () => {
    const onUnreadOnlyChange = vi.fn();
    const { rerender } = renderCenter({ onUnreadOnlyChange, unreadOnly: false, state: { status: 'ready', unread: 4 } });
    expect(onUnreadOnlyChange).toHaveBeenCalledExactlyOnceWith(true);

    rerender(<NotificationCenter notifications={notifications} state={{ status: 'ready', unread: 0 }} unreadOnly={false} onUnreadOnlyChange={onUnreadOnlyChange} onMarkRead={vi.fn()} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(onUnreadOnlyChange).toHaveBeenCalledExactlyOnceWith(true);
  });

  it('resolves the initial filter to all when the loaded unread count is zero', () => {
    const onUnreadOnlyChange = vi.fn();
    renderCenter({ onUnreadOnlyChange, unreadOnly: true, state: { status: 'ready', unread: 0 } });
    expect(onUnreadOnlyChange).toHaveBeenCalledExactlyOnceWith(false);
  });

  it('shows all and unread tabs with the unread count and no checkbox', () => {
    renderCenter();
    expect(screen.getByRole('tablist', { name: 'Filtrar notificaciones' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Todas' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /No leídas.*4/ })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });

  it('filters rows when choosing Todas and No leídas', () => {
    const rows = notifications.map((notification) => ({ ...notification }));
    rows[0].read_at = '2026-09-03T12:00:01Z';
    const { rerender } = renderCenter({ notifications: rows, unreadOnly: true });
    fireEvent.click(screen.getByRole('tab', { name: 'Todas' }));
    rerender(<NotificationCenter notifications={rows} state={{ status: 'ready', unread: 3 }} unreadOnly={false} onUnreadOnlyChange={vi.fn()} onMarkRead={vi.fn()} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(screen.getByText('Nueva visita')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: /No leídas/ }));
    rerender(<NotificationCenter notifications={rows} state={{ status: 'ready', unread: 3 }} unreadOnly={true} onUnreadOnlyChange={vi.fn()} onMarkRead={vi.fn()} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(screen.queryByText('Nueva visita')).not.toBeInTheDocument();
    expect(screen.getByText('Emergencia')).toBeInTheDocument();
  });

  it('removes a marked notification from No leídas and keeps it marked in Todas', () => {
    const onMarkRead = vi.fn();
    const { rerender } = renderCenter({ unreadOnly: true, onMarkRead });
    // Every fixture row is unread, so the page offers one action per row.
    fireEvent.click(screen.getAllByRole('button', { name: 'Marcar como leída' })[0]);
    expect(onMarkRead).toHaveBeenCalledWith(1);
    const marked = notifications.map((notification, index) => index === 0 ? { ...notification, read_at: '2026-09-03T12:00:01Z' } : notification);
    rerender(<NotificationCenter notifications={marked} state={{ status: 'ready', unread: 3 }} unreadOnly={true} onUnreadOnlyChange={vi.fn()} onMarkRead={onMarkRead} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(screen.queryByText('Nueva visita')).not.toBeInTheDocument();
    rerender(<NotificationCenter notifications={marked} state={{ status: 'ready', unread: 3 }} unreadOnly={false} onUnreadOnlyChange={vi.fn()} onMarkRead={onMarkRead} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(screen.getByText('Nueva visita')).toBeInTheDocument();
    expect(screen.getByText('Leída')).toBeInTheDocument();
    // Only the row just read loses its action; the other unread rows keep theirs.
    const readRow = screen.getByText('Nueva visita').closest('li') as HTMLElement;
    expect(within(readRow).queryByRole('button', { name: 'Marcar como leída' })).not.toBeInTheDocument();

    rerender(<NotificationCenter notifications={notifications} state={{ status: 'ready', unread: 4 }} unreadOnly={true} onUnreadOnlyChange={vi.fn()} onMarkRead={onMarkRead} pendingReadIds={[]} readErrors={{ 1: 'No pudimos marcar la notificación como leída.' }} onOpenNotification={vi.fn()} />);
    expect(screen.getByText('Nueva visita')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Marcar como leída' }).length).toBeGreaterThan(0);
    expect(screen.getByRole('alert')).toHaveTextContent('No pudimos marcar la notificación como leída');
  });

  it('keeps filter-specific empty state copy', () => {
    const { rerender } = renderCenter({ notifications: [], unreadOnly: false });
    expect(screen.getByText('No hay notificaciones')).toBeInTheDocument();
    rerender(<NotificationCenter notifications={[]} state={{ status: 'ready', unread: 0 }} unreadOnly={true} onUnreadOnlyChange={vi.fn()} onMarkRead={vi.fn()} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(screen.getByText('No hay notificaciones no leídas')).toBeInTheDocument();
  });

  it('renders loading and error states', () => {
    const { rerender } = renderCenter({ state: { status: 'loading' } });
    expect(screen.getByRole('status')).toHaveTextContent('Cargando notificaciones');
    rerender(<NotificationCenter notifications={[]} state={{ status: 'error' }} unreadOnly={false} onUnreadOnlyChange={vi.fn()} onMarkRead={vi.fn()} pendingReadIds={[]} readErrors={{}} onOpenNotification={vi.fn()} />);
    expect(screen.getByRole('alert')).toHaveTextContent('No pudimos cargar las notificaciones');
  });
});
