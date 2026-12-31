import { useStickToBottom } from "../domain/useStickToBottom";
import { Fragment, useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ArrowLeft, Bot, CheckCheck, CircleCheck, Clock, Copy, Info, Lock, Paperclip, SendHorizonal, ShieldAlert, UserRound, UserRoundPlus, WifiOff, Mic, Square, X } from "lucide-react";
import { ApiError, acknowledgeCase, apiErrorMessage, changeConversationState, getConversation, getConversationImpact, listActiveConversations, listConversations, listConversationTemplates, retryMessage, sendMedia, sendMessage, sendTemplateMessage } from "../../api";
import { useAsyncData, type AsyncDataState } from "../../hooks/useAsyncData";
import type { ConversationTemplate, ConversationThread as ThreadData, Message, PendingEmergency } from "../../types";
import { Avatar } from "../primitives/Avatar";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Dialog } from "../primitives/Dialog";
import { Icon } from "../primitives/Icon";
import { Input } from "../primitives/Input";
import { Menu, type MenuItem } from "../primitives/Menu";
import { StatusBadge } from "../primitives/StatusBadge";
import { Textarea } from "../primitives/Textarea";
import { EmptyState } from "../shared/EmptyState";
import { PageFrame } from "../shared/PageFrame";
import { StateMessage } from "../shared/StateMessage";
import { Markdown } from "../shared/Markdown";
import { EmergencyGateDialog, acknowledgementIndicator } from "./EmergencyGateDialog";
import { MessageAudio } from "../shared/MessageAudio";
import { CollapsibleMessages } from "../shared/CollapsibleMessages";
import { caseStatusLabel, caseStatusTone, conversationLabel } from "../shared/toneMaps";
import { pathForRoute } from "../domain/panelRoutes";
import { realtimeClient, type ConnectionStatus } from "../../realtime";
import { hasValidCoordinates, mapsUrl } from "../../lib/maps";
import "./ConversationThread.css";

/** The wide split tier: the header collapses to one identity row and every secondary action
 *  moves into the overflow menu (ODD conversaciones-tabla-escritorio S9). */
const WIDE_QUERY = "(min-width: 80rem)";
/** The phone tier the owner keeps as the reference: take and the chat information live in the menu. */
const NARROW_QUERY = "(max-width: 39.99rem)";
/** `window.matchMedia` is absent in jsdom, and a browser without it is treated as the desktop tier. */
function useMediaMatch(query: string) {
  const subscribe = useCallback((update: () => void) => {
    const list = window.matchMedia?.(query);
    list?.addEventListener("change", update);
    return () => list?.removeEventListener("change", update);
  }, [query]);
  return useSyncExternalStore(subscribe, () => window.matchMedia?.(query).matches ?? false);
}
/** The customer record is a route, not a client-side view: it keeps its full-page navigation. */
const openClientRecord = (customerId: number) => { window.location.href = pathForRoute({ view: "clients", clientId: customerId }); };

export interface ConversationThreadProps { conversationId?: number; data?: ThreadData | null; state?: AsyncDataState | "stale"; customerName?: (id: number) => string; refreshKey?: number; onMutate?: () => void; onBack?: () => void; onLeave?: () => void; interactive?: boolean; }
export function NoReplyNote() { return <StateMessage tone="info" role="status" title="Canal automático" detail="Este es un canal automático — no respondas a este mensaje (HH-5)." />; }
function messageAuthor(message: Message, customerId: number, customerName?: (id: number) => string) {
  return message.direction === "inbound"
    ? customerName?.(customerId) ?? `Cliente #${customerId}`
    : "Lumat";
}

function MessageBubble({ message, customerId, customerName }: { message: Message; customerId: number; customerName?: (id: number) => string }) {
  const author = messageAuthor(message, customerId, customerName);
  const outbound = message.direction === "outbound";
  const isText = message.msg_type === "text";
  const isSticker = message.msg_type === "sticker";
  const hasMedia = !isText && (Boolean(message.media_url || message.media_download_url) || ["image", "video", "audio", "document", "sticker"].includes(message.msg_type));
  const mediaUrl = message.media_download_url;
  const mediaLabel = message.caption || message.filename || "Archivo adjunto";
  const unavailable = hasMedia && message.media_available === false;
  const location = message.location;
  const validLocation = message.msg_type === "location" && hasValidCoordinates(location);
  const locationLabel = location?.name || location?.address || "Ubicación compartida";
  const mediaContent = !hasMedia ? null : unavailable ? <p className="conversation-thread__media-unavailable" role="status">Este archivo no está disponible.</p> : mediaUrl ? (() => {
    switch (message.msg_type) {
      case "image":
        return <a className="conversation-thread__image-link" href={mediaUrl} target="_blank" rel="noopener noreferrer" aria-label={`Abrir imagen: ${mediaLabel}`}><img className="conversation-thread__image" src={mediaUrl} alt={message.caption || "Imagen adjunta"} /></a>;
      case "video":
        return <video className="conversation-thread__video" src={mediaUrl} controls aria-label={message.caption || "Video adjunto"} />;
      case "audio":
        // Voice notes get a designed player (panel-polish S3): the native widget drew a white pill
        // over the bubble and stayed at 0:00 / 0:00 until the media was fully buffered.
        return <MessageAudio src={mediaUrl} label={message.caption || "Audio adjunto"} />;
      case "document":
        return <a className="conversation-thread__document" href={mediaUrl} download={message.filename || true}>{message.filename || message.caption || "Descargar documento"}</a>;
      case "sticker":
        return <img className="conversation-thread__sticker" src={mediaUrl} alt="Sticker de WhatsApp" />;
      default:
        return <a className="conversation-thread__document" href={mediaUrl} download>{message.caption || "Archivo adjunto"}</a>;
    }
  })() : <p className="conversation-thread__media-unavailable" role="status">Este archivo no está disponible.</p>;
  return <div className={`ai-agent-grammar__bubble-row${outbound ? " ai-agent-grammar__bubble-row--outbound" : ""}`} data-bubble aria-label={`Mensaje ${outbound ? "saliente" : "entrante"} de ${author}`}>
    <div className="ai-agent-grammar__bubble-stack">
      {/* One author label, above the outgoing bubble only: the mockup drops the per-message avatars
          that used to sit on both sides and keeps the speaker as text. */}
      {outbound ? <span className="ai-agent-grammar__message-meta">{author}</span> : null}
      <div className={`ai-agent-grammar__bubble${outbound ? " ai-agent-grammar__bubble--outbound" : ""}${isSticker ? " ai-agent-grammar__bubble--sticker" : ""}`}>
        {isSticker ? mediaContent : <>
          {isText ? <span>{message.text ?? "—"}{message.media_url ? " 📎" : null}</span> : <>
            {message.text ? <span>{message.text}</span> : null}
            {validLocation ? <a className="address-link" href={mapsUrl({ latitude: location!.latitude, longitude: location!.longitude })} target="_blank" rel="noopener noreferrer">{locationLabel}</a> : null}
            {mediaContent}
            {hasMedia && message.caption ? <p className="conversation-thread__media-caption">{message.caption}</p> : null}
          </>}
          {message.delivery_status === "failed" ? <span className="ai-agent-grammar__message-error" role="alert">Entrega fallida{message.delivery_error ? `: ${message.delivery_error}` : ""}</span> : null}
          {message.delivery_status === "unknown" ? <span className="ai-agent-grammar__message-error" role="status">Entrega sin confirmar</span> : null}
          <span className="conversation-thread__bubble-meta">
            <span>{message.created_at?.slice(11, 16) ?? "—"}</span>
            {outbound && message.delivery_status === "sent" ? <span className="conversation-thread__bubble-check" role="img" aria-label="Entregado"><Icon icon={CheckCheck} size="sm" /></span> : null}
          </span>
        </>}
      </div>
    </div>
  </div>;
}

