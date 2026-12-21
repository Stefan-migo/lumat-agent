import type { Meta, StoryObj } from '@storybook/react';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ApiError } from '../../api';
import { AutomationRecipesPage } from '../../components/pages/AutomationRecipesPage';
import type { AutomationInstallation, AutomationRecipe, AuthorizedRecipientsResponse, AuthorizedTestRecipient, MetaTemplateEntry, MetaTemplatesResponse, NotificationOperation, NotificationOperationAttempt, NotificationOperationsResponse } from '../../types';

const descriptions = [
  'Envía un mensaje automático al confirmar una reserva.',
  'Notifica automáticamente al cancelar una visita.',
  'Envía un aviso automático al registrar una inasistencia.',
  'Notifica automáticamente al equipo al recibir una nueva solicitud.',
  'Solicita una evaluación automáticamente después de una visita.',
  'Envía un recordatorio automático según el intervalo configurado.',
  'Envía un resumen diario de la operación al administrador.',
  'Envía un resumen semanal de la operación al administrador.',
];
const definitions: Array<Pick<AutomationRecipe, 'recipe_id' | 'name' | 'category' | 'event_type' | 'channel_allowed' | 'recipient_target'>> = [
  { recipe_id: 'appointment_confirmation', name: 'Confirmación de reserva', category: 'reservas', event_type: 'appointment.booked', channel_allowed: ['whatsapp'], recipient_target: 'customer' },
  { recipe_id: 'appointment_cancellation', name: 'Aviso de cancelación', category: 'reservas', event_type: 'appointment.cancelled', channel_allowed: ['whatsapp'], recipient_target: 'customer' },
  { recipe_id: 'appointment_no_show', name: 'Aviso de no presentación', category: 'reservas', event_type: 'appointment.no_show', channel_allowed: ['whatsapp', 'email'], recipient_target: 'admin' },
  { recipe_id: 'case_new_request', name: 'Nueva solicitud al equipo', category: 'operacion', event_type: 'case.created', channel_allowed: ['whatsapp', 'email'], recipient_target: 'admin' },
  { recipe_id: 'appointment_review_request', name: 'Pedir evaluación', category: 'postventa', event_type: 'appointment.review_due', channel_allowed: ['whatsapp'], recipient_target: 'customer' },
  { recipe_id: 'customer_maintenance', name: 'Mantención periódica', category: 'postventa', event_type: 'customer.maintenance_due', channel_allowed: ['whatsapp'], recipient_target: 'customer' },
  { recipe_id: 'admin_daily_summary', name: 'Resumen diario', category: 'resumenes', event_type: 'admin.daily_summary_due', channel_allowed: ['whatsapp', 'email'], recipient_target: 'admin' },
  { recipe_id: 'admin_weekly_summary', name: 'Resumen semanal', category: 'resumenes', event_type: 'admin.weekly_summary_due', channel_allowed: ['whatsapp', 'email'], recipient_target: 'admin' },
];
const recipes: AutomationRecipe[] = definitions.map((definition, index) => ({
  ...definition,
  description: descriptions[index],
  trigger_kind: 'event',
  content: '',
  cooldown_seconds: 0,
  parameters: [
    { key: 'channel', label: 'Canal', type: 'channel', required: true, default: definition.channel_allowed[0] },
    ...(definition.recipient_target === 'admin' ? [
      { key: 'recipient_whatsapps', label: 'Teléfonos de WhatsApp', type: 'whatsapp_recipients', required: false, default: null },
      { key: 'recipient_emails', label: 'Correos electrónicos', type: 'email_recipients', required: false, default: null },
    ] : []),
  ],
}));
const installations: AutomationInstallation[] = [
  { id: 1, recipe_id: 'appointment_no_show', parameters: { channel: 'whatsapp', recipient_whatsapps: ['+56912345678', '+56987654321'] }, enabled: true, created_by: 'ana', created_at: null, updated_at: null },
  { id: 2, recipe_id: 'appointment_confirmation', parameters: { channel: 'whatsapp' }, enabled: true, created_by: 'ana', created_at: null, updated_at: null },
  { id: 3, recipe_id: 'case_new_request', parameters: { channel: 'whatsapp' }, enabled: false, created_by: 'ana', created_at: null, updated_at: null },
];

