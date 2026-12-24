import { useCallback, useEffect, useMemo, useState } from 'react';
import { CalendarCheck, CalendarClock, CalendarDays, CalendarX, Eye, FileText, Info, Mail, MessageCircle, Plus, RefreshCw, Send, Star, Timer, Trash2, UserX, Users, Wrench } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { ApiError, createAutomationInstallation, deleteAutomationInstallation, disableAutomationInstallation, enableAutomationInstallation, getAutomationInstallationImpact, getAutomationInstallationPreview, listAuthorizedTestRecipients, listAutomationInstallations, listAutomationRecipes, listMetaTemplates, listNotificationOperations, listNotificationRecipients, registerLocalMetaTemplate, retryNotificationOperation, saveAuthorizedTestRecipients, sendTestNotification, syncMetaTemplates, updateAutomationInstallation } from '../../api';
import { useAsyncData } from '../../hooks/useAsyncData';
import type { AutomationInstallation, AutomationPreviewDestination, AutomationPreviewResponse, AutomationRecipe, AutomationRecipeParameter, AutomationSendModality, AutomationInstallationsResponse, AutomationRecipesResponse, AuthorizedRecipientsResponse, AuthorizedTestRecipient, MetaTemplateEntry, MetaTemplatesResponse, NotificationOperation, NotificationOperationGroup, NotificationOperationResponse, NotificationOperationsResponse, NotificationRecipientCategory, NotificationRecipientsResponse, RegisterLocalMetaTemplateResponse, SendTestNotificationRequest } from '../../types';
import { Badge } from '../primitives/Badge';
import { Button } from '../primitives/Button';
import { useToast } from '../primitives/Toast';
import { Dialog } from '../primitives/Dialog';
import { Icon } from '../primitives/Icon';
import { Input } from '../primitives/Input';
import { SearchInput } from '../primitives/SearchInput';
import { Select } from '../primitives/Select';
import { Skeleton } from '../primitives/Skeleton';
import { Tabs } from '../primitives/Tabs';
import { Textarea } from '../primitives/Textarea';
import { DataTable, type Column } from '../shared/DataTable';
import { EmptyState } from '../shared/EmptyState';
import { PageFrame } from '../shared/PageFrame';
import { StateMessage } from '../shared/StateMessage';
import './AutomationRecipesPage.css';

export interface AutomationRecipesPageProps {
  loadRecipes?: () => Promise<AutomationRecipesResponse>;
  loadInstallations?: () => Promise<AutomationInstallationsResponse>;
  loadMetaTemplates?: () => Promise<MetaTemplatesResponse>;
  syncMetaTemplates?: () => Promise<MetaTemplatesResponse>;
  registerLocalTemplate?: (name: string) => Promise<RegisterLocalMetaTemplateResponse>;
  loadNotificationOperations?: () => Promise<NotificationOperationsResponse>;
  retryNotificationOperation?: (id: number) => Promise<NotificationOperationResponse>;
  sendTestNotification?: (body: SendTestNotificationRequest) => Promise<NotificationOperationResponse>;
  loadAuthorizedRecipients?: () => Promise<AuthorizedRecipientsResponse>;
  saveAuthorizedRecipients?: (recipients: AuthorizedTestRecipient[]) => Promise<AuthorizedRecipientsResponse>;
  loadNotificationRecipients?: () => Promise<NotificationRecipientsResponse>;
  loadAutomationPreview?: (installationId: number) => Promise<AutomationPreviewResponse>;
  initialTab?: string;
}

const categories: Record<string, { label: string; icon: LucideIcon }> = {
  reservas: { label: 'Reservas', icon: CalendarCheck },
  operacion: { label: 'Operación', icon: Wrench },
  postventa: { label: 'Postventa', icon: Star },
  resumenes: { label: 'Resúmenes', icon: CalendarDays },
};

const recipeIcons: Record<string, LucideIcon> = {
  appointment_confirmation: CalendarCheck,
  appointment_cancellation: CalendarX,
  appointment_no_show: UserX,
  case_new_request: FileText,
  appointment_review_request: Star,
  customer_maintenance: Wrench,
  admin_daily_summary: CalendarClock,
  admin_weekly_summary: CalendarDays,
};

const TIMESTAMP_FORMAT = new Intl.DateTimeFormat('es-CL', { dateStyle: 'medium', timeStyle: 'short' });
const STALE_SNAPSHOT_MS = 24 * 60 * 60 * 1000;

function formatTimestamp(value: string | null): string {
  if (!value) return 'Sin sincronizar';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : TIMESTAMP_FORMAT.format(date);
}

function metaCategoryLabel(category: string | null): string {
  if (!category) return '—';
  if (category === 'UTILITY') return 'Utility';
  if (category === 'MARKETING') return 'Marketing';
  return category;
}

function metaStatusBadge(entry: MetaTemplateEntry): { label: string; tone: 'neutral' | 'success' | 'warning' | 'danger' } {
  if (entry.missing) return { label: 'No existe en Meta', tone: 'warning' };
  switch (entry.status) {
    case 'APPROVED': return { label: 'APPROVED', tone: 'success' };
    case 'PENDING': return { label: 'PENDING', tone: 'warning' };
    case 'REJECTED': return { label: 'REJECTED', tone: 'danger' };
    default: return { label: entry.status ?? 'Sin estado', tone: 'neutral' };
  }
}

function consumerLabel(consumer: string | null, recipes: AutomationRecipe[]): string {
  if (!consumer) return 'Sin consumo local';
  if (consumer === 'visit_actions' || consumer === 'emergency' || consumer === 'retired') return consumer;
  return recipes.find((recipe) => recipe.recipe_id === consumer)?.name ?? consumer;
}

function canRegisterLocally(entry: MetaTemplateEntry): boolean {
  return !entry.missing && !entry.extra && entry.status === 'APPROVED' && entry.event !== null && !entry.registry.approved;
}

function TemplateNameCell({ entry }: { entry: MetaTemplateEntry }) {
  return <div className="automation-recipes__template-name-cell">
    <code className="automation-recipes__template-name">{entry.name}</code>
    {entry.extra ? <Badge tone="neutral">Adicional en Meta</Badge> : null}
  </div>;
}

function MetaStatusCell({ entry }: { entry: MetaTemplateEntry }) {
  const status = metaStatusBadge(entry);
  return <div className="automation-recipes__template-status">
    <Badge tone={status.tone}>{status.label}</Badge>
    {entry.rejected_reason ? <span className="automation-recipes__template-muted">{entry.rejected_reason}</span> : null}
  </div>;
}

function RegistryStatusCell({ entry }: { entry: MetaTemplateEntry }) {
  return entry.registry.approved
    ? <Badge tone="success">Registrada</Badge>
    : <Badge tone="neutral">Sin registro local</Badge>;
}

function TemplateVariables({ entry }: { entry: MetaTemplateEntry }) {
  const parameters = entry.parameters ?? [];
  if (parameters.length === 0) return <span className="automation-recipes__template-muted">Sin variables</span>;
  return <ul className="automation-recipes__template-vars" aria-label={`Variables de ${entry.name}`}>
    {parameters.map((parameter, index) => <li className="automation-recipes__template-var" key={`${entry.name}-${parameter}-${index}`}>{`{{${index + 1}}} ${parameter}`}</li>)}
  </ul>;
}

const operationStatusMeta: Record<string, { label: string; tone: 'neutral' | 'success' | 'warning' | 'danger' }> = {
  pending: { label: 'Pendiente', tone: 'neutral' },
  sending: { label: 'Enviando', tone: 'warning' },
  sent: { label: 'Enviada', tone: 'success' },
  retryable: { label: 'Reintentable', tone: 'warning' },
  failed: { label: 'Fallida', tone: 'danger' },
  permanently_failed: { label: 'Fallida definitivamente', tone: 'danger' },
  cancelled: { label: 'Cancelada', tone: 'neutral' },
};
const providerStatusLabels: Record<string, string> = { sending: 'Enviando', sent: 'Enviado', delivered: 'Entregado', read: 'Leído', failed: 'Fallido' };
const attemptStatusLabels: Record<string, string> = { pending: 'Pendiente', sending: 'Enviando', sent: 'Enviado', failed: 'Fallido', delivered: 'Entregado', read: 'Leído' };
const operationChannelLabels: Record<string, string> = { whatsapp: 'WhatsApp', email: 'Email', push: 'Push', panel: 'Panel' };
const SEND_MESSAGE_MAX_LENGTH = 1000;

function operationStatusLabel(status: string): string {
  return operationStatusMeta[status]?.label ?? status;
}

function operationStatusTone(status: string): 'neutral' | 'success' | 'warning' | 'danger' {
  return operationStatusMeta[status]?.tone ?? 'neutral';
}

function attemptStatusLabel(status: string): string {
  return attemptStatusLabels[status] ?? status;
}

function providerStatusLabel(status: string | null): string {
  return status ? providerStatusLabels[status] ?? status : '—';
}

function operationChannelLabel(channel: string): string {
  return operationChannelLabels[channel] ?? channel;
}

/** `test` is the only origin the panel knows by label; other entities show their
 *  source_entity value as-is (S1) instead of inventing a translation. */
function operationOriginLabel(operation: NotificationOperation): string {
  return operation.source_entity === 'test' ? 'Prueba' : operation.source_entity;
}

function isRetryableOperation(operation: NotificationOperation): boolean {
  return operation.action === 'retry';
}

const defaultLoadNotificationOperations = () => listNotificationOperations();

function formatOperationTimestamp(value: string | null): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : TIMESTAMP_FORMAT.format(date);
}

/** The backend answers some refusals with a structured `{code, message}` detail;
 *  apiFetch keeps the raw body in `detail`, so prefer the operator-readable
 *  message when present and fall back to the raw detail (S1/S5 honest detail). */
function honestErrorDetail(error: unknown, fallback: string): string {
  if (!(error instanceof ApiError)) return fallback;
  return error.structuredDetail?.message ?? error.detail;
}

function ProviderStatusCell({ operation }: { operation: NotificationOperation }) {
  return <div className="automation-recipes__template-status">
    <span className="automation-recipes__operation-provider">{providerStatusLabel(operation.provider_status)}</span>
    {operation.provider_error ? <span className="automation-recipes__operation-provider-error">{operation.provider_error}</span> : null}
  </div>;
}

const weekdayOptions = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo'].map((label, index) => ({ value: String(index + 1), label }));
const channelLabel: Record<string, string> = { whatsapp: 'WhatsApp', email: 'Email' };
const channelIcon: Record<string, LucideIcon> = { whatsapp: MessageCircle, email: Mail };
const recipientTypes = new Set(['whatsapp_recipients', 'email_recipients']);
const recipientTypeByChannel: Record<string, string> = { whatsapp: 'whatsapp_recipients', email: 'email_recipients' };
const recipientKeyByChannel: Record<string, string> = { whatsapp: 'recipient_whatsapps', email: 'recipient_emails' };
const activationBlockedReason = 'Agrega al menos un destinatario para poder activar esta automatización.';
const inheritedActivationBlockedReason = 'La categoría global heredada no tiene destinatarios para este canal. Agrega destinatarios en Configuración → Notificaciones.';

type AutomationChannel = 'whatsapp' | 'email';
type RecipientAlternate = { primary: string; alternate: string };
const channelOrder: AutomationChannel[] = ['whatsapp', 'email'];
const hiddenSummaryKeys = new Set(['channels', 'send_modality', 'primary_channel', 'recipient_alternates', 'recipient_source', 'recipient_category', 'email_backup']);

function isChannel(value: unknown): value is AutomationChannel {
  return value === 'whatsapp' || value === 'email';
}

function isAdminRecipe(recipe?: AutomationRecipe): boolean {
  return recipe?.recipient_target === 'admin';
}

function availableRecipeChannels(recipe?: AutomationRecipe): AutomationChannel[] {
  const allowed = recipe?.channel_allowed ?? [];
  return channelOrder.filter((channel) => allowed.includes(channel));
}

function supportsEmailBackup(recipe?: AutomationRecipe): boolean {
  return recipe?.email_backup_allowed === true
    || (recipe?.parameters ?? []).some((parameter) => parameter.type === 'email_backup' || parameter.key === 'email_backup');
}

function recipientParameterKeyForChannel(recipe: AutomationRecipe | undefined, channel: string): string | null {
  const type = recipientTypeByChannel[channel];
  return recipe?.parameters.find((parameter) => parameter.type === type)?.key ?? recipientKeyByChannel[channel] ?? null;
}

type GlobalCategoryChoice = { value: string; label: string };
type RecipeParameterWithChoices = AutomationRecipeParameter & { choices?: Array<string | GlobalCategoryChoice> };

function globalCategoryChoices(recipe?: AutomationRecipe): GlobalCategoryChoice[] {
  const parameter = recipe?.parameters.find((candidate) => candidate.type === 'recipient_category') as RecipeParameterWithChoices | undefined;
  if (!parameter?.choices?.length) return [];
  return parameter.choices.map((choice) => typeof choice === 'string'
    ? { value: choice, label: choice }
    : { value: String(choice.value), label: String(choice.label ?? choice.value) });
}

