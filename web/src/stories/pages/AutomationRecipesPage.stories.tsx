import type { Meta, StoryObj } from '@storybook/react';
import { AutomationRecipesPage } from '../../components/pages/AutomationRecipesPage';
import type { AutomationInstallation, AutomationRecipe } from '../../types';

const descriptions = [
  'Envía un mensaje automático al confirmar una reserva.',
  'Notifica automáticamente al cancelar una visita.',
  'Informa automáticamente al reprogramar una visita.',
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
  { recipe_id: 'appointment_rescheduled', name: 'Reprogramación de visita', category: 'reservas', event_type: 'appointment.rescheduled', channel_allowed: ['whatsapp'], recipient_target: 'customer' },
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
const loadRecipes = async () => ({ recipes });
const loadInstallations = async () => ({ installations });

const meta = { title: 'pages/AutomationRecipesPage', component: AutomationRecipesPage, parameters: { layout: 'fullscreen' } } satisfies Meta<typeof AutomationRecipesPage>;
export default meta;
type Story = StoryObj<typeof meta>;
export const Catalog: Story = { args: { loadRecipes, loadInstallations: async () => ({ installations: [] }) } };
export const WithInstallations: Story = { args: { loadRecipes, loadInstallations } };
