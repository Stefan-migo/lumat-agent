import { ShieldAlert } from "lucide-react";
import type { PendingEmergency } from "../../types";
import { Button } from "../primitives/Button";
import { Dialog } from "../primitives/Dialog";
import { StateMessage } from "../shared/StateMessage";

/** Readable Spanish elapsed label for the mandatory emergency acknowledgement gate. */
export function formatElapsed(value: string | null | undefined, now = Date.now()): string {
  if (!value) return "—";
  const then = new Date(value).getTime();
  if (!Number.isFinite(then)) return "—";
  const minutes = Math.floor(Math.max(0, now - then) / 60_000);
  if (minutes < 1) return "Hace menos de 1 min";
  if (minutes < 60) return `Hace ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `Hace ${hours} h`;
  return `Hace ${Math.floor(hours / 24)} d`;
}

/** Local Chilean HH:MM for the persistent acknowledgement indicator. */
export function formatAcknowledgementTime(value: string): string {
  try {
    return new Intl.DateTimeFormat("es-CL", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(value));
  } catch {
    return value;
  }
}

/** Label of the persistent indicator shown once the team acknowledged an emergency. */
export function acknowledgementIndicator(acknowledgedAt: string | null | undefined, ackBy: string | null | undefined): string | null {
  if (!acknowledgedAt) return null;
  return `Emergencia reconocida por ${ackBy ?? "el equipo"} · ${formatAcknowledgementTime(acknowledgedAt)}`;
}

export interface EmergencyGateDialogProps {
  customerName: string | null | undefined;
  emergency: PendingEmergency;
  busy: boolean;
  error: string | null;
  onLeave: () => void;
  onAcknowledge: () => void;
}

/** Mandatory modal shown before any conversation content with a pending emergency. */
export function EmergencyGateDialog({ customerName, emergency, busy, error, onLeave, onAcknowledge }: EmergencyGateDialogProps) {
  return <Dialog
    open
    onClose={onLeave}
    title="Emergencia pendiente de atención"
    icon={ShieldAlert}
    description="Para continuar, debes confirmar que asumirás la atención de esta emergencia."
  >
    <dl className="emergency-gate__facts">
      <div><dt>Cliente</dt><dd>{customerName ?? "Cliente"}</dd></div>
      <div><dt>Motivo</dt><dd>{emergency.summary ?? emergency.service ?? "Emergencia"}</dd></div>
      <div><dt>Tiempo transcurrido</dt><dd>{formatElapsed(emergency.escalated_at ?? emergency.created_at)}</dd></div>
    </dl>
    {error ? <StateMessage tone="danger" role="alert" title="No pudimos reconocer la emergencia" detail={error} /> : null}
    <div className="dialog__actions emergency-gate__actions">
      <Button variant="secondary" onClick={onLeave} disabled={busy}>Volver</Button>
      <Button variant="danger" onClick={onAcknowledge} disabled={busy}>{busy ? "Reconociendo…" : "Reconocer emergencia"}</Button>
    </div>
  </Dialog>;
}
