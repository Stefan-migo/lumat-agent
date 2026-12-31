import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { Archive, ArrowLeftRight, BriefcaseBusiness, CalendarDays, CalendarX, CircleAlert, Clock3, Copy, Check, ChevronDown, ChevronRight, FileText, Home, Mail, MapPin, MessageSquare, NotebookPen, Pencil, Phone, ShieldCheck, Smartphone, Thermometer, UserRound, Trash2, X, Bot, ArrowDownLeft, ArrowUpRight } from "lucide-react";
import { acknowledgeCase as acknowledgeEmergencyCase, addClientNote, ApiError, apiFetch, archiveCase, archiveCustomer, cancelAppointment, changeClientState, closeAppointment, createClientEquipment, confirmClientEquipment, deleteClientNote, fetchClients, getConversation, getCustomerImpact, listClientEquipment, listLinkedEquipmentMentions, linkClientEquipment, mergeClient, postJson, previewClientMerge, requestId, resolveMemoryRelation, unarchiveCase, unarchiveCustomer, updateCaseAmount, updateClientEquipment, updateClientNote, updateCustomerConsent, updateCustomerProfile, type CustomerEquipmentUpdate } from "../../api";
import { useAsyncData, type AsyncDataState } from "../../hooks/useAsyncData";
import type { Appointment, ClientFichaResponse, ClientMergePreview, Customer, CustomerEquipment, CustomerProfileUpdateRequest, CustomerState, ImpactCounts, Memory, MemoryRelation, MemoryRelationKind, MemoriesResponse, PendingMemoryRelationsResponse } from "../../types";
import { ClientMemories } from "../domain/ClientMemories";
import { pathForRoute } from "../domain/panelRoutes";
import { Badge, type BadgeTone } from "../primitives/Badge";
import { Avatar } from "../primitives/Avatar";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Combobox } from "../primitives/Combobox";
import { Dialog } from "../primitives/Dialog";
import { Input } from "../primitives/Input";
import { Menu } from "../primitives/Menu";
import { Select } from "../primitives/Select";
import { Textarea } from "../primitives/Textarea";
import { Tabs } from "../primitives/Tabs";
import { Pagination } from "../primitives/Pagination";
import { useToast } from "../primitives/Toast";
import "./ClientFichaDialogs.css";
import { DataTable, type Column } from "../shared/DataTable";
import { EmptyState } from "../shared/EmptyState";
import { PageFrame } from "../shared/PageFrame";
import { StateMessage } from "../shared/StateMessage";
import { EmergencyGateDialog } from "./EmergencyGateDialog";
import { Markdown } from "../shared/Markdown";
import { ConversationSummary, parseSummary, withoutClientIdentity } from "../shared/ConversationSummary";
import { capturedDifferenceRows, capturedUpdatePayload, type CapturedDifferenceRow } from "../shared/capturedFields";
import { plainSummary } from "../shared/markdownText";
import { AppointmentClosureDialog, type AppointmentClosureOutcome } from "../shared/AppointmentClosureDialog";
import { NewCycleConfirmationDialog, apiErrorInfo } from "../shared/NewCycleConfirmationDialog";
import {
  appointmentStatusLabel,
  appointmentStatusTone,
  caseStatusLabel,
  caseStatusTone,
  conversationLabel,
  customerStateLabel,
  customerStateTone,
  directionLabel,
} from "../shared/toneMaps";

const DATE_FORMAT = new Intl.DateTimeFormat("es-CL", { dateStyle: "short" });
const IDENTITY_DATE_FORMAT = new Intl.DateTimeFormat("es-CL", { day: "numeric", month: "short", year: "numeric" });
const CLP_FORMAT = new Intl.NumberFormat("es-CL", { style: "currency", currency: "CLP", maximumFractionDigits: 0 });
const MESSAGE_PREVIEW = 10;
const HISTORY_PAGE_SIZE = 10;
const EQUIPMENT_PREVIEW_LIMIT = 5;
const INVALID_AMOUNT_MESSAGE = "Ingresa un monto CLP válido y no negativo";
const ARCHIVED_CASE_REOPEN_COPY = "Para reabrir este caso debes desarchivar el cliente desde su ficha. Desarchivar no reabre el ciclo de atención.";
/** `undefined` = the typed text is not a non-negative CLP amount; `null` = clear the stored amount. */
const parseCaseAmount = (raw: string): number | null | undefined => {
  const text = raw.trim();
  if (text === "") return null;
  const parsed = Number(text);
  if (!Number.isFinite(parsed) || parsed < 0) return undefined;
  return parsed;
};
// Stored allowlist values, spelled as the capture intent writes them. Legacy rows and old captures
// arrive accented or recased, so the label lookup normalizes before matching instead of rendering
// the raw string.
const EQUIPMENT_TYPE_LABELS: Record<string, string> = { calefont: "Calefont", caldera: "Caldera", calefaccion: "Sistema de calefacción" };
/** Spellings whose normalized form is not an allowlist key; the operator word keeps the accent. */
const EQUIPMENT_TYPE_ALIASES: Record<string, string> = { calefon: "calefont" };
const normalizeEquipmentType = (value: string) => value.trim().toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
const equipmentTypeLabel = (value: string) => {
  const normalized = normalizeEquipmentType(value);
  return EQUIPMENT_TYPE_LABELS[EQUIPMENT_TYPE_ALIASES[normalized] ?? normalized] ?? value;
};
const MERGE_COUNT_LABELS: Record<keyof ClientMergePreview["moved"], string> = { conversations: "conversaciones", cases: "casos", customer_notes: "notas", customer_equipment: "equipos", appointments: "visitas" };
const ARCHIVED_MERGE_COPY = "Uno de los clientes está archivado. Debes desarchivar explícitamente el cliente desde su ficha antes de fusionar; desarchivarlo no reabre el ciclo de atención.";
const FICHA_TABS = [{ id: "summary", label: "Resumen" }, { id: "cases", label: "Casos" }, { id: "visits", label: "Visitas" }, { id: "conversations", label: "Conversaciones" }];

const formatDate = (value: string | null | undefined) => (value ? DATE_FORMAT.format(new Date(value)) : "—");
const formatIdentityDate = (value: string | null | undefined) => (value ? IDENTITY_DATE_FORMAT.format(new Date(value)).replace(".", "") : "—");
const TIME_FORMAT = new Intl.DateTimeFormat("es-CL", { hour: "2-digit", minute: "2-digit", hour12: false });
const CONVERSATION_TONES: Record<string, BadgeTone> = { bot: "success", human: "neutral", closed: "neutral", pending: "warning", escalated: "danger" };
const MESSAGE_TYPE_LABELS: Record<string, string> = { text: "Texto", image: "Imagen", audio: "Audio", video: "Video", document: "Documento" };
const messageTypeLabel = (value: string) => MESSAGE_TYPE_LABELS[value] ?? value;
const messageWhen = (value: string | null | undefined) => value ? `${formatIdentityDate(value)} · ${TIME_FORMAT.format(new Date(value))}` : "—";
/**
 * S10 — the reference closes each card with a plain count (`Mostrando 1 caso anterior`,
 * `Mostrando 1 visita del historial.`). A list that really pages keeps its range instead, because
 * a bare count would hide that more rows exist behind the pagination control.
 */
const referenceCount = (total: number, pageCount: number, range: string, singular: string, plural: string) =>
  pageCount > 1 ? range : `Mostrando ${total} ${total === 1 ? singular : plural}`;

// Visitas tab: the date cell mirrors the reference (bold day/month/year + muted clock time),
// the service is a drill-down link rendered as plain text, and the row action lives in a `...` menu.
const visitWhenCell = (row: Appointment) => (
  <div className="client-ficha__visit-when"><strong>{formatIdentityDate(row.starts_at)}</strong><span><Clock3 aria-hidden="true" />{TIME_FORMAT.format(new Date(row.starts_at))}</span></div>
);
const visitServiceCell = (row: Appointment) => (
  <a className="table__resource-name" href={pathForRoute({ view: "agenda", appointmentId: row.id })}>{row.service}</a>
);
const VISIT_COLUMNS: Column<Appointment>[] = [
  { key: "date", header: "Fecha y hora", render: visitWhenCell },
  { key: "service", header: "Servicio", render: visitServiceCell },
  { key: "status", header: "Estado", render: (row) => <Badge tone={appointmentStatusTone(row.status)}>{appointmentStatusLabel(row.status)}</Badge> },
];

export interface ClientFichaProps {
  customerId?: number;
  /** Ficha tab to open with (deep link from a conversation's "Ver caso"). */
  initialTab?: string;
  data?: ClientFichaResponse;
  memories?: Memory[];
  isSaving?: boolean;
  onRetryCalendar?: (appointmentId: number) => void;
  /** Controlled read state, so the state matrix is renderable in stories and tests
   *  without a request. A controlled state also disables the fetch. */
  state?: FichaState;
}

type FichaState = AsyncDataState | "fatal-error";
type Feedback = { tone: "success" | "danger"; title: string; detail?: string };
type FichaCase = ClientFichaResponse["history"]["cases"][number];
type CaseEditBody = { status: string; responsible_id: number | null; amount?: number | null };
type CaseEditRequest = { caseId: number; payloadKey: string; requestId: string };
type CaseReopenConfirmation = { caseId: number; requestId: string; body: CaseEditBody; message?: string; customerState?: string };
type MergeConfirmation = { currentId: number; otherId: number; requestId: string; message?: string; customerState?: string };
type MergeRequest = { currentId: number; otherId: number; requestId: string };

function stateMessage(state: FichaState) {
  if (state === "loading") return <StateMessage tone="info" role="status" spinner title="Cargando ficha" />;
  if (state === "denied") return <StateMessage tone="danger" role="alert" title="No tienes permiso para ver este panel" />;
  if (state === "error" || state === "fatal-error") {
    return <StateMessage tone="danger" role="alert" title="No pudimos cargar la ficha" detail="Reintenta para recuperar los datos." />;
  }
  return null;
}

/** Feedback belongs beside the control that caused it, not in the page banner. */
function LocalFeedback({ feedback }: { feedback: Feedback | null }) {
  if (!feedback) return null;
  return <StateMessage tone={feedback.tone} role={feedback.tone === "danger" ? "alert" : "status"} title={feedback.title} detail={feedback.detail} />;
}

/** Where a captured value came from. The case payload carries no per-field capture timestamp —
 *  `captured` is a flat `{field: text}` map — so the row names the conversation it was captured in
 *  rather than inventing a date for it. */
const capturedOrigin = (conversationId: number | null | undefined) => conversationId === null || conversationId === undefined
  ? "Origen no registrado"
  : `Conversación #${conversationId}`;

/**
 * S5 (F2b): `Datos capturados` as a difference against the ficha, not a copy of it. Only what the
 * record does not already say is listed, each row states where it was captured, and one action
 * writes exactly those values back through the existing client `PATCH`.
 */
function CapturedDifference({ rows, origin, pending, feedback, onApply }: {
  rows: CapturedDifferenceRow[];
  origin: string;
  pending: boolean;
  feedback: Feedback | null;
  onApply: () => void;
}) {
  const writable = rows.filter((row) => row.update !== null);
  // The phone is a difference like any other, but the client PATCH does not take it: a row we
  // cannot write says where it is written instead of offering an action that would fail.
  const lockedPhone = rows.some((row) => row.counterpart && row.update === null);
  return <div className="client-ficha__captured-diff">
    <p className="field__helper">Solo lo que difiere de la ficha</p>
    <dl className="conversation-summary__segments">{rows.map((row) => <div className="conversation-summary__segment" key={row.field}>
      <dt className="conversation-summary__label">{row.label}</dt>
      <dd className="conversation-summary__value">{row.value}
        <div className="field__helper">{row.counterpart ? `Ficha: ${row.current ?? "sin registrar"} · ${origin}` : origin}</div>
      </dd>
    </div>)}</dl>
    {lockedPhone ? <p className="field__helper">El teléfono se actualiza desde la identidad del cliente.</p> : null}
    {writable.length ? <div className="client-ficha__captured-actions">
      <span className="field__helper">Se guardan solo los valores que difieren de la ficha.</span>
      <Button variant="secondary" disabled={pending} onClick={onApply}>{pending ? "Actualizando…" : "Actualizar ficha"}</Button>
    </div> : null}
    <LocalFeedback feedback={feedback} />
  </div>;
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await navigator.clipboard?.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };
  return <span className="client-ficha__copy"><Button className="client-ficha__copy-button" aria-label={label} onClick={() => void copy()}>{copied ? <Check /> : <Copy />}</Button>{copied ? <span className="client-ficha__copy-hint" role="status">Copiado</span> : null}</span>;
}

/** A data surface only when there is data: an empty DataTable already renders its own
 *  `.empty-state` surface, and nesting the two would be card-on-card. */
function surfaceClass(rowCount: number) {
  return rowCount > 0 ? "data-region" : undefined;
}
const priorityLabel = (priority: string | null) => priority ? priority.charAt(0).toUpperCase() + priority.slice(1) : "—";
/**
 * F3 (S6) — one status vocabulary across three entities, one badge presentation and one tone
 * mapping: warning = needs attention now, danger = escalated, success = confirmed outcome,
 * neutral = routine. `open` / `closed` are the raw values classification still stores, so the
 * scale reads them through the same words as `abierto` / `cerrado` instead of leaking the enum.
 */
const CASE_STATUS_ALIASES: Record<string, string> = { open: "abierto", closed: "cerrado" };
const caseScaleLabel = (status: string) => caseStatusLabel(CASE_STATUS_ALIASES[status] ?? status);
const caseScaleTone = (status: string) => caseStatusTone(CASE_STATUS_ALIASES[status] ?? status);
/** The case priority scale, in the words the classification contract already writes. */
const PRIORITY_OPTIONS = [{ value: "urgente", label: "Urgente" }, { value: "alta", label: "Alta" }, { value: "media", label: "Media" }, { value: "baja", label: "Baja" }];
const PRIORITY_LABELS: Record<string, string> = { urgente: "Urgente", alta: "Alta", media: "Media", normal: "Normal", baja: "Baja" };
const PRIORITY_TONES: Record<string, BadgeTone> = { urgente: "danger", alta: "warning", media: "neutral", normal: "neutral", baja: "neutral" };
const priorityText = (priority: string | null) => priority ? PRIORITY_LABELS[priority.trim().toLowerCase()] ?? priorityLabel(priority) : "Sin definir";
const priorityTone = (priority: string | null): BadgeTone => priority ? PRIORITY_TONES[priority.trim().toLowerCase()] ?? "neutral" : "neutral";
/** Terminal states close the customer and can be rejected while open work exists (DESIGN_SYSTEM,
 *  Clientes: “blocking customer-state changes”): only they ask for confirmation, and each names its
 *  own consequence instead of one generic warning. */
const BLOCKING_CUSTOMER_STATES: Record<string, { title: string; consequence: string }> = {
  finalizado: {
    title: "Finalizar cliente",
    consequence: "El cliente dejará de aparecer como trabajo en curso; el panel no vuelve a abrir la ficha sola y el historial queda como referencia.",
  },
  cancelado: {
    title: "Cancelar cliente",
    consequence: "La atención se cierra como cancelada: el cliente dejará de aparecer como trabajo en curso y sus casos abiertos y visitas reservadas bloquean el cambio.",
  },
  postventa: {
    title: "Pasar a postventa",
    consequence: "La atención activa se cierra y el trabajo queda como garantía o cobertura posterior.",
  },
};

/**
 * The reference prints the case title in sentence case. Only the first letter is raised so an
 * operator's own wording and capitals ("Reparación de calefón") are never rewritten.
 */
