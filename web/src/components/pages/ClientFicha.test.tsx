import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError, apiFetch, addClientNote, archiveCase, cancelAppointment, changeClientState, closeAppointment, deleteClientNote, postJson, resolveMemoryRelation, unarchiveCase, updateCaseAmount, updateCustomerProfile, updateCustomerConsent, archiveCustomer, unarchiveCustomer, createClientEquipment, updateClientEquipment, updateClientNote, listClientEquipment, confirmClientEquipment, linkClientEquipment, listLinkedEquipmentMentions, fetchClients, getConversation, previewClientMerge, mergeClient } from "../../api";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { ClientFicha } from "./ClientFicha";
import { ToastProvider } from "../primitives/Toast";
import type { ClientFichaResponse, ConversationThread, Memory } from "../../types";

vi.mock("../../api", async () => {
  const actual = await vi.importActual<typeof import("../../api")>("../../api");
  return { ...actual, apiFetch: vi.fn(), addClientNote: vi.fn(), archiveCase: vi.fn(), cancelAppointment: vi.fn(), changeClientState: vi.fn(), closeAppointment: vi.fn(), deleteClientNote: vi.fn(), postJson: vi.fn(), resolveMemoryRelation: vi.fn(), unarchiveCase: vi.fn(), updateCaseAmount: vi.fn(), updateCustomerProfile: vi.fn(), updateCustomerConsent: vi.fn(), archiveCustomer: vi.fn(), unarchiveCustomer: vi.fn(), createClientEquipment: vi.fn(), updateClientEquipment: vi.fn(), updateClientNote: vi.fn(), listClientEquipment: vi.fn(), confirmClientEquipment: vi.fn(), linkClientEquipment: vi.fn(), listLinkedEquipmentMentions: vi.fn(), fetchClients: vi.fn(), getConversation: vi.fn(), previewClientMerge: vi.fn(), mergeClient: vi.fn() };
});

// The Mensajes card loads the selected conversation thread through `getConversation`.
beforeEach(() => {
  vi.mocked(getConversation).mockResolvedValue({ conversation: ficha.history.conversations[0], messages: ficha.history.messages, messages_total: ficha.history.messages.length } as unknown as ConversationThread);
});

describe("ClientFicha equipment", () => {
  beforeEach(() => { vi.clearAllMocks(); vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] }); });

  const equipment = [
    { id: 11, customer_id: 7, equipment_type: "calefont", brand: "Bosch", model: "Therm 5600", age: "5 años", details: "Calefont Bosch, instalado hace cinco años", source_conversation_id: 4, identification_status: "confirmed" as const, merged_into_id: null, merged_by: null, created_at: null, updated_at: null },
    { id: 12, customer_id: 7, equipment_type: null, brand: null, model: null, age: null, details: "Tiene una caldera antigua", source_conversation_id: 5, identification_status: "unverified" as const, merged_into_id: null, merged_by: null, created_at: null, updated_at: null },
  ];

  it("renders equipment fields and a details-only row gracefully", async () => {
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const section = await screen.findByRole("region", { name: "Equipos" });
    expect(within(section).getByText("Calefont")).toBeInTheDocument();
    expect(within(section).getByText("Bosch · Therm 5600 · 5 años")).toBeInTheDocument();
    expect(within(section).getByText("Calefont Bosch, instalado hace cinco años")).toBeInTheDocument();
    expect(within(section).getByText("Tiene una caldera antigua")).toBeInTheDocument();
  });

  it("labels legacy equipment types by their canonical spelling", async () => {
    // Legacy rows and old captures store the accented or recased word instead of the
    // allowlist value, so the badge must normalize first and never render the raw string.
    const legacy = [
      { ...equipment[0], id: 21, equipment_type: "calefón", details: null },
      { ...equipment[0], id: 22, equipment_type: "Calefacción", details: null },
      { ...equipment[0], id: 23, equipment_type: "  Caldera ", details: null },
    ];
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: legacy });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const section = await screen.findByRole("region", { name: "Equipos" });
    expect(within(section).getByText("Calefont")).toBeInTheDocument();
    expect(within(section).getByText("Sistema de calefacción")).toBeInTheDocument();
    expect(within(section).getByText("Caldera")).toBeInTheDocument();
    expect(within(section).queryByText("calefón")).toBeNull();
    expect(within(section).queryByText("Calefacción")).toBeNull();
  });

  it("adds equipment from the dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(createClientEquipment).mockResolvedValue({ equipment: equipment[0] });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(await screen.findByRole("button", { name: "Agregar equipo" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Registra un equipo asociado al cliente.")).toBeInTheDocument();
    await user.clear(within(dialog).getByLabelText("Tipo de equipo"));
    await user.type(within(dialog).getByLabelText("Tipo de equipo"), "Calefont");
    await user.type(within(dialog).getByLabelText("Marca (opcional)"), "Bosch");
    await user.click(within(dialog).getByRole("button", { name: "Agregar equipo" }));

    expect(createClientEquipment).toHaveBeenCalledWith(7, { equipment_type: "Calefont", brand: "Bosch", model: null, age: null, details: null });
  });

  it("edits equipment through the dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(updateClientEquipment).mockResolvedValue({ equipment: equipment[0] });
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [equipment[0]] });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(await screen.findByRole("button", { name: "Acciones del equipo #11" }));
    await user.click(await screen.findByRole("menuitem", { name: "Editar equipo" }));
    const dialog = screen.getByRole("dialog");
    await user.clear(within(dialog).getByLabelText("Marca (opcional)"));
    await user.type(within(dialog).getByLabelText("Marca (opcional)"), "Bosch renovado");
    await user.click(within(dialog).getByRole("button", { name: "Guardar equipo" }));

    expect(updateClientEquipment).toHaveBeenCalledWith(7, 11, { equipment_type: "calefont", brand: "Bosch renovado", model: "Therm 5600", age: "5 años", details: "Calefont Bosch, instalado hace cinco años" });
  });

  it("keeps one primary row action and moves the rest into the row menu", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const section = await screen.findByRole("region", { name: "Equipos" });
    const pendingRow = section.querySelectorAll(".client-ficha__equipment-row")[1] as HTMLElement;
    const cluster = pendingRow.querySelector(".client-ficha__equipment-actions") as HTMLElement;
    // One visible action plus one overflow trigger — never a toolbar per row.
    expect(cluster.querySelectorAll("button")).toHaveLength(2);
    expect(cluster.querySelectorAll("button.btn")).toHaveLength(1);
    expect(within(cluster).getByRole("button", { name: "Confirmar identificación" })).toBeInTheDocument();
    expect(within(cluster).queryByRole("button", { name: "Editar equipo" })).not.toBeInTheDocument();

    await user.click(within(cluster).getByRole("button", { name: "Acciones del equipo #12" }));
    expect(await screen.findByRole("menuitem", { name: "Editar equipo" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Vincular mención" })).toBeInTheDocument();
  });

  it("bounds equipment to five rows and reveals every item on request", async () => {
    const user = userEvent.setup();
    const many = Array.from({ length: 22 }, (_, index) => ({
      ...equipment[0], id: index + 1, equipment_type: `equipo-${index + 1}`,
      identification_status: "confirmed" as const, merged_into_id: null, merged_by: null,
    }));
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: many });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const section = await screen.findByRole("region", { name: "Equipos" });
    expect(section.querySelectorAll(".client-ficha__equipment-row")).toHaveLength(5);
    expect(within(section).getByRole("button", { name: "Ver todos (22)" })).toBeInTheDocument();
    await user.click(within(section).getByRole("button", { name: "Ver todos (22)" }));
    expect(section.querySelectorAll(".client-ficha__equipment-row")).toHaveLength(22);
  });

  it("confirms a mention and links it only to a same-customer confirmed equipment", async () => {
    const user = userEvent.setup();
    const rows = [
      { ...equipment[0], identification_status: "confirmed" as const, merged_into_id: null, merged_by: null },
      { ...equipment[1], identification_status: "pending" as const, merged_into_id: null, merged_by: null },
      { ...equipment[1], id: 13, identification_status: "unverified" as const, merged_into_id: null, merged_by: null },
    ];
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: rows });
    vi.mocked(confirmClientEquipment).mockResolvedValue({ equipment: { ...rows[2], identification_status: "confirmed" as const } });
    vi.mocked(linkClientEquipment).mockResolvedValue({ equipment: { ...rows[1], merged_into_id: 11, merged_by: "oper" } });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const section = await screen.findByRole("region", { name: "Equipos" });
    expect(within(section).getByText("Pendiente de identificación")).toBeInTheDocument();
    expect(within(section).getByText("Sin verificar")).toBeInTheDocument();
    await user.click(within(section).getAllByRole("button", { name: "Confirmar identificación" })[0]);
    expect(confirmClientEquipment).toHaveBeenCalledWith(7, 12);
    // `Vincular mención` left the row for the menu: the row keeps one primary action (S7).
    await user.click(within(section).getByRole("button", { name: "Acciones del equipo #12" }));
    await user.click(await screen.findByRole("menuitem", { name: "Vincular mención" }));
    const dialog = screen.getByRole("dialog", { name: "Vincular mención" });
    expect(within(dialog).getByRole("option", { name: /Bosch/ })).toBeInTheDocument();
    expect(within(dialog).queryByRole("option", { name: /Tiene una caldera/ })).not.toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText("Equipo identificado"), "11");
    await user.click(within(dialog).getByRole("button", { name: "Vincular equipo" }));
    expect(linkClientEquipment).toHaveBeenCalledWith(7, 12, 11);
  });

  it("shows linked mention history with its source provenance", async () => {
    const linked = { ...equipment[1], id: 20, identification_status: "pending" as const, merged_into_id: 11, merged_by: "oper", created_at: "2026-11-01T12:00:00Z" };
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [{ ...equipment[0], identification_status: "confirmed" as const, merged_into_id: null, merged_by: null }] });
    vi.mocked(listLinkedEquipmentMentions).mockResolvedValue({ mentions: [linked] });
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const section = await screen.findByRole("region", { name: "Equipos" });
    await user.click(within(section).getByRole("button", { name: "Acciones del equipo #11" }));
    await user.click(await screen.findByRole("menuitem", { name: "Ver menciones vinculadas" }));
    expect(await within(section).findByText(/Conversación #5.*Vinculada por oper/)).toBeInTheDocument();
    expect(within(section).getByText("Tiene una caldera antigua")).toBeInTheDocument();
  });
});

