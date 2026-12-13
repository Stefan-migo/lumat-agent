import { useCallback, useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { ApiError, getUserMcpAccess, listOwnMcpConnections, revokeMcpConnection, setUserMcpEnabled } from "../../api";
import type { McpConnection } from "../../api";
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
 * S10 that lets a user see and revoke their own access. It never offers the eligibility control
 * outside the admin block, and never for a `tecnico`: that refusal is a rule, not a transient
 * state, so the copy states it instead of rendering an action the server must reject (S13).
 */

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : new Intl.DateTimeFormat("es-CL", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(date);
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
  const [role, setRole] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [target, setTarget] = useState<McpConnection | null>(null);
  const toast = useToast();
  const keep = (reason: string) => setActionError(reason);

  const apply = (result: { mcp_enabled: boolean; connections: McpConnection[]; role?: string }) => {
    setConnections(result.connections);
    setEnabled(result.mcp_enabled);
    if (result.role) setRole(result.role);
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
    { key: "last-used", header: "Último uso", render: (row) => <time dateTime={row.last_used_at}>{formatDate(row.last_used_at)}</time> },
    { key: "state", header: "Estado", render: (row) => row.state === "revoked" ? <Badge tone="neutral">Revocada</Badge> : <Badge tone="success">Activa</Badge> },
  ];

  const technician = admin && role === "tecnico";
  const description = admin
    ? technician
      ? "Los técnicos no pueden usar MCP: sólo admin y operador. Esta cuenta no puede recibir conexiones."
      : "El usuario autoriza cada conexión con su propia cuenta; aquí decides si puede hacerlo y revocas las que ya existen."
    : "Los clientes MCP que autorizaste con tu cuenta. Revocar una conexión corta su acceso de inmediato.";
  const headerAction = admin
    ? technician
      ? <Badge tone="neutral">No disponible</Badge>
      : <><Badge tone={enabled ? "success" : "neutral"}>{enabled ? "Acceso habilitado" : "Acceso deshabilitado"}</Badge><Button variant={enabled ? "danger" : "secondary"} disabled={busy || loading} onClick={() => void toggle()}>{enabled ? "Deshabilitar acceso" : "Habilitar acceso"}</Button></>
    : undefined;

  return <Card title={admin ? "Acceso MCP" : "Conexiones MCP"} icon={KeyRound} description={description} className="user-ficha__mcp" headerAction={headerAction}>
    {!admin && !loading && !loadError && !enabled ? <StateMessage tone="info" role="status" title="El acceso MCP está deshabilitado" detail="Un administrador debe habilitarlo antes de que un cliente pueda autorizar tu cuenta." /> : null}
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
