import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { acknowledgeCase as acknowledgeEmergencyCase, ApiError, apiFetch, addClientNote, archiveCase, cancelAppointment, changeClientState, closeAppointment, deleteClientNote, postJson, resolveMemoryRelation, unarchiveCase, updateCaseAmount, updateCustomerProfile, updateCustomerConsent, archiveCustomer, unarchiveCustomer, createClientEquipment, updateClientEquipment, updateClientNote, listClientEquipment, confirmClientEquipment, linkClientEquipment, listLinkedEquipmentMentions, fetchClients, getConversation, getCustomerImpact, previewClientMerge, mergeClient } from "../../api";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { ClientFicha } from "./ClientFicha";
import { ToastProvider } from "../primitives/Toast";
import type { ClientFichaResponse, ConversationThread, ImpactCounts, Memory } from "../../types";

vi.mock("../../api", async () => {
  const actual = await vi.importActual<typeof import("../../api")>("../../api");
  return { ...actual, acknowledgeCase: vi.fn(), apiFetch: vi.fn(), addClientNote: vi.fn(), archiveCase: vi.fn(), cancelAppointment: vi.fn(), changeClientState: vi.fn(), closeAppointment: vi.fn(), deleteClientNote: vi.fn(), postJson: vi.fn(), resolveMemoryRelation: vi.fn(), unarchiveCase: vi.fn(), updateCaseAmount: vi.fn(), updateCustomerProfile: vi.fn(), updateCustomerConsent: vi.fn(), archiveCustomer: vi.fn(), unarchiveCustomer: vi.fn(), createClientEquipment: vi.fn(), updateClientEquipment: vi.fn(), updateClientNote: vi.fn(), listClientEquipment: vi.fn(), confirmClientEquipment: vi.fn(), linkClientEquipment: vi.fn(), listLinkedEquipmentMentions: vi.fn(), fetchClients: vi.fn(), getConversation: vi.fn(), getCustomerImpact: vi.fn(), previewClientMerge: vi.fn(), mergeClient: vi.fn() };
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

const otherFicha: ClientFichaResponse = {
  ...ficha,
  customer: { ...ficha.customer, id: 8, name: "José Soto" },
  history: {
    ...ficha.history,
    cases: [
      ...ficha.history.cases,
      { ...ficha.history.cases[0], id: 12, service: "Otro caso", is_open: true, closed_at: null },
    ],
  },
};

async function clickCustomerMenuItem(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole("button", { name: `Acciones para ${ficha.customer.name}` }));
  await user.click(await screen.findByRole("menuitem", { name: label }));
}

async function clickCustomerMenuItemFor(user: ReturnType<typeof userEvent.setup>, customerName: string, label: string) {
  await user.click(screen.getByRole("button", { name: `Acciones para ${customerName}` }));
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

/** Declarations of every rule whose selector list contains `selector`, in cascade order. */
function cssFor(selector: string): string {
  return [...primitivesCss.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selectors]) => selectors.split(",").some((one) => one.trim() === selector))
    .map(([, , body]) => body)
    .join(" ");
}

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

  // L14 — the three case facts sat at three different heights with their captions colliding, and the
  // emergency chip dropped to a second line. Each fact is now a caption plus ONE row of controls.
  it("captions the case facts and keeps their controls in one aligned row", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    const cluster = document.querySelector(".client-ficha__case-badges") as HTMLElement;
    const scales = Array.from(cluster.querySelectorAll(":scope > .client-ficha__case-scale")) as HTMLElement[];
    expect(scales).toHaveLength(2);
    // Caption first, then exactly one controls row: a fact never stacks its chips.
    for (const scale of scales) {
      expect(scale.children[0]).toHaveClass("client-ficha__scale-label");
      expect(scale.children[1]).toHaveClass("client-ficha__case-scale-controls");
    }

    const controls = scales.map((scale) => scale.querySelector(".client-ficha__case-scale-controls") as HTMLElement);
    // The emergency chip is a control of the case state, in the same row as `Abierto`.
    expect(within(controls[0]).getByText("Abierto", { selector: ".badge" })).toBeInTheDocument();
    expect(within(controls[0]).getByText("Emergencia sin reconocer", { selector: ".badge" })).toBeInTheDocument();
    expect(within(controls[1]).getByRole("button", { name: "Prioridad: Alta" })).toBeInTheDocument();

    // The facts start on the same edge, so the captions line up; the controls share height and baseline.
    expect(cssFor(".client-ficha__case-badges")).toMatch(/align-items:\s*flex-start/);
    expect(cssFor(".client-ficha__case-scale-controls")).toMatch(/display:\s*flex/);
    expect(cssFor(".client-ficha__case-scale-controls")).toMatch(/align-items:\s*center/);
    expect(cssFor(".client-ficha__case-scale-controls .badge")).toMatch(/min-height:\s*1\.75rem/);
  });

  // L14 — the priority is a chip-dropdown on the panel's menu grammar, never a native select.
  it("edits the priority from a chip trigger on the panel's menu grammar", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const cluster = document.querySelector(".client-ficha__case-badges") as HTMLElement;
    expect(within(cluster).queryByRole("combobox")).toBeNull();
    const chip = within(cluster).getByRole("button", { name: "Prioridad: Alta" });
    // The chip IS the shared menu trigger now (S14): the same badge presentation as the state
    // chip beside it, plus the menu affordance, with no local component in between.
    expect(chip).toHaveClass("badge", "menu__trigger--chip");
    expect(chip).toHaveAttribute("aria-haspopup", "menu");
    expect(chip).toHaveTextContent("Alta");
    // 28px chip inside a row of 28px chips, the documented exception to the 40px control floor.
    expect(cssFor(".menu__trigger--chip")).toMatch(/min-height:\s*1\.75rem/);

    await user.click(chip);
    // The menu surface is the panel's own, not a bespoke popover.
    await screen.findByRole("menuitem", { name: "Alta" });
    const menu = document.querySelector(".menu__content") as HTMLElement;
    expect(menu).not.toBeNull();
    expect(within(menu).getAllByRole("menuitem")).toHaveLength(4);
  });

  // L14 — the note keeps the panel's short date under the author, and an untimestamped note leaves
  // no stray glyph in its place.
  it("prints the note timestamp under the author with the panel's short date", () => {
    const noted = { ...ficha, notes: ficha.notes.map((entry) => ({ ...entry, created_at: "2026-09-11T14:30:00Z" })) };
    render(<ClientFicha data={noted} memories={memories} />);

    const row = document.querySelector(".client-ficha__note-row") as HTMLElement;
    const author = row.querySelector("strong") as HTMLElement;
    const stamp = row.querySelector(".client-ficha__note-date") as HTMLElement;
    expect(author).toHaveTextContent("operador");
    // One line for the author, the date on the line under it.
    expect(stamp.parentElement).toBe(author.parentElement);
    expect(stamp.textContent).toMatch(/\d{1,2}-\d{1,2}-\d{2,4}/);
  });

  it("renders no placeholder glyph in the note date slot when the note carries no timestamp", () => {
    render(<ClientFicha data={ficha} memories={memories} />);

    const row = document.querySelector(".client-ficha__note-row") as HTMLElement;
    expect(row.querySelector(".client-ficha__note-date")).toBeNull();
    expect(row.textContent).not.toContain("—");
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
    expect(within(archive).getByText("Mostrando 1 caso anterior")).toBeInTheDocument();
  });

  it("archives and restores closed cases from the previous-cases card", async () => {
    const user = userEvent.setup();
    const archived = { ...ficha.history.cases[1], id: 3, archived_at: "2026-07-15T12:00:00Z" };
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: [] };
      return { ...ficha, history: { ...ficha.history, cases: [...ficha.history.cases, archived] } };
    });
    vi.mocked(archiveCase).mockResolvedValue({ ok: true, case: ficha.history.cases[1] as never });
    vi.mocked(unarchiveCase).mockResolvedValue({ ok: true, case: ficha.history.cases[1] as never });
    render(<ClientFicha customerId={7} data={{ ...ficha, history: { ...ficha.history, cases: [...ficha.history.cases, archived] } }} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    // S10 — the reference lists archived previous cases directly, with no control that hides rows.
    expect(await within(archive).findAllByText("Archivado")).not.toHaveLength(0);
    // The row keeps ONE control: the archive action lives inside its menu, beside `Editar caso`.
    expect(within(archive).queryByRole("button", { name: "Archivar" })).not.toBeInTheDocument();
    await user.click(within(archive).getAllByRole("button", { name: "Acciones del caso #1" })[0]);
    await user.click(await screen.findByRole("menuitem", { name: "Archivar" }));
    expect(archiveCase).toHaveBeenCalledWith(1);
    await user.click(within(archive).getAllByRole("button", { name: "Acciones del caso #3" })[0]);
    await user.click(await screen.findByRole("menuitem", { name: "Desarchivar" }));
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
    expect(within(archive).getByText("Mostrando 1 caso anterior")).toBeInTheDocument();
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
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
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
    await user.click(screen.getByRole("button", { name: "Cambiar monto" }));
    const field = screen.getByLabelText("Monto del servicio");
    await user.clear(field);
    await user.type(field, "200000{Enter}");

    expect(updateCaseAmount).toHaveBeenCalledWith(2, 200000);
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  it("rejects a negative case amount before calling the API", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("button", { name: "Cambiar monto" }));
    const input = screen.getByLabelText("Monto del servicio");
    // fireEvent bypasses native constraint validation, mirroring the advisory's
    // "submitted outside the HTML form UI" case for a `type="number"` field.
    // A malformed/non-finite value is not representable here: the number input
    // sanitizes it to "" (the documented "clear" input), so there is no NaN path.
    fireEvent.change(input, { target: { value: "-1" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(updateCaseAmount).not.toHaveBeenCalled();
    expect(within(document.querySelector(".client-ficha__case-details") as HTMLElement).getByRole("alert")).toHaveTextContent("Ingresa un monto CLP válido y no negativo");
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
    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { status: "cerrado", responsible_id: null, request_id: expect.any(String) });
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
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
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  it("shows the server's active-work reason when manual customer closure is rejected", async () => {
    const user = userEvent.setup();
    const reason = "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver.";
    vi.mocked(changeClientState).mockRejectedValue(new ApiError(400, reason));
    render(<ClientFicha customerId={7} data={{ ...ficha, customer: { ...ficha.customer, allowed_transitions: ["pendiente", "finalizado"] } }} memories={memories} />);

    await user.selectOptions(within(document.querySelector(".client-ficha__data-card") as HTMLElement).getByLabelText("Estado del cliente"), "finalizado");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Confirmar cambio" }));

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

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/1/update", { status: "cerrado", responsible_id: null, request_id: expect.any(String) });
  });

  it("defines the amount of an archived case in its whole-record dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Casos" }));
    await user.click(archivedRowMenu(1));
    await user.click(await screen.findByRole("menuitem", { name: "Editar caso" }));

    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Monto del servicio (CLP)"), "90000");
    await user.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/1/update", { status: "cerrado", responsible_id: null, amount: 90000, request_id: expect.any(String) });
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

    await user.selectOptions(within(document.querySelector(".client-ficha__data-card") as HTMLElement).getByLabelText("Estado del cliente"), "pendiente");
    await user.click(screen.getByRole("button", { name: "⊕ Agregar nota" }));
    const noteDialog = screen.getByRole("dialog", { name: "Agregar nota" });
    await user.type(within(noteDialog).getByLabelText("Nota"), "Llamar mañana");
    await user.click(within(noteDialog).getByRole("button", { name: "Guardar nota" }));

    expect(changeClientState).toHaveBeenCalledWith(7, "pendiente");
    expect(addClientNote).toHaveBeenCalledWith(7, "Llamar mañana");
    expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true");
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
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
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
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  it("renders the ficha allowed transitions as an inline select and disables it for terminal states", () => {
    const dataCard = () => document.querySelector(".client-ficha__data-card") as HTMLElement;
    const { rerender } = render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const select = within(dataCard()).getByLabelText("Estado del cliente");
    // The current state plus the transitions the server allows, and nothing else.
    expect(Array.from((select as HTMLSelectElement).options).map((option) => option.value)).toEqual(["contactado", "pendiente", "agendado"]);
    expect(select).toHaveValue("contactado");

    rerender(<ClientFicha customerId={7} data={{ ...ficha, customer: { ...ficha.customer, state: "cancelado", allowed_transitions: [] } }} memories={memories} />);
    expect(within(dataCard()).getByLabelText("Estado del cliente")).toBeDisabled();
    expect(within(dataCard()).getByText("Este cliente no tiene transiciones de estado disponibles.")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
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

    const select = within(document.querySelector(".client-ficha__data-card") as HTMLElement).getByLabelText("Estado del cliente");
    await user.selectOptions(select, "pendiente");
    await waitFor(() => expect(select).toBeDisabled());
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
    expect(within(rail).getAllByText("+56912345678", { selector: "dd" }).length).toBeGreaterThan(0);
    expect(within(rail).getByLabelText("Estado del cliente")).toHaveValue("contactado");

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
    // S6 — state and consent edit in place, so the menu keeps only the multi-decision flows.
    expect(within(menu).queryByRole("menuitem", { name: "Cambiar consentimiento" })).not.toBeInTheDocument();
    expect(within(menu).queryByRole("menuitem", { name: "Cambiar estado" })).not.toBeInTheDocument();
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

  it("saves consent from the in-place two-state control and surfaces failures beside it", async () => {
    const user = userEvent.setup();
    const dataCard = () => document.querySelector(".client-ficha__data-card") as HTMLElement;
    vi.mocked(updateCustomerConsent).mockRejectedValue(new ApiError(500, "private"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const group = within(dataCard()).getByRole("radiogroup", { name: "Consentimiento" });
    expect(within(group).getByRole("radio", { name: "Sí" })).toHaveAttribute("aria-checked", "true");
    await user.click(within(group).getByRole("radio", { name: "No" }));

    // No dialog stands between the operator and the single field.
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(updateCustomerConsent).toHaveBeenCalledWith(7, false);
    expect(await within(dataCard()).findByRole("heading", { name: "No pudimos guardar el consentimiento" })).toBeInTheDocument();
  });

  it("warns with loaded open-case and future-appointment counts before archiving", async () => {
    const user = userEvent.setup();
    const futureStart = new Date(Date.now() + 86_400_000).toISOString();
    const futureAppointment = { id: 44, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: futureStart, timezone: "UTC", starts_at: futureStart, ends_at: futureStart, duration_minutes: 60, status: "booked" };
    vi.mocked(getCustomerImpact).mockResolvedValue({ open_cases: 1, future_visits: 1, active_conversations: 0, pending_commitments: 0, pending_notifications: 0, pending_automations: 0 });
    vi.mocked(archiveCustomer).mockResolvedValue({ customer: ficha.customer, impact: { open_cases: 1, future_visits: 1, active_conversations: 0, pending_commitments: 0, pending_notifications: 0, pending_automations: 0 } });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ToastProvider><ClientFicha customerId={7} data={{ ...ficha, history: { ...ficha.history, appointments: [futureAppointment], appointments_total: 1, upcoming_appointments: [futureAppointment] } }} memories={memories} /></ToastProvider>);
    await clickCustomerMenuItem(user, "Archivar");
    const dialog = screen.getByRole("dialog");
    expect(await within(dialog).findByText("caso abierto")).toBeInTheDocument();
    expect(within(dialog).getByText("visita futura")).toBeInTheDocument();
    expect(within(dialog).getByText("Información del cliente")).toBeInTheDocument();
    expect(within(dialog).getByText("Estos trabajos seguirán registrados.")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Archivar cliente" })).toHaveClass("btn--danger");
    await user.click(within(dialog).getByRole("button", { name: "Archivar cliente" }));
    expect(archiveCustomer).toHaveBeenCalledWith(7);
    expect(await screen.findByText("Cliente archivado", { selector: ".toast__message" })).toBeInTheDocument();
  });

  it("loads the shared impact before archiving and never blocks the confirmation", async () => {
    const user = userEvent.setup();
    const impact = { open_cases: 2, future_visits: 1, active_conversations: 3, pending_commitments: 4, pending_notifications: 5, pending_automations: 6 };
    vi.mocked(getCustomerImpact).mockResolvedValue(impact);
    vi.mocked(archiveCustomer).mockResolvedValue({ customer: ficha.customer, impact });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Archivar");
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(getCustomerImpact).toHaveBeenCalledWith(7));
    expect(await within(dialog).findByText("conversaciones activas")).toBeInTheDocument();
    expect(within(dialog).getByText("compromisos pendientes")).toBeInTheDocument();
    expect(within(dialog).getByText("notificaciones pendientes")).toBeInTheDocument();
    expect(within(dialog).getByText("automatizaciones pendientes")).toBeInTheDocument();
    const conversationStat = within(dialog).getByText("conversaciones activas").closest("div");
    expect(within(conversationStat as HTMLElement).getByText("3")).toBeInTheDocument();
    const confirm = within(dialog).getByRole("button", { name: "Archivar cliente" });
    expect(confirm).toBeEnabled();
    await user.click(confirm);
    expect(archiveCustomer).toHaveBeenCalledWith(7);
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

  it("closes the archive dialog and binds confirmation to the current customer after a customer switch", async () => {
    const user = userEvent.setup();
    let resolveOldImpact!: (value: ImpactCounts) => void;
    const oldImpact = new Promise<ImpactCounts>((resolve) => { resolveOldImpact = resolve; });
    const freshImpact: ImpactCounts = { open_cases: 4, future_visits: 5, active_conversations: 6, pending_commitments: 7, pending_notifications: 8, pending_automations: 3 };
    vi.mocked(getCustomerImpact).mockReturnValueOnce(oldImpact).mockResolvedValueOnce(freshImpact);
    vi.mocked(archiveCustomer).mockResolvedValue({ customer: otherFicha.customer, impact: freshImpact });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : otherFicha);
    const { rerender } = render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Archivar");
    expect(within(screen.getByRole("dialog")).getByText("caso abierto")).toBeInTheDocument();

    rerender(<ClientFicha customerId={8} data={otherFicha} memories={memories} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Archivar cliente" })).not.toBeInTheDocument();
    expect(archiveCustomer).not.toHaveBeenCalled();

    resolveOldImpact({ open_cases: 9, future_visits: 9, active_conversations: 9, pending_commitments: 9, pending_notifications: 9, pending_automations: 9 });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await clickCustomerMenuItemFor(user, "José Soto", "Archivar");
    const dialog = screen.getByRole("dialog");
    const openCasesStat = () => within(within(dialog).getByText("casos abiertos").closest("div") as HTMLElement);
    await waitFor(() => expect(openCasesStat().getByText("4")).toBeInTheDocument());
    expect(within(dialog).queryByText("9")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Archivar cliente" }));
    expect(archiveCustomer).toHaveBeenCalledWith(8);
    expect(archiveCustomer).not.toHaveBeenCalledWith(7);
  });

  it("keeps the archive dialog closed on a late impact and starts a fresh request on reopen", async () => {
    const user = userEvent.setup();
    const requests: Array<{ resolve: (value: ImpactCounts) => void }> = [];
    vi.mocked(getCustomerImpact).mockImplementation(() => new Promise<ImpactCounts>((resolve) => { requests.push({ resolve }); }));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Archivar");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancelar" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    requests[0].resolve({ open_cases: 9, future_visits: 9, active_conversations: 9, pending_commitments: 9, pending_notifications: 9, pending_automations: 9 });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await clickCustomerMenuItem(user, "Archivar");
    expect(getCustomerImpact).toHaveBeenCalledTimes(2);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("caso abierto")).toBeInTheDocument();
    expect(within(dialog).queryByText("9")).not.toBeInTheDocument();
    requests[1].resolve({ open_cases: 2, future_visits: 3, active_conversations: 4, pending_commitments: 5, pending_notifications: 6, pending_automations: 7 });
    const openCasesStat = () => within(within(dialog).getByText("casos abiertos").closest("div") as HTMLElement);
    await waitFor(() => expect(openCasesStat().getByText("2")).toBeInTheDocument());
  });

  it("keeps the newer impact when responses arrive out of order", async () => {
    const user = userEvent.setup();
    const requests: Array<{ resolve: (value: ImpactCounts) => void }> = [];
    vi.mocked(getCustomerImpact).mockImplementation(() => new Promise<ImpactCounts>((resolve) => { requests.push({ resolve }); }));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Archivar");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancelar" }));
    await clickCustomerMenuItem(user, "Archivar");
    const dialog = () => screen.getByRole("dialog");
    const openCasesStat = () => within(within(dialog()).getByText("casos abiertos").closest("div") as HTMLElement);

    requests[1].resolve({ open_cases: 2, future_visits: 3, active_conversations: 4, pending_commitments: 5, pending_notifications: 6, pending_automations: 7 });
    await waitFor(() => expect(openCasesStat().getByText("2")).toBeInTheDocument());

    requests[0].resolve({ open_cases: 9, future_visits: 9, active_conversations: 9, pending_commitments: 9, pending_notifications: 9, pending_automations: 9 });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(openCasesStat().getByText("2")).toBeInTheDocument();
    expect(within(dialog()).queryByText("9")).not.toBeInTheDocument();
  });

  it("falls back to the current customer local counts when an impact query fails", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    let rejectOldImpact!: (error: unknown) => void;
    const oldImpact = new Promise<ImpactCounts>((_, reject) => { rejectOldImpact = reject; });
    vi.mocked(getCustomerImpact).mockReturnValueOnce(oldImpact).mockRejectedValueOnce(new ApiError(500, "impact unavailable"));
    const { rerender } = render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    await clickCustomerMenuItem(user, "Archivar");

    rerender(<ClientFicha customerId={8} data={otherFicha} memories={memories} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    rejectOldImpact(new ApiError(500, "impact unavailable"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    await clickCustomerMenuItemFor(user, "José Soto", "Archivar");
    await waitFor(() => expect(getCustomerImpact).toHaveBeenCalledWith(8));
    await new Promise((resolve) => setTimeout(resolve, 0));
    const dialog = screen.getByRole("dialog");
    const openCasesStat = within(within(dialog).getByText("casos abiertos").closest("div") as HTMLElement);
    expect(openCasesStat.getByText("2")).toBeInTheDocument();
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
    expect(mergeClient).toHaveBeenCalledWith(7, 8, { request_id: expect.any(String) });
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
    expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/8?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true");
  });

  it("asks for new-cycle confirmation on merge, keeps the preview on cancel and resends with confirm_new_cycle", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" }] });
    const preview = { survivor_id: 7, loser_id: 8, moved: { conversations: 2, cases: 1, customer_notes: 3, customer_equipment: 1, appointments: 0 }, memory_conflicts: 2, scalar_conflicts: ["name"] };
    vi.mocked(previewClientMerge).mockResolvedValue(preview);
    vi.mocked(mergeClient)
      .mockRejectedValueOnce(new ApiError(409, "conflict", { code: "new_cycle_confirmation_required", message: "El cliente superviviente está finalizado y la fusión iniciará un nuevo ciclo de atención.", customer_state: "finalizado" }))
      .mockResolvedValueOnce({ survivor: ficha.customer, moved: preview.moved });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const mergeDialog = screen.getByRole("dialog", { name: "Fusionar clientes" });
    await user.click(within(mergeDialog).getByLabelText("Otro cliente"));
    await user.click(await within(mergeDialog).findByRole("option"));
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));

    const confirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(confirmation).toHaveTextContent("El cliente superviviente está finalizado y la fusión iniciará un nuevo ciclo de atención.");
    expect(mergeClient).toHaveBeenCalledWith(7, 8, { request_id: expect.any(String) });
    const firstRequestId = (vi.mocked(mergeClient).mock.calls[0][2] as { request_id: string }).request_id;
    expect(within(mergeDialog).getByText(/Vista previa: se moverán/)).toBeInTheDocument();
    await user.click(within(confirmation).getByRole("button", { name: "Cancelar" }));

    expect(screen.queryByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).not.toBeInTheDocument();
    expect(mergeDialog).toHaveTextContent("Vista previa: se moverán");
    expect(within(mergeDialog).getByLabelText("Otro cliente")).toHaveValue("José Soto · +56987654321");
    expect(mergeClient).toHaveBeenCalledTimes(1);

    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));
    await waitFor(() => expect(mergeClient).toHaveBeenCalledTimes(2));
    expect(vi.mocked(mergeClient).mock.calls[1]).toEqual([7, 8, { request_id: firstRequestId }]);
  });

  it("confirms the new-cycle merge with confirm_new_cycle on the retry", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" }] });
    const preview = { survivor_id: 8, loser_id: 7, moved: { conversations: 0, cases: 1, customer_notes: 0, customer_equipment: 0, appointments: 0 }, memory_conflicts: 0, scalar_conflicts: [] };
    vi.mocked(previewClientMerge).mockResolvedValue(preview);
    vi.mocked(mergeClient)
      .mockRejectedValueOnce(new ApiError(409, "conflict", { code: "new_cycle_confirmation_required", message: "La fusión iniciará un nuevo ciclo de atención.", customer_state: "cancelado" }))
      .mockResolvedValueOnce({ survivor: { ...ficha.customer, id: 8, name: "José Soto" }, moved: preview.moved });
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path.endsWith("/memories")) return { memories };
      if (path.endsWith("/pending")) return { relations: [] };
      return { ...ficha, customer: { ...ficha.customer, id: 8, name: "José Soto" } };
    });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const mergeDialog = screen.getByRole("dialog", { name: "Fusionar clientes" });
    await user.click(within(mergeDialog).getByLabelText("Otro cliente"));
    await user.click(await within(mergeDialog).findByRole("option"));
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));
    const confirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    await user.click(within(confirmation).getByRole("button", { name: "Iniciar nuevo ciclo y fusionar" }));

    await waitFor(() => expect(mergeClient).toHaveBeenCalledTimes(2));
    const firstCall = vi.mocked(mergeClient).mock.calls[0];
    expect(firstCall).toEqual([7, 8, { request_id: expect.any(String) }]);
    const requestIdValue = (firstCall[2] as { request_id: string }).request_id;
    expect(vi.mocked(mergeClient).mock.calls[1]).toEqual([7, 8, { confirm_new_cycle: true, request_id: requestIdValue }]);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Fusionar clientes" })).not.toBeInTheDocument());
  });

  it("rotates the merge request_id after 409 request_id_reused", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" }] });
    const moved = { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 0, appointments: 0 };
    vi.mocked(previewClientMerge).mockResolvedValue({ survivor_id: 7, loser_id: 8, moved, memory_conflicts: 0, scalar_conflicts: [] });
    vi.mocked(mergeClient)
      .mockRejectedValueOnce(new ApiError(409, "reused", { code: "request_id_reused", message: "La solicitud ya fue usada con otros datos." }))
      .mockResolvedValueOnce({ survivor: ficha.customer, moved });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const mergeDialog = screen.getByRole("dialog", { name: "Fusionar clientes" });
    await user.click(within(mergeDialog).getByLabelText("Otro cliente"));
    await user.click(await within(mergeDialog).findByRole("option"));
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));

    expect(await within(mergeDialog).findByRole("alert")).toHaveTextContent("La solicitud ya fue usada con otros datos");
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));
    await waitFor(() => expect(mergeClient).toHaveBeenCalledTimes(2));
    const firstRequestId = (vi.mocked(mergeClient).mock.calls[0][2] as { request_id: string }).request_id;
    const secondRequestId = (vi.mocked(mergeClient).mock.calls[1][2] as { request_id: string }).request_id;
    expect(secondRequestId).not.toBe(firstRequestId);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Fusionar clientes" })).not.toBeInTheDocument());
  });

  it("generates a new merge request_id for a new attempt after closing the dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" }] });
    const moved = { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 0, appointments: 0 };
    vi.mocked(previewClientMerge).mockResolvedValue({ survivor_id: 7, loser_id: 8, moved, memory_conflicts: 0, scalar_conflicts: [] });
    vi.mocked(mergeClient)
      .mockRejectedValueOnce(new ApiError(409, "conflict", { code: "new_cycle_confirmation_required", message: "Nuevo ciclo requerido.", customer_state: "finalizado" }))
      .mockResolvedValueOnce({ survivor: ficha.customer, moved });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    let mergeDialog = screen.getByRole("dialog", { name: "Fusionar clientes" });
    await user.click(within(mergeDialog).getByLabelText("Otro cliente"));
    await user.click(await within(mergeDialog).findByRole("option"));
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));
    const confirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    await user.click(within(confirmation).getByRole("button", { name: "Cancelar" }));
    await user.click(within(mergeDialog).getByRole("button", { name: "Cancelar" }));
    expect(screen.queryByRole("dialog", { name: "Fusionar clientes" })).not.toBeInTheDocument();
    const firstRequestId = (vi.mocked(mergeClient).mock.calls[0][2] as { request_id: string }).request_id;

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    mergeDialog = screen.getByRole("dialog", { name: "Fusionar clientes" });
    await user.click(within(mergeDialog).getByLabelText("Otro cliente"));
    await user.click(await within(mergeDialog).findByRole("option"));
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));
    await waitFor(() => expect(mergeClient).toHaveBeenCalledTimes(2));
    const secondRequestId = (vi.mocked(mergeClient).mock.calls[1][2] as { request_id: string }).request_id;
    expect(secondRequestId).not.toBe(firstRequestId);
  });

  it("blocks an archived merge with explicit unarchive guidance and never auto-unarchives", async () => {
    const user = userEvent.setup();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
    vi.mocked(fetchClients).mockResolvedValue({ clients: [{ ...ficha.customer, id: 8, name: "José Soto", phone_e164: "+56987654321" }] });
    vi.mocked(previewClientMerge).mockResolvedValue({ survivor_id: 7, loser_id: 8, moved: { conversations: 0, cases: 0, customer_notes: 0, customer_equipment: 0, appointments: 0 }, memory_conflicts: 0, scalar_conflicts: [] });
    vi.mocked(mergeClient).mockRejectedValueOnce(new ApiError(409, "archived", { code: "customer_archived", message: "Uno de los clientes está archivado. Desarchívalo explícitamente antes de fusionar." }));
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await clickCustomerMenuItem(user, "Fusionar con otro cliente");
    const mergeDialog = screen.getByRole("dialog", { name: "Fusionar clientes" });
    await user.click(within(mergeDialog).getByLabelText("Otro cliente"));
    await user.click(await within(mergeDialog).findByRole("option"));
    await user.click(within(mergeDialog).getByRole("button", { name: "Confirmar fusión" }));

    const alert = await within(mergeDialog).findByRole("alert");
    expect(alert).toHaveTextContent(/desarch/i);
    expect(alert).toHaveTextContent('Desarchívalo explícitamente');
    expect(screen.queryByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).not.toBeInTheDocument();
    expect(unarchiveCustomer).not.toHaveBeenCalled();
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

describe("ClientFicha case reopen dialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [] });
  });

  const openClosedCaseEditor = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByRole("tab", { name: "Casos" }));
    await user.click(archivedRowMenu(1));
    await user.click(await screen.findByRole("menuitem", { name: "Editar caso" }));
    const dialog = screen.getByRole("dialog", { name: "Editar caso" });
    await user.selectOptions(within(dialog).getByLabelText("Estado"), "abierto");
    return dialog;
  };

  const mockFichaRefresh = () => vi.mocked(apiFetch).mockImplementation(async (path) =>
    path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha,
  );

  it("asks for new-cycle confirmation when reopening a closed case and resends the exact payload with confirm_new_cycle", async () => {
    const user = userEvent.setup();
    mockFichaRefresh();
    vi.mocked(postJson)
      .mockRejectedValueOnce(new ApiError(409, "conflict", {
        code: "new_cycle_confirmation_required",
        message: "Este caso pertenece a un cliente finalizado. Al reabrirlo, el cliente volverá a tener atención activa.",
        customer_state: "finalizado",
      }))
      .mockResolvedValueOnce({ ok: true });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const editDialog = await openClosedCaseEditor(user);
    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));

    const confirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(confirmation).toHaveTextContent("Este caso pertenece a un cliente finalizado. Al reabrirlo, el cliente volverá a tener atención activa.");
    expect(confirmation).toHaveTextContent("Cliente: Marcela Fuentes");
    expect(confirmation).toHaveTextContent("Caso: #1 · Gasfitería");
    expect(within(confirmation).getByRole("button", { name: "Cancelar" })).toBeInTheDocument();
    expect(within(confirmation).getByRole("button", { name: "Reabrir caso y reactivar atención" })).toBeInTheDocument();

    const firstPayload = vi.mocked(postJson).mock.calls[0][1] as Record<string, unknown>;
    expect(firstPayload).toEqual({ status: "abierto", responsible_id: null, request_id: expect.any(String) });
    expect(firstPayload.confirm_new_cycle).toBeUndefined();

    await user.click(within(confirmation).getByRole("button", { name: "Reabrir caso y reactivar atención" }));
    await waitFor(() => expect(postJson).toHaveBeenCalledTimes(2));
    const secondPayload = vi.mocked(postJson).mock.calls[1][1] as Record<string, unknown>;
    expect(secondPayload).toEqual({ ...firstPayload, confirm_new_cycle: true });
    expect(secondPayload.request_id).toBe(firstPayload.request_id);

    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Editar caso" })).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).not.toBeInTheDocument();
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  it("keeps the edit form values and request_id after cancelling, and rotates the request_id when the payload changes", async () => {
    const user = userEvent.setup();
    mockFichaRefresh();
    const conflict = () => new ApiError(409, "conflict", {
      code: "new_cycle_confirmation_required",
      message: "Nuevo ciclo requerido",
      customer_state: "finalizado",
    });
    vi.mocked(postJson)
      .mockRejectedValueOnce(conflict())
      .mockRejectedValueOnce(conflict())
      .mockResolvedValueOnce({ ok: true });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const editDialog = await openClosedCaseEditor(user);
    await user.selectOptions(within(editDialog).getByLabelText("Responsable"), "9");
    await user.type(within(editDialog).getByLabelText("Monto del servicio (CLP)"), "90000");
    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));

    const firstConfirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    await user.click(within(firstConfirmation).getByRole("button", { name: "Cancelar" }));

    expect(screen.queryByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).not.toBeInTheDocument();
    const preservedDialog = screen.getByRole("dialog", { name: "Editar caso" });
    expect(within(preservedDialog).getByLabelText("Estado")).toHaveValue("abierto");
    expect(within(preservedDialog).getByLabelText("Responsable")).toHaveValue("9");
    expect(within(preservedDialog).getByLabelText("Monto del servicio (CLP)")).toHaveValue(90000);
    expect(postJson).toHaveBeenCalledTimes(1);
    expect(apiFetch).not.toHaveBeenCalled();

    await user.click(within(preservedDialog).getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(postJson).toHaveBeenCalledTimes(2));
    const firstPayload = vi.mocked(postJson).mock.calls[0][1] as Record<string, unknown>;
    const secondPayload = vi.mocked(postJson).mock.calls[1][1] as Record<string, unknown>;
    expect(secondPayload).toEqual(firstPayload);
    expect(secondPayload.request_id).toBe(firstPayload.request_id);

    const secondConfirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    await user.click(within(secondConfirmation).getByRole("button", { name: "Cancelar" }));
    const amountInput = within(preservedDialog).getByLabelText("Monto del servicio (CLP)");
    await user.clear(amountInput);
    await user.type(amountInput, "95000");
    await user.click(within(preservedDialog).getByRole("button", { name: "Guardar cambios" }));

    await waitFor(() => expect(postJson).toHaveBeenCalledTimes(3));
    const thirdPayload = vi.mocked(postJson).mock.calls[2][1] as Record<string, unknown>;
    expect(thirdPayload.amount).toBe(95000);
    expect(thirdPayload.request_id).not.toBe(firstPayload.request_id);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Editar caso" })).not.toBeInTheDocument());
  });

  it("ignores repeated confirm clicks while the reopen request is pending", async () => {
    const user = userEvent.setup();
    mockFichaRefresh();
    let finish!: (value: { ok: boolean }) => void;
    vi.mocked(postJson)
      .mockRejectedValueOnce(new ApiError(409, "conflict", {
        code: "new_cycle_confirmation_required",
        message: "Nuevo ciclo requerido",
        customer_state: "finalizado",
      }))
      .mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }) as never);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const editDialog = await openClosedCaseEditor(user);
    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));
    const confirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    await user.click(within(confirmation).getByRole("button", { name: "Reabrir caso y reactivar atención" }));

    expect(postJson).toHaveBeenCalledTimes(2);
    const busyButton = within(confirmation).getByRole("button", { name: "Iniciando nuevo ciclo…" });
    expect(busyButton).toBeDisabled();
    expect(within(confirmation).getByRole("button", { name: "Cancelar" })).toBeDisabled();
    fireEvent.click(busyButton);
    fireEvent.keyDown(busyButton, { key: "Enter" });
    expect(postJson).toHaveBeenCalledTimes(2);

    finish({ ok: true });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Editar caso" })).not.toBeInTheDocument());
  });

  it("shows archived-client guidance without opening the new-cycle dialog", async () => {
    const user = userEvent.setup();
    mockFichaRefresh();
    vi.mocked(postJson).mockRejectedValueOnce(new ApiError(409, "archived", {
      code: "customer_archived",
      message: "El cliente está archivado. Desarchívalo explícitamente antes de reabrir el caso.",
    }));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const editDialog = await openClosedCaseEditor(user);
    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));

    const alert = await within(editDialog).findByRole("alert");
    expect(alert).toHaveTextContent("Cliente archivado");
    expect(alert).toHaveTextContent("Desarchívalo explícitamente");
    expect(screen.queryByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).not.toBeInTheDocument();
    expect(within(editDialog).getByLabelText("Estado")).toHaveValue("abierto");
    expect(postJson).toHaveBeenCalledTimes(1);
  });

  it("resets the request_id after 409 request_id_reused and sends a new one on the next save", async () => {
    const user = userEvent.setup();
    mockFichaRefresh();
    vi.mocked(postJson)
      .mockRejectedValueOnce(new ApiError(409, "reused", {
        code: "request_id_reused",
        message: "Reutiliza la operación con un nuevo identificador.",
      }))
      .mockResolvedValueOnce({ ok: true });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const editDialog = await openClosedCaseEditor(user);
    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));

    const alert = await within(editDialog).findByRole("alert");
    expect(alert).toHaveTextContent("La solicitud ya fue usada con otros datos");
    expect(alert).toHaveTextContent("Reutiliza la operación con un nuevo identificador.");
    expect(screen.queryByRole("dialog", { name: "Iniciar nuevo ciclo de atención" })).not.toBeInTheDocument();

    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(postJson).toHaveBeenCalledTimes(2));
    const firstRequestId = (vi.mocked(postJson).mock.calls[0][1] as { request_id: string }).request_id;
    const secondRequestId = (vi.mocked(postJson).mock.calls[1][1] as { request_id: string }).request_id;
    expect(secondRequestId).not.toBe(firstRequestId);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Editar caso" })).not.toBeInTheDocument());
  });

  it("keeps the confirmation open with updated server copy after a stale reopen 409 and retries with the same request_id", async () => {
    const user = userEvent.setup();
    mockFichaRefresh();
    vi.mocked(postJson)
      .mockRejectedValueOnce(new ApiError(409, "conflict", {
        code: "new_cycle_confirmation_required",
        message: "Primer mensaje de confirmación.",
        customer_state: "finalizado",
      }))
      .mockRejectedValueOnce(new ApiError(409, "conflict", {
        code: "new_cycle_confirmation_required",
        message: "El cliente cambió de estado a cancelado. Confirma nuevamente.",
        customer_state: "cancelado",
      }))
      .mockResolvedValueOnce({ ok: true });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const editDialog = await openClosedCaseEditor(user);
    await user.click(within(editDialog).getByRole("button", { name: "Guardar cambios" }));
    const confirmation = await screen.findByRole("dialog", { name: "Iniciar nuevo ciclo de atención" });
    expect(confirmation).toHaveTextContent("Primer mensaje de confirmación.");

    await user.click(within(confirmation).getByRole("button", { name: "Reabrir caso y reactivar atención" }));
    await waitFor(() => expect(postJson).toHaveBeenCalledTimes(2));
    expect(confirmation).toHaveTextContent("El cliente cambió de estado a cancelado. Confirma nuevamente.");
    const alert = await within(confirmation).findByRole("alert");
    expect(alert).toHaveTextContent("No se pudo reabrir el caso");
    expect(alert).toHaveTextContent("El cliente cambió de estado a cancelado. Confirma nuevamente.");
    expect(postJson).toHaveBeenCalledTimes(2);

    const retryButton = await within(confirmation).findByRole("button", { name: "Reabrir caso y reactivar atención" });
    await waitFor(() => expect(retryButton).toBeEnabled());
    await user.click(retryButton);
    await waitFor(() => expect(postJson).toHaveBeenCalledTimes(3));
    const firstPayload = vi.mocked(postJson).mock.calls[0][1] as Record<string, unknown>;
    const stalePayload = vi.mocked(postJson).mock.calls[1][1] as Record<string, unknown>;
    const retryPayload = vi.mocked(postJson).mock.calls[2][1] as Record<string, unknown>;
    expect(stalePayload.request_id).toBe(firstPayload.request_id);
    expect(retryPayload).toEqual({ ...firstPayload, confirm_new_cycle: true });
    expect(retryPayload.request_id).toBe(firstPayload.request_id);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Editar caso" })).not.toBeInTheDocument());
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
    expect(container.querySelectorAll("button:not(.btn):not(.dialog__close):not(.menu__trigger):not(.tabs__tab):not(.client-ficha__history-entry):not(.client-ficha__case-responsible)")).toHaveLength(0);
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
    // S6 — estado and consentimiento are labelled controls inside the card, not facts behind a dialog.
    expect(within(summary).getByLabelText("Estado del cliente")).toBeInTheDocument();
    expect(within(summary).getByRole("radiogroup", { name: "Consentimiento" })).toBeInTheDocument();
  });

  // T13 — feedback at the locus of the action.
  it("shows save feedback beside the control that caused it, not in the page banner", async () => {
    const user = userEvent.setup();
    vi.mocked(changeClientState).mockResolvedValue({ ok: true, state: "pendiente" });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : ficha);
    const { container } = render(<ToastProvider><ClientFicha customerId={7} data={ficha} memories={memories} /></ToastProvider>);

    await user.selectOptions(within(document.querySelector(".client-ficha__data-card") as HTMLElement).getByLabelText("Estado del cliente"), "pendiente");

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

  it("offers Reprogramar in the visit row and keeps it in the row menu too", async () => {
    const user = userEvent.setup();
    const visit = { id: 42, service: "Reparación", customer_id: 7, case_id: 2, technician_id: 3, local_start: "2099-07-15T12:00:00Z", timezone: "UTC", starts_at: "2099-07-15T12:00:00Z", ends_at: "2099-07-15T13:00:00Z", duration_minutes: 60, status: "booked" };
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, appointments: [visit], appointments_total: 1, upcoming_appointments: [visit] } }} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Visitas" }));
    // S10 — the reference labels the action in `Acciones`, beside the row menu.
    const rowAction = desktopOnly(screen.getAllByRole("button", { name: "Reprogramar" }))[0];
    expect(rowAction.querySelector("svg")).not.toBeNull();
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

  it("links each conversation row to its own thread and never offers inline expansion", async () => {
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
    // S10 — the messages card carries the thread's own four columns; the turn number survives in
    // the mobile card, where no desktop column exists.
    expect(screen.getAllByRole("columnheader", { name: "Dirección" }).length).toBeGreaterThan(0);
    expect(screen.queryByRole("columnheader", { name: "Turno" })).not.toBeInTheDocument();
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

describe("ClientFicha in-place case controls", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => vi.restoreAllMocks());

  const twoUsers = { ...ficha, users: [{ id: 9, username: "operador" }, { id: 10, username: "tecnico" }] };
  const caseFacts = () => document.querySelector(".client-ficha__case-details") as HTMLElement;
  const withResponsible = (responsibleId: number | null): ClientFichaResponse => ({
    ...twoUsers,
    history: { ...twoUsers.history, cases: twoUsers.history.cases.map((row) => row.id === 2 ? { ...row, responsible_id: responsibleId } : row) },
  });
  const withCaseAmount = (amount: number | null): ClientFichaResponse => ({
    ...ficha,
    history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, amount } : row) },
  });

  // S6 — `Responsable` is the dropdown itself: one click assigns, in position, and the value shows
  // before the server answers. No reveal-an-Editar step and no dialog stand between the two.
  it("assigns the responsible from the dropdown in position, optimistically and with a visible pending state", async () => {
    const user = userEvent.setup();
    let finish!: (value: { ok: boolean }) => void;
    vi.mocked(postJson).mockReturnValue(new Promise((resolve) => { finish = resolve; }) as never);
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : withResponsible(10));
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" }));
    // Radix names the menu after its trigger, so the dropdown announces the action it performs.
    expect(await screen.findByRole("menu")).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: "tecnico" }));

    // One field travels, and no dialog or second save step appears.
    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { responsible_id: 10 });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(within(caseFacts()).queryByRole("button", { name: "Guardar responsable" })).not.toBeInTheDocument();
    const trigger = within(caseFacts()).getByRole("button", { name: "Cambiar responsable" });
    expect(trigger).toHaveTextContent("tecnico");
    expect(trigger).toBeDisabled();
    expect(within(caseFacts()).getByRole("status")).toHaveTextContent("Asignando…");

    finish({ ok: true });
    await waitFor(() => expect(within(caseFacts()).queryByRole("status")).not.toBeInTheDocument());
    expect(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" })).toHaveTextContent("tecnico");
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  it("clears the responsible from the dropdown with null", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : withResponsible(null));
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" }));
    await user.click(await screen.findByRole("menuitem", { name: "Sin asignar" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { responsible_id: null });
    await waitFor(() => expect(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" })).toHaveTextContent("Sin asignar"));
  });

  it("restores the previous responsible and keeps the failure beside the control", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockRejectedValue(new ApiError(500, "private error"));
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" }));
    await user.click(await screen.findByRole("menuitem", { name: "tecnico" }));

    expect(await within(caseFacts()).findByRole("alert")).toHaveTextContent("No pudimos guardar el caso");
    // Recovery: the optimistic value is discarded and the stored assignment comes back.
    const trigger = within(caseFacts()).getByRole("button", { name: "Cambiar responsable" });
    expect(trigger).toHaveTextContent("operador");
    expect(trigger).toBeEnabled();
    expect(within(caseFacts()).queryByRole("status")).not.toBeInTheDocument();
  });

  it("offers an undo that re-applies the previous responsible", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : withResponsible(10));
    render(<ClientFicha customerId={7} data={twoUsers} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar responsable" }));
    await user.click(await screen.findByRole("menuitem", { name: "tecnico" }));
    await user.click(await within(caseFacts()).findByRole("button", { name: "Deshacer" }));

    // The undo writes the value the case had before, through the same partial update.
    expect(postJson).toHaveBeenLastCalledWith("/panel/api/cases/2/update", { responsible_id: 9 });
  });

  // S6 — monto is the control itself: click the affordance and the value becomes a CLP field in
  // place. Enter and blur save, Escape cancels, and an unchanged value never travels.
  it("saves the amount in place on Enter without a dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: 250000, customer: ficha.customer } });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.type(within(caseFacts()).getByLabelText("Monto del servicio"), "250000{Enter}");

    expect(updateCaseAmount).toHaveBeenCalledWith(2, 250000);
    await waitFor(() => expect(within(caseFacts()).queryByLabelText("Monto del servicio")).not.toBeInTheDocument());
  });

  // Audit finding: a successful write followed by a failed ficha reload closed the editor and showed
  // the stored 125000 again, with no message at all. The saved value has to survive the failed
  // refresh, and the message has to name the refresh instead of pretending the save failed.
  it("keeps the saved amount when the ficha reload fails after the write", async () => {
    const user = userEvent.setup();
    const withAmount = { ...ficha, history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, amount: 125000 } : row) } };
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: 250000, customer: ficha.customer } });
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(503, "reload down"));
    render(<ClientFicha customerId={7} data={withAmount} memories={memories} />);

    expect(caseFacts()).toHaveTextContent("125.000");
    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    // The editor opens on the stored 125000, so the new amount replaces it.
    const amountField = within(caseFacts()).getByLabelText("Monto del servicio");
    expect(amountField).toHaveValue(125000);
    await user.clear(amountField);
    await user.type(amountField, "250000{Enter}");

    expect(updateCaseAmount).toHaveBeenCalledWith(2, 250000);
    await waitFor(() => expect(caseFacts()).toHaveTextContent("250.000"));
    expect(caseFacts()).not.toHaveTextContent("125.000");
    expect(within(caseFacts()).getByText("No pudimos actualizar la ficha")).toBeInTheDocument();
    expect(within(caseFacts()).queryByText("No pudimos guardar el caso")).not.toBeInTheDocument();
  });

  // Audit follow-up: the "no change" guard compared the typed value against the stale payload, so
  // reverting to the stored amount after a failed reload was silently dropped.
  it("lets the saved amount be reverted to the stored one after a failed reload", async () => {
    const user = userEvent.setup();
    const withAmount = { ...ficha, history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, amount: 125000 } : row) } };
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: 250000, customer: ficha.customer } });
    vi.mocked(apiFetch).mockRejectedValueOnce(new ApiError(503, "reload down")).mockResolvedValue(withAmount);
    render(<ClientFicha customerId={7} data={withAmount} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    const field = within(caseFacts()).getByLabelText("Monto del servicio");
    await user.clear(field);
    await user.type(field, "250000{Enter}");
    await waitFor(() => expect(caseFacts()).toHaveTextContent("250.000"));

    // The card shows the saved 250000, so going back to 125000 is a real edit and must travel.
    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    const again = within(caseFacts()).getByLabelText("Monto del servicio");
    expect(again).toHaveValue(250000);
    await user.clear(again);
    await user.type(again, "125000{Enter}");

    await waitFor(() => expect(updateCaseAmount).toHaveBeenCalledTimes(2));
    expect(updateCaseAmount).toHaveBeenLastCalledWith(2, 125000);
  });

  it("reports a rejected amount write as a rejected write and keeps the editor on the typed value", async () => {
    const user = userEvent.setup();
    const withAmount = { ...ficha, history: { ...ficha.history, cases: ficha.history.cases.map((row) => row.id === 2 ? { ...row, amount: 125000 } : row) } };
    vi.mocked(updateCaseAmount).mockRejectedValue(new ApiError(500, "private error"));
    render(<ClientFicha customerId={7} data={withAmount} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    const amountField = within(caseFacts()).getByLabelText("Monto del servicio");
    await user.clear(amountField);
    await user.type(amountField, "250000{Enter}");

    expect(await within(caseFacts()).findByText("No pudimos guardar el caso")).toBeInTheDocument();
    expect(within(caseFacts()).getByLabelText("Monto del servicio")).toHaveValue(250000);
    expect(within(caseFacts()).queryByText("No pudimos actualizar la ficha")).not.toBeInTheDocument();
  });

  // The same shape on the priority path, which used to rewind the chip and report the reload failure
  // as a rejected write.
  it("keeps the saved priority when the ficha reload fails after the write", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(503, "reload down"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const chip = () => screen.getByRole("button", { name: /^Prioridad: / });
    expect(chip()).toHaveAccessibleName("Prioridad: Alta");
    await user.click(chip());
    await user.click(await screen.findByRole("menuitem", { name: "Media" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { priority: "media" });
    await waitFor(() => expect(chip()).toHaveAccessibleName("Prioridad: Media"));
    expect(screen.getByText("No pudimos actualizar la ficha")).toBeInTheDocument();
    expect(screen.queryByText("No pudimos guardar el caso")).not.toBeInTheDocument();
  });

  it("reports a rejected priority write as a rejected write and restores the stored chip", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockRejectedValue(new ApiError(500, "private error"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const chip = () => screen.getByRole("button", { name: /^Prioridad: / });
    await user.click(chip());
    await user.click(await screen.findByRole("menuitem", { name: "Media" }));

    expect(await screen.findByText("No pudimos guardar el caso")).toBeInTheDocument();
    expect(chip()).toHaveAccessibleName("Prioridad: Alta");
  });

  it("saves the amount on blur, so leaving the field commits it", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: 90000, customer: ficha.customer } });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    const field = within(caseFacts()).getByLabelText("Monto del servicio");
    await user.type(field, "90000");
    fireEvent.blur(field);

    expect(updateCaseAmount).toHaveBeenCalledWith(2, 90000);
  });

  it("cancels the amount on Escape without calling the API", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    await user.type(within(caseFacts()).getByLabelText("Monto del servicio"), "777{Escape}");

    expect(updateCaseAmount).not.toHaveBeenCalled();
    expect(within(caseFacts()).getByRole("button", { name: "Cambiar monto" })).toBeInTheDocument();
  });

  it("never sends an amount that did not change", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={withCaseAmount(125000)} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    fireEvent.blur(within(caseFacts()).getByLabelText("Monto del servicio"));

    expect(updateCaseAmount).not.toHaveBeenCalled();
    await waitFor(() => expect(within(caseFacts()).queryByLabelText("Monto del servicio")).not.toBeInTheDocument());
  });

  it("clears the stored amount when the inline field is emptied", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockResolvedValue({ ok: true, case: { ...ficha.history.cases[0], amount: null, customer: ficha.customer } });
    render(<ClientFicha customerId={7} data={withCaseAmount(125000)} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    const field = within(caseFacts()).getByLabelText("Monto del servicio");
    await user.clear(field);
    await user.type(field, "{Enter}");

    expect(updateCaseAmount).toHaveBeenCalledWith(2, null);
  });

  it("rejects an out-of-range inline amount without calling the API", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    const field = within(caseFacts()).getByLabelText("Monto del servicio");
    // fireEvent bypasses native constraint validation, mirroring a value submitted outside the number UI.
    fireEvent.change(field, { target: { value: "-1" } });
    fireEvent.blur(field);

    expect(updateCaseAmount).not.toHaveBeenCalled();
    expect(within(caseFacts()).getByRole("alert")).toHaveTextContent("Ingresa un monto CLP válido y no negativo");
  });

  it("keeps the amount editor open with feedback when the save fails", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCaseAmount).mockRejectedValue(new ApiError(500, "private error"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(within(caseFacts()).getByRole("button", { name: "Cambiar monto" }));
    await user.type(within(caseFacts()).getByLabelText("Monto del servicio"), "250000{Enter}");

    expect(await within(caseFacts()).findByRole("heading", { name: "No pudimos guardar el caso" })).toBeInTheDocument();
    expect(within(caseFacts()).getByLabelText("Monto del servicio")).toBeInTheDocument();
  });

  // S6 — prioridad had no editor anywhere; the chip is now the dropdown that writes it.
  it("writes the priority from the chip-dropdown and sends only that field", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockResolvedValue({ ok: true });
    const badges = () => document.querySelector(".client-ficha__case-badges") as HTMLElement;
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const chip = within(badges()).getByRole("button", { name: "Prioridad: Alta" });
    await user.click(chip);
    await user.click(await screen.findByRole("menuitem", { name: "Urgente" }));

    expect(postJson).toHaveBeenCalledWith("/panel/api/cases/2/update", { priority: "urgente" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("marks the current priority in the chip-dropdown and reports a failed write beside it", async () => {
    const user = userEvent.setup();
    vi.mocked(postJson).mockRejectedValue(new ApiError(500, "private error"));
    const badges = () => document.querySelector(".client-ficha__case-badges") as HTMLElement;
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.click(within(badges()).getByRole("button", { name: "Prioridad: Alta" }));
    // S14 — the current option carries the check mark; the value it would write is unambiguous.
    const current = await screen.findByRole("menuitem", { name: "Alta" });
    expect(current.querySelector("svg")).not.toBeNull();
    expect(screen.getByRole("menuitem", { name: "Baja" }).querySelector("svg")).toBeNull();
    await user.click(screen.getByRole("menuitem", { name: "Baja" }));

    expect(await within(badges()).findByRole("alert")).toHaveTextContent("No pudimos guardar el caso");
    expect(within(badges()).getByRole("button", { name: "Prioridad: Alta" })).toBeInTheDocument();
  });

  // Item 5 — three entities, three labelled scales, one badge presentation and one tone mapping.
  it("labels the case, client and equipment status scales instead of leaving three bare chips", async () => {
    vi.mocked(listClientEquipment).mockResolvedValue({ equipment: [{ id: 11, customer_id: 7, equipment_type: "calefont", brand: "Bosch", model: null, age: null, details: null, source_conversation_id: null, identification_status: "confirmed" as const, merged_into_id: null, merged_by: null, created_at: null, updated_at: null }] });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const badges = document.querySelector(".client-ficha__case-badges") as HTMLElement;
    // The case status is a labelled scale, rendered through the shared badge primitive.
    expect(within(badges).getByText("Estado del caso")).toBeInTheDocument();
    expect(within(badges).getByText("Abierto", { selector: ".badge" })).toHaveAttribute("data-tone", "neutral");
    expect(within(badges).getByText("Prioridad")).toBeInTheDocument();
    // The client state is labelled by its own control.
    const card = document.querySelector(".client-ficha__data-card") as HTMLElement;
    expect(within(card).getByLabelText("Estado del cliente")).toBeInTheDocument();
    // Equipment verification carries its own scale name and the same badge presentation.
    const equipment = await screen.findByRole("region", { name: "Equipos" });
    expect(within(equipment).getByText("Verificación del equipo")).toBeInTheDocument();
    expect(within(equipment).getByText("Confirmado", { selector: ".badge" })).toHaveAttribute("data-tone", "success");
  });

  it("never prints the stored summary's client identity in the conversation table", async () => {
    const user = userEvent.setup();
    const legacySummary = "Cliente: Marcela Fuentes (telefono +56912345678)\nMotivo: Llave de paso.";
    const legacy: ClientFichaResponse = {
      ...ficha,
      history: { ...ficha.history, conversations: [{ ...ficha.history.conversations[0], summary: legacySummary }] },
    };
    render(<ClientFicha customerId={7} data={legacy} memories={memories} />);

    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    const table = document.querySelector(".client-ficha__conversations-table") as HTMLElement;

    expect(table.textContent).toContain("Llave de paso");
    expect(table.textContent).not.toContain("Marcela Fuentes");
    expect(table.textContent).not.toContain("+56912345678");
  });

  it("never prints the stored summary's client identity in the history dialog tables", async () => {
    const user = userEvent.setup();
    const legacySummary = "Cliente: Marcela Fuentes (telefono +56912345678)\nMotivo: Llave de paso.";
    const legacy: ClientFichaResponse = {
      ...ficha,
      history: {
        ...ficha.history,
        cases: ficha.history.cases.map((row) => ({ ...row, summary: legacySummary })),
        conversations: [{ ...ficha.history.conversations[0], summary: legacySummary }],
      },
    };
    render(<ClientFicha customerId={7} data={legacy} memories={memories} />);

    await user.click(screen.getByRole("button", { name: /Historial del cliente/ }));
    const dialog = screen.getByRole("dialog", { name: "Historial del cliente" });

    expect(dialog.textContent).toContain("Llave de paso");
    expect(dialog.textContent).not.toContain("Marcela Fuentes");
    expect(dialog.textContent).not.toContain("+56912345678");
  });
});

describe("ClientFicha in-place customer controls", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => vi.restoreAllMocks());

  const dataCard = () => document.querySelector(".client-ficha__data-card") as HTMLElement;
  const closable: ClientFichaResponse = { ...ficha, customer: { ...ficha.customer, allowed_transitions: ["pendiente", "finalizado"] } };
  const mockFicha = (payload: ClientFichaResponse) => vi.mocked(apiFetch).mockImplementation(async (path) => path.endsWith("/memories") ? { memories } : path.endsWith("/pending") ? { relations: [] } : payload);

  // S6 — a plain state change is one field and one action: the select saves it, no dialog.
  it("saves a plain client state change from the inline select with no dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(changeClientState).mockResolvedValue({ ok: true, state: "pendiente" });
    mockFicha({ ...ficha, customer: { ...ficha.customer, state: "pendiente", allowed_transitions: ["agendado"] } });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.selectOptions(within(dataCard()).getByLabelText("Estado del cliente"), "pendiente");

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(changeClientState).toHaveBeenCalledWith(7, "pendiente");
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith("/panel/api/clients/7?messages_limit=10&appointments_page=1&appointments_page_size=10&conversations_page=1&conversations_page_size=10&include_archived_cases=true"));
  });

  // DESIGN_SYSTEM, Clientes — a blocking transition states its consequence and asks first.
  it("asks for confirmation before a blocking state change and names its consequence", async () => {
    const user = userEvent.setup();
    vi.mocked(changeClientState).mockResolvedValue({ ok: true, state: "finalizado" });
    mockFicha({ ...ficha, customer: { ...ficha.customer, state: "finalizado", allowed_transitions: [] } });
    render(<ClientFicha customerId={7} data={closable} memories={memories} />);

    await user.selectOptions(within(dataCard()).getByLabelText("Estado del cliente"), "finalizado");

    expect(changeClientState).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Finalizar cliente" });
    expect(within(dialog).getByText(/dejará de aparecer como trabajo en curso/)).toBeInTheDocument();
    expect(within(dialog).getByText("Contactado", { selector: ".badge" })).toBeInTheDocument();
    expect(within(dialog).getByText("Finalizado", { selector: ".badge" })).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Confirmar cambio" }));
    expect(changeClientState).toHaveBeenCalledWith(7, "finalizado");
  });

  it("cancelling the confirmation sends nothing and keeps the stored state", async () => {
    const user = userEvent.setup();
    render(<ClientFicha customerId={7} data={closable} memories={memories} />);

    await user.selectOptions(within(dataCard()).getByLabelText("Estado del cliente"), "finalizado");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancelar" }));

    expect(changeClientState).not.toHaveBeenCalled();
    expect(within(dataCard()).getByLabelText("Estado del cliente")).toHaveValue("contactado");
  });

  it("keeps the select on the stored state when a plain change fails, with the reason beside it", async () => {
    const user = userEvent.setup();
    vi.mocked(changeClientState).mockRejectedValue(new ApiError(500, "private"));
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    await user.selectOptions(within(dataCard()).getByLabelText("Estado del cliente"), "pendiente");

    expect(await within(dataCard()).findByRole("heading", { name: "No pudimos guardar el estado" })).toBeInTheDocument();
    expect(within(dataCard()).getByLabelText("Estado del cliente")).toHaveValue("contactado");
  });

  it("saves consent from the two-state control without a dialog", async () => {
    const user = userEvent.setup();
    vi.mocked(updateCustomerConsent).mockResolvedValue({ customer: ficha.customer });
    mockFicha({ ...ficha, customer: { ...ficha.customer, consent_status: false } });
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);

    const group = within(dataCard()).getByRole("radiogroup", { name: "Consentimiento" });
    await user.click(within(group).getByRole("radio", { name: "No" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(updateCustomerConsent).toHaveBeenCalledWith(7, false);
    await waitFor(() => expect(within(dataCard()).getByRole("radio", { name: "No" })).toHaveAttribute("aria-checked", "true"));
  });
});