const ficha: ClientFichaResponse = {
  customer: {
    id: 7,
    name: "Marcela Fuentes",
    phone_e164: "+56912345678",
    email: "marcela@example.com",
    comuna: "Ñuñoa",
    address: "Av. Italia 123",
    state: "contactado",
    allowed_transitions: ["pendiente", "agendado"],
    consent_status: true,
    consent_at: null,
    created_at: "2026-07-15T12:00:00Z",
  },
  history: {
    conversations: [{ id: 1, state: "human", summary: "Coordinar visita", created_at: "2026-07-15T12:00:00Z", closed_at: null }],
    cases: [
      { id: 2, conversation_id: 1, customer_id: 7, created_at: "2026-07-15T12:00:00Z", service: "Reparación", amount: null, priority: "alta", status: "open", summary: "Calefón", captured: { email: "marcela@example.com", tipo_equipo: "Calefón" }, emergency: true, responsible_id: 9, escalated_at: null, closed_at: null, acknowledged_at: null, ack_by: null, is_open: true },
      { id: 1, conversation_id: 1, customer_id: 7, created_at: "2026-07-14T12:00:00Z", service: "Gasfitería", amount: null, priority: "normal", status: "cerrado", summary: "Llave", emergency: false, responsible_id: null, escalated_at: null, closed_at: "2026-07-14T14:00:00Z", acknowledged_at: null, ack_by: null, is_open: false },
    ],
    messages: [{ id: 3, conversation_id: 1, direction: "inbound", msg_type: "text", text: "Necesito ayuda", media_url: null, created_at: "2026-07-15T12:00:00Z" }],
    messages_total: 12,
    appointments: [],
    appointments_total: 0,
    upcoming_appointments: [],
    conversations_total: 1,
  },
  users: [{ id: 9, username: "operador" }],
  notes: [{ id: 4, customer_id: 7, note: "Confirmar por WhatsApp", author: "operador", created_at: null }],
  memo: "Prefiere contacto por la tarde.",
  states: ["nuevo", "contactado", "pendiente", "agendado", "en_evaluacion", "finalizado", "cancelado", "postventa"],
};

const memories: Memory[] = [{
  id: 5,
  scope: "customer",
  entity_id: "7",
  tipo: "customer_memo",
  titulo: "Horario",
  contenido: "Prefiere contacto por la tarde.",
  topic_key: "customer_memo",
  pin: true,
  status: "active",
  created_at: null,
  updated_at: null,
}];

async function clickCustomerMenuItem(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole("button", { name: `Acciones para ${ficha.customer.name}` }));
  await user.click(await screen.findByRole("menuitem", { name: label }));
}

async function clickCaseMenuItem(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole("button", { name: "Acciones del caso" }));
  await user.click(await screen.findByRole("menuitem", { name: label }));
}

// The archived rows render twice (desktop table + mobile cards); scope to the desktop copy.
function archivedRowMenu(id: number) {
  return screen.getAllByRole("button", { name: `Acciones del caso #${id}` }).find((button) => button.closest(".table-card__desktop"))!;
}

// Visit rows also render twice (desktop table + mobile cards); scope to the desktop copy.
function desktopOnly<T extends HTMLElement>(elements: T[]): T[] {
  return elements.filter((element) => element.closest(".table-card__desktop"));
}

// The layout contract is CSS, so the test reads the page's own stylesheet rather than a mock.
const primitivesCss = readFileSync(resolve(process.cwd(), "src/components/primitives/primitives.css"), "utf-8");

