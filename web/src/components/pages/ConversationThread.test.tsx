import { describe, expect, it, vi, afterEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConversationThread } from './ConversationThread';
import type { Conversation, ConversationThread as ThreadData, Message, PendingEmergency } from '../../types';

const migratedConversation = (id: number, state: Conversation['state'] = 'human', lastMessageAt = '2026-08-20T08:15:00-04:00'): Conversation => ({ id, customer_id: 1, wa_phone: null, state, responsible_id: null, version: 1, latest_inbound_at: lastMessageAt, reply_window_open: true, delivery_summary: { failed: 0, pending: 0, sending: 0, sent: 0, unknown: 0 }, summary: null, last_message_at: lastMessageAt, created_at: lastMessageAt, closed_at: null });
const conversations = [migratedConversation(101, 'bot'), migratedConversation(102, 'closed', '2026-08-02T08:15:00-04:00'), migratedConversation(103), migratedConversation(105, 'human', '2026-08-10T14:30:00-04:00')];
const messages: Message[] = [{ id: 1, conversation_id: 101, direction: 'inbound', msg_type: 'text', text: 'Hello', media_url: null, created_at: '2026-08-20T08:15:00-04:00' }, { id: 2, conversation_id: 101, direction: 'outbound', msg_type: 'text', text: 'Reply', media_url: null, created_at: '2026-08-20T08:16:00-04:00' }];

/** Stubs the wide split tier (`min-width: 80rem`) so the header renders its single overflow menu. */
function stubWideTier() {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: media === '(min-width: 80rem)', addEventListener: vi.fn(), removeEventListener: vi.fn() })));
}
/** Stubs the phone tier the owner keeps as the reference (`max-width: 39.99rem`). */
function stubNarrowTier() {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: media === '(max-width: 39.99rem)', addEventListener: vi.fn(), removeEventListener: vi.fn() })));
}

const thread = { conversation: { id: 9, customer_id: 4, wa_phone: '+5694', state: 'human', responsible_id: 7, version: 2, summary: 'Help', latest_inbound_at: '2026-08-27T10:00:00Z', reply_window_open: true, delivery_summary: { failed: 0, pending: 0, sending: 0, sent: 0, unknown: 0 }, last_message_at: '2026-08-27T10:00:00Z', created_at: '2026-08-27T09:00:00Z', closed_at: null }, messages: [{ id: 1, conversation_id: 9, direction: 'inbound' as const, msg_type: 'text', text: 'Hola', media_url: null, delivery_status: null, delivery_error: null, delivery_attempts: 0, last_attempt_at: null, delivered_at: null, created_at: '2026-08-27T09:00:00Z' }], messages_total: 1 };

it('follows new messages without interrupting someone reading older messages', () => {
  const { rerender } = render(<ConversationThread data={thread} />);
  const history = screen.getByRole('region', { name: 'Mensajes de la conversación' });
  Object.defineProperties(history, { scrollHeight: { value: 600 }, clientHeight: { value: 200 } });
  const newer = { ...thread.messages[0]!, id: 2, text: 'Segundo mensaje' };
  rerender(<ConversationThread data={{ ...thread, messages: [...thread.messages, newer] }} />);
  expect(history.scrollTop).toBe(600);

  history.scrollTop = 100;
  fireEvent.scroll(history);
  rerender(<ConversationThread data={{ ...thread, messages: [...thread.messages, newer, { ...newer, id: 3 }] }} />);
  expect(history.scrollTop).toBe(100);
});

it('loads a bounded preview and fetches the full thread when expanded', async () => {
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ...thread, messages_total: 12 }), { status: 200 }));
  const user = userEvent.setup();
  render(<ConversationThread conversationId={9} />);

  expect(await screen.findByText('Hola')).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9?messages_limit=10', expect.anything());
  await user.click(screen.getByRole('button', { name: '2 mensajes anteriores · Ver todos' }));
  expect(await screen.findByRole('button', { name: 'Ver menos' })).toBeInTheDocument();
  expect(fetchMock).toHaveBeenLastCalledWith('/panel/api/conversations/9', expect.anything());
});

it('does not show message disclosure for ten or fewer messages', () => {
  render(<ConversationThread data={{ ...thread, messages_total: 10 }} />);
  expect(screen.queryByRole('button', { name: /Ver todos/ })).not.toBeInTheDocument();
});

afterEach(() => vi.restoreAllMocks());

it('replaces the free-text composer with the template action outside the customer window', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ...thread, conversation: { ...thread.conversation, reply_window_open: false } }), { status: 200 }));
  render(<ConversationThread interactive conversationId={9} />);
  expect(await screen.findByText('Hola')).toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: /respuesta/i })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /adjuntar archivo/i })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /grabar audio/i })).not.toBeInTheDocument();
  expect(screen.getByRole('status', { name: /fuera de la ventana de 24 horas/i })).toBeInTheDocument();
  expect(screen.getAllByText(/24 horas/i).length).toBeGreaterThan(0);
  expect(screen.getByRole('button', { name: 'Enviar plantilla' })).toBeEnabled();
});

it('permits replying when the API says the customer window is open', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(thread), { status: 200 }));
  render(<ConversationThread interactive conversationId={9} />);
  expect(await screen.findByText('Hola')).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: /respuesta/i })).toBeEnabled();
  expect(screen.getByRole('button', { name: /adjuntar archivo/i })).toBeEnabled();
  expect(screen.getByRole('button', { name: /enviar/i })).toBeDisabled();
  expect(screen.queryByRole('button', { name: 'Enviar plantilla' })).not.toBeInTheDocument();
  expect(screen.queryByText(/fuera de la ventana de 24 horas/i)).not.toBeInTheDocument();
});

it('fails closed when the API omits the reply-window field', async () => {
  const { conversation, ...withoutWindow } = thread;
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
    ...withoutWindow,
    conversation: { ...conversation, reply_window_open: undefined },
  }), { status: 200 }));
  render(<ConversationThread interactive conversationId={9} />);
  expect(await screen.findByText('Hola')).toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: /respuesta/i })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Enviar plantilla' })).toBeInTheDocument();
});

it('reports failed delivery and offers retry without optimistic message state', async () => {
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    if (String(input).endsWith('/messages')) return new Response(JSON.stringify({ detail: 'failed' }), { status: 502 });
    return new Response(JSON.stringify(thread), { status: 200 });
  });
  const user = userEvent.setup();
  render(<ConversationThread interactive conversationId={9} />);
  await screen.findByText('Hola');
  const composer = screen.getByRole('textbox', { name: /respuesta/i });
  await user.type(composer, 'Respuesta');
  await user.click(screen.getByRole('button', { name: /enviar/i }));
  expect(await screen.findByRole('alert')).toHaveTextContent(/falló/i);
  expect(screen.getByRole('textbox', { name: /respuesta/i })).toHaveValue('Respuesta');
  expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/messages', expect.anything());
});

it('refetches the thread after a successful close command', async () => {
  const closedThread = {
    ...thread,
    conversation: { ...thread.conversation, state: 'closed' },
  };
  let threadRequests = 0;
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = String(input);
    if (path.endsWith('/state')) {
      return new Response(JSON.stringify({ ok: true, conversation: closedThread.conversation }), { status: 200 });
    }
    if (path.includes('/panel/api/impact?')) {
      return new Response(JSON.stringify({ open_cases: 0, future_visits: 0, active_conversations: 1, pending_commitments: 0, pending_notifications: 0, pending_automations: 0 }), { status: 200 });
    }
    threadRequests += 1;
    return new Response(JSON.stringify(threadRequests === 1 ? thread : closedThread), { status: 200 });
  });
  const user = userEvent.setup();

  render(<ConversationThread interactive conversationId={9} />);
  expect(await screen.findByText(/Atención humana/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
  await user.click(await screen.findByRole('menuitem', { name: 'Cerrar conversación' }));

  expect(await screen.findByText(/Cerrada/)).toBeInTheDocument();
  expect(threadRequests).toBe(2);
  expect(fetchMock).toHaveBeenCalledWith('/panel/api/impact?entity=conversation&id=9', expect.anything());
  expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/state', expect.objectContaining({ method: 'POST' }));
});

