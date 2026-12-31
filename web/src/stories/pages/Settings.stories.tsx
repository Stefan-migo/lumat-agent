import type { Meta, StoryObj } from "@storybook/react";
import { useEffect } from "react";
import { Settings, type SettingsState } from "../../components/pages/Settings";
import { PushSettings } from "../../components/pages/PushSettings";
import { BackupsPanel, type BackupsPanelProps } from "../../components/pages/BackupsPanel";
import { settings } from "./_shared/mockData/settings";
import {
  backupsErrorMessage,
  backupsGenerationFailedStatus,
  backupsHistoryStatus,
  backupsPartialStatus,
  backupsStaleStatus,
  backupsStatus,
  backupsUnavailableStatus,
  backupsUnconfiguredStatus,
} from "./_shared/mockData/backups";
import type { AssistantCapabilities, CostHistoryRange, CostHistoryResponse } from "../../types";

const capabilities: AssistantCapabilities = {
  tools: [
    { name: "agenda.consultar", description: "Consulta horarios", read_only: true, write: false },
    { name: "kb.retrieve", description: "Busca información en documentos", read_only: true, write: false },
    { name: "agenda.crear_visita", description: "Agenda una visita", read_only: false, write: true },
  ],
  personas: ["Cercana"],
  prompts: ["Atención inicial"],
  kb_available: true,
  memory_available: true,
};

/** Settings page body grouped by business consequence (design §Configuración).
 *  Plain-Spanish effect explanations precede every input; each independently
 *  persisted group has ONE save action; advanced `category=mode` syntax is
 *  separated, explained, and validated before saving; the Spend snapshot uses
 *  a numeric DataTable with tabular/right-aligned numerals (DS-UI-TABLES).
 *  Exported for tests; hidden from the addons panel. */
export type { SettingsState };

export function SettingsView({ state = "ready" }: { state?: SettingsState }) {
  return <Settings data={settings} state={state} capabilities={capabilities} />;
}

export function BackupsView({ status = backupsStatus, ...props }: BackupsPanelProps = {}) {
  return <BackupsPanel status={status} {...props} />;
}

const meta = {
  title: "pages/Settings",
  parameters: {
    layout: "fullscreen",
    docs: {
      description: {
        component:
          'Panel de configuración agrupado por consecuencia de negocio, con explicaciones en español, una acción de guardado por grupo persistido, sintaxis avanzada separada/validada y gasto en tabla numérica (DS-UI-COPY/STATES/TABLES).\n\n' +
          "**Uso** — el administrador de la configuración.\n" +
          "**Estados** — listo, guardado, guardando, validación, error de servidor y datos obsoletos.\n" +
          "**Respaldos** — matriz completa: sin configurar, asistente de clave inicial/generación/custodia, operativo, historial, reautenticación de descarga, error de descarga, rotación, pérdida de clave, atrasado, no disponible, fallo de generación, parcial, error, denegado, bloqueado y cargando.\n" +
          "**Fuente** — mock page-first con la forma del serializer productivo; el wiring de producción no cambia.",
      },
    },
  },
  excludeStories: ["SettingsView", "BackupsView"],
} satisfies Meta;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  render: () => <SettingsView />,
};

export const Saved: Story = { render: () => <SettingsView state="saved" /> };
export const Saving: Story = { render: () => <SettingsView state="saving" /> };
export const Validation: Story = { render: () => <SettingsView state="validation" /> };
export const ServerError: Story = { render: () => <SettingsView state="server-error" /> };
export const Stale: Story = { render: () => <SettingsView state="stale" /> };

export const PushPermission: Story = {
  render: () => <PushSettings embedded supported />,
};

export const PushFallback: Story = {
  render: () => <PushSettings embedded supported={false} />,
};

export const Backups: Story = {
  render: () => <BackupsView />,
};

export const BackupsUnconfigured: Story = {
  render: () => <BackupsView status={backupsUnconfiguredStatus} />,
};

export const BackupsKeyWizard: Story = {
  render: () => <BackupsView status={backupsUnconfiguredStatus} initialWizard={{}} />,
};

export const BackupsKeyWizardGenerated: Story = {
  render: () => <BackupsView status={backupsUnconfiguredStatus} initialWizard={{ generated: true }} />,
};

export const BackupsKeyWizardCustody: Story = {
  render: () => <BackupsView status={backupsUnconfiguredStatus} initialWizard={{ generated: true, downloaded: true, custodyConfirmed: true }} />,
};

export const BackupsHistory: Story = {
  render: () => <BackupsView status={backupsHistoryStatus} />,
};

export const BackupsDownloadReauth: Story = {
  render: () => <BackupsView status={backupsStatus} initialDownload={{ backupId: "2" }} />,
};

export const BackupsDownloadError: Story = {
  render: () => (
    <BackupsView
      status={backupsStatus}
      initialDownload={{ backupId: "2", confirmed: true, error: "La autorización de descarga expiró o ya fue utilizada. Intenta nuevamente." }}
    />
  ),
};

