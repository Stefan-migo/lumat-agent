import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConversationThread } from "./ConversationThread";

afterEach(() => { vi.restoreAllMocks(); });

const pending = { id: 22, summary: "Fuga de gas", service: "Gasfitería", escalated_at: "2026-09-27T17:00:00Z", created_at: "2026-09-27T16:50:00Z" };
const pendingConversation = {
  id: 9, customer_id: 4, wa_phone: "+56911112222", state: "human", responsible_id: null, version: 1, summary: null,
  latest_inbound_at: null, reply_window_open: true, delivery_summary: { pending: 0, sending: 0, sent: 0, failed: 0, unknown: 0 },
  last_message_at: null, created_at: null, closed_at: null, customer: { id: 4, name: "María González" },
  case: { id: 22, service: "Gasfitería", priority: "high", status: "open", emergency: true, summary: "Fuga de gas", acknowledged_at: null, closed_at: null, ack_by: null },
  case_id: 22, emergency: true, acknowledged_at: null, ack_by: null,
};
const message = { id: 1, conversation_id: 9, direction: "inbound", msg_type: "text", text: "SECRETO", media_url: null, created_at: "2026-09-27T16:55:00Z" };
const lockedBody = { conversation: pendingConversation, messages: [message], messages_total: 1, pending_emergencies: [pending], content_locked: true };
const acknowledgedConversation = { ...pendingConversation, acknowledged_at: "2026-09-27T17:32:00Z", ack_by: "Stefan",
  case: { ...pendingConversation.case, acknowledged_at: "2026-09-27T17:32:00Z", ack_by: "Stefan" } };
const unlockedBody = { conversation: acknowledgedConversation, messages: [message], messages_total: 1, pending_emergencies: [], content_locked: false };

describe("ISSUES-F3 mandatory gate contract (S2/S3)", () => {
  it("keeps the gate and hides content when the ack response is acknowledged=false while the detail stays pending", async () => {
    let ackCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/ack")) {
        ackCalls += 1;
        return new Response(JSON.stringify({ ok: true, acknowledged: false, case: { id: 22, acknowledged_at: null, ack_by: null, emergency: true } }), { status: 200 });
      }
      return new Response(JSON.stringify(lockedBody), { status: 200 });
    });
    render(<ConversationThread conversationId={9} interactive />);
    const dialog = await screen.findByRole("dialog", { name: "Emergencia pendiente de atención" });
    const describedBy = dialog.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toHaveTextContent("Para continuar, debes confirmar que asumirás la atención de esta emergencia.");
    await userEvent.setup().click(within(dialog).getByRole("button", { name: "Reconocer emergencia" }));
    await waitFor(() => expect(ackCalls).toBe(1));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByRole("dialog", { name: "Emergencia pendiente de atención" })).toBeInTheDocument();
    expect(screen.queryByText("SECRETO")).toBeNull();
  });

  it("after an explicit acknowledgement the content unlocks and the persistent indicator is visible in the thread", async () => {
    let acked = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/ack")) {
        acked = true;
        return new Response(JSON.stringify({ ok: true, acknowledged: true, case: acknowledgedConversation.case }), { status: 200 });
      }
      return new Response(JSON.stringify(acked ? unlockedBody : lockedBody), { status: 200 });
    });
    render(<ConversationThread conversationId={9} interactive />);
    const dialog = await screen.findByRole("dialog", { name: "Emergencia pendiente de atención" });
    await userEvent.setup().click(within(dialog).getByRole("button", { name: "Reconocer emergencia" }));
    const expectedTime = new Intl.DateTimeFormat("es-CL", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date("2026-09-27T17:32:00Z"));
    expect(await screen.findByText(`Emergencia reconocida por Stefan · ${expectedTime}`)).toBeInTheDocument();
    expect(await screen.findByText("SECRETO")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Emergencia pendiente de atención" })).toBeNull();
  });
});