it('warns before closing a conversation with open cases and only closes after confirmation', async () => {
  const closedThread = {
    ...thread,
    conversation: { ...thread.conversation, state: 'closed' },
  };
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = String(input);
    if (path.includes('/panel/api/impact?')) {
      return new Response(JSON.stringify({ open_cases: 2, future_visits: 1, active_conversations: 1, pending_commitments: 0, pending_notifications: 0, pending_automations: 0 }), { status: 200 });
    }
    if (path.endsWith('/state')) {
      return new Response(JSON.stringify({ ok: true, conversation: closedThread.conversation }), { status: 200 });
    }
    return new Response(JSON.stringify(thread), { status: 200 });
  });
  const user = userEvent.setup();

  render(<ConversationThread interactive conversationId={9} />);
  await screen.findByText(/Atención humana/);
  await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
  await user.click(await screen.findByRole('menuitem', { name: 'Cerrar conversación' }));

  const dialog = await screen.findByRole('dialog', { name: /Cerrar conversación #9/i });
  expect(within(dialog).getByText(/2 casos abiertos/i)).toBeInTheDocument();
  expect(within(dialog).getByText(/no cierra/i)).toBeInTheDocument();
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/state'))).toBe(false);

  await user.click(within(dialog).getByRole('button', { name: 'Confirmar cierre' }));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/state', expect.objectContaining({ method: 'POST' })));
});

it('does not close a conversation when the impact check fails', async () => {
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = String(input);
    if (path.includes('/panel/api/impact?')) {
      return new Response(JSON.stringify({ detail: 'impact unavailable' }), { status: 500 });
    }
    return new Response(JSON.stringify(thread), { status: 200 });
  });
  const user = userEvent.setup();

  render(<ConversationThread interactive conversationId={9} />);
  await screen.findByText(/Atención humana/);
  await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
  await user.click(await screen.findByRole('menuitem', { name: 'Cerrar conversación' }));

  expect(await screen.findByRole('alert')).toHaveTextContent(/impacto/i);
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/state'))).toBe(false);
});

it('does not carry a pending close confirmation to another conversation', async () => {
  let releaseImpact: (value: Response) => void = () => {};
  const impactPromise = new Promise<Response>((resolve) => { releaseImpact = resolve; });
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    if (String(input).includes('/panel/api/impact?')) return impactPromise;
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  });
  const user = userEvent.setup();
  const { rerender } = render(<ConversationThread interactive data={thread} />);
  await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
  await user.click(await screen.findByRole('menuitem', { name: 'Cerrar conversación' }));
  rerender(<ConversationThread interactive data={{ ...thread, conversation: { ...thread.conversation, id: 10 } }} />);
  releaseImpact(new Response(JSON.stringify({ open_cases: 2, future_visits: 0, active_conversations: 1, pending_commitments: 0, pending_notifications: 0, pending_automations: 0 }), { status: 200 }));
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(screen.queryByRole('dialog', { name: /Cerrar conversación/ })).not.toBeInTheDocument();
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/state'))).toBe(false);
});

describe('conversation message media', () => {
  const mediaMessage = (overrides: Partial<Message>): Message => ({
    ...thread.messages[0],
    id: 20,
    msg_type: 'image',
    media_url: 'https://lookaside.facebook.com/temporary-token',
    media_available: true,
    media_download_url: '/panel/api/conversations/9/messages/20/media',
    caption: null,
    ...overrides,
  });

  it('renders images from the authenticated URL with caption alt text', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ caption: 'Foto del calefón' })] }} state="ready" />);
    const image = screen.getByRole('img', { name: 'Foto del calefón' });
    expect(image).toHaveAttribute('src', '/panel/api/conversations/9/messages/20/media');
    expect(image).toHaveAttribute('alt', 'Foto del calefón');
    expect(screen.getByText('Foto del calefón')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /lookaside/i })).not.toBeInTheDocument();
  });

  it('renders videos with controls from the authenticated URL', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'video' })] }} state="ready" />);
    const video = document.querySelector('video');
    expect(video).toHaveAttribute('src', '/panel/api/conversations/9/messages/20/media');
    expect(video).toHaveAttribute('controls');
    expect(video).toHaveAttribute('aria-label');
  });

  it('renders audio with the designed player instead of the browser widget', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'audio' })] }} state="ready" />);
    const audio = document.querySelector('audio');
    expect(audio).toHaveAttribute('src', '/panel/api/conversations/9/messages/20/media');
    // The reported problem was the native pill drawn over the bubble; this is the surface replacing it.
    expect(audio).not.toHaveAttribute('controls');
    expect(screen.getByRole('group', { name: 'Audio adjunto' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reproducir audio' })).toBeInTheDocument();
    expect(screen.queryByText('Audio adjunto')).not.toBeInTheDocument();
  });

  it('keeps the audio player inside the outbound bubble when Lumat sent it', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'audio', direction: 'outbound' as const })] }} state="ready" />);
    const row = screen.getByLabelText(/mensaje saliente/i);
    expect(row).toContainElement(screen.getByRole('group', { name: /audio/i }));
  });

  it('renders documents as download links labelled with their caption', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'document', caption: 'informe.pdf' })] }} state="ready" />);
    const link = screen.getByRole('link', { name: 'informe.pdf' });
    expect(link).toHaveAttribute('href', '/panel/api/conversations/9/messages/20/media');
    expect(link).toHaveAttribute('download');
  });

  it('renders an available sticker as an image without a download link', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'sticker' })] }} state="ready" />);
    expect(screen.getByRole('img', { name: 'Sticker de WhatsApp' })).toHaveAttribute('src', '/panel/api/conversations/9/messages/20/media');
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('marks the sticker image and removes the surrounding bubble chrome', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'sticker' })] }} state="ready" />);
    const image = screen.getByRole('img', { name: 'Sticker de WhatsApp' });
    const bubble = image.closest('.ai-agent-grammar__bubble');
    expect(image).toHaveClass('conversation-thread__sticker');
    expect(bubble).toHaveClass('ai-agent-grammar__bubble--sticker');
    expect(bubble?.querySelector('.conversation-thread__bubble-meta')).toBeNull();
  });

  it('shows the unavailable notice for a sticker instead of a broken image', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ msg_type: 'sticker', media_available: false })] }} state="ready" />);
    expect(screen.getByText('Este archivo no está disponible.')).toHaveAttribute('role', 'status');
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('preserves images inside their link and documents as download links', () => {
    render(<ConversationThread data={{ ...thread, messages: [
      mediaMessage({ msg_type: 'image' }),
      mediaMessage({ id: 21, msg_type: 'document', media_download_url: '/panel/api/conversations/9/messages/21/media', caption: 'informe.pdf' }),
    ] }} state="ready" />);
    const image = screen.getByRole('img', { name: 'Imagen adjunta' });
    expect(image.closest('a')).toHaveAttribute('href', '/panel/api/conversations/9/messages/20/media');
    const documentLink = screen.getByRole('link', { name: 'informe.pdf' });
    expect(documentLink).toHaveAttribute('href', '/panel/api/conversations/9/messages/21/media');
    expect(documentLink).toHaveAttribute('download');
  });

  it('shows an unavailable notice instead of media when the backend file is missing', () => {
    render(<ConversationThread data={{ ...thread, messages: [mediaMessage({ media_available: false })] }} state="ready" />);
    expect(screen.getAllByRole('status').some((status) => /archivo.*no está disponible/i.test(status.textContent ?? ''))).toBe(true);
    expect(document.querySelector('img, video, audio')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('renders valid location pins as map links and omits links for invalid coordinates', () => {
    const pinMessage = (location: Message['location']): Message => ({
      ...thread.messages[0],
      msg_type: 'location',
      text: null,
      media_url: null,
      location,
    });
    const valid = pinMessage({ latitude: -33.4489, longitude: -70.6693, name: 'Plaza de Armas', address: 'Santiago' });
    const invalid = pinMessage({ latitude: undefined, longitude: -70.6693, name: 'Pin inválido' } as unknown as NonNullable<Message['location']>);
    const { rerender } = render(<ConversationThread data={{ ...thread, messages: [valid] }} state="ready" />);
    const link = screen.getByRole('link', { name: 'Plaza de Armas' });
    expect(link).toHaveAttribute('href', 'https://www.google.com/maps/search/?api=1&query=-33.4489%2C-70.6693');
    expect(link).toHaveClass('address-link');

    rerender(<ConversationThread data={{ ...thread, messages: [invalid] }} state="ready" />);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.queryByText('undefined')).not.toBeInTheDocument();
  });

  it('renders no map link for a pin the API could not validate', () => {
    const invalidPins: Message[] = [
      { ...thread.messages[0], msg_type: 'location', location: { latitude: '33.45', longitude: '-70.66' } as unknown as NonNullable<Message['location']> },
      { ...thread.messages[0], msg_type: 'location', location: null as unknown as NonNullable<Message['location']> },
      { ...thread.messages[0], msg_type: 'location', location: { latitude: 91, longitude: -70.66 } },
      { ...thread.messages[0], msg_type: 'location', location: { latitude: -33.45, longitude: 181 } },
      { ...thread.messages[0], msg_type: 'location', location: { latitude: Number.NaN, longitude: -70.66 } },
      { ...thread.messages[0], msg_type: 'location', location: { latitude: Number.POSITIVE_INFINITY, longitude: -70.66 } },
      { ...thread.messages[0], msg_type: 'text', location: { latitude: -33.45, longitude: -70.66 } },
    ];

    const { rerender } = render(<ConversationThread data={{ ...thread, messages: [invalidPins[0]!] }} state="ready" />);
    for (const pin of invalidPins) {
      rerender(<ConversationThread data={{ ...thread, messages: [pin] }} state="ready" />);
      expect(document.querySelector('.address-link')).toBeNull();
    }
  });

  it('keeps text messages exactly as before', () => {
    render(<ConversationThread data={{ ...thread, messages: [{ ...thread.messages[0], text: 'Hola', media_url: null }] }} state="ready" />);
    const bubble = screen.getByText('Hola').closest('.ai-agent-grammar__bubble');
    expect(bubble).toHaveTextContent('Hola');
    expect(bubble?.querySelector('img, video, audio, a')).toBeNull();
    // The timestamp lives inside the bubble now (mockup 2026-10-31), so the text is no longer alone.
    expect(bubble?.textContent).toBe('Hola09:00');
  });
});