function displayCapturedValue(value: unknown) {
  return typeof value === "object" && value !== null ? JSON.stringify(value) : String(value ?? "—");
}
// Captured data is free-form and can carry internal markers (e.g. `_pending`); hide those and
// humanize the key so the operator never reads a raw snake_case identifier.
const CAPTURED_LABELS: Record<string, string> = { name: "Nombre", comuna: "Comuna", urgencia: "Urgencia informada", urgencia_informada: "Urgencia informada", tipo_equipo: "Tipo de equipo", direccion: "Dirección", telefono: "Teléfono" };
const capturedLabel = (key: string) => CAPTURED_LABELS[key] ?? key.replace(/_/g, " ").replace(/^./, (character) => character.toUpperCase());
const capturedEntries = (data: Record<string, unknown>) => Object.entries(data).filter(([key]) => !key.startsWith("_"));
// Activity rows are persisted with a technical vocabulary (`classified` + `intent:<intent>`,
// `kb_retrieved` + `chunks:<n>`, `escalation` + `handoff:<reason>` — see app/services/realtime.py).
// Translate them into operator-facing Spanish so the chip is not raw machine text.
const ACTIVITY_LABELS: Record<string, string> = { classified: "Intención detectada", kb_retrieved: "Se consultó la base de conocimiento", escalation: "Derivado a atención humana", gas_instruction_guard: "Se corrigió una instrucción de seguridad", appliance_valve_guard: "Se evitó una instrucción sobre la llave de agua", appliance_scope_guard: "Se aclaró el alcance de los servicios" };
const INTENT_LABELS: Record<string, string> = { calefont: "calefón", caldera: "caldera", calefaccion: "calefacción", solicitar_visita: "solicitar una visita", valores: "valores", postventa: "postventa", consulta: "consulta", unknown: "sin determinar" };
function activityText(activity: { event: string; cause?: string | null }) {
  const base = ACTIVITY_LABELS[activity.event] ?? activity.event;
  const cause = activity.cause ?? "";
  if (activity.event === "classified" && cause.startsWith("intent:")) return `${base}: ${INTENT_LABELS[cause.slice(7)] ?? cause.slice(7)}`;
  if (activity.event === "kb_retrieved" && cause.startsWith("chunks:")) return `${base} (${cause.slice(7)} resultados)`;
  return base;
}
const MESSAGE_PREVIEW = 10;
/** F1/U6 (S11, S23) — the backend projects per-message retry eligibility and names the permitted
 *  next action in `retry_next_step`. This table only turns that projection into panel copy; it
 *  never decides whether a retry is allowed. Wording mirrors the backend's readable details (D4). */
const RETRY_NEXT_STEP_COPY: Record<string, string> = {
  take_control: "Tomá el control de la conversación para reintentar.",
  reactivate_attention: "Reactivá la atención de la conversación.",
  use_approved_template: "Usá una plantilla aprobada desde el flujo de plantillas.",
  unarchive_customer: "Desarchivá al cliente desde su ficha.",
  new_send_required: "Iniciá un nuevo envío verificado.",
  reconcile_delivery: "Revisá el estado del mensaje antes de volver a enviarlo.",
  wait_in_progress: "Esperá a que el envío en curso termine.",
  attach_media_again: "Adjuntá el archivo nuevamente en el composer.",
};
/** Safe local fallback per projected `retry_reason` for a projection without readable detail. */
const RETRY_REASON_FALLBACK: Record<string, string> = {
  message_outcome_unknown: "No pudimos confirmar si el mensaje fue entregado.",
  message_in_progress: "El mensaje se está enviando.",
  message_not_failed: "Solo se pueden reintentar mensajes con entrega fallida.",
  template_requires_template_flow: "Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas.",
  customer_merged: "El cliente fue fusionado con otro registro.",
  customer_archived: "El cliente está archivado.",
  conversation_closed: "La conversación está cerrada.",
  conversation_not_human: "La conversación está en modo agente.",
  reply_window_expired: "La ventana de atención de 24 horas venció.",
  original_recipient_unknown: "No podemos verificar el destinatario del mensaje anterior.",
  recipient_changed: "El destinatario cambió desde el intento anterior.",
  media_not_supported: "El asistente solo puede reintentar mensajes de texto.",
  media_unavailable: "El archivo original ya no está disponible.",
};
const RETRY_FALLBACK = "No se puede reintentar este mensaje.";
/** Deadlines whose retry refusal the operator must read beside the composer: the message failed to
 *  reach the customer, is still in flight, or its outcome is unknown. A sent message never raises
 *  a blocked notice even though the backend projects `message_not_failed` for it. */
const RETRY_BLOCKED_STATUSES = new Set(["failed", "unknown", "pending", "sending"]);
const retryBlocked = (message: Message) => message.retry_eligible === false && message.direction === "outbound" && RETRY_BLOCKED_STATUSES.has(message.delivery_status ?? "");
function retryReason(message: Message) {
  const projected = message.retry_detail?.trim();
  if (projected) return projected;
  return RETRY_REASON_FALLBACK[message.retry_reason ?? ""] ?? RETRY_FALLBACK;
}
/** The next permitted action from the projection, omitted when the reason already names it. */
function retryNextStep(message: Message) {
  const step = RETRY_NEXT_STEP_COPY[message.retry_next_step ?? ""];
  if (!step) return null;
  return retryReason(message).includes(step) ? null : step;
}
const retryPendingLabel = (messageId: number) => `Reintentando #${messageId}…`;
/** A 502 is a confirmed refusal: the operator reads the generic outcome, never the upstream body (D4). */
const mutationFailure = (error: unknown, fallback: string) => error instanceof ApiError && error.status === 502
  ? "No pudimos entregar el mensaje."
  : apiErrorMessage(error, fallback);

