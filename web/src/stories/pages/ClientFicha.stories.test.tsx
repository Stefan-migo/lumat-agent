import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ClientFicha } from "../../components/pages/ClientFicha";
import { ClientFichaView, NoMemo, ClientFichaCalendarFailure, ClientFichaLoading, ClientFichaError, ClientFichaDenied, UnansweredEmergency, ArchivedClientFicha, LegacyMemo } from "./ClientFicha.stories";
import { clients } from "./_shared/mockData/clients";
import type { ClientFichaResponse } from "../../types";

const customer = clients[0];
const customerName = customer.name ?? "Cliente";
const fichaResponse: ClientFichaResponse = {
  customer,
  history: {
    conversations: [], cases: [], messages: [], messages_total: 0, appointments: [], appointments_total: 0, upcoming_appointments: [], conversations_total: 0,
  },
    notes: [],
  users: [],
  memo: "Acta de cierre de Marcela",
  states: ["nuevo", "contactado", "pendiente", "agendado", "en_evaluacion", "finalizado", "cancelado", "postventa"],
};
const failedCalendarAppointment = {
  id: 4,
  service: "Reparación de calefón",
  customer_id: customer.id,
  case_id: 8,
  technician_id: 3,
  local_start: "2027-07-15T09:00:00",
  timezone: "America/Santiago",
  starts_at: "2027-07-15T12:00:00Z",
  ends_at: "2027-07-15T13:00:00Z",
  duration_minutes: 60,
  status: "booked",
  calendar_status: "error",
  calendar_error: "Calendar provider unavailable.",
};
const memoriesResponse = {
  memories: [{
    id: 11,
    scope: "customer",
    entity_id: String(customer.id),
    tipo: "preference" as const,
    titulo: "Horario",
    contenido: "Prefiere contacto por la tarde.",
    topic_key: "contacto",
    pin: false,
    status: "active" as const,
    created_at: null,
    updated_at: null,
  }],
};

beforeEach(() => vi.restoreAllMocks());

describe("ClientFicha page", () => {
  it("renders the ficha sections and customer memories from the API", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => new Response(
      JSON.stringify(String(input).endsWith("/memories") ? memoriesResponse : fichaResponse),
      { status: 200 },
    ));

    render(<ClientFicha customerId={customer.id} />);
    expect(screen.getByRole("heading", { name: "Cargando ficha" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("heading", { level: 1, name: customerName })).toBeInTheDocument());
    expect(screen.queryByRole("heading", { name: "Memo del cliente" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Memoria del cliente" })).toBeInTheDocument();
    expect(screen.getByText("Prefiere contacto por la tarde.")).toBeInTheDocument();
    expect(screen.queryByText("Acta de cierre de Marcela")).not.toBeInTheDocument();
  });

  // Audit finding: a memo stored before F2a still carries the identity, and the card used to print it.
  it("drops the identity a legacy memo carries and keeps the report it holds", () => {
    render(<LegacyMemo />);

    const memo = document.querySelector(".client-memories__memo-text") as HTMLElement;
    expect(memo).not.toBeNull();
    expect(memo.textContent).not.toContain("Marcela Fuentes");
    expect(memo.textContent).not.toContain("1111 1111");
    expect(memo.textContent).toContain("revisar el calefon");
    expect(memo.textContent).toContain("gasfiteria");
    // An operational clause that opens with `Cliente:` is not identity and stays.
    expect(memo.textContent).toContain("prefiere contacto por la tarde");
    expect(memo.textContent).not.toContain("Conversacion 41");
  });

  it("renders the no-memo state without an error surface", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => new Response(
      JSON.stringify(String(input).endsWith("/memories") ? { memories: [] } : { ...fichaResponse, memo: "" }),
      { status: 200 },
    ));

    render(<ClientFicha customerId={customer.id} />);
    await waitFor(() => expect(screen.getByText("Sin memorias todavía")).toBeInTheDocument());
    expect(screen.queryByText("Todavía no hay memo para este cliente.")).not.toBeInTheDocument();
    expect(screen.getByText("Sin memorias todavía")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("preserves story wrappers for populated and no-memo variants", () => {
    render(<><ClientFichaView /><NoMemo /></>);
    expect(screen.getAllByRole("heading", { level: 1, name: "Marcela Fuentes" })).toHaveLength(2);
    expect(screen.queryByText("Todavía no hay memo para este cliente.")).not.toBeInTheDocument();
  });

  it("renders appointments and actionable integration failures", async () => {
    const user = userEvent.setup();
    const onRetryCalendar = vi.fn();
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 200 }));

    render(<ClientFicha data={{
      ...fichaResponse,
      history: { ...fichaResponse.history, appointments: [failedCalendarAppointment], appointments_total: 1, upcoming_appointments: [failedCalendarAppointment] },
    }} memories={[]} onRetryCalendar={onRetryCalendar} />);
    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    expect(screen.getByRole("heading", { name: "Próximas visitas" })).toBeInTheDocument();
    // The approved appointment label is "Reservada" (DS StatusBadge table).
    expect(screen.getAllByText("Reservada").length).toBeGreaterThan(0);
    expect(screen.getByRole("alert")).toContainElement(screen.getByRole("heading", { name: "No se pudo sincronizar el calendario" }));
    await user.click(screen.getByRole("button", { name: "Reintentar calendario" }));
    await waitFor(() => expect(onRetryCalendar).toHaveBeenCalledWith(4));
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/appointments/4/calendar/sync", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
    });
  });
});

