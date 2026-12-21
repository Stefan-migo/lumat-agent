import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConversationThread } from './ConversationThread';
import type { ConversationThread as ThreadData } from '../../types';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const baseThread: ThreadData = {
  conversation: { id: 9, customer_id: 4, wa_phone: '+5694', state: 'human', responsible_id: 7, version: 2, summary: 'Ayuda', latest_inbound_at: '2026-08-27T10:00:00Z', reply_window_open: false, delivery_summary: { failed: 0, pending: 0, sending: 0, sent: 0, unknown: 0 }, last_message_at: '2026-08-27T10:00:00Z', created_at: '2026-08-27T09:00:00Z', closed_at: null },
  messages: [{ id: 1, conversation_id: 9, direction: 'inbound', msg_type: 'text', text: 'Hola', media_url: null, created_at: '2026-08-27T09:00:00Z' }],
  messages_total: 1,
};
const closedThread: ThreadData = { ...baseThread, conversation: { ...baseThread.conversation, reply_window_open: false } };
const reopenedThread: ThreadData = { ...baseThread, conversation: { ...baseThread.conversation, reply_window_open: true } };

const templates = [
  { event: 'appointment_confirmation', name: 'confirmacion_visita', language: 'es', parameters: ['nombre', 'fecha'], content: 'Hola {nombre}, tu visita es el {fecha}.' },
  { event: 'visit_rescheduled', name: 'reprogramacion_visita', language: 'es', parameters: ['nombre'], content: 'Hola {nombre}, tu visita fue reprogramada.' },
];
const templatesPayload = { ok: true, templates };

afterEach(() => { vi.restoreAllMocks(); });