const sentenceCase = (value: string) => {
  const text = value.trim();
  return text ? text.charAt(0).toLocaleUpperCase("es-CL") + text.slice(1) : text;
};
/** Where the motive sentence ends and another labelled section starts. */
const SUMMARY_SECTION_TAIL = /[\s,;.!?](?:clasificaci[oó]n|siguiente paso|datos capturados|escalada|intenci[oó]n|conversaci[oó]n)\s*:/iu;
/** A leading section label that is not part of the sentence itself. */
const SUMMARY_SECTION_HEAD = /^(?:datos capturados|clasificaci[oó]n(?: del caso)?|siguiente paso|conversaci[oó]n|escalada|intenci[oó]n)\s*:\s*/iu;
/**
 * One sentence of narrative for the case card (S2). The motive is read from its own segment, so the
 * narrative reads the same whether the summary was stored before F2a (identity block first) or after
 * it: the card prints the client in `Datos del cliente`, never a second time inside the case.
 * Everything the parse drops stays reachable in the captured-data disclosure, so nothing is lost.
 */
const caseNarrative = (summary: string | null | undefined): string | null => {
  if (!summary) return null;
  const motive = parseSummary(summary).find((segment) => segment.label === "Motivo");
  let text = motive ? motive.value : plainSummary(withoutClientIdentity(summary));
  const tail = text.search(SUMMARY_SECTION_TAIL);
  if (tail !== -1) text = text.slice(0, tail);
  const sentence = (text.split(/(?<=[.!?])\s+/u)[0] ?? "").replace(SUMMARY_SECTION_HEAD, "");
  return sentence.trim().replace(/[.;,:\s]+$/u, "") || null;
};

