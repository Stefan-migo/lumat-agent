import { useCallback, useEffect, useState, type CSSProperties, type FormEvent } from "react";
import { Bell, Info, Mail, MessageCircle, Plus, Users } from "lucide-react";
import {
  ApiError,
  createNotificationRecipient,
  deleteNotificationRecipient,
  listNotificationRecipients,
  updateNotificationRecipient,
} from "../../api";
import type {
  NotificationRecipient,
  NotificationRecipientCategory,
  NotificationRecipientChannel,
  Role,
} from "../../types";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Dialog } from "../primitives/Dialog";
import { Icon } from "../primitives/Icon";
import { Input } from "../primitives/Input";
import { Select } from "../primitives/Select";
import type { Column } from "../shared/DataTable";
import { DataTable } from "../shared/DataTable";
import { StateMessage } from "../shared/StateMessage";

export interface NotificationRecipientsSectionProps {
  /** Configuración is admin-only at the navigation gate; the role prop keeps direct
   *  mounts and tests honest about who may manage global recipients. */
  role?: Role;
}

type LoadState = "loading" | "ready" | "error" | "denied";
type RecipientForm =
  | { mode: "create"; category: NotificationRecipientCategory }
  | { mode: "edit"; category: NotificationRecipientCategory; recipient: NotificationRecipient };
type FormError = { field: string | null; message: string };

const CHANNEL_OPTIONS = [
  { value: "whatsapp", label: "WhatsApp" },
  { value: "email", label: "Email" },
];
const CHANNEL_LABELS: Record<NotificationRecipientChannel, string> = {
  whatsapp: "WhatsApp",
  email: "Email",
};
const CATEGORY_DESCRIPTIONS: Record<string, string> = {
  emergencies: "Avisos inmediatos cuando se detecta una emergencia.",
  emergency_reminders: "Recordatorios y escalamiento de emergencias sin respuesta.",
  costs: "Alertas cuando el gasto se acerca o alcanza los límites configurados.",
  operational: "Fallas operativas críticas: envíos agotados, worker o sweep caído y rechazos de proveedor.",
};
const CRITICAL_CATEGORIES = new Set(["emergencies", "emergency_reminders"]);

const sectionStyle: CSSProperties = { display: "grid", gap: "var(--space-3)", minWidth: 0 };
const headerStyle: CSSProperties = { display: "grid", gap: "var(--space-1)" };
const headingStyle: CSSProperties = { margin: 0, fontSize: "var(--text-lg)" };
const introStyle: CSSProperties = { margin: 0, color: "var(--corp-fg-muted)", fontSize: "var(--text-sm)" };
const noteStyle: CSSProperties = {
  display: "flex",
  alignItems: "flex-start",
  gap: "var(--space-2)",
  margin: 0,
  padding: "var(--space-3)",
  borderRadius: "var(--radius-md)",
  background: "var(--info-tint)",
  color: "var(--corp-text)",
  fontSize: "var(--text-sm)",
  lineHeight: "var(--leading-normal)",
};
const formStyle: CSSProperties = { display: "grid", gap: "var(--space-3)" };
const actionsStyle: CSSProperties = { display: "flex", flexWrap: "wrap", justifyContent: "flex-end", gap: "var(--space-2)" };
const stackStyle: CSSProperties = { display: "grid", gap: "var(--space-3)" };
const cardCopyStyle: CSSProperties = { display: "grid", gap: "var(--space-1)" };
const metaStyle: CSSProperties = { color: "var(--corp-fg-muted)", fontSize: "var(--text-xs)" };
const rowActionsStyle: CSSProperties = { display: "flex", flexWrap: "wrap", gap: "var(--space-2)" };
const confirmStyle: CSSProperties = { margin: "0 0 var(--space-3)", lineHeight: "var(--leading-normal)" };

