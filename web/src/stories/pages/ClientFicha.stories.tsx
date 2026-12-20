import type { Meta, StoryObj } from "@storybook/react";
import type { ClientFichaResponse } from "../../types";
import { ClientFicha } from "../../components/pages/ClientFicha";
import { clients } from "./_shared/mockData/clients";
import { memories } from "./_shared/mockData/memories";
import { NewCycleConfirmationDialog } from "../../components/shared/NewCycleConfirmationDialog";

const customer = clients[0];

const appointment = {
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
  calendar_status: "synced",
  calendar_error: null,
};

const ficha: ClientFichaResponse = {
  customer,
  history: {
    conversations: [{ id: 41, state: "human", summary: "Coordinar visita por calefón", created_at: "2026-07-15T12:00:00Z", closed_at: null }],
    cases: [{ id: 8, conversation_id: 41, customer_id: customer.id, created_at: "2026-07-15T12:00:00Z", service: "Reparación calefón", amount: null, priority: "alta", status: "abierto", emergency: false, responsible_id: 3, summary: "El equipo no enciende", escalated_at: null, closed_at: null, acknowledged_at: null, ack_by: null, is_open: true }],
    messages: [{ id: 91, conversation_id: 41, direction: "inbound", msg_type: "text", text: "Hola, mi calefón no enciende hace dos días", media_url: null, created_at: "2026-07-15T12:00:00Z" }],
    messages_total: 1,
    appointments: [appointment],
    appointments_total: 1,
    upcoming_appointments: [appointment],
    conversations_total: 1,
  },
  notes: [{ id: 3, customer_id: customer.id, note: "Confirmar por WhatsApp antes de la visita.", author: "operador", created_at: "2026-09-11T12:00:00Z" }],
  memo: "",
  states: ["nuevo", "contactado", "pendiente", "agendado", "en_evaluacion", "finalizado", "cancelado", "postventa"],
  users: [{ id: 3, username: "operador" }],
};

/** The reference's previous case, so `Casos anteriores` is exercised rather than empty. */
const previousCase = {
  ...ficha.history.cases[0],
  id: 4,
  service: "Visita de diagnóstico",
  priority: "alta",
  status: "escalado",
  responsible_id: null,
  is_open: false,
  amount: null,
  closed_at: "2026-09-08T12:00:00Z",
};

/** Local instants, so every story prints the reference's 24-hour clock whatever the machine's zone. */
const visitAt = (id: number, startsAt: Date, status: string) => ({
  ...appointment,
  id,
  service: "Mantención de calefón",
  starts_at: startsAt.toISOString(),
  ends_at: startsAt.toISOString(),
  duration_minutes: 60,
  status,
});

const visitsFicha: ClientFichaResponse = {
  ...ficha,
  history: {
    ...ficha.history,
    upcoming_appointments: [visitAt(5, new Date(2026, 8, 28, 12, 0), "booked"), visitAt(6, new Date(2026, 9, 5, 9, 0), "booked")],
    appointments: [visitAt(7, new Date(2026, 8, 6, 11, 0), "no_show")],
    appointments_total: 1,
  },
};

/** T8 — S10 *Casos*: `Casos del cliente` beside `Datos del cliente`, `Casos anteriores` under both. */
export function CasesTab() {
  return <ClientFicha data={{ ...ficha, history: { ...ficha.history, cases: [ficha.history.cases[0], previousCase] } }} memories={memories} initialTab="cases" />;
}

/** T9 — S10 *Visitas* and S11: bold date over the 24-hour clock, `Reprogramar` in the row. */
export function VisitsTab() {
  return <ClientFicha data={visitsFicha} memories={memories} initialTab="visits" />;
}

export function UnansweredEmergency() {
  return <ClientFicha data={{ ...ficha, history: { ...ficha.history, cases: [{ ...ficha.history.cases[0], emergency: true }] } }} memories={memories} />;
}

export function ClientFichaView() {
  return <ClientFicha data={ficha} memories={memories} />;
}

/** Twelve visits and twelve conversations: the history pages instead of growing without a bound. */
export function PagedHistory() {
  const appointments = Array.from({ length: 12 }, (_, index) => ({
    ...appointment,
    id: 100 + index,
    service: `Visita ${index + 1}`,
    starts_at: new Date(Date.UTC(2026, 5, 30 - index, 12)).toISOString(),
    ends_at: new Date(Date.UTC(2026, 5, 30 - index, 13)).toISOString(),
  }));
  const conversations = Array.from({ length: 12 }, (_, index) => ({
    id: 200 + index,
    state: "closed",
    summary: `Conversación ${index + 1}`,
    created_at: new Date(Date.UTC(2026, 5, 30 - index, 9)).toISOString(),
    closed_at: null,
  }));
  return (
    <ClientFicha
      data={{
        ...ficha,
        history: {
          ...ficha.history,
          conversations: conversations.slice(0, 10),
          conversations_total: 12,
          appointments: appointments.slice(0, 10),
          appointments_total: 12,
          upcoming_appointments: [appointment],
        },
      }}
      memories={memories}
    />
  );
}