export const BackupsRotation: Story = {
  render: () => <BackupsView status={backupsStatus} initialWizard={{ rotate: true, generated: true, downloaded: true, custodyConfirmed: true }} />,
};

export const BackupsKeyLossGuidance: Story = {
  render: () => <BackupsView status={backupsStatus} initialGuideOpen />,
};

export const BackupsStale: Story = {
  render: () => <BackupsView status={backupsStaleStatus} />,
};

export const BackupsUnavailable: Story = {
  render: () => <BackupsView status={backupsUnavailableStatus} />,
};

export const BackupsGenerationFailed: Story = {
  render: () => <BackupsView status={backupsGenerationFailedStatus} />,
};

export const BackupsPartial: Story = {
  render: () => <BackupsView status={backupsPartialStatus} />,
};

export const BackupsError: Story = {
  render: () => <BackupsView state="error" errorMessage={backupsErrorMessage} />,
};

export const BackupsDenied: Story = {
  render: () => <BackupsView state="denied" />,
};

export const BackupsLocked: Story = {
  render: () => <BackupsView state="locked" />,
};

export const BackupsLoading: Story = {
  render: () => <BackupsView state="loading" />,
};


/** Synthetic cost-history payload for the integrated Configuración -> Costos
 *  capture: a complete 30-day month (Sundays without consumption), with totals
 *  and variation derived from the series so every number agrees. */
const COSTS_STORY_RANGE: CostHistoryRange = "month";

const costsHistoryResponse: CostHistoryResponse = (() => {
  const r6 = (value: number) => Math.round(value * 1_000_000) / 1_000_000;
  const series = Array.from({ length: 30 }, (_, index) => {
    const day = index + 1;
    const start = `2026-12-${String(day).padStart(2, "0")}`;
    if ([6, 13, 20, 27].includes(day)) {
      return { start, chatbot_usd: 0, assistant_usd: 0, other_usd: 0, llm_usd: 0, meta_usd: 0, total_usd: 0, unknown_events: 0 };
    }
    const wave = 0.9 + ((day % 7) * 0.12);
    const chatbot = r6(0.34 * wave);
    const assistant = r6(0.11 * wave);
    const other = day % 5 === 0 ? 0.03 : 0;
    const meta = r6(0.02 + (day % 4) * 0.01);
    const llm = r6(chatbot + assistant + other);
    return { start, chatbot_usd: chatbot, assistant_usd: assistant, other_usd: other, llm_usd: llm, meta_usd: meta, total_usd: r6(llm + meta), unknown_events: 0 };
  });
  const sum = (key: "chatbot_usd" | "assistant_usd" | "other_usd" | "llm_usd" | "meta_usd" | "total_usd") =>
    r6(series.reduce((acc, point) => acc + point[key], 0));
  const totals = {
    chatbot_usd: sum("chatbot_usd"), assistant_usd: sum("assistant_usd"), other_usd: sum("other_usd"),
    llm_usd: sum("llm_usd"), meta_usd: sum("meta_usd"), total_usd: sum("total_usd"), unknown_events: 0,
  };
  const previousTotal = 9.62;
  return {
    range: COSTS_STORY_RANGE,
    timezone: "America/Santiago",
    from: "2026-12-01",
    to: "2026-12-30",
    bucket: "day" as const,
    series,
    totals,
    previous: {
      from: "2026-11-01", to: "2026-11-30", total_usd: previousTotal,
      delta_percent: Math.round(((totals.total_usd - previousTotal) / previousTotal) * 1000) / 10,
      available: true,
    },
    lifetime: { total_usd: 42.75, llm_usd: 36.4, meta_usd: 6.35, first_recorded_date: "2026-09-11" },
    tokens: { prompt: 12000, completion: 4500, partial: true },
    coverage: { history_start: "2026-09-11", partial: false, unknown_rate_events: 0, reconstructed_events: 0, includes_legacy: false },
  };
})();

/** Stubs only the cost-history endpoint so the integrated page renders real data. */
function CostsHistoryApiStub() {
  useEffect(() => {
    const original = window.fetch;
    window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes("/panel/api/costs/history")) {
        const query = new URLSearchParams(url.split("?")[1] ?? "");
        const range = (query.get("range") ?? "month") as CostHistoryRange;
        const body: CostHistoryResponse = {
          ...costsHistoryResponse,
          range,
          from: range === "custom" ? query.get("from") ?? costsHistoryResponse.from : costsHistoryResponse.from,
          to: range === "custom" ? query.get("to") ?? costsHistoryResponse.to : costsHistoryResponse.to,
        };
        return Promise.resolve(
          new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }),
        );
      }
      return original(input, init);
    };
    return () => { window.fetch = original; };
  }, []);
  return null;
}

export const Costs: Story = {
  render: () => (
    <>
      <CostsHistoryApiStub />
      <SettingsView />
    </>
  ),
};