function supportsGlobalRecipients(recipe?: AutomationRecipe): boolean {
  return isAdminRecipe(recipe)
    && (recipe?.parameters ?? []).some((parameter) => parameter.type === 'recipient_source')
    && globalCategoryChoices(recipe).length > 0;
}

function recipientSourceSelection(recipe: AutomationRecipe, parameters: Record<string, unknown>): { source: 'own' | 'global'; category: string } {
  const source = parameters.recipient_source === 'global' ? 'global' : 'own';
  const savedCategory = typeof parameters.recipient_category === 'string' ? parameters.recipient_category : '';
  const choices = globalCategoryChoices(recipe);
  const category = choices.some((choice) => choice.value === savedCategory) ? savedCategory : choices[0]?.value ?? '';
  return { source, category };
}

function inheritedCategoryFor(installation: AutomationInstallation): string | null {
  if (installation.parameters.recipient_source !== 'global') return null;
  const category = installation.parameters.recipient_category;
  return typeof category === 'string' && category.length > 0 ? category : null;
}

function matchingGlobalRecipients(categories: NotificationRecipientCategory[] | undefined, category: string, channel: string): { label: string; recipients: NotificationRecipientCategory['recipients'] } {
  const entry = categories?.find((candidate) => candidate.category === category);
  return {
    label: entry?.label ?? category,
    recipients: (entry?.recipients ?? []).filter((recipient) => recipient.channel === channel),
  };
}

function installationChannels(installation: AutomationInstallation, recipe?: AutomationRecipe): AutomationChannel[] {
  const rawChannels = installation.parameters.channels;
  if (Array.isArray(rawChannels)) {
    const selected = channelOrder.filter((channel) => rawChannels.some((value) => value === channel));
    if (selected.length > 0) return selected;
  }
  const legacyChannel = installation.parameters.channel;
  if (isChannel(legacyChannel)) return [legacyChannel];
  const available = availableRecipeChannels(recipe);
  return available.length > 0 ? [available[0]] : [];
}

function installationModality(installation: AutomationInstallation, recipe?: AutomationRecipe): AutomationSendModality {
  const saved = installation.send_modality ?? installation.parameters.send_modality;
  if (saved === 'single' || saved === 'simultaneous' || saved === 'fallback') {
    return saved;
  }
  return installationChannels(installation, recipe).length > 1 ? 'simultaneous' : 'single';
}

function installationPrimaryChannel(installation: AutomationInstallation, recipe?: AutomationRecipe): AutomationChannel | null {
  if (installationModality(installation, recipe) !== 'fallback') return null;
  const channels = installationChannels(installation, recipe);
  const saved = installation.primary_channel ?? installation.parameters.primary_channel;
  if (isChannel(saved) && channels.includes(saved)) return saved;
  return channels[0] ?? null;
}

function selectedDialogChannels(recipe: AutomationRecipe, parameters: Record<string, unknown>): AutomationChannel[] {
  const available = availableRecipeChannels(recipe);
  const raw = parameters.channels;
  const selected = Array.isArray(raw)
    ? available.filter((channel) => raw.some((value) => value === channel))
    : [];
  return selected.length > 0 ? selected : available.slice(0, 1);
}

function modalitySummary(installation: AutomationInstallation, recipe?: AutomationRecipe): string {
  const channels = installationChannels(installation, recipe);
  if (!isAdminRecipe(recipe)) {
    const base = `Canal: ${channelLabel[channels[0] ?? ''] ?? channels[0] ?? '—'}`;
    return installation.parameters.email_backup === true ? `${base} · Email de respaldo configurado` : base;
  }
  const modality = installationModality(installation, recipe);
  if (modality === 'fallback' && channels.length > 1) {
    const primary = installationPrimaryChannel(installation, recipe) ?? channels[0];
    const secondary = channels.find((channel) => channel !== primary) ?? channels[0];
    const alternates = Array.isArray(installation.parameters.recipient_alternates) ? installation.parameters.recipient_alternates.length : 0;
    return `Modalidad: respaldo · Principal: ${channelLabel[primary]} · Respaldo: ${channelLabel[secondary]}${alternates > 0 ? ` · Alternativas por persona: ${alternates}` : ''}`;
  }
  if (modality === 'simultaneous' && channels.length > 1) {
    return `Modalidad: envío simultáneo por ${channels.map((channel) => channelLabel[channel]).join(' y ')}`;
  }
  return `Modalidad: canal único (${channelLabel[channels[0] ?? ''] ?? channels[0] ?? '—'})`;
}

function initialParameters(recipe: AutomationRecipe, installation?: AutomationInstallation) {
  const values: Record<string, unknown> = Object.fromEntries(recipe.parameters.map((parameter) => {
    if (parameter.type === 'recipient_source') {
      const saved = installation?.parameters[parameter.key];
      return [parameter.key, saved === 'global' ? 'global' : 'own'];
    }
    if (parameter.type === 'recipient_category') {
      const saved = installation?.parameters[parameter.key];
      const choices = globalCategoryChoices(recipe);
      const firstChoice = choices[0]?.value ?? '';
      return [parameter.key, typeof saved === 'string' && saved ? saved : firstChoice];
    }
    if (recipientTypes.has(parameter.type)) {
      const saved = installation?.parameters[parameter.key];
      const savedValues = Array.isArray(saved) ? saved.map((entry) => String(entry)) : [];
      if (!isAdminRecipe(recipe)) return [parameter.key, []];
      return [parameter.key, savedValues.length > 0 ? savedValues : ['']];
    }
    if (installation && parameter.key in installation.parameters) return [parameter.key, installation.parameters[parameter.key]];
    return [parameter.key, parameter.key === 'channel'
      ? recipe.channel_allowed.includes(String(parameter.default)) ? parameter.default : recipe.channel_allowed[0] ?? ''
      : parameter.default ?? ''];
  }));
  if (isAdminRecipe(recipe)) {
    const available = availableRecipeChannels(recipe);
    const rawChannels = installation?.parameters.channels;
    const legacyChannel = installation?.parameters.channel;
    let channels = Array.isArray(rawChannels)
      ? available.filter((channel) => rawChannels.some((value) => value === channel))
      : isChannel(legacyChannel) && available.includes(legacyChannel)
        ? [legacyChannel]
        : [];
    if (channels.length === 0) channels = available.length > 0 ? [available[0]] : [];
    const savedModality = installation?.send_modality ?? installation?.parameters.send_modality;
    let modality: AutomationSendModality = savedModality === 'single' || savedModality === 'simultaneous' || savedModality === 'fallback'
      ? savedModality
      : channels.length > 1 ? 'simultaneous' : 'single';
    if (modality === 'fallback' && channels.length !== 2) modality = channels.length > 1 ? 'simultaneous' : 'single';
    if (modality === 'single' && channels.length !== 1) modality = 'simultaneous';
    const savedPrimary = installation?.primary_channel ?? installation?.parameters.primary_channel;
    const rawAlternates = installation?.parameters.recipient_alternates;
    values.channels = channels;
    values.send_modality = modality;
    values.primary_channel = isChannel(savedPrimary) && channels.includes(savedPrimary) ? savedPrimary : channels[0] ?? '';
    values.recipient_alternates = Array.isArray(rawAlternates)
      ? rawAlternates.flatMap((entry) => {
        if (typeof entry !== 'object' || entry === null) return [];
        const record = entry as Record<string, unknown>;
        return [{ primary: String(record.primary ?? ''), alternate: String(record.alternate ?? '') }];
      })
      : [];
  } else {
    values.email_backup = installation?.parameters.email_backup === true;
  }
  return values;
}

function configurationPayload(recipe: AutomationRecipe, parameters: Record<string, unknown>) {
  const payload: Record<string, unknown> = {};
  if (isAdminRecipe(recipe)) {
    const channels = selectedDialogChannels(recipe, parameters);
    let modality: AutomationSendModality = parameters.send_modality === 'simultaneous' || parameters.send_modality === 'fallback' || parameters.send_modality === 'single'
      ? parameters.send_modality
      : channels.length > 1 ? 'simultaneous' : 'single';
    if (channels.length < 2 && modality === 'fallback') modality = channels.length > 1 ? 'simultaneous' : 'single';
    if (channels.length === 1 && modality !== 'single') modality = 'single';
    payload.channels = channels;
    payload.send_modality = modality;
    const globalEligible = supportsGlobalRecipients(recipe);
    const sourceSelection = globalEligible ? recipientSourceSelection(recipe, parameters) : { source: 'own' as const, category: '' };
    if (globalEligible) {
      payload.recipient_source = sourceSelection.source;
      if (sourceSelection.source === 'global') payload.recipient_category = sourceSelection.category;
    }
    if (!globalEligible || sourceSelection.source !== 'global') {
      for (const channel of channels) {
        const key = recipientParameterKeyForChannel(recipe, channel);
        if (!key) continue;
        const raw = parameters[key];
        payload[key] = Array.isArray(raw) ? raw.map((entry) => String(entry).trim()).filter(Boolean) : [];
      }
    }
    if (modality === 'fallback') {
      const requestedPrimary = parameters.primary_channel;
      payload.primary_channel = isChannel(requestedPrimary) && channels.includes(requestedPrimary) ? requestedPrimary : channels[0];
      const rawAlternates = parameters.recipient_alternates;
      const alternates = Array.isArray(rawAlternates)
        ? rawAlternates.flatMap((entry) => {
          if (typeof entry !== 'object' || entry === null) return [];
          const record = entry as Record<string, unknown>;
          const primary = String(record.primary ?? '').trim();
          const alternate = String(record.alternate ?? '').trim();
          if (!primary && !alternate) return [];
          return [{ primary, alternate }];
        })
        : [];
      if (alternates.length > 0) payload.recipient_alternates = alternates;
    }
    for (const parameter of recipe.parameters) {
      if (parameter.key === 'channel' || recipientTypes.has(parameter.type) || parameter.type === 'recipient_source' || parameter.type === 'recipient_category') continue;
      if (parameter.key in parameters) payload[parameter.key] = parameters[parameter.key];
    }
    return payload;
  }
  for (const parameter of recipe.parameters) {
    if (parameter.type === 'recipient_source' || parameter.type === 'recipient_category') continue;
    if (recipientTypes.has(parameter.type)) continue;
    if (parameter.type === 'email_backup' || parameter.key === 'email_backup') continue;
    if (parameter.key in parameters) payload[parameter.key] = parameters[parameter.key];
  }
  if (supportsEmailBackup(recipe) && parameters.email_backup === true) {
    payload.email_backup = true;
  }
  return payload;
}

function configuredRecipients(installation: AutomationInstallation, recipe?: AutomationRecipe, requestedChannel?: string): string[] {
  const channel = requestedChannel ?? installationChannels(installation, recipe)[0] ?? String(installation.parameters.channel ?? '');
  const key = recipientParameterKeyForChannel(recipe, channel);
  const raw = key ? installation.parameters[key] : undefined;
  return Array.isArray(raw) ? raw.map((entry) => String(entry).trim()).filter(Boolean) : [];
}

function hasCompleteRecipientConfiguration(installation: AutomationInstallation, recipe?: AutomationRecipe): boolean {
  if (!isAdminRecipe(recipe)) return true;
  const channels = installationChannels(installation, recipe);
  if (channels.length === 0) return false;
  return channels.every((channel) => {
    const key = recipientParameterKeyForChannel(recipe, channel);
    if (!key) return false;
    const raw = installation.parameters[key];
    return Array.isArray(raw) && raw.length > 0 && raw.every((entry) => typeof entry === 'string' && entry.trim().length > 0);
  });
}

function activationBlockedReasonFor(installation: AutomationInstallation, recipe: AutomationRecipe | undefined, categories: NotificationRecipientCategory[] | undefined): string | null {
  if (!isAdminRecipe(recipe)) return null;
  const inheritedCategory = inheritedCategoryFor(installation);
  if (inheritedCategory) {
    const channels = installationChannels(installation, recipe);
    const complete = channels.length > 0 && channels.every((channel) => matchingGlobalRecipients(categories, inheritedCategory, channel).recipients.length > 0);
    return complete ? null : inheritedActivationBlockedReason;
  }
  return hasCompleteRecipientConfiguration(installation, recipe) ? null : activationBlockedReason;
}

function actionErrorDetail(error: unknown, fallback: string): string {
  if (!(error instanceof ApiError)) return fallback;
  if (error.status === 409 && /recipient|destinatario/i.test(error.detail)) {
    return 'La configuración de destinatarios está incompleta. Edita la automatización, agrega al menos un destinatario para el canal y vuelve a activarla.';
  }
  return error.detail;
}