// S10 / S11 — the three ficha tabs against the reference screenshots
// (`ClientFichaTabCases.png`, `ClientFichaTabVisits.png`, `ClientFichaTabConversaciones.png`).
  it("draws the client's initials in the page header, before the title (S12)", async () => {
    render(<ClientFicha customerId={7} data={ficha} memories={memories} />);
    const title = await screen.findByRole("heading", { level: 1 });
    const header = title.closest(".page-header") as HTMLElement;
    const avatar = header.querySelector(".client-ficha__avatar");
    expect(avatar).toHaveTextContent("MF");
    // The avatar leads the title, as the reference draws it: it precedes the h1 in document order.
    expect(avatar!.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

describe("ClientFicha tabs against the reference", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => vi.restoreAllMocks());

  const previousCase = { ...ficha.history.cases[1], id: 4, service: "Visita de diagnóstico", priority: "alta", status: "escalado", responsible_id: null };
  const withPreviousCase: ClientFichaResponse = {
    ...ficha,
    history: { ...ficha.history, cases: [ficha.history.cases[0], previousCase] },
  };
  // Local wall-clock instants, so the expected hour does not depend on the machine's zone.
  const appointment = (id: number, startsAt: Date, status = "booked") => ({
    id, service: "Mantención de calefón", customer_id: 7, case_id: 2, technician_id: 9,
    local_start: startsAt.toISOString(), timezone: "America/Santiago",
    starts_at: startsAt.toISOString(), ends_at: startsAt.toISOString(), duration_minutes: 60, status,
  });
  const upcomingVisit = appointment(42, new Date(2026, 8, 28, 9, 0));
  const finishedVisit = appointment(43, new Date(2026, 8, 6, 11, 0), "no_show");
  const visitsFicha: ClientFichaResponse = {
    ...ficha,
    history: { ...ficha.history, appointments: [finishedVisit], appointments_total: 1, upcoming_appointments: [upcomingVisit] },
  };
  const headers = (region: HTMLElement) => Array.from(region.querySelectorAll(".table thead th")).map((th) => th.textContent);

  // T8 — `Casos del cliente` holding the case panel, then `Casos anteriores` under both columns.
  it("draws the Casos tab as the reference: titled card, archived table and its count", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={withPreviousCase} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Casos" }));

    const casesCard = document.querySelector(".client-ficha__case-card") as HTMLElement;
    expect(within(casesCard).getByRole("heading", { name: "Casos del cliente" })).toBeInTheDocument();
    expect(within(casesCard).getByText("Caso activo e historial de atención.")).toBeInTheDocument();
    expect(within(casesCard).getByText("CASO ACTIVO")).toBeInTheDocument();
    // The reference draws one action in this card; the evaluation start is not part of it.
    expect(within(casesCard).getByRole("button", { name: "Editar caso" })).toBeInTheDocument();
    expect(within(casesCard).queryByRole("button", { name: "Iniciar evaluación" })).not.toBeInTheDocument();
    // The right column carries `Datos del cliente` alone.
    expect(within(casesCard).queryByRole("heading", { name: "Datos del cliente" })).not.toBeInTheDocument();

    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    // The reference lists the previous cases directly: no control that hides rows.
    expect(within(archive).queryByRole("button", { name: "Ver archivados" })).not.toBeInTheDocument();
    expect(headers(archive)).toEqual(["Caso", "Servicio", "Prioridad", "Estado", "Responsable", "Monto CLP", "Acciones"]);
    expect(within(archive).getByText("Mostrando 1 caso anterior")).toBeInTheDocument();
    expect(within(archive).queryByText(/0–0/)).not.toBeInTheDocument();
  });

  it("keeps the Casos tab's empty state without a placeholder count", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, cases: ficha.history.cases.filter((row) => row.is_open) } }} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Casos" }));

    const archive = screen.getByRole("region", { name: "Casos anteriores" });
    expect(within(archive).getByText("No hay casos anteriores")).toBeInTheDocument();
    expect(within(archive).queryByText(/Mostrando/)).not.toBeInTheDocument();
  });

  it("lays the Casos tab out without pinning any card to a shared row", () => {
    const rules = [...primitivesCss.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)]
      .map(([, selector, body]) => ({ selector, body }));
    const casesLayout = rules.filter((rule) => /--cases|__cases-region|__column|__case-card|__data-card/.test(rule.selector));
    expect(casesLayout.length).toBeGreaterThan(0);
    // A shared row is what stretched one card to the other's height and left the dead band.
    expect(casesLayout.filter((rule) => /grid-row\s*:/.test(rule.body))).toEqual([]);
    // The columns keep the reference widths, so the split does not silently invert.
    expect(cssFor(".client-ficha-page .detail-region")).toContain("1.7fr");
    // Mobile keeps one column: the two card columns and the archived card all stack.
    expect(cssFor(".client-ficha-page .detail-region")).toContain("minmax(0, 1fr)");
  });

  it("keeps the tab's read states while it renders the reference layout", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={withPreviousCase} memories={memories} state="error" />);
    await user.click(screen.getByRole("tab", { name: "Casos" }));

    expect(screen.getByRole("alert")).toHaveTextContent("No pudimos cargar la ficha");
    expect(within(document.querySelector(".client-ficha__case-card") as HTMLElement).getByText("CASO ACTIVO")).toBeInTheDocument();
  });

  // T9 — `Reprogramar` beside the row menu on upcoming visits, the menu alone on history rows.
  it("draws the Visitas tab as the reference: Reprogramar beside the menu and the history count", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={visitsFicha} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Visitas" }));

    const upcoming = screen.getByRole("region", { name: "Próximas visitas" });
    const reschedule = desktopOnly(within(upcoming).getAllByRole("button", { name: "Reprogramar" }));
    expect(reschedule).toHaveLength(1);
    expect(reschedule[0].tagName).toBe("BUTTON");
    expect(reschedule[0].querySelector("svg")).not.toBeNull();
    expect(desktopOnly(within(upcoming).getAllByRole("button", { name: "Acciones de la visita #42" }))).toHaveLength(1);
    // Bold date over a muted clock line.
    const when = (upcoming.querySelector(".table-card__desktop .client-ficha__visit-when") as HTMLElement);
    expect(when.querySelector("strong")?.textContent).toMatch(/^28 sep[a-z]*\.? 2026$/);
    expect(when.querySelector("span")?.textContent).toBe("09:00");

    const history = screen.getByRole("region", { name: "Historial de visitas" });
    expect(headers(history)).toEqual(["Fecha y hora", "Servicio", "Estado", "Acciones"]);
    // History rows carry the row menu alone, exactly as the reference draws them.
    expect(within(history).queryByRole("button", { name: "Reprogramar" })).not.toBeInTheDocument();
    expect(desktopOnly(within(history).getAllByRole("button", { name: "Acciones de la visita #43" }))).toHaveLength(1);
    expect(within(history).getByText("Mostrando 1 visita del historial.")).toBeInTheDocument();
  });

  // S11 — every clock time is zero-padded 24-hour, through the one shared formatter.
  it("renders the visit clock time as zero-padded 24-hour", async () => {
    const user = userEvent.setup();
    const afternoon = appointment(44, new Date(2026, 9, 5, 13, 0));
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, upcoming_appointments: [afternoon] } }} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Visitas" }));

    const upcoming = screen.getByRole("region", { name: "Próximas visitas" });
    const when = upcoming.querySelector(".table-card__desktop .client-ficha__visit-when") as HTMLElement;
    expect(when.querySelector("span")?.textContent).toBe("13:00");
    expect(upcoming.textContent).not.toMatch(/[ap]\.\s?m\./i);
  });

  it("uses the same 24-hour clock in the summary's Próximas visitas card", () => {
    const afternoon = appointment(45, new Date(2026, 9, 5, 13, 0));
    render(<ClientFicha data={{ ...ficha, history: { ...ficha.history, upcoming_appointments: [afternoon] } }} memories={memories} />);

    const row = document.querySelector(".client-ficha__upcoming-row") as HTMLElement;
    expect(row.textContent).toContain("13:00");
    expect(row.textContent).not.toMatch(/[ap]\.\s?m\./i);
  });

  // T10 — channel icon paired with the state chip, `Abrir conversación` beside the row menu,
  // and the selected thread's own messages card with its four columns and its count.
  it("draws the Conversaciones tab as the reference: paired channel chip, row actions and the thread card", async () => {
    const user = userEvent.setup();
    const reply = { ...ficha.history.messages[0], id: 5, direction: "outbound", text: "¿Desde cuándo ocurre el problema?", created_at: "2026-07-15T12:01:00Z" };
    vi.mocked(getConversation).mockResolvedValue({ conversation: ficha.history.conversations[0], messages: [ficha.history.messages[0], reply], messages_total: 2 } as unknown as ConversationThread);
    render(<ClientFicha data={ficha} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));

    const conversations = screen.getByRole("region", { name: "Conversaciones" });
    expect(headers(conversations)).toEqual(["Conversación", "Estado", "Resumen", "Creada", "Acciones"]);
    const stateCells = conversations.querySelectorAll(".table-card__desktop .client-ficha__conversation-state");
    expect(stateCells).toHaveLength(1);
    expect(stateCells[0].querySelector("svg")).not.toBeNull();
    expect(within(stateCells[0] as HTMLElement).getByText("Atención humana")).toBeInTheDocument();
    expect(desktopOnly(within(conversations).getAllByRole("button", { name: "Abrir conversación" }))).toHaveLength(1);
    expect(desktopOnly(within(conversations).getAllByRole("button", { name: "Acciones de la conversación #1" }))).toHaveLength(1);
    // The row's own link to the thread survives the column rewrite.
    expect(within(conversations).getByRole("link", { name: "#1" })).toHaveAttribute("href", "/panel/app/conversations/1");

    const messages = screen.getByRole("region", { name: "Mensajes" });
    expect(within(messages).getByRole("heading", { name: "Mensajes de la conversación #1" })).toBeInTheDocument();
    expect(within(messages).getByText("Historial de mensajes del hilo seleccionado.")).toBeInTheDocument();
    expect(headers(messages)).toEqual(["Dirección", "Tipo", "Mensaje", "Fecha"]);
    expect(within(messages).getByText("Mostrando 2 mensajes")).toBeInTheDocument();
    // Each direction chip carries its own arrow.
    const directions = messages.querySelectorAll(".table-card__desktop tbody .badge");
    expect(directions).toHaveLength(2);
    expect(directions[0].querySelector("svg")).not.toBeNull();
    expect(directions[1].querySelector("svg")).not.toBeNull();
  });

  it("keeps every new tab control keyboard reachable", async () => {
    const user = userEvent.setup();
    render(<ClientFicha data={visitsFicha} memories={memories} />);
    await user.click(screen.getByRole("tab", { name: "Visitas" }));

    const controls = [
      desktopOnly(screen.getAllByRole("button", { name: "Reprogramar" }))[0],
      desktopOnly(screen.getAllByRole("button", { name: "Acciones de la visita #42" }))[0],
      desktopOnly(screen.getAllByRole("button", { name: "Acciones de la visita #43" }))[0],
    ];
    for (const control of controls) {
      expect(control.tagName).toBe("BUTTON");
      control.focus();
      expect(document.activeElement).toBe(control);
    }

    await user.click(screen.getByRole("tab", { name: "Conversaciones" }));
    for (const control of [
      desktopOnly(screen.getAllByRole("button", { name: "Abrir conversación" }))[0],
      desktopOnly(screen.getAllByRole("button", { name: "Acciones de la conversación #1" }))[0],
    ]) {
      expect(control.tagName).toBe("BUTTON");
      control.focus();
      expect(document.activeElement).toBe(control);
    }
  });
});