/** F6a: when the 24h window is closed the free-text/media composer is replaced by
 *  the operator's approved WhatsApp templates. The dialog loads the list each time
 *  it opens, keeps the operator's input on failure and reports the backend detail. */
function TemplatePicker({ conversationId, open, onClose, onSent }: { conversationId: number; open: boolean; onClose: () => void; onSent: (templateName: string) => void }) {
  const [loadState, setLoadState] = useState<"loading" | "ready" | "denied" | "error">("loading");
  const [templates, setTemplates] = useState<ConversationTemplate[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [selectedEvent, setSelectedEvent] = useState<string | null>(null);
  const [valuesByEvent, setValuesByEvent] = useState<Record<string, Record<string, string>>>({});
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoadState("loading");
    setLoadError(null);
    setSendError(null);
    setSelectedEvent(null);
    setValuesByEvent({});
    listConversationTemplates(conversationId).then(
      (response) => {
        if (!active) return;
        const list = response.templates ?? [];
        setTemplates(list);
        setSelectedEvent(list[0]?.event ?? null);
        setLoadState("ready");
      },
      (error: unknown) => {
        if (!active) return;
        if (error instanceof ApiError && error.status === 403) { setLoadState("denied"); return; }
        setLoadError(apiErrorMessage(error, "No pudimos cargar las plantillas."));
        setLoadState("error");
      },
    );
    return () => { active = false; };
  }, [conversationId, open, attempt]);
  const selectedTemplate = templates.find((template) => template.event === selectedEvent) ?? null;
  const currentValues = selectedTemplate ? valuesByEvent[selectedTemplate.event] ?? {} : {};
  const hasBlankParameter = selectedTemplate ? selectedTemplate.parameters.some((parameter) => !(currentValues[parameter] ?? "").trim()) : true;
  const canSubmit = selectedTemplate !== null && !sending && !hasBlankParameter;
  const submit = async () => {
    if (!selectedTemplate || !canSubmit) return;
    setSending(true);
    setSendError(null);
    try {
      const variables: Record<string, string> = {};
      for (const parameter of selectedTemplate.parameters) variables[parameter] = (currentValues[parameter] ?? "").trim();
      await sendTemplateMessage(conversationId, { event: selectedTemplate.event, variables });
      onSent(selectedTemplate.name);
    } catch (error) {
      setSendError(apiErrorMessage(error, "No pudimos enviar la plantilla."));
    } finally {
      setSending(false);
    }
  };
  return <Dialog open={open} onClose={onClose} title="Enviar plantilla" description="Elige una plantilla aprobada para reabrir la conversación con el cliente." variant="sheet">
    <div className="conversation-template-picker">
      {loadState === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando plantillas" /> : null}
      {loadState === "denied" ? <StateMessage tone="danger" role="alert" title="No tienes permiso para ver las plantillas" detail="Tu cuenta no tiene permiso para enviar plantillas desde esta conversación." /> : null}
      {loadState === "error" ? <><StateMessage tone="danger" role="alert" title="No pudimos cargar las plantillas" detail={loadError ?? undefined} /><div className="conversation-template-picker__actions"><Button variant="secondary" onClick={() => setAttempt((value) => value + 1)}>Reintentar</Button></div></> : null}
      {loadState === "ready" && templates.length === 0 ? <EmptyState title="No hay plantillas aprobadas disponibles" description="Cuando una plantilla de WhatsApp quede aprobada, podrás enviarla desde aquí." /> : null}
      {loadState === "ready" && templates.length > 0 ? <form className="conversation-template-picker__form" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <fieldset className="conversation-template-picker__options">
          <legend className="conversation-template-picker__legend">Plantillas aprobadas</legend>
          {templates.map((template) => <label key={template.event} className={`conversation-template-picker__option${selectedEvent === template.event ? " conversation-template-picker__option--selected" : ""}`}>
            <input className="conversation-template-picker__radio" type="radio" name="conversation-template" value={template.event} checked={selectedEvent === template.event} disabled={sending} onChange={() => { setSelectedEvent(template.event); setSendError(null); }} />
            <span className="conversation-template-picker__option-body">
              <span className="conversation-template-picker__name">{template.name}</span>
              <span className="conversation-template-picker__preview">{template.content}</span>
            </span>
          </label>)}
        </fieldset>
        {selectedTemplate ? <div className="conversation-template-picker__variables">
          {selectedTemplate.parameters.length > 0 ? selectedTemplate.parameters.map((parameter) => <Input key={parameter} label={parameter} value={currentValues[parameter] ?? ""} disabled={sending} onChange={(event) => setValuesByEvent((current) => ({ ...current, [selectedTemplate.event]: { ...(current[selectedTemplate.event] ?? {}), [parameter]: event.target.value } }))} />) : <p className="conversation-template-picker__no-vars">Esta plantilla no requiere variables.</p>}
        </div> : null}
        {sendError ? <StateMessage tone="danger" role="alert" title="No pudimos enviar la plantilla" detail={sendError} /> : null}
        <div className="conversation-template-picker__actions">
          <Button variant="secondary" onClick={onClose} disabled={sending}>Cancelar</Button>
          <Button type="submit" disabled={!canSubmit}>{sending ? "Enviando…" : "Enviar plantilla al cliente"}</Button>
        </div>
      </form> : null}
    </div>
  </Dialog>;
}
/** Day separator label, e.g. "9 de octubre de 2026", the shape the mockup uses above each day. */
const formatDay = (isoDay: string) => new Intl.DateTimeFormat("es-CL", { dateStyle: "long" }).format(new Date(`${isoDay}T12:00:00`));
// The state chip carries the full label while the split pane can host it and this compact one
// when it cannot — the chip shortens before the customer name truncates (S9b).
const SHORT_STATE_LABELS: Record<string, string> = { bot: "Agente", human: "Humana", closed: "Cerrada" };
const shortStateLabel = (state: string) => SHORT_STATE_LABELS[state] ?? conversationLabel(state);
// Case priority arrives as either the API's English enum or the domain's Spanish value.
const PRIORITY_LABELS: Record<string, string> = { high: "Prioridad alta", alta: "Prioridad alta", medium: "Prioridad normal", media: "Prioridad normal", normal: "Prioridad normal", low: "Prioridad baja", baja: "Prioridad baja" };
const priorityLabel = (value: string) => PRIORITY_LABELS[value] ?? `Prioridad ${value}`;
const priorityTone = (value: string) => value === "high" || value === "alta" ? "warning" as const : "neutral" as const;

