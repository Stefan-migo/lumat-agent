import type { Meta, StoryObj } from "@storybook/react";
import { useLayoutEffect } from "react";
import { within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ConversationThread, NoReplyNote } from "../../components/pages/ConversationThread";
import type { Conversation, Message } from "../../types";
import { PageFrame } from "./_shared/PageFrame";
import { conversations, messages } from "./_shared/mockData/conversations";
import { acknowledgedEmergencyThread, pendingEmergencyThread } from "./_shared/mockData/emergencies";
import { clients } from "./_shared/mockData/clients";

const conversation = conversations[0];
const customerName = (id: number) => clients.find((client) => client.id === id)?.name ?? "—";
const interactiveConversation = {
  ...conversation,
  customer: { id: conversation.customer_id, name: customerName(conversation.customer_id), phone_e164: conversation.wa_phone },
  case: { id: 301, service: "Fuga de agua", priority: "high", status: "open", emergency: true, summary: "Urgencia activa", acknowledged_at: null, closed_at: null },
  case_id: 301,
  emergency: true,
  acknowledged_at: null,
  captured_data: {
    canal: "WhatsApp",
    enlace_seguimiento: "https://portal.aguas.cl/ordenes/2026/cliente-301/seguimiento-reparacion-urgente-987654321",
  },
};
export type ConversationThreadState = "ready" | "loading" | "empty";
export function ConversationThreadView({ state = "ready" }: { state?: ConversationThreadState }) {
  return <ConversationThread data={{ conversation, messages: state === "empty" ? [] : messages, messages_total: messages.length }} state={state === "loading" ? "loading" : "ready"} customerName={customerName} />;
}
export function InteractiveConversationThreadView() {
  return <ConversationThread data={{ conversation: interactiveConversation, messages, messages_total: messages.length }} state="ready" customerName={customerName} interactive />;
}
export function ConversationThreadEmergencyGateView() {
  return <ConversationThread data={pendingEmergencyThread} state="ready" customerName={customerName} interactive onBack={() => undefined} />;
}
export function ConversationThreadAcknowledgedView() {
  return <ConversationThread data={acknowledgedEmergencyThread} state="ready" customerName={customerName} interactive />;
}
export function ConversationThreadClosedWindowView() {
  const closedWindowConversation = { ...interactiveConversation, state: "human", reply_window_open: false };
  return <ConversationThread data={{ conversation: closedWindowConversation, messages, messages_total: messages.length }} state="ready" customerName={customerName} interactive />;
}
export function ConversationThreadWithManyMessagesView() {
  return <ConversationThread data={{ conversation, messages, messages_total: 12 }} state="ready" customerName={customerName} />;
}
// A voice note, as the customer sends it and as Lumat sends it back (panel-polish S3 replaced the
// native player widget). The tone is generated here so the story reports a real duration instead of
// the "--:--" the player shows until the media element reports one.
function silentWav(durationSeconds: number) {
  const sampleRate = 8000;
  const samples = Math.round(sampleRate * durationSeconds);
  const buffer = new ArrayBuffer(44 + samples);
  const view = new DataView(buffer);
  const ascii = (offset: number, text: string) => {
    for (let index = 0; index < text.length; index += 1) view.setUint8(offset + index, text.charCodeAt(index));
  };
  ascii(0, "RIFF");
  view.setUint32(4, 36 + samples, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate, true);
  view.setUint16(32, 1, true);
  view.setUint16(34, 8, true);
  ascii(36, "data");
  view.setUint32(40, samples, true);
  // 8-bit PCM silence sits at the midpoint of the range.
  new Uint8Array(buffer).fill(128, 44);
  let binary = "";
  for (const byte of new Uint8Array(buffer)) binary += String.fromCharCode(byte);
  return `data:audio/wav;base64,${btoa(binary)}`;
}
export function ConversationThreadAudioView() {
  const voiceNote = {
    ...messages[0],
    id: 900,
    msg_type: "audio" as const,
    text: null,
    caption: null,
    media_url: null,
    media_available: true,
    media_download_url: silentWav(12),
    filename: "nota-de-voz.wav",
  };
  const reply = { ...voiceNote, id: 901, direction: "outbound" as const, delivery_status: "sent" as const };
  return <ConversationThread data={{ conversation: interactiveConversation, messages: [...messages.slice(0, 2), voiceNote, reply], messages_total: 4 }} state="ready" customerName={customerName} interactive />;
}
export function ConversationThreadBubbles() {
  return <PageFrame title={`# ${conversation.id}`} meta={customerName(conversation.customer_id)}>
    <div style={{ display: "grid", gap: "var(--space-2)" }}>
      {messages.map((message) => <div key={message.id} data-bubble aria-label={message.direction}>{message.text ?? "—"}{message.media_url ? " 📎" : null}</div>)}
    </div>
    <NoReplyNote />
  </PageFrame>;
}
export { NoReplyNote };