it('presents directional bubbles with identity and owner status', () => {
  render(<ConversationThread data={{ ...thread, messages: [
    ...thread.messages,
    { ...thread.messages[0], id: 2, direction: 'outbound' as const, text: 'Te ayudamos', delivery_status: 'sent' as const },
  ] }} state="ready" customerName={() => 'María González'} />);

  expect(screen.getByRole('status', { name: 'Atención humana' })).toBeInTheDocument();
  const inbound = screen.getByLabelText(/mensaje entrante de maría/i);
  const outbound = screen.getByLabelText(/mensaje saliente de lumat/i);
  expect(inbound).toHaveClass('ai-agent-grammar__bubble-row');
  expect(outbound).toHaveClass('ai-agent-grammar__bubble-row--outbound');
  expect(inbound.querySelector('.ai-agent-grammar__bubble')).toBeTruthy();
  // Only the outgoing bubble carries an author label and no longer an avatar; the incoming side is
  // the customer, so it reads without a speaker line.
  expect(inbound.querySelector('.ai-agent-grammar__message-meta')).toBeNull();
  expect(inbound.querySelector('.conversation-thread__bubble-meta')).toHaveTextContent('09:00');
  expect(inbound.querySelector('img, .conversation-thread__bubble-avatar')).toBeNull();
  expect(outbound.querySelector('.ai-agent-grammar__message-meta')).toHaveTextContent('Lumat');
  expect(within(outbound).getByLabelText('Entregado')).toBeInTheDocument();
});

it('shows truthful handoff and closed-window reply reason', () => {
  render(<ConversationThread data={{ ...thread, conversation: { ...thread.conversation, reply_window_open: false } }} state="ready" interactive />);

  expect(screen.getByRole('status', { name: 'Atención humana' })).toBeInTheDocument();
  expect(screen.getByRole('status', { name: /ventana de 24 horas/i })).toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: /respuesta/i })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Enviar plantilla' })).toBeEnabled();
});

it('names the closed conversation as the reason instead of the customer window', () => {
  render(<ConversationThread data={{ ...thread, conversation: { ...thread.conversation, state: 'closed' } }} state="ready" interactive />);

  expect(screen.getByRole('status', { name: /conversación cerrada/i })).toBeInTheDocument();
  // A closed thread is not a lapsed window: the operator must not go looking for the wrong cause.
  expect(screen.queryByText(/24 horas/i)).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: /respuesta/i })).toBeDisabled();
});

it('asks to take the conversation when the bot owns it, never blaming the window', () => {
  render(<ConversationThread data={{ ...thread, conversation: { ...thread.conversation, state: 'bot' } }} state="ready" interactive />);

  expect(screen.getByRole('status', { name: /toma la conversación/i })).toBeInTheDocument();
  expect(screen.queryByText(/24 horas/i)).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: /respuesta/i })).toBeDisabled();
  expect(screen.getByRole('button', { name: /enviar respuesta/i })).toBeDisabled();
});

it('shows delivery failure content and no retry affordance until the backend projects eligibility', () => {
  render(<ConversationThread data={{ ...thread, messages: [{ ...thread.messages[0], delivery_status: 'failed' as const, delivery_error: 'Canal no disponible' }] }} state="ready" interactive />);

  expect(screen.getByText(/canal no disponible/i)).toBeInTheDocument();
  // F1/S23: the backend owns eligibility. A failed message without a projection never shows a
  // retry button that would pretend the operation is available.
  expect(screen.queryByRole('button', { name: /reintentar entrega/i })).not.toBeInTheDocument();
});

it('keeps conversation actions in the thread header and context actions-free', async () => {
  const user = userEvent.setup();
  render(<ConversationThread data={{ ...thread, conversation: {
    ...thread.conversation,
    state: 'bot',
    customer: { id: 4, name: 'María González', phone_e164: '+5694' },
    case: { id: 22, service: 'Urgencia', priority: 'high', status: 'open', emergency: true, summary: 'Needs help', acknowledged_at: null, closed_at: null },
    case_id: 22,
    emergency: true,
    acknowledged_at: null,
  }, messages: thread.messages }} state="ready" interactive />);

  // The header band is the compact one from the 2026-10-31 mockup; the old two-row identity +
  // actions block and the "Historial de mensajes" band are gone.
  const header = document.querySelector('.conversation-thread__header');
  expect(header).not.toBeNull();
  expect(header).toContainElement(screen.getByRole('button', { name: 'Tomar conversación' }));
  expect(header).toContainElement(screen.getByRole('button', { name: 'Acciones de la conversación' }));
  // The details are collapsed until the operator asks for them.
  expect(screen.queryByRole('complementary', { name: /inspector de conversación/i })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
  expect(screen.getByRole('complementary', { name: /inspector de conversación/i })).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: 'Acciones' })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
  for (const label of ['Devolver al agente', 'Cerrar conversación', 'Reconocer emergencia']) {
    expect(await screen.findByRole('menuitem', { name: label })).toBeInTheDocument();
  }
});

// Native review R3-002 claimed the mobile menu omits emergency acknowledgement. It does not: the
// single overflow menu is built by `conversationMenuItems`, which appends the acknowledge item
// outside the per-view options. This locks the behaviour so a refactor cannot drop it.
it('offers emergency acknowledgement from the narrow action menu', async () => {
  stubNarrowTier();
  try {
    const user = userEvent.setup();
    render(<ConversationThread data={{ ...thread, conversation: {
      ...thread.conversation,
      customer: { id: 4, name: 'María González', phone_e164: '+5694' },
      case: { id: 22, service: 'Urgencia', priority: 'high', status: 'open', emergency: true, summary: null, acknowledged_at: null, closed_at: null },
      case_id: 22,
      emergency: true,
      acknowledged_at: null,
    }, messages: thread.messages }} state="ready" interactive />);

    await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
    expect(await screen.findByRole('menuitem', { name: 'Reconocer emergencia' })).toBeInTheDocument();
  } finally { vi.unstubAllGlobals(); }
});