describe('conversation template composer', () => {
  it('opens the template picker from the closed-window composer and lists approved templates with their parameters', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(json(templatesPayload));
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} data={closedThread} state="ready" interactive />);
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });

    expect(await within(dialog).findByRole('radio', { name: /confirmacion_visita/i })).toBeChecked();
    expect(within(dialog).getByRole('radio', { name: /reprogramacion_visita/i })).toBeInTheDocument();
    expect(within(dialog).getByText('Hola {nombre}, tu visita es el {fecha}.')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('nombre')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('fecha')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/templates', expect.objectContaining({ credentials: 'include' }));

    await user.click(within(dialog).getByRole('radio', { name: /reprogramacion_visita/i }));
    expect(within(dialog).getByLabelText('nombre')).toBeInTheDocument();
    expect(within(dialog).queryByLabelText('fecha')).not.toBeInTheDocument();
  });

  it('disables submit until every parameter is filled, posts the template, and returns to free text when the window reopens', async () => {
    let finishSend: (() => void) | null = null;
    let threadRequests = 0;
    let currentThread: ThreadData = closedThread;
    const postedBodies: Array<{ event: string; variables: Record<string, string>; request_id: string }> = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === '/panel/api/conversations/9/templates') return json(templatesPayload);
      if (url === '/panel/api/conversations/9/messages/template' && init?.method === 'POST') {
        postedBodies.push(JSON.parse(String(init.body)) as { event: string; variables: Record<string, string>; request_id: string });
        await new Promise<void>((resolve) => { finishSend = resolve; });
        currentThread = reopenedThread;
        return json({ ok: true, message: { id: 5 } });
      }
      if (url.startsWith('/panel/api/conversations/9')) {
        threadRequests += 1;
        return json(currentThread);
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} state="ready" interactive />);
    await screen.findByText('Hola');
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    await within(dialog).findByRole('radio', { name: /confirmacion_visita/i });

    const submit = within(dialog).getByRole('button', { name: 'Enviar plantilla al cliente' });
    expect(submit).toBeDisabled();
    await user.type(within(dialog).getByLabelText('nombre'), 'Ana');
    expect(submit).toBeDisabled();
    await user.type(within(dialog).getByLabelText('fecha'), '20 de agosto');
    expect(submit).toBeEnabled();

    await user.click(submit);
    await waitFor(() => expect(postedBodies).toHaveLength(1));
    expect(postedBodies[0]).toMatchObject({ event: 'appointment_confirmation', variables: { nombre: 'Ana', fecha: '20 de agosto' } });
    expect(typeof postedBodies[0].request_id).toBe('string');
    expect(postedBodies[0].request_id.length).toBeGreaterThan(0);
    // Busy disables duplicate submission while the provider send is in flight.
    expect(within(dialog).getByRole('button', { name: /enviando/i })).toBeDisabled();

    await act(async () => { finishSend?.(); });

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Enviar plantilla' })).not.toBeInTheDocument());
    expect(screen.getByText('Plantilla enviada: confirmacion_visita.')).toBeInTheDocument();
    // Success refreshes the thread and the reopened window brings the free-text composer back.
    const composer = await screen.findByRole('textbox', { name: /respuesta/i });
    expect(composer).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'Enviar plantilla' })).not.toBeInTheDocument();
    expect(threadRequests).toBeGreaterThanOrEqual(2);
  });

  it('shows the backend detail inline when the template send is rejected', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/panel/api/conversations/9/templates') return json(templatesPayload);
      if (url === '/panel/api/conversations/9/messages/template') return json({ detail: 'missing template variable: fecha' }, 422);
      if (url.startsWith('/panel/api/conversations/9')) return json(closedThread);
      throw new Error(`unexpected fetch ${url}`);
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} state="ready" interactive />);
    await screen.findByText('Hola');
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    await within(dialog).findByRole('radio', { name: /confirmacion_visita/i });
    await user.type(within(dialog).getByLabelText('nombre'), 'Ana');
    await user.type(within(dialog).getByLabelText('fecha'), '20 de agosto');
    await user.click(within(dialog).getByRole('button', { name: 'Enviar plantilla al cliente' }));

    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('missing template variable: fecha');
    expect(screen.getByRole('dialog', { name: 'Enviar plantilla' })).toBeInTheDocument();
    expect(screen.queryByText(/plantilla enviada/i)).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([input]) => String(input) === '/panel/api/conversations/9/messages/template')).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([input]) => String(input).startsWith('/panel/api/conversations/9?'))).toHaveLength(1);
  });

  it('shows an honest empty state when no approved template is available', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(json({ ok: true, templates: [] }));
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} data={closedThread} state="ready" interactive />);
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    expect(await within(dialog).findByText('No hay plantillas aprobadas disponibles')).toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: 'Enviar plantilla al cliente' })).not.toBeInTheDocument();
  });

  it('surfaces a template load failure with the backend detail and retries', async () => {
    let attempts = 0;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/panel/api/conversations/9/templates') {
        attempts += 1;
        if (attempts === 1) return json({ detail: 'No se pudo leer el catálogo local' }, 500);
        return json(templatesPayload);
      }
      throw new Error(`unexpected fetch ${url}`);
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} data={closedThread} state="ready" interactive />);
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('No pudimos cargar las plantillas');
    expect(within(dialog).getByText('No se pudo leer el catálogo local')).toBeInTheDocument();

    await user.click(within(dialog).getByRole('button', { name: 'Reintentar' }));
    expect(await within(dialog).findByRole('radio', { name: /confirmacion_visita/i })).toBeInTheDocument();
    expect(attempts).toBe(2);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('shows the denied pattern when the template list is forbidden', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(json({ detail: 'Forbidden' }, 403));
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} data={closedThread} state="ready" interactive />);
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('No tienes permiso para ver las plantillas');
    expect(within(dialog).queryByRole('radio')).not.toBeInTheDocument();
  });

  it('keeps entered parameter values per template while switching the selected template', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(json(templatesPayload));
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} data={closedThread} state="ready" interactive />);
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla' }));
    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    await within(dialog).findByRole('radio', { name: /confirmacion_visita/i });
    await user.type(within(dialog).getByLabelText('nombre'), 'Ana');
    await user.type(within(dialog).getByLabelText('fecha'), '20 de agosto');

    await user.click(within(dialog).getByRole('radio', { name: /reprogramacion_visita/i }));
    const reprogramarNombre = within(dialog).getByLabelText('nombre');
    expect(reprogramarNombre).toHaveValue('');
    await user.type(reprogramarNombre, 'Luis');

    await user.click(within(dialog).getByRole('radio', { name: /confirmacion_visita/i }));
    expect(within(dialog).getByLabelText('nombre')).toHaveValue('Ana');
    expect(within(dialog).getByLabelText('fecha')).toHaveValue('20 de agosto');
  });
});