// F1/U6 (S11, S23) — retry eligibility is projected by the backend; these stories exercise every
// blocked state the projection can name, plus the transient 409/422/502 retry outcomes.
const retryMessage = (overrides: Partial<Message> = {}): Message => ({
  ...messages[1],
  id: 9100,
  conversation_id: interactiveConversation.id,
  delivery_status: "failed",
  delivery_error: null,
  retry_eligible: false,
  retry_reason: "conversation_not_human",
  retry_detail: null,
  retry_next_step: "take_control",
  ...overrides,
});

export type ConversationRetryStoryState =
  | "available"
  | "bot_blocked"
  | "closed"
  | "window_expired"
  | "template_blocked"
  | "customer_archived"
  | "recipient_changed"
  | "recipient_unknown"
  | "unknown"
  | "in_progress"
  | "media_unavailable";

const RETRY_SCENARIOS: Record<ConversationRetryStoryState, { conversation: Partial<Conversation>; message: Partial<Message> }> = {
  available: {
    conversation: { state: "human", reply_window_open: true },
    message: { retry_eligible: true, retry_reason: null, retry_detail: null, retry_next_step: null },
  },
  bot_blocked: {
    conversation: { state: "bot", reply_window_open: true },
    message: { retry_reason: "conversation_not_human", retry_detail: "Tomá el control de la conversación para reintentar.", retry_next_step: "take_control" },
  },
  closed: {
    conversation: { state: "closed", reply_window_open: false },
    message: { retry_reason: "conversation_closed", retry_next_step: "reactivate_attention" },
  },
  window_expired: {
    conversation: { state: "human", reply_window_open: false },
    message: { retry_reason: "reply_window_expired", retry_next_step: "use_approved_template" },
  },
  template_blocked: {
    conversation: { state: "human", reply_window_open: true },
    message: {
      retry_reason: "template_requires_template_flow",
      retry_detail: "Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas.",
      retry_next_step: "use_approved_template",
    },
  },
  customer_archived: {
    conversation: { state: "human", reply_window_open: true },
    message: { retry_reason: "customer_archived", retry_next_step: "unarchive_customer" },
  },
  recipient_changed: {
    conversation: { state: "human", reply_window_open: true },
    message: { retry_reason: "recipient_changed", retry_next_step: "new_send_required" },
  },
  recipient_unknown: {
    conversation: { state: "human", reply_window_open: true },
    message: { retry_reason: "original_recipient_unknown", retry_next_step: "new_send_required" },
  },
  unknown: {
    conversation: { state: "human", reply_window_open: true },
    message: { delivery_status: "unknown", retry_reason: "message_outcome_unknown", retry_next_step: "reconcile_delivery" },
  },
  in_progress: {
    conversation: { state: "human", reply_window_open: true },
    message: { delivery_status: "sending", retry_reason: "message_in_progress", retry_next_step: "wait_in_progress" },
  },
  media_unavailable: {
    conversation: { state: "human", reply_window_open: true },
    message: {
      msg_type: "image",
      text: null,
      media_url: "https://cdn.example.cl/media/failed-photo.jpg",
      media_available: false,
      retry_reason: "media_unavailable",
      retry_next_step: "attach_media_again",
    },
  },
};

export function ConversationThreadRetryView({ state }: { state: ConversationRetryStoryState }) {
  const scenario = RETRY_SCENARIOS[state];
  const retryConversation = { ...interactiveConversation, ...scenario.conversation };
  return <ConversationThread
    data={{ conversation: retryConversation, messages: [retryMessage(scenario.message)], messages_total: 1 }}
    state="ready"
    customerName={customerName}
    interactive
  />;
}

export type ConversationRetryOutcome = "conflict_409" | "rejection_422" | "server_error_502";

const RETRY_OUTCOMES: Record<ConversationRetryOutcome, {
  status: number;
  body: unknown;
  refreshedConversation?: Partial<Conversation>;
  refreshedMessage?: Partial<Message>;
}> = {
  conflict_409: {
    status: 409,
    body: { detail: { code: "message_outcome_unknown", message: "No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo." } },
    refreshedMessage: { delivery_status: "unknown", retry_reason: "message_outcome_unknown", retry_next_step: "reconcile_delivery" },
  },
  rejection_422: {
    status: 422,
    body: { detail: { code: "reply_window_expired", message: "La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada para volver a contactar al cliente." } },
    refreshedConversation: { reply_window_open: false },
    refreshedMessage: { retry_reason: "reply_window_expired", retry_next_step: "use_approved_template" },
  },
  server_error_502: {
    status: 502,
    body: { detail: { code: "delivery_failed", message: "provider rejected token=secret-123" } },
  },
};

function RetryOutcomeHarness({ outcome }: { outcome: ConversationRetryOutcome }) {
  useLayoutEffect(() => {
    const originalFetch = globalThis.fetch;
    const configuration = RETRY_OUTCOMES[outcome];
    let threadRequests = 0;
    const initialConversation = { ...interactiveConversation, state: "human" as const, reply_window_open: true };
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      if (String(input).endsWith("/retry")) {
        return new Response(JSON.stringify(configuration.body), { status: configuration.status });
      }
      threadRequests += 1;
      const refreshed = threadRequests > 1;
      const responseConversation = refreshed ? { ...initialConversation, ...configuration.refreshedConversation } : initialConversation;
      const responseMessage = refreshed
        ? retryMessage(configuration.refreshedMessage)
        : retryMessage({ retry_eligible: true, retry_reason: null, retry_detail: null, retry_next_step: null });
      return new Response(JSON.stringify({ conversation: responseConversation, messages: [responseMessage], messages_total: 1 }), { status: 200 });
    }) as typeof fetch;
    return () => { globalThis.fetch = originalFetch; };
  }, [outcome]);
  return <ConversationThread conversationId={interactiveConversation.id} customerName={customerName} interactive />;
}

