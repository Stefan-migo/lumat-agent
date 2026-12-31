import type { Meta, StoryObj } from "@storybook/react";
import type { ReactNode } from "react";
import { CostHistoryCard, type CostHistoryCardProps } from "../../components/domain/CostHistoryCard";
import type { CostHistoryBucket, CostHistoryResponse, CostHistoryRange } from "../../types";
import "../../components/pages/Settings.css";

type Seed = {
  start: string;
  chatbot: number;
  assistant: number;
  other: number;
  meta: number;
  unknown?: number;
};

type Shape = {
  range: CostHistoryRange;
  from: string;
  to: string;
  bucket: CostHistoryBucket;
  previousFrom: string;
  previousTo: string;
  previousTotal: number;
  previousAvailable: boolean;
  lifetime: CostHistoryResponse["lifetime"];
  tokens: CostHistoryResponse["tokens"];
  coverage: CostHistoryResponse["coverage"];
};

const r6 = (value: number) => Math.round(value * 1_000_000) / 1_000_000;

/** Builds a coherent payload: totals and variation are derived from the series,
 *  so dates, buckets, amounts, shares and chart always agree. */
function build(shape: Shape, seeds: Seed[]): CostHistoryResponse {
  const series = seeds.map((seed) => {
    const llm = seed.chatbot + seed.assistant + seed.other;
    return {
      start: seed.start,
      chatbot_usd: r6(seed.chatbot),
      assistant_usd: r6(seed.assistant),
      other_usd: r6(seed.other),
      llm_usd: r6(llm),
      meta_usd: r6(seed.meta),
      total_usd: r6(llm + seed.meta),
      unknown_events: seed.unknown ?? 0,
    };
  });
  const sum = (key: "chatbot_usd" | "assistant_usd" | "other_usd" | "llm_usd" | "meta_usd" | "total_usd") =>
    r6(series.reduce((acc, point) => acc + point[key], 0));
  const totals = {
    chatbot_usd: sum("chatbot_usd"),
    assistant_usd: sum("assistant_usd"),
    other_usd: sum("other_usd"),
    llm_usd: sum("llm_usd"),
    meta_usd: sum("meta_usd"),
    total_usd: sum("total_usd"),
    unknown_events: series.reduce((acc, point) => acc + point.unknown_events, 0),
  };
  const previousTotal = shape.previousAvailable ? shape.previousTotal : 0;
  const delta = shape.previousAvailable && previousTotal > 0
    ? Math.round(((totals.total_usd - previousTotal) / previousTotal) * 1000) / 10
    : null;
  return {
    range: shape.range,
    timezone: "America/Santiago",
    from: shape.from,
    to: shape.to,
    bucket: shape.bucket,
    series,
    totals,
    previous: {
      from: shape.previousFrom,
      to: shape.previousTo,
      total_usd: previousTotal,
      delta_percent: delta,
      available: shape.previousAvailable,
    },
    lifetime: shape.lifetime,
    tokens: shape.tokens,
    coverage: shape.coverage,
  };
}

const baseLifetime: CostHistoryResponse["lifetime"] = {
  total_usd: 42.75,
  llm_usd: 36.4,
  meta_usd: 6.35,
  first_recorded_date: "2026-09-11",
};
const baseTokens: CostHistoryResponse["tokens"] = { prompt: 12000, completion: 4500, partial: true };
const fullCoverage: CostHistoryResponse["coverage"] = {
  history_start: "2026-09-11",
  partial: false,
  unknown_rate_events: 0,
  reconstructed_events: 0,
  includes_legacy: false,
};

/** A full 30-day month; Sundays (6, 13, 20, 27 Dec) have no consumption. */
const monthSeeds: Seed[] = Array.from({ length: 30 }, (_, index) => {
  const day = index + 1;
  const start = `2026-12-${String(day).padStart(2, "0")}`;
  const isSunday = [6, 13, 20, 27].includes(day);
  if (isSunday) return { start, chatbot: 0, assistant: 0, other: 0, meta: 0 };
  const wave = 0.9 + ((day % 7) * 0.12);
  return {
    start,
    chatbot: 0.34 * wave,
    assistant: 0.11 * wave,
    other: day % 5 === 0 ? 0.03 : 0,
    meta: 0.02 + (day % 4) * 0.01,
  };
});

/** A complete 7-day week. */
const weekSeeds: Seed[] = Array.from({ length: 7 }, (_, index) => {
  const day = 24 + index;
  const start = `2026-12-${String(day).padStart(2, "0")}`;
  const wave = 0.85 + index * 0.09;
  return {
    start,
    chatbot: 0.41 * wave,
    assistant: 0.13 * wave,
    other: index === 3 ? 0.04 : 0,
    meta: 0.03,
  };
});

/** A complete 12-month year. */
const yearSeeds: Seed[] = Array.from({ length: 12 }, (_, index) => {
  const month = index + 1;
  const start = `2026-${String(month).padStart(2, "0")}-01`;
  const wave = 0.8 + ((month % 5) * 0.14);
  return {
    start,
    chatbot: 9.4 * wave,
    assistant: 3.1 * wave,
    other: month % 4 === 0 ? 0.6 : 0,
    meta: 1.2 + (month % 3) * 0.25,
  };
});