/** Captured rows replace the prose value inside the existing `Datos capturados` block. */
export function CapturedData() {
  return (
    <ClientFicha
      data={{
        ...ficha,
        history: {
          ...ficha.history,
          cases: [{
            ...ficha.history.cases[0],
            summary: "Motivo: calefón no enciende. Datos capturados: revisar antes del invierno. Siguiente paso: coordinar visita.",
            captured: {
              name: "Marcela Fuentes",
              email: "marcela@example.com",
              phone: "+56 9 1111 2222",
              comuna: "Providencia",
              address: "Av. Los Robles 123, Depto 4B, Providencia",
              equipment: "Calefón Splendid",
              failure: "No enciende desde hace dos días.\nPide revisión antes del invierno.",
            },
          }],
        },
      }}
      memories={memories}
    />
  );
}

/** A memo stored before F2a (S5) still opens with `Cliente: <name> (telefono <phone>)` and a raw
 *  captured dump: the card has to drop the identity at presentation and keep the report. */
export function LegacyMemo() {
  const legacy = {
    ...memories.find((memory) => memory.topic_key === "customer_memo")!,
    contenido:
      "Cliente: Marcela Fuentes (telefono +56 9 1111 1111)\nConversacion 41, turno 1\nIntencion: revisar el calefon\nClasificacion del caso: gasfiteria\nDatos capturados: comuna Nunoa\nCliente: prefiere contacto por la tarde.",
  };
  return <ClientFicha data={ficha} memories={[legacy, ...memories.filter((memory) => memory.topic_key !== "customer_memo")]} />;
}

export function NoMemo() {
  return <ClientFicha data={ficha} memories={memories.filter((memory) => memory.topic_key !== "customer_memo")} />;
}

/** Calendar-sync failure with a recoverable retry, on the populated ficha. Exported for tests. */
export function ClientFichaCalendarFailure({ onRetryCalendar }: { onRetryCalendar?: (id: number) => void } = {}) {
  return (
    <ClientFicha
      data={{ ...ficha, history: { ...ficha.history, appointments: [{ ...appointment, calendar_status: "error", calendar_error: "Calendar provider unavailable." }] } }}
      memories={memories}
      onRetryCalendar={onRetryCalendar}
    />
  );
}

/** Loading with no payload at all. Exported for tests. */
export function ClientFichaLoading() {
  return <ClientFicha state="loading" />;
}

/** A failed read with the last payload still readable. Exported for tests. */
export function ClientFichaError() {
  return <ClientFicha data={ficha} memories={memories} state="error" />;
}

/** Permission denied. Exported for tests. */
export function ClientFichaDenied() {
  return <ClientFicha data={ficha} memories={memories} state="denied" />;
}

/** Archived customer with the restore action available. Exported for tests. */
export function ArchivedClientFicha() {
  return <ClientFicha data={{ ...ficha, customer: { ...customer, archived_at: "2026-09-01T12:00:00Z" } }} memories={memories} />;
}

const meta = {
  title: "pages/ClientFicha",
  parameters: {
    layout: "fullscreen",
    docs: {
      description: {
        component:
          "Ficha de cliente en dos regiones: rail de resumen (identidad + estado) e historial. " +
          "Los estados de lectura, el fallo de sincronización de calendario y su reintento son parte de la matriz.",
      },
    },
  },
  excludeStories: ["ClientFichaView", "NoMemo", "ClientFichaCalendarFailure", "ClientFichaLoading", "ClientFichaError", "ClientFichaDenied", "UnansweredEmergency", "ArchivedClientFicha", "PagedHistory", "CasesTab", "VisitsTab", "LegacyMemo"],
} satisfies Meta;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { render: () => <ClientFichaView /> };
export const ActiveUnansweredEmergency: Story = { render: () => <UnansweredEmergency /> };
export const NoMemoState: Story = { render: () => <NoMemo /> };
export const LegacyMemoState: Story = { render: () => <LegacyMemo /> };
export const CalendarSyncFailure: Story = { render: () => <ClientFichaCalendarFailure /> };
export const Loading: Story = { render: () => <ClientFichaLoading /> };
export const ErrorState: Story = { render: () => <ClientFichaError /> };
export const Denied: Story = { render: () => <ClientFichaDenied /> };
export const Archived: Story = { render: () => <ArchivedClientFicha /> };
export const PagedVisitAndConversationHistory: Story = { render: () => <PagedHistory /> };
export const Casos: Story = { render: () => <CasesTab /> };
export const Visitas: Story = { render: () => <VisitsTab /> };
export const MergeNewCycleConfirmation: Story = {
  render: () => (
    <NewCycleConfirmationDialog
      open
      operation="merge"
      serverMessage="El cliente superviviente tiene su ciclo de atención finalizado y la fusión iniciará un nuevo ciclo de atención. ¿Desea continuar?"
      customerName={customer.name}
      customerState="finalizado"
      onCancel={() => {}}
      onConfirm={() => {}}
    />
  ),
};
export const CaseReopenNewCycleConfirmation: Story = {
  render: () => (
    <NewCycleConfirmationDialog
      open
      operation="case_reopen"
      serverMessage="Este caso pertenece a un cliente finalizado. Al reabrirlo, el cliente volverá a tener atención activa. Se conservará el historial del caso."
      customerName={customer.name}
      caseLabel="#8 · Reparación calefón"
      customerState="finalizado"
      onCancel={() => {}}
      onConfirm={() => {}}
    />
  ),
};