describe("ClientFicha page grammar", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => vi.restoreAllMocks());

  it("uses page rhythm and customer context without reserving a shell inspector", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    expect(screen.getByRole("heading", { level: 1, name: "Marcela Fuentes" })).toBeInTheDocument();
    expect(screen.getAllByText(/Cliente desde/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Agendar visita" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ver conversación" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Resumen del cliente" })).toBeInTheDocument();
    expect(screen.getByRole("main").querySelector(".detail-region")).toBeInTheDocument();
    expect(screen.getByRole("main").querySelector(".detail-region__rail")).toBeInTheDocument();
    expect(screen.getByRole("main").querySelector(".detail-region__main")).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Inspector operacional" })).not.toBeInTheDocument();
  });

  it("retains operational cards, memory and note content, badges, and history tables", () => {
    const { container } = render(<ClientFicha data={ficha} memories={memories} />);

    expect(screen.queryByRole("heading", { name: "Memo del cliente" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Memoria del cliente" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Notas" })).toBeInTheDocument();
    expect(screen.getAllByText("Prefiere contacto por la tarde.")).toHaveLength(1);
    expect(screen.getByText("Confirmar por WhatsApp")).toBeInTheDocument();
    expect(screen.getAllByText("Contactado").length).toBeGreaterThan(0);
    expect(screen.queryByRole("heading", { name: "Casos anteriores" })).not.toBeInTheDocument();
    expect(screen.getByRole("tablist", { name: "Secciones de la ficha del cliente" })).toBeInTheDocument();
    expect(container.querySelector('ol[aria-label="Ciclo de vida de visitas"]')).toBeNull();
  });

  it("orders the two independent columns as the reference draws them", () => {
    const { container } = render(<ClientFicha data={ficha} memories={memories} />);

    const left = container.querySelector(".client-ficha__column--main") as HTMLElement;
    const right = container.querySelector(".client-ficha__column--side") as HTMLElement;
    expect(left).not.toBeNull();
    expect(right).not.toBeNull();

    // Left column, reference order: caso activo → memoria → notas → próximas visitas.
    expect(Array.from(left.querySelectorAll(":scope > .card")).map((card) => card.className)).toEqual([
      "card client-ficha__case-card",
      "card client-ficha__memory-card",
      "card client-ficha__notes-card",
      "card client-ficha__upcoming-card",
    ]);
    // Right column, reference order: datos del cliente → equipos → historial del cliente.
    const rightCards = Array.from(right.children).map((child) => (child.className ?? "").toString());
    expect(rightCards[0]).toContain("detail-region__rail");
    expect(rightCards[1]).toBe("client-ficha__equipment-slot");
    expect(right.querySelector(".client-ficha__data-card")).not.toBeNull();
    expect(right.querySelector(".client-ficha__equipment-card")).not.toBeNull();
    expect(right.querySelector(".client-ficha__history-entry")).not.toBeNull();

    // Each card lives in exactly one column, and the data card only in the right one.
    expect(left.querySelector(".client-ficha__data-card")).toBeNull();
    expect(right.querySelector(".client-ficha__case-card")).toBeNull();
  });

  it("never pins a summary card to a shared grid row", () => {
    const rules = [...primitivesCss.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => ({ selector, body }));
    const summaryLayout = rules.filter((rule) => !rule.selector.includes("--cases")
      && /\.detail-region|\.client-ficha__column|\.client-ficha__case-card|\.client-ficha__data-card|\.client-ficha__summary-column/.test(rule.selector));
    // The contract exists and pins nothing: pinning a card to a shared row is what produced the band
    // of dead space between `Datos del cliente` and `Memoria del cliente`.
    expect(summaryLayout.length).toBeGreaterThan(0);
    expect(summaryLayout.filter((rule) => /grid-row\s*:/.test(rule.body))).toEqual([]);
  });

  it("carries exactly one Editar control inside Datos del cliente", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    const card = document.querySelector(".client-ficha__data-card") as HTMLElement;
    expect(within(card).getAllByRole("button", { name: "Editar" })).toHaveLength(1);
    expect(within(card).getAllByRole("button", { name: /^Editar\b/ })).toHaveLength(1);
  });

  it("draws the case card as the reference does: eyebrow, sentence narrative, no client identity", () => {
    const structured = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2
          ? { ...row, summary: "Cliente: Marcela Fuentes. Motivo: Calefón no enciende desde ayer. Datos capturados: modelo antiguo. Clasificación del caso: urgente. Siguiente paso: coordinar visita." }
          : row),
      },
    };
    render(<ClientFicha data={structured} memories={memories} />);

    const card = document.querySelector(".client-ficha__case-card") as HTMLElement;
    expect(within(card).getByText("CASO ACTIVO")).toBeInTheDocument();
    expect(card.querySelector(".client-ficha__status-dot")).not.toBeNull();
    expect(within(card).getByText("#2")).toBeInTheDocument();
    expect(card.querySelectorAll(".menu__trigger--icon")).toHaveLength(1);
    // ONE sentence, taken from the motive.
    const narrative = card.querySelector(".client-ficha__case-narrative") as HTMLElement;
    expect(narrative.textContent).toBe("Calefón no enciende desde ayer");
    // The card never prints the client identity: that is `Datos del cliente`'s job.
    expect(card.textContent).not.toContain("Marcela Fuentes");
  });

  it("starts the case narrative like a sentence when the motive is lowercase", () => {
    const lowercase = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2
          ? { ...row, summary: "Motivo: el calefón no enciende desde ayer. Clasificación del caso: urgente." }
          : row),
      },
    };
    render(<ClientFicha data={lowercase} memories={memories} />);

    const narrative = document.querySelector(".client-ficha__case-narrative") as HTMLElement;
    expect(narrative.textContent).toBe("El calefón no enciende desde ayer");
  });

  it("keeps the emergency chip with the case state chips, not under the action footer", () => {
    const emergency = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, emergency: true, ack_by: null } : row),
      },
    };
    render(<ClientFicha data={emergency} memories={memories} />);

    const chips = document.querySelector(".client-ficha__case-badges") as HTMLElement;
    expect(within(chips).getByText("Emergencia sin reconocer")).toBeInTheDocument();
    const footer = document.querySelector(".client-ficha__case-footer") as HTMLElement;
    expect(footer.textContent).not.toContain("Emergencia");
  });

  // F2a (S5) stopped the summary contract from writing the identity at its origin; rows stored
  // before that still carry it, so the ficha must read both shapes the same way.
  it.each([
    ["pre-F2a", "Cliente: Marcela Fuentes (telefono +56911112222)\nConversacion 101, turno 3\nIntencion: Calefón no enciende desde ayer.\nClasificacion del caso: urgente\nSiguiente paso: coordinar visita"],
    ["current", "Conversacion 101, turno 3\nIntencion: Calefón no enciende desde ayer.\nClasificacion del caso: urgente\nSiguiente paso: coordinar visita"],
  ])("reads the %s summary shape as one motive sentence without the identity", (_shape, summary) => {
    const shaped = {
      ...ficha,
      history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, summary } : row) },
    };
    render(<ClientFicha data={shaped} memories={memories} />);

    expect(document.querySelector(".client-ficha__case-narrative")?.textContent).toBe("Calefón no enciende desde ayer");
    const card = document.querySelector(".client-ficha__case-card") as HTMLElement;
    expect(card.textContent).not.toContain("Marcela Fuentes");
    expect(card.textContent).not.toContain("+56911112222");
    // The extract segments the same fields in both shapes, and the identity never becomes a row.
    const extract = document.querySelector(".client-ficha__case-summary") as HTMLElement;
    expect(within(extract).queryByText("Cliente", { selector: "dt" })).not.toBeInTheDocument();
    expect(extract.textContent).not.toContain("Marcela Fuentes");
    expect(extract.textContent).not.toMatch(/intenci[oó]n\s*:/iu);
    expect(within(extract).getByText("Motivo", { selector: "dt" })).toBeInTheDocument();
  });

  it("renders active case facts and keeps it out of the archive", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={ficha} memories={memories} />);
    expect(screen.getByText("CASO ACTIVO")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Reparación" })).toBeInTheDocument();
    expect(screen.getByText("Emergencia sin reconocer")).toBeInTheDocument();
    expect(screen.getByText("operador", { selector: ".client-ficha__case-details strong" })).toBeInTheDocument();
    // The facts stay read-only until the owner asks for the inline editor (see "inline case editing").
    expect(within(document.querySelector(".client-ficha__case-details") as HTMLElement).queryByLabelText("Responsable")).not.toBeInTheDocument();
    await clickCaseMenuItem(user, "Editar caso");
    expect(screen.getByLabelText("Estado")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    expect(screen.queryByRole("heading", { name: "Caso activo" })).not.toBeInTheDocument();
    expect(document.querySelector(".client-ficha__case-panel")).toBeInTheDocument();
    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    expect(within(archive).queryByText("#2")).not.toBeInTheDocument();
    expect(within(archive).getAllByText("#1").length).toBeGreaterThan(0);
    expect(within(archive).getByText("Mostrando 1–1 de 1 casos anteriores")).toBeInTheDocument();
  });

  it("reveals archived cases and archives or restores closed cases", async () => {
    const user = userEvent.setup();
    const archived = { ...ficha.history.cases[1], id: 3, archived_at: "2026-07-15T12:00:00Z" };
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: [] };
      return { ...ficha, history: { ...ficha.history, cases: [...ficha.history.cases, archived] } };
    });
    vi.mocked(archiveCase).mockResolvedValue({ ok: true, case: ficha.history.cases[1] as never });
    vi.mocked(unarchiveCase).mockResolvedValue({ ok: true, case: ficha.history.cases[1] as never });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    await user.click(within(archive).getByRole("button", { name: "Ver archivados" }));
    expect(await within(archive).findAllByText("Archivado")).not.toHaveLength(0);
    expect(await within(archive).findAllByRole("button", { name: "Desarchivar" })).not.toHaveLength(0);
    await user.click(within(archive).getAllByRole("button", { name: "Archivar" })[0]);
    expect(archiveCase).toHaveBeenCalledWith(1);
    await user.click(within(archive).getAllByRole("button", { name: "Desarchivar" })[0]);
    expect(unarchiveCase).toHaveBeenCalledWith(3);
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  it("paginates previous cases across desktop and mobile and clamps after the case count changes", async () => {
    const user = userEvent.setup();
    const archivedCases = [...ficha.history.cases, ...Array.from({ length: 7 }, (_, index) => ({ ...ficha.history.cases[1], id: index + 10, service: `Caso ${index + 1}` }))];
    const manyCases = { ...ficha, history: { ...ficha.history, cases: archivedCases } };
    const { rerender } = render(<ClientFicha data={manyCases} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Casos" }));

    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    const desktopTable = archive.querySelector(".table-card__desktop tbody");
    const mobileCards = archive.querySelector(".table-cards--mobile");
    expect(desktopTable?.querySelectorAll("tr")).toHaveLength(5);
    expect(mobileCards?.querySelectorAll("li")).toHaveLength(5);
    expect(within(archive).getByText("Mostrando 1–5 de 8 casos anteriores")).toBeInTheDocument();

    await user.click(within(archive).getByRole("button", { name: "Página siguiente" }));
    expect(desktopTable?.querySelectorAll("tr")).toHaveLength(3);
    expect(mobileCards?.querySelectorAll("li")).toHaveLength(3);
    expect(within(archive).getByText("Mostrando 6–8 de 8 casos anteriores")).toBeInTheDocument();

    rerender(<ClientFicha data={ficha} memories={memories} />);
    expect(within(archive).queryByRole("navigation", { name: "Paginación de casos anteriores" })).not.toBeInTheDocument();
    expect(desktopTable?.querySelectorAll("tr")).toHaveLength(1);
    expect(mobileCards?.querySelectorAll("li")).toHaveLength(1);
    expect(within(archive).getByText("Mostrando 1–1 de 1 casos anteriores")).toBeInTheDocument();
  });

  it("keeps the captured extract behind a collapsed disclosure and conversation options plain", async () => {
    const withMarkdown = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, summary: '**Calefón** en revisión' } : row),
        conversations: [
          { ...ficha.history.conversations[0], id: 3, summary: '**Coordinar** visita' },
          ficha.history.conversations[0],
        ],
        conversations_total: 2,
      },
    };
    const user = userEvent.setup();
    render(<ClientFicha data={withMarkdown} memories={memories} />);

    // Nothing is lost: the captured extract is reachable, collapsed, under its own name (S2/S3).
    const disclosure = document.querySelector('.client-ficha__case-captured') as HTMLDetailsElement;
    expect(disclosure).not.toBeNull();
    expect(disclosure.open).toBe(false);
    expect(within(disclosure).getByText('Resumen y datos capturados de la conversación')).toBeInTheDocument();
    const summary = document.querySelector('.client-ficha__case-summary') as HTMLElement;
    // The prose keeps its markdown rendering; the captured block may repeat a value, so target the
    // emphasized text instead of relying on a document-wide unique match.
    expect(summary.querySelector('strong')).toHaveTextContent('Calefón');
    expect(summary.textContent).not.toContain('**');
    // The captured block is the difference view: equipment has no ficha counterpart, so it stays.
    expect(within(summary).getByText('Equipo', { selector: 'dt' })).toBeInTheDocument();
    expect(within(summary).getByText('Calefón', { selector: 'dd' })).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Conversaciones' }));
    expect(screen.getByRole('option', { name: '#3 · Atención humana · Coordinar visita' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /\*\*/ })).not.toBeInTheDocument();
  });

  it('shows the captured rows when the case has no summary, without a placeholder dash', () => {
    const withoutSummary = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, summary: null, captured: { name: 'Ana' } } : row),
      },
    };
    render(<ClientFicha data={withoutSummary} memories={memories} />);

    const summary = document.querySelector('.client-ficha__case-summary') as HTMLElement;
    // The captured name differs from the ficha's, so it is listed under its own label.
    expect(within(summary).getByText('Nombre', { selector: 'dt' })).toBeInTheDocument();
    expect(within(summary).getByText('Ana', { selector: 'dd' })).toBeInTheDocument();
    // The dash is the placeholder for "nothing to show"; beside real fields it would be noise.
    expect(summary.textContent).not.toContain('—');
    // Without prose the card says so in words instead of printing a dash.
    expect(document.querySelector('.client-ficha__case-narrative')?.textContent).toBe('Sin resumen de la conversación');
  });

  it("segments known fields in the case extract without printing the client again", () => {
    const structured = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, summary: "Cliente: Marcela. Motivo: Calefón no enciende. Datos capturados: modelo antiguo. Clasificación del caso: urgente. Siguiente paso: coordinar visita." } : row),
      },
    };
    render(<ClientFicha data={structured} memories={memories} />);

    const summary = document.querySelector(".client-ficha__case-summary") as HTMLElement;
    // The client identity belongs to `Datos del cliente`; the case card drops it from the extract.
    expect(within(summary).queryByText("Cliente", { selector: "dt" })).not.toBeInTheDocument();
    expect(within(summary).getByText("Motivo", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("Calefón no enciende")).toBeInTheDocument();
    expect(within(summary).getByText("Clasificación", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("coordinar visita")).toBeInTheDocument();
    // S2 — one sentence of narrative, drawn from the motive.
    expect(document.querySelector(".client-ficha__case-narrative")?.textContent).toBe("Calefón no enciende");
  });

  // S5 (F2b): `Datos capturados` is a difference against the ficha, never a copy of it. The case
  // payload carries no per-field capture timestamp — `captured` is a flat `{field: text}` map — so a
  // row names the conversation it came from instead of inventing a date.
  const capturedDifference: ClientFichaResponse = {
    ...ficha,
    history: {
      ...ficha.history,
      cases: ficha.history.cases.map((row) => row.id === 2 ? {
        ...row,
        summary: "Motivo: Calefón no enciende.",
        captured: {
          name: "Marcela Fuentes Rojas",
          email: "marcela@example.com",
          comuna: "Ñuñoa",
          address: "Av. Italia 123",
          phone: "+569 8765 4321",
          equipment: "Calefón",
          failure: "No enciende",
        },
      } : row),
    },
  };

  it("does not repeat a captured value the ficha already holds", () => {
    const withCaptured = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, summary: "Datos capturados: texto previo." } : row),
      },
    };
    render(<ClientFicha data={withCaptured} memories={memories} />);

    const summary = document.querySelector(".client-ficha__case-summary") as HTMLElement;
    // The captured e-mail is byte-identical to `Datos del cliente`'s, so listing it again is the
    // three-fold duplication S5 removes.
    expect(within(summary).queryByText("Correo", { selector: "dt" })).toBeNull();
    expect(summary.textContent).not.toContain("marcela@example.com");
    // Equipment has no counterpart on the ficha: it is a fact, not a duplicate, and stays visible.
    expect(within(summary).getByText("Equipo", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("Calefón", { selector: "dd" })).toBeInTheDocument();
  });

  it("lists only the captured values that differ, with their origin and the update action", () => {
    render(<ClientFicha customerId={7} data={capturedDifference} memories={memories} />);

    const body = document.querySelector(".client-ficha__case-summary") as HTMLElement;
    // Differs from the ficha → shown, with the value the ficha holds today beside it.
    expect(within(body).getByText("Nombre", { selector: "dt" })).toBeInTheDocument();
    expect(within(body).getByText("Marcela Fuentes Rojas", { selector: "dd" })).toBeInTheDocument();
    expect(within(body).getByText("Ficha: Marcela Fuentes · Conversación #1")).toBeInTheDocument();
    // Identical → never listed: name, e-mail, comuna and address are the same on both sides except
    // the name, so only the name survives.
    for (const label of ["Correo", "Comuna", "Dirección"]) {
      expect(within(body).queryByText(label, { selector: "dt" })).toBeNull();
    }
    expect(body.textContent).not.toContain("marcela@example.com");
    expect(body.textContent).not.toContain("Av. Italia 123");
    expect(body.textContent).not.toContain("Ñuñoa");
    // A different phone is a difference like any other.
    expect(within(body).getByText("Teléfono", { selector: "dt" })).toBeInTheDocument();
    expect(within(body).getByText("+569 8765 4321", { selector: "dd" })).toBeInTheDocument();
    // ...but the client PATCH does not take the phone, so the block says where it is changed.
    expect(within(body).getByText("El teléfono se actualiza desde la identidad del cliente.")).toBeInTheDocument();
    // Equipment and problem have no ficha counterpart and are always listed, with their origin.
    expect(within(body).getByText("Equipo", { selector: "dt" })).toBeInTheDocument();
    expect(within(body).getByText("Problema", { selector: "dt" })).toBeInTheDocument();
    expect(within(body).getAllByText("Conversación #1", { selector: "div" })).toHaveLength(2);
    expect(within(body).getByRole("button", { name: "Actualizar ficha" })).toBeInTheDocument();
  });

  it("writes only the differing contact fields through the client PATCH and refreshes the ficha", async () => {
    const user = userEvent.setup();
    let finish: (value: Awaited<ReturnType<typeof updateCustomerProfile>>) => void = () => undefined;
    vi.mocked(updateCustomerProfile).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : capturedDifference);
    render(<ToastProvider><ClientFicha customerId={7} data={capturedDifference} memories={memories} /></ToastProvider>);

    await user.click(screen.getByRole("button", { name: "Actualizar ficha" }));

    // Exactly the difference: the identical e-mail, comuna and address never travel, and neither
    // does the phone, which this endpoint does not accept.
    expect(updateCustomerProfile).toHaveBeenCalledTimes(1);
    expect(updateCustomerProfile).toHaveBeenCalledWith(7, { name: "Marcela Fuentes Rojas" });
    // Pending state, and the action cannot be fired twice while it saves.
    expect(screen.getByRole("button", { name: "Actualizando…" })).toBeDisabled();

    finish({ customer: ficha.customer });
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
    expect(await screen.findByText("Ficha actualizada", { selector: ".toast__message" })).toBeInTheDocument();
  });

  it("keeps the differing values on screen when the update fails", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCustomerProfile).mockRejectedValue(new ApiError(500, "private"));
    render(<ClientFicha customerId={7} data={capturedDifference} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Actualizar ficha" }));

    const body = document.querySelector(".client-ficha__case-summary") as HTMLElement;
    expect(await within(body).findByRole("alert")).toHaveTextContent("No pudimos guardar la identidad");
    // Nothing is lost: the captured value stays on screen, ready to be sent again.
    expect(within(body).getByText("Marcela Fuentes Rojas", { selector: "dd" })).toBeInTheDocument();
    expect(within(body).getByRole("button", { name: "Actualizar ficha" })).toBeEnabled();
  });

  it("never prints the stored summary's client identity in the conversations and messages tabs", async () => {
    const user = userEvent.setup();
    const legacy = {
      ...ficha,
      history: {
        ...ficha.history,
        conversations: [{ ...ficha.history.conversations[0], summary: "Cliente: Marcela Fuentes (telefono +56912345678)\nMotivo: Calefón no enciende." }, { ...ficha.history.conversations[0], id: 2, summary: "Cliente: Marcela Fuentes (telefono +56912345678)\nMotivo: Fuga de agua." }],
        conversations_total: 2,
      },
    };
    render(<ClientFicha customerId={7} data={legacy} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    const cards = document.querySelector(".client-ficha__conversation-cards") as HTMLElement;
    expect(cards.textContent).toContain("Calefón no enciende");
    expect(cards.textContent).not.toContain("Marcela Fuentes");
    expect(cards.textContent).not.toContain("+56912345678");
    // The message-thread selector prints the same summary; the identity never reaches it either.
    const selector = screen.getByLabelText("Conversación");
    expect(selector.textContent).not.toContain("Marcela Fuentes");
    expect(selector.textContent).not.toContain("+56912345678");
  });

  it("keeps the full summary text when it does not start with a known marker", () => {
    const withPreamble = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, summary: "Nota libre sin formato. Cliente: Marcela. Motivo: Calefón no enciende." } : row),
      },
    };
    render(<ClientFicha data={withPreamble} memories={memories} />);

    const summary = document.querySelector(".client-ficha__case-summary") as HTMLElement;
    expect(within(summary).queryByText("Cliente", { selector: "dt" })).not.toBeInTheDocument();
    expect(within(summary).getByText(/Nota libre sin formato/)).toBeInTheDocument();
  });

  it("renders a nullable CLP case amount and saves it through the existing update API", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: 200000, customer: ficha.customer } });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    const withAmount = { ...ficha, history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, amount: 125000 } : row) } };
    render(<ClientFicha customerId={7} data={withAmount} memories={memories} />);

    expect(screen.getAllByText(/125\.000/).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    expect(within(screen.getByRole("region", { name: "Casos anteriores" })).getAllByText("Sin registrar").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("tab", { name: "Resumen" }));
    await clickCaseMenuItem(user, "Definir monto");
    const dialog = screen.getByRole("dialog");
    await user.clear(within(dialog).getByLabelText("Monto del servicio"));
    await user.type(within(dialog).getByLabelText("Monto del servicio"), "200000");
    await user.click(within(dialog).getByRole("button", { name: "Guardar monto" }));

    expect(updateCaseAmount).toHaveBeenCalledWith(2, 200000);
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
  });

  it("rejects a negative case amount before calling the API", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCaseMenuItem(user, "Definir monto");
    const dialog = screen.getByRole("dialog");
    const input = within(dialog).getByLabelText("Monto del servicio");
    // fireEvent bypasses native constraint validation, mirroring the advisory's
    // "submitted outside the HTML form UI" case for a `type="number"` field.
    // A malformed/non-finite value is not representable here: the number input
    // sanitizes it to "" (the documented "clear" input), so there is no NaN path.
    fireEvent.change(input, { target: { value: "-1" } });
    fireEvent.submit(input.closest("form")!);

    expect(updateCaseAmount).not.toHaveBeenCalled();
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Ingresa un monto CLP válido y no negativo");
  });

  it("updates and acknowledges an active case, then refetches the ficha", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCaseMenuItem(user, "Editar caso");
    await user.selectOptions(screen.getByLabelText("Estado"), "cerrado");
    await user.selectOptions(screen.getByLabelText("Responsable"), "");
    await user.click(screen.getByRole("button", { name: "Guardar cambios" }));
    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { status: "cerrado", responsible_id: null });
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    await clickCaseMenuItem(user, "Editar caso");
    await user.click(screen.getByRole("button", { name: "Reconocer" }));
    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/ack");
  });

  it("starts an active case evaluation once and refreshes the ficha", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Iniciar evaluación" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/evaluation", {});
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
  });

  it("shows the server's active-work reason when manual customer closure is rejected", async () => {
    const user = userEvent.setup();
    const reason = "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver.";
    vi.mocked(changeClientState).mockRejectedValue(new ApiError(400, reason));
    render(<ClientFicha customerId={7} data={{ ...ficha, customer: { ...ficha.customer, allowed_transitions: ["pendiente", "finalizado"] } }} memories={memories} />);

    await clickCustomerMenuItem(user, "Cambiar estado");
    await user.click(screen.getByRole("radio", { name: "Finalizado" }));
    await user.click(screen.getByRole("button", { name: "Guardar estado" }));

    expect(await screen.findByText(reason)).toBeInTheDocument();
    expect(changeClientState).toHaveBeenCalledWith(7, "finalizado");
  });

  it("edits an archived case from its row menu on the Casos tab", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Casos" }));
    await user.click(archivedRowMenu(1));
    await user.click(await screen.findByRole("menuitem", { name: "Editar caso" }));

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("#1 · Gasfitería")).toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText("Estado"), "cerrado");
    await user.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/1/update", { status: "cerrado", responsible_id: null });
  });

  it("defines the amount of an archived case from its row menu on the Casos tab", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[1], amount: 90000, customer: ficha.customer } });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Casos" }));
    await user.click(archivedRowMenu(1));
    await user.click(await screen.findByRole("menuitem", { name: "Definir monto" }));

    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Monto del servicio"), "90000");
    await user.click(within(dialog).getByRole("button", { name: "Guardar monto" }));

    expect(updateCaseAmount).toHaveBeenCalledWith(1, 90000);
  });

  it("renders an archived case with a null priority without crashing", async () => {
    const user = userEvent.setup();
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    const withoutPriority: ClientFichaResponse = {
      ...ficha,
      history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 1 ? { ...row, priority: null as unknown as string } : row) },
    };
    render(<ClientFicha customerId={7} data={withoutPriority} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Casos" }));

    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    expect(within(archive).getByText("—")).toBeInTheDocument();
  });

  it("shows local feedback when a case update fails", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockRejectedValue(new ApiError(500, "private error"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCaseMenuItem(user, "Editar caso");
    await user.click(screen.getByRole("button", { name: "Guardar cambios" }));
    expect(await screen.findAllByRole("heading", { name: "No pudimos guardar el caso" })).toHaveLength(1);
  });

  it("posts state changes and notes, then refreshes ficha and memories", async () => {
    const user = userEvent.setup();
    vi.mocked(changeClientState).mockResolvedValue({ ok: true, state: "pendiente" });
    vi.mocked(addClientNote).mockResolvedValue({ ok: true, note: ficha.notes[0] });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ToastProvider><ClientFicha customerId={7} data={ficha} memories={memories} /></ToastProvider>);

    await clickCustomerMenuItem(user, "Cambiar estado");
    await user.click(screen.getByRole("radio", { name: "Pendiente" }));
    await user.click(screen.getByRole("button", { name: "Guardar estado" }));
    await user.click(screen.getByRole("button", { name: "⊕ Agregar nota" }));
    const noteDialog = screen.getByRole("dialog", { name: "Agregar nota" });
    await user.type(within(noteDialog).getByLabelText("Nota"), "Llamar mañana");
    await user.click(within(noteDialog).getByRole("button", { name: "Guardar nota" }));

    expect(changeClientState).toHaveBeenCalledWith(7, "pendiente");
    expect(addClientNote).toHaveBeenCalledWith(7, "Llamar mañana");
    expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10");
    expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7/memories");
    expect(await screen.findByText("Nota agregada", { selector: ".toast__message" })).toBeInTheDocument();
  });

  it("edits a customer note and refreshes the ficha", async () => {
    const user = userEvent.setup();
    vi.mocked(updateClientNote).mockResolvedValue({ ok: true, note: { ...ficha.notes[0], note: "Nueva nota" } });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Acciones de nota" }));
    await user.click(await screen.findByRole("menuitem", { name: "Editar" }));
    const dialog = screen.getByRole("dialog", { name: "Editar nota" });
    await user.clear(within(dialog).getByLabelText("Nota"));
    await user.type(within(dialog).getByLabelText("Nota"), "Nueva nota");
    await user.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));

    expect(updateClientNote).toHaveBeenCalledWith(7, 4, "Nueva nota");
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
  });

  it("confirms deletion of a customer note", async () => {
    const user = userEvent.setup();
    vi.mocked(deleteClientNote).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Acciones de nota" }));
    await user.click(await screen.findByRole("menuitem", { name: "Eliminar" }));
    const dialog = screen.getByRole("dialog", { name: "Eliminar nota" });
    expect(within(dialog).getByText("Esta acción no se puede deshacer.")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Eliminar nota" }));

    expect(deleteClientNote).toHaveBeenCalledWith(7, 4);
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
  });

  it("renders the ficha allowed transitions as selectable radio cards and hides save for terminal states", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Cambiar estado");
    const group = screen.getByRole("radiogroup", { name: "Nuevo estado" });
    expect(within(group).getAllByRole("radio")).toHaveLength(2);
    expect(within(group).getByRole("radio", { name: "Pendiente" })).toHaveAttribute("aria-checked", "true");
    await user.click(within(group).getByRole("radio", { name: "Agendado" }));
    expect(within(group).getByRole("radio", { name: "Agendado" })).toHaveAttribute("aria-checked", "true");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancelar" }));

    rerender(<ClientFicha customerId={7} data={{ ...ficha, customer: { ...ficha.customer, state: "cancelado", allowed_transitions: [] } }} memories={memories} />);
    await clickCustomerMenuItem(user, "Cambiar estado");
    const terminalDialog = screen.getByRole("dialog");
    expect(within(terminalDialog).queryByRole("radio")).not.toBeInTheDocument();
    expect(within(terminalDialog).queryByRole("button", { name: "Guardar estado" })).not.toBeInTheDocument();
  });

  it("shows a pending relation and resolves it through the panel API", async () => {
    const user = userEvent.setup();
    const pending = {
      id: 12,
      memory_a: memories[0],
      memory_b: { ...memories[0], id: 6, titulo: "Mañana", contenido: "Prefiere contacto por la mañana." },
      relation: "conflicts" as const,
      confidence: 0.42,
      reason: "The judge is unsure which preference is current.",
      source: "judge",
      human_resolved_at: null,
      created_at: null,
    };
    let queue = true;
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: queue ? [pending] : [] };
      return ficha;
    });
    vi.mocked(resolveMemoryRelation).mockImplementation(async () => {
      queue = false;
      return { ok: true, relation: { ...pending, relation: "not_conflict" } };
    });

    render(<ClientFicha customerId={7} />);

    expect(await screen.findByText(/The judge is unsure/)).toBeInTheDocument();
    expect(screen.getByText("Prefiere contacto por la mañana.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "not_conflict" }));

    expect(resolveMemoryRelation).toHaveBeenCalledWith(7, 12, "not_conflict");
    await waitFor(() => expect(screen.queryByText(/The judge is unsure/)).not.toBeInTheDocument());
  });

  it("shows safe mutation errors and disables controls while saving", async () => {
    const user = userEvent.setup();
    let reject!: (error: unknown) => void;
    vi.mocked(changeClientState).mockReturnValue(new Promise((_, nextReject) => { reject = nextReject; }));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Cambiar estado");
    await user.click(screen.getByRole("radio", { name: "Pendiente" }));
    const save = screen.getByRole("button", { name: "Guardar estado" });
    await user.click(save);
    expect(save).toBeDisabled();
    reject(new ApiError(500, "database password leaked"));

    expect(await screen.findByRole("heading", { name: "No pudimos guardar el estado" })).toBeInTheDocument();
    expect(screen.getAllByRole("alert").every((alert) => !alert.textContent?.includes("database password leaked"))).toBe(true);
  });

  it("rejects an empty note before making the request", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "⊕ Agregar nota" }));
    await user.click(within(screen.getByRole("dialog", { name: "Agregar nota" })).getByRole("button", { name: "Guardar nota" }));

    expect(addClientNote).not.toHaveBeenCalled();
    expect(screen.getByText("La nota no puede estar vacía")).toBeInTheDocument();
  });
});