const monthResponse = build(
  {
    range: "month",
    from: "2026-12-01",
    to: "2026-12-30",
    bucket: "day",
    previousFrom: "2026-11-01",
    previousTo: "2026-11-30",
    previousTotal: 9.62,
    previousAvailable: true,
    lifetime: baseLifetime,
    tokens: baseTokens,
    coverage: fullCoverage,
  },
  monthSeeds,
);

const weekResponse = build(
  {
    range: "week",
    from: "2026-12-24",
    to: "2026-12-30",
    bucket: "day",
    previousFrom: "2026-12-17",
    previousTo: "2026-12-23",
    previousTotal: 3.11,
    previousAvailable: true,
    lifetime: baseLifetime,
    tokens: baseTokens,
    coverage: fullCoverage,
  },
  weekSeeds,
);

const yearResponse = build(
  {
    range: "year",
    from: "2026-01-01",
    to: "2026-12-30",
    bucket: "month",
    previousFrom: "2025-01-01",
    previousTo: "2025-12-30",
    previousTotal: 0,
    // History starts in January 2026: a 2025 comparison is not available.
    previousAvailable: false,
    lifetime: { total_usd: 179.45, llm_usd: 162.05, meta_usd: 17.4, first_recorded_date: "2026-01-01" },
    tokens: baseTokens,
    coverage: { ...fullCoverage, history_start: "2026-01-01" },
  },
  yearSeeds,
);

const partialResponse = build(
  {
    range: "month",
    from: "2026-08-01",
    to: "2026-08-31",
    bucket: "day",
    previousFrom: "2026-07-02",
    previousTo: "2026-07-31",
    previousTotal: 0,
    previousAvailable: false,
    lifetime: { total_usd: 12.5, llm_usd: 10.0, meta_usd: 2.5, first_recorded_date: "2026-08-15" },
    tokens: { prompt: 8000, completion: 2500, partial: true },
    coverage: {
      history_start: "2026-08-15",
      partial: true,
      unknown_rate_events: 3,
      reconstructed_events: 2,
      includes_legacy: true,
    },
  },
  [
    { start: "2026-08-15", chatbot: 0.05, assistant: 0.02, other: 0, meta: 0.01 },
    { start: "2026-08-16", chatbot: 0.2, assistant: 0.05, other: 0, meta: 0.02, unknown: 2 },
    { start: "2026-08-17", chatbot: 0.3, assistant: 0.1, other: 0, meta: 0.03, unknown: 1 },
    { start: "2026-08-18", chatbot: 0, assistant: 0, other: 0, meta: 0 },
    { start: "2026-08-19", chatbot: 0.18, assistant: 0.06, other: 0, meta: 0.02 },
  ],
);

const emptyResponse = build(
  {
    range: "month",
    from: "2026-12-01",
    to: "2026-12-30",
    bucket: "day",
    previousFrom: "2026-11-01",
    previousTo: "2026-11-30",
    previousTotal: 0,
    previousAvailable: false,
    lifetime: { total_usd: 0, llm_usd: 0, meta_usd: 0, first_recorded_date: null },
    tokens: { prompt: 0, completion: 0, partial: true },
    coverage: {
      history_start: null,
      partial: false,
      unknown_rate_events: 0,
      reconstructed_events: 0,
      includes_legacy: false,
    },
  },
  [],
);

function StoryFrame({ children }: { children: ReactNode }) {
  return <div className="settings-page settings-costs" style={{ maxWidth: "60rem" }}>{children}</div>;
}

const resolveWith = (response: CostHistoryResponse): CostHistoryCardProps["fetchHistory"] => (range) =>
  Promise.resolve({ ...response, range });

const meta = {
  title: "domain/CostHistoryCard",
  component: CostHistoryCard,
  parameters: {
    panelShell: false,
    docs: {
      description: {
        component:
          "Tarjeta `Histórico de gasto` de Configuración → Costos (F4.2, S7-S13). Muestra gasto estimado por periodo en la zona horaria del negocio, comparación con el periodo anterior, acumulado, gráfico de barras con tabla equivalente para lectores de pantalla, desglose por origen y notas de cobertura. Los valores son estimaciones internas, no cobros del proveedor. Los datos de cada story son sintéticos y coherentes: totales, variación y participación se derivan de la serie.",
      },
    },
  },
  excludeStories: ["StoryFrame"],
} satisfies Meta<typeof CostHistoryCard>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Data: Story = {
  render: () => <StoryFrame><CostHistoryCard fetchHistory={resolveWith(monthResponse)} /></StoryFrame>,
};

export const Week: Story = {
  render: () => <StoryFrame><CostHistoryCard fetchHistory={resolveWith(weekResponse)} /></StoryFrame>,
};

export const Year: Story = {
  render: () => <StoryFrame><CostHistoryCard fetchHistory={resolveWith(yearResponse)} /></StoryFrame>,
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