function parameterSummary(parameters: Record<string, unknown>, recipe?: AutomationRecipe) {
  return Object.entries(parameters).flatMap(([key, value]) => {
    const parameter = recipe?.parameters.find((candidate) => candidate.key === key);
    if (parameter && recipientTypes.has(parameter.type)) return [];
    if (hiddenSummaryKeys.has(key)) return [];
    if (key === 'channel' && isAdminRecipe(recipe)) return [];
    const label = parameter?.label ?? key;
    const display = key === 'channel' ? channelLabel[String(value)] ?? String(value)
      : key === 'weekday' ? weekdayOptions.find((option) => option.value === String(value))?.label ?? String(value)
        : String(value);
    return [`${label}: ${display}`];
  }).join(' · ');
}

function RecipientTarget({ installation, recipe, globalCategories, globalCategoriesReady }: { installation: AutomationInstallation; recipe?: AutomationRecipe; globalCategories?: NotificationRecipientCategory[]; globalCategoriesReady?: boolean }) {
  if (!isAdminRecipe(recipe)) {
    return <div className="automation-recipes__va-a">
      <span className="automation-recipes__va-a-label">Va a</span>
      <span className="automation-recipes__va-a-customer">el cliente</span>
      <span className="automation-recipes__modality-summary">{modalitySummary(installation, recipe)}</span>
    </div>;
  }
  const inheritedCategory = inheritedCategoryFor(installation);
  const channels = installationChannels(installation, recipe);
  const modality = installationModality(installation, recipe);
  const primary = installationPrimaryChannel(installation, recipe);
  const inheritedLabel = inheritedCategory
    ? globalCategories?.find((candidate) => candidate.category === inheritedCategory)?.label
      ?? globalCategoryChoices(recipe).find((choice) => choice.value === inheritedCategory)?.label
      ?? inheritedCategory
    : null;
  return <div className="automation-recipes__va-a">
    <span className="automation-recipes__va-a-label">Va a</span>
    {inheritedCategory ? <span className="automation-recipes__inherited-category">Categoría global: {inheritedLabel}</span> : null}
    <span className="automation-recipes__modality-summary">{modalitySummary(installation, recipe)}</span>
    <div className="automation-recipes__destinations">
      {channels.map((channel) => {
        const roleLabel = modality === 'fallback' ? (channel === primary ? 'Principal' : 'Respaldo') : null;
        const recipients = inheritedCategory
          ? matchingGlobalRecipients(globalCategories, inheritedCategory, channel).recipients
          : configuredRecipients(installation, recipe, channel).map((value) => ({ channel, id: value, value }));
        const loading = Boolean(inheritedCategory) && globalCategoriesReady === false;
        const emptyLabel = inheritedCategory ? 'Sin destinatarios en esta categoría' : 'Sin destinatarios configurados';
        return <div className="automation-recipes__destination" key={channel}>
          <span className="automation-recipes__destination-channel">
            <Icon icon={channelIcon[channel] ?? MessageCircle} size="sm" />
            {channelLabel[channel]}{roleLabel ? ` · ${roleLabel}` : ''}
          </span>
          {loading
            ? <span className="automation-recipes__recipients-help">Cargando destinatarios globales…</span>
            : recipients.length > 0
              ? <ul className="automation-recipes__va-a-list">{recipients.map((recipient) => <li className="automation-recipes__recipient-chip" key={`${recipient.channel}-${recipient.id}-${recipient.value}`}>{recipient.value}</li>)}</ul>
              : <Badge tone="warning">{emptyLabel}</Badge>}
        </div>;
      })}
    </div>
  </div>;
}

function RecipientsEditor({ parameter, channel, values, disabled, onChange, help }: { parameter: AutomationRecipeParameter; channel: AutomationChannel; values: string[]; disabled: boolean; onChange: (values: string[]) => void; help?: string }) {
  const isWhatsapp = channel === 'whatsapp';
  const singular = isWhatsapp ? 'teléfono' : 'correo';
  const singularCapitalized = isWhatsapp ? 'Teléfono' : 'Correo';
  return <fieldset className="automation-recipes__recipients">
    <legend className="automation-recipes__recipients-legend">{parameter.label}</legend>
    <p className="automation-recipes__recipients-help">{help ?? (isWhatsapp ? 'Estos números recibirán la automatización por WhatsApp.' : 'Estos correos recibirán la automatización por email.')}</p>
    {values.length === 0
      ? <p className="automation-recipes__recipients-empty">Aún no agregas destinatarios.</p>
      : <div className="automation-recipes__recipient-rows">{values.map((value, index) => <div className="automation-recipes__recipient-row" key={index}>
        <Input label={`${singularCapitalized} ${index + 1}`} type={isWhatsapp ? 'tel' : 'email'} value={value} placeholder={isWhatsapp ? '+56 9 1234 5678' : 'nombre@dominio.cl'} disabled={disabled} onChange={(event) => onChange(values.map((entry, entryIndex) => entryIndex === index ? event.target.value : entry))} />
        <Button variant="secondary" aria-label={`Quitar ${singular} ${index + 1}`} disabled={disabled} onClick={() => onChange(values.filter((_, entryIndex) => entryIndex !== index))}>Quitar</Button>
      </div>)}</div>}
    <Button variant="secondary" disabled={disabled} onClick={() => onChange([...values, ''])}><Icon icon={Plus} size="sm" />{isWhatsapp ? 'Agregar teléfono' : 'Agregar correo'}</Button>
  </fieldset>;
}

function AlternatesEditor({ primaryChannel, secondaryChannel, values, disabled, onChange }: { primaryChannel: AutomationChannel; secondaryChannel: AutomationChannel; values: RecipientAlternate[]; disabled: boolean; onChange: (values: RecipientAlternate[]) => void }) {
  const primaryIsWhatsapp = primaryChannel === 'whatsapp';
  const secondaryIsWhatsapp = secondaryChannel === 'whatsapp';
  return <fieldset className="automation-recipes__recipients automation-recipes__alternates">
    <legend className="automation-recipes__recipients-legend">Alternativas por persona</legend>
    <p className="automation-recipes__recipients-help">Asocia explícitamente un contacto de {channelLabel[primaryChannel]} con un contacto alternativo de {channelLabel[secondaryChannel]}. Se prioriza la alternativa de la misma persona y, si no existe, se usa la lista de respaldo.</p>
    {values.length === 0
      ? <p className="automation-recipes__recipients-empty">Sin alternativas por persona configuradas.</p>
      : <div className="automation-recipes__recipient-rows">{values.map((entry, index) => <div className="automation-recipes__alternate-row" key={index}>
        <Input label={`Contacto principal ${index + 1}`} type={primaryIsWhatsapp ? 'tel' : 'email'} value={entry.primary} placeholder={primaryIsWhatsapp ? '+56 9 1234 5678' : 'nombre@dominio.cl'} disabled={disabled} onChange={(event) => onChange(values.map((item, itemIndex) => itemIndex === index ? { ...item, primary: event.target.value } : item))} />
        <Input label={`Contacto alternativo ${index + 1}`} type={secondaryIsWhatsapp ? 'tel' : 'email'} value={entry.alternate} placeholder={secondaryIsWhatsapp ? '+56 9 1234 5678' : 'nombre@dominio.cl'} disabled={disabled} onChange={(event) => onChange(values.map((item, itemIndex) => itemIndex === index ? { ...item, alternate: event.target.value } : item))} />
        <Button variant="secondary" aria-label={`Quitar alternativa ${index + 1}`} disabled={disabled} onClick={() => onChange(values.filter((_, itemIndex) => itemIndex !== index))}>Quitar</Button>
      </div>)}</div>}
    <Button variant="secondary" disabled={disabled} onClick={() => onChange([...values, { primary: '', alternate: '' }])}><Icon icon={Plus} size="sm" />Agregar alternativa</Button>
  </fieldset>;
}

const previewRoleLabels: Record<AutomationPreviewDestination['role'], string> = {
  channel: 'Canal',
  primary: 'Canal principal',
  secondary: 'Canal de respaldo',
  backup: 'Respaldo por email',
};
const previewReasonLabels: Record<string, string> = {
  missing_recipient: 'Sin destinatario configurado',
  inherited_category_empty: 'Categoría global sin destinatarios',
  already_emitted: 'Ya emitido',
  cooldown: 'En periodo de espera',
};

function previewDestinationWarning(destination: AutomationPreviewDestination): string {
  const label = channelLabel[destination.channel] ?? destination.channel;
  return destination.empty_reason === 'inherited_category_empty'
    ? `La categoría global heredada no tiene destinatarios para ${label}.`
    : `Sin destinatarios configurados para ${label}.`;
}

function previewOutcomeLabel(outcome: string): string {
  return outcome === 'enqueue' ? 'Se enviaría' : 'Se omite';
}

function previewReasonLabel(reason: string | null): string {
  if (!reason) return '—';
  return previewReasonLabels[reason] ?? reason;
}

function previewDestinationCopy(destination: AutomationPreviewDestination): string {
  if (!destination.dynamic) return '';
  if (destination.role === 'backup') return 'Correo registrado del cliente, solo si falla WhatsApp.';
  return 'Destinatario: el cliente.';
}

type EventDeliverySummary = { eventId: number; total: number; sent: number; label: string; tone: 'neutral' | 'success' | 'warning' | 'danger'; failures: string | null };
type OperationGroupFailureDetail = NotificationOperationGroup['failures'][number] & {
  status?: string;
  provider_status?: string | null;
  recovered?: boolean;
  recovery?: { operation_id: number; channel: string; recipient: string } | null;
};
type OperationDeliveryGroup = Omit<NotificationOperationGroup, 'failures'> & {
  recovered?: number;
  failures: OperationGroupFailureDetail[];
};

function eventDeliverySummary(operation: NotificationOperation, groups: NotificationOperationGroup[]): EventDeliverySummary | null {
  const group = groups.find((candidate) => candidate.operation_ids.includes(operation.id)) as OperationDeliveryGroup | undefined;
  if (!group || group.operation_ids.length <= 1) return null;
  const { sent, failed, total } = group;
  const recovered = group.recovered ?? group.failures.filter((failure) => failure.recovered).length;
  let label: string;
  let tone: EventDeliverySummary['tone'];
  if (sent > 0 && failed > 0) {
    if (recovered > 0 && recovered >= failed) {
      label = `Entrega parcial · recuperada por respaldo (${sent}/${total} enviados)`;
    } else if (recovered > 0) {
      label = `Entrega parcial (${sent}/${total} enviados · ${recovered} ${recovered === 1 ? 'recuperada' : 'recuperadas'} por respaldo)`;
    } else {
      label = `Entrega parcial (${sent}/${total} enviados)`;
    }
    tone = 'warning';
  } else if (failed > 0) {
    label = recovered > 0
      ? `Con fallos (${failed}/${total} · ${recovered} ${recovered === 1 ? 'recuperada' : 'recuperadas'} por respaldo)`
      : `Con fallos (${failed}/${total})`;
    tone = 'danger';
  } else if (sent === total) {
    label = `Entrega completa (${sent}/${total})`;
    tone = 'success';
  } else {
    label = `En curso (${sent}/${total} enviados)`;
    tone = 'neutral';
  }
  const failures = group.failures.length > 0
    ? group.failures
      .map((failure) => {
        const detail = `${operationChannelLabel(failure.channel)} ${failure.recipient}: ${failure.error ?? 'sin detalle'}`;
        const recovery = failure.recovery;
        if (failure.recovered && recovery) {
          return `${detail} (recuperada por respaldo: ${operationChannelLabel(recovery.channel)} ${recovery.recipient})`;
        }
        return `${detail} (sin recuperación)`;
      })
      .join(' · ')
    : null;
  return { eventId: group.event_id, total, sent, label, tone, failures };
}

/** Spanish counts read wrong at one: "1 operaciones" is a defect, not a style choice. */
function countLabel(count: number, singular: string, plural: string): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

function cancelSentence(cancelled: number, inFlight: number): string {
  return `Se cancelarán ${countLabel(cancelled, 'operación pendiente o reintentable', 'operaciones pendientes o reintentables')}. ${countLabel(inFlight, 'envío en curso podría completarse', 'envíos en curso podrían completarse')}.`;
}

function cancelledToast(cancelled: number, inFlight: number): string {
  return `Se cancelaron ${countLabel(cancelled, 'operación', 'operaciones')}; ${countLabel(inFlight, 'envío en curso podría completarse', 'envíos en curso podrían completarse')}.`;
}