describe("ClientFicha customer controls", () => {
  beforeEach(() => vi.clearAllMocks());

  it("groups the customer summary into one rail card with a single Editar control and a named actions menu", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    // The rail holds exactly one card (`Datos del cliente`) and it is the only place with contact data.
    const rail = screen.getByRole("region", { name: "Resumen del cliente" });
    expect(rail.querySelectorAll(":scope > .card")).toHaveLength(1);
    expect(within(rail).getByRole("heading", { name: "Datos del cliente" })).toBeInTheDocument();
    expect(within(rail).queryByRole("heading", { name: "Identidad" })).not.toBeInTheDocument();
    expect(within(rail).queryByRole("heading", { name: "Estado" })).not.toBeInTheDocument();
    expect(within(rail).getByText("Teléfono", { selector: "dt" })).toBeInTheDocument();
    expect(within(rail).getByText("+56912345678", { selector: "dd" })).toBeInTheDocument();
    expect(within(rail).getAllByText("Contactado", { selector: ".badge" }).length).toBeGreaterThan(0);

    const actions = rail.querySelector(".client-ficha__customer-controls") as HTMLElement;
    expect(within(actions).queryByRole("button", { name: "Editar identidad" })).not.toBeInTheDocument();
    expect(actions.querySelectorAll(".menu__trigger--icon")).toHaveLength(1);
    expect(within(actions).getByRole("button", { name: "Acciones para Marcela Fuentes" })).toBeInTheDocument();
    expect(within(actions).getAllByRole("button").every((button) => !button.textContent?.includes("Marcela Fuentes"))).toBe(true);
    // S3 — one edit affordance in the header, not one per row.
    expect(within(actions).getAllByRole("button", { name: "Editar" })).toHaveLength(1);

    await user.click(within(actions).getByRole("button", { name: "Acciones para Marcela Fuentes" }));
    const menu = await screen.findByRole("menu");
    // Editing moved to the visible control; the menu keeps the multi-decision flows.
    expect(within(menu).queryByRole("menuitem", { name: "Editar" })).not.toBeInTheDocument();
    expect(within(menu).getByRole("menuitem", { name: "Cambiar consentimiento" })).toBeInTheDocument();
    expect(within(menu).getByRole("menuitem", { name: "Fusionar con otro cliente" })).toHaveClass("menu__item--danger");
    expect(within(menu).getByRole("menuitem", { name: "Archivar" })).toHaveClass("menu__item--danger");
  });

  it("edits profile fields in a dialog without allowing phone changes", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCustomerProfile).mockResolvedValue({ customer: ficha.customer });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ToastProvider><ClientFicha customerId={7} data={ficha} memories={memories} /></ToastProvider>);

    await user.click(screen.getByRole("button", { name: "Editar" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByLabelText("Teléfono *")).toHaveAttribute("readonly");
    await user.clear(within(dialog).getByLabelText("Nombre"));
    await user.type(within(dialog).getByLabelText("Nombre"), "Marcela Rojas");
    await user.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));

    expect(updateCustomerProfile).toHaveBeenCalledWith(7, { name: "Marcela Rojas" });
    expect(await screen.findByText("Identidad guardada", { selector: ".toast__message" })).toBeInTheDocument();
  });

  it("shows a local message rather than silently dropping a blank changed field", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await user.click(screen.getByRole("button", { name: "Editar" }));
    const dialog = screen.getByRole("dialog");
    await user.clear(within(dialog).getByLabelText("Nombre"));
    await user.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));
    expect(updateCustomerProfile).not.toHaveBeenCalled();
    expect(within(dialog).getByRole("alert")).toHaveTextContent("No puedes dejar vacío un campo editado");
  });

  it("opens the consent dialog, saves the chosen value, and surfaces failures in the dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCustomerConsent).mockRejectedValue(new ApiError(500, "private"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Cambiar consentimiento");
    const dialog = screen.getByRole("dialog");
    expect(updateCustomerConsent).not.toHaveBeenCalled();
    const group = within(dialog).getByRole("radiogroup", { name: "Nuevo consentimiento" });
    expect(within(group).getByRole("radio", { name: /Sí El cliente acepta/ })).toHaveAttribute("aria-checked", "true");
    await user.click(within(group).getByRole("radio", { name: /No El cliente prefiere/ }));
    expect(within(group).getByRole("radio", { name: /No El cliente prefiere/ })).toHaveAttribute("aria-checked", "true");
    await user.click(within(dialog).getByRole("button", { name: "Guardar consentimiento" }));
    expect(updateCustomerConsent).toHaveBeenCalledWith(7, false);
    expect(await within(dialog).findByRole("heading", { name: "No pudimos guardar el consentimiento" })).toBeInTheDocument();
  });

  it("warns with loaded open-case and future-appointment counts before archiving", async () => {
    const user = userEvent.setup();
    const futureStart = new Date(Date.now() + 86_400_000).toISOString();
    const futureAppointment = { id: 44, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: futureStart, timezone: "UTC", starts_at: futureStart, ends_at: futureStart, duration_minutes: 60, status: "booked" };
    vi.mocked(archiveCustomer).mockResolvedValue({ customer: ficha.customer });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ToastProvider><ClientFicha customerId={7} data={{ ...ficha, history: { ...ficha.history, appointments: [futureAppointment], appointments_total: 1, upcoming_appointments: [futureAppointment] } }} memories={memories} /></ToastProvider>);
    await clickCustomerMenuItem(user, "Archivar");
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("caso abierto")).toBeInTheDocument();
    expect(within(dialog).getByText("visita futura")).toBeInTheDocument();
    expect(within(dialog).getByText("Información del cliente")).toBeInTheDocument();
    expect(within(dialog).getByText("Estos trabajos seguirán registrados.")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Archivar cliente" })).toHaveClass("btn--danger");
    await user.click(within(dialog).getByRole("button", { name: "Archivar cliente" }));
    expect(archiveCustomer).toHaveBeenCalledWith(7);
    expect(await screen.findByText("Cliente archivado", { selector: ".toast__message" })).toBeInTheDocument();
  });

  it("shows an archive failure once, with a readable label", async () => {
    const user = userEvent.setup();
    vi.mocked(archiveCustomer).mockRejectedValue(new ApiError(500, "private"));
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Archivar");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Archivar cliente" }));
    expect(await screen.findAllByRole("heading", { name: "No pudimos guardar el archivo" })).toHaveLength(1);
  });

  it("shows archived state and offers restore with visible failure feedback", async () => {
    const user = userEvent.setup();
    vi.mocked(unarchiveCustomer).mockRejectedValue(new ApiError(500, "private"));
    render(<ToastProvider><ClientFicha customerId={7} data={{ ...ficha, customer: { ...ficha.customer, archived_at: "2026-09-01T00:00:00Z" } }} memories={memories} /></ToastProvider>);
    expect(screen.getByText("Cliente archivado")).toBeInTheDocument();
    await clickCustomerMenuItem(user, "Restaurar");
    expect(unarchiveCustomer).toHaveBeenCalledWith(7);
    expect(await screen.findByText("No pudimos guardar el archivo", { selector: ".toast__message" })).toBeInTheDocument();
  });
});

