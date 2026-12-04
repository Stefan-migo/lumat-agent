import { useState } from "react";
import type { Meta, StoryObj } from "@storybook/react";
import type { PanelNotification } from "../../types";
import { NotificationCenter } from "../../components/pages/NotificationCenter";

const notifications: PanelNotification[] = [
  { id: 1, user_id: 1, operation_id: 1, title: "Nueva visita agendada", content: "Reparación de calefón el 15 de julio a las 09:00 con el técnico asignado.", source: "appointment", source_entity: "appointment", source_id: "9", channel: "panel", status: "sent", read_at: null, created_at: "2026-09-03T12:00:00Z" },
  { id: 2, user_id: 1, operation_id: 2, title: "Emergencia detectada", content: "El cliente reporta olor a gas en la cocina. Revisar la conversación cuanto antes.", source: "emergencia", source_entity: "conversation", source_id: "22", channel: "panel", status: "sent", read_at: null, created_at: "2026-09-03T11:40:00Z" },
  { id: 3, user_id: 1, operation_id: 3, title: "Costo cercano al límite", content: "El gasto del proyecto alcanzó el 85% del umbral configurado.", source: "cost_alert", source_entity: null, source_id: null, channel: "panel", status: "sent", read_at: null, created_at: "2026-09-03T10:15:00Z" },
  { id: 4, user_id: 1, operation_id: 4, title: "Falló el envío de un aviso", content: "Entrega permanente fallida para el recordatorio de la visita 12.", source: "notification_failure", source_entity: null, source_id: null, channel: "panel", status: "sent", read_at: "2026-09-03T09:00:00Z", created_at: "2026-09-03T08:55:00Z" },
];

/** The page keeps one filter state, exactly as the shell drives it. */
function NotificationCenterHarness({ initialUnreadOnly }: { initialUnreadOnly: boolean }) {
  const [unreadOnly, setUnreadOnly] = useState(initialUnreadOnly);
  return (
    <NotificationCenter
      notifications={notifications}
      state={{ status: "ready", unread: 3 }}
      unreadOnly={unreadOnly}
      onUnreadOnlyChange={setUnreadOnly}
      onMarkRead={() => undefined}
      pendingReadIds={[]}
      readErrors={{}}
      onOpenNotification={() => undefined}
    />
  );
}

const meta = {
  title: "pages/NotificationCenter",
  parameters: {
    layout: "fullscreen",
    docs: {
      description: {
        component:
          "Centro de notificaciones: destino único en todos los anchos. Las pestañas Todas / No leídas coinciden con el popover de escritorio y fuente y canal quedan por debajo de título, contenido y fecha.",
      },
    },
  },
  excludeStories: ["NotificationCenterAll", "NotificationCenterUnread"],
} satisfies Meta;

export default meta;
type Story = StoryObj<typeof meta>;

export function NotificationCenterAll() {
  return <NotificationCenterHarness initialUnreadOnly={false} />;
}

export function NotificationCenterUnread() {
  return <NotificationCenterHarness initialUnreadOnly />;
}

export const Default: Story = { render: () => <NotificationCenterAll /> };
export const UnreadFilter: Story = { render: () => <NotificationCenterUnread /> };