const metaTemplate = (overrides: Partial<MetaTemplateEntry> = {}): MetaTemplateEntry => ({
  id: 1,
  name: 'appointment_confirmation',
  language: 'es',
  category: 'UTILITY',
  status: 'APPROVED',
  meta_template_id: '2230318677827794',
  rejected_reason: null,
  header: 'Confirmación',
  body: 'Hola {{1}}, tu visita es el {{2}}.',
  variable_count: 2,
  last_synced_at: '2026-12-17T12:00:00Z',
  created_at: null,
  updated_at: null,
  missing: false,
  extra: false,
  event: 'appointment.confirmation',
  setting_key: 'notify.confirmation_template_name',
  consumer: 'appointment_confirmation',
  parameters: ['fecha', 'hora'],
  renderer: true,
  registry: { present: false, approved: false, version: null, id: null },
  ...overrides,
});
const syncedTemplates: MetaTemplatesResponse = {
  last_synced_at: '2026-12-17T12:00:00Z',
  templates: [
    metaTemplate(),
    metaTemplate({ id: 2, name: 'appointment_cancellation', category: 'MARKETING', meta_template_id: '1083995451177777', event: 'appointment.cancellation', setting_key: 'notify.cancellation_template_name', consumer: 'appointment_cancellation', registry: { present: true, approved: true, version: 1, id: 5 } }),
    metaTemplate({ id: 3, name: 'appointment_no_show', status: 'PENDING', event: 'appointment.no_show', consumer: 'appointment_no_show', parameters: ['nombre', 'fecha', 'hora'] }),
    metaTemplate({ id: null, name: 'case_new_request', language: null, category: null, status: null, meta_template_id: null, variable_count: null, last_synced_at: null, missing: true, event: 'case.new_request', setting_key: 'notify.case_new_request_template_name', consumer: 'case_new_request', parameters: ['nombre', 'telefono'] }),
    metaTemplate({ id: 4, name: 'emergency_alert', language: null, category: null, status: null, meta_template_id: null, variable_count: null, last_synced_at: null, missing: true, event: null, setting_key: null, consumer: 'emergency', parameters: ['telefono', 'ubicacion', 'contexto'], renderer: false }),
    metaTemplate({ id: 5, name: 'appointment_rescheduled', category: 'MARKETING', meta_template_id: '1103923309199709', event: null, setting_key: null, consumer: 'retired', parameters: ['fecha', 'hora'], renderer: false }),
    metaTemplate({ id: 6, name: 'en_route', event: null, setting_key: 'notify.en_route_template_name', consumer: 'visit_actions', parameters: ['nombre', 'tecnico', 'fecha', 'hora'], renderer: false }),
    metaTemplate({ id: 7, name: 'hello_world', language: 'en_US', category: 'MARKETING', meta_template_id: '999', event: null, setting_key: null, consumer: null, parameters: [], renderer: false, extra: true, variable_count: 0 }),
  ],
};
const notificationAttempt = (overrides: Partial<NotificationOperationAttempt> = {}): NotificationOperationAttempt => ({
  attempt_number: 1,
  status: 'sent',
  error: null,
  external_id: 'wamid.HBgLNTY5MTIzNDU2NzgVAgARGBI5QTdFQjM0QzEyMzQ1',
  provider_status: 'delivered',
  provider_error: null,
  provider_status_at: '2026-12-18T10:00:05Z',
  created_at: '2026-12-18T10:00:00Z',
  ...overrides,
});
const notificationOperation = (overrides: Partial<NotificationOperation> = {}): NotificationOperation => ({
  id: 1,
  recipient: '+56912345678',
  channel: 'whatsapp',
  source_entity: 'test',
  source_id: 'test',
  status: 'sent',
  attempts: 1,
  error: null,
  next_attempt_at: '2026-12-18T10:00:00Z',
  last_attempt_at: '2026-12-18T10:00:00Z',
  delivered_at: '2026-12-18T10:00:05Z',
  provider_status: 'delivered',
  provider_error: null,
  action: null,
  created_at: '2026-12-18T10:00:00Z',
  content: 'Prueba de notificación desde el panel',
  max_attempts: 3,
  provider_status_at: '2026-12-18T10:00:05Z',
  attempts_log: [notificationAttempt()],
  ...overrides,
});
const operations: NotificationOperation[] = [
  notificationOperation(),
  notificationOperation({
    id: 2,
    recipient: 'ops@lumat.cl',
    channel: 'email',
    source_entity: 'appointment',
    source_id: '77',
    status: 'retryable',
    attempts: 2,
    error: 'smtp timeout',
    delivered_at: null,
    provider_status: 'failed',
    provider_error: 'Meta rechazó el mensaje fuera de la ventana de 24 horas',
    action: 'retry',
    created_at: '2026-12-18T09:40:00Z',
    attempts_log: [
      notificationAttempt({ status: 'failed', external_id: null, provider_status: 'failed', provider_error: 'Meta rechazó el mensaje fuera de la ventana de 24 horas', error: 'smtp timeout', created_at: '2026-12-18T09:40:00Z' }),
      notificationAttempt({ attempt_number: 2, status: 'failed', external_id: null, provider_status: null, provider_error: null, error: 'smtp timeout', created_at: '2026-12-18T09:45:00Z' }),
    ],
  }),
  notificationOperation({
    id: 3,
    recipient: 'admin@lumat.cl',
    channel: 'panel',
    source_entity: 'notification_failure',
    source_id: '9',
    status: 'permanently_failed',
    attempts: 3,
    error: 'no destination for panel user',
    delivered_at: null,
    provider_status: null,
    provider_error: null,
    provider_status_at: null,
    action: null,
    created_at: '2026-12-17T18:10:00Z',
    attempts_log: [],
  }),
  notificationOperation({
    id: 4,
    recipient: '+56987654321',
    channel: 'push',
    source_entity: 'case',
    source_id: '310',
    status: 'pending',
    attempts: 0,
    error: null,
    delivered_at: null,
    provider_status: null,
    provider_error: null,
    provider_status_at: null,
    action: null,
    created_at: '2026-12-17T17:00:00Z',
    attempts_log: [],
  }),
  notificationOperation({
    id: 5,
    recipient: '+56900000000',
    channel: 'whatsapp',
    source_entity: 'visit_actions',
    source_id: '3',
    status: 'cancelled',
    attempts: 0,
    error: null,
    delivered_at: null,
    provider_status: null,
    provider_error: null,
    provider_status_at: null,
    action: null,
    created_at: '2026-12-17T16:30:00Z',
    attempts_log: [],
  }),
];
const loadOperations = async () => ({ operations });
const loadEmptyOperations = async (): Promise<NotificationOperationsResponse> => ({ operations: [] });
const loadForbiddenOperations = async (): Promise<NotificationOperationsResponse> => { throw new ApiError(403, 'Forbidden'); };
const authorizedRecipients: AuthorizedTestRecipient[] = [
  { name: 'Guardia', channel: 'whatsapp', recipient: '+56912345678' },
  { name: 'Operaciones', channel: 'email', recipient: 'ops@lumat.cl' },
];
const loadAuthorizedRecipients = async () => ({ recipients: authorizedRecipients });
const loadEmptyAuthorizedRecipients = async () => ({ recipients: [] });
const loadPendingAuthorizedRecipients = () => new Promise<AuthorizedRecipientsResponse>(() => {});
const loadForbiddenAuthorizedRecipients = async (): Promise<AuthorizedRecipientsResponse> => { throw new ApiError(403, 'Forbidden'); };
const loadBrokenAuthorizedRecipients = async (): Promise<AuthorizedRecipientsResponse> => { throw new Error('network'); };
const saveAuthorizedRecipients = async (recipients: AuthorizedTestRecipient[]) => ({ recipients });

