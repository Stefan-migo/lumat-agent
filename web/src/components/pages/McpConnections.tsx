import { useCallback, useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { ApiError, getUserMcpAccess, listOwnMcpConnections, revokeMcpConnection, setUserMcpEnabled } from "../../api";
import type { McpConnection, McpDenialReason, McpEligibility } from "../../api";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Dialog } from "../primitives/Dialog";
import { useToast } from "../primitives/Toast";
import { DataTable, type Column } from "../shared/DataTable";
import { StateMessage } from "../shared/StateMessage";

/**
 * `Acceso MCP` — one block, two scopes (lumat-mcp T10, S10, S14, S19; DESIGN_SYSTEM `Usuarios`
 * and `Perfil`).
 *
 * With a `userId` it is the admin block inside a user's ficha: the per-user eligibility control
 * plus that user's connections. Without one it is the caller's own list on `Perfil`, the half of
 * S10 that lets a user see and revoke their own access.
 *
 * The state it reports is the server's, not the flag's: `eligible` and `denial_reason` come back
 * with both responses, so a flag that is on over a deactivated account reads as what it is
 * instead of "access enabled", and a `tecnico` is never sent to ask for a flag that cannot help
 * (S13, S14). The role name is not interpreted here — the server decides.
 */

function formatDate(value: string | null): string {
  // `null` is a connection that has never been used. `new Date(null)` is the epoch, which would
  // render as 1 Jan 1970; "—" is the honest answer.
  if (value === null) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : new Intl.DateTimeFormat("es-CL", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(date);
}

/** The one copy for "this account cannot hold access, and no control changes that". */
function cannotHoldCopy(reason: McpDenialReason | null): string {
  return reason === "user_inactive"
    ? "La cuenta está desactivada: no puede autorizar ningún cliente. Reactivala para que el acceso MCP funcione."
    : "Sólo admin y operador pueden usar MCP; esta cuenta conserva el asistente Lumat y no puede recibir conexiones.";
}

/** What the caller's own block says when their access is off (Perfil). */
function ownNotice(reason: McpDenialReason | null): { title: string; detail: string } {
  if (reason === "role_not_eligible") {
    return {
      title: "El MCP no está disponible para tu rol",
      detail: "Sólo admin y operador pueden conectar clientes MCP. Tu cuenta mantiene el asistente Lumat.",
    };
  }
  if (reason === "user_inactive") {
    return {
      title: "Tu cuenta está desactivada",
      detail: "Una cuenta desactivada no puede autorizar clientes MCP. Hablá con un administrador.",
    };
  }
  return {
    title: "El acceso MCP está deshabilitado",
    detail: "Un administrador debe habilitarlo antes de que un cliente pueda autorizar tu cuenta.",
  };
}

const clientLabel = (row: McpConnection) => row.client_name ?? row.client_id;
// `default` is the business's inherited space without a project row (S18).
const projectLabel = (row: McpConnection) => row.project?.name ?? "General";

export interface McpConnectionsProps {
  /** Admin scope: the user whose ficha this block sits in. Absent means the caller's own. */
  userId?: number;
  /** The owning user's display name, so the admin confirmation can name who loses access. */
  userLabel?: string;
}

export function McpConnections({ userId, userLabel }: McpConnectionsProps) {
  const admin = userId !== undefined;
  const [connections, setConnections] = useState<McpConnection[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [eligible, setEligible] = useState(false);
  const [denialReason, setDenialReason] = useState<McpDenialReason | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [target, setTarget] = useState<McpConnection | null>(null);
  const toast = useToast();
  const keep = (reason: string) => setActionError(reason);

  const apply = (result: McpEligibility & { connections: McpConnection[] }) => {
    setConnections(result.connections);
    setEnabled(result.mcp_enabled);
    setEligible(result.eligible);
    setDenialReason(result.denial_reason);
  };

  const refresh = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      apply(userId === undefined ? await listOwnMcpConnections() : await getUserMcpAccess(userId));
    } catch (error) {
      setLoadError(error instanceof ApiError ? error.detail : "Intenta nuevamente en unos minutos.");
    } finally {
      setLoading(false);
    }
  }, [userId]);

  useEffect(() => { void refresh(); }, [refresh]);

  const toggle = async () => {
    if (userId === undefined || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      const result = await setUserMcpEnabled(userId, !enabled);
      apply(result);
      toast.show(result.mcp_enabled
        ? "Acceso MCP habilitado. El usuario debe autorizar un cliente para conectarse."
        : "Acceso MCP deshabilitado. Sus conexiones quedaron revocadas.");
    } catch (error) {
      keep(error instanceof ApiError ? error.detail : "No pudimos actualizar el acceso MCP.");
    } finally { setBusy(false); }
  };

  const confirmRevocation = async () => {
    if (!target) return;
    setBusy(true);
    setActionError(null);
    try {
      await revokeMcpConnection(target.id);
      setTarget(null);
      toast.show("Conexión revocada. El acceso terminó de inmediato.");
      await refresh();
    } catch (error) {
      keep(error instanceof ApiError ? error.detail : "No pudimos revocar la conexión.");
    } finally { setBusy(false); }
  };

  const columns: Column<McpConnection>[] = [
    { key: "client", header: "Cliente", render: clientLabel },
    { key: "project", header: "Proyecto", render: projectLabel },
    { key: "created", header: "Creada", render: (row) => <time dateTime={row.created_at}>{formatDate(row.created_at)}</time> },
    { key: "last-used", header: "Último uso", render: (row) => <time dateTime={row.last_used_at ?? undefined}>{formatDate(row.last_used_at)}</time> },
    { key: "state", header: "Estado", render: (row) => row.state === "revoked" ? <Badge tone="neutral">Revocada</Badge> : <Badge tone="success">Activa</Badge> },
  ];

  // A rule, not a state: only the admin flag can be turned on from here, so a block that cannot
  // become eligible never renders the control (S13). `eligible` is the server's verdict.
  const cannotHold = !eligible && (denialReason === "role_not_eligible" || denialReason === "user_inactive");
  const description = admin
    ? cannotHold
      ? cannotHoldCopy(denialReason)
      : "El usuario autoriza cada conexión con su propia cuenta; aquí decides si puede hacerlo y revocas las que ya existen."
    : cannotHold
      ? cannotHoldCopy(denialReason)
      : "Los clientes MCP que autorizaste con tu cuenta. Revocar una conexión corta su acceso de inmediato.";
  const headerAction = admin
    ? cannotHold
      ? <Badge tone="neutral">No disponible</Badge>
      : <><Badge tone={enabled ? "success" : "neutral"}>{enabled ? "Acceso habilitado" : "Acceso deshabilitado"}</Badge><Button variant={enabled ? "danger" : "secondary"} disabled={busy || loading} onClick={() => void toggle()}>{enabled ? "Deshabilitar acceso" : "Habilitar acceso"}</Button></>
    : undefined;
  const notice = ownNotice(denialReason);

  return <Card title={admin ? "Acceso MCP" : "Conexiones MCP"} icon={KeyRound} description={description} className="user-ficha__mcp" headerAction={headerAction}>
    {!admin && !loading && !loadError && !enabled ? <StateMessage tone="info" role="status" title={notice.title} detail={notice.detail} /> : null}
    {loading ? <StateMessage tone="info" role="status" spinner title="Cargando conexiones MCP" /> : null}
    {!loading && loadError ? <StateMessage tone="danger" role="alert" title="No pudimos cargar las conexiones MCP" detail={loadError} /> : null}
    {!loading && !loadError ? <DataTable columns={columns} rows={connections} rowKey={(row) => String(row.id)} emptyMessage="Sin conexiones MCP"
      actions={(row) => row.state === "revoked"
        ? <span aria-label="Conexión revocada">—</span>
        : <Button variant="danger" disabled={busy} onClick={() => { setActionError(null); setTarget(row); }}>Revocar</Button>} /> : null}
    {actionError ? <StateMessage tone="danger" role="alert" title="No pudimos completar la acción" detail={actionError} /> : null}

    <Dialog open={target !== null} onClose={() => { if (!busy) setTarget(null); }} title="Revocar conexión MCP" icon={KeyRound}
      description={target ? `${clientLabel(target)} · ${projectLabel(target)}${admin && userLabel ? ` · ${userLabel}` : ""}` : undefined}>
      <p>{admin && userLabel ? `Al revocar la conexión de ${userLabel}, ` : "Al revocar esta conexión, "}el acceso termina de inmediato y sus tokens dejan de servir. La conexión no se reactiva: volver a conectarla exige autorizarla de nuevo, y eso crea una conexión nueva.</p>
      <div className="dialog__actions">
        <Button variant="secondary" disabled={busy} onClick={() => setTarget(null)}>Cancelar</Button>
        <Button variant="danger" disabled={busy} onClick={() => void confirmRevocation()}>Confirmar revocación</Button>
      </div>
    </Dialog>
  </Card>;
}