export function ConversationThreadRetryOutcomeView({ outcome }: { outcome: ConversationRetryOutcome }) {
  return <RetryOutcomeHarness outcome={outcome} />;
}

const meta = { title: "pages/ConversationThread", parameters: { layout: "fullscreen" }, excludeStories: ["ConversationThreadView", "InteractiveConversationThreadView", "ConversationThreadEmergencyGateView", "ConversationThreadAcknowledgedView", "ConversationThreadWithManyMessagesView", "ConversationThreadAudioView", "ConversationThreadBubbles", "NoReplyNote", "ConversationThreadClosedWindowView", "ConversationThreadRetryView", "ConversationThreadRetryOutcomeView"] } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;
export const Default: Story = { render: () => <ConversationThreadView /> };
export const Interactive: Story = { render: () => <InteractiveConversationThreadView /> };
export const ManyMessages: Story = { render: () => <ConversationThreadWithManyMessagesView /> };
export const Loading: Story = { render: () => <ConversationThreadView state="loading" /> };
export const Empty: Story = { render: () => <ConversationThreadView state="empty" /> };
export const AudioMessage: Story = { render: () => <ConversationThreadAudioView /> };
export const ClosedWindow: Story = { render: () => <ConversationThreadClosedWindowView /> };
export const BubbleVariant: Story = { render: () => <ConversationThreadBubbles /> };
export const RetryAvailable: Story = { render: () => <ConversationThreadRetryView state="available" /> };
export const RetryBotBlocked: Story = { render: () => <ConversationThreadRetryView state="bot_blocked" /> };
export const RetryClosed: Story = { render: () => <ConversationThreadRetryView state="closed" /> };
export const RetryWindowExpired: Story = { render: () => <ConversationThreadRetryView state="window_expired" /> };
export const RetryTemplateBlocked: Story = { render: () => <ConversationThreadRetryView state="template_blocked" /> };
export const RetryCustomerArchived: Story = { render: () => <ConversationThreadRetryView state="customer_archived" /> };
export const RetryRecipientChanged: Story = { render: () => <ConversationThreadRetryView state="recipient_changed" /> };
export const RetryRecipientUnknown: Story = { render: () => <ConversationThreadRetryView state="recipient_unknown" /> };
export const RetryUnknownOutcome: Story = { render: () => <ConversationThreadRetryView state="unknown" /> };
export const RetryInProgress: Story = { render: () => <ConversationThreadRetryView state="in_progress" /> };
export const RetryMediaUnavailable: Story = { render: () => <ConversationThreadRetryView state="media_unavailable" /> };
const triggerRetry = async ({ canvasElement }: { canvasElement: HTMLElement }) => {
  const user = userEvent.setup();
  await user.click(await within(canvasElement).findByRole("button", { name: "Reintentar entrega #9100" }));
};
export const RetryConflict409: Story = { render: () => <ConversationThreadRetryOutcomeView outcome="conflict_409" />, play: triggerRetry };
export const RetryRejection422: Story = { render: () => <ConversationThreadRetryOutcomeView outcome="rejection_422" />, play: triggerRetry };
export const RetryServerError502: Story = { render: () => <ConversationThreadRetryOutcomeView outcome="server_error_502" />, play: triggerRetry };

const openDesktopDetails = async ({ canvasElement }: { canvasElement: HTMLElement }) => {
  const user = userEvent.setup();
  await user.click(await within(canvasElement).findByRole("button", { name: "Detalles del cliente" }));
};
const openMobileChatInfo = async ({ canvasElement }: { canvasElement: HTMLElement }) => {
  const user = userEvent.setup();
  await user.click(await within(canvasElement).findByRole("button", { name: "Acciones de la conversación" }));
  await user.click(await within(canvasElement).findByRole("menuitem", { name: "Información del chat" }));
};
export const EmergencyGateDesktop: Story = { render: () => <ConversationThreadEmergencyGateView />, parameters: { viewport: { width: 1280, height: 900 } } };
export const EmergencyGateMobile: Story = { render: () => <ConversationThreadEmergencyGateView />, parameters: { viewport: { width: 390, height: 844 } } };
export const AcknowledgedDesktop: Story = { render: () => <ConversationThreadAcknowledgedView />, parameters: { viewport: { width: 1280, height: 900 } }, play: openDesktopDetails };
export const AcknowledgedMobile: Story = { render: () => <ConversationThreadAcknowledgedView />, parameters: { viewport: { width: 390, height: 844 } }, play: openMobileChatInfo };