const emptyTemplates: MetaTemplatesResponse = { templates: [], last_synced_at: null };
const staleTemplates: MetaTemplatesResponse = { ...syncedTemplates, last_synced_at: '2020-01-01T12:00:00Z' };
const loadRecipes = async () => ({ recipes });
const loadInstallations = async () => ({ installations });
const loadSyncedTemplates = async () => syncedTemplates;
const loadEmptyTemplates = async () => emptyTemplates;
const loadStaleTemplates = async () => staleTemplates;
const loadPendingTemplates = () => new Promise<MetaTemplatesResponse>(() => {});
const loadForbiddenTemplates = async (): Promise<MetaTemplatesResponse> => { throw new ApiError(403, 'Forbidden'); };
const loadBrokenTemplates = async (): Promise<MetaTemplatesResponse> => { throw new Error('network'); };
const syncTemplates = async () => syncedTemplates;
const registerTemplate = async () => ({
  ok: true as const,
  template: { id: 9, event: 'appointment.confirmation', channel: 'whatsapp', locale: 'es', version: 1, content: 'Hola {fecha}, tu visita es el {hora}.', required_variables: ['fecha', 'hora'], approved: true, smtp_allowed: true, created_at: null },
});

const meta = {
  title: 'pages/AutomationRecipesPage',
  component: AutomationRecipesPage,
  parameters: { layout: 'fullscreen' },
  args: { loadNotificationOperations: loadEmptyOperations, loadAuthorizedRecipients, saveAuthorizedRecipients },
} satisfies Meta<typeof AutomationRecipesPage>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Catalog: Story = { args: { loadRecipes, loadInstallations: async () => ({ installations: [] }), loadMetaTemplates: loadSyncedTemplates } };
export const WithInstallations: Story = { args: { loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates } };
export const Templates: Story = {
  args: { initialTab: 'templates', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, syncMetaTemplates: syncTemplates, registerLocalTemplate: registerTemplate },
};
export const TemplatesEmpty: Story = {
  args: { initialTab: 'templates', loadRecipes, loadInstallations, loadMetaTemplates: loadEmptyTemplates, syncMetaTemplates: syncTemplates },
};
export const TemplatesLoading: Story = {
  args: { initialTab: 'templates', loadRecipes, loadInstallations, loadMetaTemplates: loadPendingTemplates },
};
export const TemplatesStale: Story = {
  args: { initialTab: 'templates', loadRecipes, loadInstallations, loadMetaTemplates: loadStaleTemplates, syncMetaTemplates: syncTemplates },
};
export const TemplatesForbidden: Story = {
  args: { initialTab: 'templates', loadRecipes, loadInstallations, loadMetaTemplates: loadForbiddenTemplates },
};
export const TemplatesError: Story = {
  args: { initialTab: 'templates', loadRecipes, loadInstallations, loadMetaTemplates: loadBrokenTemplates },
};
export const Operations: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations },
};
export const OperationsEmpty: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadEmptyOperations },
};
export const OperationsDenied: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadForbiddenOperations },
};
export const OperationsAuthorizedEmpty: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations, loadAuthorizedRecipients: loadEmptyAuthorizedRecipients },
};
export const AuthorizedRecipients: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations },
  play: async () => {
    await userEvent.setup().click(await screen.findByRole('button', { name: /Destinatarios autorizados/ }));
  },
};
export const AuthorizedRecipientsLoading: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations, loadAuthorizedRecipients: loadPendingAuthorizedRecipients },
  play: async () => {
    await userEvent.setup().click(await screen.findByRole('button', { name: /Destinatarios autorizados/ }));
  },
};
export const AuthorizedRecipientsEmpty: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations, loadAuthorizedRecipients: loadEmptyAuthorizedRecipients },
  play: async () => {
    await userEvent.setup().click(await screen.findByRole('button', { name: /Destinatarios autorizados/ }));
  },
};
export const AuthorizedRecipientsError: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations, loadAuthorizedRecipients: loadBrokenAuthorizedRecipients },
  play: async () => {
    await userEvent.setup().click(await screen.findByRole('button', { name: /Destinatarios autorizados/ }));
  },
};
export const AuthorizedRecipientsDenied: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations, loadAuthorizedRecipients: loadForbiddenAuthorizedRecipients },
  play: async () => {
    await userEvent.setup().click(await screen.findByRole('button', { name: /Destinatarios autorizados/ }));
  },
};
export const TestSendEmpty: Story = {
  args: { initialTab: 'operations', loadRecipes, loadInstallations, loadMetaTemplates: loadSyncedTemplates, loadNotificationOperations: loadOperations, loadAuthorizedRecipients: loadEmptyAuthorizedRecipients },
  play: async () => {
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Enviar prueba' }));
  },
};
