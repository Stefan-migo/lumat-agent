import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ConversationThread } from "../../components/pages/ConversationThread";
import { ConversationThreadAcknowledgedView, ConversationThreadAudioView, ConversationThreadBubbles, ConversationThreadClosedWindowView, ConversationThreadEmergencyGateView, ConversationThreadRetryOutcomeView, ConversationThreadRetryView, ConversationThreadView, ConversationThreadWithManyMessagesView, InteractiveConversationThreadView } from "./ConversationThread.stories";
import { conversations, messages } from "./_shared/mockData/conversations";

afterEach(() => { vi.restoreAllMocks(); });

const conversation = conversations[0];
describe("ConversationThread", () => {
  it("loads a read-only thread from the thread endpoint", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ conversation, messages, messages_total: messages.length }), { status: 200 }));
    render(<ConversationThread conversationId={conversation.id} />);
    expect(await screen.findByText(messages[0].text!)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(`/panel/api/conversations/${conversation.id}?messages_limit=10`, expect.objectContaining({ credentials: "include" }));
    expect(screen.getAllByText(/canal automático/i).length).toBeGreaterThan(0);
    fetchMock.mockRestore();
  });

  it("renders directional bubbles and no reply controls", () => {
    render(<ConversationThread data={{ conversation, messages, messages_total: messages.length }} />);
    expect(screen.queryAllByRole("table")).toHaveLength(0);
    expect(screen.getAllByText(/Marcela Fuentes|Lumat/).length).toBeGreaterThan(0);
    expect(screen.queryByRole("textbox")).toBeNull();
    // The read-only thread keeps navigation chrome (client file, client details) but offers no reply
    // control at all, which is the rule this assertion protects.
    expect(screen.queryByRole("button", { name: /responder|enviar|adjuntar|grabar/i })).toBeNull();
    expect(screen.queryByRole("button", { name: "Tomar conversación" })).toBeNull();
  });

  it("renders the empty thread state", () => {
    render(<ConversationThread data={{ conversation, messages: [], messages_total: 0 }} />);
    expect(screen.getByText("No hay registros")).toBeInTheDocument();
  });

  it("preserves the thread story exports", () => {
    render(<ConversationThreadView />);
    expect(screen.getByRole("heading", { name: "Marcela Fuentes" })).toBeInTheDocument();
    expect(screen.getByText(new RegExp(`#${conversation.id}`))).toBeInTheDocument();
    render(<ConversationThreadBubbles />);
    expect(screen.queryAllByRole("table")).toHaveLength(0);
    expect(screen.getAllByLabelText(/mensaje/i).length).toBeGreaterThan(0);
  });

  it("renders the interactive story action set", async () => {
    const user = userEvent.setup();
    render(<InteractiveConversationThreadView />);
    expect(screen.getByRole("button", { name: "Tomar conversación" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Acciones de la conversación" }));
    for (const label of ["Devolver al agente", "Cerrar conversación", "Reconocer emergencia"]) {
      expect(await screen.findByRole("menuitem", { name: label })).toBeInTheDocument();
    }
  });

  it("renders the audio story with a player in both bubble tones", () => {
    render(<ConversationThreadAudioView />);
    const players = screen.getAllByRole("group", { name: /audio/i });
    expect(players).toHaveLength(2);
    expect(players[0].closest(".ai-agent-grammar__bubble")).not.toHaveClass("ai-agent-grammar__bubble--outbound");
    expect(players[1].closest(".ai-agent-grammar__bubble")).toHaveClass("ai-agent-grammar__bubble--outbound");
  });

  it("shows the message disclosure in the many-messages story", () => {
    render(<ConversationThreadWithManyMessagesView />);
    expect(screen.getByRole("button", { name: "2 mensajes anteriores · Ver todos" })).toBeInTheDocument();
  });

  it("renders the closed-window story with the template action instead of the free-text composer", () => {
    render(<ConversationThreadClosedWindowView />);
    expect(screen.getByRole("button", { name: "Enviar plantilla" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: /respuesta/i })).not.toBeInTheDocument();
    expect(screen.getByRole("status", { name: /fuera de la ventana de 24 horas/i })).toBeInTheDocument();
  });

  it("renders the emergency gate story as the blocking dialog without thread content", () => {
    render(<ConversationThreadEmergencyGateView />);
    const dialog = screen.getByRole("dialog", { name: "Emergencia pendiente de atención" });
    expect(within(dialog).getByText("Marcela Fuentes")).toBeInTheDocument();
    expect(within(dialog).getByText("Fuga de gas en la cocina")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Reconocer emergencia" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Mensajes de la conversación" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("renders the acknowledged emergency story with the persistent indicator", async () => {
    const user = userEvent.setup();
    render(<ConversationThreadAcknowledgedView />);
    expect(screen.queryByRole("dialog", { name: "Emergencia pendiente de atención" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Detalles del cliente" }));
    expect(screen.getAllByText(/^Emergencia reconocida por Stefan · \d{2}:\d{2}$/).length).toBeGreaterThan(0);
  });

  it("renders the interactive story inspector content", async () => {
    const user = userEvent.setup();
    render(<InteractiveConversationThreadView />);
    // Collapsed by default: the panel is one click away.
    expect(screen.queryByRole("heading", { name: "Cliente" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Detalles del cliente" }));
    expect(screen.getByRole("heading", { name: "Cliente" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Caso vinculado" })).toBeInTheDocument();
    expect(screen.getByText("Datos capturados")).toBeInTheDocument();
    expect(screen.getByText("https://portal.aguas.cl/ordenes/2026/cliente-301/seguimiento-reparacion-urgente-987654321")).toBeInTheDocument();
  });
});

describe("ConversationThread retry state matrix", () => {
  const retryButton = () => screen.queryByRole("button", { name: "Reintentar entrega #9100" });

  it("offers the retry action only when the backend projection says eligible", async () => {
    render(<ConversationThreadRetryView state="available" />);
    const retry = retryButton();
    expect(retry).toBeEnabled();
    expect(retry).toHaveAccessibleName("Reintentar entrega #9100");
    retry!.focus();
    expect(retry).toHaveFocus();
  });

  it("renders every blocked projection with its readable reason, next step and no retry button", () => {
    const scenarios = [
      ["bot_blocked", "Mensaje #9100: Tomá el control de la conversación para reintentar.", null],
      ["closed", "Mensaje #9100: La conversación está cerrada.", "Reactivá la atención de la conversación."],
      ["window_expired", "Mensaje #9100: La ventana de atención de 24 horas venció.", "Usá una plantilla aprobada desde el flujo de plantillas."],
      ["template_blocked", "Mensaje #9100: Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas.", "Usá una plantilla aprobada desde el flujo de plantillas."],
      ["customer_archived", "Mensaje #9100: El cliente está archivado.", "Desarchivá al cliente desde su ficha."],
      ["recipient_changed", "Mensaje #9100: El destinatario cambió desde el intento anterior.", "Iniciá un nuevo envío verificado."],
      ["recipient_unknown", "Mensaje #9100: No podemos verificar el destinatario del mensaje anterior.", "Iniciá un nuevo envío verificado."],
      ["in_progress", "Mensaje #9100: El mensaje se está enviando.", "Esperá a que el envío en curso termine."],
    ] as const;
    for (const [state, title, nextStep] of scenarios) {
      const { unmount } = render(<ConversationThreadRetryView state={state} />);
      expect(retryButton()).not.toBeInTheDocument();
      const status = screen.getByText(title).closest('[role="status"]');
      expect(status).not.toBeNull();
      if (nextStep) expect(within(status as HTMLElement).getByText(nextStep)).toBeInTheDocument();
      unmount();
    }
  });

  it("keeps the take-control step reachable for a bot-owned conversation", () => {
    render(<ConversationThreadRetryView state="bot_blocked" />);
    expect(screen.getByRole("button", { name: "Tomar conversación" })).toBeEnabled();
    expect(screen.getByRole("status", { name: /agente/i })).toBeInTheDocument();
  });

  it("shows the expired-window template action from the composer", () => {
    render(<ConversationThreadRetryView state="window_expired" />);
    expect(screen.getByRole("button", { name: "Enviar plantilla" })).toBeEnabled();
    expect(screen.queryByRole("textbox", { name: /respuesta/i })).not.toBeInTheDocument();
  });

  it("opens the approved-template flow for a blocked template", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({
      ok: true,
      templates: [{ event: "visit_rescheduled", name: "reprogramacion_visita", language: "es", parameters: ["nombre"], content: "Hola {nombre}, tu visita fue reprogramada." }],
    }), { status: 200 }));
    const user = userEvent.setup();
    render(<ConversationThreadRetryView state="template_blocked" />);
    await user.click(screen.getByRole("button", { name: "Enviar plantilla para el mensaje #9100" }));
    const dialog = await screen.findByRole("dialog", { name: "Enviar plantilla" });
    expect(await within(dialog).findByRole("radio", { name: /reprogramacion_visita/i })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/conversations/101/templates", expect.objectContaining({ credentials: "include" }));
  });

  it("shows an unknown delivery as uncertain, never as a failed retry", () => {
    render(<ConversationThreadRetryView state="unknown" />);
    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText("Entrega sin confirmar")).toHaveAttribute("role", "status");
    expect(screen.getByText("Mensaje #9100: No pudimos confirmar si el mensaje fue entregado.")).toBeInTheDocument();
    expect(screen.getByText("Revisá el estado del mensaje antes de volver a enviarlo.")).toBeInTheDocument();
    expect(screen.queryByText(/entrega fallida/i)).not.toBeInTheDocument();
  });

  it("explains unavailable media and points at attaching it again", () => {
    render(<ConversationThreadRetryView state="media_unavailable" />);
    expect(retryButton()).not.toBeInTheDocument();
    expect(screen.getByText("Este archivo no está disponible.")).toHaveAttribute("role", "status");
    expect(screen.getByText("Mensaje #9100: El archivo original ya no está disponible.")).toBeInTheDocument();
    expect(screen.getByText("Adjuntá el archivo nuevamente en el composer.")).toBeInTheDocument();
  });

  it("refreshes the blocked projection after a 409 conflict and reports a readable alert", async () => {
    const user = userEvent.setup();
    render(<ConversationThreadRetryOutcomeView outcome="conflict_409" />);
    await user.click(await screen.findByRole("button", { name: "Reintentar entrega #9100" }));
    const alert = (await screen.findByText("La entrega falló")).closest('[role="alert"]');
    expect(alert).toHaveTextContent("No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo.");
    expect(alert).not.toHaveTextContent("message_outcome_unknown");
    expect(await screen.findByText("Mensaje #9100: No pudimos confirmar si el mensaje fue entregado.")).toBeInTheDocument();
    expect(retryButton()).not.toBeInTheDocument();
  });

  it("refreshes the projection after a 422 rejection and keeps the thread usable", async () => {
    const user = userEvent.setup();
    render(<ConversationThreadRetryOutcomeView outcome="rejection_422" />);
    await user.click(await screen.findByRole("button", { name: "Reintentar entrega #9100" }));
    expect((await screen.findByText("La entrega falló")).closest('[role="alert"]'))
      .toHaveTextContent("La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada para volver a contactar al cliente.");
    expect(await screen.findByText("Mensaje #9100: La ventana de atención de 24 horas venció.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enviar plantilla" })).toBeEnabled();
    expect(retryButton()).not.toBeInTheDocument();
  });

  it("shows a generic legible error for a 502 and never echoes upstream details", async () => {
    const user = userEvent.setup();
    render(<ConversationThreadRetryOutcomeView outcome="server_error_502" />);
    const retry = await screen.findByRole("button", { name: "Reintentar entrega #9100" });
    await user.click(retry);
    const alert = (await screen.findByText("La entrega falló")).closest('[role="alert"]');
    expect(alert).toHaveTextContent("No pudimos entregar el mensaje.");
    expect(alert).not.toHaveTextContent("secret-123");
    expect(alert).not.toHaveTextContent("delivery_failed");
    expect(retryButton()).toBeEnabled();
  });
});
