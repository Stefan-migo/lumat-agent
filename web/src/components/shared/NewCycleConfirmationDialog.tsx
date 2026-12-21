import { RefreshCw } from "lucide-react";
import { Button } from "../primitives/Button";
import { Dialog } from "../primitives/Dialog";
import { StateMessage } from "./StateMessage";
import { customerStateLabel } from "./toneMaps";

export type NewCycleOperation = "appointment" | "case" | "merge" | "case_reopen";

export interface NewCycleConfirmationDialogProps {
  open: boolean;
  operation: NewCycleOperation;
  /** Server-provided friendly explanation; the fallback only covers an older/terse response. */
  serverMessage?: string | null;
  customerName?: string | null;
  /** Case identity for case-specific operations, e.g. `#12 · Reparación de calefón`. */
  caseLabel?: string | null;
  customerState?: string | null;
  busy?: boolean;
  feedback?: { title: string; detail?: string } | null;
  onCancel: () => void;
  onConfirm: () => void;
}

const CONFIRM_LABELS: Record<NewCycleOperation, string> = {
  appointment: "Iniciar nuevo ciclo y agendar",
  case: "Iniciar nuevo ciclo y crear caso",
  merge: "Iniciar nuevo ciclo y fusionar",
  case_reopen: "Reabrir caso y reactivar atención",
};

export function newCycleFallbackMessage(operation: NewCycleOperation, customerState?: string | null) {
  const state = customerState ? customerStateLabel(customerState).toLocaleLowerCase("es-CL") : "cerrado";
  if (operation === "appointment") {
    return `Este cliente tiene su ciclo de atención ${state}. Para agendar una nueva visita se iniciará un nuevo ciclo de atención. ¿Desea continuar?`;
  }
  if (operation === "case") {
    return `Este cliente tiene su ciclo de atención ${state}. Para crear un nuevo caso se iniciará un nuevo ciclo de atención. ¿Desea continuar?`;
  }
  if (operation === "case_reopen") {
    return `Este caso pertenece a un cliente ${state}. Al reabrirlo, el cliente volverá a tener atención activa. Se conservará el historial del caso.`;
  }
  return `El cliente superviviente tiene su ciclo de atención ${state} y recibirá trabajo abierto. Para completar la fusión se iniciará un nuevo ciclo de atención. ¿Desea continuar?`;
}

export interface StructuredErrorInfo {
  status?: number;
  code?: string;
  message?: string;
  customerState?: string;
  survivorId?: number;
  loserId?: number;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function asNumber(value: unknown): number | undefined {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() && Number.isFinite(Number(value))) return Number(value);
  return undefined;
}

/** Reads the structured 409 detail additively, including the JSON-detail shape older mocks use. */
export function apiErrorInfo(error: unknown): StructuredErrorInfo | null {
  const record = asRecord(error);
  if (!record) return null;
  const status = typeof record.status === "number" ? record.status : undefined;
  const structured = asRecord(record.structuredDetail);
  if (structured) {
    return {
      status,
      code: asString(structured.code),
      message: asString(structured.message),
      customerState: asString(structured.customer_state),
      survivorId: asNumber(structured.survivor_id),
      loserId: asNumber(structured.loser_id),
    };
  }
  if (typeof record.detail === "string") {
    const raw = record.detail.trim();
    if (raw.startsWith("{")) {
      try {
        const parsed = asRecord(JSON.parse(raw));
        const inner = asRecord(parsed?.detail) ?? parsed;
        if (inner) {
          return {
            status,
            code: asString(inner.code),
            message: asString(inner.message),
            customerState: asString(inner.customer_state),
            survivorId: asNumber(inner.survivor_id),
            loserId: asNumber(inner.loser_id),
          };
        }
      } catch {
        // Fall through to the raw detail below.
      }
    }
    return { status, message: raw || undefined };
  }
  if (typeof record.message === "string" && record.message.trim()) {
    return { status, message: record.message.trim() };
  }
  return null;
}

export function NewCycleConfirmationDialog({
  open,
  operation,
  serverMessage,
  customerName,
  caseLabel,
  customerState,
  busy = false,
  feedback,
  onCancel,
  onConfirm,
}: NewCycleConfirmationDialogProps) {
  const message = serverMessage?.trim() || newCycleFallbackMessage(operation, customerState);
  const confirmLabel = CONFIRM_LABELS[operation];
  return (
    <Dialog
      open={open}
      onClose={() => { if (!busy) onCancel(); }}
      title="Iniciar nuevo ciclo de atención"
      icon={RefreshCw}
      description="Esta confirmación es necesaria para continuar con un cliente que ya tiene su ciclo cerrado."
    >
      <div className="dialog-section">
        <StateMessage tone="warning" role="status" title="Se iniciará un nuevo ciclo de atención" detail={message} />
        {customerName ? <p className="dialog__message">Cliente: <strong>{customerName}</strong></p> : null}
        {caseLabel ? <p className="dialog__message">Caso: <strong>{caseLabel}</strong></p> : null}
        {feedback ? <StateMessage tone="danger" role="alert" title={feedback.title} detail={feedback.detail} /> : null}
        <div className="dialog-footer">
          <Button variant="secondary" disabled={busy} onClick={onCancel}>Cancelar</Button>
          <Button disabled={busy} onClick={onConfirm}>{busy ? "Iniciando nuevo ciclo…" : confirmLabel}</Button>
        </div>
      </div>
    </Dialog>
  );
}