// ODD conversaciones-tabla-escritorio S9/T9 — the wide split thread keeps one identity row: avatar,
// name, phone/id, state, the primary take action and ONE overflow menu. Everything else the band used
// to carry inline (client record, client details) lives inside that menu. The narrow tier keeps the
// phone grammar the owner calls the reference: client record as its own control, take and chat
// information inside the same single menu.
describe('conversation header action surface', () => {
  const headerData = { ...thread, conversation: { ...thread.conversation, customer: { id: 4, name: 'María González', phone_e164: '+5694' } }, messages: thread.messages };

  it('exposes exactly one overflow menu and keeps the customer record inside it', async () => {
    stubWideTier();
    try {
      const user = userEvent.setup();
      render(<ConversationThread data={headerData} state="ready" interactive />);
      const header = document.querySelector('.conversation-thread__header');
      expect(header).not.toBeNull();
      expect(header!.querySelectorAll('.menu__trigger')).toHaveLength(1);

      await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
      const menu = document.querySelector('.menu__content');
      expect(menu).not.toBeNull();
      expect(menu).toContainElement(await screen.findByRole('menuitem', { name: 'Cliente' }));
      expect(menu).toContainElement(screen.getByRole('menuitem', { name: 'Detalles del cliente' }));
    } finally { vi.unstubAllGlobals(); }
  });

  it('shows the primary take action only while the conversation is takeable', () => {
    const { unmount } = render(<ConversationThread data={{ ...headerData, conversation: { ...headerData.conversation, state: 'bot' } }} state="ready" interactive />);
    expect(screen.getByRole('button', { name: 'Tomar conversación' })).toBeInTheDocument();
    unmount();

    render(<ConversationThread data={headerData} state="ready" interactive />);
    expect(screen.queryByRole('button', { name: 'Tomar conversación' })).not.toBeInTheDocument();
  });

  it('keeps the narrow tier grammar: one menu carrying take and the chat information', async () => {
    stubNarrowTier();
    try {
      const user = userEvent.setup();
      render(<ConversationThread data={{ ...headerData, conversation: { ...headerData.conversation, state: 'bot' } }} state="ready" interactive />);
      expect(document.querySelectorAll('.conversation-thread__header .menu__trigger')).toHaveLength(1);
      // The client record stays its own control on a phone, exactly as the owner's reference does.
      expect(screen.getByRole('button', { name: 'Cliente' })).toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
      expect(await screen.findByRole('menuitem', { name: 'Tomar conversación' })).toBeInTheDocument();
      expect(screen.getByRole('menuitem', { name: 'Información del chat' })).toBeInTheDocument();
    } finally { vi.unstubAllGlobals(); }
  });

  it('drops the inline secondary controls and forbids wrapping in the wide header', () => {
    const css = readFileSync(join(process.cwd(), 'src/components/pages/ConversationThread.css'), 'utf8');
    const wide = css.match(/@media \(min-width: 80rem\) \{([\s\S]*?)\n\}/)?.[1] ?? '';
    expect(wide).not.toBe('');
    expect(wide).toMatch(/\.conversation-thread__header\s*\{[^}]*flex-wrap:\s*nowrap;/s);
    for (const selector of ['.conversation-thread__info', '.conversation-thread__client']) {
      expect(wide).toMatch(new RegExp(`${selector.replace('.', '\\.')}[^{]*\\{\\s*display:\\s*none;`));
    }
  });

  it('opens the chat information from the overflow menu it now lives in', async () => {
    stubNarrowTier();
    try {
      const user = userEvent.setup();
      render(<ConversationThread data={headerData} state="ready" interactive />);
      await user.click(screen.getByRole('button', { name: 'Acciones de la conversación' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Información del chat' }));
      expect(await screen.findByRole('heading', { name: 'Información del chat' })).toBeInTheDocument();
      expect(screen.getByRole('complementary', { name: /inspector de conversación/i })).toBeInTheDocument();
    } finally { vi.unstubAllGlobals(); }
  });
});

// ODD conversaciones-tabla-escritorio S10/T9 — the composer is one row: the reply field plus three
// icon-only controls. The labels stay in the accessible name and in `title`, never in visible text.
it('renders the composer controls as icon-only buttons that keep their accessible names', () => {
  render(<ConversationThread data={thread} state="ready" interactive />);
  const row = document.querySelector('.ai-agent-grammar__composer-row');
  expect(row).not.toBeNull();

  const controls = ['Adjuntar archivo', 'Grabar audio', 'Enviar respuesta'].map((name) => within(row as HTMLElement).getByRole('button', { name }));
  for (const control of controls) {
    expect(control.textContent?.trim(), `${control.getAttribute('aria-label')} shows a visible text label`).toBe('');
    expect(control.getAttribute('title')?.trim(), `${control.getAttribute('aria-label')} has no title`).toBeTruthy();
  }
  // One row in reading order: field, attach, record, send.
  expect([...row!.querySelectorAll('button')]).toEqual(controls);
});

it('gives every inspector details element its own summary', async () => {
  const user = userEvent.setup();
  render(<ConversationThread data={{ ...thread, conversation: {
    ...thread.conversation,
    customer: { id: 4, name: 'María González', phone_e164: '+5694' },
    case: { id: 22, service: 'Urgencia', priority: 'high', status: 'open', emergency: false, summary: null, acknowledged_at: null, closed_at: null },
    captured_data: { source: 'web' },
  } }} state="ready" />);

  await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
  const inspector = screen.getByRole('complementary', { name: /inspector de conversación/i });
  for (const details of inspector.querySelectorAll('details')) {
    expect(details.querySelector(':scope > summary')).not.toBeNull();
  }
  expect(inspector.querySelector('summary')).not.toHaveTextContent(/^Details$/);
});

it('does not hide the conversation inspector at the 64rem breakpoint', () => {
  const css = readFileSync(join(process.cwd(), 'src/components/primitives/primitives.css'), 'utf8');
  const mediaBlock = css.match(/@media \(max-width: 64rem\) \{([\s\S]*?)\n\}/)?.[1] ?? '';
  expect(mediaBlock).not.toMatch(/\.ai-agent-grammar__inspector\s*\{\s*display:\s*none;/);
});

describe('conversation inspector layout CSS contract', () => {
  const css = readFileSync(join(process.cwd(), 'src/components/primitives/primitives.css'), 'utf8');

  it('preserves the workspace card radius and mobile reset', () => {
    expect(css).toMatch(/\.conversation-workspace\s*\{[^}]*border-radius:\s*var\(--radius-lg\)/s);
    expect(css).toMatch(/@media \(max-width: 39\.99rem\)[\s\S]*?\.conversation-workspace\s*\{[^}]*border-radius:\s*0/s);
  });

  it('gives the inspector column a bounded responsive width', () => {
    expect(css).toMatch(/\.conversation-workspace\s*\{[^}]*grid-template-columns:\s*minmax\(384px, 1fr\)\s+minmax\(288px, 384px\);/);
  });

  it('keeps the workspace height bounds stable at text zoom', () => {
    expect(css).toMatch(/\.conversation-workspace\s*\{[^}]*height:\s*clamp\(480px, calc\(100dvh - 15rem\), 736px\);/);
  });

  it('allows inspector detail rows to wrap', () => {
    expect(css).toMatch(/\.ai-agent-grammar__detail\s*\{[^}]*flex-wrap:\s*wrap;/);
  });

  it('breaks long inspector detail values anywhere', () => {
    expect(css).toMatch(/\.ai-agent-grammar__detail dd\s*\{[^}]*overflow-wrap:\s*anywhere;/);
  });

  it('prevents the inspector from scrolling horizontally', () => {
    expect(css).toMatch(/\.conversation-workspace \.ai-agent-grammar__inspector\s*\{[^}]*overflow-x:\s*hidden;/);
  });
});

  it('renders the conversation inspector beside the thread', async () => {
  const user = userEvent.setup();
  render(<ConversationThread data={{ ...thread, conversation: {
    ...thread.conversation,
    customer: { id: 4, name: 'María González', phone_e164: '+5694' },
    case: { id: 22, service: 'Urgencia', priority: 'high', status: 'open', emergency: true, summary: 'Needs help', acknowledged_at: null, closed_at: null },
    case_id: 22,
    emergency: true,
    acknowledged_at: null,
    case_status: 'open',
    case_priority: 'high',
    captured_data: { preferred_language: 'es', nested: { source: 'web' }, attempts: 2 },
  }}} state="ready" />);

  await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
    expect(screen.getByRole('complementary', { name: /inspector de conversación/i })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Caso vinculado' })).toBeInTheDocument();
  expect(within(screen.getByRole('complementary', { name: /inspector de conversación/i })).getByText('María González')).toBeInTheDocument();
  expect(screen.getByText('Urgencia')).toBeInTheDocument();
  expect(screen.getByText('Preferred language')).toBeInTheDocument();
  expect(screen.getByText('es')).toBeInTheDocument();
  expect(screen.getByText('Nested')).toBeInTheDocument();
  expect(screen.getByText('2')).toBeInTheDocument();
});

it('renders the inspector case summary as markdown', async () => {
  const user = userEvent.setup();
  render(<ConversationThread data={{ ...thread, conversation: {
    ...thread.conversation,
    case: { id: 22, service: 'Urgencia', priority: 'high', status: 'open', emergency: true, summary: '**Needs** help', acknowledged_at: null, closed_at: null },
    case_id: 22,
  } }} state="ready" />);
  await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
  const inspector = screen.getByRole('complementary', { name: /inspector de conversación/i });
  expect(within(inspector).getByText('Needs')).toBeInTheDocument();
  expect(within(inspector).getByText('Needs').tagName).toBe('STRONG');
  expect(inspector.textContent).not.toContain('**');
});

it('keeps the thread usable without optional case or captured data', async () => {
  const user = userEvent.setup();
  render(<ConversationThread data={{ ...thread, conversation: { ...thread.conversation, customer: { id: 4, name: 'María González', phone_e164: '+5694' }, case: null, case_id: null, captured_data: null } }} state="ready" />);

  expect(screen.getByText('Hola')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
    expect(screen.getByRole('complementary', { name: /inspector de conversación/i })).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: 'Caso vinculado' })).not.toBeInTheDocument();
  expect(screen.queryByText('Datos capturados')).not.toBeInTheDocument();
});

describe('migrated InboxThread scenarios', () => {
  it('keeps reply-window truthfulness and directional message ownership', () => {
    render(<ConversationThread data={{ conversation: { ...conversations[2], customer: { id: 1, name: 'Marcela Fuentes', phone_e164: null } }, messages, messages_total: messages.length }} state="ready" interactive customerName={() => 'Marcela Fuentes'} />);
    expect(screen.getByLabelText(/mensaje entrante de marcela/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/mensaje saliente de lumat/i)).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: /respuesta/i })).toBeEnabled();
  });

  it('preserves enabled, closed, bot, and stale composer scenarios', () => {
    const { rerender } = render(<ConversationThread data={{ conversation: conversations[2], messages, messages_total: messages.length }} state="ready" interactive />);
    expect(screen.getByRole('textbox', { name: /respuesta/i })).toBeEnabled();
    rerender(<ConversationThread data={{ conversation: { ...conversations[1], last_message_at: '2026-08-01T08:15:00-04:00', reply_window_open: false }, messages, messages_total: messages.length }} state="ready" interactive />);
    expect(screen.getByRole('status', { name: 'Cerrada' })).toBeInTheDocument();
    rerender(<ConversationThread data={{ conversation: conversations[2], messages, messages_total: messages.length }} state="stale" interactive />);
    expect(screen.getAllByRole('status').some((status) => /desactualizados/i.test(status.textContent ?? ''))).toBe(true);
  });
});