export function AutomationRecipesPage({
  loadRecipes: fetchRecipes = listAutomationRecipes,
  loadInstallations: fetchInstallations = listAutomationInstallations,
  loadMetaTemplates: fetchMetaTemplates = listMetaTemplates,
  syncMetaTemplates: requestMetaTemplatesSync = syncMetaTemplates,
  registerLocalTemplate: requestRegisterLocalTemplate = registerLocalMetaTemplate,
  loadNotificationOperations: fetchNotificationOperations = defaultLoadNotificationOperations,
  retryNotificationOperation: requestRetryOperation = retryNotificationOperation,
  sendTestNotification: requestSendTest = sendTestNotification,
  loadAuthorizedRecipients: fetchAuthorizedRecipients = listAuthorizedTestRecipients,
  saveAuthorizedRecipients: requestSaveAuthorizedRecipients = saveAuthorizedTestRecipients,
  loadNotificationRecipients: fetchGlobalRecipients = listNotificationRecipients,
  loadAutomationPreview: fetchAutomationPreview = getAutomationInstallationPreview,
  initialTab = 'catalog',
}: AutomationRecipesPageProps) {
  const toast = useToast();
  const [refresh, setRefresh] = useState(0);
  const [activeTab, setActiveTab] = useState(initialTab);
  const [selectedCategory, setSelectedCategory] = useState('all');
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<{ recipe: AutomationRecipe; installation?: AutomationInstallation } | null>(null);
  const [confirmRemove, setConfirmRemove] = useState<AutomationInstallation | null>(null);
  const [confirmDisable, setConfirmDisable] = useState<AutomationInstallation | null>(null);
  const [impact, setImpact] = useState<{ cancelled: number; in_flight: number } | null>(null);
  const [parameters, setParameters] = useState<Record<string, unknown>>({});
  const [pending, setPending] = useState<string | number | null>(null);
  const [actionError, setActionError] = useState('');
  const [metaOverride, setMetaOverride] = useState<MetaTemplatesResponse | null>(null);
  const [syncingTemplates, setSyncingTemplates] = useState(false);
  const [syncTemplatesError, setSyncTemplatesError] = useState('');
  const [registeringTemplate, setRegisteringTemplate] = useState<string | null>(null);
  const [registerTemplateErrors, setRegisterTemplateErrors] = useState<Record<string, string>>({});
  const [operationsRefresh, setOperationsRefresh] = useState(0);
  const [operationsDenied, setOperationsDenied] = useState(false);
  const [retryingOperationId, setRetryingOperationId] = useState<number | null>(null);
  const [retryOperationErrors, setRetryOperationErrors] = useState<Record<number, string>>({});
  const [attemptsOperation, setAttemptsOperation] = useState<NotificationOperation | null>(null);
  const [sendDialogOpen, setSendDialogOpen] = useState(false);
  const [sendChannel, setSendChannel] = useState<'whatsapp' | 'email'>('whatsapp');
  const [sendRecipient, setSendRecipient] = useState('');
  const [sendMessage, setSendMessage] = useState('');
  const [sendingTest, setSendingTest] = useState(false);
  const [sendTestError, setSendTestError] = useState('');
  const [authorizedDialogOpen, setAuthorizedDialogOpen] = useState(false);
  const [authorizedDraft, setAuthorizedDraft] = useState<AuthorizedTestRecipient[]>([]);
  const [authorizedError, setAuthorizedError] = useState('');
  const [savingAuthorized, setSavingAuthorized] = useState(false);
  const [previewInstallation, setPreviewInstallation] = useState<AutomationInstallation | null>(null);
  const [previewData, setPreviewData] = useState<AutomationPreviewResponse | null>(null);
  const [previewState, setPreviewState] = useState<'idle' | 'loading' | 'ready' | 'error' | 'denied'>('idle');
  const [previewError, setPreviewError] = useState('');
  const loadRecipes = useCallback(() => fetchRecipes(), [fetchRecipes]);
  const loadInstallations = useCallback(() => fetchInstallations(), [fetchInstallations]);
  const loadMetaTemplates = useCallback(() => fetchMetaTemplates(), [fetchMetaTemplates]);
  const loadOperations = useCallback(() => fetchNotificationOperations(), [fetchNotificationOperations]);
  const loadAuthorized = useCallback(() => fetchAuthorizedRecipients(), [fetchAuthorizedRecipients]);
  const recipes = useAsyncData(loadRecipes);
  const installations = useAsyncData(loadInstallations, true, refresh);
  const metaTemplates = useAsyncData(loadMetaTemplates);
  const notificationOperations = useAsyncData(loadOperations, true, operationsRefresh, { keepData: true });
  const authorizedRecipients = useAsyncData(loadAuthorized, activeTab === 'operations');
  const needsGlobalRecipients = (selected !== null && supportsGlobalRecipients(selected.recipe))
    || (installations.data?.installations ?? []).some((item) => inheritedCategoryFor(item) !== null);
  const loadGlobalRecipients = useCallback(() => fetchGlobalRecipients(), [fetchGlobalRecipients]);
  const globalRecipients = useAsyncData(loadGlobalRecipients, needsGlobalRecipients);
  const globalCategories = globalRecipients.data?.categories ?? [];
  const globalCategoriesReady = globalRecipients.state === 'ready' || globalRecipients.state === 'error' || globalRecipients.state === 'denied';
  const operationsState = operationsDenied ? 'denied' : notificationOperations.state;
  const operationList = notificationOperations.data?.operations ?? [];
  const operationGroups = notificationOperations.data?.groups ?? [];
  const authorizedState = authorizedRecipients.state;
  const authorizedData = authorizedRecipients.data;
  const authorizedList = authorizedData?.recipients ?? [];
  const filteredSendRecipients = authorizedList.filter((entry) => entry.channel === sendChannel);
  const selectedSendRecipient = filteredSendRecipients.some((entry) => entry.recipient === sendRecipient) ? sendRecipient : '';
  useEffect(() => {
    if (!authorizedDialogOpen || authorizedState !== 'ready') return;
    setAuthorizedDraft((authorizedData?.recipients ?? []).map((entry) => ({ ...entry })));
  }, [authorizedDialogOpen, authorizedState, authorizedData]);
  const recipeList = recipes.data?.recipes ?? [];
  const installationList = installations.data?.installations ?? [];
  const metaTemplatesData = metaOverride ?? metaTemplates.data;
  const templateList = metaTemplatesData?.templates ?? [];
  const templatesLastSyncedAt = metaTemplatesData?.last_synced_at ?? null;
  const templatesFirstSyncPending = metaTemplates.state === 'ready' && templatesLastSyncedAt === null;
  const templatesSnapshotStale = templatesLastSyncedAt !== null && Date.now() - new Date(templatesLastSyncedAt).getTime() > STALE_SNAPSHOT_MS;
  const missingTemplateNames = templatesFirstSyncPending ? [] : templateList.filter((entry) => entry.missing).map((entry) => entry.name);
  const installedByRecipe = new Map(installationList.map((item) => [item.recipe_id, item]));
  const categoryOptions = useMemo(() => [...new Set(recipeList.map((recipe) => recipe.category))].map((slug) => ({ value: slug, label: categories[slug]?.label ?? slug })), [recipeList]);
  const filteredRecipes = recipeList.filter((recipe) => {
    const query = search.trim().toLocaleLowerCase();
    return (selectedCategory === 'all' || recipe.category === selectedCategory)
      && (!query || `${recipe.name} ${recipe.description} ${recipe.category}`.toLocaleLowerCase().includes(query));
  });
  const run = async (key: string | number, action: () => Promise<unknown>, successMessage: string) => {
    setPending(key); setActionError('');
    try { await action(); setSelected(null); setRefresh((value) => value + 1); toast.show(successMessage); }
    catch (error) { setActionError(actionErrorDetail(error, 'No pudimos guardar los cambios.')); }
    finally { setPending(null); }
  };
  const stateBlock = (state: string, retry: () => void, label: string) => state === 'loading'
    ? <div className="automation-recipes__loading" role="status" aria-label={`Cargando ${label}`}><Skeleton height="3rem" /><Skeleton height="3rem" /></div>
    : state === 'denied' ? <StateMessage tone="warning" role="alert" title="No tienes permiso para ver estas automatizaciones" />
      : state === 'error' ? <div className="automation-recipes__load-error"><StateMessage tone="danger" role="alert" title={`No pudimos cargar ${label}`} /><Button variant="secondary" onClick={retry}>Reintentar</Button></div> : null;
  const openConfiguration = (recipe: AutomationRecipe, installation?: AutomationInstallation) => {
    setSelected({ recipe, installation });
    setParameters(initialParameters(recipe, installation));
    setActionError('');
  };
  const loadPreview = async (installation: AutomationInstallation) => {
    setPreviewState('loading');
    setPreviewError('');
    try {
      const result = await fetchAutomationPreview(installation.id);
      setPreviewData(result);
      setPreviewState('ready');
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        setPreviewState('denied');
        return;
      }
      setPreviewError(honestErrorDetail(error, 'No pudimos cargar la vista previa.'));
      setPreviewState('error');
    }
  };
  const openPreview = (installation: AutomationInstallation) => {
    setPreviewInstallation(installation);
    setPreviewData(null);
    void loadPreview(installation);
  };
  const closePreview = () => {
    setPreviewInstallation(null);
    setPreviewData(null);
    setPreviewState('idle');
    setPreviewError('');
  };
  const submitConfiguration = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selected) return;
    const { recipe, installation } = selected;
    const payload = configurationPayload(recipe, parameters);
    void run(installation?.id ?? recipe.recipe_id, () => installation
      ? updateAutomationInstallation(installation.id, payload)
      : createAutomationInstallation(recipe.recipe_id, payload), installation ? 'Automatización actualizada.' : 'Automatización configurada.');
  };
  const recipeName = (installation: AutomationInstallation) => recipeList.find((recipe) => recipe.recipe_id === installation.recipe_id)?.name ?? installation.recipe_id;
  const openImpactDialog = async (installation: AutomationInstallation, action: 'remove' | 'disable') => {
    setPending(installation.id); setActionError('');
    try {
      const preview = await getAutomationInstallationImpact(installation.id);
      setImpact(preview);
      if (action === 'remove') setConfirmRemove(installation);
      else setConfirmDisable(installation);
    } catch (error) { setActionError(error instanceof ApiError ? error.detail : 'No pudimos calcular el impacto.'); }
    finally { setPending(null); }
  };
  const feedback = (label: string, result: { cancelled: number; in_flight: number }) =>
    `${label} ${cancelledToast(result.cancelled, result.in_flight)}`;
  const removeInstallation = async (installation: AutomationInstallation) => {
    setPending(installation.id); setActionError('');
    try { const result = await deleteAutomationInstallation(installation.id); setConfirmRemove(null); setImpact(null); setRefresh((value) => value + 1); toast.show(feedback('Automatización quitada.', result)); }
    catch (error) { setActionError(error instanceof ApiError ? error.detail : 'No pudimos quitar la automatización.'); }
    finally { setPending(null); }
  };
  const disableInstallation = async (installation: AutomationInstallation) => {
    setPending(installation.id); setActionError('');
    try { const result = await disableAutomationInstallation(installation.id); setConfirmDisable(null); setImpact(null); setRefresh((value) => value + 1); toast.show(feedback('Automatización desactivada.', result)); }
    catch (error) { setActionError(error instanceof ApiError ? error.detail : 'No pudimos desactivar la automatización.'); }
    finally { setPending(null); }
  };
  const showEmptyInstallBanner = installations.state === 'ready' && installationList.length === 0;
  const syncTemplatesState = async () => {
    if (syncingTemplates) return;
    setSyncingTemplates(true); setSyncTemplatesError('');
    try {
      const next = await requestMetaTemplatesSync();
      setMetaOverride(next);
      toast.show('Estado de plantillas actualizado.');
    } catch (error) {
      setSyncTemplatesError(error instanceof ApiError ? error.detail : 'No pudimos actualizar el estado de las plantillas.');
    } finally { setSyncingTemplates(false); }
  };
  const registerTemplateLocally = async (entry: MetaTemplateEntry) => {
    if (registeringTemplate !== null) return;
    setRegisteringTemplate(entry.name);
    setRegisterTemplateErrors((current) => { const next = { ...current }; delete next[entry.name]; return next; });
    try {
      const result = await requestRegisterLocalTemplate(entry.name);
      const current = metaTemplatesData;
      if (current) {
        setMetaOverride({
          ...current,
          templates: current.templates.map((template) => template.name === entry.name
            ? { ...template, registry: { present: true, approved: result.template.approved, version: result.template.version, id: result.template.id } }
            : template),
        });
      }
      toast.show('Plantilla registrada localmente.');
    } catch (error) {
      setRegisterTemplateErrors((current) => ({ ...current, [entry.name]: error instanceof ApiError ? error.detail : 'No pudimos registrar la plantilla localmente.' }));
    } finally { setRegisteringTemplate(null); }
  };
  const templateAction = (entry: MetaTemplateEntry) => <div className="automation-recipes__template-actions">
    {canRegisterLocally(entry) ? <Button variant="secondary" disabled={registeringTemplate !== null} onClick={() => void registerTemplateLocally(entry)}>{registeringTemplate === entry.name ? 'Registrando…' : 'Registrar local'}</Button> : null}
    {registerTemplateErrors[entry.name] ? <p role="alert" className="automation-recipes__template-action-error">{registerTemplateErrors[entry.name]}</p> : null}
  </div>;
  const templateColumns: Column<MetaTemplateEntry>[] = [
    { key: 'name', header: 'Nombre en Meta', render: (entry) => <TemplateNameCell entry={entry} /> },
    { key: 'category', header: 'Categoría', render: (entry) => entry.category ? <Badge tone="neutral">{metaCategoryLabel(entry.category)}</Badge> : <span className="automation-recipes__template-muted">—</span> },
    { key: 'language', header: 'Idioma', render: (entry) => <span className="automation-recipes__template-mono">{entry.language ?? '—'}</span> },
    { key: 'status', header: 'Estado en Meta', render: (entry) => <MetaStatusCell entry={entry} /> },
    { key: 'variables', header: 'Variables', render: (entry) => <TemplateVariables entry={entry} /> },
    { key: 'consumer', header: 'Receta / consumidor', render: (entry) => consumerLabel(entry.consumer, recipeList) },
    { key: 'registry', header: 'Registro local', render: (entry) => <RegistryStatusCell entry={entry} /> },
    { key: 'synced', header: 'Última sincronización', render: (entry) => entry.last_synced_at ? <time dateTime={entry.last_synced_at}>{formatTimestamp(entry.last_synced_at)}</time> : <span className="automation-recipes__template-muted">Sin sincronizar</span> },
  ];
  const openSendTestDialog = () => {
    setSendChannel('whatsapp');
    setSendRecipient('');
    setSendMessage('');
    setSendTestError('');
    setSendDialogOpen(true);
  };
  const openAuthorizedDialog = () => {
    setAuthorizedError('');
    setAuthorizedDialogOpen(true);
  };
  const openAuthorizedDialogFromSend = () => {
    setSendDialogOpen(false);
    openAuthorizedDialog();
  };
  const updateAuthorizedDraft = (index: number, patch: Partial<AuthorizedTestRecipient>) => {
    setAuthorizedDraft((current) => current.map((entry, entryIndex) => entryIndex === index ? { ...entry, ...patch } : entry));
  };
  const submitAuthorizedRecipients = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (savingAuthorized) return;
    setSavingAuthorized(true);
    setAuthorizedError('');
    try {
      const result = await requestSaveAuthorizedRecipients(authorizedDraft);
      authorizedRecipients.mutate(result);
      setAuthorizedDialogOpen(false);
      toast.show('Destinatarios autorizados guardados.');
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        setAuthorizedDialogOpen(false);
        setOperationsDenied(true);
        return;
      }
      setAuthorizedError(honestErrorDetail(error, 'No pudimos guardar los destinatarios autorizados.'));
    } finally {
      setSavingAuthorized(false);
    }
  };
  const changeSendChannel = (value: string) => {
    const nextChannel: 'whatsapp' | 'email' = value === 'email' ? 'email' : 'whatsapp';
    setSendChannel(nextChannel);
    if (!authorizedList.some((entry) => entry.channel === nextChannel && entry.recipient === sendRecipient)) {
      setSendRecipient('');
    }
  };
  const submitTestNotification = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (sendingTest || sendMessage.trim().length === 0 || !selectedSendRecipient) return;
    setSendingTest(true);
    setSendTestError('');
    try {
      const result = await requestSendTest({ channel: sendChannel, recipient: selectedSendRecipient, message: sendMessage.trim() });
      setSendDialogOpen(false);
      setOperationsRefresh((value) => value + 1);
      const operation = result.operation;
      if (operation.status === 'sent') {
        toast.show('Envío de prueba enviado.');
      } else {
        const detail = operation.error ?? operation.provider_error ?? 'sin detalle del proveedor';
        toast.show(`El envío de prueba no se completó (${operationStatusLabel(operation.status)}): ${detail}`, 'danger');
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        setSendDialogOpen(false);
        setOperationsDenied(true);
        return;
      }
      setSendTestError(honestErrorDetail(error, 'No pudimos enviar la prueba.'));
    } finally {
      setSendingTest(false);
    }
  };
  const retryOperation = async (operation: NotificationOperation) => {
    if (retryingOperationId !== null) return;
    setRetryingOperationId(operation.id);
    setRetryOperationErrors((current) => { const next = { ...current }; delete next[operation.id]; return next; });
    try {
      await requestRetryOperation(operation.id);
      toast.show('Reintento solicitado.');
      setOperationsRefresh((value) => value + 1);
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        setOperationsDenied(true);
        return;
      }
      setRetryOperationErrors((current) => ({ ...current, [operation.id]: honestErrorDetail(error, 'No pudimos reintentar el envío.') }));
    } finally {
      setRetryingOperationId(null);
    }
  };
  const operationActions = (operation: NotificationOperation) => <div className="automation-recipes__operation-actions">
    <Button variant="secondary" onClick={() => setAttemptsOperation(operation)}>Ver intentos</Button>
    {isRetryableOperation(operation) ? <Button variant="secondary" disabled={retryingOperationId !== null} onClick={() => void retryOperation(operation)}>{retryingOperationId === operation.id ? 'Reintentando…' : 'Reintentar'}</Button> : null}
    {retryOperationErrors[operation.id] ? <p role="alert" className="automation-recipes__template-action-error">{retryOperationErrors[operation.id]}</p> : null}
  </div>;
  const renderOperationEventCell = (operation: NotificationOperation) => {
    const summary = eventDeliverySummary(operation, operationGroups);
    if (!summary) return null;
    return <div className="automation-recipes__operation-group">
      <span className="automation-recipes__template-mono">Evento #{summary.eventId}</span>
      <Badge tone={summary.tone}>{summary.label}</Badge>
      {summary.failures ? <span className="automation-recipes__operation-provider-error">{summary.failures}</span> : null}
    </div>;
  };
  const operationColumns: Column<NotificationOperation>[] = [
    { key: 'created_at', header: 'Fecha', render: (operation) => operation.created_at ? <time dateTime={operation.created_at}>{formatOperationTimestamp(operation.created_at)}</time> : <span className="automation-recipes__template-muted">—</span> },
    { key: 'recipient', header: 'Destinatario', render: (operation) => <span className="automation-recipes__operation-recipient">{operation.recipient}</span> },
    { key: 'channel', header: 'Canal', render: (operation) => operationChannelLabel(operation.channel) },
    { key: 'origin', header: 'Origen', render: (operation) => operationOriginLabel(operation) },
    { key: 'group', header: 'Evento y entrega', render: renderOperationEventCell },
    { key: 'status', header: 'Estado', render: (operation) => <div className="automation-recipes__template-status">
      <Badge tone={operationStatusTone(operation.status)}>{operationStatusLabel(operation.status)}</Badge>
      {operation.error ? <span className="automation-recipes__operation-error">{operation.error}</span> : null}
    </div> },
    { key: 'provider', header: 'Estado de proveedor', render: (operation) => <ProviderStatusCell operation={operation} /> },
    { key: 'attempts', header: 'Intentos', render: (operation) => <span className="automation-recipes__template-mono">{operation.attempts}/{operation.max_attempts}</span> },
  ];
  const renderOperationCard = (operation: NotificationOperation) => <li className="table-card__item automation-recipes__operation-card" key={operation.id}>
    <div className="automation-recipes__operation-card-head">
      <span className="automation-recipes__operation-recipient">{operation.recipient}</span>
      <Badge tone={operationStatusTone(operation.status)}>{operationStatusLabel(operation.status)}</Badge>
    </div>
    <dl className="automation-recipes__template-facts">
      <div><dt>Fecha</dt><dd>{operation.created_at ? <time dateTime={operation.created_at}>{formatOperationTimestamp(operation.created_at)}</time> : '—'}</dd></div>
      <div><dt>Canal</dt><dd>{operationChannelLabel(operation.channel)}</dd></div>
      <div><dt>Origen</dt><dd>{operationOriginLabel(operation)}</dd></div>
      {eventDeliverySummary(operation, operationGroups) ? <div><dt>Evento y entrega</dt><dd>{renderOperationEventCell(operation)}</dd></div> : null}
      {operation.error ? <div><dt>Error</dt><dd>{operation.error}</dd></div> : null}
      <div><dt>Estado de proveedor</dt><dd><ProviderStatusCell operation={operation} /></dd></div>
      <div><dt>Intentos</dt><dd>{operation.attempts}/{operation.max_attempts}</dd></div>
    </dl>
    {operationActions(operation)}
  </li>;
  const renderTemplateCard = (entry: MetaTemplateEntry) => {
    const status = metaStatusBadge(entry);
    return <li className={`table-card__item automation-recipes__template-card${entry.missing ? ' automation-recipes__template-card--missing' : ''}${entry.extra ? ' automation-recipes__template-card--extra' : ''}`} key={entry.name}>
      <div className="automation-recipes__template-card-head">
        <TemplateNameCell entry={entry} />
        <Badge tone={status.tone}>{status.label}</Badge>
      </div>
      <dl className="automation-recipes__template-facts">
        <div><dt>Categoría</dt><dd>{metaCategoryLabel(entry.category)}</dd></div>
        <div><dt>Idioma</dt><dd>{entry.language ?? '—'}</dd></div>
        <div><dt>Variables</dt><dd><TemplateVariables entry={entry} /></dd></div>
        <div><dt>Receta / consumidor</dt><dd>{consumerLabel(entry.consumer, recipeList)}</dd></div>
        <div><dt>Registro local</dt><dd><RegistryStatusCell entry={entry} /></dd></div>
        <div><dt>Última sincronización</dt><dd>{entry.last_synced_at ? <time dateTime={entry.last_synced_at}>{formatTimestamp(entry.last_synced_at)}</time> : 'Sin sincronizar'}</dd></div>
      </dl>
      {templateAction(entry)}
    </li>;
  };

  return <PageFrame
    title="Automatizaciones"
    subtitle="Mensajes automáticos para cada etapa de la atención."
    headerClassName="automation-recipes__header"
    actions={<Button variant="secondary" onClick={() => setActiveTab('installed')}>Ver instaladas <span className="automation-recipes__count">{installationList.length}</span></Button>}
    state={showEmptyInstallBanner ? <div className="automation-recipes__empty-banner"><Icon icon={Timer} /><StateMessage tone="info" role="status" title="Aún no tienes automatizaciones instaladas." detail="Elige una plantilla para comenzar." /></div> : undefined}
    className="automation-recipes"
  >
    {actionError && selected === null && confirmRemove === null && confirmDisable === null ? <StateMessage tone="danger" role="alert" title="No se guardaron los cambios" detail={actionError} /> : null}
    {recipes.state === 'denied' ? stateBlock(recipes.state, recipes.retry, 'el catálogo') : null}
    {installations.state === 'denied' ? stateBlock(installations.state, installations.retry, 'las instalaciones') : null}
    {recipes.state === 'error' ? stateBlock(recipes.state, recipes.retry, 'el catálogo') : null}
    {installations.state === 'error' ? stateBlock(installations.state, installations.retry, 'las instalaciones') : null}
    <Tabs
      ariaLabel="Secciones de automatizaciones"
      activeTab={activeTab}
      onTabChange={setActiveTab}
      tabs={[{ id: 'catalog', label: `Catálogo (${recipeList.length})` }, { id: 'installed', label: `Instaladas (${installationList.length})` }, { id: 'templates', label: 'Plantillas' }, { id: 'operations', label: 'Envíos' }]}
    >
      {(tab) => tab === 'catalog' ? <>
        {recipes.state === 'loading' ? stateBlock(recipes.state, recipes.retry, 'el catálogo') : null}
        {recipes.state === 'ready' && recipeList.length === 0 ? <EmptyState title="No hay plantillas disponibles" description="El catálogo de automatizaciones está vacío." /> : null}
        {recipes.state === 'ready' && recipeList.length > 0 ? <>
          <div className="automation-recipes__toolbar">
            <SearchInput aria-label="Buscar automatización" placeholder="Buscar automatización…" delay={0} onSearch={setSearch} />
            <Select label="Categoría" aria-label="Categoría" value={selectedCategory} onChange={(event) => setSelectedCategory(event.target.value)} options={[{ value: 'all', label: 'Todas las categorías' }, ...categoryOptions]} />
          </div>
          <section className="automation-recipes__panel" aria-labelledby="automation-recipes-catalog-title">
            <h2 id="automation-recipes-catalog-title" className="automation-recipes__panel-title">Plantillas disponibles</h2>
            {filteredRecipes.length ? <div className="automation-recipes__rows">{filteredRecipes.map((recipe) => {
              const installation = installedByRecipe.get(recipe.recipe_id);
              const category = categories[recipe.category] ?? { label: recipe.category, icon: Info };
              return <article className="automation-recipes__row" key={recipe.recipe_id}>
                <span className="automation-recipes__recipe-icon"><Icon icon={recipeIcons[recipe.recipe_id] ?? Timer} /></span>
                <div className="automation-recipes__recipe-copy"><h3>{recipe.name}</h3><p>{recipe.description}</p>{installation ? <RecipientTarget installation={installation} recipe={recipe} globalCategories={globalCategories} globalCategoriesReady={globalCategoriesReady} /> : null}</div>
                <div className="automation-recipes__chips">
                  <span className="automation-recipes__chip"><Icon icon={category.icon} size="sm" />{category.label}</span>
                  {recipe.channel_allowed.map((channel) => <span className="automation-recipes__chip" key={channel}><Icon icon={channelIcon[channel] ?? MessageCircle} size="sm" />{channelLabel[channel] ?? channel}</span>)}
                </div>
                {installation ? <><Badge tone="success" className="automation-recipes__installed-badge">Instalada</Badge><Button variant="secondary" disabled={pending !== null} onClick={() => openConfiguration(recipe, installation)}>Editar</Button></>
                  : <Button variant="secondary" disabled={pending !== null || installations.state !== 'ready'} onClick={() => openConfiguration(recipe)}>+ Configurar</Button>}
              </article>;
            })}</div> : <EmptyState title="No encontramos automatizaciones" description="Prueba con otro término o categoría." />}
            <p className="automation-recipes__footer"><Icon icon={Info} size="sm" />Configura el mensaje antes de activar la automatización.</p>
          </section>
        </> : null}
      </> : tab === 'installed' ? <>
        {installations.state === 'loading' ? stateBlock(installations.state, installations.retry, 'las automatizaciones instaladas') : null}
        {installations.state === 'ready' && installationList.length === 0 ? <EmptyState title="Aún no hay automatizaciones instaladas" description="Elige una plantilla del catálogo para comenzar." /> : null}
        {installations.state === 'ready' && installationList.length > 0 ? <section className="automation-recipes__panel" aria-label="Automatizaciones instaladas">
          <div className="automation-recipes__rows">{installationList.map((installation) => {
            const recipe = recipeList.find((candidate) => candidate.recipe_id === installation.recipe_id);
            const blockedReason = !installation.enabled ? activationBlockedReasonFor(installation, recipe, globalCategories) : null;
            const activationBlocked = blockedReason !== null;
            return <article className="automation-recipes__row automation-recipes__installed-row" key={installation.id}>
              <div className="automation-recipes__recipe-copy"><h3>{recipe?.name ?? installation.recipe_id}</h3>{parameterSummary(installation.parameters, recipe) ? <p>{parameterSummary(installation.parameters, recipe)}</p> : null}<RecipientTarget installation={installation} recipe={recipe} globalCategories={globalCategories} globalCategoriesReady={globalCategoriesReady} /></div>
              <Badge tone={installation.enabled ? 'success' : 'neutral'}>{installation.enabled ? 'Activa' : 'Inactiva'}</Badge>
              <Button variant="secondary" disabled={pending !== null || activationBlocked} title={blockedReason ?? undefined} onClick={() => installation.enabled ? void openImpactDialog(installation, 'disable') : void run(installation.id, () => enableAutomationInstallation(installation.id), 'Automatización activada.')}>{pending === installation.id ? 'Guardando…' : installation.enabled ? 'Desactivar' : 'Activar'}</Button>
              <Button variant="secondary" disabled={pending !== null} onClick={() => openPreview(installation)}><Icon icon={Eye} size="sm" />Vista previa</Button>
              {recipe ? <Button variant="secondary" disabled={pending !== null} onClick={() => openConfiguration(recipe, installation)}>Editar</Button> : null}
              <Button variant="secondary" disabled={pending !== null} onClick={() => void openImpactDialog(installation, 'remove')}>Quitar</Button>
              {blockedReason ? <p className="automation-recipes__activation-reason" role="status">{blockedReason}</p> : null}
            </article>;
          })}</div>
        </section> : null}
      </> : tab === 'templates' ? <>
        {metaTemplates.state === 'loading' ? <div className="automation-recipes__loading" role="status" aria-label="Cargando las plantillas de Meta"><Skeleton height="3rem" /><Skeleton height="3rem" /></div> : null}
        {metaTemplates.state === 'denied' ? <StateMessage tone="warning" role="alert" title="No tienes permiso para ver las plantillas de Meta" detail="Esta sección es solo para administradores." /> : null}
        {metaTemplates.state === 'error' ? <div className="automation-recipes__load-error">
          <StateMessage tone="danger" role="alert" title="No pudimos cargar las plantillas de Meta" detail={metaTemplates.error instanceof ApiError ? metaTemplates.error.detail : undefined} />
          <Button variant="secondary" onClick={metaTemplates.retry}>Reintentar</Button>
        </div> : null}
        {metaTemplates.state === 'ready' ? <section className="automation-recipes__panel automation-recipes__templates" aria-labelledby="automation-recipes-templates-title">
          <div className="automation-recipes__templates-header">
            <div>
              <h2 id="automation-recipes-templates-title" className="automation-recipes__panel-title">Plantillas de Meta</h2>
              <p className="automation-recipes__templates-sync">Última sincronización: {templatesLastSyncedAt ? <time dateTime={templatesLastSyncedAt}>{formatTimestamp(templatesLastSyncedAt)}</time> : 'Sin sincronizar'}</p>
            </div>
            {!templatesFirstSyncPending ? <Button variant="secondary" disabled={syncingTemplates} onClick={() => void syncTemplatesState()}><Icon icon={RefreshCw} size="sm" />{syncingTemplates ? 'Actualizando…' : 'Actualizar estado'}</Button> : null}
          </div>
          {syncTemplatesError ? <div className="automation-recipes__templates-alert"><StateMessage tone="danger" role="alert" title="No pudimos actualizar el estado de las plantillas" detail={syncTemplatesError} /></div> : null}
          {templatesSnapshotStale ? <div className="automation-recipes__templates-alert"><StateMessage tone="warning" role="status" title="Estado de plantillas desactualizado" detail="La última sincronización tiene más de 24 horas. Usa «Actualizar estado» para refrescar el snapshot." /></div> : null}
          {missingTemplateNames.length > 0 ? <div className="automation-recipes__templates-alert"><StateMessage tone="warning" role="status" title="Plantillas esperadas sin crear en Meta" detail={`Faltan: ${missingTemplateNames.join(', ')}.`} /></div> : null}
          {templatesFirstSyncPending ? <EmptyState
            title="Aún no sincronizaste las plantillas de Meta"
            description="Consulta el estado actual de tus plantillas en Meta. La sincronización es de solo lectura: no modifica nada en Meta."
            action={<Button variant="secondary" disabled={syncingTemplates} onClick={() => void syncTemplatesState()}><Icon icon={RefreshCw} size="sm" />{syncingTemplates ? 'Actualizando…' : 'Actualizar estado'}</Button>}
          /> : <>
            <div className="data-region automation-recipes__templates-table table-card__desktop">
              <DataTable
                columns={templateColumns}
                rows={templateList}
                rowKey={(entry) => entry.name}
                actions={templateAction}
                actionsHeader="Acciones"
                rowStyle={(entry) => entry.missing ? { background: 'var(--warning-tint)' } : entry.extra ? { background: 'var(--surface-subtle)' } : undefined}
              />
            </div>
            <ul className="table-cards table-cards--mobile automation-recipes__template-cards" aria-label="Lista de plantillas de Meta">
              {templateList.map(renderTemplateCard)}
            </ul>
          </>}
          <p className="automation-recipes__footer"><Icon icon={Info} size="sm" />La sincronización lee Meta en modo solo lectura. Registrar local habilita la plantilla aprobada en el registro local.</p>
        </section> : null}
      </> : <>
        {operationsState === 'loading' ? <div className="automation-recipes__loading" role="status" aria-label="Cargando los envíos"><Skeleton height="3rem" /><Skeleton height="3rem" /></div> : null}
        {operationsState === 'denied' ? <StateMessage tone="warning" role="alert" title="No tienes permiso para ver los envíos" detail="Esta sección es solo para administradores." /> : null}
        {operationsState === 'error' ? <div className="automation-recipes__load-error">
          <StateMessage tone="danger" role="alert" title="No pudimos cargar los envíos" detail={notificationOperations.error instanceof ApiError ? notificationOperations.error.detail : undefined} />
          <Button variant="secondary" onClick={notificationOperations.retry}>Reintentar</Button>
        </div> : null}
        {operationsState === 'ready' ? <section className="automation-recipes__panel automation-recipes__operations" aria-labelledby="automation-recipes-operations-title">
          <div className="automation-recipes__templates-header">
            <div>
              <h2 id="automation-recipes-operations-title" className="automation-recipes__panel-title">Envíos</h2>
              <p className="automation-recipes__templates-sync">Historial de los últimos 50 envíos de notificación.</p>
            </div>
            <div className="automation-recipes__operation-toolbar">
              <Button variant="secondary" onClick={() => setOperationsRefresh((value) => value + 1)}><Icon icon={RefreshCw} size="sm" />Actualizar</Button>
              <Button variant="secondary" onClick={openAuthorizedDialog}><Icon icon={Users} size="sm" />Destinatarios autorizados<span className="automation-recipes__count">{authorizedList.length}</span></Button>
              <Button onClick={openSendTestDialog}><Icon icon={Send} size="sm" />Enviar prueba</Button>
            </div>
          </div>
          {authorizedState === 'ready' && authorizedList.length === 0 ? <div className="automation-recipes__authorized-alert">
            <div className="automation-recipes__authorized-blocked">
              <StateMessage tone="warning" role="status" title="Los envíos de prueba están bloqueados" detail="No hay destinatarios autorizados configurados. Agrega al menos un número de WhatsApp o correo electrónico para habilitar el envío de prueba." />
              <Button variant="secondary" onClick={openAuthorizedDialog}>Configurar destinatarios autorizados</Button>
            </div>
          </div> : null}
          {operationList.length === 0 ? <EmptyState
            title="Aún no hay envíos registrados"
            description="Envía una prueba para ver la primera operación en el historial."
            action={<Button variant="secondary" onClick={openSendTestDialog}>Abrir envío de prueba</Button>}
          /> : <>
            <div className="data-region automation-recipes__operations-table table-card__desktop">
              <DataTable
                columns={operationColumns}
                rows={operationList}
                rowKey={(operation) => String(operation.id)}
                actions={operationActions}
                actionsHeader="Acciones"
              />
            </div>
            <ul className="table-cards table-cards--mobile automation-recipes__operation-cards" aria-label="Lista de envíos">
              {operationList.map(renderOperationCard)}
            </ul>
          </>}
          <p className="automation-recipes__footer"><Icon icon={Info} size="sm" />El historial muestra los últimos 50 envíos. Reintentar solo está disponible para envíos habilitados para reintento.</p>
        </section> : null}
      </>}
    </Tabs>
    <Dialog open={selected !== null} onClose={() => setSelected(null)} title={selected ? `${selected.installation ? 'Editar' : 'Configurar'} ${selected.recipe.name}` : 'Configurar automatización'} description="Revisa los parámetros antes de activar la automatización." icon={selected ? recipeIcons[selected.recipe.recipe_id] ?? Timer : undefined} variant="sheet">
      {selected ? <form className="automation-recipes__form" onSubmit={submitConfiguration}>
        {actionError ? <StateMessage tone="danger" role="alert" title="No se guardaron los cambios" detail={actionError} /> : null}
        {(() => {
          const recipe = selected.recipe;
          const adminRecipe = isAdminRecipe(recipe);
          const availableChannels = availableRecipeChannels(recipe);
          const selectedChannels = adminRecipe ? selectedDialogChannels(recipe, parameters) : [];
          const modality: AutomationSendModality = adminRecipe
            ? (parameters.send_modality === 'fallback' && selectedChannels.length === 2
              ? 'fallback'
              : parameters.send_modality === 'simultaneous' && selectedChannels.length > 1
                ? 'simultaneous'
                : selectedChannels.length > 1 ? 'simultaneous' : 'single')
            : 'single';
          const requestedPrimary = parameters.primary_channel;
          const primaryChannel: AutomationChannel = isChannel(requestedPrimary) && selectedChannels.includes(requestedPrimary)
            ? requestedPrimary
            : selectedChannels[0] ?? 'whatsapp';
          const secondaryChannel = selectedChannels.find((channel) => channel !== primaryChannel);
          const globalEligible = supportsGlobalRecipients(recipe);
          const globalChoices = globalCategoryChoices(recipe);
          const sourceSelection = recipientSourceSelection(recipe, parameters);
          const inheritedChannels = selectedChannels.length > 0 ? selectedChannels : availableChannels.slice(0, 1);
          const alternates: RecipientAlternate[] = Array.isArray(parameters.recipient_alternates)
            ? parameters.recipient_alternates.flatMap((entry) => {
              if (typeof entry !== 'object' || entry === null) return [];
              const record = entry as Record<string, unknown>;
              return [{ primary: String(record.primary ?? ''), alternate: String(record.alternate ?? '') }];
            })
            : [];
          const extraParameters = recipe.parameters.filter((parameter) => parameter.key !== 'channel'
            && !recipientTypes.has(parameter.type)
            && parameter.type !== 'recipient_source'
            && parameter.type !== 'recipient_category'
            && parameter.type !== 'email_backup'
            && parameter.key !== 'email_backup');
          const toggleChannel = (channel: AutomationChannel, checked: boolean) => {
            setParameters((current) => {
              const currentChannels = selectedDialogChannels(recipe, current);
              const next = channelOrder.filter((candidate) => (candidate === channel ? checked : currentChannels.includes(candidate)));
              if (next.length === 0) return current;
              let nextModality: AutomationSendModality = current.send_modality === 'fallback' || current.send_modality === 'simultaneous'
                ? current.send_modality
                : 'single';
              if (next.length === 1) nextModality = 'single';
              else if (nextModality === 'single') nextModality = 'simultaneous';
              const nextPrimary = isChannel(current.primary_channel) && next.includes(current.primary_channel)
                ? current.primary_channel
                : next[0];
              return { ...current, channels: next, send_modality: nextModality, primary_channel: nextPrimary };
            });
          };
          return <>
            {adminRecipe ? <>
              <fieldset className="automation-recipes__channel-options">
                <legend className="automation-recipes__recipients-legend">Canales habilitados</legend>
                <p className="automation-recipes__recipients-help">Habilita uno o ambos canales. Cada canal usa su propia lista de destinatarios.</p>
                <div className="automation-recipes__channel-grid">
                  {availableChannels.map((channel) => {
                    const checked = selectedChannels.includes(channel);
                    const isLastSelected = checked && selectedChannels.length === 1;
                    return <label className="automation-recipes__channel-option" key={channel}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={pending !== null || isLastSelected}
                        onChange={(event) => toggleChannel(channel, event.target.checked)}
                      />
                      <Icon icon={channelIcon[channel] ?? MessageCircle} size="sm" />
                      <span>{channel === 'whatsapp' ? 'WhatsApp' : 'Correo electrónico'}</span>
                    </label>;
                  })}
                </div>
                <p className="automation-recipes__recipients-help">Debe quedar al menos un canal habilitado.</p>
                {availableChannels.length === 1 ? <p className="automation-recipes__recipients-help">Solo está disponible {channelLabel[availableChannels[0]]} para esta automatización según sus requisitos.</p> : null}
              </fieldset>
              {selectedChannels.length === 2 ? <Select
                label="Modalidad de envío"
                value={modality}
                disabled={pending !== null}
                options={[
                  { value: 'simultaneous', label: 'Enviar por todos los canales habilitados' },
                  { value: 'fallback', label: 'Utilizar canal secundario como respaldo' },
                ]}
                onChange={(event) => {
                  const nextModality: AutomationSendModality = event.target.value === 'fallback' ? 'fallback' : 'simultaneous';
                  setParameters((current) => ({
                    ...current,
                    send_modality: nextModality,
                    primary_channel: nextModality === 'fallback'
                      ? (isChannel(current.primary_channel) && selectedChannels.includes(current.primary_channel) ? current.primary_channel : selectedChannels[0])
                      : current.primary_channel,
                  }));
                }}
              /> : <p className="automation-recipes__recipients-help">Modalidad: canal único ({channelLabel[selectedChannels[0] ?? ''] ?? '—'}).</p>}
              {modality === 'fallback' && secondaryChannel ? <>
                <Select
                  label="Canal principal"
                  value={primaryChannel}
                  disabled={pending !== null}
                  options={selectedChannels.map((channel) => ({ value: channel, label: channelLabel[channel] }))}
                  onChange={(event) => setParameters((current) => ({ ...current, primary_channel: event.target.value as AutomationChannel }))}
                />
                <p className="automation-recipes__recipients-help">El canal {channelLabel[secondaryChannel]} se usará como respaldo si {channelLabel[primaryChannel]} agota sus reintentos o falla de forma permanente.</p>
              </> : null}
            </> : <>
              <Select label="Canal" required value={String(parameters.channel ?? '')} disabled={pending !== null} onChange={(event) => setParameters((current) => ({ ...current, channel: event.target.value }))} options={availableChannels.map((value) => ({ value, label: channelLabel[value] ?? value }))} />
              {supportsEmailBackup(recipe) ? <div className="automation-recipes__backup-option">
                <label className="automation-recipes__channel-option">
                  <input type="checkbox" checked={parameters.email_backup === true} disabled={pending !== null} onChange={(event) => setParameters((current) => ({ ...current, email_backup: event.target.checked }))} />
                  <Icon icon={Mail} size="sm" />
                  <span>Correo electrónico como respaldo</span>
                </label>
                <p className="automation-recipes__recipients-help">Se envía al correo registrado del cliente solo si falla WhatsApp. Nunca se envía en paralelo ni a destinatarios internos.</p>
              </div> : null}
            </>}
            {extraParameters.map((parameter) => {
              if (parameter.type === 'weekday') return <Select key={parameter.key} label={parameter.label} required={parameter.required} value={String(parameters[parameter.key] ?? '')} disabled={pending !== null} onChange={(event) => setParameters((current) => ({ ...current, [parameter.key]: Number(event.target.value) }))} options={weekdayOptions} />;
              return <Input key={parameter.key} label={parameter.label} type={parameter.type === 'time' ? 'time' : parameter.type === 'number' ? 'number' : 'text'} required={parameter.required} value={String(parameters[parameter.key] ?? '')} disabled={pending !== null} onChange={(event) => setParameters((current) => ({ ...current, [parameter.key]: parameter.type === 'number' ? Number(event.target.value) : event.target.value }))} />;
            })}
            {globalEligible ? <>
              <Select
                label="Origen de destinatarios"
                value={sourceSelection.source === 'global' ? `global:${sourceSelection.category}` : 'own'}
                disabled={pending !== null}
                options={[{ value: 'own', label: 'Destinatarios propios' }, ...globalChoices.map((choice) => ({ value: `global:${choice.value}`, label: `Categoría global: ${choice.label}` }))]}
                onChange={(event) => {
                  const value = event.target.value;
                  setParameters((current) => ({
                    ...current,
                    recipient_source: value === 'own' ? 'own' : 'global',
                    recipient_category: value.startsWith('global:') ? value.slice('global:'.length) : (typeof current.recipient_category === 'string' ? current.recipient_category : globalChoices[0]?.value ?? ''),
                  }));
                }}
              />
              {sourceSelection.source === 'global' ? (globalCategoriesReady
                ? <div className="automation-recipes__destinations">
                  {inheritedChannels.map((channel) => {
                    const matching = matchingGlobalRecipients(globalCategories, sourceSelection.category, channel);
                    return <div className="automation-recipes__destination" key={channel}>
                      <span className="automation-recipes__destination-channel"><Icon icon={channelIcon[channel] ?? MessageCircle} size="sm" />{channelLabel[channel]}</span>
                      {matching.recipients.length > 0
                        ? <ul className="automation-recipes__va-a-list">{matching.recipients.map((recipient) => <li className="automation-recipes__recipient-chip" key={`${recipient.channel}-${recipient.id}`}>{recipient.value}</li>)}</ul>
                        : <StateMessage tone="warning" role="status" title="Categoría global sin destinatarios" detail={`La categoría global heredada no tiene destinatarios para ${channelLabel[channel]}. El envío quedará bloqueado hasta agregar destinatarios.`} />}
                    </div>;
                  })}
                </div>
                : <p className="automation-recipes__recipients-help">Cargando destinatarios globales…</p>) : null}
            </> : null}
            {adminRecipe && (!globalEligible || sourceSelection.source !== 'global') ? selectedChannels.map((channel) => {
              const key = recipientParameterKeyForChannel(recipe, channel);
              if (!key) return null;
              const parameter = recipe.parameters.find((candidate) => candidate.key === key);
              if (!parameter) return null;
              const raw = parameters[key];
              const values = Array.isArray(raw) ? raw.map((entry) => String(entry)) : [];
              const help = modality === 'fallback'
                ? channel === primaryChannel
                  ? `Destinatarios principales de ${channelLabel[channel]}.`
                  : `Lista de respaldo de ${channelLabel[channel]}: se usa cuando la persona no tiene un contacto alternativo configurado.`
                : undefined;
              return <RecipientsEditor key={key} parameter={parameter} channel={channel} values={values} disabled={pending !== null} help={help} onChange={(next) => setParameters((current) => ({ ...current, [key]: next }))} />;
            }) : null}
            {adminRecipe && modality === 'fallback' && secondaryChannel ? <AlternatesEditor
              primaryChannel={primaryChannel}
              secondaryChannel={secondaryChannel}
              values={alternates}
              disabled={pending !== null}
              onChange={(next) => setParameters((current) => ({ ...current, recipient_alternates: next }))}
            /> : null}
          </>;
        })()}
        <div className="automation-recipes__dialog-actions"><Button type="submit" disabled={pending !== null}>{pending ? selected.installation ? 'Guardando…' : 'Configurando…' : selected.installation ? 'Guardar cambios' : 'Configurar'}</Button><Button type="button" variant="secondary" disabled={pending !== null} onClick={() => setSelected(null)}>Cancelar</Button></div>
      </form> : null}
    </Dialog>
    <Dialog open={previewInstallation !== null} onClose={closePreview} title={previewInstallation ? `Vista previa de ${recipeName(previewInstallation)}` : 'Vista previa'} description="Envíos que se realizarían con la configuración actual. Es una consulta de solo lectura." icon={Eye} variant="sheet">
      {previewInstallation ? <div className="automation-recipes__form">
        {previewState === 'loading' ? <StateMessage tone="info" role="status" title="Cargando la vista previa…" spinner /> : null}
        {previewState === 'denied' ? <StateMessage tone="warning" role="alert" title="No tienes permiso para ver la vista previa" detail="Esta sección es solo para administradores." /> : null}
        {previewState === 'error' ? <div className="automation-recipes__load-error">
          <StateMessage tone="danger" role="alert" title="No pudimos cargar la vista previa" detail={previewError} />
          <Button variant="secondary" onClick={() => void loadPreview(previewInstallation)}>Reintentar</Button>
        </div> : null}
        {previewState === 'ready' && previewData ? <>
          <p className="automation-recipes__confirm-copy">Se realizarían {countLabel(previewData.summary.enqueue, 'envío', 'envíos')} y se omitirían {countLabel(previewData.summary.skip, 'envío', 'envíos')}. Generada {formatOperationTimestamp(previewData.generated_at)}.</p>
          <section className="automation-recipes__preview-section" aria-label="Destinos por canal">
            <h3 className="automation-recipes__preview-title">Destinos por canal</h3>
            {(previewData.destinations ?? []).length === 0
              ? <StateMessage tone="info" role="status" title="Esta instalación no tiene canales configurados." />
              : <ul className="automation-recipes__preview-destinations">
                {(previewData.destinations ?? []).map((destination) => <li className="automation-recipes__preview-destination" key={`${destination.channel}-${destination.role}`}>
                  <div className="automation-recipes__destination-channel">
                    <Icon icon={channelIcon[destination.channel] ?? MessageCircle} size="sm" />
                    <span>{channelLabel[destination.channel] ?? destination.channel}</span>
                    <Badge tone="neutral">{previewRoleLabels[destination.role]}</Badge>
                  </div>
                  {destination.empty_reason
                    ? <StateMessage tone="warning" role="status" title={`Sin destinatarios para ${channelLabel[destination.channel] ?? destination.channel}`} detail={previewDestinationWarning(destination)} />
                    : destination.dynamic
                      ? <p className="automation-recipes__recipients-help">{previewDestinationCopy(destination)}</p>
                      : destination.recipients.length > 0
                        ? <ul className="automation-recipes__va-a-list">{destination.recipients.map((recipient) => <li className="automation-recipes__recipient-chip" key={`${destination.channel}-${recipient}`}>{recipient}</li>)}</ul>
                        : <StateMessage tone="info" role="status" title="Sin destinatarios" />}
                  {destination.role === 'secondary' ? <p className="automation-recipes__recipients-help">Se usará solo si falla el canal principal.</p> : null}
                </li>)}
              </ul>}
          </section>
          <section className="automation-recipes__preview-section" aria-label="Envíos previstos">
            <h3 className="automation-recipes__preview-title">Envíos previstos</h3>
            {previewData.items.length === 0
              ? <StateMessage tone="info" role="status" title="No hay envíos pendientes para este momento" detail={previewData.trigger_kind === 'event' ? 'Esta automatización responde a eventos; la vista previa muestra lo que se enviaría si se configurara ahora.' : 'No hay ocurrencias pendientes con la configuración actual.'} />
              : <ul className="automation-recipes__preview-items">
                {previewData.items.map((item, index) => {
                  const recipe = recipeList.find((candidate) => candidate.recipe_id === previewInstallation.recipe_id);
                  const itemChannel = item.channel ?? installationChannels(previewInstallation, recipe)[0] ?? '';
                  return <li className="automation-recipes__preview-item" key={`${item.dedupe_key}-${itemChannel}-${item.recipient ?? 'none'}-${index}`}>
                    <div className="automation-recipes__preview-item-head">
                      <Badge tone={item.outcome === 'enqueue' ? 'neutral' : 'warning'}>{previewOutcomeLabel(item.outcome)}</Badge>
                      <span className="automation-recipes__operation-recipient">{item.recipient ?? 'Sin destinatario'}</span>
                    </div>
                    <dl className="automation-recipes__template-facts">
                      <div><dt>Canal</dt><dd>{operationChannelLabel(itemChannel)}</dd></div>
                      <div><dt>Motivo</dt><dd>{previewReasonLabel(item.reason)}</dd></div>
                      {item.due_at ? <div><dt>Programado</dt><dd>{formatOperationTimestamp(item.due_at)}</dd></div> : null}
                    </dl>
                  </li>;
                })}
              </ul>}
          </section>
        </> : null}
        <div className="automation-recipes__dialog-actions"><Button type="button" variant="secondary" onClick={closePreview}>Cerrar</Button></div>
      </div> : null}
    </Dialog>
    <Dialog open={confirmDisable !== null} onClose={() => { setConfirmDisable(null); setImpact(null); }} title={confirmDisable ? `Desactivar ${recipeName(confirmDisable)}` : 'Desactivar automatización'} description="Se detendrán nuevas programaciones y se cancelarán las operaciones que aún no comienzan a enviarse." icon={Info} variant="sheet">
      {confirmDisable ? <div className="automation-recipes__form">
        {actionError ? <StateMessage tone="danger" role="alert" title="No pudimos desactivar la automatización" detail={actionError} /> : null}
        <p className="automation-recipes__confirm-copy">{cancelSentence(impact?.cancelled ?? 0, impact?.in_flight ?? 0)}</p>
        <div className="automation-recipes__dialog-actions"><Button disabled={pending !== null} onClick={() => void disableInstallation(confirmDisable)}>{pending === confirmDisable.id ? 'Desactivando…' : 'Confirmar desactivación'}</Button><Button type="button" variant="secondary" disabled={pending !== null} onClick={() => { setConfirmDisable(null); setImpact(null); }}>Cancelar</Button></div>
      </div> : null}
    </Dialog>
    <Dialog open={confirmRemove !== null} onClose={() => { setConfirmRemove(null); setImpact(null); }} title={confirmRemove ? `Quitar ${recipeName(confirmRemove)}` : 'Quitar automatización'} description="La automatización dejará de evaluarse y se conservará su historial." icon={Trash2} variant="sheet">
      {confirmRemove ? <div className="automation-recipes__form">
        {actionError ? <StateMessage tone="danger" role="alert" title="No pudimos quitar la automatización" detail={actionError} /> : null}
        <p className="automation-recipes__confirm-copy">{cancelSentence(impact?.cancelled ?? 0, impact?.in_flight ?? 0)} Podrás volver a instalarla desde el catálogo; su historial se conservará.</p>
        <div className="automation-recipes__dialog-actions">
          <Button disabled={pending !== null} onClick={() => void removeInstallation(confirmRemove)}>{pending === confirmRemove.id ? 'Quitando…' : 'Quitar'}</Button>
          <Button type="button" variant="secondary" disabled={pending !== null} onClick={() => setConfirmRemove(null)}>Cancelar</Button>
        </div>
      </div> : null}
    </Dialog>
    <Dialog open={attemptsOperation !== null} onClose={() => setAttemptsOperation(null)} title="Intentos de envío" description={attemptsOperation ? `${attemptsOperation.recipient} · ${operationChannelLabel(attemptsOperation.channel)}` : undefined} icon={Info} variant="sheet">
      {attemptsOperation ? <div className="automation-recipes__form">
        <p className="automation-recipes__confirm-copy">Estado actual: {operationStatusLabel(attemptsOperation.status)} · {attemptsOperation.attempts}/{attemptsOperation.max_attempts} intentos.</p>
        {attemptsOperation.attempts_log.length === 0
          ? <StateMessage tone="info" role="status" title="Esta operación aún no registra intentos." />
          : <ol className="automation-recipes__attempt-list" aria-label="Intentos de envío">
            {attemptsOperation.attempts_log.map((attempt) => <li className="automation-recipes__attempt" key={attempt.attempt_number}>
              <div className="automation-recipes__attempt-head">
                <span className="automation-recipes__attempt-title">Intento {attempt.attempt_number}</span>
                <Badge tone={operationStatusTone(attempt.status)}>{attemptStatusLabel(attempt.status)}</Badge>
              </div>
              <dl className="automation-recipes__template-facts">
                <div><dt>Fecha</dt><dd>{attempt.created_at ? formatOperationTimestamp(attempt.created_at) : '—'}</dd></div>
                <div><dt>Estado de proveedor</dt><dd>{providerStatusLabel(attempt.provider_status)}</dd></div>
                {attempt.error ? <div><dt>Error</dt><dd>{attempt.error}</dd></div> : null}
                {attempt.provider_error ? <div><dt>Error del proveedor</dt><dd>{attempt.provider_error}</dd></div> : null}
                {attempt.external_id ? <div><dt>ID externo</dt><dd>{attempt.external_id}</dd></div> : null}
              </dl>
            </li>)}
          </ol>}
      </div> : null}
    </Dialog>
    <Dialog open={sendDialogOpen} onClose={() => { if (!sendingTest) setSendDialogOpen(false); }} title="Envío de prueba" description="Envía un mensaje de prueba real solo a destinatarios autorizados. La operación queda registrada en el historial." icon={Send} variant="sheet">
      {sendDialogOpen ? <form className="automation-recipes__form" onSubmit={submitTestNotification}>
        {sendTestError ? <StateMessage tone="danger" role="alert" title="No pudimos enviar la prueba" detail={sendTestError} /> : null}
        <Select label="Canal" value={sendChannel} disabled={sendingTest} onChange={(event) => changeSendChannel(event.target.value)} options={[{ value: 'whatsapp', label: 'WhatsApp' }, { value: 'email', label: 'Email' }]} />
        {authorizedState === 'loading' ? <StateMessage tone="info" role="status" title="Cargando los destinatarios autorizados…" spinner /> : null}
        {authorizedState === 'denied' ? <StateMessage tone="warning" role="alert" title="No tienes permiso para enviar pruebas" detail="Esta sección es solo para administradores." /> : null}
        {authorizedState === 'error' ? <div className="automation-recipes__load-error">
          <StateMessage tone="danger" role="alert" title="No pudimos cargar los destinatarios autorizados" detail={authorizedRecipients.error instanceof ApiError ? authorizedRecipients.error.detail : undefined} />
          <Button variant="secondary" onClick={authorizedRecipients.retry}>Reintentar</Button>
        </div> : null}
        {authorizedState === 'ready' && authorizedList.length === 0 ? <div className="automation-recipes__authorized-blocked">
          <StateMessage tone="warning" role="status" title="No hay destinatarios autorizados configurados" detail="Configura al menos un destinatario autorizado antes de enviar una prueba." />
          <Button variant="secondary" onClick={openAuthorizedDialogFromSend}>Configurar destinatarios autorizados</Button>
        </div> : null}
        {authorizedState === 'ready' && authorizedList.length > 0 && filteredSendRecipients.length === 0 ? <div className="automation-recipes__authorized-blocked">
          <StateMessage tone="warning" role="status" title={`No hay destinatarios autorizados para ${channelLabel[sendChannel]}`} detail="Agrega un destinatario de este canal en Destinatarios autorizados o cambia el canal." />
          <Button variant="secondary" onClick={openAuthorizedDialogFromSend}>Configurar destinatarios autorizados</Button>
        </div> : null}
        {authorizedState === 'ready' && filteredSendRecipients.length > 0 ? <>
          <Select label="Destinatario" value={selectedSendRecipient} disabled={sendingTest} onChange={(event) => setSendRecipient(event.target.value)} options={[{ value: '', label: 'Selecciona un destinatario' }, ...filteredSendRecipients.map((entry) => ({ value: entry.recipient, label: `${entry.name} — ${entry.recipient}` }))]} />
          <div className="automation-recipes__message-field">
            <Textarea label="Mensaje" rows={4} value={sendMessage} maxLength={SEND_MESSAGE_MAX_LENGTH} disabled={sendingTest} error={sendMessage.length > SEND_MESSAGE_MAX_LENGTH ? 'El mensaje admite hasta 1000 caracteres.' : undefined} onChange={(event) => setSendMessage(event.target.value)} />
            <p className="automation-recipes__message-counter">{sendMessage.length}/{SEND_MESSAGE_MAX_LENGTH}</p>
          </div>
          <p className="automation-recipes__recipients-help">El WhatsApp de texto libre solo llega si el destinatario está dentro de la ventana de 24 horas; si Meta lo rechaza, el error queda en el historial.</p>
        </> : null}
        <div className="automation-recipes__dialog-actions">
          <Button type="submit" disabled={sendingTest || !selectedSendRecipient || sendMessage.trim().length === 0}>{sendingTest ? 'Enviando…' : 'Enviar prueba'}</Button>
          <Button type="button" variant="secondary" disabled={sendingTest} onClick={() => setSendDialogOpen(false)}>Cancelar</Button>
        </div>
      </form> : null}
    </Dialog>
    <Dialog open={authorizedDialogOpen} onClose={() => { if (!savingAuthorized) setAuthorizedDialogOpen(false); }} title="Destinatarios autorizados" description="Define quiénes pueden recibir envíos de prueba. Los envíos se bloquean si la lista está vacía." icon={Users} variant="sheet">
      {authorizedDialogOpen ? <>
        {authorizedState === 'loading' ? <StateMessage tone="info" role="status" title="Cargando los destinatarios autorizados…" spinner /> : null}
        {authorizedState === 'denied' ? <StateMessage tone="warning" role="alert" title="No tienes permiso para configurar los destinatarios autorizados" detail="Esta sección es solo para administradores." /> : null}
        {authorizedState === 'error' ? <div className="automation-recipes__load-error">
          <StateMessage tone="danger" role="alert" title="No pudimos cargar los destinatarios autorizados" detail={authorizedRecipients.error instanceof ApiError ? authorizedRecipients.error.detail : undefined} />
          <Button variant="secondary" onClick={authorizedRecipients.retry}>Reintentar</Button>
        </div> : null}
        {authorizedState === 'ready' ? <form className="automation-recipes__form" onSubmit={submitAuthorizedRecipients}>
          {authorizedError ? <StateMessage tone="danger" role="alert" title="No pudimos guardar los destinatarios autorizados" detail={authorizedError} /> : null}
          {authorizedDraft.length === 0
            ? <StateMessage tone="warning" role="status" title="No hay destinatarios autorizados" detail="Agrega al menos un número de WhatsApp o correo electrónico para habilitar el envío de prueba." />
            : <ul className="automation-recipes__authorized-list" aria-label="Destinatarios autorizados">
              {authorizedDraft.map((entry, index) => <li className="automation-recipes__authorized-row" key={index}>
                <div className="automation-recipes__authorized-fields">
                  <Input label={`Nombre ${index + 1}`} value={entry.name} placeholder="Guardia" disabled={savingAuthorized} onChange={(event) => updateAuthorizedDraft(index, { name: event.target.value })} />
                  <Select label={`Canal ${index + 1}`} value={entry.channel} disabled={savingAuthorized} onChange={(event) => updateAuthorizedDraft(index, { channel: event.target.value === 'email' ? 'email' : 'whatsapp' })} options={[{ value: 'whatsapp', label: 'WhatsApp' }, { value: 'email', label: 'Email' }]} />
                  <Input label={entry.channel === 'whatsapp' ? `Número de WhatsApp ${index + 1}` : `Correo electrónico ${index + 1}`} type={entry.channel === 'whatsapp' ? 'tel' : 'email'} value={entry.recipient} placeholder={entry.channel === 'whatsapp' ? '+56 9 1234 5678' : 'nombre@dominio.cl'} disabled={savingAuthorized} onChange={(event) => updateAuthorizedDraft(index, { recipient: event.target.value })} />
                  <Button variant="secondary" aria-label={`Quitar destinatario ${index + 1}`} disabled={savingAuthorized} onClick={() => setAuthorizedDraft((current) => current.filter((_, entryIndex) => entryIndex !== index))}>Quitar</Button>
                </div>
              </li>)}
            </ul>}
          <Button variant="secondary" disabled={savingAuthorized} onClick={() => setAuthorizedDraft((current) => [...current, { name: '', channel: 'whatsapp', recipient: '' }])}><Icon icon={Plus} size="sm" />Agregar destinatario</Button>
          <div className="automation-recipes__dialog-actions">
            <Button type="submit" disabled={savingAuthorized}>{savingAuthorized ? 'Guardando…' : 'Guardar cambios'}</Button>
            <Button type="button" variant="secondary" disabled={savingAuthorized} onClick={() => setAuthorizedDialogOpen(false)}>Cancelar</Button>
          </div>
        </form> : null}
      </> : null}
    </Dialog>
  </PageFrame>;
}
