import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from "react";
import {
  ApiError,
  approveChatPlan,
  createChatThread,
  deleteThreadAttachment,
  deleteAssistantArtifact,
  downloadAssistantArtifact,
  getChatThread,
  getThreadToolPolicy,
  listProjectFiles,
  listProjects,
  sendChatMessage,
  stopChatThread,
  streamChatEvents,
  setChatThreadProject,
  attachProjectFileToThread,
  transcribeChatAudio,
  uploadAssistantAttachment,
  threadAttachmentContentUrl,
} from "../../api";
import { ArrowUp, Check, ChevronDown, Copy, Download, Folder, Mic, Paperclip, Plus, RotateCcw, Square, Wrench, X } from "lucide-react";
import { roleLabels } from "../../roleLabels";
import type {
  AssistantApproval,
  AssistantArtifact,
  AssistantAttachment,
  AssistantEvidence,
  AssistantEvent,
  AssistantPlan,
  InternalChatMessage,
  InternalChatResponse,
  InternalChatThread,
  ThreadToolPolicy,
  ProjectFile,
  Role,
} from "../../types";
import { realtimeClient } from "../../realtime";
import { Avatar } from "../primitives/Avatar";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Dialog } from "../primitives/Dialog";
import { Popover } from "../primitives/Popover";
import { Textarea } from "../primitives/Textarea";
import { PageFrame } from "../shared/PageFrame";
import { Markdown } from "../shared/Markdown";
import { StateMessage } from "../shared/StateMessage";
import { CollapsibleMessages } from "../shared/CollapsibleMessages";
import { Icon } from "../primitives/Icon";
import { SearchInput } from "../primitives/SearchInput";
import { AssistantWorkspace } from "./AssistantWorkspace";
import { assistantFileIcon } from "./assistantFileIcon";
import { useStickToBottom } from "../domain/useStickToBottom";
import { useAudioRecorder } from "../../hooks/useAudioRecorder";
import { ARCHIVED_PROJECT_NOTE, GENERAL_PROJECT_SLUG, resolveAssistantMode } from "../domain/assistantTabs";
import "./AgentChat.css";

export const COMMAND_CENTER_BREAKPOINTS = {
  compactMax: 640,
  desktopMin: 1024,
} as const;

export type CommandCenterTier = "compact" | "tablet" | "desktop";

export function commandCenterTier(width: number): CommandCenterTier {
  if (width < COMMAND_CENTER_BREAKPOINTS.compactMax) return "compact";
  if (width < COMMAND_CENTER_BREAKPOINTS.desktopMin) return "tablet";
  return "desktop";
}

const stateLabels: Record<string, string> = {
  planning: "Preparando respuesta",
  executing: "Ejecutando herramienta",
  streaming: "Escribiendo respuesta",
  approval_pending: "Esperando aprobación",
  completed: "Completado",
  disconnected: "Desconectada",
  reconnecting: "Reconectando",
  connected: "Conectada",
  cancelled: "Cancelado",
};

/** Stage copy for the in-flight bubble, so a waiting turn never looks dead. */
const THINKING_LABELS: Record<string, string> = {
  planning: "Analizando tu solicitud…",
  executing: "Consultando herramientas…",
  streaming: "Redactando…",
  approval_pending: "Esperando aprobación…",
};

const RUN_WATCH_INTERVAL_MS = 3_000;
const RUN_WATCH_TIMEOUT_MS = 30 * 60 * 1_000;

const runStillProcessing = (result: InternalChatResponse, run: string) =>
  (result.messages ?? []).some(
    (message) =>
      message.author !== "agent" &&
      message.assistant_metadata?.run_id === run &&
      message.status === "processing",
  );

/** Long approval arguments (a whole file, a prompt) are clamped with a visible
 * count so a preview is never mistaken for the complete value (S4). */
const ARGUMENT_PREVIEW_CHARS = 800;
const argumentCount = new Intl.NumberFormat("es-CL");

function ArgumentClamp({ total, expanded, onToggle }: { total: number; expanded: boolean; onToggle: () => void }) {
  const hidden = total - ARGUMENT_PREVIEW_CHARS;
  return (
    <div className="assistant-chat__argument-clamp">
      <p className="assistant-chat__argument-clamp-note">
        {expanded
          ? `Valor completo visible: ${argumentCount.format(total)} caracteres.`
          : `Mostrando ${argumentCount.format(ARGUMENT_PREVIEW_CHARS)} de ${argumentCount.format(total)} caracteres. Se ocultaron ${argumentCount.format(hidden)}.`}
      </p>
      <Button
        variant="tertiary"
        className="assistant-chat__argument-toggle"
        aria-expanded={expanded}
        onClick={onToggle}
      >
        {expanded ? "Ocultar valor completo" : "Ver valor completo"}
      </Button>
    </div>
  );
}

function StringArgument({ value }: { value: string }) {
  const [expanded, setExpanded] = useState(false);
  const long = value.length > ARGUMENT_PREVIEW_CHARS;
  const visible = long && !expanded ? value.slice(0, ARGUMENT_PREVIEW_CHARS) : value;
  return (
    <div className="assistant-chat__argument-text">
      <Markdown content={visible} className="assistant-chat__argument-markdown" />
      {long ? (
        <ArgumentClamp
          total={value.length}
          expanded={expanded}
          onToggle={() => setExpanded((current) => !current)}
        />
      ) : null}
    </div>
  );
}

/** Objects and arrays keep their shape as labeled, pretty-printed data so a
 * reader never mistakes them for prose the model wrote (S4). */
function StructuredArgument({ value }: { value: object }) {
  const [expanded, setExpanded] = useState(false);
  const serialized = JSON.stringify(value, null, 2) ?? "—";
  const long = serialized.length > ARGUMENT_PREVIEW_CHARS;
  const visible = long && !expanded ? `${serialized.slice(0, ARGUMENT_PREVIEW_CHARS)}\n…` : serialized;
  const isList = Array.isArray(value);
  const size = isList
    ? `${value.length} ${value.length === 1 ? "elemento" : "elementos"}`
    : `${Object.keys(value).length} ${Object.keys(value).length === 1 ? "campo" : "campos"}`;
  return (
    <div className="assistant-chat__argument-structured">
      <p className="assistant-chat__argument-structured-label">
        {`Datos estructurados · ${isList ? "Lista" : "Objeto"} de ${size}`}
      </p>
      <pre className="assistant-chat__argument-json"><code>{visible}</code></pre>
      {long ? (
        <ArgumentClamp
          total={serialized.length}
          expanded={expanded}
          onToggle={() => setExpanded((current) => !current)}
        />
      ) : null}
    </div>
  );
}

function ArgumentValue({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") {
    return <span className="assistant-chat__argument-empty">—</span>;
  }
  if (typeof value === "string") return <StringArgument value={value} />;
  if (typeof value === "object") return <StructuredArgument value={value} />;
  return <span className="assistant-chat__argument-scalar">{String(value)}</span>;
}

/** A dictation that fails is a sentence the operator can act on, never a bare status code:
 *  413 is a recording past the server's limit, 422 is audio the model could not read, and
 *  404 is a thread that no longer exists. */
export function transcriptionErrorMessage(reason: unknown): string {
  if (reason instanceof ApiError) {
    if (reason.status === 413) return "La grabación es demasiado larga. Graba un audio más corto e inténtalo otra vez.";
    if (reason.status === 422) return "No se pudo transcribir el audio. Inténtalo otra vez o escríbelo a mano.";
    if (reason.status === 404) return "Este hilo ya no existe. Abre otra conversación e inténtalo de nuevo.";
  }
  return "No se pudo transcribir el audio. Inténtalo otra vez o escríbelo a mano.";
}

function resolveArtifactReferences(content: string, artifacts: AssistantArtifact[]) {
  // A message written before an edit carries the path of the revision that existed then, so every
  // revision id resolves to the artifact it belongs to — and the chip shows the current version (S4).
  const byId = new Map<string, AssistantArtifact>();
  for (const artifact of artifacts) {
    byId.set(String(artifact.id), artifact);
    for (const revision of artifact.versions ?? []) byId.set(String(revision.id), artifact);
    if (!artifact.versions?.length) byId.set(String(artifact.id), artifact);
  }
  const referenced = new Map<number, AssistantArtifact>();
  const renderedContent = content.replace(
    /`?(\/panel\/api\/chat\/threads\/\d+\/artifacts\/(\d+)\/download)`?/g,
    (match, _path: string, id: string) => {
      const artifact = byId.get(id);
      if (!artifact) return match;
      referenced.set(artifact.id, artifact);
      // Keep the operator-visible code span the agent used; only the internal
      // path inside it is replaced, so the prose keeps its monospace filename.
      return match.startsWith("`") ? `\`${artifact.filename}\`` : artifact.filename;
    },
  );
  return { content: renderedContent, artifacts: [...referenced.values()] };
}