function apiError(error: unknown, fallback: string): FormError {
  if (!(error instanceof ApiError)) return { field: null, message: fallback };
  const structured = error.structuredDetail;
  const message = typeof structured?.message === "string" && structured.message.trim()
    ? structured.message
    : error.detail || fallback;
  const field = typeof structured?.field === "string" ? structured.field : null;
  return { field, message };
}

function isPermissionError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}

function auditCopy(recipient: NotificationRecipient): string {
  const parts = [`Creado por ${recipient.created_by}`];
  if (recipient.updated_by && (recipient.updated_by !== recipient.created_by
    || (recipient.updated_at !== null && recipient.updated_at !== recipient.created_at))) {
    parts.push(`Actualizado por ${recipient.updated_by}`);
  }
  return parts.join(" · ");
}

function RecipientChannelIcon({ channel }: { channel: NotificationRecipientChannel }) {
  return <Icon icon={channel === "whatsapp" ? MessageCircle : Mail} size="sm" />;
}

export function NotificationRecipientsSection({ role = "admin" }: NotificationRecipientsSectionProps) {
  const isAdmin = role === "admin";
  const [categories, setCategories] = useState<NotificationRecipientCategory[]>([]);
  const [loadState, setLoadState] = useState<LoadState>(isAdmin ? "loading" : "denied");
  const [form, setForm] = useState<RecipientForm | null>(null);
  const [draft, setDraft] = useState<{ name: string; channel: NotificationRecipientChannel; value: string }>({
    name: "",
    channel: "whatsapp",
    value: "",
  });
  const [formBusy, setFormBusy] = useState(false);
  const [formError, setFormError] = useState<FormError | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ category: NotificationRecipientCategory; recipient: NotificationRecipient } | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const load = useCallback(async ({ silent = false }: { silent?: boolean } = {}) => {
    if (!isAdmin) return;
    if (!silent) setLoadState("loading");
    try {
      const payload = await listNotificationRecipients();
      if (!Array.isArray(payload?.categories)) throw new Error("invalid notification recipients payload");
      setCategories(payload.categories);
      setLoadState("ready");
    } catch (error) {
      setLoadState(isPermissionError(error) ? "denied" : "error");
    }
  }, [isAdmin]);

  useEffect(() => {
    if (!isAdmin) {
      setLoadState("denied");
      return;
    }
    void load();
  }, [isAdmin, load]);

  const openCreate = (category: NotificationRecipientCategory) => {
    setForm({ mode: "create", category });
    setDraft({ name: "", channel: "whatsapp", value: "" });
    setFormError(null);
  };

  const openEdit = (category: NotificationRecipientCategory, recipient: NotificationRecipient) => {
    setForm({ mode: "edit", category, recipient });
    setDraft({ name: recipient.name, channel: recipient.channel, value: recipient.value });
    setFormError(null);
  };

  const closeForm = () => {
    if (formBusy) return;
    setForm(null);
    setFormError(null);
  };

  const updateDraft = (patch: Partial<typeof draft>) => {
    setDraft((current) => ({ ...current, ...patch }));
    if (formError) setFormError(null);
  };

  const submitRecipient = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!form || formBusy) return;
    setFormBusy(true);
    setFormError(null);
    try {
      if (form.mode === "create") {
        await createNotificationRecipient({
          category: form.category.category,
          name: draft.name,
          channel: draft.channel,
          value: draft.value,
        });
      } else {
        await updateNotificationRecipient(form.recipient.id, {
          name: draft.name,
          channel: draft.channel,
          value: draft.value,
        });
      }
      setForm(null);
      await load({ silent: true });
    } catch (error) {
      if (isPermissionError(error)) {
        setForm(null);
        setLoadState("denied");
        return;
      }
      setFormError(apiError(error, "No pudimos guardar el destinatario."));
    } finally {
      setFormBusy(false);
    }
  };

  const openDelete = (category: NotificationRecipientCategory, recipient: NotificationRecipient) => {
    setDeleteTarget({ category, recipient });
    setDeleteError(null);
  };

  const closeDelete = () => {
    if (deleteBusy) return;
    setDeleteTarget(null);
    setDeleteError(null);
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleteBusy) return;
    setDeleteBusy(true);
    setDeleteError(null);
    try {
      await deleteNotificationRecipient(deleteTarget.recipient.id);
      setDeleteTarget(null);
      await load({ silent: true });
    } catch (error) {
      if (isPermissionError(error)) {
        setDeleteTarget(null);
        setLoadState("denied");
        return;
      }
      setDeleteError(apiError(error, "No pudimos eliminar el destinatario.").message);
    } finally {
      setDeleteBusy(false);
    }
  };

  const fieldError = (field: string) => formError?.field === field ? formError.message : undefined;
  const generalError = formError && !["name", "channel", "value"].includes(formError.field ?? "") ? formError : null;
  const columns: Column<NotificationRecipient>[] = [
    {
      key: "name",
      header: "Nombre",
      render: (recipient) => <div className="notification-recipients__identity" style={cardCopyStyle}>
        <strong>{recipient.name}</strong>
        <span className="notification-recipients__audit" style={metaStyle}>{auditCopy(recipient)}</span>
      </div>,
    },
    {
      key: "channel",
      header: "Canal",
      render: (recipient) => <Badge tone="neutral"><RecipientChannelIcon channel={recipient.channel} />{CHANNEL_LABELS[recipient.channel]}</Badge>,
    },
    {
      key: "value",
      header: "Valor",
      render: (recipient) => <span className="notification-recipients__value">{recipient.value}</span>,
    },
  ];

  return <section className="notification-recipients" aria-labelledby="notification-recipients-title" style={sectionStyle}>
    <header className="notification-recipients__header" style={headerStyle}>
      <h2 id="notification-recipients-title" style={headingStyle}>Destinatarios de notificaciones</h2>
      <p style={introStyle}>Define quién recibe los avisos globales por WhatsApp y correo electrónico en cada categoría. Solo administradores pueden modificarlos.</p>
    </header>
    <p className="notification-recipients__note" style={noteStyle}>
      <Icon icon={Info} size="sm" />
      <span>Estos destinatarios son independientes de las preferencias internas del panel y de los destinatarios de cada receta.</span>
    </p>
    {loadState === "loading" ? <Card>
      <StateMessage tone="info" role="status" spinner title="Cargando destinatarios" />
    </Card> : null}
    {loadState === "denied" ? <Card>
      <StateMessage tone="warning" role="alert" title="No tienes permiso para configurar los destinatarios" detail="Esta sección es solo para administradores." />
    </Card> : null}
    {loadState === "error" ? <Card>
      <div className="notification-recipients__error" style={stackStyle}>
        <StateMessage tone="danger" role="alert" title="No pudimos cargar los destinatarios" detail="Intenta nuevamente en unos minutos." />
        <div><Button variant="secondary" onClick={() => void load()}>Reintentar</Button></div>
      </div>
    </Card> : null}
    {loadState === "ready" ? categories.map((category) => {
      const label = category.label || category.category;
      const critical = CRITICAL_CATEGORIES.has(category.category);
      const count = category.recipients.length;
      return <Card
        key={category.category}
        className="notification-recipients__category"
        title={label}
        description={CATEGORY_DESCRIPTIONS[category.category]}
        icon={category.category === "emergencies" ? Bell : Users}
        headerAction={<>
          <Badge tone={category.missing ? "warning" : "neutral"}>{category.missing ? "Sin destinatarios" : `${count} ${count === 1 ? "destinatario" : "destinatarios"}`}</Badge>
          <Button variant="secondary" onClick={() => openCreate(category)}><Icon icon={Plus} size="sm" />Agregar destinatario</Button>
        </>}
      >
        {category.recipients.length === 0
          ? critical
            ? <StateMessage tone="warning" role="alert" title="Categoría crítica sin destinatarios" detail="No hay destinatarios configurados para esta categoría. La atención de emergencias no se bloquea, pero el equipo no recibirá este aviso." />
            : <StateMessage tone="warning" role="status" title="Sin destinatarios configurados" detail="Agrega al menos un destinatario para recibir este aviso." />
          : <DataTable
            columns={columns}
            rows={category.recipients}
            rowKey={(recipient) => String(recipient.id)}
            actions={(recipient) => <div className="notification-recipients__row-actions" style={rowActionsStyle}>
              <Button variant="secondary" onClick={() => openEdit(category, recipient)}>Editar</Button>
              <Button variant="secondary" onClick={() => openDelete(category, recipient)}>Eliminar</Button>
            </div>}
          />}
      </Card>;
    }) : null}

    <Dialog
      open={form !== null}
      onClose={closeForm}
      title={form?.mode === "edit" ? "Editar destinatario" : "Agregar destinatario"}
      description={form ? `Categoría: ${form.category.label || form.category.category}` : undefined}
      icon={Users}
      variant="sheet"
    >
      {form ? <form className="notification-recipients__form" style={formStyle} onSubmit={submitRecipient}>
        {generalError ? <StateMessage tone="danger" role="alert" title="No pudimos guardar el destinatario" detail={generalError.message} /> : null}
        <Input
          label="Nombre"
          value={draft.name}
          disabled={formBusy}
          error={fieldError("name")}
          onChange={(event) => updateDraft({ name: event.target.value })}
        />
        <Select
          label="Canal"
          value={draft.channel}
          disabled={formBusy}
          error={fieldError("channel")}
          options={CHANNEL_OPTIONS}
          onChange={(event) => updateDraft({ channel: event.target.value === "email" ? "email" : "whatsapp" })}
        />
        <Input
          label={draft.channel === "whatsapp" ? "Número de WhatsApp" : "Correo electrónico"}
          type={draft.channel === "whatsapp" ? "tel" : "email"}
          placeholder={draft.channel === "whatsapp" ? "+56 9 1234 5678" : "nombre@dominio.cl"}
          value={draft.value}
          disabled={formBusy}
          error={fieldError("value")}
          onChange={(event) => updateDraft({ value: event.target.value })}
        />
        <div className="notification-recipients__actions" style={actionsStyle}>
          <Button type="submit" disabled={formBusy}>{formBusy ? "Guardando…" : form.mode === "edit" ? "Guardar cambios" : "Agregar destinatario"}</Button>
          <Button type="button" variant="secondary" disabled={formBusy} onClick={closeForm}>Cancelar</Button>
        </div>
      </form> : null}
    </Dialog>

    <Dialog
      open={deleteTarget !== null}
      onClose={closeDelete}
      title="Eliminar destinatario"
      description={deleteTarget ? `Categoría: ${deleteTarget.category.label || deleteTarget.category.category}` : undefined}
      icon={Users}
      variant="sheet"
    >
      {deleteTarget ? <>
        <p className="notification-recipients__confirm" style={confirmStyle}>
          ¿Eliminar a <strong>{deleteTarget.recipient.name}</strong> ({CHANNEL_LABELS[deleteTarget.recipient.channel]} · {deleteTarget.recipient.value}) de {deleteTarget.category.label || deleteTarget.category.category}? Esta acción no se puede deshacer.
        </p>
        {deleteError ? <StateMessage tone="danger" role="alert" title="No pudimos eliminar el destinatario" detail={deleteError} /> : null}
        <div className="notification-recipients__actions" style={actionsStyle}>
          <Button variant="danger" disabled={deleteBusy} onClick={() => void confirmDelete()}>{deleteBusy ? "Eliminando…" : "Eliminar destinatario"}</Button>
          <Button variant="secondary" disabled={deleteBusy} onClick={closeDelete}>Cancelar</Button>
        </div>
      </> : null}
    </Dialog>
  </section>;
}
