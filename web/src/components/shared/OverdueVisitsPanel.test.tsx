import { describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { OverdueVisitsPanel } from './OverdueVisitsPanel';
import { ToastProvider } from '../primitives/Toast';
import type { AgendaAppointment } from '../../types';

const visit = (id: number, customer_name: string): AgendaAppointment => ({
  id,
  service: `Servicio ${id}`,
  customer_id: id + 100,
  customer_name,
  customer_address: null,
  customer_comuna: null,
  case_id: id + 200,
  case_name: `Caso ${id}`,
  technician_id: id + 300,
  technician_name: 'Luis Pérez',
  local_start: '2026-09-01T10:00:00-04:00',
  timezone: 'America/Santiago',
  starts_at: '2026-09-01T14:00:00+00:00',
  ends_at: `2026-09-${String(id).padStart(2, '0')}T15:00:00+00:00`,
  duration_minutes: 60,
  status: 'booked',
  sync: { status: 'synced', error: null, retry: false },
});

function renderPanel(appointments: AgendaAppointment[], onCloseAppointment = vi.fn(), onBulkClose = vi.fn()) {
  return render(<OverdueVisitsPanel appointments={appointments} onCloseAppointment={onCloseAppointment} onBulkClose={onBulkClose} />);
}

describe('OverdueVisitsPanel', () => {
  it('renders no section when there are no overdue visits', () => {
    const { container } = renderPanel([]);

    expect(container).toBeEmptyDOMElement();
  });

  it('shows each customer and service and offers per-row close', async () => {
    const user = userEvent.setup();
    const onCloseAppointment = vi.fn();
    renderPanel([visit(1, 'Camila Soto'), visit(2, 'Diego Rojas')], onCloseAppointment);

    const section = screen.getByRole('region', { name: 'Visitas vencidas' });
    expect(section).toHaveClass('overdue-visits');
    expect(within(section).getByRole('heading', { name: 'Visitas vencidas' })).toBeInTheDocument();
    expect(within(section).getByText('2')).toHaveClass('overdue-visits__count');
    expect(within(section).getByText('Requieren seguimiento')).toHaveClass('overdue-visits__warning');
    expect(section.querySelector('.overdue-visits__row')).toBeInTheDocument();
    expect(screen.getByText('Camila Soto')).toBeInTheDocument();
    expect(screen.getByText('Servicio 1')).toBeInTheDocument();
    expect(screen.getByText('Diego Rojas')).toBeInTheDocument();
    expect(screen.getByText('Servicio 2')).toBeInTheDocument();
    expect(screen.getAllByText(/Martes 1 de septiembre/)).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Cerrar visita de Camila Soto' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cerrar visita de Camila Soto' }));
    const dialog = screen.getByRole('dialog', { name: 'Cerrar visita' });
    await user.click(within(dialog).getByRole('radio', { name: /No completada/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Confirmar cierre' }));
    expect(onCloseAppointment).toHaveBeenCalledWith(1, 'no_show');
  });

  it('keeps bulk confirmation disabled until one outcome is chosen and previews customers', async () => {
    const user = userEvent.setup();
    const onBulkClose = vi.fn();
    renderPanel([visit(1, 'Camila Soto'), visit(2, 'Diego Rojas')], vi.fn(), onBulkClose);

    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Camila Soto' }));
    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Diego Rojas' }));
    await user.click(screen.getByRole('button', { name: /cerrar\s+\d+\s+visitas?\s+seleccionadas/i }));

    const dialog = screen.getByRole('dialog', { name: 'Cerrar 2 visitas' });
    expect(dialog).toHaveTextContent('Camila Soto');
    expect(dialog).toHaveTextContent('Diego Rojas');
    expect(within(dialog).getByRole('button', { name: 'Confirmar cierre' })).toBeDisabled();
    expect(within(dialog).getByRole('radio', { name: /Completada/ })).not.toBeChecked();
    expect(within(dialog).getByRole('radio', { name: /No completada/ })).not.toBeChecked();

    await user.click(within(dialog).getByRole('radio', { name: /Completada/ }));
    expect(within(dialog).getByRole('button', { name: 'Confirmar cierre' })).toBeEnabled();
  });

  it('keeps only the failed rows of a partial bulk close and names the backend error', async () => {
    const user = userEvent.setup();
    const onBulkClose = vi.fn().mockResolvedValue({
      closed: 1,
      failed: 1,
      results: [
        { id: 1, ok: true, outcome: 'completed', error: null },
        { id: 2, ok: false, outcome: 'completed', error: 'only booked appointments can be closed' },
      ],
    });
    renderPanel([visit(1, 'Camila Soto'), visit(2, 'Diego Rojas')], vi.fn(), onBulkClose);

    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Camila Soto' }));
    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Diego Rojas' }));
    await user.click(screen.getByRole('button', { name: /cerrar\s+\d+\s+visitas?\s+seleccionadas/i }));
    const dialog = screen.getByRole('dialog', { name: 'Cerrar 2 visitas' });
    await user.click(within(dialog).getByRole('radio', { name: /Completada/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Confirmar cierre' }));

    expect(await screen.findByText('only booked appointments can be closed')).toBeInTheDocument();
    // A recorded closure is not retained: only the row the operator still has to act on stays.
    expect(screen.queryByText('Cierre registrado')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Diego Rojas');
    expect(screen.getByRole('alert')).not.toHaveTextContent('Camila Soto');
    expect(onBulkClose).toHaveBeenCalledWith([1, 2], 'completed');
  });

  it('drops successful rows and hides the band once the agenda reports no overdue visits', async () => {
    const user = userEvent.setup();
    const onBulkClose = vi.fn().mockResolvedValue({
      closed: 2,
      failed: 0,
      results: [
        { id: 1, ok: true, outcome: 'completed', error: null },
        { id: 2, ok: true, outcome: 'completed', error: null },
      ],
    });
    const { rerender, container } = renderPanel([visit(1, 'Camila Soto'), visit(2, 'Diego Rojas')], vi.fn(), onBulkClose);

    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Camila Soto' }));
    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Diego Rojas' }));
    await user.click(screen.getByRole('button', { name: /cerrar\s+\d+\s+visitas?\s+seleccionadas/i }));
    const dialog = screen.getByRole('dialog', { name: 'Cerrar 2 visitas' });
    await user.click(within(dialog).getByRole('radio', { name: /Completada/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Confirmar cierre' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Cerrar 2 visitas' })).not.toBeInTheDocument());

    // The agenda refetches and reports nothing overdue left: no band, no retained result.
    rerender(<OverdueVisitsPanel appointments={[]} onCloseAppointment={vi.fn()} onBulkClose={onBulkClose} />);

    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByText('Cierre registrado')).not.toBeInTheDocument();
  });

  it('announces recorded closures transiently when the band can disappear', async () => {
    const user = userEvent.setup();
    const onBulkClose = vi.fn().mockResolvedValue({ closed: 1, failed: 0, results: [{ id: 1, ok: true, outcome: 'completed', error: null }] });
    render(<ToastProvider><OverdueVisitsPanel appointments={[visit(1, 'Camila Soto')]} onCloseAppointment={vi.fn()} onBulkClose={onBulkClose} /></ToastProvider>);

    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Camila Soto' }));
    await user.click(screen.getByRole('button', { name: /cerrar\s+\d+\s+visitas?\s+seleccionadas/i }));
    const dialog = screen.getByRole('dialog', { name: 'Cerrar 1 visita' });
    await user.click(within(dialog).getByRole('radio', { name: /Completada/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Confirmar cierre' }));

    expect(await screen.findByText('1 cierre registrado')).toBeInTheDocument();
  });

  it('does not allow selecting more than 100 visits', async () => {
    const visits = Array.from({ length: 101 }, (_, index) => visit(index + 1, `Cliente ${index + 1}`));
    renderPanel(visits);
    const checkboxes = screen.getAllByRole('checkbox');

    act(() => {
      for (let index = 0; index < 100; index += 1) fireEvent.click(checkboxes[index]);
    });

    expect(screen.getByRole('checkbox', { name: 'Seleccionar visita de Cliente 101' })).toBeDisabled();
  }, 60000);

  it('sends only the visits the confirmation still shows after a refetch', async () => {
    const user = userEvent.setup();
    const onBulkClose = vi.fn().mockResolvedValue({
      closed: 1,
      failed: 0,
      results: [{ id: 1, ok: true, outcome: 'completed', error: null }],
    });
    const onCloseAppointment = vi.fn();
    const { rerender } = renderPanel(
      [visit(1, 'Camila Soto'), visit(2, 'Diego Rojas')], onCloseAppointment, onBulkClose,
    );

    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Camila Soto' }));
    await user.click(screen.getByRole('checkbox', { name: 'Seleccionar visita de Diego Rojas' }));
    await user.click(screen.getByRole('button', { name: /cerrar\s+\d+\s+visitas?\s+seleccionadas/i }));
    expect(screen.getByRole('dialog', { name: 'Cerrar 2 visitas' })).toHaveTextContent('Diego Rojas');

    // The agenda refetches while the dialog is open and Diego's visit is gone: the
    // preview no longer shows him, so nothing may close his visit behind the confirmation.
    rerender(
      <OverdueVisitsPanel
        appointments={[visit(1, 'Camila Soto')]}
        onCloseAppointment={onCloseAppointment}
        onBulkClose={onBulkClose}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: 'Cerrar 1 visita' });
    expect(dialog).not.toHaveTextContent('Diego Rojas');

    await user.click(within(dialog).getByRole('radio', { name: /Completada/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Confirmar cierre' }));

    expect(onBulkClose).toHaveBeenCalledWith([1], 'completed');
  });
});