describe("ClientFicha state matrix stories", () => {
  it("renders archived customers with an available restore action", async () => {
    const user = userEvent.setup();
    render(<ArchivedClientFicha />);
    expect(screen.getByText("Cliente archivado")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: `Acciones para ${customer.name}` }));
    expect(await screen.findByRole("menuitem", { name: "Restaurar" })).toBeInTheDocument();
  });

  it("renders the calendar-sync failure with its retry control", async () => {
    const user = userEvent.setup();
    render(<ClientFichaCalendarFailure />);

    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    expect(screen.getByRole("alert")).toHaveTextContent("No se pudo sincronizar el calendario");
    expect(screen.getByRole("button", { name: "Reintentar calendario" })).toBeInTheDocument();
  });

  it("shows acknowledge control for an unanswered emergency story", async () => {
    const user = userEvent.setup();
    render(<UnansweredEmergency />);
    expect(screen.getByText("Emergencia sin reconocer")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Acciones del caso" }));
    await user.click(await screen.findByRole("menuitem", { name: "Editar caso" }));
    expect(screen.getByRole("button", { name: "Reconocer" })).toBeInTheDocument();
  });

  it("renders the loading state without a payload and without a request", () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    render(<ClientFichaLoading />);

    expect(screen.getByRole("heading", { name: "Cargando ficha" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: customerName })).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("keeps the last payload readable under a failed read", () => {
    render(<ClientFichaError />);

    expect(screen.getByRole("alert")).toHaveTextContent("No pudimos cargar la ficha");
    expect(screen.getByRole("heading", { level: 1, name: customerName })).toBeInTheDocument();
  });

  it("renders the denied state", () => {
    render(<ClientFichaDenied />);

    expect(screen.getByRole("alert")).toHaveTextContent("No tienes permiso para ver este panel");
  });

  // T12 (S13) — the story fixture carries a real note timestamp, so the row's date line is proven
  // instead of assumed; it lives here because a component test may not import the stories module.
  it("renders the note date the story fixture carries under the author", async () => {
    render(<ClientFichaView />);

    const row = document.querySelector(".client-ficha__note-row") as HTMLElement;
    const author = row.querySelector("strong") as HTMLElement;
    const stamp = await waitFor(() => {
      const found = row.querySelector(".client-ficha__note-date") as HTMLElement | null;
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(author).toHaveTextContent("operador");
    expect(stamp.parentElement).toBe(author.parentElement);
    expect(stamp.textContent).toMatch(/\d{1,2}-\d{1,2}-\d{2,4}/);
  });

  it("composes the two regions and the shared data surfaces", () => {
    const { container } = render(<ClientFichaView />);

    expect(container.querySelector(".detail-region__rail")).not.toBeNull();
    expect(container.querySelector(".detail-region__main")).not.toBeNull();
    expect(container.querySelector('[role="tablist"]')).not.toBeNull();
    expect(container.querySelectorAll(".data-region").length).toBe(0);
  });
});
