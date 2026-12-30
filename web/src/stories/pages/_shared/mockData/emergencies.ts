import type { Conversation, ConversationThread, PendingEmergency } from "../../../../types";
import { clients } from "./clients";
import { messages } from "./conversations";

/** Emergency fixtures for the mandatory acknowledgement gate and the acknowledged state.
 *  Shapes mirror the panel detail contract: pending_emergencies drives the blocking dialog
 *  and content_locked explains the empty message list while pending. */
const customer = clients[0];
const emergencyCase = {
  id: 401,
  service: "Gasfitería",
  priority: "high",
  status: "abierto",
  emergency: true,
  summary: "Fuga de gas en la cocina",
  acknowledged_at: null as string | null,
  ack_by: null as string | null,
  closed_at: null,
};

const baseConversation: Conversation = {
  id: 201,
  customer_id: customer.id,
  wa_phone: customer.phone_e164,
  state: "human",
  responsible_id: null,
  version: 3,
  summary: "Fuga de gas en la cocina — emergencia",
  latest_inbound_at: "2026-09-27T16:55:00-03:00",
  reply_window_open: true,
  delivery_summary: { pending: 0, sending: 0, sent: 0, failed: 0, unknown: 0 },
  last_message_at: "2026-09-27T16:55:00-03:00",
  created_at: "2026-09-27T16:40:00-03:00",
  closed_at: null,
  customer: { id: customer.id, name: customer.name, phone_e164: customer.phone_e164 },
  case: emergencyCase,
  case_id: emergencyCase.id,
  emergency: true,
  acknowledged_at: null,
  ack_by: null,
};

export const pendingEmergency: PendingEmergency = {
  id: emergencyCase.id,
  summary: "Fuga de gas en la cocina",
  service: "Gasfitería",
  escalated_at: "2026-09-27T17:00:00Z",
  created_at: "2026-09-27T16:50:00Z",
};

export const pendingEmergencies: PendingEmergency[] = [
  pendingEmergency,
  {
    id: 402,
    summary: "Corte de energía en el tablero",
    service: "Electricidad",
    escalated_at: "2026-09-27T17:05:00Z",
    created_at: "2026-09-27T16:58:00Z",
  },
];

export const pendingEmergencyConversation: Conversation = baseConversation;

export const acknowledgedEmergencyConversation: Conversation = {
  ...baseConversation,
  acknowledged_at: "2026-09-27T17:32:00Z",
  ack_by: "Stefan",
  case: { ...emergencyCase, acknowledged_at: "2026-09-27T17:32:00Z", ack_by: "Stefan" },
};

const emergencyMessages = messages.slice(0, 4).map((message) => ({ ...message, conversation_id: baseConversation.id }));

export const pendingEmergencyThread: ConversationThread = {
  conversation: pendingEmergencyConversation,
  messages: [],
  messages_total: 0,
  pending_emergencies: [pendingEmergency],
  content_locked: true,
};

export const acknowledgedEmergencyThread: ConversationThread = {
  conversation: acknowledgedEmergencyConversation,
  messages: emergencyMessages,
  messages_total: emergencyMessages.length,
  pending_emergencies: [],
  content_locked: false,
};