export function ClientFicha({ customerId, initialTab, data: controlledData, memories: controlledMemories, onRetryCalendar, state: controlledState }: ClientFichaProps) {
  const [activeTab, setActiveTab] = useState(initialTab ?? "summary");
  const toast = useToast();
  const [archivedCasePage, setArchivedCasePage] = useState(1);
  const [appointmentsPage, setAppointmentsPage] = useState(1);
  const [conversationsPage, setConversationsPage] = useState(1);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [memoriesOpen, setMemoriesOpen] = useState(false);
  const [caseEditTarget, setCaseEditTarget] = useState<FichaCase | null>(null);
  const [retryingCalendarId, setRetryingCalendarId] = useState<number | null>(null);
  const [refreshed, setRefreshed] = useState<{ ficha: ClientFichaResponse; memories: Memory[]; pendingRelations: MemoryRelation[] } | null>(null);
  const [pendingCustomerState, setPendingCustomerState] = useState<CustomerState | null>(null);
  const [note, setNote] = useState("");
  const [noteComposerOpen, setNoteComposerOpen] = useState(false);
  const [editingNote, setEditingNote] = useState<{ id: number; note: string } | null>(null);
  const [deletingNote, setDeletingNote] = useState<number | null>(null);
  const [copiedNoteId, setCopiedNoteId] = useState<number | null>(null);
  const [mutation, setMutation] = useState<"state" | "note" | null>(null);
  const [stateFeedback, setStateFeedback] = useState<Feedback | null>(null);
  const [noteFeedback, setNoteFeedback] = useState<Feedback | null>(null);
  const [caseFeedback, setCaseFeedback] = useState<Feedback | null>(null);
  const [evaluationMutation, setEvaluationMutation] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archiveCustomerId, setArchiveCustomerId] = useState<number | null>(null);
  const [archiveImpact, setArchiveImpact] = useState<ImpactCounts | null>(null);
  const archiveRequestRef = useRef(0);
  // R3-003: a pending archive-impact check must never resolve onto another customer.
  const activeCustomerIdRef = useRef<number | undefined>(customerId);
  activeCustomerIdRef.current = customerId;
  const [profile, setProfile] = useState({ name: "", email: "", comuna: "", address: "" });
  const [caseEdit, setCaseEdit] = useState({ status: "", responsibleId: "", amount: "" });
  const [caseEditBusy, setCaseEditBusy] = useState(false);
  const [caseReopenConfirmation, setCaseReopenConfirmation] = useState<CaseReopenConfirmation | null>(null);
  const [caseReopenFeedback, setCaseReopenFeedback] = useState<{ title: string; detail?: string } | null>(null);
  const caseEditBusyRef = useRef(false);
  const caseEditRequestRef = useRef<CaseEditRequest | null>(null);
  const [profileFeedback, setProfileFeedback] = useState<Feedback | null>(null);
  const [consentFeedback, setConsentFeedback] = useState<Feedback | null>(null);
  const [archiveFeedback, setArchiveFeedback] = useState<Feedback | null>(null);
  const [customerMutation, setCustomerMutation] = useState<"profile" | "consent" | "archive" | null>(null);
  const [equipmentRefresh, setEquipmentRefresh] = useState(0);
  const [equipmentExpanded, setEquipmentExpanded] = useState(false);
  const [equipmentLinkTarget, setEquipmentLinkTarget] = useState<CustomerEquipment | null>(null);
  const [equipmentLinkSelection, setEquipmentLinkSelection] = useState("");
  const [equipmentHistoryTarget, setEquipmentHistoryTarget] = useState<number | null>(null);
  const [equipmentMentionHistory, setEquipmentMentionHistory] = useState<CustomerEquipment[]>([]);
  const [equipmentLinkMutation, setEquipmentLinkMutation] = useState(false);
  const [equipmentOpen, setEquipmentOpen] = useState(false);
  const [editingEquipment, setEditingEquipment] = useState<CustomerEquipment | null>(null);
  const [equipmentForm, setEquipmentForm] = useState<CustomerEquipmentUpdate>({ equipment_type: "", brand: "", model: "", age: "", details: "" });
  const [equipmentMutation, setEquipmentMutation] = useState(false);
  const [equipmentFeedback, setEquipmentFeedback] = useState<Feedback | null>(null);
  const [mergeOpen, setMergeOpen] = useState(false);
  const [mergeClients, setMergeClients] = useState<Customer[]>([]);
  const [mergeOtherId, setMergeOtherId] = useState("");
  const [mergePreview, setMergePreview] = useState<ClientMergePreview | null>(null);
  const [mergeFeedback, setMergeFeedback] = useState<Feedback | null>(null);
  const [mergeLoading, setMergeLoading] = useState(false);
  const [mergeConfirmation, setMergeConfirmation] = useState<MergeConfirmation | null>(null);
  const [mergeConfirmationFeedback, setMergeConfirmationFeedback] = useState<{ title: string; detail?: string } | null>(null);
  const mergeBusyRef = useRef(false);
  const mergeRequestRef = useRef<MergeRequest | null>(null);
  const [mergedCustomerId, setMergedCustomerId] = useState<number | null>(null);
  const fichaCustomerId = mergedCustomerId ?? customerId;
  // S6 (F3) — the case card edits one field at a time, in position: the responsible is the
  // dropdown, the monto is the CLP field and the priority is the chip. Each control owns its
  // pending flag and its own feedback, so a slow save never freezes the other two.
  const [responsibleOverride, setResponsibleOverride] = useState<{ caseId: number; userId: number | null } | null>(null);
  const [responsibleMutation, setResponsibleMutation] = useState(false);
  const [responsibleFeedback, setResponsibleFeedback] = useState<Feedback | null>(null);
  const [responsibleUndo, setResponsibleUndo] = useState<{ caseId: number; userId: number | null } | null>(null);
  const [amountEdit, setAmountEdit] = useState<{ caseId: number; value: string } | null>(null);
  const [amountMutation, setAmountMutation] = useState(false);
  const [amountFeedback, setAmountFeedback] = useState<Feedback | null>(null);
  // The value the write already saved, kept until a successful read confirms it, so a failed ficha
  // reload cannot rewind the card to the stored amount (audit finding, F4 follow-up).
  const [amountOverride, setAmountOverride] = useState<{ caseId: number; amount: number | null } | null>(null);
  // Enter and Escape already decided the field, so the blur they cause must not save twice.
  const amountBlurSkip = useRef(false);
  const [priorityOverride, setPriorityOverride] = useState<{ caseId: number; priority: string } | null>(null);
  const [priorityMutation, setPriorityMutation] = useState(false);
  const [priorityFeedback, setPriorityFeedback] = useState<Feedback | null>(null);
  // F2b (S5): one pending write for the captured difference view, kept apart from the profile
  // dialog's own mutation so neither control freezes the other.
  const [capturedMutation, setCapturedMutation] = useState(false);
  const [capturedFeedback, setCapturedFeedback] = useState<Feedback | null>(null);
  const [visitCancelTarget, setVisitCancelTarget] = useState<Appointment | null>(null);
  const [visitCancelReason, setVisitCancelReason] = useState("");
  const [visitCloseTarget, setVisitCloseTarget] = useState<Appointment | null>(null);
  const [visitCloseOutcome, setVisitCloseOutcome] = useState<AppointmentClosureOutcome>("completed");
  const [visitMutation, setVisitMutation] = useState(false);
  const [visitFeedback, setVisitFeedback] = useState<Feedback | null>(null);
  const [selectedConversationId, setSelectedConversationId] = useState<number | null>(null);
  const [previewGateDismissed, setPreviewGateDismissed] = useState(false);
  const [previewGateBusy, setPreviewGateBusy] = useState(false);
  const [previewGateError, setPreviewGateError] = useState<string | null>(null);
  // S10 — the `Casos anteriores` card lists the previous cases directly, archived ones included,
  // instead of hiding rows behind a toggle the reference does not draw. The ficha therefore asks
  // for them on every read, so a tab switch never changes what the page has loaded.
  const fetchFicha = useCallback(async () => {
    if (fichaCustomerId === undefined) throw new Error("customer id is required");
    const [ficha, memoryResponse, pendingResponse] = await Promise.all([
      apiFetch<ClientFichaResponse>(`/panel/api/clients/${fichaCustomerId}?messages_limit=${MESSAGE_PREVIEW}&appointments_page=${appointmentsPage}&appointments_page_size=${HISTORY_PAGE_SIZE}&conversations_page=${conversationsPage}&conversations_page_size=${HISTORY_PAGE_SIZE}&include_archived_cases=true`),
      apiFetch<MemoriesResponse>(`/panel/api/clients/${fichaCustomerId}/memories`),
      apiFetch<PendingMemoryRelationsResponse>(`/panel/api/clients/${fichaCustomerId}/memory-relations/pending`),
    ]);
    return { ficha, memories: memoryResponse.memories, pendingRelations: pendingResponse.relations };
  }, [fichaCustomerId, appointmentsPage, conversationsPage]);
  // `useAsyncData` re-runs only on its numeric refresh key, so the customer and both page numbers
  // travel inside it; a page change must refetch, otherwise the Pagination control is inert.
  const historyRefreshKey = (mergedCustomerId ?? 0) * 1_000_000 + appointmentsPage * 1_000 + conversationsPage;
  const fetched = useAsyncData(fetchFicha, (controlledData === undefined || mergedCustomerId !== null) && controlledState === undefined, historyRefreshKey);
  const fetchEquipment = useCallback(async () => {
    if (fichaCustomerId === undefined) return [];
    return (await listClientEquipment(fichaCustomerId)).equipment;
  }, [fichaCustomerId]);
  const equipmentData = useAsyncData(fetchEquipment, fichaCustomerId !== undefined, equipmentRefresh + (mergedCustomerId ?? 0));
  const equipmentRows = equipmentData.data ?? [];
  const data = mergedCustomerId !== null ? fetched.data?.ficha : refreshed?.ficha ?? controlledData ?? fetched.data?.ficha;
  const caseCount = data?.history.cases.length ?? 0;
  const archivedCaseCount = Math.max(0, caseCount - Number(data?.history.cases.some((row) => row.is_open) ?? false));
  const archivedCasePageCount = Math.ceil(archivedCaseCount / 5);
  useEffect(() => setArchivedCasePage(1), [fichaCustomerId, caseCount]);
  useEffect(() => setArchivedCasePage((page) => Math.min(page, Math.max(1, archivedCasePageCount))), [archivedCasePageCount]);
  const memories = mergedCustomerId !== null ? fetched.data?.memories ?? [] : refreshed?.memories ?? controlledMemories ?? fetched.data?.memories ?? [];
  const pendingRelations = refreshed?.pendingRelations ?? fetched.data?.pendingRelations ?? [];
  const state: FichaState = controlledState ?? (controlledData ? "ready" : fetched.state);
  // The Mensajes card is scoped to one conversation: a selector picks it and we load that
  // thread's last `MESSAGE_PREVIEW` messages (the full thread lives behind `Abrir conversación`).
  const conversationList = data?.history.conversations ?? [];
  const defaultConversationId = conversationList.length ? conversationList[0].id : null;
  const activeConversationId = selectedConversationId ?? defaultConversationId;
  const conversationThread = useAsyncData(
    async () => activeConversationId === null ? null : await getConversation(activeConversationId, MESSAGE_PREVIEW),
    activeConversationId !== null,
    activeConversationId ?? 0,
  );
  useEffect(() => { setPreviewGateDismissed(false); setPreviewGateError(null); setPreviewGateBusy(false); }, [activeConversationId]);
  // F3 U9 (S3/S14, R3-003): the archive dialog and its in-flight impact belong to one customer;
  // navigating to another customer invalidates the request and closes the stale dialog.
  useEffect(() => {
    archiveRequestRef.current += 1;
    setArchiveOpen(false);
    setArchiveCustomerId(null);
    setArchiveImpact(null);
    setArchiveFeedback(null);
  }, [customerId]);

  if (!data) {
    return <PageFrame className="client-ficha-page" title="Ficha de cliente" subtitle="Datos, memoria y actividad del cliente" state={stateMessage(state)}><EmptyState title="Cargando ficha" /></PageFrame>;
  }

  const { customer, history } = data;
  const activeCase = history.cases.filter((row) => row.is_open).at(-1) ?? null;
  const archivedCases = history.cases.filter((row) => row.id !== activeCase?.id);
  const currentArchivedCasePage = Math.min(archivedCasePage, Math.max(1, archivedCasePageCount));
  const visibleArchivedCases = archivedCases.slice((currentArchivedCasePage - 1) * 5, currentArchivedCasePage * 5);
  const archivedRangeStart = archivedCases.length ? (currentArchivedCasePage - 1) * 5 + 1 : 0;
  const archivedRangeEnd = Math.min(currentArchivedCasePage * 5, archivedCases.length);
  const appointments = history.appointments ?? [];
  const upcomingAppointments = history.upcoming_appointments ?? [];
  const appointmentsTotal = history.appointments_total ?? appointments.length;
  const conversationsTotal = history.conversations_total ?? conversationList.length;
  const appointmentsPageCount = Math.max(1, Math.ceil(appointmentsTotal / HISTORY_PAGE_SIZE));
  const conversationsPageCount = Math.max(1, Math.ceil(conversationsTotal / HISTORY_PAGE_SIZE));
  const appointmentsRangeStart = appointmentsTotal ? (appointmentsPage - 1) * HISTORY_PAGE_SIZE + 1 : 0;
  const appointmentsRangeEnd = Math.min(appointmentsPage * HISTORY_PAGE_SIZE, appointmentsTotal);
  const conversationsRangeStart = conversationsTotal ? (conversationsPage - 1) * HISTORY_PAGE_SIZE + 1 : 0;
  const conversationsRangeEnd = Math.min(conversationsPage * HISTORY_PAGE_SIZE, conversationsTotal);
  const openCaseCount = history.cases.filter((row) => row.is_open).length;
  const futureAppointmentCount = upcomingAppointments.length;
  // F3 U9 / U3: the archival warning uses the shared impact projection; until it
  // loads (or if it fails) the locally loaded open work keeps the warning useful.
  const archiveImpactCounts: ImpactCounts = archiveImpact ?? {
    open_cases: openCaseCount,
    future_visits: futureAppointmentCount,
    active_conversations: 0,
    pending_commitments: 0,
    pending_notifications: 0,
    pending_automations: 0,
  };
  const archiveStatLabel = (count: number, singular: string, plural: string) => count === 1 ? singular : plural;
  const finishedAppointments = appointments;
  // "Turno" = the 1-based order of the message within the selected conversation. We load the
  // last `MESSAGE_PREVIEW` messages, so the first shown turn is offset by the thread length.
  const conversationMessages = conversationThread.data?.messages ?? [];
  const conversationTotal = conversationThread.data?.messages_total ?? 0;
  const previewPendingEmergencies = conversationThread.data?.pending_emergencies ?? [];
  const previewGateEmergency = previewPendingEmergencies[0] ?? null;
  const previewGateOpen = previewGateEmergency !== null && !previewGateDismissed;
  const acknowledgePreviewEmergency = async () => {
    if (!previewGateEmergency || previewGateBusy) return;
    setPreviewGateBusy(true);
    setPreviewGateError(null);
    try {
      const result = await acknowledgeEmergencyCase(previewGateEmergency.id);
      if (result?.acknowledged === false && !result.case?.acknowledged_at) setPreviewGateError("No pudimos reconocer la emergencia. Reintenta.");
      await conversationThread.retry();
    } catch (error) {
      setPreviewGateError(error instanceof Error ? error.message : "No pudimos reconocer la emergencia.");
    } finally {
      setPreviewGateBusy(false);
    }
  };
  const messageTurns = new Map<number, number>();
  conversationMessages.forEach((message, index) => messageTurns.set(message.id, conversationTotal - conversationMessages.length + index + 1));
  const retryCalendar = async (appointmentId: number) => {
    setRetryingCalendarId(appointmentId);
    try {
      await apiFetch(`/panel/api/appointments/${appointmentId}/calendar/sync`, { method: "POST" });
      onRetryCalendar?.(appointmentId);
    } finally {
      setRetryingCalendarId(null);
    }
  };
  const refresh = async () => {
    if (fichaCustomerId === undefined) return;
    const next = await fetchFicha();
    setRefreshed(next);
    // A successful read is the authority again: the values the writes saved have landed.
    setAmountOverride(null);
    setPriorityOverride(null);
  };
  const cancelVisit = async () => {
    if (!visitCancelTarget || visitMutation) return;
    setVisitMutation(true);
    setVisitFeedback(null);
    try {
      await cancelAppointment(visitCancelTarget.id, visitCancelReason.trim() || undefined);
      setVisitCancelTarget(null);
      setVisitCancelReason("");
      await refresh();
    } catch (error) { setVisitFeedback({ tone: "danger", title: "No se pudo cancelar la visita", detail: error instanceof Error ? error.message : undefined }); }
    finally { setVisitMutation(false); }
  };
  const closeVisit = async () => {
    if (!visitCloseTarget || visitMutation) return;
    setVisitMutation(true);
    setVisitFeedback(null);
    try {
      await closeAppointment(visitCloseTarget.id, visitCloseOutcome);
      setVisitCloseTarget(null);
      await refresh();
    } catch (error) { setVisitFeedback({ tone: "danger", title: "No se pudo registrar el resultado", detail: error instanceof Error ? error.message : "Intenta nuevamente." }); }
    finally { setVisitMutation(false); }
  };
  const visitRowMenu = (row: Appointment) => (
    <Menu trigger="icon" label={`Acciones de la visita #${row.id}`} items={[{ value: "reschedule", label: "Reprogramar", icon: CalendarDays }, { value: "cancel", label: "Cancelar visita", icon: X, tone: "danger" }, { value: "close", label: "Cerrar visita", icon: Check }]} onSelect={(value) => {
      if (value === "reschedule") window.location.href = pathForRoute({ view: "agenda", appointmentId: row.id });
      if (value === "cancel") { setVisitCancelReason(""); setVisitFeedback(null); setVisitCancelTarget(row); }
      if (value === "close") { setVisitCloseOutcome("completed"); setVisitFeedback(null); setVisitCloseTarget(row); }
    }} />
  );
  // S10 — `Reprogramar` with its calendar icon is the upcoming row's action, and the row menu stays
  // beside it; history rows carry the menu alone, exactly as the reference draws them.
  const visitRescheduleAction = (row: Appointment) => (
    <Button variant="secondary" onClick={() => { window.location.href = pathForRoute({ view: "agenda", appointmentId: row.id }); }}><CalendarDays aria-hidden="true" />Reprogramar</Button>
  );
  const visitUpcomingActions = (row: Appointment) => (
    <div className="client-ficha__row-actions">{visitRescheduleAction(row)}{visitRowMenu(row)}</div>
  );
  /** The row menu's action: the thread's own absolute link, so it can be shared from the ficha. */
  const copyConversationLink = async (conversationId: number) => {
    try {
      await navigator.clipboard?.writeText(new URL(pathForRoute({ view: "conversations", conversationId }), window.location.origin).href);
      toast.show("Enlace copiado");
    } catch {
      toast.show("No pudimos copiar el enlace", "danger");
    }
  };
  const openMerge = async () => {
    if (fichaCustomerId === undefined) return;
    mergeRequestRef.current = null;
    setMergeConfirmation(null);
    setMergeConfirmationFeedback(null);
    setMergeOpen(true);
    setMergeFeedback(null);
    setMergePreview(null);
    setMergeOtherId("");
    try { setMergeClients((await fetchClients({ includeArchived: true })).clients.filter((client) => client.id !== fichaCustomerId)); }
    catch (error) { setMergeFeedback({ tone: "danger", title: error instanceof ApiError ? error.detail : "No pudimos cargar los clientes" }); }
  };
  const selectMergeClient = async (otherId: string) => {
    mergeRequestRef.current = null;
    setMergeOtherId(otherId);
    setMergePreview(null);
    setMergeFeedback(null);
    setMergeConfirmation(null);
    setMergeConfirmationFeedback(null);
    if (!otherId || fichaCustomerId === undefined) return;
    try { setMergePreview(await previewClientMerge(fichaCustomerId, Number(otherId))); }
    catch (error) {
      const info = apiErrorInfo(error);
      const code = info?.code ?? "";
      if (info?.status === 409 && code === "customer_archived") {
        setMergeFeedback({ tone: "danger", title: "Cliente archivado", detail: info.message ?? ARCHIVED_MERGE_COPY });
        return;
      }
      if (info?.status === 409 && code === "request_id_reused") {
        setMergeFeedback({ tone: "danger", title: "La solicitud ya fue usada con otros datos", detail: info.message ?? "Actualiza la selección e inténtalo nuevamente." });
        return;
      }
      setMergeFeedback({ tone: "danger", title: error instanceof ApiError ? (info?.message ?? error.detail) : "No pudimos cargar la vista previa" });
    }
  };
  const mergeAttemptRequestId = (currentId: number, otherId: number): string => {
    const pending = mergeRequestRef.current;
    const value = pending && pending.currentId === currentId && pending.otherId === otherId
      ? pending.requestId
      : requestId();
    mergeRequestRef.current = { currentId, otherId, requestId: value };
    return value;
  };
  const submitMerge = async (currentId: number, otherId: number, confirmNewCycle: boolean, operation: "initial" | "confirm", requestIdValue: string) => {
    try {
      const { survivor } = await mergeClient(currentId, otherId, confirmNewCycle
        ? { confirm_new_cycle: true, request_id: requestIdValue }
        : { request_id: requestIdValue });
      mergeRequestRef.current = null;
      setMergeConfirmation(null);
      setMergeConfirmationFeedback(null);
      setMergeFeedback(null);
      if (mergePreview?.survivor_id === currentId) { await refresh(); setEquipmentRefresh((value) => value + 1); setMergeOpen(false); }
      else { setMergedCustomerId(survivor.id); setRefreshed(null); setMergeOpen(false); }
    } catch (error) {
      const info = apiErrorInfo(error);
      const code = info?.code ?? "";
      if (info?.status === 409 && code === "new_cycle_confirmation_required") {
        if (info.survivorId !== undefined && mergePreview?.survivor_id !== info.survivorId) {
          mergeRequestRef.current = null;
          setMergeConfirmation(null);
          setMergeConfirmationFeedback(null);
          setMergeFeedback({ tone: "danger", title: "La resolución de la fusión cambió", detail: info.message ?? "Revisa la vista previa actualizada y confirma nuevamente." });
          try { setMergePreview(await previewClientMerge(currentId, otherId)); }
          catch (previewError) {
            const previewInfo = apiErrorInfo(previewError);
            setMergeFeedback({ tone: "danger", title: previewError instanceof ApiError ? (previewInfo?.message ?? previewError.detail) : "No pudimos actualizar la vista previa" });
          }
          return;
        }
        setMergeConfirmation((pending) => pending && pending.currentId === currentId && pending.otherId === otherId
          ? { ...pending, requestId: pending.requestId || requestIdValue, message: info.message ?? pending.message, customerState: info.customerState ?? pending.customerState }
          : { currentId, otherId, requestId: requestIdValue, message: info.message, customerState: info.customerState });
        if (operation === "confirm") {
          setMergeConfirmationFeedback({ title: "No se pudo completar la fusión", detail: info.message ?? "Vuelve a intentarlo." });
        } else {
          setMergeConfirmationFeedback(null);
        }
        return;
      }
      if (info?.status === 409 && code === "customer_archived") {
        setMergeConfirmation(null);
        setMergeConfirmationFeedback(null);
        setMergeFeedback({ tone: "danger", title: "Cliente archivado", detail: info.message ?? ARCHIVED_MERGE_COPY });
        return;
      }
      if (info?.status === 409 && code === "request_id_reused") {
        mergeRequestRef.current = null;
        setMergeConfirmation(null);
        setMergeConfirmationFeedback(null);
        setMergeFeedback({ tone: "danger", title: "La solicitud ya fue usada con otros datos", detail: info.message ?? "Actualiza la selección e inténtalo nuevamente." });
        return;
      }
      if (operation === "confirm") {
        setMergeConfirmationFeedback({ title: "No se pudo fusionar los clientes", detail: info?.message ?? (error instanceof Error ? error.message : "Intenta nuevamente.") });
        return;
      }
      setMergeFeedback({ tone: "danger", title: error instanceof ApiError ? (info?.message ?? error.detail) : "No pudimos fusionar los clientes" });
    }
  };
  const confirmMerge = async () => {
    if (!mergePreview || fichaCustomerId === undefined || mergeBusyRef.current) return;
    const otherId = Number(mergeOtherId);
    const requestIdValue = mergeAttemptRequestId(fichaCustomerId, otherId);
    mergeBusyRef.current = true;
    setMergeLoading(true);
    setMergeFeedback(null);
    try { await submitMerge(fichaCustomerId, otherId, false, "initial", requestIdValue); }
    finally { mergeBusyRef.current = false; setMergeLoading(false); }
  };
  const confirmNewCycleMerge = async () => {
    const pending = mergeConfirmation;
    if (!pending || mergeBusyRef.current) return;
    mergeBusyRef.current = true;
    setMergeLoading(true);
    setMergeConfirmationFeedback(null);
    try { await submitMerge(pending.currentId, pending.otherId, true, "confirm", pending.requestId); }
    finally { mergeBusyRef.current = false; setMergeLoading(false); }
  };
  const cancelNewCycleMerge = () => {
    if (mergeBusyRef.current) return;
    setMergeConfirmation(null);
    setMergeConfirmationFeedback(null);
  };
  const closeMergeDialog = () => {
    if (mergeBusyRef.current) return;
    mergeRequestRef.current = null;
    setMergeConfirmation(null);
    setMergeConfirmationFeedback(null);
    setMergeOpen(false);
  };
  const safeError = (error: unknown, action: "estado" | "nota" | "caso" | "identidad" | "consentimiento" | "archivo" | "equipo") => {
    const labels = { estado: "el estado", nota: "la nota", caso: "el caso", identidad: "la identidad", consentimiento: "el consentimiento", archivo: "el archivo", equipo: "el equipo" };
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) return { title: `No tienes permiso para guardar ${labels[action]}` };
    if (error instanceof ApiError && (error.status === 400 || error.status === 422)) return { title: `Revisa ${labels[action]} e inténtalo de nuevo` };
    return { title: `No pudimos guardar ${labels[action]}`, detail: "Inténtalo nuevamente." };
  };
  const openEquipment = (entry?: CustomerEquipment) => {
    const current = entry ?? null;
    setEditingEquipment(current);
    setEquipmentForm({ equipment_type: current?.equipment_type ?? "", brand: current?.brand ?? "", model: current?.model ?? "", age: current?.age ?? "", details: current?.details ?? "" });
    setEquipmentFeedback(null);
    setEquipmentOpen(true);
  };
  const confirmEquipment = async (entry: CustomerEquipment) => {
    if (fichaCustomerId === undefined || equipmentLinkMutation) return;
    setEquipmentFeedback(null);
    setEquipmentLinkMutation(true);
    try {
      await confirmClientEquipment(fichaCustomerId, entry.id);
      setEquipmentRefresh((value) => value + 1);
    } catch (error) { setEquipmentFeedback({ tone: "danger", ...safeError(error, "equipo") }); }
    finally { setEquipmentLinkMutation(false); }
  };
  const submitEquipmentLink = async () => {
    if (fichaCustomerId === undefined || !equipmentLinkTarget || !equipmentLinkSelection || equipmentLinkMutation) return;
    setEquipmentFeedback(null);
    setEquipmentLinkMutation(true);
    try {
      await linkClientEquipment(fichaCustomerId, equipmentLinkTarget.id, Number(equipmentLinkSelection));
      setEquipmentLinkTarget(null);
      setEquipmentLinkSelection("");
      setEquipmentRefresh((value) => value + 1);
    } catch (error) { setEquipmentFeedback({ tone: "danger", ...safeError(error, "equipo") }); }
    finally { setEquipmentLinkMutation(false); }
  };
  const toggleEquipmentHistory = async (entry: CustomerEquipment) => {
    if (equipmentHistoryTarget === entry.id) {
      setEquipmentHistoryTarget(null);
      return;
    }
    if (fichaCustomerId === undefined) return;
    try {
      const response = await listLinkedEquipmentMentions(fichaCustomerId, entry.id);
      setEquipmentMentionHistory(response.mentions);
      setEquipmentHistoryTarget(entry.id);
    } catch (error) { setEquipmentFeedback({ tone: "danger", ...safeError(error, "equipo") }); }
  };
  const saveEquipment = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (customerId === undefined || equipmentMutation) return;
    setEquipmentFeedback(null);
    setEquipmentMutation(true);
    const body = Object.fromEntries(Object.entries(equipmentForm).map(([key, value]) => [key, value === "" ? null : value])) as CustomerEquipmentUpdate;
    try {
      if (editingEquipment) await updateClientEquipment(customerId, editingEquipment.id, body);
      else await createClientEquipment(customerId, body);
      setEquipmentRefresh((value) => value + 1);
      setEquipmentOpen(false);
      toast.show(editingEquipment ? "Equipo actualizado" : "Equipo agregado");
    } catch (error) { setEquipmentFeedback({ tone: "danger", ...safeError(error, "equipo") }); }
    finally { setEquipmentMutation(false); }
  };
  /**
   * L9 — saving the whole-record dialog always carries a request_id: one id per payload, kept
   * across the 409 -> confirm roundtrip and across a cancel of the confirmation, rotated when the
   * form changes and cleared after a successful save or a reused-request reset.
   */
  const submitCaseEdit = async (caseId: number, body: CaseEditBody, requestIdValue: string, confirmNewCycle: boolean, operation: "initial" | "confirm") => {
    try {
      await postJson(`/panel/api/cases/${caseId}/update`, {
        ...body,
        request_id: requestIdValue,
        ...(confirmNewCycle ? { confirm_new_cycle: true } : {}),
      });
    } catch (error) {
      const info = apiErrorInfo(error);
      const code = info?.code ?? "";
      if (info?.status === 409 && code === "new_cycle_confirmation_required") {
        setCaseReopenConfirmation((pending) => pending
          ? { ...pending, message: info.message ?? pending.message, customerState: info.customerState ?? pending.customerState }
          : { caseId, requestId: requestIdValue, body, message: info.message, customerState: info.customerState });
        if (operation === "confirm") {
          setCaseReopenFeedback({ title: "No se pudo reabrir el caso", detail: info.message ?? "Vuelve a intentarlo." });
        } else {
          setCaseReopenFeedback(null);
        }
        return;
      }
      if (info?.status === 409 && code === "customer_archived") {
        setCaseReopenConfirmation(null);
        setCaseReopenFeedback(null);
        setCaseFeedback({ tone: "danger", title: "Cliente archivado", detail: info.message ?? ARCHIVED_CASE_REOPEN_COPY });
        return;
      }
      if (info?.status === 409 && code === "request_id_reused") {
        caseEditRequestRef.current = null;
        setCaseReopenConfirmation(null);
        setCaseReopenFeedback(null);
        setCaseFeedback({ tone: "danger", title: "La solicitud ya fue usada con otros datos", detail: info.message ?? "Actualiza los datos e inténtalo nuevamente." });
        return;
      }
      if (operation === "confirm") {
        setCaseReopenFeedback({ title: "No se pudo reabrir el caso", detail: info?.message ?? (error instanceof Error ? error.message : "Intenta nuevamente.") });
        return;
      }
      setCaseFeedback({ tone: "danger", ...safeError(error, "caso") });
      return;
    }
    caseEditRequestRef.current = null;
    setCaseReopenConfirmation(null);
    setCaseReopenFeedback(null);
    setCaseFeedback(null);
    setCaseEditTarget(null);
    try { await refresh(); } catch { /* the save already succeeded; the next read will recover */ }
  };
  const openCaseEditor = (target: FichaCase | null = activeCase) => {
    if (!target) return;
    caseEditRequestRef.current = null;
    setCaseEditTarget(target);
    setCaseEdit({ status: target.status, responsibleId: target.responsible_id === null ? "" : String(target.responsible_id), amount: target.amount === null ? "" : String(target.amount) });
    setCaseFeedback(null);
    setCaseReopenConfirmation(null);
    setCaseReopenFeedback(null);
  };
  const updateCaseEdit = (patch: Partial<typeof caseEdit>) => {
    caseEditRequestRef.current = null;
    setCaseEdit((current) => ({ ...current, ...patch }));
  };
  const closeCaseEditDialog = () => {
    if (caseEditBusyRef.current) return;
    caseEditRequestRef.current = null;
    setCaseReopenConfirmation(null);
    setCaseReopenFeedback(null);
    setCaseEditTarget(null);
  };
  const cancelNewCycleCaseReopen = () => {
    if (caseEditBusyRef.current) return;
    setCaseReopenConfirmation(null);
    setCaseReopenFeedback(null);
  };
  /** The amount the card currently shows for a case, including an assignment still in flight. */
  const currentResponsibleId = (caseId: number) => responsibleOverride && responsibleOverride.caseId === caseId
    ? responsibleOverride.userId
    : activeCase?.id === caseId ? activeCase.responsible_id : null;
  /**
   * S6 — assigning is one action, taken in position: the dropdown writes the responsible through the
   * existing partial update, shows the chosen name while the request is in flight (the optimistic
   * value), and any rejection discards it so the stored assignment comes back.
   */
  const assignCaseResponsible = async (caseId: number, userId: number | null) => {
    if (responsibleMutation) return;
    const previousId = currentResponsibleId(caseId);
    setResponsibleFeedback(null);
    setResponsibleUndo(null);
    setResponsibleOverride({ caseId, userId });
    setResponsibleMutation(true);
    let written = false;
    try {
      await postJson(`/panel/api/cases/${caseId}/update`, { responsible_id: userId });
      written = true;
      setResponsibleUndo({ caseId, userId: previousId });
      await refresh();
      setResponsibleOverride(null);
    } catch (error) {
      // Recovery: only a rejected write rewinds the value; a failed reload keeps what was saved.
      if (!written) {
        setResponsibleOverride(null);
        setResponsibleFeedback({ tone: "danger", ...safeError(error, "caso") });
      }
    } finally { setResponsibleMutation(false); }
  };
  const openAmountEditor = (target: FichaCase) => {
    const stored = amountOverride?.caseId === target.id ? amountOverride.amount : target.amount;
    setAmountEdit({ caseId: target.id, value: stored === null ? "" : String(stored) });
    setAmountFeedback(null);
  };
  /**
   * S6 — the monto saves from the field itself: Enter or leaving it commits, Escape cancels, and a
   * value that did not change is never sent (the partial update only carries real edits).
   */
  const commitCaseAmount = async (target: FichaCase, raw: string) => {
    if (amountMutation) return;
    const parsedAmount = parseCaseAmount(raw);
    if (parsedAmount === undefined) { setAmountFeedback({ tone: "danger", title: INVALID_AMOUNT_MESSAGE }); return; }
    // Compare against the amount the card shows, not the payload: after a failed reload the card
    // holds the value the write saved, and reverting to the stored one is a real edit.
    const storedAmount = amountOverride?.caseId === target.id ? amountOverride.amount : target.amount ?? null;
    if (parsedAmount === storedAmount) { setAmountEdit(null); setAmountFeedback(null); return; }
    setAmountFeedback(null);
    setAmountMutation(true);
    let written = false;
    try {
      await updateCaseAmount(target.id, parsedAmount);
      written = true;
      // The field already holds what was saved, so it closes before the reload: a failed refetch
      // must not look like a failed save, and must not rewind the card either.
      setAmountOverride({ caseId: target.id, amount: parsedAmount });
      setAmountEdit(null);
      await refresh();
    } catch (error) {
      setAmountFeedback(written
        ? { tone: "danger", title: "No pudimos actualizar la ficha", detail: "El monto se guardó." }
        : { tone: "danger", ...safeError(error, "caso") });
    }
    finally { setAmountMutation(false); }
  };
  /** S6 — prioridad had no editor: the chip writes the new value through the same partial update. */
  const saveCasePriority = async (caseId: number, priority: string) => {
    if (priorityMutation) return;
    setPriorityFeedback(null);
    setPriorityOverride({ caseId, priority });
    setPriorityMutation(true);
    let written = false;
    try {
      await postJson(`/panel/api/cases/${caseId}/update`, { priority });
      written = true;
      await refresh();
    } catch (error) {
      setPriorityFeedback(written
        ? { tone: "danger", title: "No pudimos actualizar la ficha", detail: "La prioridad se guardó." }
        : { tone: "danger", ...safeError(error, "caso") });
    }
    finally {
      // Only a rejected write rewinds the chip; a failed reload keeps what the write saved.
      if (!written) setPriorityOverride(null);
      setPriorityMutation(false);
    }
  };
  /**
   * F2b (S5): writes exactly the captured values that differ, through the existing client `PATCH`.
   * Only a successful write refreshes the ficha — a failure keeps the captured values on screen,
   * because they are the input, and dropping them would lose what the conversation learned.
   */
  const applyCapturedDifference = async () => {
    if (fichaCustomerId === undefined || capturedMutation) return;
    const body = capturedUpdatePayload(capturedDifference);
    if (!Object.keys(body).length) return;
    setCapturedFeedback(null);
    setCapturedMutation(true);
    try {
      await updateCustomerProfile(fichaCustomerId, body);
      await refresh();
      toast.show("Ficha actualizada");
    } catch (error) { setCapturedFeedback({ tone: "danger", ...safeError(error, "identidad") }); }
    finally { setCapturedMutation(false); }
  };
  const saveCaseEdit = async () => {
    if (!caseEditTarget || !caseEdit.status || caseEditBusyRef.current) return;
    const storedAmount = caseEditTarget.amount === null ? "" : String(caseEditTarget.amount);
    const body: CaseEditBody = {
      status: caseEdit.status,
      responsible_id: caseEdit.responsibleId ? Number(caseEdit.responsibleId) : null,
    };
    // The whole-record dialog is the archived rows' route: an untouched monto never travels.
    if (caseEdit.amount.trim() !== storedAmount) {
      const parsedAmount = parseCaseAmount(caseEdit.amount);
      if (parsedAmount === undefined) { setCaseFeedback({ tone: "danger", title: INVALID_AMOUNT_MESSAGE }); return; }
      body.amount = parsedAmount;
    }
    const payloadKey = JSON.stringify([caseEditTarget.id, body.status, body.responsible_id, "amount" in body, body.amount]);
    const pending = caseEditRequestRef.current;
    const requestIdValue = pending && pending.caseId === caseEditTarget.id && pending.payloadKey === payloadKey
      ? pending.requestId
      : requestId();
    caseEditRequestRef.current = { caseId: caseEditTarget.id, payloadKey, requestId: requestIdValue };
    caseEditBusyRef.current = true;
    setCaseEditBusy(true);
    setCaseFeedback(null);
    setCaseReopenFeedback(null);
    try {
      await submitCaseEdit(caseEditTarget.id, body, requestIdValue, false, "initial");
    } finally {
      caseEditBusyRef.current = false;
      setCaseEditBusy(false);
    }
  };
  const confirmNewCycleCaseReopen = async () => {
    const pending = caseReopenConfirmation;
    if (!pending || caseEditBusyRef.current) return;
    caseEditBusyRef.current = true;
    setCaseEditBusy(true);
    setCaseReopenFeedback(null);
    try {
      await submitCaseEdit(pending.caseId, pending.body, pending.requestId, true, "confirm");
    } finally {
      caseEditBusyRef.current = false;
      setCaseEditBusy(false);
    }
  };
  const startEvaluation = async (caseId: number) => {
    if (evaluationMutation) return;
    setEvaluationMutation(true);
    setCaseFeedback(null);
    try { await postJson(`/panel/api/cases/${caseId}/evaluation`, {}); await refresh(); }
    catch (error) { setCaseFeedback({ tone: "danger", title: error instanceof ApiError ? error.detail : "No se pudo iniciar la evaluación" }); }
    finally { setEvaluationMutation(false); }
  };
  const acknowledgeCase = async (caseId: number) => {
    setCaseFeedback(null);
    try { await postJson(`/panel/api/cases/${caseId}/ack`); await refresh(); }
    catch (error) { setCaseFeedback({ tone: "danger", ...safeError(error, "caso") }); }
  };
  /**
   * S6 — the state is a field in `Datos del cliente`, not a dialog. A plain transition saves
   * immediately; a blocking one (it closes the customer and the server may refuse it while open work
   * exists) states its consequence and asks first, with the same control as the recovery path.
   */
  const requestCustomerState = (next: CustomerState) => {
    if (customer.state === next) return;
    setStateFeedback(null);
    if (BLOCKING_CUSTOMER_STATES[next]) { setPendingCustomerState(next); return; }
    void saveCustomerState(next);
  };
  const saveCustomerState = async (next: CustomerState) => {
    if (customerId === undefined || mutation) return;
    setMutation("state"); setStateFeedback(null);
    try {
      await changeClientState(customerId, next);
      setPendingCustomerState(null);
      await refresh();
      toast.show("Estado guardado");
    } catch (error) {
      // The select is controlled by the stored state, so a rejected change simply snaps back.
      setStateFeedback({ tone: "danger", title: error instanceof ApiError && error.status === 400 ? error.detail : safeError(error, "estado").title });
    }
    finally { setMutation(null); }
  };
  const saveNote = async () => {
    if (customerId === undefined || !note.trim() || mutation) {
      if (!note.trim()) setNoteFeedback({ tone: "danger", title: "La nota no puede estar vacía" });
      return;
    }
    setMutation("note"); setNoteFeedback(null);
    try { await addClientNote(customerId, note.trim()); await refresh(); setNote(""); toast.show("Nota agregada"); }
    catch (error) { setNoteFeedback({ tone: "danger", ...safeError(error, "nota") }); }
    finally { setMutation(null); }
  };
  const saveEditedNote = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (customerId === undefined || !editingNote || mutation) return;
    if (!editingNote.note.trim()) { setNoteFeedback({ tone: "danger", title: "La nota no puede estar vacía" }); return; }
    setMutation("note"); setNoteFeedback(null);
    try { await updateClientNote(customerId, editingNote.id, editingNote.note.trim()); await refresh(); setEditingNote(null); toast.show("Nota actualizada"); }
    catch (error) { setNoteFeedback({ tone: "danger", ...safeError(error, "nota") }); }
    finally { setMutation(null); }
  };
  const confirmDeleteNote = async () => {
    if (customerId === undefined || deletingNote === null || mutation) return;
    setMutation("note"); setNoteFeedback(null);
    try { await deleteClientNote(customerId, deletingNote); await refresh(); setDeletingNote(null); toast.show("Nota eliminada"); }
    catch (error) { setNoteFeedback({ tone: "danger", ...safeError(error, "nota") }); }
    finally { setMutation(null); }
  };
  const openProfile = () => {
    setProfile({ name: customer.name ?? "", email: customer.email ?? "", comuna: customer.comuna ?? "", address: customer.address ?? "" });
    setProfileFeedback(null);
    setProfileOpen(true);
  };
  const saveProfile = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (customerId === undefined || customerMutation) return;
    setProfileFeedback(null);
    const fields = ["name", "email", "comuna", "address"] as const;
    const changed = fields.filter((field) => profile[field].trim() !== (customer[field] ?? ""));
    if (changed.some((field) => !profile[field].trim())) {
      setProfileFeedback({ tone: "danger", title: "No puedes dejar vacío un campo editado", detail: "El panel no permite borrar estos datos." });
      return;
    }
    const body = Object.fromEntries(changed.map((field) => [field, profile[field].trim()])) as CustomerProfileUpdateRequest;
    if (!changed.length) { setProfileOpen(false); return; }
    setCustomerMutation("profile");
    try {
      await updateCustomerProfile(customerId, body);
      await refresh();
      setProfileOpen(false);
      toast.show("Identidad guardada");
    } catch (error) { setProfileFeedback({ tone: "danger", ...safeError(error, "identidad") }); }
    finally { setCustomerMutation(null); }
  };
  const saveConsent = async (next: boolean) => {
    if (customerId === undefined || customerMutation !== null) return;
    setConsentFeedback(null);
    setCustomerMutation("consent");
    try {
      await updateCustomerConsent(customerId, next);
      await refresh();
      toast.show("Consentimiento actualizado");
    } catch (error) { setConsentFeedback({ tone: "danger", ...safeError(error, "consentimiento") }); }
    finally { setCustomerMutation(null); }
  };
  const closeArchiveDialog = () => {
    archiveRequestRef.current += 1;
    setArchiveOpen(false);
    setArchiveCustomerId(null);
    setArchiveImpact(null);
    setArchiveFeedback(null);
  };
  const openArchiveDialog = () => {
    if (customerId === undefined) return;
    const requestedId = customerId;
    const request = ++archiveRequestRef.current;
    setArchiveCustomerId(requestedId);
    setArchiveOpen(true);
    setArchiveImpact(null);
    setArchiveFeedback(null);
    void Promise.resolve(getCustomerImpact(requestedId))
      .then((impact) => {
        if (archiveRequestRef.current !== request || activeCustomerIdRef.current !== requestedId) return;
        setArchiveImpact(impact);
      })
      .catch(() => {
        if (archiveRequestRef.current !== request || activeCustomerIdRef.current !== requestedId) return;
        setArchiveImpact(null);
      });
  };

  const saveArchive = async () => {
    if (customerId === undefined || customerMutation) return;
    // R3-003: an open dialog only confirms the customer it was bound to, never another one.
    if (archiveOpen && archiveCustomerId !== customerId) {
      closeArchiveDialog();
      return;
    }
    const targetCustomerId = customerId;
    setArchiveFeedback(null);
    setCustomerMutation("archive");
    try {
      if (customer.archived_at) await unarchiveCustomer(targetCustomerId);
      else await archiveCustomer(targetCustomerId);
      await refresh();
      if (activeCustomerIdRef.current === targetCustomerId) setArchiveOpen(false);
      toast.show(customer.archived_at ? "Cliente restaurado" : "Cliente archivado");
    } catch (error) {
      const feedback = { tone: "danger" as const, ...safeError(error, "archivo") };
      if (archiveOpen && activeCustomerIdRef.current === targetCustomerId) setArchiveFeedback(feedback);
      else toast.show(feedback.title, "danger");
    }
    finally { setCustomerMutation(null); }
  };
  const resolveRelation = async (relationId: number, relation: MemoryRelationKind) => {
    if (customerId === undefined) return;
    await resolveMemoryRelation(customerId, relationId, relation);
    await refresh();
  };
  /**
   * The columns the `Historial del cliente` dialog keeps, unchanged: its own surface, its own
   * rendering. S10 (T10) draws the tab's two differing cells in `conversationTabColumns` below.
   */
  const conversationColumns: Column<(typeof history.conversations)[number]>[] = [
    { key: "id", header: "Conversación", render: (row) => `#${row.id}` },
    { key: "state", header: "Estado", render: (row) => <Badge tone={CONVERSATION_TONES[row.state] ?? "neutral"}><Bot aria-hidden="true" />{conversationLabel(row.state)}</Badge> },
    // The stored summary may still carry the identity the old contract wrote into it; the ficha
    // never prints it a second time, so every table reads it through the shared strip first.
    { key: "summary", header: "Resumen", render: (row) => row.summary ? plainSummary(withoutClientIdentity(row.summary)) : "—" },
    { key: "created", header: "Creada", render: (row) => formatIdentityDate(row.created_at) },
  ];
  /** S10 (T10) — the tab prints the id as the row's own link and pairs the channel glyph with its chip. */
  const conversationTabColumns: Column<(typeof history.conversations)[number]>[] = [
    { key: "id", header: "Conversación", render: (row) => <a className="table__resource-name" href={pathForRoute({ view: "conversations", conversationId: row.id })}>#{row.id}</a> },
    { key: "state", header: "Estado", render: (row) => <span className="client-ficha__conversation-state"><Bot aria-hidden="true" /><Badge tone={CONVERSATION_TONES[row.state] ?? "neutral"}>{conversationLabel(row.state)}</Badge></span> },
    { key: "summary", header: "Resumen", render: (row) => row.summary ? plainSummary(withoutClientIdentity(row.summary)) : "—" },
    { key: "created", header: "Creada", render: (row) => formatIdentityDate(row.created_at) },
  ];
  const caseColumns: Column<(typeof history.cases)[number]>[] = [
    { key: "id", header: "#", render: (row) => `#${row.id}` },
    { key: "service", header: "Servicio", render: (row) => row.service },
    { key: "priority", header: "Prioridad", render: (row) => row.priority ? <Badge tone={priorityTone(row.priority)}>{priorityText(row.priority)}</Badge> : "—" },
    { key: "status", header: "Estado", render: (row) => <Badge tone={caseScaleTone(row.status)}>{caseScaleLabel(row.status)}</Badge> },
    { key: "amount", header: "Monto CLP", render: (row) => row.amount === null ? "Sin monto registrado" : CLP_FORMAT.format(row.amount) },
    { key: "summary", header: "Resumen", render: (row) => row.summary ? plainSummary(withoutClientIdentity(row.summary)) : "—" },
  ];
  const setCaseArchived = async (row: FichaCase) => {
    if (customerId === undefined) return;
    try {
      if (row.archived_at) await unarchiveCase(row.id);
      else await archiveCase(row.id);
      await refresh();
    } catch (error) {
      toast.show(error instanceof ApiError && error.status === 409 ? "Solo se pueden archivar casos cerrados" : "No se pudo actualizar el archivo del caso", "danger");
    }
  };
  const archivedCaseColumns: Column<FichaCase>[] = [
    { key: "id", header: "Caso", render: (row) => <strong>#{row.id}</strong> },
    { key: "service", header: "Servicio", render: (row) => row.service },
    { key: "priority", header: "Prioridad", render: (row) => row.priority ? <Badge tone={priorityTone(row.priority)}>{priorityText(row.priority)}</Badge> : "—" },
    { key: "status", header: "Estado", render: (row) => <span className="client-ficha__row-badges"><Badge tone={caseScaleTone(row.status)}>{caseScaleLabel(row.status)}</Badge>{row.archived_at ? <Badge tone="warning">Archivado</Badge> : null}</span> },
    { key: "responsible", header: "Responsable", render: (row) => data.users.find((user) => user.id === row.responsible_id)?.username ?? "Sin asignar" },
    { key: "amount", header: "Monto CLP", render: (row) => row.amount === null ? "Sin registrar" : CLP_FORMAT.format(row.amount) },
  ];
  const messageColumns: Column<(typeof history.messages)[number]>[] = [
    { key: "direction", header: "Dirección", render: (row) => <Badge tone={row.direction === "inbound" ? "success" : "neutral"}>{row.direction === "inbound" ? <ArrowDownLeft aria-hidden="true" /> : <ArrowUpRight aria-hidden="true" />}{directionLabel(row.direction)}</Badge> },
    { key: "msg_type", header: "Tipo", render: (row) => messageTypeLabel(row.msg_type) },
    { key: "text", header: "Mensaje", render: (row) => `${row.text ?? "—"}${row.media_url ? " 📎" : ""}` },
    { key: "created", header: "Fecha", render: (row) => messageWhen(row.created_at) },
  ];
  const caseSummaryText = activeCase?.summary?.trim() ?? "";
  const caseCapturedText = withoutClientIdentity(caseSummaryText);
  const caseNarrativeText = caseNarrative(caseSummaryText);
  const capturedDifference = capturedDifferenceRows(activeCase?.captured, customer);
  const capturedConversation = capturedOrigin(activeCase?.conversation_id);
  const activeResponsibleId = activeCase && responsibleOverride?.caseId === activeCase.id ? responsibleOverride.userId : activeCase?.responsible_id ?? null;
  const responsibleName = (id: number | null) => (data.users ?? []).find((user) => user.id === id)?.username ?? "Sin asignar";
  const activeCaseResponsible = responsibleName(activeResponsibleId);
  const activePriority = activeCase && priorityOverride?.caseId === activeCase.id ? priorityOverride.priority : activeCase?.priority ?? null;
  // A saved amount outlives a failed reload; a successful one clears the override in `refresh`.
  const activeCaseAmount = activeCase && amountOverride?.caseId === activeCase.id ? amountOverride.amount : activeCase?.amount ?? null;
  // S6 / S14 — the priority is a chip that is also its own editor: the shared `Menu` renders the
  // chip trigger (28px, badge presentation with its tone) and marks the option already stored.
  const priorityChip = (caseId: number, value: string | null) => {
    const current = PRIORITY_OPTIONS.some((option) => option.value === value) ? value : null;
    const text = priorityText(value);
    return <Menu
      label={text}
      ariaLabel={`Prioridad: ${text}`}
      tone={priorityTone(value)}
      trigger="chip"
      align="start"
      items={PRIORITY_OPTIONS.map((option) => ({ ...option, icon: option.value === current ? Check : undefined }))}
      disabled={priorityMutation || customerId === undefined}
      onSelect={(chosen) => void saveCasePriority(caseId, chosen)}
    />;
  };
  const activeAmountEdit = activeCase && amountEdit?.caseId === activeCase.id ? amountEdit : null;
  // S2 — the card draws the case, not the client: eyebrow with its status dot, `#id` plus one overflow
  // menu, the service title, the captioned state and priority chips, one sentence of narrative, and
  // the responsable and monto controls. S6 (F3): the responsable IS the dropdown, the monto is the
  // CLP field and the priority is the chip — each one writes its own field in position.
  // Each fact is a caption plus ONE row of controls, so the state chip, the emergency chip and the
  // priority chip share a height and a baseline instead of landing at three different heights.
  // `showEvaluation` is off where the reference draws one action only (the `Casos del cliente`
  // card of the Casos tab); the Resumen card keeps the evaluation start it has always offered.
  const renderActiveCaseBody = (showEvaluation: boolean) => activeCase ? <>
    <header className="client-ficha__case-head">
      <span className="client-ficha__status-dot" aria-hidden="true" />
      <span className="client-ficha__case-eyebrow">CASO ACTIVO</span>
      <span className="client-ficha__case-id">#{activeCase.id}</span>
      <Menu trigger="icon" label="Acciones del caso" items={[{ value: "edit", label: "Editar caso", icon: BriefcaseBusiness }]} onSelect={() => openCaseEditor(activeCase)} />
    </header>
    <h2 className="client-ficha__case-title">{sentenceCase(activeCase.service)}</h2>
    <div className="client-ficha__case-badges">
      <span className="client-ficha__case-scale">
        <small className="client-ficha__scale-label">Estado del caso</small>
        <span className="client-ficha__case-scale-controls">
          {activeCase.status ? <Badge tone={caseScaleTone(activeCase.status)}>{caseScaleLabel(activeCase.status)}</Badge> : null}
          {activeCase.emergency ? <Badge tone={activeCase.ack_by === null ? "danger" : "warning"}>{activeCase.ack_by === null ? "Emergencia sin reconocer" : `Emergencia reconocida por ${activeCase.ack_by}`}</Badge> : null}
        </span>
      </span>
      <span className="client-ficha__case-scale">
        <small className="client-ficha__scale-label">Prioridad</small>
        <span className="client-ficha__case-scale-controls">
          {priorityChip(activeCase.id, activePriority)}
        </span>
        <LocalFeedback feedback={priorityFeedback} />
      </span>
    </div>
    <p className="client-ficha__case-narrative">{caseNarrativeText ? sentenceCase(caseNarrativeText) : "Sin resumen de la conversación"}</p>
    <div className="client-ficha__case-details">
      <div className="client-ficha__case-fact">
        <small>Responsable</small>
        <DropdownMenu.Root>
          <DropdownMenu.Trigger asChild disabled={responsibleMutation || customerId === undefined}>
            <button type="button" className="client-ficha__case-responsible" aria-label="Cambiar responsable" aria-haspopup="menu">
              <Avatar name={activeCaseResponsible} /><strong>{activeCaseResponsible}</strong><ChevronDown aria-hidden="true" />
            </button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content className="menu__content" aria-label="Responsable" align="start">
              <DropdownMenu.Item className="menu__item" data-current={activeResponsibleId === null ? "true" : undefined} onSelect={() => void assignCaseResponsible(activeCase.id, null)}>
                {activeResponsibleId === null ? <Check aria-hidden="true" /> : null}Sin asignar
              </DropdownMenu.Item>
              {(data.users ?? []).map((user) => <DropdownMenu.Item key={user.id} className="menu__item" data-current={activeResponsibleId === user.id ? "true" : undefined} onSelect={() => void assignCaseResponsible(activeCase.id, user.id)}>
                {activeResponsibleId === user.id ? <Check aria-hidden="true" /> : null}{user.username}
              </DropdownMenu.Item>)}
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
        {responsibleMutation ? <span className="field__helper" role="status">Asignando…</span> : null}
        {responsibleUndo && !responsibleMutation ? <div className="client-ficha__case-undo">
          <span className="field__helper">Asignado a {responsibleName(responsibleUndo.userId)}</span>
          <Button variant="tertiary" className="client-ficha__text-action" onClick={() => void assignCaseResponsible(responsibleUndo.caseId, responsibleUndo.userId)}>Deshacer</Button>
        </div> : null}
        <LocalFeedback feedback={responsibleFeedback} />
      </div>
      <div className="client-ficha__case-fact">
        <small>Monto del servicio</small>
        {activeAmountEdit ? <div className="client-ficha__case-inline">
          <Input
            label="Monto del servicio"
            size="sm"
            type="number"
            min={0}
            step={1}
            suffix="CLP"
            value={activeAmountEdit.value}
            disabled={amountMutation}
            onChange={(event) => setAmountEdit({ ...activeAmountEdit, value: event.target.value })}
            onKeyDown={(event) => {
              if (event.key === "Enter") { event.preventDefault(); amountBlurSkip.current = true; void commitCaseAmount(activeCase, activeAmountEdit.value); }
              if (event.key === "Escape") { event.preventDefault(); amountBlurSkip.current = true; setAmountEdit(null); setAmountFeedback(null); }
            }}
            onBlur={() => {
              if (amountBlurSkip.current) { amountBlurSkip.current = false; return; }
              if (amountMutation) return;
              void commitCaseAmount(activeCase, activeAmountEdit.value);
            }}
          />
          <span className="field__helper">Enter para guardar · Esc para cancelar</span>
        </div> : <>
          <strong>{activeCaseAmount === null ? "Sin registrar" : CLP_FORMAT.format(activeCaseAmount)}</strong>
          <Button variant="tertiary" className="client-ficha__text-action" aria-label="Cambiar monto" disabled={customerId === undefined} onClick={() => openAmountEditor(activeCase)}>{activeCaseAmount === null ? "Definir monto" : "Editar monto"}</Button>
        </>}
        {/* Outside the editor branch: the message a saved-but-not-refreshed amount needs outlives it. */}
        <LocalFeedback feedback={amountFeedback} />
      </div>
    </div>
    <div className="client-ficha__case-footer">
      {showEvaluation && activeCase.is_open && !activeCase.evaluation_started_at ? <Button variant="secondary" onClick={() => void startEvaluation(activeCase.id)} disabled={evaluationMutation}>{evaluationMutation ? "Iniciando…" : "Iniciar evaluación"}</Button> : null}
      <Button variant="secondary" onClick={() => openCaseEditor(activeCase)}><Pencil aria-hidden="true" />Editar caso</Button>
    </div>
    {caseCapturedText || capturedDifference.length ? <details className="client-ficha__case-captured">
      <summary>Resumen y datos capturados de la conversación</summary>
      <div className="client-ficha__case-summary">
        {caseCapturedText ? <ConversationSummary summary={caseCapturedText} fallback={<Markdown content={caseCapturedText} />} /> : null}
        {capturedDifference.length ? <CapturedDifference rows={capturedDifference} origin={capturedConversation} pending={capturedMutation} feedback={capturedFeedback} onApply={() => void applyCapturedDifference()} /> : null}
      </div>
    </details> : null}
    <LocalFeedback feedback={caseEditTarget ? null : caseFeedback} />
  </> : <EmptyState title="Sin caso activo" />;
  const archivedCaseMenu = (row: FichaCase) => (
    <Menu trigger="icon" label={`Acciones del caso #${row.id}`} items={[
      { value: "edit", label: "Editar caso", icon: BriefcaseBusiness },
      ...(row.archived_at
        ? [{ value: "archive", label: "Desarchivar", icon: Archive }]
        : !row.is_open ? [{ value: "archive", label: "Archivar", icon: Archive }] : []),
    ]} onSelect={(value) => { if (value === "edit") openCaseEditor(row); else void setCaseArchived(row); }} />
  );
  // S10 — the reference draws ONE `Acciones` column holding the row menu, so the archive control
  // lives inside that menu and the archived state is a chip in `Estado`, not a second button.
  const archivedCaseActions = (row: FichaCase) => <div className="client-ficha__row-actions">{archivedCaseMenu(row)}</div>;
  // S10 — `Abrir conversación` beside the row menu. The menu carries the one action that does not
  // duplicate the button: copying the thread's own link.
  const conversationActions = (row: (typeof history.conversations)[number]) => (
    <div className="client-ficha__row-actions">
      <Button variant="secondary" onClick={() => { window.location.href = pathForRoute({ view: "conversations", conversationId: row.id }); }}>Abrir conversación</Button>
      <Menu trigger="icon" label={`Acciones de la conversación #${row.id}`} items={[{ value: "copy", label: "Copiar enlace", icon: Copy }]} onSelect={() => void copyConversationLink(row.id)} />
    </div>
  );
  const customerDataCard = (
    <Card className="client-ficha__data-card">
      <header className="client-ficha__card-heading"><h2>Datos del cliente</h2><div className="client-ficha__customer-controls">
        {customer.archived_at ? <Badge tone="warning">Cliente archivado</Badge> : null}
        <Button variant="secondary" className="client-ficha__data-edit" disabled={customerId === undefined || customerMutation !== null} onClick={openProfile}><Pencil aria-hidden="true" />Editar</Button>
        <Menu
          trigger="icon"
          label={`Acciones para ${customer.name ?? customer.phone_e164 ?? "cliente"}`}
          items={[
            { value: "merge", label: "Fusionar con otro cliente", icon: ArrowLeftRight, tone: "danger", disabled: customerId === undefined || customerMutation !== null },
            { value: "archive", label: customer.archived_at ? "Restaurar" : "Archivar", icon: Archive, tone: "danger", disabled: customerId === undefined || customerMutation !== null },
          ]}
          onSelect={(value) => {
            if (value === "merge") void openMerge();
            if (value === "archive") customer.archived_at ? void saveArchive() : openArchiveDialog();
          }}
        />
      </div></header>
      <dl className="detail-region__facts client-ficha__contact-facts">
        <div><dt>Teléfono</dt><dd>{customer.phone_e164 ?? "—"}<CopyButton value={customer.phone_e164 ?? ""} label="Copiar teléfono" /></dd></div>
        <div><dt>Correo</dt><dd>{customer.email ?? "—"}<CopyButton value={customer.email ?? ""} label="Copiar correo" /></dd></div>
        <div><dt>Dirección</dt><dd>{customer.address ?? "—"}{customer.comuna ? <><br/>{customer.comuna}</> : null}<CopyButton value={[customer.address, customer.comuna].filter(Boolean).join(", ")} label="Copiar dirección" /></dd></div>
      </dl>
      {/* S6 (F3) — estado y consentimiento edit in place: one field each, saved on the spot, no dialog
          except the confirmation a blocking transition requires. */}
      <div className="client-ficha__customer-scale">
        <Select
          label="Estado del cliente"
          size="sm"
          value={customer.state}
          disabled={customerId === undefined || mutation !== null || (customer.allowed_transitions ?? []).length === 0}
          onChange={(event) => requestCustomerState(event.target.value as CustomerState)}
          options={[customer.state, ...(customer.allowed_transitions ?? [])].filter((state, index, all) => all.indexOf(state) === index).map((state) => ({ value: state, label: customerStateLabel(state) }))}
        />
        {(customer.allowed_transitions ?? []).length === 0 ? <p className="field__helper">Este cliente no tiene transiciones de estado disponibles.</p> : null}
        {customer.possible_new_cycle ? <Badge tone="warning">Posible nuevo ciclo</Badge> : null}
        {pendingCustomerState === null ? <LocalFeedback feedback={stateFeedback} /> : null}
      </div>
      <div className="client-ficha__customer-scale">
        <span className="field__label" id="client-consent-label">Consentimiento</span>
        <div className="client-ficha__consent" role="radiogroup" aria-labelledby="client-consent-label">
          <Button type="button" role="radio" aria-checked={customer.consent_status} variant="secondary" className={customer.consent_status ? "client-ficha__consent-option is-selected" : "client-ficha__consent-option"} disabled={customerId === undefined || customerMutation !== null} onClick={() => void saveConsent(true)}>Sí</Button>
          <Button type="button" role="radio" aria-checked={!customer.consent_status} variant="secondary" className={customer.consent_status ? "client-ficha__consent-option" : "client-ficha__consent-option is-selected"} disabled={customerId === undefined || customerMutation !== null} onClick={() => void saveConsent(false)}>No</Button>
        </div>
        <LocalFeedback feedback={consentFeedback} />
      </div>
    </Card>
  );
  const customerDialogs = <>
    <Dialog open={pendingCustomerState !== null} onClose={() => { if (mutation === null) setPendingCustomerState(null); }} title={pendingCustomerState ? BLOCKING_CUSTOMER_STATES[pendingCustomerState].title : "Cambiar estado"} icon={ShieldCheck} description="Este cambio cierra la atención del cliente.">
      <div className="client-ficha-dialog">
        <div className="client-ficha-dialog__context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"} /><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>Cliente desde el {formatIdentityDate(customer.created_at)}</span></div></div>
        <div className="client-ficha-dialog__current"><span>Estado del cliente</span><Badge tone={customerStateTone(customer.state)}>{customerStateLabel(customer.state)}</Badge><span aria-hidden="true">→</span><Badge tone={customerStateTone(pendingCustomerState ?? customer.state)}>{customerStateLabel(pendingCustomerState ?? customer.state)}</Badge></div>
        <p className="client-ficha-dialog__warning"><CircleAlert aria-hidden="true" />{pendingCustomerState ? BLOCKING_CUSTOMER_STATES[pendingCustomerState].consequence : null}</p>
        <p className="field__helper">Puedes volver a cambiarlo desde el mismo control mientras el cliente no tenga casos abiertos ni visitas reservadas.</p>
        <LocalFeedback feedback={stateFeedback} />
        <footer><Button variant="secondary" disabled={mutation !== null} onClick={() => setPendingCustomerState(null)}>Cancelar</Button><Button variant="danger" disabled={mutation !== null || customerId === undefined || pendingCustomerState === null} onClick={() => pendingCustomerState ? void saveCustomerState(pendingCustomerState) : undefined}>{mutation === "state" ? "Guardando…" : "Confirmar cambio"}</Button></footer>
      </div>
    </Dialog>
    <Dialog open={profileOpen} onClose={() => setProfileOpen(false)} title="Editar datos del cliente" icon={UserRound} description="Actualiza su información de contacto.">
      <form className="client-ficha-dialog client-ficha-dialog__profile-form" onSubmit={(event) => void saveProfile(event)}>
        <div className="client-ficha-dialog__profile-row"><Input label="Nombre" icon={UserRound} value={profile.name} onChange={(event) => setProfile({ ...profile, name: event.target.value })} /><Input label="Teléfono *" icon={Phone} value={customer.phone_e164 ?? "—"} readOnly /></div>
        <Input label="Correo (opcional)" icon={Mail} type="email" value={profile.email} onChange={(event) => setProfile({ ...profile, email: event.target.value })} />
        <Input label="Comuna (opcional)" icon={MapPin} value={profile.comuna} onChange={(event) => setProfile({ ...profile, comuna: event.target.value })} />
        <Input label="Dirección (opcional)" icon={Home} value={profile.address} onChange={(event) => setProfile({ ...profile, address: event.target.value })} />
        <LocalFeedback feedback={profileFeedback} />
        <footer><Button type="button" variant="secondary" onClick={() => setProfileOpen(false)}>Cancelar</Button><Button type="submit" disabled={customerMutation !== null}>{customerMutation === "profile" ? "Guardando…" : "Guardar cambios"}</Button></footer>
      </form>
    </Dialog>
    <Dialog open={archiveOpen && archiveCustomerId === customerId} onClose={closeArchiveDialog} title="Archivar cliente" icon={Archive} description="El cliente dejará de aparecer en la lista habitual.">
      <div className="client-ficha-dialog">
        <div className="client-ficha-dialog__context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"} /><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>Cliente desde el {formatIdentityDate(customer.created_at)}</span></div></div>
        <section className="client-ficha-dialog__archive-info" aria-label="Información del cliente"><strong>Información del cliente</strong><div className="client-ficha-dialog__archive-stats"><div><FileText /><strong>{archiveImpactCounts.open_cases}</strong><span>{archiveStatLabel(archiveImpactCounts.open_cases, "caso abierto", "casos abiertos")}</span></div><div><CalendarDays /><strong>{archiveImpactCounts.future_visits}</strong><span>{archiveStatLabel(archiveImpactCounts.future_visits, "visita futura", "visitas futuras")}</span></div><div><MessageSquare /><strong>{archiveImpactCounts.active_conversations}</strong><span>{archiveStatLabel(archiveImpactCounts.active_conversations, "conversación activa", "conversaciones activas")}</span></div><div><NotebookPen /><strong>{archiveImpactCounts.pending_commitments}</strong><span>{archiveStatLabel(archiveImpactCounts.pending_commitments, "compromiso pendiente", "compromisos pendientes")}</span></div><div><Clock3 /><strong>{archiveImpactCounts.pending_notifications}</strong><span>{archiveStatLabel(archiveImpactCounts.pending_notifications, "notificación pendiente", "notificaciones pendientes")}</span></div><div><Bot /><strong>{archiveImpactCounts.pending_automations}</strong><span>{archiveStatLabel(archiveImpactCounts.pending_automations, "automatización pendiente", "automatizaciones pendientes")}</span></div></div></section>
        <p className="client-ficha-dialog__warning"><CircleAlert aria-hidden="true" />Estos trabajos seguirán registrados.</p>
        <LocalFeedback feedback={archiveFeedback} />
        <footer><Button variant="secondary" onClick={closeArchiveDialog}>Cancelar</Button><Button variant="danger" disabled={customerMutation !== null} onClick={() => void saveArchive()}>{customerMutation === "archive" ? "Guardando…" : "Archivar cliente"}</Button></footer>
      </div>
    </Dialog>
    <Dialog open={mergeOpen} onClose={closeMergeDialog} title="Fusionar clientes" icon={ArrowLeftRight} description="Revisa las fichas antes de confirmar.">
      <div className="client-ficha-dialog client-ficha-dialog__merge">
        <div className="client-ficha-dialog__merge-current"><strong>Cliente actual</strong><div><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"} /><span><b>{customer.name ?? customer.phone_e164 ?? "Cliente"}</b><small>Cliente desde el {formatIdentityDate(customer.created_at)}</small></span><span className="client-ficha-dialog__merge-phone"><Phone />{customer.phone_e164 ?? "—"}</span></div></div>
        <Combobox id="merge-other-client" label="Otro cliente" placeholder="Buscar por nombre o teléfono…" disabled={mergeLoading} value={mergeOtherId || null} onChange={(value) => void selectMergeClient(value)} options={mergeClients.map((client) => ({ value: String(client.id), label: `${client.name ?? "Sin nombre"} · ${client.phone_e164 ?? "Sin teléfono"}` }))} />
        <div className="client-ficha-dialog__merge-cards"><section>{mergePreview ? <strong>{mergePreview.survivor_id === fichaCustomerId ? "Se conserva" : "Se fusiona"}</strong> : <strong>Ficha actual</strong>}<div><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"} /><span><b>{customer.name ?? customer.phone_e164 ?? "Cliente"}</b><small>{customer.phone_e164 ?? "—"}</small></span></div></section><section>{mergePreview ? <strong>{mergePreview.survivor_id === Number(mergeOtherId) ? "Se conserva" : "Se fusiona"}</strong> : <strong>Otra ficha</strong>}<div><Avatar name={mergeClients.find((client) => String(client.id) === mergeOtherId)?.name ?? "Sin seleccionar"} /><span><b>{mergeClients.find((client) => String(client.id) === mergeOtherId)?.name ?? "Sin seleccionar"}</b><small>{mergeClients.find((client) => String(client.id) === mergeOtherId)?.phone_e164 ?? "—"}</small></span></div></section></div>
        <p className="client-ficha-dialog__warning"><CircleAlert aria-hidden="true" />Comprueba que ambas fichas correspondan a la misma persona.</p>
        {mergePreview ? <p className="client-ficha-dialog__merge-preview">Vista previa: se moverán {Object.entries(mergePreview.moved).map(([table, count]) => `${MERGE_COUNT_LABELS[table as keyof ClientMergePreview["moved"]]}: ${count}`).join(" · ")}; {mergePreview.memory_conflicts} conflictos de memoria{mergePreview.scalar_conflicts.length ? `; se conservan los datos del cliente superviviente en ${mergePreview.scalar_conflicts.join(", ")}` : ""}.</p> : null}
        <LocalFeedback feedback={mergeFeedback} />
        <footer><Button variant="secondary" disabled={mergeLoading} onClick={closeMergeDialog}>Cancelar</Button><Button variant="danger" disabled={!mergePreview || mergeLoading} onClick={() => void confirmMerge()}>{mergeLoading ? "Fusionando…" : "Confirmar fusión"}</Button></footer>
      </div>
    </Dialog>
    <NewCycleConfirmationDialog
      open={mergeConfirmation !== null}
      operation="merge"
      serverMessage={mergeConfirmation?.message}
      customerName={customer.name ?? customer.phone_e164 ?? null}
      customerState={mergeConfirmation?.customerState}
      busy={mergeLoading}
      feedback={mergeConfirmationFeedback}
      onCancel={cancelNewCycleMerge}
      onConfirm={() => void confirmNewCycleMerge()}
    />
    <Dialog open={caseEditTarget !== null} onClose={closeCaseEditDialog} title="Editar caso" icon={BriefcaseBusiness} description="Actualiza el estado y el responsable.">
      {caseEditTarget ? <div className="client-ficha-dialog client-ficha-dialog__case-edit">
        <div className="client-ficha-dialog__case-context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"}/><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>#{caseEditTarget.id} · {caseEditTarget.service}</span></div></div>
        <Select label="Estado" value={caseEdit.status} onChange={(event) => updateCaseEdit({ status: event.target.value })} options={[{value:"abierto",label:"Abierto"},{value:"en_evaluacion",label:"En evaluación"},{value:"escalado",label:"Escalado"},{value:"cerrado",label:"Cerrado"}]}/>
        <Select label="Responsable" value={caseEdit.responsibleId} onChange={(event) => updateCaseEdit({ responsibleId: event.target.value })} options={[{value:"",label:"Sin asignar"},...data.users.map((user) => ({value:String(user.id),label:user.username}))]}/>
        <Input label="Monto del servicio (CLP)" size="sm" type="number" min={0} step={1} suffix="CLP" value={caseEdit.amount} onChange={(event) => updateCaseEdit({ amount: event.target.value })} helper="Déjalo en blanco para dejar el caso sin monto registrado." />
        <LocalFeedback feedback={caseFeedback}/><footer><Button variant="secondary" disabled={caseEditBusy} onClick={closeCaseEditDialog}>Cancelar</Button>{caseEditTarget.emergency && caseEditTarget.ack_by === null ? <Button variant="secondary" onClick={() => void acknowledgeCase(caseEditTarget.id)}>Reconocer</Button> : null}<Button disabled={caseEditBusy} onClick={() => void saveCaseEdit()}>Guardar cambios</Button></footer>
      </div> : null}
    </Dialog>
    <NewCycleConfirmationDialog
      open={caseReopenConfirmation !== null}
      operation="case_reopen"
      serverMessage={caseReopenConfirmation?.message}
      customerName={customer.name ?? customer.phone_e164 ?? null}
      caseLabel={caseEditTarget ? `#${caseEditTarget.id} · ${caseEditTarget.service}` : null}
      customerState={caseReopenConfirmation?.customerState}
      busy={caseEditBusy}
      feedback={caseReopenFeedback}
      onCancel={cancelNewCycleCaseReopen}
      onConfirm={() => void confirmNewCycleCaseReopen()}
    />
  </>;

  return (
    <PageFrame
      className="client-ficha-page"
      title={customer.name ?? customer.phone_e164 ?? "Ficha de cliente"}
      subtitle={`Cliente desde el ${formatIdentityDate(customer.created_at)}`}
      leadingAdornment={<Avatar className="client-ficha__avatar" name={customer.name ?? customer.phone_e164 ?? "Cliente"} />}
      actions={<div className="client-ficha__header-actions">
        <Button variant="secondary" onClick={() => { window.location.href = pathForRoute({ view: "agenda" }); }}><CalendarDays aria-hidden="true" /> Agendar visita</Button>
        <Button onClick={() => { window.location.href = pathForRoute({ view: "conversations" }); }}><MessageSquare aria-hidden="true" /> Ver conversación</Button>
      </div>}
      state={stateMessage(state)}
    >
      <Tabs tabs={FICHA_TABS} activeTab={activeTab} onTabChange={setActiveTab} ariaLabel="Secciones de la ficha del cliente">
        {(activeTab) => <>
      {activeTab === "summary" ? <>
      <div className="detail-region">
        <div className="detail-region__main client-ficha__column client-ficha__column--main">
          <Card className="client-ficha__case-card">
            {renderActiveCaseBody(true)}
          </Card>
          <ClientMemories memories={memories} pendingRelations={pendingRelations} onResolveRelation={resolveRelation} compact onViewAll={() => setMemoriesOpen(true)} />
          <Dialog open={memoriesOpen} onClose={() => setMemoriesOpen(false)} title="Memorias del cliente" icon={MessageSquare} size="wide">
            {memoriesOpen ? <div className="client-ficha__memories-dialog"><ClientMemories bare memories={memories} pendingRelations={pendingRelations} onResolveRelation={resolveRelation} /></div> : null}
          </Dialog>
          <Card className="client-ficha__notes-card">
            <header className="client-ficha__card-heading"><h2>Notas</h2><Button variant="secondary" aria-expanded={noteComposerOpen} disabled={customerId === undefined || mutation !== null} onClick={() => setNoteComposerOpen(true)}>⊕ Agregar nota</Button></header>
            {data.notes.length ? data.notes.map((entry) => <article className="client-ficha__note-row" key={entry.id}><Avatar name={entry.author ?? "Operador"}/><div><strong>{entry.author ?? "—"}</strong>{entry.created_at ? <small className="client-ficha__note-date">{formatDate(entry.created_at)}</small> : null}</div><p>{entry.note}</p><span className="client-ficha__note-actions"><Menu trigger="icon" label="Acciones de nota" items={[{value:"edit",label:"Editar",icon:Pencil},{value:"delete",label:"Eliminar",icon:Trash2,tone:"danger"},{value:"copy",label:"Copiar nota",icon:Copy}]} onSelect={(value)=>{ if(value==="copy") { void navigator.clipboard?.writeText(entry.note); setCopiedNoteId(entry.id); window.setTimeout(() => setCopiedNoteId((current) => current === entry.id ? null : current), 1500); } if(value==="edit") { setEditingNote({ id: entry.id, note: entry.note }); setNoteFeedback(null); } if(value==="delete") { setDeletingNote(entry.id); setNoteFeedback(null); } }}/>{copiedNoteId === entry.id ? <span className="client-ficha__copy-hint" role="status">Copiado</span> : null}</span></article>) : <EmptyState title="No hay notas" />}
          </Card>
          <Dialog open={noteComposerOpen} onClose={() => setNoteComposerOpen(false)} title="Agregar nota" icon={NotebookPen} description="Registra una nota asociada al cliente.">
            <form className="client-ficha-dialog" onSubmit={(event) => { event.preventDefault(); void saveNote(); }}>
              <div className="client-ficha-dialog__context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"}/><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>Cliente desde el {formatIdentityDate(customer.created_at)}</span></div><span className="client-ficha-dialog__context-phone"><Phone aria-hidden="true"/>{customer.phone_e164 ?? "—"}</span></div>
              <Textarea id="new-note" label="Nota" placeholder="Escribe información útil para el seguimiento del cliente…" value={note} disabled={mutation !== null || customerId === undefined} onChange={(event) => setNote(event.target.value)} />
              <p className="client-ficha-dialog__helper">La nota quedará asociada a esta ficha.</p>
              <LocalFeedback feedback={noteFeedback} />
              <footer><Button type="button" variant="secondary" onClick={() => setNoteComposerOpen(false)}>Cancelar</Button><Button type="submit" disabled={mutation !== null || customerId === undefined}>{mutation === "note" ? "Guardando…" : "Guardar nota"}</Button></footer>
            </form>
          </Dialog>
          <Dialog open={editingNote !== null} onClose={() => setEditingNote(null)} title="Editar nota" icon={NotebookPen} description="Actualiza la nota asociada al cliente.">
            {editingNote ? <form className="client-ficha-dialog" onSubmit={(event) => void saveEditedNote(event)}>
              <div className="client-ficha-dialog__context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"}/><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>Cliente desde el {formatIdentityDate(customer.created_at)}</span></div><span className="client-ficha-dialog__context-phone"><Phone aria-hidden="true"/>{customer.phone_e164 ?? "—"}</span></div>
              <Textarea id="edit-note" label="Nota" value={editingNote.note} disabled={mutation !== null || customerId === undefined} onChange={(event) => setEditingNote({ ...editingNote, note: event.target.value })} />
              <LocalFeedback feedback={editingNote ? noteFeedback : null} />
              <footer><Button type="button" variant="secondary" onClick={() => setEditingNote(null)}>Cancelar</Button><Button type="submit" disabled={mutation !== null || customerId === undefined}>{mutation === "note" ? "Guardando…" : "Guardar cambios"}</Button></footer>
            </form> : null}
          </Dialog>
          <Dialog open={deletingNote !== null} onClose={() => setDeletingNote(null)} title="Eliminar nota" icon={Trash2} description="Esta acción no se puede deshacer.">
            <div className="client-ficha-dialog"><div className="client-ficha-dialog__context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"}/><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>Cliente desde el {formatIdentityDate(customer.created_at)}</span></div></div><LocalFeedback feedback={deletingNote !== null ? noteFeedback : null}/><footer><Button variant="secondary" onClick={() => setDeletingNote(null)}>Cancelar</Button><Button variant="danger" disabled={mutation !== null || customerId === undefined} onClick={() => void confirmDeleteNote()}>{mutation === "note" ? "Eliminando…" : "Eliminar nota"}</Button></footer></div>
          </Dialog>
          <Card className="client-ficha__upcoming-card">
            <header className="client-ficha__card-heading"><h2>Próximas visitas</h2><Button variant="secondary" onClick={() => { window.location.href = pathForRoute({ view: "agenda" }); }}>Ver agenda →</Button></header>
            {upcomingAppointments.length ? <ul className="client-ficha__visits">{upcomingAppointments.map((appointment) => { const date = new Date(appointment.starts_at); return <li key={appointment.id}><a className="client-ficha__upcoming-row" href={pathForRoute({ view: "agenda", appointmentId: appointment.id })}><span className="client-ficha__date-tile"><strong>{date.getDate().toString().padStart(2, "0")}</strong><small>{new Intl.DateTimeFormat("es-CL", { month: "short" }).format(date).replace(".", "").toUpperCase()}</small></span><span>{appointment.service}</span><span><Clock3/>{TIME_FORMAT.format(date)}</span><Badge tone={appointmentStatusTone(appointment.status)}>{appointmentStatusLabel(appointment.status)}</Badge></a></li>; })}</ul> : <EmptyState title="No hay próximas visitas" />}
          </Card>
        </div>
        <div className="client-ficha__column client-ficha__column--side">
          <section className="detail-region__rail" aria-label="Resumen del cliente">
            {customerDataCard}
          </section>
          <section aria-label="Equipos" className="client-ficha__equipment-slot">
             <Card className="client-ficha__equipment-card">
               <header className="client-ficha__card-heading"><h2>Equipos</h2><Button variant="secondary" disabled={customerId === undefined || equipmentMutation} onClick={() => openEquipment()}>＋ Agregar equipo</Button></header>
              {equipmentData.state === "loading" ? <p role="status">Cargando equipos…</p> : null}
              {equipmentData.state === "error" || equipmentData.state === "denied" ? <StateMessage tone="danger" role="alert" title="No pudimos cargar los equipos" /> : null}
              {equipmentRows.filter((entry) => entry.merged_into_id === null).length ? <>
                {/* One labelled scale for equipment, so its verification chips are not a third
                    unlabelled colour scale beside the case state and the client state. */}
                <span className="client-ficha__scale-label">Verificación del equipo</span>
                <ul className="client-ficha__equipment-list">
                  {(equipmentExpanded ? equipmentRows : equipmentRows.slice(0, EQUIPMENT_PREVIEW_LIMIT)).map((entry) => <li className="client-ficha__equipment-row" key={entry.id}>
                    <div className="client-ficha__equipment-eyebrow">
                      {entry.equipment_type ? <Badge>{equipmentTypeLabel(entry.equipment_type)}</Badge> : <span>Sin especificar</span>}
                      {entry.identification_status === "pending" ? <Badge tone="warning">Pendiente de identificación</Badge> : entry.identification_status === "unverified" ? <Badge tone="neutral">Sin verificar</Badge> : <Badge tone="success">Confirmado</Badge>}
                    </div>
                    <strong>{[entry.brand, entry.model, entry.age].filter(Boolean).join(" · ") || "Sin datos estructurados"}</strong>
                    {entry.details ? <p>{entry.details}</p> : null}
                    {entry.source_conversation_id !== null ? <small>Conversación #{entry.source_conversation_id} · {formatIdentityDate(entry.created_at)}</small> : null}
                    {/* S7 — one primary plus a menu: the identification confirmation is the row's only
                        emphasis; editing, linking a mention and the mention history live in the menu. */}
                    <div className="client-ficha__equipment-actions">
                      {entry.identification_status !== "confirmed" ? <Button variant="secondary" disabled={equipmentLinkMutation || customerId === undefined} onClick={() => void confirmEquipment(entry)}>Confirmar identificación</Button> : null}
                      <Menu
                        trigger="icon"
                        align="end"
                        label={`Acciones del equipo #${entry.id}`}
                        items={[
                          { value: "edit", label: "Editar equipo", icon: Smartphone, disabled: equipmentMutation },
                          ...(entry.identification_status !== "confirmed" ? [{ value: "link", label: "Vincular mención", icon: ArrowLeftRight, disabled: equipmentLinkMutation || customerId === undefined || !equipmentRows.some((row) => row.identification_status === "confirmed" && row.merged_into_id === null) }] : []),
                          { value: "mentions", label: equipmentHistoryTarget === entry.id ? "Ocultar menciones" : "Ver menciones vinculadas", icon: MessageSquare, disabled: customerId === undefined },
                        ]}
                        onSelect={(value) => {
                          if (value === "edit") openEquipment(entry);
                          if (value === "link") { setEquipmentLinkTarget(entry); setEquipmentLinkSelection(""); setEquipmentFeedback(null); }
                          if (value === "mentions") void toggleEquipmentHistory(entry);
                        }}
                      />
                    </div>
                    {equipmentHistoryTarget === entry.id ? <div className="client-ficha__equipment-history" aria-label="Historial de menciones vinculadas">
                      {equipmentMentionHistory.length ? equipmentMentionHistory.map((mention) => <article className="client-ficha__equipment-history-row" key={mention.id}>
                        <strong>{mention.equipment_type ? equipmentTypeLabel(mention.equipment_type) : "Mención de conversación"}</strong>
                        {mention.details ? <p>{mention.details}</p> : null}
                        <small>Conversación #{mention.source_conversation_id ?? "—"} · {formatIdentityDate(mention.created_at)} · Vinculada por {mention.merged_by ?? "—"}</small>
                      </article>) : <p>No hay menciones vinculadas.</p>}
                    </div> : null}
                  </li>)}
                </ul>
                {equipmentRows.length > EQUIPMENT_PREVIEW_LIMIT ? <Button variant="tertiary" onClick={() => setEquipmentExpanded((value) => !value)}>{equipmentExpanded ? "Ver menos" : `Ver todos (${equipmentRows.length})`}</Button> : null}
              </> : equipmentData.state === "empty" || equipmentData.state === "ready" ? <div className="client-ficha__equipment-empty"><Thermometer aria-hidden="true" /><strong>Sin equipos registrados</strong><Button variant="secondary" disabled={customerId === undefined || equipmentMutation} onClick={() => openEquipment()}>Agregar equipo</Button></div> : null}
              {equipmentOpen || equipmentLinkTarget ? null : <LocalFeedback feedback={equipmentFeedback} />}
            </Card>
          </section>
          <Dialog open={equipmentOpen} onClose={() => setEquipmentOpen(false)} title={editingEquipment ? "Editar equipo" : "Agregar equipo"} icon={Smartphone} description="Registra un equipo asociado al cliente.">
            <form className="client-ficha-dialog" onSubmit={(event) => void saveEquipment(event)}>
              <Input id="equipment-type" label="Tipo de equipo" placeholder="Ej. Calefont" value={equipmentForm.equipment_type ?? ""} onChange={(event) => setEquipmentForm({ ...equipmentForm, equipment_type: event.target.value })} />
              <Input label="Marca (opcional)" placeholder="Ej. Marca del equipo" value={equipmentForm.brand ?? ""} onChange={(event) => setEquipmentForm({ ...equipmentForm, brand: event.target.value })} />
              <Input label="Modelo (opcional)" placeholder="Modelo del equipo" value={equipmentForm.model ?? ""} onChange={(event) => setEquipmentForm({ ...equipmentForm, model: event.target.value })} />
              <LocalFeedback feedback={equipmentFeedback} />
              <footer><Button type="button" variant="secondary" onClick={() => setEquipmentOpen(false)}>Cancelar</Button><Button type="submit" disabled={equipmentMutation}>{equipmentMutation ? "Guardando…" : editingEquipment ? "Guardar equipo" : "Agregar equipo"}</Button></footer>
            </form>
          </Dialog>
          <Dialog open={equipmentLinkTarget !== null} onClose={() => setEquipmentLinkTarget(null)} title="Vincular mención" icon={ArrowLeftRight} description="Asocia esta mención con un equipo confirmado del mismo cliente.">
            <div className="client-ficha-dialog">
              {equipmentLinkTarget ? <p>{equipmentLinkTarget.details ?? equipmentLinkTarget.equipment_type ?? "Mención de conversación"}</p> : null}
              <Select
                label="Equipo identificado"
                value={equipmentLinkSelection}
                onChange={(event) => setEquipmentLinkSelection(event.target.value)}
                options={[
                  { value: "", label: "Selecciona un equipo confirmado" },
                  ...equipmentRows.filter((row) => row.identification_status === "confirmed" && row.merged_into_id === null).map((row) => ({
                    value: String(row.id),
                    label: [row.equipment_type, row.brand, row.model].filter(Boolean).join(" · ") || `Equipo #${row.id}`,
                  })),
                ]}
              />
              <LocalFeedback feedback={equipmentFeedback} />
              <footer><Button variant="secondary" disabled={equipmentLinkMutation} onClick={() => setEquipmentLinkTarget(null)}>Cancelar</Button><Button disabled={equipmentLinkMutation || !equipmentLinkSelection} onClick={() => void submitEquipmentLink()}>{equipmentLinkMutation ? "Vinculando…" : "Vincular equipo"}</Button></footer>
            </div>
          </Dialog>

          <button type="button" className="client-ficha__history-entry" onClick={() => setHistoryOpen(true)}>
            <Clock3 aria-hidden="true"/><span><strong>Historial del cliente</strong><small>Visitas, conversaciones y casos anteriores</small></span><ChevronRight aria-hidden="true" />
          </button>
        </div>
      </div>
      </> : null}
        {activeTab === "cases" ? <div className="client-ficha__cases-region">
          {/* S10 (T8) — `Casos del cliente` beside `Datos del cliente`, then `Casos anteriores`
              across both columns. The two card columns are independent tracks with no shared row, so
              neither can stretch the other into a band of dead space at any desktop width; both
              collapse into one column through the shared `.detail-region` breakpoint. */}
          <div className="detail-region">
            <div className="client-ficha__column client-ficha__column--main">
              <Card className="client-ficha__case-card" title="Casos del cliente" description="Caso activo e historial de atención.">
                <div className="client-ficha__case-panel">{renderActiveCaseBody(false)}</div>
              </Card>
            </div>
            <div className="client-ficha__column client-ficha__column--side">{customerDataCard}</div>
          </div>
          <section aria-label="Casos anteriores" className="client-ficha__archived-cases"><Card title="Casos anteriores">
            {archivedCases.length ? <>
              <div className="data-region table-card__desktop"><DataTable columns={archivedCaseColumns} rows={visibleArchivedCases} actions={archivedCaseActions} rowKey={(row) => String(row.id)} /></div>
              <ul className="table-cards table-cards--mobile client-ficha__archived-cards" aria-label="Lista de casos anteriores">
                {visibleArchivedCases.map((row) => <li className="table-card__item client-ficha__archived-card" key={row.id}>
                  <div className="client-ficha__archived-card-head"><strong>#{row.id}</strong><span>{row.service}</span>{archivedCaseMenu(row)}</div>
                  <div className="client-ficha__archived-card-badges">{row.priority ? <Badge tone={priorityTone(row.priority)}>{priorityText(row.priority)}</Badge> : null}<Badge tone={caseScaleTone(row.status)}>{caseScaleLabel(row.status)}</Badge>{row.archived_at ? <Badge tone="warning">Archivado</Badge> : null}</div>
                  <div className="client-ficha__archived-card-facts"><div><small>Responsable</small><strong>{data.users.find((user) => user.id === row.responsible_id)?.username ?? "Sin asignar"}</strong></div><div><small>Monto CLP</small><strong>{row.amount === null ? "Sin registrar" : CLP_FORMAT.format(row.amount)}</strong></div></div>
                </li>)}
              </ul>
            </> : <EmptyState title="No hay casos anteriores" />}
            {archivedCases.length ? <footer className="table-footer"><span className="table-footer__count">{referenceCount(archivedCases.length, archivedCasePageCount, `Mostrando ${archivedRangeStart}–${archivedRangeEnd} de ${archivedCases.length} casos anteriores`, "caso anterior", "casos anteriores")}</span>{archivedCasePageCount > 1 ? <Pagination page={currentArchivedCasePage} pageCount={archivedCasePageCount} onPageChange={setArchivedCasePage} ariaLabel="Paginación de casos anteriores" /> : null}</footer> : null}
          </Card></section>
        </div> : null}
      {activeTab === "visits" ? <div className="detail-region__main">
        <section aria-label="Próximas visitas" className="client-ficha__history-block"><Card title="Próximas visitas" description="Visitas pendientes de este cliente.">{upcomingAppointments.length ? <>
          <div className="data-region table-card__desktop"><DataTable columns={VISIT_COLUMNS} rows={upcomingAppointments} actions={visitUpcomingActions} rowKey={(row)=>String(row.id)}/></div>
          <ul className="table-cards table-cards--mobile client-ficha__visit-cards" aria-label="Lista de próximas visitas">
            {upcomingAppointments.map((row) => <li className="table-card__item client-ficha__visit-card" key={row.id}><div className="client-ficha__visit-card-main">{visitWhenCell(row)}{visitServiceCell(row)}<Badge tone={appointmentStatusTone(row.status)}>{appointmentStatusLabel(row.status)}</Badge></div><div className="client-ficha__visit-card-actions">{visitRescheduleAction(row)}{visitRowMenu(row)}</div></li>)}
          </ul>
        </> : <EmptyState title="No hay próximas visitas"/>}</Card></section>
        <section aria-label="Historial de visitas" className="client-ficha__history-block"><Card title="Historial de visitas">{finishedAppointments.length ? <>
          <div className="table-card__desktop"><DataTable columns={VISIT_COLUMNS} rows={finishedAppointments} actions={visitRowMenu} rowKey={(row)=>String(row.id)} /></div>
          <ul className="table-cards table-cards--mobile client-ficha__visit-cards" aria-label="Lista del historial de visitas">
            {finishedAppointments.map((row) => <li className="table-card__item client-ficha__visit-card" key={row.id}><div className="client-ficha__visit-card-main">{visitWhenCell(row)}{visitServiceCell(row)}<Badge tone={appointmentStatusTone(row.status)}>{appointmentStatusLabel(row.status)}</Badge></div></li>)}
          </ul>
        </> : <EmptyState title="No hay visitas en el historial" />}{finishedAppointments.length ? <footer className="table-footer"><span className="table-footer__count">{referenceCount(appointmentsTotal, appointmentsPageCount, `Mostrando ${appointmentsRangeStart}–${appointmentsRangeEnd} de ${appointmentsTotal} visitas`, "visita del historial.", "visitas del historial.")}</span>{appointmentsPageCount > 1 ? <Pagination page={appointmentsPage} pageCount={appointmentsPageCount} onPageChange={setAppointmentsPage} ariaLabel="Paginación del historial de visitas" /> : null}</footer> : null}</Card>{appointments.some((appointment)=>appointment.calendar_error) ? appointments.filter((appointment)=>appointment.calendar_error).map((appointment)=><div key={appointment.id}><StateMessage tone="danger" role="alert" title="No se pudo sincronizar el calendario" detail={`${appointment.calendar_error} Reintenta la sincronización.`}/><Button variant="secondary" disabled={retryingCalendarId===appointment.id} onClick={()=>void retryCalendar(appointment.id)}>Reintentar calendario</Button></div>):null}</section>
      </div> : null}
      {activeTab === "conversations" ? <div className="detail-region__main">
        <section aria-label="Conversaciones" className="client-ficha__history-block"><Card title="Conversaciones del cliente">
          {history.conversations.length ? <>
            <div className={surfaceClass(history.conversations.length)}><div className="table-card__desktop client-ficha__conversations-table"><DataTable columns={conversationTabColumns} rows={history.conversations} actions={conversationActions} rowKey={(row) => String(row.id)} /></div></div>
            <ul className="table-cards table-cards--mobile client-ficha__conversation-cards" aria-label="Lista de conversaciones">
              {history.conversations.map((row) => <li className="table-card__item client-ficha__conversation-card" key={row.id}>
                <div className="client-ficha__conversation-card-head"><strong>#{row.id}</strong><Badge tone={CONVERSATION_TONES[row.state] ?? "neutral"}><Bot aria-hidden="true" />{conversationLabel(row.state)}</Badge></div>
                {row.summary ? <p>{plainSummary(withoutClientIdentity(row.summary))}</p> : null}
                <div className="client-ficha__conversation-card-foot"><span>{formatIdentityDate(row.created_at)}</span><Button variant="secondary" onClick={() => { window.location.href = pathForRoute({ view: "conversations", conversationId: row.id }); }}>Abrir conversación</Button></div>
              </li>)}
            </ul>
          </> : <EmptyState title="No hay conversaciones" />}
          {/* The reference closes this card with no count line, so the footer exists only when the
              list actually pages — there it carries the range and the pagination control. */}
          {conversationsPageCount > 1 ? <footer className="table-footer"><span className="table-footer__count">Mostrando {conversationsRangeStart}–{conversationsRangeEnd} de {conversationsTotal} conversaciones</span><Pagination page={conversationsPage} pageCount={conversationsPageCount} onPageChange={setConversationsPage} ariaLabel="Paginación de conversaciones" /></footer> : null}
        </Card></section>
        <section aria-label="Mensajes" className="client-ficha__history-block"><Card title={`Mensajes de la conversación #${activeConversationId ?? "—"}`} description="Historial de mensajes del hilo seleccionado.">
          {history.conversations.length > 1 ? <div className="client-ficha__messages-toolbar"><Select label="Conversación" value={activeConversationId === null ? "" : String(activeConversationId)} options={history.conversations.map((row) => ({ value: String(row.id), label: `#${row.id} · ${conversationLabel(row.state)}${row.summary ? ` · ${plainSummary(withoutClientIdentity(row.summary))}` : ""}` }))} onChange={(event) => setSelectedConversationId(Number(event.target.value))} /></div> : null}
          {previewGateEmergency ? (previewGateDismissed ? <div className="client-ficha__messages-gate"><StateMessage tone="warning" role="status" title="Emergencia pendiente de atención" detail="Reconoce la emergencia para ver los mensajes de esta conversación." /><Button variant="secondary" onClick={() => setPreviewGateDismissed(false)}>Reconocer emergencia</Button></div> : <EmptyState title="Mensajes bloqueados" description="Reconoce la emergencia pendiente para ver el contenido de esta conversación." />) : conversationMessages.length ? <>
            <div className={surfaceClass(conversationMessages.length)}><div className="table-card__desktop client-ficha__messages-table"><DataTable columns={messageColumns} rows={conversationMessages} rowKey={(row) => String(row.id)} /></div></div>
            <ul className="table-cards table-cards--mobile client-ficha__message-cards" aria-label="Lista de mensajes">
              {conversationMessages.map((row) => <li className="table-card__item client-ficha__message-card" key={row.id}>
                <div className="client-ficha__message-card-head"><Badge tone={row.direction === "inbound" ? "success" : "neutral"}>{row.direction === "inbound" ? <ArrowDownLeft aria-hidden="true" /> : <ArrowUpRight aria-hidden="true" />}{directionLabel(row.direction)}</Badge><span>{messageWhen(row.created_at)}</span></div>
                <p>{row.text ?? "—"}{row.media_url ? " 📎" : ""}</p>
                <small>Turno {messageTurns.get(row.id) ?? 1} · {messageTypeLabel(row.msg_type)}</small>
              </li>)}
            </ul>
          </> : <EmptyState title="No hay mensajes" />}
          {!previewGateEmergency && conversationMessages.length ? <footer className="table-footer"><span className="table-footer__count">Mostrando {conversationMessages.length} mensaje{conversationMessages.length === 1 ? "" : "s"}{conversationTotal > conversationMessages.length ? ` de ${conversationTotal}` : ""}</span></footer> : null}
        </Card></section>
      </div> : null}
        </>}
      </Tabs>
      {customerDialogs}
      {previewGateOpen && previewGateEmergency ? <EmergencyGateDialog
        customerName={customer.name ?? customer.phone_e164 ?? null}
        emergency={previewGateEmergency}
        busy={previewGateBusy}
        error={previewGateError}
        onLeave={() => setPreviewGateDismissed(true)}
        onAcknowledge={() => void acknowledgePreviewEmergency()}
      /> : null}
      <Dialog open={visitCancelTarget !== null} onClose={() => { if (!visitMutation) setVisitCancelTarget(null); }} title="Cancelar visita" icon={CalendarX} description="Indica el motivo de la cancelación de esta visita.">
        {visitCancelTarget ? <div className="client-ficha-dialog">
          <div className="client-ficha-dialog__context"><Avatar name={customer.name ?? customer.phone_e164 ?? "Cliente"} /><div><strong>{customer.name ?? customer.phone_e164 ?? "Cliente"}</strong><span>{formatIdentityDate(visitCancelTarget.starts_at)} · {TIME_FORMAT.format(new Date(visitCancelTarget.starts_at))}</span></div></div>
          <Textarea id="visit-cancel-reason" label="Motivo de cancelación" value={visitCancelReason} disabled={visitMutation} onChange={(event) => setVisitCancelReason(event.target.value)} />
          <LocalFeedback feedback={visitFeedback} />
          <footer><Button variant="secondary" disabled={visitMutation} onClick={() => setVisitCancelTarget(null)}>Cancelar</Button><Button variant="danger" disabled={visitMutation} onClick={() => void cancelVisit()}>{visitMutation ? "Cancelando…" : "Confirmar cancelación"}</Button></footer>
        </div> : null}
      </Dialog>
      {visitCloseTarget ? <AppointmentClosureDialog open={visitCloseTarget !== null} onClose={() => setVisitCloseTarget(null)} customerName={customer.name ?? customer.phone_e164 ?? "Cliente"} appointmentDateTime={visitCloseTarget.starts_at} dateTimeLabel={`${formatIdentityDate(visitCloseTarget.starts_at)} · ${TIME_FORMAT.format(new Date(visitCloseTarget.starts_at))}`} outcome={visitCloseOutcome} onOutcomeChange={setVisitCloseOutcome} onSubmit={() => void closeVisit()} mutating={visitMutation} feedback={visitFeedback} /> : null}
      <Dialog open={historyOpen} onClose={() => setHistoryOpen(false)} title="Historial del cliente" icon={Clock3} description="Visitas, conversaciones y casos anteriores" size="wide">
        <div className="client-ficha__history-dialog">
          <Card title="Casos anteriores"><div className="client-ficha__history-table"><DataTable columns={caseColumns} rows={archivedCases} rowKey={(row) => String(row.id)} /></div></Card>
          <Card title="Visitas"><div className="client-ficha__history-table"><DataTable columns={[{key:"service",header:"Servicio",render:(row: Appointment)=>row.service},{key:"date",header:"Fecha",render:(row: Appointment)=>messageWhen(row.starts_at)},{key:"status",header:"Estado",render:(row: Appointment)=><Badge tone={appointmentStatusTone(row.status)}>{appointmentStatusLabel(row.status)}</Badge>}] as Column<Appointment>[]} rows={appointments} rowKey={(row)=>String(row.id)}/></div><footer className="table-footer"><span className="table-footer__count">Mostrando {appointmentsRangeStart}–{appointmentsRangeEnd} de {appointmentsTotal} visitas</span>{appointmentsPageCount > 1 ? <Pagination page={appointmentsPage} pageCount={appointmentsPageCount} onPageChange={setAppointmentsPage} ariaLabel="Paginación del historial de visitas" /> : null}</footer></Card>
          <Card title="Conversaciones"><div className="client-ficha__history-table"><DataTable columns={conversationColumns} rows={history.conversations} rowKey={(row)=>String(row.id)}/></div><footer className="table-footer"><span className="table-footer__count">Mostrando {conversationsRangeStart}–{conversationsRangeEnd} de {conversationsTotal} conversaciones</span>{conversationsPageCount > 1 ? <Pagination page={conversationsPage} pageCount={conversationsPageCount} onPageChange={setConversationsPage} ariaLabel="Paginación de conversaciones" /> : null}</footer></Card>
        </div>
      </Dialog>
    </PageFrame>
  );
}