function ConversationContext({ conversation }: { conversation: NonNullable<ThreadData["conversation"]> }) {
  const customer = conversation.customer;
  const caseData = conversation.case;
  const phone = customer?.phone_e164 ?? conversation.wa_phone ?? null;
  const caseStatus = conversation.case_status ?? caseData?.status ?? null;
  const casePriority = conversation.case_priority ?? caseData?.priority ?? null;
  const emergencyAcknowledgedAt = conversation.acknowledged_at ?? caseData?.acknowledged_at ?? null;
  const emergencyAckBy = caseData?.ack_by ?? conversation.ack_by ?? null;
  const isEmergency = Boolean(caseData?.emergency ?? conversation.emergency);
  const ackIndicator = isEmergency ? acknowledgementIndicator(emergencyAcknowledgedAt, emergencyAckBy) : null;
  const acknowledgementLabel = ackIndicator ?? "Pendiente";
  const captured = conversation.captured_data ?? {};
  const capturedRows = capturedEntries(captured);
  // The capture flow can leave location unanswered while the customer's ficha already knows it.
  // Fall back to the profile so the operator never sees an empty section for known data.
  const capturedKeys = new Set(Object.keys(captured).map((key) => key.toLowerCase()));
  const profileRows: Array<[string, string]> = [];
  if (customer?.comuna && !capturedKeys.has("comuna")) profileRows.push(["Comuna", customer.comuna]);
  if (customer?.address && !capturedKeys.has("direccion") && !capturedKeys.has("address")) profileRows.push(["Dirección", customer.address]);
  return <aside className="ai-agent-grammar__inspector" aria-label="Inspector de conversación">
      {customer ? <section className="conversation-context__section" aria-labelledby="conversation-customer-heading">
        <h2 id="conversation-customer-heading">Cliente</h2>
        <div className="conversation-context__customer">
          <Avatar name={customer.name ?? phone ?? "Cliente"} />
          <div className="conversation-context__customer-body">
            <strong>{customer.name ?? "Sin nombre"}</strong>
            <span className="conversation-context__phone">{phone ?? "Sin teléfono"}{phone ? <button type="button" className="conversation-context__copy" aria-label="Copiar teléfono" onClick={() => void navigator.clipboard?.writeText(phone)}><Copy aria-hidden="true" /></button> : null}</span>
          </div>
        </div>
      </section> : null}
      {caseData ? <section className="conversation-context__section" aria-labelledby="conversation-case-heading">
        <div className="conversation-context__case-head"><h2 id="conversation-case-heading">Caso vinculado</h2>{conversation.case_id != null ? <a className="conversation-context__case-link" href={pathForRoute({ view: "clients", clientId: conversation.customer_id, clientTab: "cases" })}>Ver caso <span aria-hidden="true">→</span></a> : null}</div>
        <p className="conversation-context__case-title">{caseData.service}</p>
        <div className="conversation-context__badges">{caseStatus ? <Badge tone={caseStatusTone(caseStatus)}>{caseStatusLabel(caseStatus)}</Badge> : null}{casePriority ? <Badge tone={priorityTone(casePriority)}>{priorityLabel(casePriority)}</Badge> : null}</div>
        {caseData.summary ? <div className="conversation-context__case-summary"><Markdown content={caseData.summary} /></div> : null}
        <dl><div className="ai-agent-grammar__detail"><dt>Emergencia</dt><dd>{conversation.emergency ? "Sí" : "No"}</dd></div><div className="ai-agent-grammar__detail"><dt>Reconocimiento</dt><dd>{acknowledgementLabel}</dd></div></dl>
      </section> : null}
      {capturedRows.length > 0 || profileRows.length > 0 ? <details open><summary>Datos capturados</summary><dl>{capturedRows.map(([key, value]) => <div className="ai-agent-grammar__detail" key={key}><dt>{capturedLabel(key)}</dt><dd>{displayCapturedValue(value)}</dd></div>)}{profileRows.map(([label, value]) => <div className="ai-agent-grammar__detail" key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl></details> : null}
  </aside>;
}
export function ConversationThread({ conversationId, data: controlledData, state: controlledState, customerName, refreshKey = 0, onMutate, onBack, onLeave, interactive = false }: ConversationThreadProps) {
  const [text, setText] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [caption, setCaption] = useState("");
  const [recording, setRecording] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const cancelRecordingRef = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const [messagesExpanded, setMessagesExpanded] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [closeError, setCloseError] = useState<string | null>(null);
  const [retryPendingId, setRetryPendingId] = useState<number | null>(null);
  const [retryFeedback, setRetryFeedback] = useState<string | null>(null);
  const retryInFlightRef = useRef<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  // Collapsed when a conversation opens: the thread is what the operator came for, and the details
  // are one click away. Narrow screens hide the overlay entirely (ConversationThread.css) and use
  // the "Información del chat" sheet from the conversation menu instead.
  const [detailOpen, setDetailOpen] = useState(false);
  const [templatePickerOpen, setTemplatePickerOpen] = useState(false);
  const [templateFeedback, setTemplateFeedback] = useState<string | null>(null);
  const [ackBusy, setAckBusy] = useState(false);
  const [ackError, setAckError] = useState<string | null>(null);
  const [ackedCaseIds, setAckedCaseIds] = useState<number[]>([]);
  const [gateDismissed, setGateDismissed] = useState(false);
  const ackInFlightRef = useRef(false);
  const [closeConfirm, setCloseConfirm] = useState<{ conversationId: number; openCases: number } | null>(null);
  // Tier gates for the header band and its single overflow menu (S9). The CSS handles the layout;
  // these decide which actions live inside the menu at each tier.
  const wideThread = useMediaMatch(WIDE_QUERY);
  const narrowThread = useMediaMatch(NARROW_QUERY);
  const [connection, setConnection] = useState<ConnectionStatus>("disconnected");
  const [liveActivity, setLiveActivity] = useState<Array<{ event: string; cause?: string | null; actor?: string | null }>>([]);
  const fetchThread = useCallback(async () => { if (conversationId === undefined) throw new Error("conversation id is required"); return getConversation(conversationId, messagesExpanded ? undefined : MESSAGE_PREVIEW); }, [conversationId, messagesExpanded, refreshKey]);
  const fetched = useAsyncData(fetchThread, controlledData === undefined, refreshKey);
  const data = controlledData ?? fetched.data;
  const state = controlledState ?? (controlledData !== undefined ? "ready" : fetched.state);
  const conversation = data?.conversation;
  // R3-001: a pending impact check must never confirm on the conversation that replaced it.
  const activeConversationIdRef = useRef<number | undefined>(conversation?.id ?? conversationId);
  activeConversationIdRef.current = conversation?.id ?? conversationId;
  const messages = data?.messages ?? [];
  const pendingEmergencies = (data?.pending_emergencies ?? []).filter((item) => !ackedCaseIds.includes(item.id));
  const gateEmergency = pendingEmergencies[0] ?? null;
  const gateOpen = gateEmergency !== null && !gateDismissed;
  const loading = state === "loading";
  const showContent = !loading && !gateOpen && !gateDismissed;
  const contextualAckNote = conversation && (conversation.case?.emergency ?? conversation.emergency)
    ? acknowledgementIndicator(conversation.acknowledged_at ?? conversation.case?.acknowledged_at, conversation.case?.ack_by ?? conversation.ack_by)
    : null;
  const { scrollRef, onScroll } = useStickToBottom<HTMLElement>(
    conversation?.id ?? conversationId, messages.length, messages.at(-1)?.id, liveActivity.length,
  );
  const refresh = fetched.retry;
  const toggleMessages = () => { setMessagesExpanded((value) => !value); refresh(); };
  useEffect(() => {
    if (controlledData !== undefined || conversationId === undefined) return;
    const unsubscribe = realtimeClient.subscribe((event) => {
      if (event.type !== "snapshot" && event.conversation_id !== conversationId) return;
      if (event.type === "activity") setLiveActivity((current) => [...current, event.data as { event: string; cause?: string | null; actor?: string | null }]);
      if (event.type === "snapshot") {
        const activity = (event.data as { activity?: Array<{ conversation_id?: number; event: string; cause?: string | null; actor?: string | null }> }).activity ?? [];
        setLiveActivity(activity.filter((item) => item.conversation_id === conversationId));
      }
      if (event.type === "message" || event.type === "conversation" || event.type === "snapshot") refresh();
    });
    const unsubscribeStatus = realtimeClient.subscribeStatus(setConnection);
    const unregisterRecovery = realtimeClient.registerRecovery(async () => {
      await Promise.all([getConversation(conversationId), listConversations(), listActiveConversations()]);
      refresh();
    });
    realtimeClient.connect();
    return () => { unsubscribe(); unsubscribeStatus(); unregisterRecovery(); };
  }, [controlledData, conversationId, refresh]);
  const windowOpen = conversation?.reply_window_open === true;
  const replyWindowExpiresAt = conversation?.reply_window_expires_at ?? null;
  // The thread stays open when the customer's 24-hour window lapses: refresh so the composer and the
  // retry projection switch to the expired-window truth without the operator reloading.
  useEffect(() => {
    if (!replyWindowExpiresAt) return;
    const expiresAt = Date.parse(replyWindowExpiresAt);
    if (Number.isNaN(expiresAt)) return;
    const delay = expiresAt - Date.now();
    if (delay <= 0) return;
    const timer = window.setTimeout(() => refresh(), delay);
    return () => window.clearTimeout(timer);
  }, [replyWindowExpiresAt, refresh]);
  /** The locked composer names its real cause. The 24-hour customer window belongs to a
   *  taken-over conversation, so quoting it for a closed or bot-owned thread would send the
   *  operator looking for a window that is not what blocks the reply. */
  const lockedComposerReason = conversation?.state === "closed"
    ? "Conversación cerrada · el envío no está disponible."
    : "Toma la conversación para responder.";
  const releaseStream = () => { streamRef.current?.getTracks().forEach((track) => track.stop()); streamRef.current = null; };
  useEffect(() => () => { cancelRecordingRef.current = true; recorderRef.current?.stop(); releaseStream(); }, []);
  // Formats Meta accepts come first so a browser that can produce one is left untouched by the
  // server. Chromium only offers webm, which Meta rejects: the api remuxes it to ogg/opus before
  // uploading, so the recording works everywhere instead of being disabled outside Firefox/Safari.
  const supportedRecordingMime = typeof MediaRecorder !== "undefined"
    ? ["audio/ogg;codecs=opus", "audio/mp4", "audio/aac", "audio/webm;codecs=opus", "audio/webm"].find((mime) => MediaRecorder.isTypeSupported(mime)) ?? null
    : null;
  const recordingExtension = (mime: string) => ["audio/ogg", "audio/mp4", "audio/webm", "audio/aac"]
    .find((container) => mime.startsWith(container))?.split("/")[1] ?? "ogg";
  const mutate = async (action: () => Promise<unknown>) => { setBusy(true); setMutationError(null); setRetryFeedback(null); try { await action(); setText(""); onMutate?.(); refresh(); } catch (error) { setMutationError(mutationFailure(error, "No se pudo completar la acción")); const status = error instanceof ApiError ? error.status : undefined; if (status === 409 || status === 422) refresh(); } finally { setBusy(false); } };
  /** F3 U8 (S2/P-02): closing is never blocked by open cases, but when the impact
   *  reports them the operator confirms first; the dialog names the count. */
  const requestClose = async () => {
    if (!conversation || busy) return;
    const requestedId = conversation.id;
    const requestedVersion = conversation.version ?? 0;
    setBusy(true);
    setCloseError(null);
    setMutationError(null);
    setRetryFeedback(null);
    let openCases = 0;
    try {
      const impact = await getConversationImpact(requestedId);
      openCases = impact.open_cases;
    } catch (error) {
      if (activeConversationIdRef.current === requestedId) {
        setCloseError(apiErrorMessage(error, "No pudimos comprobar el impacto antes de cerrar."));
      }
      setBusy(false);
      return;
    }
    setBusy(false);
    if (activeConversationIdRef.current !== requestedId) return;
    if (openCases > 0) {
      setCloseConfirm({ conversationId: requestedId, openCases });
      return;
    }
    await mutate(() => changeConversationState(requestedId, "closed", requestedVersion));
  };
  const confirmClose = () => {
    if (!conversation || !closeConfirm || closeConfirm.conversationId !== conversation.id) {
      setCloseConfirm(null);
      return;
    }
    const id = closeConfirm.conversationId;
    const version = conversation.version ?? 0;
    setCloseConfirm(null);
    void mutate(() => changeConversationState(id, "closed", version));
  };
  /** One retry in flight per message: the ref stops a double click that beats React's pending state,
   *  and the pending state disables the control for pointer and keyboard alike (S11). */
  const retryDelivery = async (message: Message) => {
    if (!conversation || retryInFlightRef.current.has(message.id)) return;
    retryInFlightRef.current.add(message.id);
    setRetryPendingId(message.id);
    setRetryFeedback(null);
    setMutationError(null);
    try {
      await retryMessage(conversation.id, message.id);
      setRetryFeedback(`El reintento del mensaje #${message.id} fue aceptado. Actualizamos el estado de la conversación.`);
      onMutate?.();
      refresh();
    } catch (error) {
      setMutationError(mutationFailure(error, "No pudimos reintentar la entrega."));
      // 409/422: the state or the eligibility moved under the operator. Reload the projection so no
      // stale affordance survives the refusal (S23).
      const status = error instanceof ApiError ? error.status : undefined;
      if (status === 409 || status === 422) refresh();
    } finally {
      retryInFlightRef.current.delete(message.id);
      setRetryPendingId(null);
    }
  };
  const sendSelectedFile = (file: File, fileCaption = "") => {
    if (!conversationId || busy) return;
    void mutate(async () => { await sendMedia(conversationId, { file, requestId: globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`, ...(fileCaption.trim() ? { caption: fileCaption.trim() } : {}) }); setSelectedFile(null); setCaption(""); });
  };
  const startRecording = async () => {
    if (!windowOpen || busy || !supportedRecordingMime) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      cancelRecordingRef.current = false;
      const recorder = new MediaRecorder(stream, { mimeType: supportedRecordingMime });
      recorderRef.current = recorder;
      recorder.ondataavailable = (event) => { if (event.data.size) chunksRef.current.push(event.data); };
      recorder.onstop = () => {
        releaseStream();
        recorderRef.current = null;
        setRecording(false);
        if (!cancelRecordingRef.current && chunksRef.current.length && conversationId) {
          const blob = new Blob(chunksRef.current, { type: supportedRecordingMime });
          const extension = recordingExtension(supportedRecordingMime);
          sendSelectedFile(new File([blob], `audio-${Date.now()}.${extension}`, { type: supportedRecordingMime }));
        }
      };
      recorder.start();
      setRecordingSeconds(0);
      setRecording(true);
    } catch (error) { setMutationError(error instanceof Error ? error.message : "No se pudo acceder al micrófono"); }
  };
  const stopRecording = (cancel = false) => { cancelRecordingRef.current = cancel; recorderRef.current?.stop(); if (cancel) { releaseStream(); setRecording(false); } };
  useEffect(() => { if (!recording) return; const timer = window.setInterval(() => setRecordingSeconds((value) => value + 1), 1000); return () => window.clearInterval(timer); }, [recording]);
  const acknowledgesEmergency = Boolean(conversation?.case && conversation?.emergency && !conversation.acknowledged_at && conversation.case_id != null);
  const conversationMenuItems = (options: { includeTake?: boolean; includeInfo?: boolean; includeDetails?: boolean; includeClient?: boolean } = {}): MenuItem[] => conversation ? [
    ...(options.includeDetails ? [{ value: "details", label: "Detalles del cliente", icon: Info }] : []),
    ...(options.includeClient ? [{ value: "client", label: "Cliente", icon: UserRound }] : []),
    ...(options.includeInfo ? [{ value: "info", label: "Información del chat", icon: Info }] : []),
    ...(options.includeTake ? [{ value: "human", label: "Tomar conversación", icon: UserRoundPlus, disabled: busy || conversation.state === "human" }] : []),
    { value: "bot", label: "Devolver al agente", icon: Bot, disabled: busy || conversation.state !== "human" },
    { value: "closed", label: "Cerrar conversación", icon: CircleCheck, disabled: busy || conversation.state !== "human" },
    ...(acknowledgesEmergency ? [{ value: "acknowledge", label: "Reconocer emergencia", icon: ShieldAlert, disabled: busy }] : []),
  ] : [];
  const runMenuAction = (value: string) => {
    if (value === "info") { setInfoOpen(true); return; }
    if (!conversation) return;
    if (value === "details") { setDetailOpen((open) => !open); return; }
    if (value === "client") { openClientRecord(conversation.customer_id); return; }
    if (value === "human") void mutate(() => changeConversationState(conversation.id, "human", conversation.version ?? 0));
    else if (value === "bot") void mutate(() => changeConversationState(conversation.id, "bot", conversation.version ?? 0));
    else if (value === "closed") void requestClose();
    else if (value === "acknowledge" && conversation.case_id != null) void mutate(() => acknowledgeCase(conversation.case_id!));
    // Any other value is deliberately ignored: an unknown menu action must never mutate state
    // (previously anything unexpected fell through to emergency acknowledgement).
  };
  // Ordered once in the markup: the primary take action, the phone-only client record, then the
  // single overflow menu last (S9). From 80rem the header is one row of avatar, name, phone/id, state,
  // take and three dots: the client record and the client details move into that menu, and
  // ConversationThread.css hides their inline controls. On a phone the client record stays its own
  // control while the menu carries take and the chat information — the owner's reference layout.
  const takeable = interactive && conversation !== undefined && conversation.state !== "human";
  const takeAction = conversation ? <Button className="conversation-thread__take" aria-label="Tomar conversación" title="Tomar conversación" disabled={busy} onClick={() => void mutate(() => changeConversationState(conversation.id, "human", conversation.version ?? 0))}><UserRoundPlus aria-hidden="true" /><span className="conversation-thread__take-label">Tomar conversación</span></Button> : null;
  const overflowMenu = conversation && interactive
    ? <span className="conversation-thread__menu"><Menu trigger="icon" align="end" collisionPadding={8} label="Acciones de la conversación" disabled={busy} items={conversationMenuItems({ includeTake: narrowThread, includeInfo: narrowThread, includeDetails: wideThread, includeClient: wideThread })} onSelect={runMenuAction} /></span>
    : null;
  const loadError = fetched.error;
  const loadTitle = loadError instanceof ApiError && loadError.status === 401 ? "Sesión requerida" : loadError instanceof ApiError && loadError.status === 403 ? "No tienes permiso para ver este panel" : "No pudimos cargar la conversación";
  const displayName = conversation ? (conversation.customer?.name ?? customerName?.(conversation.customer_id) ?? `Cliente #${conversation.customer_id}`) : undefined;
  const phone = conversation?.customer?.phone_e164 ?? conversation?.wa_phone ?? null;
  const leaveEmergencyGate = () => {
    setGateDismissed(true);
    if (onBack) { onBack(); return; }
    onLeave?.();
  };
  const acknowledgeEmergency = async (emergency: PendingEmergency) => {
    if (ackBusy || ackInFlightRef.current) return;
    ackInFlightRef.current = true;
    setAckBusy(true);
    setAckError(null);
    try {
      const result = await acknowledgeCase(emergency.id);
      if (result?.acknowledged !== false) setAckedCaseIds((current) => current.includes(emergency.id) ? current : [...current, emergency.id]);
      onMutate?.();
      refresh();
      if (result?.acknowledged === false && !result.case?.acknowledged_at) setAckError("No pudimos reconocer la emergencia. Reintenta.");
    } catch (error) {
      setAckError(apiErrorMessage(error, "No pudimos reconocer la emergencia."));
    } finally {
      ackInFlightRef.current = false;
      setAckBusy(false);
    }
  };
  // Opening another conversation is a fresh start: the details collapse again instead of staying
  // open from the previous customer, and a pending template dialog/feedback never carries over.
  useEffect(() => { setDetailOpen(false); setTemplatePickerOpen(false); setTemplateFeedback(null); setRetryFeedback(null); setMutationError(null); setCloseError(null); setCloseConfirm(null); setAckBusy(false); setAckError(null); setAckedCaseIds([]); setGateDismissed(false); ackInFlightRef.current = false; }, [conversationId]);
  return <PageFrame className="conversations-page conversation-thread-page" title="" state={state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando conversación" /> : state === "error" ? <><StateMessage tone="danger" role="alert" title={loadTitle} /><Button variant="secondary" onClick={refresh}>Reintentar</Button></> : state === "stale" ? <StateMessage tone="warning" role="status" title="Datos posiblemente desactualizados" detail="Mostramos la información disponible." /> : null}>
      {showContent ? <header className="conversation-thread__header">
        {onBack ? <Button variant="tertiary" className="conversation-thread__back" aria-label="Volver a conversaciones" onClick={onBack}><ArrowLeft aria-hidden="true" /></Button> : null}
        {conversation ? <Avatar className="conversation-thread__hero-avatar" name={displayName ?? "Conversación"} /> : null}
        <div className="conversation-thread__heading">
          {/* One line, truncated, full name in `title`: the wide row never wraps (S9). */}
          <h1 title={displayName}>{displayName ?? "Conversación"}</h1>
          {conversation ? <span className="conversation-thread__header-meta">{phone ? `${phone} · ` : ""}#{conversation.id}</span> : null}
          {/* One chip, two labels: ConversationThread.css shows the full one while the heading can
              host it and the compact one when it cannot (S9b). Both are hidden from assistive
              technology — the wrapper already announces the full state name at every width — and a
              state whose compact label is already the full one carries a single badge. */}
          {conversation ? <span className="conversation-thread__state" role="status" aria-label={conversationLabel(conversation.state)}>
            <span className="conversation-thread__state-long" aria-hidden="true"><StatusBadge status={conversation.state as "bot" | "human" | "closed"} /></span>
            {shortStateLabel(conversation.state) !== conversationLabel(conversation.state) ? <span className="conversation-thread__state-short" aria-hidden="true"><StatusBadge status={conversation.state as "bot" | "human" | "closed"} label={shortStateLabel(conversation.state)} /></span> : null}
          </span> : null}
        </div>
        {conversation ? <div className="conversation-thread__header-actions">
          {takeable ? takeAction : null}
          <Button className="conversation-thread__info" variant="secondary" aria-label="Detalles del cliente" aria-pressed={detailOpen} onClick={() => setDetailOpen((open) => !open)}><Icon icon={Info} size="sm" /></Button>
          <Button className="conversation-thread__client" variant="secondary" aria-label="Cliente" onClick={() => openClientRecord(conversation.customer_id)}><UserRound aria-hidden="true" /><span>Cliente</span></Button>
          {overflowMenu}
        </div> : null}
      </header> : null}
        {showContent && conversation && contextualAckNote ? <p className="conversation-thread__ack-note" role="status"><ShieldAlert aria-hidden="true" />{contextualAckNote}</p> : null}
      {showContent && connection !== "connected" ? <p className="conversations-offline" role="status"><Icon icon={WifiOff} aria-hidden="true" /><strong>{connection === "reconnecting" ? "Reconectando la conexión en tiempo real." : "Sin conexión en tiempo real."}</strong><span>El histórico guardado sigue disponible.</span></p> : null}
       {!showContent ? null : !data || messages.length === 0 ? <EmptyState title="No hay registros" description="Esta conversación no tiene mensajes para mostrar." /> : <div className="conversation-workspace">
         <main className="ai-agent-grammar__main" aria-label="Conversación">
         <div className="conversation-thread__thread">
           <CollapsibleMessages total={data.messages_total ?? messages.length} expanded={messagesExpanded} onToggle={toggleMessages}>
         <section ref={scrollRef} onScroll={onScroll} tabIndex={0} className="ai-agent-grammar__thread-area" aria-label="Mensajes de la conversación">
           <div className="ai-agent-grammar__bubbles">{messages.map((message, index) => {
             const day = message.created_at?.slice(0, 10) ?? null;
             const previousDay = index > 0 ? messages[index - 1]?.created_at?.slice(0, 10) ?? null : null;
             return <Fragment key={message.id}>
               {day && day !== previousDay ? <div className="conversation-thread__day" role="separator">{formatDay(day)}</div> : null}
               <MessageBubble message={message} customerId={conversation?.customer_id ?? 0} customerName={(id) => conversation?.customer?.name ?? customerName?.(id) ?? `Cliente #${id}`} />
             </Fragment>;
           })}</div>
          {liveActivity.length > 0 ? <div className="ai-agent-grammar__activity-list" aria-label="Actividad persistida">{liveActivity.map((activity, index) => <div className="ai-agent-grammar__activity" role="status" key={`${activity.event}-${index}`}><span aria-hidden="true">✦</span><span className="ai-agent-grammar__activity-chip">{activityText(activity)}</span></div>)}</div> : null}
         {!interactive ? <NoReplyNote /> : null}
         {conversation?.state === "human" ? <div className="ai-agent-grammar__handoff" aria-label="Traspaso a atención humana">La conversación está en atención humana.</div> : null}
         </section>
           </CollapsibleMessages>
         </div>
         {interactive ? <div className="ai-agent-grammar__composer-zone">
           {messages.filter((m) => m.retry_eligible === true).map((m) => <Button key={`retry-${m.id}`} variant="secondary" disabled={busy || retryPendingId === m.id} aria-label={`Reintentar entrega #${m.id}`} onClick={() => void retryDelivery(m)}>{retryPendingId === m.id ? retryPendingLabel(m.id) : `Reintentar entrega #${m.id}`}</Button>)}
           {messages.filter(retryBlocked).map((m) => {
             const nextStep = retryNextStep(m);
             // A failed template (or a lapsed window) is resent only from the approved-template flow.
             // When the free-text composer already swaps to that action, it is not duplicated here.
             const templateAction = m.retry_next_step === "use_approved_template" && conversation?.state === "human" && windowOpen;
             return <Fragment key={`retry-blocked-${m.id}`}>
               <StateMessage tone={m.retry_next_step === "wait_in_progress" ? "info" : "warning"} role="status" title={`Mensaje #${m.id}: ${retryReason(m)}`} detail={nextStep ?? undefined} />
               {templateAction ? <Button variant="secondary" aria-label={`Enviar plantilla para el mensaje #${m.id}`} onClick={() => { setTemplateFeedback(null); setTemplatePickerOpen(true); }}>Enviar plantilla</Button> : null}
             </Fragment>;
           })}
           {conversation?.state === "human" ? (windowOpen ? <form className="ai-agent-grammar__composer" aria-label="Responder a la conversación" onSubmit={(e) => { e.preventDefault(); if (conversationId && text.trim()) void mutate(() => sendMessage(conversationId, { text: text.trim() })); }}>
             <div className="ai-agent-grammar__composer-row"><div className="ai-agent-grammar__composer-field"><Textarea label="Respuesta" placeholder="Escribe un mensaje" value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></div>
             <div className="conversation-thread__media-tools">
               <input ref={inputRef} className="conversation-thread__file-input" type="file" aria-label="Adjuntar archivo" accept="image/*,video/*,audio/*,application/pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv" disabled={busy} onChange={(event) => { setSelectedFile(event.target.files?.[0] ?? null); setCaption(""); event.currentTarget.value = ""; }} />
               <Button className="conversation-thread__icon-button" variant="secondary" aria-label="Adjuntar archivo" title="Adjuntar archivo" disabled={busy} onClick={() => inputRef.current?.click()}><Paperclip aria-hidden="true" /></Button>
               {recording ? <><span role="timer" aria-label="Tiempo de grabación">{Math.floor(recordingSeconds / 60)}:{String(recordingSeconds % 60).padStart(2, "0")}</span><Button variant="secondary" aria-label="Cancelar grabación" disabled={busy} onClick={() => stopRecording(true)}>Cancelar</Button><Button aria-label="Detener y enviar audio" disabled={busy} onClick={() => stopRecording(false)}><Square aria-hidden="true" />Detener y enviar</Button></> : <Button className="conversation-thread__icon-button" variant="secondary" aria-label="Grabar audio" disabled={busy || !supportedRecordingMime} title={!supportedRecordingMime ? "La grabación de audio no está disponible en este navegador." : "Grabar audio"} onClick={() => void startRecording()}><Mic aria-hidden="true" /></Button>}
               {!supportedRecordingMime ? <span className="conversation-thread__recording-help">La grabación de audio no está disponible en este navegador.</span> : null}
             </div>
               <Button className="conversation-thread__icon-button" type="submit" aria-label="Enviar respuesta" title="Enviar respuesta" disabled={busy || !text.trim()}><SendHorizonal aria-hidden="true" /></Button>
             </div>
             {selectedFile ? <div className="conversation-thread__selected-file"><span>{selectedFile.name} · {(selectedFile.size / 1024).toFixed(1)} KB</span><Textarea label="Texto del archivo (opcional)" rows={2} value={caption} disabled={busy} onChange={(event) => setCaption(event.target.value)} /><Button disabled={busy} onClick={() => sendSelectedFile(selectedFile, caption)}>Enviar archivo</Button></div> : null}
           </form> : <div className="ai-agent-grammar__composer conversation-template-composer">
             <p className="conversation-thread__window-note" role="status" aria-label="Fuera de la ventana de 24 horas"><Icon icon={Clock} aria-hidden="true" /> Fuera de la ventana de 24 horas · el envío libre no está disponible; envía una plantilla aprobada.</p>
             <div className="conversation-template-composer__actions"><Button type="button" aria-label="Enviar plantilla" onClick={() => { setTemplateFeedback(null); setTemplatePickerOpen(true); }} disabled={busy}><Icon icon={SendHorizonal} aria-hidden="true" />Enviar plantilla</Button></div>
           </div>) : <div className="ai-agent-grammar__composer ai-agent-grammar__composer--locked">
             <p className="conversation-thread__window-note" role="status" aria-label={lockedComposerReason}><Icon icon={Lock} aria-hidden="true" /> {lockedComposerReason}</p>
             <div className="ai-agent-grammar__composer-row"><div className="ai-agent-grammar__composer-field"><Icon icon={Lock} aria-hidden="true" className="ai-agent-grammar__composer-lock" /><Textarea label="Respuesta" rows={1} placeholder="Respuesta no disponible" value="" disabled onChange={() => {}} /></div><Button className="conversation-thread__icon-button" aria-label="Enviar respuesta" title="Enviar respuesta" disabled><SendHorizonal aria-hidden="true" /></Button></div>
           </div>}
           {templateFeedback ? <p className="conversation-thread__template-feedback" role="status">{templateFeedback}</p> : null}
           {retryFeedback ? <StateMessage tone="success" role="status" title="Reintento enviado" detail={retryFeedback} /> : null}
           {closeError ? <StateMessage tone="danger" role="alert" title="No pudimos comprobar el impacto antes de cerrar" detail={closeError} /> : null}
          {mutationError ? <StateMessage tone="danger" role="alert" title="La entrega falló" detail={mutationError} /> : null}
         </div> : null}
           </main>{conversation ? <>
             {detailOpen ? <div className="conversation-thread__detail" role="dialog" aria-label="Detalles del cliente">
               <div className="conversation-thread__detail-head"><h2>Detalles del cliente</h2><Button variant="tertiary" aria-label="Cerrar detalles del cliente" onClick={() => setDetailOpen(false)}><X aria-hidden="true" /></Button></div>
               <ConversationContext conversation={conversation} />
             </div> : null}
           </> : null}</div>}
      {gateDismissed ? <StateMessage tone="info" role="status" title="Emergencia pendiente" detail="Vuelve a la cola de conversaciones para continuar." /> : null}
      {gateOpen && gateEmergency ? <EmergencyGateDialog
        customerName={displayName}
        emergency={gateEmergency}
        busy={ackBusy}
        error={ackError}
        onLeave={leaveEmergencyGate}
        onAcknowledge={() => void acknowledgeEmergency(gateEmergency)}
      /> : null}
      {showContent && interactive && conversation && infoOpen ? <Dialog open onClose={() => setInfoOpen(false)} title="Información del chat" variant="sheet"><ConversationContext conversation={conversation} /></Dialog> : null}
      {showContent && interactive && conversation && closeConfirm && closeConfirm.conversationId === conversation.id ? <Dialog open onClose={() => setCloseConfirm(null)} title={`Cerrar conversación #${closeConfirm.conversationId}`} description="La conversación se cerrará. Los casos y visitas asociados no se modifican." icon={ShieldAlert} variant="sheet">
        <p className="dialog__message" role="status">Esta conversación tiene {closeConfirm.openCases} {closeConfirm.openCases === 1 ? "caso abierto" : "casos abiertos"}. Cerrarla no cierra ni modifica esos casos ni sus visitas.</p>
        <div className="dialog__actions">
          <Button variant="secondary" disabled={busy} onClick={() => setCloseConfirm(null)}>Cancelar</Button>
          <Button disabled={busy} onClick={confirmClose}>{busy ? "Cerrando…" : "Confirmar cierre"}</Button>
        </div>
      </Dialog> : null}
      {showContent && interactive && conversation && conversation.state === "human" && (!windowOpen || templatePickerOpen) ? <TemplatePicker conversationId={conversation.id} open={templatePickerOpen} onClose={() => setTemplatePickerOpen(false)} onSent={(templateName) => { setTemplatePickerOpen(false); setTemplateFeedback(`Plantilla enviada: ${templateName}.`); onMutate?.(); refresh(); }} /> : null}
    </PageFrame>;
}