describe("ClientFicha merge dialog", () => {
  beforeEach(() => vi.clearAllMocks());

  it("loads the selected pair preview and confirms the merge", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" }] });
    vi.mocked(previewClientMerge).mockResolvedValue({ survivor_id: 7, loser_id: 8, moved: { conversations: 2, cases: 1, customer_notes: 3, customer_equipment: 1, appointments: 0 }, memory_conflicts: 2, scalar_conflicts: ["name"] });
    vi.mocked(mergeClient).mockResolvedValue({ survivor: ficha.customer, moved: { conversations: 2, cases: 1, customer_notes: 3, customer_equipment: 1, appointments: 0 } });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByLabelText("Otro cliente"));
    await user.click(await within(dialog).findByRole("option"));
    expect(within(dialog).getByText("Revisa las fichas antes de confirmar.")).toBeInTheDocument();
    expect(within(dialog).getByText(/Vista previa: se moverán/)).toHaveTextContent("conversaciones: 2 · casos: 1 · notas: 3 · equipos: 1 · visitas: 0");
    expect(within(dialog).getByText(/2 conflictos de memoria/)).toBeInTheDocument();
    expect(within(dialog).getByText(/se conservan los datos del cliente superviviente en name/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Confirmar fusión" })).toHaveClass("btn--danger");
    await user.click(within(dialog).getByRole("button", { name: "Confirmar fusión" }));

    expect(previewClientMerge).toHaveBeenCalledWith(7, 8);
    expect(mergeClient).toHaveBeenCalledWith(7, 8);
  });

  it("search filters other clients by typed name or phone", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchClients).mockResolvedValue({ clients: [
      { ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" },
      { ...ficha.customer, id: 9, name: "Carla Díaz", phone_e164: "+56933333333" },
    ] });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Otro cliente"), "3333");

    expect(await within(dialog).findByRole("option", { name: /Carla Díaz/ })).toBeInTheDocument();
    expect(within(dialog).queryByRole("option", { name: /José Soto/ })).not.toBeInTheDocument();
  });

  it("reloads equipment after a survivor-side merge", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8 }] });
    vi.mocked(previewClientMerge).mockResolvedValue({ survivor_id: 7, loser_id: 8, moved: { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 1, appointments: 0 }, memory_conflicts: 0, scalar_conflicts: [] });
    vi.mocked(mergeClient).mockResolvedValue({ survivor: ficha.customer, moved: { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 1, appointments: 0 } });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await waitFor(() => expect(listClientEquipment).toHaveBeenCalledTimes(1));
    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByLabelText("Otro cliente"));
    await user.click(await within(dialog).findByRole("option"));
    await user.click(await within(dialog).findByRole("button", { name: "Confirmar fusión" }));

    await waitFor(() => expect(listClientEquipment).toHaveBeenCalledTimes(2));
  });

  it("loads the survivor ficha when the current client becomes the loser", async () => {
    const user = userEvent.setup();
    const survivor = { ...ficha.customer, id: 8, name: "José Soto" };
    vi.mocked(fetchClients).mockResolvedValue({ clients: [survivor] });
    vi.mocked(previewClientMerge).mockResolvedValue({ survivor_id: 8, loser_id: 7, moved: { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 0, appointments: 0 }, memory_conflicts: 0, scalar_conflicts: [] });
    vi.mocked(mergeClient).mockResolvedValue({ survivor, moved: { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 0, appointments: 0 } });
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: [] };
      return { ...ficha, customer: survivor };
    });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByLabelText("Otro cliente"));
    await user.click(await within(dialog).findByRole("option"));
    await user.click(await within(dialog).findByRole("button", { name: "Confirmar fusión" }));

    expect(await screen.findByRole("heading", { level: 1, name: "José Soto" })).toBeInTheDocument();
    expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/8?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10");
  });

  it("surfaces the backend guard detail in the merge dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8 }] });
    vi.mocked(previewClientMerge).mockRejectedValue(new ApiError(400, "cannot merge a customer tombstone"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByLabelText("Otro cliente"));
    await user.click(await within(dialog).findByRole("option"));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("cannot merge a customer tombstone");
    expect(within(dialog).getByRole("button", { name: "Confirmar fusión" })).toBeDisabled();
  });
});