// The 2026-10-31 mockup moved three things that were invisible to the operator before: the
// full-thread control out of the scroller, the client details over the thread instead of beside it,
// and a day separator above each day's messages.
describe('conversation mockup layout', () => {
  it('keeps the full-thread control above the scroller', () => {
    const messages = Array.from({ length: 14 }, (_, index) => ({ ...thread.messages[0], id: index + 1, text: `Mensaje ${index + 1}` }));
    render(<ConversationThread data={{ ...thread, messages, messages_total: messages.length }} state="ready" />);
    const toggle = screen.getByRole('button', { name: /ver todos/i });
    const scroller = document.querySelector('.ai-agent-grammar__thread-area');
    expect(scroller).not.toBeNull();
    expect(scroller).not.toContainElement(toggle);
  });

  it('keeps the client details collapsed when a conversation opens', async () => {
    const user = userEvent.setup();
    const data = { ...thread, conversation: { ...thread.conversation, customer: { id: 4, name: 'María González', phone_e164: '+56941234567' } } };
    const { rerender } = render(<ConversationThread conversationId={9} data={data} state="ready" />);
    // The thread is what the operator came for: the details are one click away, never in the way.
    expect(screen.queryByRole('dialog', { name: 'Detalles del cliente' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
    expect(screen.getByRole('dialog', { name: 'Detalles del cliente' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Cerrar detalles del cliente' }));
    expect(screen.queryByRole('dialog', { name: 'Detalles del cliente' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
    expect(screen.getByRole('dialog', { name: 'Detalles del cliente' })).toBeInTheDocument();
    // Another conversation starts collapsed again, not carrying the previous customer's panel.
    rerender(<ConversationThread conversationId={10} data={data} state="ready" />);
    expect(screen.queryByRole('dialog', { name: 'Detalles del cliente' })).not.toBeInTheDocument();
  });

  it('separates messages by day and prints the speaker only for outgoing ones', () => {
    const messages = [
      { ...thread.messages[0], id: 1, created_at: '2026-10-09T19:02:00Z' },
      { ...thread.messages[0], id: 2, created_at: '2026-10-09T19:05:00Z' },
      { ...thread.messages[0], id: 3, created_at: '2026-10-10T09:00:00Z', direction: 'outbound' as const, delivery_status: 'sent' as const },
    ];
    render(<ConversationThread data={{ ...thread, messages, messages_total: messages.length }} state="ready" customerName={() => 'María González'} />);
    const separators = screen.getAllByRole('separator');
    expect(separators).toHaveLength(2);
    expect(separators[0]).toHaveTextContent('9 de octubre de 2026');
    expect(separators[1]).toHaveTextContent('10 de octubre de 2026');
    // The customer's name belongs to the header, not to every incoming bubble: only the outgoing
    // side prints a speaker line.
    const speakers = document.querySelectorAll('.ai-agent-grammar__message-meta');
    expect(speakers).toHaveLength(1);
    expect(speakers[0]).toHaveTextContent('Lumat');
  });
});

// ODD conversaciones-tabla-escritorio S9b/T10 — inside the one-line thread header the customer name
// outranks the secondary chrome: the state chip shortens to its compact label and the `+phone · #id`
// line steps out before the name truncates.
describe('conversation header name priority', () => {
  const namedThread = { ...thread, conversation: { ...thread.conversation, customer: { id: 4, name: 'María José Rodríguez', phone_e164: '+56912345678' } }, messages: thread.messages };

  it('keeps one chip that carries both labels without touching the accessible state name', () => {
    stubWideTier();
    try {
      render(<ConversationThread data={namedThread} state="ready" interactive />);
      const header = document.querySelector('.conversation-thread__header') as HTMLElement;
      const name = header.querySelector('h1') as HTMLElement;
      expect(name.textContent).toBe('María José Rodríguez');
      expect(name).toHaveAttribute('title', 'María José Rodríguez');

      const chip = header.querySelector('.conversation-thread__state') as HTMLElement;
      // The wrapper announces the full state at every width; the two labels are decorative.
      expect(chip).toHaveAttribute('aria-label', 'Atención humana');
      const full = chip.querySelector('.conversation-thread__state-long') as HTMLElement;
      const short = chip.querySelector('.conversation-thread__state-short') as HTMLElement;
      expect(full).toHaveAttribute('aria-hidden', 'true');
      expect(full.textContent).toBe('Atención humana');
      expect(short).toHaveAttribute('aria-hidden', 'true');
      expect(short.textContent).toBe('Humana');
      // The short label is not part of the taught vocabulary: it is the compact form of the same state.
      expect(header.querySelectorAll('.conversation-thread__state .badge')).toHaveLength(2);
    } finally { vi.unstubAllGlobals(); }
  });

  it('collapses the phone line, then the chip, before it lets the name truncate', () => {
    const css = readFileSync(join(process.cwd(), 'src/components/pages/ConversationThread.css'), 'utf8');
    const wide = css.match(/@media \(min-width: 80rem\) \{([\s\S]*?)\n\}/)?.[1] ?? '';
    expect(wide).not.toBe('');

    // The heading — the width the name, the phone/id line and the chip share — is the size container
    // the collapse order queries, so the pane and not the viewport decides.
    expect(wide).toMatch(/\.conversation-thread__heading \{[^}]*container: heading \/ inline-size;/);
    const metaThreshold = Number(wide.match(/@container heading \(max-width: ([\d.]+)rem\) \{\s*\.conversation-thread__header-meta \{ display: none;/)?.[1]);
    const chipThreshold = Number(wide.match(/@container heading \(max-width: ([\d.]+)rem\) \{[^}]*\.conversation-thread__state-long \{ display: none;/)?.[1]);
    expect(metaThreshold, 'the phone line has no collapse threshold').toBeGreaterThan(0);
    expect(chipThreshold, 'the chip has no collapse threshold').toBeGreaterThan(0);
    // The phone line steps out at the wider threshold, the chip shortens at the narrower one: neither
    // is dropped before the name has to give way, and the name is only ever truncated (never wrapped).
    expect(metaThreshold).toBeGreaterThan(chipThreshold);
    expect(wide).toMatch(/\.conversation-thread__state-long \{ display: none; \}/);
    expect(wide).toMatch(/\.conversation-thread__state-short \{ display: contents; \}/);
    expect(css).toMatch(/\.conversation-thread__heading h1 \{[^}]*text-overflow: ellipsis;/);
    expect(css).toMatch(/\.conversation-thread__heading h1 \{[^}]*white-space: nowrap;/);
    // Nothing in the header wraps: it stays one row at most 56px tall (S9).
    expect(wide).toMatch(/\.conversation-thread__header \{[^}]*flex-wrap: nowrap;/);
  });
});

// F1/U6 (S11, S22, S23) — the backend projects per-message retry eligibility; the thread renders
// that projection and never decides on its own whether a retry is allowed.
describe('retry projection (F1/U6)', () => {
  const failedMessage = (overrides: Partial<Message> = {}): Message => ({
    ...thread.messages[0]!,
    id: 12,
    direction: 'outbound',
    text: 'Respuesta fallida',
    delivery_status: 'failed',
    delivery_error: null,
    ...overrides,
  });
  const renderBlocked = (overrides: Partial<Message>, conversationOverrides: Partial<Conversation> = {}) =>
    render(<ConversationThread
      data={{ ...thread, conversation: { ...thread.conversation, ...conversationOverrides }, messages: [failedMessage(overrides)] }}
      state="ready"
      interactive
    />);
  const retryButton = () => screen.queryByRole('button', { name: /reintentar entrega/i });

  it('offers the retry action only when the backend projects the message as eligible', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true, message: failedMessage({ delivery_status: 'sent' }) }), { status: 200 }));
    const user = userEvent.setup();
    renderBlocked({ retry_eligible: true, retry_reason: null, retry_detail: null, retry_next_step: null });

    const retry = screen.getByRole('button', { name: 'Reintentar entrega #12' });
    expect(retry).toBeEnabled();
    expect(retry).toHaveTextContent('Reintentar entrega #12');
    await user.click(retry);

    expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/messages/12/retry', expect.objectContaining({ method: 'POST' }));
    const title = await screen.findByText('Reintento enviado');
    expect(title.closest('[role="status"]')).not.toBeNull();
    expect(screen.getByText(/El reintento del mensaje #12 fue aceptado/)).toBeInTheDocument();
  });

  it('refreshes the thread and announces after a successful retry', async () => {
    const eligible = failedMessage({ retry_eligible: true });
    const delivered = failedMessage({ delivery_status: 'sent', retry_eligible: false, retry_reason: 'message_not_failed', retry_next_step: 'none' });
    let threadGets = 0;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input).endsWith('/retry')) return new Response(JSON.stringify({ ok: true, message: delivered }), { status: 200 });
      threadGets += 1;
      return new Response(JSON.stringify({ ...thread, messages: [threadGets === 1 ? eligible : delivered] }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive />);

    await user.click(await screen.findByRole('button', { name: 'Reintentar entrega #12' }));
    expect(await screen.findByText(/Reintento enviado/)).toBeInTheDocument();
    expect(await screen.findByLabelText('Entregado')).toBeInTheDocument();
    await waitFor(() => expect(threadGets).toBe(2));
    expect(retryButton()).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('explains a bot-owned conversation and points at the take-control step', () => {
    renderBlocked({ retry_eligible: false, retry_reason: 'conversation_not_human', retry_detail: 'Tomá el control de la conversación para reintentar.', retry_next_step: 'take_control' }, { state: 'bot' });

    expect(retryButton()).not.toBeInTheDocument();
    const reason = screen.getByText('Mensaje #12: Tomá el control de la conversación para reintentar.');
    expect(reason).toBeInTheDocument();
    expect(reason.closest('[role="status"]')).not.toBeNull();
    // The projected detail already carries the next step: it is never printed twice.
    expect(screen.getAllByText(/Tomá el control de la conversación para reintentar\./)).toHaveLength(1);
    // The existing take-control control stays available; nothing is transferred automatically.
    expect(screen.getByRole('button', { name: 'Tomar conversación' })).toBeInTheDocument();
  });

  it('explains the lapsed window and points at the approved-template flow in the composer', () => {
    renderBlocked({ retry_eligible: false, retry_reason: 'reply_window_expired', retry_detail: null, retry_next_step: 'use_approved_template' }, { reply_window_open: false, reply_window_expires_at: null });

    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText('Mensaje #12: La ventana de atención de 24 horas venció.')).toBeInTheDocument();
    expect(screen.getByText('Usá una plantilla aprobada desde el flujo de plantillas.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Enviar plantilla' })).toBeEnabled();
  });

  it('sends a failed template to the approved-template flow instead of a generic retry', () => {
    renderBlocked({ retry_eligible: false, retry_reason: 'template_requires_template_flow', retry_detail: 'Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas.', retry_next_step: 'use_approved_template' }, { reply_window_open: false });

    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText(/Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas\./)).toBeInTheDocument();
    expect(screen.getByText('Usá una plantilla aprobada desde el flujo de plantillas.')).toBeInTheDocument();
  });

  it('opens the approved-template flow for a failed template even while the reply window is open', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true, templates: [{ event: 'visit_rescheduled', name: 'reprogramacion_visita', language: 'es', parameters: ['nombre'], content: 'Hola {nombre}, tu visita fue reprogramada.' }] }), { status: 200 }));
    const user = userEvent.setup();
    renderBlocked({ retry_eligible: false, retry_reason: 'template_requires_template_flow', retry_detail: null, retry_next_step: 'use_approved_template' }, { reply_window_open: true, state: 'human' });

    expect(screen.queryByRole('textbox', { name: /respuesta/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /reintentar entrega/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Enviar plantilla para el mensaje #12' }));

    const dialog = await screen.findByRole('dialog', { name: 'Enviar plantilla' });
    expect(await within(dialog).findByRole('radio', { name: /reprogramacion_visita/i })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/templates', expect.objectContaining({ credentials: 'include' }));
  });

  it('treats an unknown delivery as uncertain with no ordinary retry', () => {
    renderBlocked({ delivery_status: 'unknown', retry_eligible: false, retry_reason: 'message_outcome_unknown', retry_detail: null, retry_next_step: 'reconcile_delivery' });

    expect(retryButton()).not.toBeInTheDocument();
    const uncertain = screen.getByText('Entrega sin confirmar');
    expect(uncertain).toHaveAttribute('role', 'status');
    expect(screen.getByText(/No pudimos confirmar si el mensaje fue entregado\./)).toBeInTheDocument();
    expect(screen.getByText('Revisá el estado del mensaje antes de volver a enviarlo.')).toBeInTheDocument();
    expect(screen.queryByText(/entrega fallida/i)).not.toBeInTheDocument();
  });

  it('shows the in-progress state for a message still being sent', () => {
    renderBlocked({ delivery_status: 'sending', retry_eligible: false, retry_reason: 'message_in_progress', retry_detail: null, retry_next_step: 'wait_in_progress' });

    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText('Mensaje #12: El mensaje se está enviando.')).toBeInTheDocument();
    expect(screen.getByText('Esperá a que el envío en curso termine.')).toBeInTheDocument();
  });

  it('asks to attach the media again when the original file is gone', () => {
    renderBlocked({ msg_type: 'image', media_available: false, retry_eligible: false, retry_reason: 'media_unavailable', retry_detail: null, retry_next_step: 'attach_media_again' });

    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText('Mensaje #12: El archivo original ya no está disponible.')).toBeInTheDocument();
    expect(screen.getByText('Adjuntá el archivo nuevamente en el composer.')).toBeInTheDocument();
  });

  it('requires a new verified send when the recipient changed', () => {
    renderBlocked({ retry_eligible: false, retry_reason: 'recipient_changed', retry_detail: null, retry_next_step: 'new_send_required' });

    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText('Mensaje #12: El destinatario cambió desde el intento anterior.')).toBeInTheDocument();
    expect(screen.getByText('Iniciá un nuevo envío verificado.')).toBeInTheDocument();
  });

  it('requires a new verified send when the original recipient is unknown or merged', () => {
    const { unmount } = renderBlocked({ retry_eligible: false, retry_reason: 'original_recipient_unknown', retry_detail: null, retry_next_step: 'new_send_required' });
    expect(screen.getByText('Mensaje #12: No podemos verificar el destinatario del mensaje anterior.')).toBeInTheDocument();
    expect(screen.getByText('Iniciá un nuevo envío verificado.')).toBeInTheDocument();
    unmount();

    renderBlocked({ retry_eligible: false, retry_reason: 'customer_merged', retry_detail: null, retry_next_step: 'new_send_required' });
    expect(screen.getByText('Mensaje #12: El cliente fue fusionado con otro registro.')).toBeInTheDocument();
  });

  it('explains the archived customer and the closed conversation without changing state', () => {
    const { unmount } = renderBlocked({ retry_eligible: false, retry_reason: 'customer_archived', retry_detail: null, retry_next_step: 'unarchive_customer' });
    expect(screen.getByText('Mensaje #12: El cliente está archivado.')).toBeInTheDocument();
    expect(screen.getByText('Desarchivá al cliente desde su ficha.')).toBeInTheDocument();
    unmount();

    renderBlocked({ retry_eligible: false, retry_reason: 'conversation_closed', retry_detail: null, retry_next_step: 'reactivate_attention' }, { state: 'closed' });
    expect(screen.getByText('Mensaje #12: La conversación está cerrada.')).toBeInTheDocument();
    expect(screen.getByText('Reactivá la atención de la conversación.')).toBeInTheDocument();
    expect(screen.getByRole('status', { name: /conversación cerrada/i })).toBeInTheDocument();
  });

  it('blocks a second click while a retry is in flight', async () => {
    let resolveRetry: (response: Response) => void = () => {};
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise<Response>((resolve) => { resolveRetry = resolve; }));
    const user = userEvent.setup();
    renderBlocked({ retry_eligible: true });

    const retry = screen.getByRole('button', { name: 'Reintentar entrega #12' });
    await user.click(retry);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(retry).toBeDisabled();
    expect(retry).toHaveTextContent('Reintentando #12…');
    fireEvent.click(retry);
    await user.click(retry);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await act(async () => { resolveRetry(new Response(JSON.stringify({ ok: true, message: failedMessage({ delivery_status: 'sent' }) }), { status: 200 })); });
    expect(await screen.findByText(/Reintento enviado/)).toBeInTheDocument();
  });

  it('reloads the projection after a 409 conflict and reports the readable message', async () => {
    const eligible = failedMessage({ retry_eligible: true });
    const blocked = failedMessage({ delivery_status: 'unknown', retry_eligible: false, retry_reason: 'message_outcome_unknown', retry_detail: 'No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo.', retry_next_step: 'reconcile_delivery' });
    let threadGets = 0;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input).endsWith('/retry')) {
        return new Response(JSON.stringify({ detail: { code: 'message_outcome_unknown', message: 'No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo.' } }), { status: 409 });
      }
      threadGets += 1;
      return new Response(JSON.stringify({ ...thread, messages: [threadGets === 1 ? eligible : blocked] }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive />);

    await user.click(await screen.findByRole('button', { name: 'Reintentar entrega #12' }));
    const alert = (await screen.findByText('La entrega falló')).closest('[role="alert"]');
    expect(alert).toHaveTextContent('No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo.');
    expect(alert).not.toHaveTextContent('message_outcome_unknown');
    await waitFor(() => expect(threadGets).toBe(2));
    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText('Entrega sin confirmar')).toHaveAttribute('role', 'status');
    expect(fetchMock).toHaveBeenCalledWith('/panel/api/conversations/9/messages/12/retry', expect.objectContaining({ method: 'POST' }));
  });

  it('reloads the projection after a 422 rejection and keeps the thread usable', async () => {
    let threadGets = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input).endsWith('/retry')) {
        return new Response(JSON.stringify({ detail: { code: 'reply_window_expired', message: 'La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada para volver a contactar al cliente.' } }), { status: 422 });
      }
      threadGets += 1;
      return new Response(JSON.stringify({ ...thread, messages: [failedMessage({ retry_eligible: true })] }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive />);

    await user.click(await screen.findByRole('button', { name: 'Reintentar entrega #12' }));
    expect((await screen.findByText('La entrega falló')).closest('[role="alert"]')).toHaveTextContent('La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada para volver a contactar al cliente.');
    await waitFor(() => expect(threadGets).toBe(2));
    expect(screen.getByRole('button', { name: 'Reintentar entrega #12' })).toBeEnabled();
  });

  it('shows a generic legible error for a 502 and never the upstream body', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input).endsWith('/retry')) {
        return new Response(JSON.stringify({ detail: { code: 'delivery_failed', message: 'provider rejected token=abc123' } }), { status: 502 });
      }
      return new Response(JSON.stringify({ ...thread, messages: [failedMessage({ retry_eligible: true })] }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive />);

    await user.click(await screen.findByRole('button', { name: 'Reintentar entrega #12' }));
    const alert = (await screen.findByText('La entrega falló')).closest('[role="alert"]');
    expect(alert).toHaveTextContent('No pudimos entregar el mensaje.');
    expect(alert).not.toHaveTextContent('abc123');
    expect(alert).not.toHaveTextContent('delivery_failed');
    expect(screen.getByText('Respuesta fallida')).toBeInTheDocument();
  });

  it('refreshes the thread when the reply window expires while the thread is open', async () => {
    vi.useFakeTimers();
    try {
      const expiresAt = new Date(Date.now() + 60_000).toISOString();
      const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(JSON.stringify({
        ...thread,
        conversation: { ...thread.conversation, reply_window_expires_at: expiresAt },
      }), { status: 200 }));
      render(<ConversationThread conversationId={9} interactive />);
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
      expect(fetchMock).toHaveBeenCalledTimes(1);

      await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(fetchMock).toHaveBeenLastCalledWith('/panel/api/conversations/9?messages_limit=10', expect.anything());
    } finally {
      vi.useRealTimers();
    }
  });

  it('clears the reply-window timer on unmount and when the deadline changes', async () => {
    vi.useFakeTimers();
    try {
      const firstExpiry = new Date(Date.now() + 30_000).toISOString();
      const secondExpiry = new Date(Date.now() + 600_000).toISOString();
      const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
        ...thread,
        conversation: { ...thread.conversation, reply_window_expires_at: firstExpiry },
      }), { status: 200 }));
      const { rerender, unmount } = render(<ConversationThread conversationId={9} interactive />);
      rerender(<ConversationThread conversationId={9} data={{ ...thread, conversation: { ...thread.conversation, reply_window_expires_at: secondExpiry } }} state="ready" interactive />);
      await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
      expect(fetchMock).toHaveBeenCalledTimes(1);

      unmount();
      await act(async () => { await vi.advanceTimersByTimeAsync(700_000); });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });
});


