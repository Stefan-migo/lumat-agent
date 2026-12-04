import { Bell, CalendarDays, CircleAlert, CircleDollarSign, ShieldAlert, type LucideIcon } from 'lucide-react';
import type { NotificationPreference } from "../types";

export interface NotificationSourcePresentation {
  icon: LucideIcon;
  tone: string;
  label: string;
}

const SOURCE_PRESENTATIONS: Record<string, NotificationSourcePresentation> = {
  appointment: { icon: CalendarDays, tone: 'appointment', label: 'Agenda' },
  emergencia: { icon: ShieldAlert, tone: 'emergency', label: 'Emergencias' },
  cost_alert: { icon: CircleDollarSign, tone: 'cost-alert', label: 'Alertas de costo' },
  notification_failure: { icon: CircleAlert, tone: 'notification-failure', label: 'Fallos de notificación' },
};

export function notificationSourcePresentation(source: string): NotificationSourcePresentation {
  return SOURCE_PRESENTATIONS[source] ?? { icon: Bell, tone: 'default', label: 'Otra notificación' };
}

export function notificationSourceLabel(source: string): string {
  return notificationSourcePresentation(source).label;
}

export function notificationChannelLabel(channel: string | null): string {
  if (!channel) return 'Sin canal';
  const labels: Record<string, string> = { panel: 'Panel', push: 'Notificación push', email: 'Correo electrónico', whatsapp: 'WhatsApp', fallback: 'Canal alternativo' };
  return labels[channel] ?? 'Otro canal';
}

export const NOTIFICATION_CATEGORIES: Array<{ id: string; label: string; events: Array<Pick<NotificationPreference, "event"> & { label: string }> }> = [
  { id: "visits", label: "Visitas", events: [
    { event: "visits.booked", label: "Reservas" },
    { event: "visits.cancelled", label: "Cancelaciones" },
    { event: "visits.rescheduled", label: "Reprogramaciones" },
    { event: "visits.no_show", label: "No presentación" },
  ] },
  { id: "emergency", label: "Emergencias", events: [
    { event: "emergency.detected", label: "Emergencia detectada" },
  ] },
  { id: "cost", label: "Costos", events: [
    { event: "cost.threshold_alert", label: "Alerta de límite de gasto" },
  ] },
  { id: "delivery", label: "Fallos de entrega", events: [
    { event: "notification.delivery_failed", label: "Notificación no entregada" },
  ] },
];

export const allNotificationPreferences = (): NotificationPreference[] => NOTIFICATION_CATEGORIES.flatMap(({ events }) => events.map(({ event }) => ({ event, enabled: true, updated_at: null })));