describe("ClientFicha slice 2 — product register", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => vi.restoreAllMocks());

  // T10 — the panel primitives, not raw native controls.
  it("uses the panel primitives for its controls instead of raw elements", () => {
    const { container } = render(<ClientFicha data={ficha} memories={memories} />);

    expect(container.querySelector(".combobox__input")).toHaveClass("field__control");
    expect(container.querySelector("textarea")).toHaveClass("field__control");
    expect(container.querySelectorAll("button:not(.btn):not(.dialog__close):not(.menu__trigger):not(.tabs__tab):not(.client-ficha__history-entry)")).toHaveLength(0);
  });

  // T11 — no raw backend identifier on the surface.
  it("does not expose the raw memory type identifier", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    expect(screen.queryByText("customer_memo")).not.toBeInTheDocument();
  });

  // T12 — labelled identity facts instead of bare paragraphs.
  it("renders the identity facts as labelled values", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    const summary = screen.getByRole("region", { name: "Resumen del cliente" });
    expect(within(summary).getByText("Teléfono", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("+56912345678", { selector: "dd" })).toBeInTheDocument();
    expect(within(summary).getByText("Dirección", { selector: "dt" })).toBeInTheDocument();
    expect(within(summary).getByText("Dirección", { selector: "dt" }).parentElement).toHaveTextContent(/Av\. Italia 123\s*Ñuñoa/);
    expect(within(summary).getByText("Consentimiento", { selector: "dt" })).toBeInTheDocument();
  });

  // T13 — feedback at the locus of the action.
  it("shows save feedback beside the control that caused it, not in the page banner", async () => {
    const user = userEvent.setup();
    vi.mocked(changeClientState).mockResolvedValue({ ok: true, state: "pendiente" });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    const { container } = render(<ToastProvider><ClientFicha customerId={7} data={ficha} memories={memories} /></ToastProvider>);

    await clickCustomerMenuItem(user, "Cambiar estado");
    await user.click(screen.getByRole("radio", { name: "Pendiente" }));
    await user.click(screen.getByRole("button", { name: "Guardar estado" }));

    expect(container.querySelector(".client-ficha__state-control")).toBeNull();
    expect(await screen.findByText("Estado guardado", { selector: ".toast__message" })).toBeInTheDocument();
    expect(container.querySelector(".page-frame__banner")?.textContent ?? "").not.toContain("Estado guardado");
  });

  // T14 — history decomposed into named regions with Chilean-locale dates.
  it("moves existing history content into its matching tabs", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={ficha} memories={memories} />);
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Resumen", "Casos", "Visitas", "Conversaciones"]);
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    expect(screen.getByRole("heading", { name: "Casos anteriores" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Datos del cliente" })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    expect(screen.getByRole("heading", { name: "Próximas visitas" })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    expect(screen.getByRole("heading", { name: /Mensajes de la conversación/ })).toBeInTheDocument();
  });

  it("opens one combined history dialog from the summary history entry", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: /Historial del cliente/ }));
    const dialog = screen.getByRole("dialog", { name: "Historial del cliente" });
    expect(within(dialog).getByRole("heading", { name: "Casos anteriores" })).toBeInTheDocument();
    expect(within(dialog).getByRole("heading", { name: "Visitas" })).toBeInTheDocument();
    expect(within(dialog).getByRole("heading", { name: "Conversaciones" })).toBeInTheDocument();
    expect(within(dialog).getByText("Gasfitería")).toBeInTheDocument();
    expect(within(dialog).getByText("Coordinar visita")).toBeInTheDocument();
  });

  it("loads the newest visit page and requests page two when history pagination advances", async () => {
    const user = userEvent.setup();
    const visits = Array.from({ length: 11 }, (_, index) => ({ id: 100 - index, service: `Visita ${100 - index}`, customer_id: 7, case_id: 2, technician_id: 9, local_start: `2026-07-${String(15 - index).padStart(2, "0")}T12:00:00Z`, timezone: "UTC", starts_at: `2026-07-${String(15 - index).padStart(2, "0")}T12:00:00Z`, ends_at: `2026-07-${String(15 - index).padStart(2, "0")}T13:00:00Z`, duration_minutes: 60, status: "cancelled" }));
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: [] };
      const page = Number(new URL(`http://localhost${path}`).searchParams.get("appointments_page"));
      return { ...ficha, history: { ...ficha.history, appointments: page === 1 ? visits.slice(0, 10) : visits.slice(10), appointments_total: 11 } };
    });
    render(<ClientFicha customerId={7} memories={memories} />);
    await user.click(await screen.findByRole("tab", { name: "Visitas" }));
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith(expect.stringContaining("appointments_page=1")));
    const desktopRows = () => desktopOnly(screen.getAllByRole("link", { name: /Visita/ })).map((link) => link.textContent);
    await waitFor(() => expect(desktopRows()).toEqual(visits.slice(0, 10).map((visit) => visit.service)));
    await user.click(screen.getByRole("button", { name: "Página siguiente" }));
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith(expect.stringContaining("appointments_page=2")));
    await waitFor(() => expect(desktopRows()).toEqual(["Visita 90"]));
    expect(apiFetch).toHaveBeenCalledWith(expect.stringContaining("appointments_page=1"));
  });

  it("defaults to the newest conversation, preserves its open action, and pages conversations", async () => {
    const user = userEvent.setup();
    const conversations = Array.from({ length: 11 }, (_, index) => ({ id: 50 - index, state: "human", summary: `Conversación ${50 - index}`, created_at: `2026-07-${String(15 - index).padStart(2, "0")}T12:00:00Z`, closed_at: null }));
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: [] };
      const page = Number(new URL(`http://localhost${path}`).searchParams.get("conversations_page"));
      const rows = page === 1 ? conversations.slice(0, 10) : conversations.slice(10);
      return { ...ficha, history: { ...ficha.history, conversations: rows, conversations_total: 11 } };
    });
    vi.mocked(getConversation).mockResolvedValue({ conversation: conversations[0], messages: [], messages_total: 0 } as unknown as ConversationThread);
    render(<ClientFicha customerId={7} memories={memories} />);
    await user.click(await screen.findByRole("tab", { name: "Conversaciones" }));
    await waitFor(() => expect(getConversation).toHaveBeenCalledWith(50, 10));
    const conversationRows = screen.getByRole("region", { name: "Conversaciones" }).querySelectorAll(".client-ficha__conversations-table tbody tr");
    expect(conversationRows).toHaveLength(10);
    expect(conversationRows[0]).toHaveTextContent("#50");
    expect(conversationRows[9]).toHaveTextContent("#41");
    expect(screen.getAllByRole("button", { name: "Abrir conversación" }).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "Página siguiente" }));
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith(expect.stringContaining("conversations_page=2")));
  });

  it("keeps history reads side-effect free", async () => {
    const user = userEvent.setup();
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} memories={memories} />);
    await user.click(await screen.findByRole("tab", { name: "Visitas" }));
    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    expect(postJson).not.toHaveBeenCalled();
    expect(updateCaseAmount).not.toHaveBeenCalled();
  });

  it("formats history dates in the Chilean locale instead of slicing the ISO string", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    // The raw ISO slice is gone; what remains is the `es-CL` day-month-year shape (e.g. "11 sep 2026").
    expect(screen.queryByText("2026-07-15")).not.toBeInTheDocument();
    expect(screen.getAllByText(/\d{1,2} [a-z]{3} \d{4}/i).length).toBeGreaterThan(0);
  });

  it("links each visit to its appointment detail and keeps calendar retry outside the link", async () => {
    const user = userEvent.setup();
    const visit = { id: 42, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: "2026-07-15T12:00:00Z", timezone: "UTC", starts_at: "2026-07-15T12:00:00Z", ends_at: "2026-07-15T13:00:00Z", duration_minutes: 60, status: "booked", calendar_error: "Proveedor no disponible" };
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, appointments: [visit], appointments_total: 1 } }} memories={memories} onRetryCalendar={vi.fn()} />);

    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    const link = desktopOnly(screen.getAllByRole("link", { name: /Reparación/ }))[0];
    expect(link).toHaveAttribute("href", "/panel/app/agenda/42");
    const retry = screen.getByRole("button", { name: "Reintentar calendario" });
    expect(retry.closest("a")).toBeNull();
    await user.click(retry);
    expect(apiFetch).toHaveBeenCalledWith("/panel/api/appointments/42/calendar/sync", { method: "POST" });
  });

  it("moves the reschedule action into the visit row menu", async () => {
    const user = userEvent.setup();
    const visit = { id: 42, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: "2099-07-15T12:00:00Z", timezone: "UTC", starts_at: "2099-07-15T12:00:00Z", ends_at: "2099-07-15T13:00:00Z", duration_minutes: 60, status: "booked" };
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, appointments: [visit], appointments_total: 1, upcoming_appointments: [visit] } }} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    expect(screen.queryByRole("button", { name: "Reprogramar" })).not.toBeInTheDocument();
    await user.click(desktopOnly(screen.getAllByRole("button", { name: "Acciones de la visita #42" }))[0]);
    expect(await screen.findByRole("menuitem", { name: "Reprogramar" })).toBeInTheDocument();
  });

  it("cancels an upcoming visit from the row menu with a reason", async () => {
    const user = userEvent.setup();
    vi.mocked(cancelAppointment).mockResolvedValue({ ok: true, appointment: {} });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    const visit = { id: 42, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: "2099-07-15T12:00:00Z", timezone: "UTC", starts_at: "2099-07-15T12:00:00Z", ends_at: "2099-07-15T13:00:00Z", duration_minutes: 60, status: "booked" };
    render(<ClientFicha customerId={7} data={{ ...ficha, history: { ...ficha.history, appointments: [visit], appointments_total: 1, upcoming_appointments: [visit] } }} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    await user.click(desktopOnly(screen.getAllByRole("button", { name: "Acciones de la visita #42" }))[0]);
    await user.click(await screen.findByRole("menuitem", { name: "Cancelar visita" }));
    const dialog = screen.getByRole("dialog", { name: "Cancelar visita" });
    await user.type(within(dialog).getByLabelText("Motivo de cancelación"), "Cliente avisó");
    await user.click(within(dialog).getByRole("button", { name: "Confirmar cancelación" }));

    expect(cancelAppointment).toHaveBeenCalledWith(42, "Cliente avisó");
  });

  it("closes an upcoming visit as a no-show from the row menu", async () => {
    const user = userEvent.setup();
    vi.mocked(closeAppointment).mockResolvedValue({ ok: true, appointment: {} });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    const visit = { id: 43, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: "2099-07-15T12:00:00Z", timezone: "UTC", starts_at: "2099-07-15T12:00:00Z", ends_at: "2099-07-15T13:00:00Z", duration_minutes: 60, status: "booked" };
    render(<ClientFicha customerId={7} data={{ ...ficha, history: { ...ficha.history, appointments: [visit], appointments_total: 1, upcoming_appointments: [visit] } }} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    await user.click(desktopOnly(screen.getAllByRole("button", { name: "Acciones de la visita #43" }))[0]);
    await user.click(await screen.findByRole("menuitem", { name: "Cerrar visita" }));
    const dialog = screen.getByRole("dialog", { name: "Cerrar visita" });
    await user.click(within(dialog).getByRole("radio", { name: /No completada/ }));
    await user.click(within(dialog).getByRole("button", { name: "Confirmar cierre" }));

    expect(closeAppointment).toHaveBeenCalledWith(43, "no_show");
  });

  // T15 — the layout decision: two regions with a summary rail.
  it("composes the ficha into tabbed content, with no conversation component", () => {
    const { container } = render(<ClientFicha data={ficha} memories={memories} />);

    expect(container.querySelector(".detail-region__rail")).not.toBeNull();
    expect(container.querySelector(".detail-region__main")).not.toBeNull();
    expect(container.querySelector(".ai-agent-grammar__bubble, .assistant-chat__conversation")).toBeNull();
  });

  // New requirement from the owner's review: the ficha had no way back.
  it("keeps history messages reachable from the conversations tab", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={ficha} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    expect(screen.getByRole("link", { name: "#1" })).toHaveAttribute("href", "/panel/app/conversations/1");
  });

  it("links each message to its conversation and never offers inline expansion", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={ficha} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    expect(screen.getByRole("link", { name: "#1" })).toHaveAttribute("href", "/panel/app/conversations/1");
    expect(screen.queryByRole("button", { name: /Ver todos/ })).not.toBeInTheDocument();
  });

  it("loads only the last ten messages of the selected conversation", async () => {
    const user = userEvent.setup();
    const allMessages = Array.from({ length: 12 }, (_, index) => ({
      ...ficha.history.messages[0], id: index + 1, text: `Mensaje ${index + 1}`,
    }));
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    vi.mocked(getConversation).mockResolvedValue({ conversation: ficha.history.conversations[0], messages: allMessages.slice(-10), messages_total: allMessages.length } as unknown as ConversationThread);

    render(<ClientFicha customerId={7} memories={memories} />);
    await user.click(await screen.findByRole("tab", { name: "Conversaciones" }));
    expect(getConversation).toHaveBeenCalledWith(1, 10);
    expect(screen.getAllByText("Mensaje 3").length).toBeGreaterThan(0);
    expect(screen.queryByText("Mensaje 2")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Ver todos/ })).not.toBeInTheDocument();
  });

  it("lets the owner pick the conversation when there is more than one", async () => {
    const user = userEvent.setup();
    const earlierConversation = { ...ficha.history.conversations[0], id: 2, state: "closed", summary: "Consulta anterior" };
    const earlierMessages = [{ ...ficha.history.messages[0], id: 9, conversation_id: 2, text: "Hola de nuevo" }];
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : { ...ficha, history: { ...ficha.history, conversations: [ficha.history.conversations[0], earlierConversation], conversations_total: 2 } });
    vi.mocked(getConversation).mockImplementation(async (id) => id === 2
      ? ({ conversation: earlierConversation, messages: earlierMessages, messages_total: 1 } as unknown as ConversationThread)
      : ({ conversation: ficha.history.conversations[0], messages: ficha.history.messages, messages_total: 1 } as unknown as ConversationThread));

    render(<ClientFicha customerId={7} memories={memories} />);
    await user.click(await screen.findByRole("tab", { name: "Conversaciones" }));
    expect((await screen.findAllByText("Necesito ayuda")).length).toBeGreaterThan(0);

    await user.selectOptions(screen.getByLabelText("Conversación"), "2");
    expect((await screen.findAllByText("Hola de nuevo")).length).toBeGreaterThan(0);
    expect(getConversation).toHaveBeenCalledWith(2, 10);
  });

  it("hides the disclosure control when ten or fewer messages exist", () => {
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, messages_total: 10 } }} memories={memories} />);

    expect(screen.queryByRole("button", { name: /Ver todos/ })).not.toBeInTheDocument();
  });

  it("renders the conversations and messages tables with the reference labels and chips", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={ficha} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));

    expect(screen.getAllByRole("columnheader", { name: "Conversación" }).length).toBeGreaterThan(0);
    expect(screen.getByRole("columnheader", { name: "Turno" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Mensajes de la conversación #1" })).toBeInTheDocument();
    expect(screen.getAllByText("Entrante").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Texto").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Turno 1 · Texto").length).toBeGreaterThan(0);
    expect(screen.getByText("Mostrando 1 mensaje")).toBeInTheDocument();
  });
});

  it("does not offer Iniciar evaluación once the case carries a start date", () => {
    const started: ClientFichaResponse = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) =>
          row.id === 2 ? { ...row, evaluation_started_at: "2026-07-15T13:00:00Z", evaluation_started_by: "operador" } : row),
      },
    };
    render(<ClientFicha customerId={7} data={started} memories={memories} />);

    expect(screen.queryByRole("button", { name: "Iniciar evaluación" })).not.toBeInTheDocument();
  });