describe("ISSUES-F3 emergency gate on the Mensajes preview (S2)", () => {
  it("shows the mandatory dialog and hides the preview when pending_emergencies is non-empty", async () => {
    vi.mocked(getConversation).mockResolvedValue({
      conversation: ficha.history.conversations[0],
      messages: [],
      messages_total: 0,
      content_locked: true,
      pending_emergencies: [{ id: 2, summary: "Fuga de gas", service: "Gasfitería", escalated_at: "2026-09-27T17:00:00Z", created_at: "2026-09-27T16:50:00Z" }],
    } as unknown as ConversationThread);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} initialTab="conversations" />);
    expect(await screen.findByRole("dialog", { name: "Emergencia pendiente de atención" })).toBeInTheDocument();
    expect(screen.queryByText("No hay mensajes")).toBeNull();
  });

  it("dismissing the gate keeps the preview locked without acknowledging", async () => {
    vi.mocked(acknowledgeEmergencyCase).mockResolvedValue({ ok: true, acknowledged: true, case: {} } as never);
    vi.mocked(getConversation).mockResolvedValue({
      conversation: ficha.history.conversations[0],
      messages: [],
      messages_total: 0,
      content_locked: true,
      pending_emergencies: [{ id: 2, summary: "Fuga de gas", service: "Gasfitería", escalated_at: null, created_at: null }],
    } as unknown as ConversationThread);
    render(<ClientFicha customerId={7} data={ficha} memories={memories} initialTab="conversations" />);
    const dialog = await screen.findByRole("dialog", { name: "Emergencia pendiente de atención" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Volver" }));
    expect(screen.queryByRole("dialog", { name: "Emergencia pendiente de atención" })).toBeNull();
    expect(acknowledgeEmergencyCase).not.toHaveBeenCalled();
    expect(screen.getByText("Reconoce la emergencia para ver los mensajes de esta conversación.")).toBeInTheDocument();
    expect(screen.queryByText("No hay mensajes")).toBeNull();
  });
});