describe('mandatory emergency acknowledgement gate', () => {
  const pendingEmergency = (overrides: Partial<PendingEmergency> = {}): PendingEmergency => ({
    id: 22,
    summary: 'Fuga de gas en la cocina',
    service: 'Gasfitería',
    escalated_at: '2026-09-27T17:00:00Z',
    created_at: '2026-09-27T16:50:00Z',
    ...overrides,
  });
  const emergencyConversation = (overrides: Partial<Conversation> = {}): Conversation => ({
    ...thread.conversation,
    customer: { id: 4, name: 'María González', phone_e164: '+5694' },
    case: { id: 22, service: 'Gasfitería', priority: 'high', status: 'open', emergency: true, summary: 'Fuga de gas en la cocina', acknowledged_at: null, closed_at: null, ack_by: null },
    case_id: 22,
    emergency: true,
    acknowledged_at: null,
    ...overrides,
  });
  const pendingThread = (pending: PendingEmergency[] = [pendingEmergency()], overrides: Partial<ThreadData> = {}): ThreadData => ({
    conversation: emergencyConversation(),
    messages: thread.messages,
    messages_total: thread.messages.length,
    pending_emergencies: pending,
    content_locked: true,
    ...overrides,
  });
  const localTime = (iso: string) => new Intl.DateTimeFormat('es-CL', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(iso));

  it('renders only the acknowledgement dialog while a pending emergency exists', () => {
    render(<ConversationThread data={pendingThread()} state="ready" interactive onBack={vi.fn()} />);
    const dialog = screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' });

    expect(within(dialog).getByText('Cliente')).toBeInTheDocument();
    expect(within(dialog).getByText('María González')).toBeInTheDocument();
    expect(within(dialog).getByText('Motivo')).toBeInTheDocument();
    expect(within(dialog).getByText('Fuga de gas en la cocina')).toBeInTheDocument();
    expect(within(dialog).getByText('Tiempo transcurrido')).toBeInTheDocument();
    expect(within(dialog).getByText(/^Hace /)).toBeInTheDocument();
    expect(within(dialog).getByText('Para continuar, debes confirmar que asumirás la atención de esta emergencia.')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Volver' })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Reconocer emergencia' })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Cerrar' })).toBeInTheDocument();

    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Mensajes de la conversación' })).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'María González' })).not.toBeInTheDocument();
  });

  it('shows the readable elapsed time from the escalation timestamp', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-09-27T17:15:00Z'));
    try {
      render(<ConversationThread data={pendingThread([pendingEmergency({ escalated_at: '2026-09-27T17:00:00Z' })])} state="ready" interactive onBack={vi.fn()} />);
      const dialog = screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' });
      expect(within(dialog).getByText('Hace 15 min')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders no conversation content while the acknowledgement state is still loading', async () => {
    let resolveResponse: (response: Response) => void = () => {};
    vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise<Response>((resolve) => { resolveResponse = resolve; }));
    render(<ConversationThread conversationId={9} interactive />);

    expect(screen.getByText('Cargando conversación')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Mensajes de la conversación' })).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();

    await act(async () => { resolveResponse(new Response(JSON.stringify(pendingThread()), { status: 200 })); });
    const dialog = await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' });
    expect(dialog).toBeInTheDocument();
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('returns to the safe state from Volver without acknowledging', async () => {
    const onBack = vi.fn();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    const user = userEvent.setup();
    render(<ConversationThread data={pendingThread()} state="ready" interactive onBack={onBack} />);

    await user.click(within(screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' })).getByRole('button', { name: 'Volver' }));

    expect(onBack).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument();
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/ack'))).toHaveLength(0);
  });

  it('returns to the safe state from the close control without acknowledging', async () => {
    const onBack = vi.fn();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    const user = userEvent.setup();
    render(<ConversationThread data={pendingThread()} state="ready" interactive onBack={onBack} />);

    await user.click(within(screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' })).getByRole('button', { name: 'Cerrar' }));

    expect(onBack).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument();
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/ack'))).toHaveLength(0);
  });

  it('returns to the safe state from Escape without acknowledging', () => {
    const onBack = vi.fn();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    render(<ConversationThread data={pendingThread()} state="ready" interactive onBack={onBack} />);
    const dialog = screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' });

    const prevented = fireEvent(dialog, new Event('cancel', { cancelable: true }));

    expect(prevented).toBe(false);
    expect(onBack).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument();
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/ack'))).toHaveLength(0);
  });

  it('acknowledges, refreshes the detail and queue, unlocks the conversation and shows the persistent indicator', async () => {
    const ackedAt = '2026-09-27T17:32:00Z';
    let acknowledged = false;
    let threadGets = 0;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/panel/api/cases/22/ack') {
        acknowledged = true;
        return new Response(JSON.stringify({ ok: true, acknowledged: true, case: { id: 22, acknowledged_at: ackedAt, ack_by: 'Stefan', emergency: true } }), { status: 200 });
      }
      threadGets += 1;
      if (!acknowledged) {
        return new Response(JSON.stringify(pendingThread([pendingEmergency()], { messages: [], messages_total: 0, content_locked: true })), { status: 200 });
      }
      return new Response(JSON.stringify({
        conversation: emergencyConversation({
          acknowledged_at: ackedAt,
          case: { id: 22, service: 'Gasfitería', priority: 'high', status: 'open', emergency: true, summary: 'Fuga de gas en la cocina', acknowledged_at: ackedAt, closed_at: null, ack_by: 'Stefan' },
        }),
        messages: thread.messages,
        messages_total: thread.messages.length,
        pending_emergencies: [],
        content_locked: false,
      }), { status: 200 });
    });
    const onMutate = vi.fn();
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive onMutate={onMutate} />);

    const dialog = await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' });
    await user.click(within(dialog).getByRole('button', { name: 'Reconocer emergencia' }));

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument());
    expect(await screen.findByText('Hola')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: /respuesta/i })).toBeEnabled();
    expect(onMutate).toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledWith('/panel/api/cases/22/ack', expect.objectContaining({ method: 'POST' }));
    await waitFor(() => expect(threadGets).toBeGreaterThanOrEqual(2));

    await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
    expect(screen.getAllByText(`Emergencia reconocida por Stefan · ${localTime(ackedAt)}`).length).toBeGreaterThan(0);
      expect(document.querySelector(".conversation-thread__ack-note")).not.toBeNull();
    expect(screen.queryByText('Pendiente')).not.toBeInTheDocument();
  });

  it('keeps the emergency pending on failure, shows an inline alert and retries', async () => {
    const ackedAt = '2026-09-27T17:32:00Z';
    let attempts = 0;
    let acknowledged = false;
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/panel/api/cases/22/ack') {
        attempts += 1;
        if (attempts === 1) return new Response(JSON.stringify({ detail: 'No pudimos registrar el reconocimiento' }), { status: 500 });
        acknowledged = true;
        return new Response(JSON.stringify({ ok: true, acknowledged: true, case: { id: 22, acknowledged_at: ackedAt, ack_by: 'Stefan' } }), { status: 200 });
      }
      if (!acknowledged) return new Response(JSON.stringify(pendingThread([pendingEmergency()], { messages: [], messages_total: 0 })), { status: 200 });
      return new Response(JSON.stringify({
        conversation: emergencyConversation({ acknowledged_at: ackedAt, case: { id: 22, service: 'Gasfitería', priority: 'high', status: 'open', emergency: true, summary: 'Fuga de gas en la cocina', acknowledged_at: ackedAt, closed_at: null, ack_by: 'Stefan' } }),
        messages: thread.messages,
        messages_total: thread.messages.length,
        pending_emergencies: [],
        content_locked: false,
      }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive />);

    const dialog = await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' });
    await user.click(within(dialog).getByRole('button', { name: 'Reconocer emergencia' }));

    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('No pudimos registrar el reconocimiento');
    expect(screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' })).toBeInTheDocument();
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Mensajes de la conversación' })).not.toBeInTheDocument();

    await user.click(within(dialog).getByRole('button', { name: 'Reconocer emergencia' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument());
    expect(await screen.findByText('Hola')).toBeInTheDocument();
    expect(attempts).toBe(2);
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/panel/api/cases/22/ack')).toHaveLength(2);
  });

  it('acknowledges multiple pending emergencies one case per action', async () => {
    const first = pendingEmergency({ id: 22, summary: 'Fuga de gas en la cocina' });
    const second = pendingEmergency({ id: 23, summary: 'Corte de energía', escalated_at: '2026-09-27T17:05:00Z' });
    const acked = new Set<number>();
    const posted: number[] = [];
    const ackedAt = '2026-09-27T17:32:00Z';
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.startsWith('/panel/api/cases/') && url.endsWith('/ack')) {
        const id = Number(url.split('/')[4]);
        posted.push(id);
        acked.add(id);
        return new Response(JSON.stringify({ ok: true, acknowledged: true, case: { id, acknowledged_at: ackedAt, ack_by: 'Stefan' } }), { status: 200 });
      }
      const remaining = [first, second].filter((item) => !acked.has(item.id));
      if (remaining.length > 0) {
        return new Response(JSON.stringify({
          conversation: emergencyConversation(),
          messages: [],
          messages_total: 0,
          pending_emergencies: remaining,
          content_locked: true,
        }), { status: 200 });
      }
      return new Response(JSON.stringify({
        conversation: emergencyConversation({ acknowledged_at: ackedAt, case: { id: 23, service: 'Gasfitería', priority: 'high', status: 'open', emergency: true, summary: 'Corte de energía', acknowledged_at: ackedAt, closed_at: null, ack_by: 'Stefan' } }),
        messages: thread.messages,
        messages_total: thread.messages.length,
        pending_emergencies: [],
        content_locked: false,
      }), { status: 200 });
    });
    const user = userEvent.setup();
    render(<ConversationThread conversationId={9} interactive />);

    let dialog = await screen.findByRole('dialog', { name: 'Emergencia pendiente de atención' });
    expect(within(dialog).getByText('Fuga de gas en la cocina')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Reconocer emergencia' }));

    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' })).toHaveTextContent('Corte de energía'));
    dialog = screen.getByRole('dialog', { name: 'Emergencia pendiente de atención' });
    expect(screen.queryByText('Hola')).not.toBeInTheDocument();
    expect(posted).toEqual([22]);

    await user.click(within(dialog).getByRole('button', { name: 'Reconocer emergencia' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Emergencia pendiente de atención' })).not.toBeInTheDocument());
    expect(await screen.findByText('Hola')).toBeInTheDocument();
    expect(posted).toEqual([22, 23]);
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/ack'))).toHaveLength(2);
  });

  it('shows the persistent acknowledged indicator from controlled data instead of Pendiente', async () => {
    const ackedAt = '2026-09-27T17:32:00Z';
    const user = userEvent.setup();
    render(<ConversationThread
      data={{
        conversation: emergencyConversation({
          acknowledged_at: ackedAt,
          case: { id: 22, service: 'Gasfitería', priority: 'high', status: 'open', emergency: true, summary: 'Fuga de gas en la cocina', acknowledged_at: ackedAt, closed_at: null, ack_by: 'Stefan' },
        }),
        messages: thread.messages,
        messages_total: thread.messages.length,
        pending_emergencies: [],
      }}
      state="ready"
    />);

    await user.click(screen.getByRole('button', { name: 'Detalles del cliente' }));
    expect(screen.getAllByText(`Emergencia reconocida por Stefan · ${localTime(ackedAt)}`).length).toBeGreaterThan(0);
      expect(document.querySelector(".conversation-thread__ack-note")).not.toBeNull();
    expect(screen.queryByText('Pendiente')).not.toBeInTheDocument();
  });
});
