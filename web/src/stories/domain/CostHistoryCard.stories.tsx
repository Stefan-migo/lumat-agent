import type { Meta, StoryObj } from "@storybook/react";
import type { ReactNode } from "react";
import { CostHistoryCard, type CostHistoryCardProps } from "../../components/domain/CostHistoryCard";
import type { CostHistoryResponse } from "../../types";
import "../../components/pages/Settings.css";

const dataResponse: CostHistoryResponse = {
  range: "month",
  timezone: "America/Santiago",
  from: "2026-12-01",
  to: "2026-12-30",
  bucket: "day",
  series: [
    { start: "2026-12-01", chatbot_usd: 0.3, assistant_usd: 0.1, other_usd: 0.05, llm_usd: 0.45, meta_usd: 0.05, total_usd: 0.5, unknown_events: 0 },
    { start: "2026-12-02", chatbot_usd: 0.6, assistant_usd: 0.2, other_usd: 0.0, llm_usd: 0.8, meta_usd: 0.1, total_usd: 0.9, unknown_events: 0 },
    { start: "2026-12-03", chatbot_usd: 0.45, assistant_usd: 0.15, other_usd: 0.02, llm_usd: 0.62, meta_usd: 0.08, total_usd: 0.7, unknown_events: 0 },
  ],
  totals: { chatbot_usd: 1.35, assistant_usd: 0.45, other_usd: 0.07, llm_usd: 1.87, meta_usd: 0.23, total_usd: 2.1, unknown_events: 0 },
  previous: { from: "2026-11-01", to: "2026-11-30", total_usd: 1.5, delta_percent: 40.0, available: true },
  lifetime: { total_usd: 12.5, llm_usd: 10.0, meta_usd: 2.5, first_recorded_date: "2026-09-11" },
  tokens: { prompt: 12000, completion: 4500, partial: true },
  coverage: { history_start: "2026-09-11", partial: false, unknown_rate_events: 0, reconstructed_events: 0, includes_legacy: false },
};

const partialResponse: CostHistoryResponse = {
  ...dataResponse,
  from: "2026-08-01",
  to: "2026-08-31",
  series: [
    { start: "2026-08-16", chatbot_usd: 0.2, assistant_usd: 0.05, other_usd: 0, llm_usd: 0.25, meta_usd: 0.02, total_usd: 0.27, unknown_events: 2 },
    { start: "2026-08-17", chatbot_usd: 0.3, assistant_usd: 0.1, other_usd: 0, llm_usd: 0.4, meta_usd: 0.03, total_usd: 0.43, unknown_events: 1 },
  ],
  totals: { chatbot_usd: 0.5, assistant_usd: 0.15, other_usd: 0, llm_usd: 0.65, meta_usd: 0.05, total_usd: 0.7, unknown_events: 3 },
  previous: { from: "2026-07-02", to: "2026-07-31", total_usd: 0, delta_percent: null, available: false },
  tokens: { prompt: 8000, completion: 2500, partial: true },
  coverage: { history_start: "2026-08-15", partial: true, unknown_rate_events: 3, reconstructed_events: 2, includes_legacy: true },
};

const emptyResponse: CostHistoryResponse = {
  ...dataResponse,
  series: [],
  totals: { chatbot_usd: 0, assistant_usd: 0, other_usd: 0, llm_usd: 0, meta_usd: 0, total_usd: 0, unknown_events: 0 },
  previous: { from: "2026-11-01", to: "2026-11-30", total_usd: 0, delta_percent: null, available: false },
  lifetime: { total_usd: 0, llm_usd: 0, meta_usd: 0, first_recorded_date: null },
  tokens: { prompt: 0, completion: 0, partial: true },
  coverage: { history_start: null, partial: false, unknown_rate_events: 0, reconstructed_events: 0, includes_legacy: false },
};

function StoryFrame({ children }: { children: ReactNode }) {
  return <div className="settings-page settings-costs" style={{ maxWidth: "60rem" }}>{children}</div>;
}

const resolveWith = (response: CostHistoryResponse): CostHistoryCardProps["fetchHistory"] => () => Promise.resolve(response);

const meta = {
  title: "domain/CostHistoryCard",
  component: CostHistoryCard,
  parameters: {
    panelShell: false,
    docs: {
      description: {
        component:
          "Tarjeta `Histórico de gasto` de Configuración → Costos (F4.2, S7-S13). Muestra gasto estimado por periodo en la zona horaria del negocio, comparación con el periodo anterior, acumulado, gráfico de barras con tabla equivalente para lectores de pantalla, desglose por origen y notas de cobertura. Los valores son estimaciones internas, no cobros del proveedor.",
      },
    },
  },
  excludeStories: ["StoryFrame"],
} satisfies Meta<typeof CostHistoryCard>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Data: Story = {
  render: () => <StoryFrame><CostHistoryCard fetchHistory={resolveWith(dataResponse)} /></StoryFrame>,
};

export const Empty: Story = {
  render: () => <StoryFrame><CostHistoryCard fetchHistory={resolveWith(emptyResponse)} /></StoryFrame>,
};

export const Error: Story = {
  render: () => (
    <StoryFrame>
      <CostHistoryCard fetchHistory={() => Promise.reject(new globalThis.Error("No disponible"))} />
    </StoryFrame>
  ),
};

export const PartialCoverage: Story = {
  render: () => <StoryFrame><CostHistoryCard fetchHistory={resolveWith(partialResponse)} /></StoryFrame>,
};

export const Loading: Story = {
  render: () => (
    <StoryFrame>
      <CostHistoryCard fetchHistory={() => new Promise<CostHistoryResponse>(() => {})} />
    </StoryFrame>
  ),
};