export function PlanCard({
  plan,
  approval,
  onApprove,
  onReject,
  busy = false,
}: {
  plan: AssistantPlan;
  approval?: AssistantApproval | null;
  onApprove?: (decision?: Record<string, unknown>) => void;
  onReject?: () => void;
  busy?: boolean;
}) {
  const decisionTaken = Boolean(approval?.status && approval.status !== "pending");
  const pending = !decisionTaken && (approval?.status === "pending" || plan.status === "pending");
  const argumentEntries = Object.entries(plan.arguments ?? {});
  const label = {
    pending: "Pendiente",
    rejected: "Rechazado",
    consumed: "Aprobado",
    completed: "Completado",
  }[plan.status ?? ""] ?? "Propuesto";
  const projectDecision = approval?.project_decision;
  const newCycleMessage = approval?.effects?.new_cycle === true && typeof approval.effects.new_cycle_message === "string"
    ? approval.effects.new_cycle_message.trim()
    : "";
  const decisionOptions = projectDecision ? [
    ...(projectDecision.options?.includes("selected_slug") ? (projectDecision.candidates ?? []).map((candidate) => ({
      key: `candidate:${candidate.slug}`,
      label: `Reusar «${candidate.name}» (${candidate.slug}) · ${candidate.similarity}`,
      decision: { selected_slug: candidate.slug },
    })) : []),
    ...(projectDecision.options?.includes("create_distinct") ? [{ key: "create_distinct", label: "Crear un proyecto nuevo y distinto", decision: { create_distinct: true } }] : []),
    ...(projectDecision.options?.includes("create_anyway") ? [{ key: "create_anyway", label: "Crear igualmente un proyecto con el mismo propósito", decision: { create_anyway: true } }] : []),
  ] : [];
  const hasDecisionPicker = approval?.status === "pending" && decisionOptions.length > 0;
  const [rememberedDecision, setRememberedDecision] = useState(() => decisionOptions.length === 1 ? decisionOptions[0].key : "");
  useEffect(() => {
    setRememberedDecision(decisionOptions.length === 1 ? decisionOptions[0].key : "");
  }, [projectDecision]);
  const selectedDecision = decisionOptions.find((option) => option.key === rememberedDecision);
  const decisionHint = projectDecision?.operation === "find"
    ? "Elegí con qué proyecto continuar."
    : (projectDecision?.candidates?.length ?? 0) > 0
      ? "Ya existe un proyecto con el mismo propósito. Elegí si reusar uno de esos o crear uno nuevo."
      : "Se creará un proyecto nuevo y distinto. Si ya existe uno con el mismo propósito, el asistente te lo va a mostrar antes de crearlo.";

  return (
    <Card title="Plan de acción" className="assistant-chat__plan-card">
      {/* A retired tool has no bespoke card: `skill.propose` no longer exists (S15), so
          every plan renders through the same tool/arguments grammar. */}
      <dl>
        <dt>Herramienta</dt>
        <dd>{plan.tool || "Respuesta del asistente"}</dd>
        <dt>Argumentos</dt>
        <dd>
          {argumentEntries.length > 0 ? (
            <dl className="assistant-chat__arguments">
              {argumentEntries.map(([key, value]) => (
                <div className="assistant-chat__argument" key={key}>
                  <dt className="assistant-chat__argument-name">{key}</dt>
                  <dd className="assistant-chat__argument-value"><ArgumentValue value={value} /></dd>
                </div>
              ))}
            </dl>
          ) : (
            "—"
          )}
        </dd>
      </dl>
      <Badge tone={pending ? "warning" : plan.status === "rejected" ? "danger" : "success"}>
        {label}
      </Badge>
      {newCycleMessage ? (
        <StateMessage
          tone="warning"
          role="status"
          title="Nuevo ciclo de atención"
          detail={newCycleMessage}
        />
      ) : null}
      {hasDecisionPicker ? (
        <div className="assistant-chat__decision">
          <p className="assistant-chat__decision-hint">{decisionHint}</p>
          <fieldset disabled={busy}>
            <legend>Decisión requerida</legend>
            {decisionOptions.map((option) => (
              <label className="assistant-chat__decision-option" key={option.key}>
                <input
                  type="radio"
                  name={`project-decision-${approval?.token ?? "none"}`}
                  value={option.key}
                  checked={selectedDecision?.key === option.key}
                  onChange={() => setRememberedDecision(option.key)}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </fieldset>
        </div>
      ) : null}
      {hasDecisionPicker && !selectedDecision ? (
        <p className="assistant-chat__decision-blocked" role="status">Elegí una opción para poder aprobar.</p>
      ) : null}
      {pending && onApprove && onReject ? (
        <div className="assistant-chat__plan-actions">
          <Button onClick={() => onApprove(selectedDecision?.decision)} disabled={busy || (hasDecisionPicker && !selectedDecision)}>Aprobar</Button>
          <Button variant="secondary" onClick={onReject} disabled={busy}>Rechazar</Button>
        </div>
      ) : null}
    </Card>
  );
}

/**
 * One collapsed block per run holding the summarized action trail: what the
 * planner decided and which tools ran with their bounded detail. Renders
 * nothing when a turn was a plain answer with no tool work — a "plan" that
 * plans nothing is noise, not information.
 */
function AgentActivity({
  plan,
  evidence,
  includePlan = true,
}: {
  plan?: AssistantPlan | null;
  evidence: AssistantEvidence[];
  includePlan?: boolean;
}) {
  // Gate on a real tool: the backend's fallback plan carries the user's own
  // text as `summary`, so keying off the summary alone would render a
  // "Planificó <your message>" card for every plain answer.
  const planTool = plan?.tool?.trim() || "";
  const planDetail = includePlan && planTool ? plan?.summary?.trim() || planTool : "";
  const steps = (planDetail ? 1 : 0) + evidence.length;
  if (steps === 0) return null;

  return (
    <details className="assistant-chat__activity">
      <summary>
        Actividad del agente ({steps} {steps === 1 ? "paso" : "pasos"})
      </summary>
      <div className="assistant-chat__activity-body">
        {planDetail ? (
          <p className="assistant-chat__activity-step">
            <strong>Planificó</strong> {planDetail}
          </p>
        ) : null}
        {evidence.length > 0 ? (
          <>
            <p className="assistant-chat__activity-step">
              <strong>Evidencia de herramientas</strong>
            </p>
            {evidence.map((item, index) => (
              <div
                className="assistant-chat__evidence-item"
                key={`${item.tool ?? "asistente"}-${index}`}
              >
                <span>
                  {item.tool || "Asistente"}{" "}
                  <Badge
                    tone={
                      item.status === "error"
                        ? "danger"
                        : item.status === "completed"
                          ? "success"
                          : "neutral"
                    }
                  >
                    {stateLabels[item.status] ?? "En curso"}
                  </Badge>
                </span>
                {item.detail ? <p>{item.detail}</p> : null}
              </div>
            ))}
          </>
        ) : null}
      </div>
    </details>
  );
}

export interface AgentChatProps {
  role: Role;
  userId?: number;
  userName?: string;
  threadId?: number;
  onThreadOpened?: (id: number) => void;
}

/** Where a reference chip came from. `project` files are named in the message and
 *  read by the assistant with its own tool, so they are not re-uploaded. */
type ReferenceKind = "attachment" | "artifact" | "project";

export function AgentChat({ role, userId, userName, threadId, onThreadOpened }: AgentChatProps) {
  const assistantMode = resolveAssistantMode(role);
  const simpleMode = assistantMode === "simple";
  // S6 (T9): the shell re-renders this page on a route change, but the page follows the
  // URL by itself too. Switching workspace tabs dispatches `popstate` and the active
  // thread is read from the URL, so without this listener a page mounted outside the
  // shell would keep painting the previous tab.
  const [, setRouteRevision] = useState(() => globalThis.location.search);
  useEffect(() => {
    const onPopState = () => setRouteRevision(globalThis.location.search);
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);
  const requestedProject = new URLSearchParams(globalThis.location.search).get("proyecto") || undefined;
  const requestedId =
    threadId ??
    (Number(new URLSearchParams(globalThis.location.search).get("thread_id")) || undefined);
  const humanAuthorLabel = roleLabels[role];
  const [thread, setThread] = useState<InternalChatThread | null>(null);
  const [messages, setMessages] = useState<InternalChatMessage[]>([]);
  // S6 (T9): the composer draft belongs to the tab that names the thread, never to the
  // page. Each open thread keeps its own text here, so switching tabs shows that thread's
  // draft and never carries the previous one over. The map lives as long as the page,
  // which is exactly as long as the tabs themselves; a reload starts clean.
  const draftTabKey = requestedId ?? 0;
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const content = drafts[draftTabKey] ?? "";
  const setContent = (value: string | ((current: string) => string)) => {
    setDrafts((current) => {
      const previous = current[draftTabKey] ?? "";
      const next = typeof value === "function" ? value(previous) : value;
      if (next === previous) return current;
      return { ...current, [draftTabKey]: next };
    });
  };
  const [loading, setLoading] = useState(true);
  const [processing, setProcessing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stream, setStream] = useState("");
  const [recoverable, setRecoverable] = useState(false);
  const [plan, setPlan] = useState<AssistantPlan | null>(null);
  const [approval, setApproval] = useState<AssistantApproval | null>(null);
  const [handoff, setHandoff] = useState<{ actions: string[] } | null>(null);
  const [evidence, setEvidence] = useState<AssistantEvidence[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [lifecycle, setLifecycle] = useState<string | null>(null);
  const [attachments, setAttachments] = useState<AssistantAttachment[]>([]);
  const [selectedAttachmentIds, setSelectedAttachmentIds] = useState<number[]>([]);
  /** Files dragged in from the context sidebar. They already belong to this
   *  thread, so they are a reference for the next message, not a new upload. */
  const [references, setReferences] = useState<Array<{ kind: ReferenceKind; id: number; filename: string }>>([]);
  const [attachmentDeleteError, setAttachmentDeleteError] = useState<string | null>(null);
  const [attachmentDeletingId, setAttachmentDeletingId] = useState<number | null>(null);
  const [previewAttachment, setPreviewAttachment] = useState<AssistantAttachment | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [artifacts, setArtifacts] = useState<AssistantArtifact[]>([]);
  const [downloadingArtifacts, setDownloadingArtifacts] = useState<number[]>([]);
  const [artifactDownloadErrors, setArtifactDownloadErrors] = useState<Record<number, string>>({});
  const [uploading, setUploading] = useState(false);
  // Dictation (S1): the mic writes draft text into the composer. The two states below are
  // the honest ones the operator needs — a request in flight and a failure that explains
  // itself. The audio itself never becomes state.
  const [transcribing, setTranscribing] = useState(false);
  const [dictationError, setDictationError] = useState<string | null>(null);
  const [toolPolicy, setToolPolicy] = useState<ThreadToolPolicy | null>(null);
  const [toolPolicyLoading, setToolPolicyLoading] = useState(false);
  const [toolPolicyError, setToolPolicyError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [stopMessage, setStopMessage] = useState<string | null>(null);
  // Copy feedback: the icon that was just used swaps to a check and says so,
  // then reverts. Without it the click is silent and reads as a no-op.
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [messagesExpanded, setMessagesExpanded] = useState(false);
  const copyTimer = useRef<number | null>(null);
  const [projectChoices, setProjectChoices] = useState<{ slug: string; name: string; status: string }[]>([]);
  const [projectPickerOpen, setProjectPickerOpen] = useState(false);
  const [projectFiles, setProjectFiles] = useState<ProjectFile[]>([]);
  const [projectFilesLoading, setProjectFilesLoading] = useState(false);
  const [projectFilesError, setProjectFilesError] = useState<string | null>(null);
  const [projectActionLoading, setProjectActionLoading] = useState(false);
  const [projectActionError, setProjectActionError] = useState<string | null>(null);
  const [projectSearch, setProjectSearch] = useState("");
  // T2 (S5, S6): the simple rail owns the project selection and reports it here, so a
  // conversation started from the empty state is filed in the project the rail shows.
  const [simpleProjectSlug, setSimpleProjectSlug] = useState<string | null>(null);
  const [fileSearch, setFileSearch] = useState("");
  const watchCancelledRef = useRef(false);
  const watchedRunRef = useRef<string | null>(null);
  const approvalInFlightRef = useRef(false);
  const decidedApprovalTokenRef = useRef<string | null>(null);
  const streamGenerationRef = useRef(0);
  const streamKeyRef = useRef<string | null>(null);
  // S6: a thread that stores its own tool selection is never run from the simple
  // experience. The policy is still fetched — the mode never changes what the
  // backend resolves — but the surface points to the classic view instead of
  // sending a message the operator cannot inspect.
  const blockedByStoredTools = simpleMode && toolPolicy !== null && toolPolicy.inherited === false;
  const classicViewHref = (() => {
    const params = new URLSearchParams(globalThis.location.search);
    params.set("modo", "clasico");
    return `${globalThis.location.pathname}?${params.toString()}`;
  })();
  // The project a conversation started from the empty state would be filed in: the
  // rail's selection in the simple experience (S6), which is also the project its own
  // «Nueva conversación» reads. The classic experience has no rail, and its action
  // already resolves a project or opens the picker, so the condition lives here.
  // A deep link may name the project in the URL, so it counts as a selection here: the
  // empty state must describe the project the page would file the thread into.
  const emptyStateProjectSlug = simpleMode
    ? simpleProjectSlug ?? requestedProject ?? GENERAL_PROJECT_SLUG
    : null;
  const emptyStateArchived = emptyStateProjectSlug
    ? projectChoices.find((project) => project.slug === emptyStateProjectSlug)?.status === "archived"
    : false;

  const loadThread = (result: InternalChatResponse, preserveArtifacts = false) => {
    const state = result.thread.assistant_state;
    if (result.thread.id !== thread?.id) setSelectedAttachmentIds([]);
    setThread(result.thread);
    setMessages(result.messages ?? []);
    if (
      state?.execution_status === "cancelled" ||
      (result.messages ?? []).some(
        (message) => message.status === "cancelled" && message.assistant_metadata?.run_id === result.thread.active_run_id,
      ) ||
      ((result.messages ?? []).some(
        (message) =>
          message.assistant_metadata?.run_id === result.thread.active_run_id &&
          (message.status === "processed" || message.status === "failed"),
      ) && state?.execution_status !== "running")
    ) setStopping(false);
    if (!preserveArtifacts) setPlan(result.thread.current_plan ?? null);
    setApproval((current) => {
      const next = state?.approval ?? null;
      if (
        current &&
        next &&
        current.token === next.token &&
        decidedApprovalTokenRef.current === current.token &&
        next.status === "pending"
      ) {
        return current;
      }
      return next;
    });
    const persistedEvidence = (state?.events ?? []).flatMap((event) => event.evidence ?? []);
    if (!preserveArtifacts || persistedEvidence.length > 0) setEvidence(persistedEvidence);
    setLifecycle(state?.stage ?? null);
    setRunId(result.thread.active_run_id ?? null);
    setAttachments(result.attachments ?? []);
    setArtifacts(result.artifacts ?? []);
    const persistedHandoff = [...(state?.events ?? [])].reverse().find((event) => event.type === "handoff" && event.handoff);
    setHandoff(persistedHandoff?.handoff ?? null);
  };

  const removeAttachment = async (attachment: AssistantAttachment) => {
    if (!thread || attachmentDeletingId !== null) return;
    setAttachmentDeletingId(attachment.id);
    setAttachmentDeleteError(null);
    try {
      await deleteThreadAttachment(thread.id, attachment.id);
      setAttachments((current) => current.filter((item) => item.id !== attachment.id));
      setSelectedAttachmentIds((current) => current.filter((value) => value !== attachment.id));
      if (previewAttachment?.id === attachment.id) setPreviewAttachment(null);
    } catch (reason) {
      setAttachmentDeleteError(reason instanceof ApiError ? reason.detail : "No pudimos eliminar el archivo. Inténtalo nuevamente.");
    } finally {
      setAttachmentDeletingId(null);
    }
  };

  const toggleAttachmentSelection = (id: number) => {
    setSelectedAttachmentIds((current) =>
      current.includes(id) ? current.filter((value) => value !== id) : [...current, id],
    );
  };

  const selectedAttachments = attachments.filter((item) => selectedAttachmentIds.includes(item.id));

  // A deep link opens a project by slug, and a project archived since the link was saved
  // must not receive a thread: only General is revived, everything else answers a 400.
  // The status is resolved first here and the same list feeds the empty state's guard.
  const openRequestedProject = async (slug: string) => {
    try {
      const result = await listProjects();
      const choices = result.projects.map(({ slug: value, name, status }) => ({ slug: value, name, status }));
      setProjectChoices(choices);
      if (choices.find((project) => project.slug === slug)?.status !== "active") return null;
    } catch {
      // An unreadable list must not hide the action; creating keeps today's behaviour.
    }
    return createChatThread(slug);
  };

  useEffect(() => {
    let current = true;
    const generation = ++streamGenerationRef.current;
    setProcessing(false);
    setStream("");
    setRecoverable(false);
    // S6 (T9): the surface is reused across tabs, so nothing a thread held in memory may
    // survive into the next one: errors, dragged references, pending selections, previews
    // and the previous run's plan, approval and evidence all belong to their own thread.
    setError(null);
    setStopping(false);
    setStopMessage(null);
    setReferences([]);
    setSelectedAttachmentIds([]);
    setPreviewAttachment(null);
    setProjectPickerOpen(false);
    setUploading(false);
    setAttachmentDeletingId(null);
    setArtifactDownloadErrors({});
    setProjectActionError(null);
    setHandoff(null);
    setPlan(null);
    setApproval(null);
    setEvidence([]);
    setMessagesExpanded(false);
    const request = requestedId
      ? getChatThread(requestedId)
      : requestedProject
        ? openRequestedProject(requestedProject)
        : Promise.resolve(null);
    void request
      .then((result) => {
        if (!current) return;
        if (result) {
          loadThread(result);
          const run = [...(result.messages ?? [])].reverse().find(
            (message) => message.author !== "agent" && message.status === "processing" && message.assistant_metadata?.run_id,
          )?.assistant_metadata?.run_id;
          if (run && runStillProcessing(result, run)) {
            setProcessing(true);
            void openStream(result.thread.id, run, generation);
          }
          if (!requestedId && requestedProject) onThreadOpened?.(result.thread.id);
        } else {
          setThread(null);
          setMessages([]);
        }
      })
      .catch((reason: unknown) => {
        if (current) setError(reason instanceof ApiError ? reason.detail : "No pudimos abrir el chat");
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
      streamGenerationRef.current += 1;
    };
  }, [requestedId, requestedProject]);

  // «Iniciar conversación» in the empty state is the rail's «Nueva conversación» from the
  // other surface, so it answers to the same condition: an archived project takes no new
  // thread, and sending it would end in a rejection the page can avoid. The rail keeps
  // its project list to itself, so the page resolves the project's status through the
  // list it already loads for the picker (`listProjects`, cached in `projectChoices`).
  // Only the simple experience renders that action, and only while no thread is open, so
  // no other path pays for the request.
  useEffect(() => {
    if (!simpleMode || loading || thread || projectChoices.length > 0) return;
    let current = true;
    void listProjects()
      .then((result) => {
        if (!current) return;
        const projects = Array.isArray(result.projects) ? result.projects : [];
        setProjectChoices(projects.map(({ slug, name, status }) => ({ slug, name, status })));
      })
      .catch(() => {
        // An unknown status never invents unavailability: the action stays offered and
        // the backend remains the one that answers.
      });
    return () => {
      current = false;
    };
  }, [simpleMode, loading, thread, projectChoices.length]);

  useEffect(() => {
    if (!thread) return;
    const unsubscribe = realtimeClient.subscribe((event) => {
      if (event.conversation_id !== thread.id) return;
      if (event.type === "message") {
        setStream("");
        setMessages((current) => [
          ...current.filter((item) => item.id !== (event.data as InternalChatMessage).id),
          event.data as InternalChatMessage,
        ]);
      }
    });
    realtimeClient.connect();
    return () => {
      unsubscribe();
    };
  }, [thread]);

  useEffect(() => {
    if (!thread) {
      setToolPolicy(null);
      setToolPolicyLoading(false);
      setToolPolicyError(null);
      return;
    }
    let current = true;
    setToolPolicy(null);
    setToolPolicyLoading(true);
    setToolPolicyError(null);
    void getThreadToolPolicy(thread.id)
      .then((policy) => {
        if (!current) return;
        if (!Array.isArray(policy.available) || !Array.isArray(policy.opt_in_enabled) || typeof policy.inherited !== "boolean") {
          throw new Error("Invalid thread tool policy response");
        }
        setToolPolicy(policy);
      })
      .catch((reason: unknown) => {
        if (current) setToolPolicyError(reason instanceof ApiError ? reason.detail : "No pudimos cargar las herramientas");
      })
      .finally(() => {
        if (current) setToolPolicyLoading(false);
      });
    return () => { current = false; };
  }, [thread?.id]);

  const stopRun = async () => {
    if (!thread) return;
    setStopping(true);
    setStopMessage(null);
    let waitingForSettlement = false;
    try {
      const result = await stopChatThread(thread.id, runId ?? undefined);
      waitingForSettlement = result.status === "stopping";
      if (result.status === "cancelled") {
        loadThread(await getChatThread(thread.id));
        setProcessing(false);
      }
    } catch (reason: unknown) {
      if (reason instanceof ApiError && reason.status === 409) {
        try { loadThread(await getChatThread(thread.id)); } catch { /* Keep the current persisted view. */ }
        setStopMessage("La ejecución cambió o ya terminó. Actualizamos el estado del chat.");
      } else {
        setStopMessage(reason instanceof ApiError ? reason.detail : "No pudimos detener la ejecución.");
      }
    } finally {
      if (!waitingForSettlement) setStopping(false);
    }
  };

  // Reset on setup, not only on cleanup: StrictMode mounts, unmounts and
  // remounts every effect in dev, so a ref that is only ever set to `true`
  // stays `true` and the run watch below dies on its first tick — in dev only,
  // which is exactly where the panel is exercised.
  useEffect(() => {
    watchCancelledRef.current = false;
    return () => {
      watchCancelledRef.current = true;
    };
  }, []);

  const [settledStream, setSettledStream] = useState("");

  useEffect(() => {
    if (!stream) {
      setSettledStream("");
      return;
    }
    const timer = window.setTimeout(() => setSettledStream(stream), 200);
    return () => window.clearTimeout(timer);
  }, [stream]);

  const handleEvent = (event: AssistantEvent) => {
    if (event.type === "plan") setPlan(event.plan ?? null);
    if (event.type === "approval") {
      const next = event.approval ?? null;
      setApproval((current) => {
        if (current && current.status && current.status !== "pending") {
          if (!next) return current;
          if (next.token === current.token && next.status === "pending") return current;
        }
        if (
          current &&
          next &&
          current.token === next.token &&
          decidedApprovalTokenRef.current === current.token &&
          next.status === "pending"
        ) {
          return current;
        }
        return next;
      });
      setLifecycle(event.status ?? null);
    }
    if (event.type === "tool" || event.type === "status") {
      setLifecycle(event.status ?? null);
    }
    if (event.type === "evidence") setEvidence(event.evidence ?? []);
    if (event.type === "handoff") setHandoff(event.handoff ?? null);
    if (event.type === "response") setStream(event.content ?? "");
    if (event.type === "error") setError(event.error ?? "El stream del asistente falló");
  };

  const watchRunToSettle = async (id: number, run: string) => {
    if (watchedRunRef.current === run) return;
    watchedRunRef.current = run;
    try {
      const deadline = Date.now() + RUN_WATCH_TIMEOUT_MS;
      while (Date.now() < deadline) {
        await new Promise((resolve) => window.setTimeout(resolve, RUN_WATCH_INTERVAL_MS));
        if (watchCancelledRef.current || watchedRunRef.current !== run) return;
        const snapshot = await getChatThread(id);
        if (!runStillProcessing(snapshot, run)) return;
      }
      setRecoverable(true);
    } finally {
      if (watchedRunRef.current === run) watchedRunRef.current = null;
    }
  };

  const openStream = async (id: number, run: string, expectedGeneration?: number) => {
    const generation = expectedGeneration ?? ++streamGenerationRef.current;
    if (generation !== streamGenerationRef.current) return;
    const key = `${generation}:${id}:${run}`;
    if (streamKeyRef.current === key) return;
    streamKeyRef.current = key;
    const isCurrent = () => generation === streamGenerationRef.current && streamKeyRef.current === key;
    setRunId(run);
    let gaveUp = false;
    try {
      await streamChatEvents(id, run, (event) => {
        if (!isCurrent()) return;
        if (event.type === "timeout") gaveUp = true;
        handleEvent(event);
      });
      if (!isCurrent()) return;
      if (gaveUp) await watchRunToSettle(id, run);
      if (!isCurrent()) return;
      const persisted = await getChatThread(id);
      if (!isCurrent()) return;
      loadThread(persisted, true);
      setStream("");
      setRecoverable(false);
    } catch (reason: unknown) {
      if (!isCurrent()) return;
      setRecoverable(true);
      setError(
        reason instanceof ApiError
          ? `${reason.detail} La ejecución es recuperable.`
          : "El stream del asistente falló; la ejecución es recuperable.",
      );
    } finally {
      if (isCurrent()) {
        streamKeyRef.current = null;
        setProcessing(false);
      }
    }
  };

  const newChat = async () => {
    setError(null);
    // The empty state does not offer this action while the project is archived, so a
    // call that reaches here anyway never sends the request the backend would reject.
    if (emptyStateArchived) return;
    // S5, S6: in the simple experience a new thread has no previous step and is born in
    // the project the rail has selected, so the conversation, the thread list and the
    // worktree keep talking about the same folder.
    if (simpleMode) {
      await createProjectChat(simpleProjectSlug ?? GENERAL_PROJECT_SLUG);
      return;
    }
    let project = thread?.proyecto || requestedProject;
    if (!project && (role === "admin" || role === "operador")) {
      project = "default";
    }
    if (!project) {
      try {
        const result = await listProjects();
        if (result.projects.length === 0) {
          setError("Crea un proyecto primero para iniciar un chat.");
          return;
        }
        setProjectChoices(result.projects.map(({ slug, name, status }) => ({ slug, name, status })));
        setProjectPickerOpen(true);
      } catch (reason: unknown) {
        setError(reason instanceof ApiError ? reason.detail : "No pudimos cargar los proyectos");
      }
      return;
    }
    setLoading(true);
    try {
      const result = await createChatThread(project);
      loadThread(result);
      onThreadOpened?.(result.thread.id);
    } catch (reason: unknown) {
      setError(reason instanceof ApiError ? reason.detail : "No pudimos crear el chat");
    } finally {
      setLoading(false);
    }
  };

  const createProjectChat = async (project: string) => {
    setProjectPickerOpen(false);
    setLoading(true);
    try {
      const result = await createChatThread(project);
      loadThread(result);
      onThreadOpened?.(result.thread.id);
    } catch (reason: unknown) {
      setError(reason instanceof ApiError ? reason.detail : "No pudimos crear el chat");
    } finally {
      setLoading(false);
    }
  };

  const createDefaultChat = async () => {
    if (role !== "admin" && role !== "operador") return;
    setError(null);
    setLoading(true);
    try {
      const result = await createChatThread("default");
      loadThread(result);
      onThreadOpened?.(result.thread.id);
    } catch (reason: unknown) {
      setError(reason instanceof ApiError ? reason.detail : "No pudimos crear el chat");
    } finally {
      setLoading(false);
    }
  };

  const resize = (element: HTMLTextAreaElement) => {
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 160)}px`;
  };

  /** A dragged file becomes one chip: the same affordance whichever menu it came
   *  from, deduplicated by kind and id. */
  const addReference = (kind: ReferenceKind, id: number, filename: string) => {
    setReferences((current) => current.some((item) => item.kind === kind && item.id === id) ? current : [...current, { kind, id, filename }]);
  };
  const send = async (value = content, preserveDraft = false, sdbRequested = false) => {
    if (!thread || !value.trim() || processing || blockedByStoredTools) return;
    const referenceLine = references.length ? `Referencia: ${references.map((item) => item.filename).join(", ")}\n\n` : "";
    const submitted = `${referenceLine}${value.trim()}`;
    if (references.length) setReferences([]);
    if (!preserveDraft) setContent("");
    setProcessing(true);
    setError(null);
    setLifecycle("planning");
    setPlan(null);
    setApproval(null);
    setEvidence([]);
    // The run is scheduled after the POST, so show the message immediately and
    // reconcile it with the persisted row when it lands. Negative ids never
    // collide with server ids.
    const optimisticId = -Date.now();
    setMessages((current) => [
      ...current,
      {
        id: optimisticId,
        thread_id: thread.id,
        author: role,
        content: submitted,
        status: "processing",
        created_at: new Date().toISOString(),
      },
    ]);
    try {
      const result = await sendChatMessage(
        thread.id,
        submitted,
        selectedAttachmentIds,
        sdbRequested,
      );
      setSelectedAttachmentIds([]);
      setMessages((current) => [
        ...current.filter((item) => item.id !== optimisticId),
        result.message,
      ]);
      const run = result.message.assistant_metadata?.run_id;
      if (run) {
        void openStream(thread.id, run);
      } else if (result.message.status !== "failed") {
        setProcessing(false);
        loadThread(await getChatThread(thread.id));
      } else {
        setProcessing(false);
      }
      if (result.message.status === "failed") {
        setError("No se pudo procesar el mensaje");
      }
    } catch (reason: unknown) {
      setProcessing(false);
      setError(reason instanceof ApiError ? reason.detail : "No pudimos enviar el mensaje");
      setMessages((current) => [
        ...current.filter((item) => item.id !== optimisticId),
        {
          id: Date.now(),
          thread_id: thread.id,
          author: role,
          content: submitted,
          status: "failed",
          error: "temporary",
          created_at: new Date().toISOString(),
        },
      ]);
    }
  };

  const downloadArtifact = async (artifact: AssistantArtifact) => {
    if (!thread || downloadingArtifacts.includes(artifact.id)) return;
    setDownloadingArtifacts((current) => [...current, artifact.id]);
    setArtifactDownloadErrors((current) => ({ ...current, [artifact.id]: "" }));
    try {
      await downloadAssistantArtifact(thread.id, artifact.id, artifact.filename);
    } catch (reason: unknown) {
      setArtifactDownloadErrors((current) => ({
        ...current,
        [artifact.id]: reason instanceof ApiError ? reason.detail : "No pudimos descargar el artefacto.",
      }));
    } finally {
      setDownloadingArtifacts((current) => current.filter((id) => id !== artifact.id));
    }
  };

  const deleteArtifact = async (artifact: AssistantArtifact) => {
    if (!thread) return;
    await deleteAssistantArtifact(thread.id, artifact.id);
    setArtifacts((current) => current.filter((item) => item.root_id !== artifact.root_id));
  };

  const copyMessage = (message: InternalChatMessage) => {
    void navigator.clipboard?.writeText(message.content);
    setCopiedId(message.id);
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopiedId(null), 1600);
  };

  useEffect(() => () => {
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
  }, []);

  const keyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    } else if (event.key === "Enter" && event.shiftKey) {
      event.preventDefault();
      const start = event.currentTarget.selectionStart;
      const end = event.currentTarget.selectionEnd;
      setContent((value) => `${value.slice(0, start)}\n${value.slice(end)}`);
    }
  };

  const attach = async (file: File | undefined) => {
    if (!file || !thread || blockedByStoredTools) return;
    setError(null);
    setUploading(true);
    try {
      const result = await uploadAssistantAttachment(thread.id, file);
      setAttachments((current) => [...current, result.attachment]);
      setSelectedAttachmentIds((current) => [...current, result.attachment.id]);
    } catch (reason: unknown) {
      setError(reason instanceof ApiError ? reason.detail : "No pudimos subir el archivo");
    } finally {
      setUploading(false);
    }
  };

  const handleAttachmentChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    void attach(file);
  };

  /** The transcript is appended to the composer as editable draft text — never sent. An
   *  existing draft is preserved and separated by one space, so dictation adds to what the
   *  operator already wrote instead of replacing it. */
  const transcribeDictation = async (file: File) => {
    if (!thread) return;
    setTranscribing(true);
    setDictationError(null);
    try {
      const { text } = await transcribeChatAudio(thread.id, file);
      const transcript = text.trim();
      if (transcript) {
        setContent((current) => current.trim() ? `${current.trimEnd()} ${transcript}` : transcript);
      }
    } catch (reason: unknown) {
      setDictationError(transcriptionErrorMessage(reason));
    } finally {
      setTranscribing(false);
    }
  };
  // Same negotiation and Spanish help text as the conversations composer, extracted into a
  // hook instead of a third copy. `ConversationThread.tsx` keeps its inline version for now;
  // migrating it is a recorded follow-up, not part of this task.
  const dictation = useAudioRecorder({
    onRecorded: (file) => void transcribeDictation(file),
    onError: setDictationError,
  });

  const changeProject = async (slug: string) => {
    if (!thread || simpleMode) return;
    setProjectActionLoading(true);
    setProjectActionError(null);
    try {
      const result = await setChatThreadProject(thread.id, slug);
      setThread(result.thread);
      setProjectPickerOpen(false);
    } catch (reason: unknown) {
      setProjectActionError(reason instanceof ApiError ? reason.detail : "No pudimos cambiar el proyecto.");
    } finally { setProjectActionLoading(false); }
  };

  const openProjectPicker = async () => {
    if (simpleMode) return;
    setProjectActionLoading(true);
    setProjectActionError(null);
    try {
      const result = await listProjects();
      setProjectChoices(result.projects.map(({ slug, name, status }) => ({ slug, name, status })));
      setProjectPickerOpen(true);
    } catch (reason: unknown) {
      setProjectActionError(reason instanceof ApiError ? reason.detail : "No pudimos cargar los proyectos.");
    } finally {
      setProjectActionLoading(false);
    }
  };

  const attachProjectFile = async (fileId: number) => {
    if (!thread || simpleMode) return;
    setProjectActionLoading(true);
    setProjectActionError(null);
    try {
      const result = await attachProjectFileToThread(thread.id, fileId);
      setAttachments((current) => [...current, result.attachment]);
      setSelectedAttachmentIds((current) => [...current, result.attachment.id]);
    } catch (reason: unknown) {
      setProjectActionError(reason instanceof ApiError ? reason.detail : "No pudimos adjuntar el archivo del proyecto.");
    } finally { setProjectActionLoading(false); }
  };

  const confirmHandoff = () => {
    if (!handoff || processing) return;
    const actions = handoff.actions.join("\n");
    setHandoff(null);
    void send(actions, true, true);
  };

  const approve = async (reject: boolean, decision?: Record<string, unknown>) => {
    if (!thread || !runId || !approval?.token) return;
    if (approvalInFlightRef.current || processing) return;
    if (approval.status && approval.status !== "pending") return;
    if (decidedApprovalTokenRef.current === approval.token) return;
    approvalInFlightRef.current = true;
    setProcessing(true);
    try {
      const result = await approveChatPlan(thread.id, runId, approval.token, reject, reject ? undefined : decision);
      decidedApprovalTokenRef.current = approval.token;
      setApproval({ ...approval, status: reject ? "rejected" : "consumed" });
      setPlan((current) => (current ? { ...current, status: result.status } : current));
      if (result.message) {
        setMessages((current) =>
          current.some((item) => item.id === result.message.id)
            ? current
            : [...current, result.message],
        );
      }
      if (!reject) void openStream(thread.id, runId);
      else setProcessing(false);
    } catch (reason: unknown) {
      if (reason instanceof ApiError && reason.status === 409) {
        let decisionTaken = false;
        try {
          const persisted = await getChatThread(thread.id);
          const persistedApproval = persisted.thread.assistant_state?.approval ?? null;
          decisionTaken = Boolean(
            persistedApproval &&
            persistedApproval.token === approval.token &&
            persistedApproval.status &&
            persistedApproval.status !== "pending",
          );
          loadThread(persisted);
        } catch {
          decisionTaken = false;
        }
        if (decisionTaken) {
          decidedApprovalTokenRef.current = approval.token;
          setProcessing(false);
          return;
        }
      }
      setError(reason instanceof ApiError ? reason.detail : "No pudimos actualizar el plan");
      setProcessing(false);
    } finally {
      approvalInFlightRef.current = false;
    }
  };

  const activeConversation = messages.length > 0;
  const stickToBottom = useStickToBottom(threadId, messages, stream, settledStream, processing, handoff, messagesExpanded);
  const isRunActive = processing || messages.some((message) => message?.status === "processing") || approval?.status === "pending";
  // A thread the simple mode refuses to run keeps its composer as a disabled
  // hint, never as a stop control: stopping is an action on the same run (S6).
  const runControlsActive = isRunActive && !blockedByStoredTools;
  const state = loading ? (
    <StateMessage tone="info" role="status" spinner title="Cargando chat" />
  ) : error ? (
    <StateMessage tone="danger" role="alert" title={error} />
  ) : null;

  // The backend stamps the same `run_id` on the message that STARTED a run and
  // on the agent's reply, so filtering events by run_id alone matched BOTH and
  // the plan card rendered twice per turn. A run's artifacts render exactly
  // once: on the agent's reply when one exists, otherwise on the message that
  // owns the run — the approval-pending case has no reply yet, and that message
  // is the only place the Aprobar/Rechazar actions can live.
  const runsWithReply = new Set(
    messages
      .filter((item) => item?.author === "agent" && item.assistant_metadata?.run_id)
      .map((item) => item.assistant_metadata?.run_id as string),
  );

  return (
    <AssistantWorkspace
      onChangeProject={() => void openProjectPicker()}
      onCreateThread={() => void newChat()}
      onCreateDefaultThread={() => void createDefaultChat()}
      onCreateProjectThread={(slug) => void createProjectChat(slug)}
      onSelectSimpleProject={setSimpleProjectSlug}
      role={role}
      mode={assistantMode}
      userId={userId}
      loadThreadTabs={Boolean(onThreadOpened)}
      activeProjectSlug={thread?.proyecto ?? undefined}
      threadStarted={messages.length > 0}
      onSelectProject={(slug) => void (thread ? changeProject(slug) : createProjectChat(slug))}
      attachments={attachments}
      artifacts={artifacts}
      onDeleteArtifact={(artifact) => deleteArtifact(artifact)}
    >
    <PageFrame
      title="Asistente Lumat"
      meta="Chat interno con el agente virtual."
      hideCopy
      state={state}
      className="assistant-chat"
    >
      {simpleMode ? null : <Dialog open={projectPickerOpen} onClose={() => setProjectPickerOpen(false)} title="Elegir proyecto">
        <div className="assistant-chat__project-picker">
          <p>Elige el proyecto para este chat.</p>
          {projectChoices.map((project) => <Button key={project.slug} variant="secondary" disabled={projectActionLoading} onClick={() => void (thread ? changeProject(project.slug) : createProjectChat(project.slug))}><Icon icon={Folder} size="sm" />{project.name}</Button>)}
          {projectActionError ? <p role="alert">{projectActionError}</p> : null}
        </div>
      </Dialog>}
      <div className={`assistant-chat__surface${!processing && !stream && messages.length === 0 ? " assistant-chat__surface--empty" : ""}`} data-tier={commandCenterTier(globalThis.innerWidth || 1024)}>
        <section className="assistant-chat__conversation" aria-label="Conversación"
          onDragOver={(event) => { const types = Array.from(event.dataTransfer.types); if (types.includes("Files") || (!simpleMode && types.includes("application/x-lumat-project-file")) || types.includes("application/x-lumat-thread-reference")) event.preventDefault(); }}
          onDrop={(event) => {
            const types = Array.from(event.dataTransfer.types);
            // The project resources panel drags a project file in with a private
            // type; it becomes a thread attachment, the same as the composer's
            // "Agregar del proyecto" action. The simple experience has no project
            // source at all, so that drop target does not exist there.
            if (!simpleMode && types.includes("application/x-lumat-project-file")) {
              event.preventDefault();
              if (!thread || isRunActive) return;
              try {
                const payload = JSON.parse(event.dataTransfer.getData("application/x-lumat-project-file")) as { fileId?: unknown; filename?: unknown };
                if (typeof payload.fileId === "number" && typeof payload.filename === "string") addReference("project", payload.fileId, payload.filename);
              } catch {
                setError("No pudimos agregar esa referencia.");
              }
              return;
            }
            if (types.includes("application/x-lumat-thread-reference")) {
              event.preventDefault();
              if (!thread || isRunActive) return;
              try {
                const payload = JSON.parse(event.dataTransfer.getData("application/x-lumat-thread-reference")) as { kind?: unknown; id?: unknown; filename?: unknown };
                const kind = payload.kind === "attachment" || payload.kind === "artifact" ? payload.kind : null;
                if (kind && typeof payload.id === "number" && typeof payload.filename === "string") addReference(kind, payload.id, payload.filename);
              } catch {
                setError("No pudimos agregar esa referencia.");
              }
              return;
            }
            if (!types.includes("Files")) return;
            event.preventDefault();
            if (!thread || isRunActive || uploading || blockedByStoredTools) return;
            for (const file of Array.from(event.dataTransfer.files)) void attach(file);
          }}>
          <div ref={stickToBottom.scrollRef} onScroll={stickToBottom.onScroll} className="assistant-chat__messages" aria-live="polite">
            {!thread && !loading ? (
              <div className="assistant-chat__hero assistant-chat__hero--welcome">
                <h2>{`${new Date().getHours() < 12 ? "Buenos días" : new Date().getHours() < 20 ? "Buenas tardes" : "Buenas noches"}${userName ? `, ${userName}` : ""}`}</h2>
                <p>¿En qué trabajamos hoy?</p>
                <Button onClick={() => void newChat()} disabled={loading || emptyStateArchived}>Iniciar conversación</Button>
                {emptyStateArchived ? <p className="assistant-chat__simple-block" role="note"><Badge tone="warning">Archivado</Badge><span>{ARCHIVED_PROJECT_NOTE}</span></p> : null}
              </div>
            ) : null}
            {thread && messages.length === 0 && !loading ? (
              <div className="assistant-chat__hero">
                <h2>¿En qué trabajamos hoy?</h2>
                {/* S3: the simple experience never names the internal concepts,
                    so its empty state speaks about the work, not about them. */}
                <p>{simpleMode ? "Pide lo que necesites al asistente Lumat." : "Consulta o trabaja en tus proyectos con el asistente Lumat."}</p>
              </div>
            ) : null}
            <CollapsibleMessages total={messages.length} previewCount={10} expanded={messagesExpanded} onToggle={() => setMessagesExpanded((value) => !value)}>
            {(messages.length > 10 && !messagesExpanded ? messages.slice(-10) : messages).map((message) => {
              const outbound = message.author !== "agent";
              const artifactReferences = !outbound
                ? resolveArtifactReferences(message.content, artifacts)
                : { content: message.content, artifacts: [] as AssistantArtifact[] };
              const messageRunId = message.assistant_metadata?.run_id;
              // Outbound messages only render the run's artifacts when no agent
              // reply exists for that run (see `runsWithReply` above).
              const rendersRun =
                messageRunId !== undefined &&
                (outbound ? !runsWithReply.has(messageRunId) : true);
              const runEvents = rendersRun
                ? (thread?.assistant_state?.events ?? []).filter(
                    (event) => event.run_id === messageRunId,
                  )
                : [];
              const messagePlan = rendersRun
                ? runEvents.reduce<AssistantPlan | null>(
                    (current, event) => event.plan ?? current,
                    messageRunId === runId ? plan : null,
                  )
                : null;
              const messageEvidence =
                rendersRun && runEvents.length > 0
                  ? runEvents.flatMap((event) => event.evidence ?? [])
                  : rendersRun && messageRunId === runId
                    ? evidence
                    : [];
              const approvalDecided = Boolean(approval?.status && approval.status !== "pending");
              const ownsLiveApproval =
                rendersRun &&
                messageRunId === runId &&
                Boolean(
                  approval &&
                    !approvalDecided &&
                    (approval.status === "pending" || messagePlan?.status === "pending"),
                );
              // A pending approval needs its Aprobar/Rechazar buttons, and a
              // rejected plan is a terminal outcome the operator must still be
              // able to read back. Every other turn is a plain answer whose
              // trail belongs in the collapsed activity block, not in a card.
              // A thread the simple mode refuses to run shows no approval card at
              // all: approving it would execute exactly what S6 keeps out of reach.
              const showsPlanCard =
                !blockedByStoredTools &&
                messagePlan !== null &&
                (ownsLiveApproval || messagePlan.status === "rejected");
              return (
                <article
                  key={message.id}
                  className={`ai-agent-grammar__bubble-row${outbound ? " ai-agent-grammar__bubble-row--outbound" : ""}`}
                  aria-label={`Mensaje de ${outbound ? humanAuthorLabel.toLocaleLowerCase("es") : "agente"}`}
                >
                  <Avatar name={outbound ? humanAuthorLabel : "Agente Lumat"} />
                  <div className={`ai-agent-grammar__bubble${outbound ? " ai-agent-grammar__bubble--outbound" : ""}`}>
                    <span className="ai-agent-grammar__message-meta">
                      {outbound ? humanAuthorLabel : "Agente Lumat"}
                    </span>
                    {outbound ? (
                      <p className="assistant-chat__message-content">{message.content}</p>
                    ) : (
                      <Markdown
                        className="assistant-chat__message-content"
                        content={artifactReferences.content}
                      />
                    )}
                    {artifactReferences.artifacts.length > 0 && !blockedByStoredTools ? (
                      <div className="assistant-chat__message-actions assistant-chat__artifact-downloads">
                        {artifactReferences.artifacts.map((artifact) => (
                          <div key={artifact.id}>
                            <Button
                              variant="secondary"
                              aria-label={`Descargar ${artifact.filename}`}
                              disabled={downloadingArtifacts.includes(artifact.id)}
                              onClick={() => void downloadArtifact(artifact)}
                            >
                              <Icon icon={Download} size="sm" />Descargar
                            </Button>
                            {artifactDownloadErrors[artifact.id] ? (
                              <p className="assistant-chat__message-error" role="alert">
                                {artifactDownloadErrors[artifact.id]}
                              </p>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    ) : null}
                    {message.status === "failed" ? (
                      <p className="assistant-chat__message-error" role="alert">
                        No se pudo procesar el mensaje
                      </p>
                    ) : null}
                    {message.status === "cancelled" ? <p role="status">Cancelado</p> : null}
                    <time
                      className="ai-agent-grammar__message-time"
                      dateTime={message.created_at ?? undefined}
                    >
                      {message.created_at
                        ? new Intl.DateTimeFormat("es-CL", {
                            dateStyle: "short",
                            timeStyle: "short",
                          }).format(new Date(message.created_at))
                        : "Ahora"}
                    </time>
                    <div className="assistant-chat__message-actions">
                      <button
                        type="button"
                        className={`assistant-chat__icon-button${copiedId === message.id ? " assistant-chat__icon-button--done" : ""}`}
                        aria-label={
                          copiedId === message.id
                            ? "Mensaje copiado al portapapeles"
                            : "Copiar mensaje"
                        }
                        title={
                          copiedId === message.id
                            ? "Mensaje copiado al portapapeles"
                            : "Copiar mensaje"
                        }
                        onClick={() => copyMessage(message)}
                      >
                        {copiedId === message.id ? <Icon icon={Check} size="sm" /> : <Icon icon={Copy} size="sm" />}
                      </button>
                      {copiedId === message.id ? (
                        <span className="assistant-chat__copy-done" role="status">
                          Copiado
                        </span>
                      ) : null}
                      {message.status === "failed" && !blockedByStoredTools ? (
                        <button
                          type="button"
                          className="assistant-chat__icon-button"
                          aria-label="Reintentar mensaje"
                          title="Reintentar mensaje"
                          onClick={() => void send(message.content, true)}
                        >
                          <Icon icon={RotateCcw} size="sm" />
                        </button>
                      ) : null}
                    </div>
                    {messagePlan && showsPlanCard ? (
                      <PlanCard
                        plan={messagePlan}
                        approval={messageRunId === runId ? approval : undefined}
                        busy={processing}
                        onApprove={ownsLiveApproval ? (decision) => void approve(false, decision) : undefined}
                        onReject={ownsLiveApproval ? () => void approve(true) : undefined}
                      />
                    ) : null}
                    <AgentActivity
                      plan={messagePlan}
                      evidence={messageEvidence}
                      includePlan={!showsPlanCard}
                    />
                  </div>
                </article>
              );
            })}
            </CollapsibleMessages>
            {handoff && role === "admin" && !processing && !blockedByStoredTools ? (
              <Card title="Llevar a ejecución" className="assistant-chat__handoff-card">
                <p>El cierre propuso una acción concreta. Confirmala para ejecutarla con verificación.</p>
                <ul>
                  {handoff.actions.map((action) => (
                    <li key={action}>{action}</li>
                  ))}
                </ul>
                <div className="assistant-chat__plan-actions">
                  <Button onClick={confirmHandoff}>Confirmar y ejecutar</Button>
                </div>
              </Card>
            ) : null}
            {processing || stream ? (
              <article
                className="ai-agent-grammar__bubble-row"
                aria-label={stream ? "Respuesta del agente en curso" : "El agente está trabajando"}
              >
                <Avatar name="Agente Lumat" />
                <div
                  className="ai-agent-grammar__bubble assistant-chat__thinking"
                  role="status"
                >
                  <span className="ai-agent-grammar__message-meta">Agente Lumat</span>
                  {stream ? (
                    // While tokens are still arriving the buffer is rendered as
                    // literal text, cursor included: partial markdown (an open
                    // fence, a half-written table) would re-lay-out the block on
                    // every chunk, and react-markdown re-parses the whole
                    // accumulated string each time. Once the current buffer has
                    // settled it is rendered as markdown, exactly like a persisted reply.
                    settledStream === stream ? (
                      <Markdown
                        className="assistant-chat__message-content assistant-chat__stream"
                        content={settledStream}
                      />
                    ) : (
                      <p className="assistant-chat__message-content assistant-chat__stream">{stream}<span aria-hidden="true">▌</span></p>
                    )
                  ) : (
                    <span className="assistant-chat__thinking-row">
                      <span className="assistant-chat__thinking-dots" aria-hidden="true">
                        <i /><i /><i />
                      </span>
                      {THINKING_LABELS[lifecycle ?? ""] ?? "Pensando…"}
                    </span>
                  )}
                </div>
              </article>
            ) : null}
            {recoverable ? (
              <p role="status" aria-label="Ejecución recuperable">
                La ejecución no está confirmada; es recuperable desde el historial persistido.
              </p>
            ) : null}
          </div>
          {blockedByStoredTools ? (
            <p className="assistant-chat__simple-block" role="status">
              Este hilo tiene ajustes propios y no se abre en el modo simple.{" "}
              <a className="assistant-chat__simple-block-link" href={classicViewHref}>Ver la vista clásica</a>
            </p>
          ) : null}
          {thread ? <div className={`assistant-chat__composer-stack${activeConversation ? " assistant-chat__composer-stack--active" : ""}`}>
            {selectedAttachments.length > 0 || uploading ? <div className="assistant-chat__attachment-tray" aria-label="Archivos para el próximo mensaje">
              {selectedAttachments.map((item) => <div className="assistant-chat__attachment" key={item.id}><Icon icon={assistantFileIcon(item.filename, item.content_type)} size="sm" /><span className="assistant-chat__filename" title={item.filename}>{item.filename}</span><button type="button" className="assistant-chat__attachment-remove" aria-label={`Quitar ${item.filename} del próximo mensaje`} onClick={() => toggleAttachmentSelection(item.id)}><Icon icon={X} size="sm" /></button></div>)}
              {uploading ? <span role="status">Subiendo archivo…</span> : null}
            </div> : null}
            {!activeConversation && !blockedByStoredTools ? <div className="assistant-chat__composer-tray">
                <div className="assistant-chat__composer-bottom-row assistant-chat__composer-bottom-row--grouped">
                {simpleMode ? null : <div className="assistant-chat__project-popover" onClick={(event) => { if (!(event.target as HTMLElement).closest(".popover__trigger")) return; setProjectActionLoading(true); setProjectActionError(null); void listProjects().then((result) => setProjectChoices(result.projects.map(({ slug, name, status }) => ({ slug, name, status })))).catch((reason: unknown) => setProjectActionError(reason instanceof ApiError ? reason.detail : "No pudimos cargar los proyectos.")).finally(() => setProjectActionLoading(false)); }}><Popover title="Proyecto" triggerLabel={thread.proyecto === "default" ? "General" : projectChoices.find((project) => project.slug === thread.proyecto)?.name ?? thread.proyecto ?? "General"} trigger={<><Icon icon={Folder} size="sm" />{thread.proyecto === "default" ? "General" : projectChoices.find((project) => project.slug === thread.proyecto)?.name ?? thread.proyecto ?? "General"}<Icon icon={ChevronDown} size="sm" /></>} state={isRunActive ? "disabled" : "default"}>
                  {projectActionLoading ? <p role="status">Cargando proyectos…</p> : null}
                  {projectActionError ? <p role="alert">{projectActionError}</p> : null}
                  <SearchInput aria-label="Buscar proyecto" placeholder="Buscar proyecto…" onSearch={setProjectSearch} />
                  <button type="button" className="assistant-chat__project-option" disabled={isRunActive || projectActionLoading} aria-current={thread.proyecto === "default" ? "true" : undefined} onClick={() => void changeProject("default")}><Icon icon={Folder} size="sm" /><span className="assistant-chat__menu-label">General / Sin proyecto</span>{thread.proyecto === "default" ? "✓" : ""}</button>
                  {projectChoices.filter((project) => project.slug !== "default" && `${project.name} ${project.slug}`.toLocaleLowerCase("es-CL").includes(projectSearch.toLocaleLowerCase("es-CL"))).map((project) => <button type="button" className="assistant-chat__project-option" key={project.slug} disabled={isRunActive || projectActionLoading} aria-current={thread.proyecto === project.slug ? "true" : undefined} onClick={() => void changeProject(project.slug)}><Icon icon={Folder} size="sm" /><span className="assistant-chat__menu-label">{project.name}</span>{thread.proyecto === project.slug ? "✓" : ""}</button>)}
                  <p className="assistant-chat__popover-footer">El proyecto define el contexto de este hilo.</p>
                </Popover></div>}
                <Popover title="Archivos de este hilo" triggerLabel={`Archivos ${attachments.length}`} trigger={<><Icon icon={Paperclip} size="sm" />Archivos <span>{attachments.length}</span></>}>
                  <SearchInput aria-label="Buscar archivo" placeholder="Buscar archivo…" onSearch={setFileSearch} />
                  {attachmentDeleteError ? <p role="alert">{attachmentDeleteError}</p> : null}
                  {attachments.filter((item) => item.filename.toLocaleLowerCase("es-CL").includes(fileSearch.toLocaleLowerCase("es-CL"))).map((item) => <div className="assistant-chat__file-row" key={item.id}><Icon icon={assistantFileIcon(item.filename, item.content_type)} size="sm" />{item.kind === "image" ? <button type="button" className="assistant-chat__file-preview" onClick={() => { setPreviewFailed(false); setPreviewAttachment(item); }}><span className="assistant-chat__menu-label"><span className="assistant-chat__filename" title={item.filename}>{item.filename}</span><small>{item.kind.toLocaleUpperCase("es-CL")} · Adjuntado</small></span></button> : <span className="assistant-chat__menu-label"><span className="assistant-chat__filename" title={item.filename}>{item.filename}</span><small>{item.kind.toLocaleUpperCase("es-CL")} · Adjuntado</small></span>}<button type="button" className="assistant-chat__attachment-select" aria-label={selectedAttachmentIds.includes(item.id) ? `Quitar ${item.filename} de la selección` : `Seleccionar ${item.filename} para el próximo mensaje`} onClick={() => toggleAttachmentSelection(item.id)}><Icon icon={selectedAttachmentIds.includes(item.id) ? Check : Plus} size="sm" /></button><button type="button" className="assistant-chat__attachment-remove" aria-label={`Eliminar ${item.filename}`} disabled={attachmentDeletingId !== null} onClick={() => void removeAttachment(item)}><Icon icon={X} size="sm" /></button></div>)}
                  {attachments.length === 0 ? <p role="status">Este hilo aún no tiene archivos adjuntos.</p> : null}
                  <div className="assistant-chat__file-actions"><label className="assistant-chat__tool-option" htmlFor="assistant-chat-file-picker"><strong>+ Adjuntar archivo</strong></label>
                  {!simpleMode && thread.proyecto && thread.proyecto !== "default" ? <div className="assistant-chat__project-files-popover" onClick={(event) => { if (!(event.target as HTMLElement).closest(".popover__trigger")) return; setProjectFilesLoading(true); setProjectFilesError(null); void listProjectFiles(thread.proyecto!).then((result) => setProjectFiles(Array.isArray(result.files) ? result.files : [])).catch((reason: unknown) => setProjectFilesError(reason instanceof ApiError ? reason.detail : "No pudimos cargar los archivos del proyecto.")).finally(() => setProjectFilesLoading(false)); }}><Popover title="Archivos del proyecto" triggerLabel="Agregar del proyecto">{projectFilesLoading ? <p role="status">Cargando archivos…</p> : null}{projectFilesError ? <p role="alert">{projectFilesError}</p> : null}{projectFiles.filter((file) => file.filename.toLocaleLowerCase("es-CL").includes(fileSearch.toLocaleLowerCase("es-CL"))).map((file) => <button type="button" className="assistant-chat__project-option" key={file.id} disabled={projectActionLoading || isRunActive} onClick={() => void attachProjectFile(file.id)}><Icon icon={assistantFileIcon(file.filename, file.content_type)} size="sm" /><span className="assistant-chat__menu-label"><span className="assistant-chat__filename" title={file.filename}>{file.filename}</span><small>{file.content_type}</small></span></button>)}{!projectFilesLoading && !projectFilesError && projectFiles.length === 0 ? <p role="status">Este proyecto no tiene archivos disponibles.</p> : null}</Popover></div> : null}</div>
                </Popover>
                {simpleMode ? null : <span className="assistant-chat__tools-summary" title="Herramientas opcionales activas en este hilo"><Icon icon={Wrench} size="sm" />Herramientas <span>{toolPolicy ? toolPolicy.opt_in_enabled.length : "—"}</span></span>}
                {projectActionLoading ? <span role="status">Actualizando…</span> : null}
              </div>
            </div> : null}
            <div className="assistant-chat__composer-wrap">
            {stopMessage ? <p role="status">{stopMessage}</p> : null}
            <div className="assistant-chat__composer">
              {references.length ? <ul className="assistant-chat__references" aria-label="Referencias del mensaje">{references.map((item) => <li key={`${item.kind}-${item.id}`} className="assistant-chat__reference"><Icon icon={item.kind === "artifact" ? Download : item.kind === "project" ? Folder : Paperclip} size="sm" /><span>{item.filename}</span><button type="button" aria-label={`Quitar referencia ${item.filename}`} onClick={() => setReferences((current) => current.filter((ref) => !(ref.kind === item.kind && ref.id === item.id)))}><Icon icon={X} size="sm" /></button></li>)}</ul> : null}
              <input className="assistant-chat__file-picker" id="assistant-chat-file-picker" aria-label="Adjuntar archivo" type="file" accept="image/*,.pdf,.csv,.txt,.docx,.xlsx,.md" onChange={handleAttachmentChange} disabled={!thread || isRunActive || uploading || blockedByStoredTools} />
              <Textarea
                key={draftTabKey}
                label="Mensaje"
                value={content}
                onChange={(event) => {
                  setContent(event.target.value);
                  resize(event.currentTarget);
                }}
                onKeyDown={keyDown}
                disabled={!thread || processing || blockedByStoredTools}
                placeholder="Escribe un mensaje al asistente…"
                className="assistant-chat__textarea"
              />
              <div className="assistant-chat__composer-controls">
                {simpleMode ? null : <div className="assistant-chat__add-popover"><Popover title="Herramientas del hilo" triggerLabel="+" hideTitle>
                  <label className="assistant-chat__tool-option" htmlFor="assistant-chat-file-picker">
                    <Icon icon={Paperclip} size="sm" />
                    <span><strong>Adjuntar archivo</strong><small>Sube un documento o una imagen</small></span>
                  </label>
                  <hr className="assistant-chat__tool-divider" />
                  {/* S12/S13: the thread ceiling is displayed, never edited. Its writers were
                      retired, so this block carries no control of any kind. */}
                  <div className="assistant-chat__tool-chips assistant-chat__tool-chips--stacked" aria-label="Herramientas del hilo">
                    {toolPolicyLoading ? <p role="status">Cargando herramientas…</p> : null}
                    {toolPolicyError ? <p role="alert">{toolPolicyError}</p> : null}
                    {toolPolicy && toolPolicy.available.length === 0 ? <p role="status">No hay herramientas opcionales disponibles.</p> : null}
                    {toolPolicy && toolPolicy.available.length > 0 ? <p className="assistant-chat__tool-row"><Icon icon={Wrench} size="sm" /><span><strong>{toolPolicy.opt_in_enabled.length} herramienta(s) opcionales activas</strong><small>{toolPolicy.opt_in_enabled.length > 0 ? toolPolicy.opt_in_enabled.join(", ") : "Ninguna herramienta opcional habilitada en este hilo."}</small><small>Solo lectura: la política del hilo se conserva y no se edita desde el panel.</small></span></p> : null}
                    <p className="assistant-chat__popover-footer">Solo lectura: estas herramientas aplican a este hilo.</p>
                  </div>
                </Popover></div>}
                {dictation.recording ? <div className="assistant-chat__dictation" role="group" aria-label="Dictado por micrófono">
                  <span className="assistant-chat__dictation-timer" role="timer" aria-label="Tiempo de grabación">{Math.floor(dictation.seconds / 60)}:{String(dictation.seconds % 60).padStart(2, "0")}</span>
                  <Button variant="secondary" aria-label="Cancelar grabación" onClick={dictation.cancel}>Cancelar</Button>
                  <Button aria-label="Detener y transcribir" onClick={dictation.stop}><Icon icon={Square} size="sm" />Detener y transcribir</Button>
                </div> : <button
                  type="button"
                  className="assistant-chat__dictate"
                  aria-label="Dictar por micrófono"
                  title={dictation.mime ? transcribing ? "Transcribiendo el dictado…" : "Dictar por micrófono" : "La grabación de audio no está disponible en este navegador."}
                  aria-busy={transcribing || undefined}
                  onClick={() => { setDictationError(null); void dictation.start(); }}
                  disabled={!thread || processing || blockedByStoredTools || transcribing || !dictation.mime}
                >
                  <Icon icon={Mic} size="md" />
                </button>}
                {transcribing ? <span className="assistant-chat__dictation-status" role="status">Transcribiendo…</span> : null}
                {!dictation.mime ? <span className="assistant-chat__dictation-help">La grabación de audio no está disponible en este navegador.</span> : null}
                <button
                  type="button"
                  className="assistant-chat__send"
                  aria-label={runControlsActive ? stopping ? "Deteniendo…" : "Detener ejecución" : "Enviar"}
                  title={runControlsActive ? stopping ? "Deteniendo…" : "Detener ejecución" : "Enviar"}
                  onClick={() => runControlsActive ? void stopRun() : void send()}
                  disabled={runControlsActive ? stopping : !content.trim() || blockedByStoredTools}
                >
                  <Icon icon={isRunActive ? Square : ArrowUp} size="md" />
                </button>
              </div>
              {dictationError ? <p className="assistant-chat__dictation-error" role="alert">{dictationError}</p> : null}
            </div>
            </div>
          </div>
          : null}
        </section>
      </div>
      <Dialog open={previewAttachment !== null} onClose={() => setPreviewAttachment(null)} title={previewAttachment?.filename ?? "Vista previa"} size="wide">
        {previewAttachment && thread ? previewFailed ? <p role="alert">No pudimos cargar la vista previa de esta imagen.</p> : <img className="assistant-chat__image-preview" src={threadAttachmentContentUrl(thread.id, previewAttachment.id)} alt={previewAttachment.filename} onError={() => setPreviewFailed(true)} /> : null}
      </Dialog>
    </PageFrame>
    </AssistantWorkspace>
  );
}