describe("ClientFicha inline case editing", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => vi.restoreAllMocks());

  const twoUsers = { ...ficha, users: [{ id: 9, username: "operador" }, { id: 10, username: "tecnico" }] };
  const caseFacts = () => document.querySelector(".client-ficha__case-details") as HTMLElement;

  it("edits the responsible person inline and sends only that field", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : twoUsers);
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar responsable" }));
    await user.selectOptions(within(caseFacts()).getByLabelText("Responsable"), "10");
    await user.click(within(caseFacts()).getByRole("button", { name: "Guardar responsable" }));

    // Only the edited field travels: a stale status in this view can never overwrite the server's.
    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { responsible_id: 10 });
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10"));
    expect(screen.queryByRole("button", { name: "Guardar responsable" })).not.toBeInTheDocument();
  });

  it("clears the responsible person inline with null", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar responsable" }));
    await user.selectOptions(within(caseFacts()).getByLabelText("Responsable"), "");
    await user.click(within(caseFacts()).getByRole("button", { name: "Guardar responsable" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { responsible_id: null });
  });

  it("edits the amount inline through the existing amount API", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: 250000, customer: ficha.customer } });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar monto" }));
    await user.type(within(caseFacts()).getByLabelText("Monto del servicio"), "250000");
    await user.click(within(caseFacts()).getByRole("button", { name: "Guardar monto" }));

    expect(updateCaseAmount).toHaveBeenCalledWith(2, 250000);
  });

  it("rejects an out-of-range inline amount without calling the API", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar monto" }));
    const field = within(caseFacts()).getByLabelText("Monto del servicio");
    // fireEvent bypasses native constraint validation, mirroring a value submitted outside the number UI.
    fireEvent.change(field, { target: { value: "-1" } });
    await user.click(within(caseFacts()).getByRole("button", { name: "Guardar monto" }));

    expect(updateCaseAmount).not.toHaveBeenCalled();
    expect(within(caseFacts()).getByRole("alert")).toHaveTextContent("Ingresa un monto CLP válido y no negativo");
  });

  it("cancels an inline edit without calling the API", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar responsable" }));
    await user.click(within(caseFacts()).getByRole("button", { name: "Cancelar" }));

    expect(postJson).not.toHaveBeenCalled();
    expect(updateCaseAmount).not.toHaveBeenCalled();
    expect(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" })).toBeInTheDocument();
  });

  it("keeps the inline editor open with feedback when the save fails", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockRejectedValue(new ApiError(500, "private error"));
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar responsable" }));
    await user.selectOptions(within(caseFacts()).getByLabelText("Responsable"), "10");
    await user.click(within(caseFacts()).getByRole("button", { name: "Guardar responsable" }));

    expect(await within(caseFacts()).findByRole("heading", { name: "No pudimos guardar el caso" })).toBeInTheDocument();
    expect(within(caseFacts()).getByRole("button", { name: "Guardar responsable" })).toBeInTheDocument();
  });
});
