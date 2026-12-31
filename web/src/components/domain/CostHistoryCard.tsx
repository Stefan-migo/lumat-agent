import { useCallback, useState } from "react";
import { Coins, History, Info } from "lucide-react";
import { apiFetch } from "../../api";
import { useAsyncData } from "../../hooks/useAsyncData";
import type {
  CostHistoryBucket,
  CostHistoryPoint,
  CostHistoryRange,
  CostHistoryResponse,
} from "../../types";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Input } from "../primitives/Input";
import { Skeleton } from "../primitives/Skeleton";
import { EmptyState } from "../shared/EmptyState";
import { StateMessage } from "../shared/StateMessage";

export interface CostHistoryCardProps {
  /** Injectable transport for stories/tests; production uses `apiFetch`. */
  fetchHistory?: (
    range: CostHistoryRange,
    dates?: { from: string; to: string },
  ) => Promise<CostHistoryResponse>;
}

const PERIOD_OPTIONS: ReadonlyArray<{ value: CostHistoryRange; label: string }> = [
  { value: "day", label: "Hoy" },
  { value: "week", label: "Semana" },
  { value: "month", label: "Mes" },
  { value: "year", label: "Año" },
  { value: "custom", label: "Personalizado" },
];

const RANGE_HELP: Record<CostHistoryRange, string> = {
  day: "Hoy: el día en curso en la zona horaria del negocio, agrupado por hora.",
  week: "Semana: los últimos 7 días hasta hoy, agrupados por día.",
  month: "Mes: desde el día 1 del mes en curso hasta hoy, agrupado por día.",
  year: "Año: desde el 1 de enero del año en curso hasta hoy, agrupado por mes.",
  custom: "Rango personalizado: fechas inclusivas en la zona horaria del negocio, agrupado por día, semana o mes según su extensión.",
};

const BUCKET_HELP: Record<CostHistoryBucket, string> = {
  hour: "Barras por hora local del negocio.",
  day: "Barras por día local del negocio.",
  week: "Barras por semana local (lunes a domingo).",
  month: "Barras por mes local del negocio.",
};

const BUCKET_CAPTION: Record<CostHistoryBucket, string> = {
  hour: "Serie por hora del gasto estimado",
  day: "Serie diaria del gasto estimado",
  week: "Serie semanal del gasto estimado",
  month: "Serie mensual del gasto estimado",
};

const MONTHS_SHORT = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

async function defaultFetchHistory(
  range: CostHistoryRange,
  dates?: { from: string; to: string },
): Promise<CostHistoryResponse> {
  const params = new URLSearchParams({ range });
  if (range === "custom" && dates) {
    params.set("from", dates.from);
    params.set("to", dates.to);
  }
  return apiFetch<CostHistoryResponse>(`/panel/api/costs/history?${params.toString()}`);
}

function isValidDateInput(value: string): boolean {
  return DATE_PATTERN.test(value) && !Number.isNaN(Date.parse(`${value}T00:00:00Z`));
}

function parseDate(value: string): { year: number; month: number; day: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!match) return null;
  return { year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) };
}

function formatDate(value: string | null | undefined): string {
  if (!value) return "";
  const parts = parseDate(value);
  if (!parts) return value;
  return `${parts.day} ${MONTHS_SHORT[parts.month - 1] ?? parts.month} ${parts.year}`;
}

function formatBucketLabel(start: string, bucket: CostHistoryBucket): string {
  if (bucket === "hour") {
    const match = /T(\d{2}):/.exec(start);
    return `${formatDate(start)}${match ? ` ${match[1]}:00` : ""}`;
  }
  return formatDate(start);
}

function formatAxisLabel(start: string, bucket: CostHistoryBucket): string {
  const parts = parseDate(start);
  if (!parts) return start;
  const month = MONTHS_SHORT[parts.month - 1] ?? String(parts.month);
  if (bucket === "month") return `${month} ${parts.year}`;
  if (bucket === "hour") {
    const match = /T(\d{2}):/.exec(start);
    return match ? `${match[1]}:00` : start;
  }
  return `${parts.day} ${month}`;
}

function formatUsd(value: number): string {
  return `USD ${value.toFixed(4)}`;
}

function formatCompactUsd(value: number): string {
  if (value === 0) return "0";
  if (value < 0.01) return value.toFixed(4);
  if (value < 1) return value.toFixed(3);
  if (value < 10) return value.toFixed(2);
  return value.toFixed(1);
}

function formatDelta(delta: number): string {
  return `${delta > 0 ? "+" : ""}${delta.toFixed(1)}%`;
}

function formatShare(value: number, total: number): string {
  if (!Number.isFinite(total) || total <= 0) return "No disponible";
  return `${((value / total) * 100).toFixed(1)}%`;
}

function isEmptyHistory(data: CostHistoryResponse): boolean {
  const totals = data.totals;
  const hasAmount = totals.total_usd > 0 || totals.llm_usd > 0 || totals.meta_usd > 0
    || totals.chatbot_usd > 0 || totals.assistant_usd > 0 || totals.other_usd > 0;
  const hasUnknown = (totals.unknown_events ?? 0) > 0 || (data.coverage.unknown_rate_events ?? 0) > 0;
  const hasReconstructed = (data.coverage.reconstructed_events ?? 0) > 0;
  const hasTokens = Boolean(data.tokens && (data.tokens.prompt > 0 || data.tokens.completion > 0));
  return !hasAmount && !hasUnknown && !hasReconstructed && !hasTokens;
}

function BreakdownRow({
  label,
  amount,
  share,
  emphasis = false,
}: {
  label: string;
  amount: string;
  share: string;
  emphasis?: boolean;
}) {
  return (
    <tr className={emphasis ? "cost-history__breakdown-row cost-history__breakdown-row--total" : "cost-history__breakdown-row"}>
      <th scope="row">{label}</th>
      <td className="cost-history__numeric">{amount}</td>
      <td className="cost-history__numeric">{share}</td>
    </tr>
  );
}

function SeriesChart({ data }: { data: CostHistoryResponse }) {
  const max = Math.max(...data.series.map((point) => point.total_usd), 0);
  const dense = data.series.length > 16;
  // Monthly labels ("ene 2026") never fit inside a per-bar column on narrow
  // screens, so monthly series use the distributed axis too.
  const distributedAxis = dense || data.bucket === "month";
  const labelStep = Math.max(1, Math.ceil(data.series.length / 6));
  const showValues = data.series.length <= 14;
  const manyValues = data.series.length > 7;
  const axisTicks = distributedAxis
    ? Array.from(
        new Set([
          0,
          Math.floor((data.series.length - 1) / 3),
          Math.floor(((data.series.length - 1) * 2) / 3),
          data.series.length - 1,
        ]),
      ).map((index) => ({ index, label: formatAxisLabel(data.series[index].start, data.bucket) }))
    : [];
  return (
    <section className="cost-history__chart-section" aria-labelledby="cost-history-chart-title">
      <div className="cost-history__section-head">
        <h3 id="cost-history-chart-title">Evolución del gasto estimado</h3>
        <span className="cost-history__chart-meta">
          {BUCKET_HELP[data.bucket]} Máximo: {max > 0 || data.totals.unknown_events === 0 ? formatUsd(max) : "Sin tarifa"}
        </span>
      </div>
      <div
        className="cost-history__chart"
        aria-hidden="true"
        data-dense={dense ? "true" : undefined}
        data-distributed={distributedAxis ? "true" : undefined}
        data-many-values={manyValues ? "true" : undefined}
      >
        <div className="cost-history__bars">
          {data.series.map((point, index) => {
            const height = max > 0 ? (point.total_usd / max) * 100 : 0;
            const visibleValue = point.total_usd > 0 && showValues;
            // S12: an amount that is only unknown-rate events must never be
            // presented as a $0 cost.
            const unknownOnly = point.total_usd === 0 && point.unknown_events > 0;
            const pointAmount = unknownOnly ? "Sin tarifa" : formatUsd(point.total_usd);
            return (
              <div
                className="cost-history__bar-column"
                key={point.start}
                title={`${formatBucketLabel(point.start, data.bucket)}: ${pointAmount}`}
              >
                <span className="cost-history__bar-value">
                  {visibleValue ? formatCompactUsd(point.total_usd) : ""}
                </span>
                <span className="cost-history__bar-track">
                  <span
                    className={`cost-history__bar${point.total_usd > 0 ? " is-nonzero" : ""}`}
                    style={{ height: `${Math.max(height, point.total_usd > 0 ? 4 : 0)}%` }}
                  />
                </span>
                <span className="cost-history__bar-label">
                  {distributedAxis
                    ? ""
                    : index % labelStep === 0 || index === data.series.length - 1
                      ? formatAxisLabel(point.start, data.bucket)
                      : ""}
                </span>
              </div>
            );
          })}
        </div>
        {distributedAxis ? (
          <div className="cost-history__axis">
            {axisTicks.map((tick) => (
              <span key={tick.index}>{tick.label}</span>
            ))}
          </div>
        ) : null}
      </div>
      {/* The accessible table is wrapped in a visually-hidden block box: a
          <table> carrying .visually-hidden expands to its min-content width
          and creates page-level horizontal overflow (F4 refinement). */}
      <div className="visually-hidden">
      <table className="cost-history__series-table">
        <caption>{`${BUCKET_CAPTION[data.bucket]} (del ${formatDate(data.from)} al ${formatDate(data.to)})`}</caption>
        <thead>
          <tr>
            <th scope="col">Periodo</th>
            <th scope="col">Chatbot WhatsApp (USD)</th>
            <th scope="col">Asistente interno (USD)</th>
            <th scope="col">Otros procesos LLM (USD)</th>
            <th scope="col">Subtotal LLM (USD)</th>
            <th scope="col">Tarifas Meta / WhatsApp (USD)</th>
            <th scope="col">Total estimado (USD)</th>
            <th scope="col">Eventos sin tarifa</th>
          </tr>
        </thead>
        <tbody>
          {data.series.map((point: CostHistoryPoint) => (
            <tr key={point.start}>
              <th scope="row">{formatBucketLabel(point.start, data.bucket)}</th>
              <td>{formatUsd(point.chatbot_usd)}</td>
              <td>{formatUsd(point.assistant_usd)}</td>
              <td>{formatUsd(point.other_usd)}</td>
              <td>{formatUsd(point.llm_usd)}</td>
              <td>{formatUsd(point.meta_usd)}</td>
              <td>
                {point.total_usd === 0 && point.unknown_events > 0 ? "Sin tarifa" : formatUsd(point.total_usd)}
              </td>
              <td>{point.unknown_events}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </section>
  );
}

function Breakdown({ data, unknownEvents }: { data: CostHistoryResponse; unknownEvents: number }) {
  const totals = data.totals;
  const unknownWithoutKnown = unknownEvents > 0 && totals.total_usd === 0;
  const totalKnown = totals.total_usd;
  const amount = (value: number, affectedByUnknown = true) =>
    unknownWithoutKnown && affectedByUnknown ? "No disponible" : formatUsd(value);
  const share = (value: number, affectedByUnknown = true) =>
    unknownWithoutKnown && affectedByUnknown ? "No disponible" : formatShare(value, totalKnown);
  return (
    <section className="cost-history__breakdown-section" aria-label="Desglose del gasto estimado">
      <table className="cost-history__breakdown">
        <caption>Desglose del gasto estimado (USD)</caption>
        <thead>
          <tr>
            <th scope="col">Concepto</th>
            <th scope="col">Monto (USD)</th>
            <th scope="col">Participación</th>
          </tr>
        </thead>
        <tbody>
          <BreakdownRow label="Chatbot WhatsApp" amount={amount(totals.chatbot_usd)} share={share(totals.chatbot_usd)} />
          <BreakdownRow label="Asistente interno" amount={amount(totals.assistant_usd)} share={share(totals.assistant_usd)} />
          <BreakdownRow label="Otros procesos LLM" amount={amount(totals.other_usd)} share={share(totals.other_usd)} />
          <BreakdownRow label="Subtotal LLM" amount={amount(totals.llm_usd)} share={share(totals.llm_usd)} emphasis />
          <BreakdownRow label="Tarifas Meta / WhatsApp" amount={amount(totals.meta_usd, false)} share={share(totals.meta_usd, false)} />
          <BreakdownRow label="Total estimado" amount={amount(totals.total_usd)} share={share(totals.total_usd)} emphasis />
        </tbody>
      </table>
    </section>
  );
}

function CoverageNotes({ data }: { data: CostHistoryResponse }) {
  const unknownEvents = Math.max(data.totals.unknown_events ?? 0, data.coverage.unknown_rate_events ?? 0);
  const historyStart = data.coverage.history_start ?? data.lifetime.first_recorded_date;
  // Always visible: everything that changes how the amounts must be read.
  const critical: string[] = [
    "Los valores son estimaciones internas y no corresponden a un cobro del proveedor.",
  ];
  if (data.coverage.partial) {
    critical.push(
      historyStart
        ? `Cobertura parcial: el periodo consultado comienza antes del ${formatDate(historyStart)}, cuando empieza el historial disponible.`
        : "Cobertura parcial: no hay historial suficiente para todo el periodo consultado.",
    );
  }
  if (unknownEvents > 0) {
    critical.push(
      `Hay ${unknownEvents} ${unknownEvents === 1 ? "evento" : "eventos"} sin tarifa conocida o sin consumo informado; no se incluyen en el monto estimado.`,
    );
  }
  // Method and limitations live behind the disclosure.
  const method: string[] = [
    "El gasto se estima con los tokens informados por el proveedor multiplicados por una tarifa de referencia registrada al momento de la llamada; un cambio de tarifa no reescribe importes ya registrados.",
    "No es un cobro del proveedor: no incluye descuentos, tokens en caché ni mínimos de cobro.",
    "Los periodos usan la zona horaria del negocio; los límites operativos usan el corte diario UTC.",
    historyStart
      ? `Información disponible desde el ${formatDate(historyStart)}.`
      : "Aún no hay historial de gasto disponible.",
    "No incluye el consumo externo a Lumat con una API key compartida.",
  ];
  if (data.coverage.reconstructed_events > 0) {
    method.push(
      `Incluye ${data.coverage.reconstructed_events} ${data.coverage.reconstructed_events === 1 ? "monto reconstruido" : "montos reconstruidos"} con tarifas de referencia; no corresponden a tarifas históricas verificadas.`,
    );
  }
  if (data.coverage.includes_legacy) {
    method.push("Incluye montos derivados de registros históricos anteriores al detalle por llamada.");
  }
  method.push("Las llamadas sin tarifa conocida o sin consumo informado no se incluyen en el monto estimado.");
  return (
    <section className="cost-history__coverage" aria-label="Notas de cobertura">
      <ul className="cost-history__notes">
        {critical.map((note) => (
          <li key={note}>
            <Info aria-hidden="true" />
            <span>{note}</span>
          </li>
        ))}
      </ul>
      <details className="cost-history__method">
        <summary>Cómo calculamos estos costos</summary>
        <ul className="cost-history__notes">
          {method.map((note) => (
            <li key={note}>
              <Info aria-hidden="true" />
              <span>{note}</span>
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}

function HistoryData({ data }: { data: CostHistoryResponse }) {
  const totals = data.totals;
  const unknownEvents = Math.max(totals.unknown_events ?? 0, data.coverage.unknown_rate_events ?? 0);
  const unknownWithoutKnown = unknownEvents > 0 && totals.total_usd === 0;
  const historyStart = data.coverage.history_start ?? data.lifetime.first_recorded_date;
  const previous = data.previous;
  const previousValue = previous.available ? formatUsd(previous.total_usd) : "Sin comparación";
  const previousContext = previous.available
    ? previous.delta_percent !== null && Number.isFinite(previous.delta_percent)
      ? `Variación: ${formatDelta(previous.delta_percent)} · ${formatDate(previous.from)}–${formatDate(previous.to)}`
      : `Sin comparación · sin gasto comparable del ${formatDate(previous.from)} al ${formatDate(previous.to)}`
    : `Sin comparación · sin datos del ${formatDate(previous.from)} al ${formatDate(previous.to)}`;
  const showTokens = data.tokens && (data.tokens.prompt > 0 || data.tokens.completion > 0);

  return (
    <>
      <section className="cost-history__summary" aria-label="Resumen del periodo">
        <div className="cost-history__hero">
          <p className="cost-history__hero-label">Gasto estimado del periodo</p>
          <p className="cost-history__hero-value">
            {unknownWithoutKnown ? "No disponible" : formatUsd(totals.total_usd)}
          </p>
          <p className="cost-history__hero-context">
            Del {formatDate(data.from)} al {formatDate(data.to)} · {data.timezone}
          </p>
        </div>
        <dl className="cost-history__secondary">
          <div className="cost-history__secondary-item">
            <dt>Periodo anterior</dt>
            <dd className="cost-history__secondary-value">{previousValue}</dd>
            <dd className="cost-history__secondary-context">{previousContext}</dd>
          </div>
          <div className="cost-history__secondary-item">
            <dt>Acumulado total</dt>
            <dd className="cost-history__secondary-value">{formatUsd(data.lifetime.total_usd)}</dd>
            <dd className="cost-history__secondary-context">
              {historyStart ? `Desde ${formatDate(historyStart)}` : "Sin historial disponible"}
            </dd>
          </div>
        </dl>
      </section>

      <SeriesChart data={data} />

      <Breakdown data={data} unknownEvents={unknownEvents} />

      {showTokens ? (
        <div className="cost-history__tokens">
          <div className="cost-history__tokens-head">
            <strong>Tokens registrados</strong>
            <Badge tone="neutral">{data.tokens.partial ? "Parcial" : "Completo"}</Badge>
          </div>
          <p className="cost-history__tokens-values">
            Entrada: {data.tokens.prompt.toLocaleString("es-CL")} · Salida: {data.tokens.completion.toLocaleString("es-CL")}
          </p>
          <p className="cost-history__tokens-note">
            Información parcial: incluye solo las llamadas con registro de tokens y no representa un total del periodo.
          </p>
        </div>
      ) : null}

      <CoverageNotes data={data} />
    </>
  );
}

/** Estimated spend history inside Configuración → Costos (S7-S13). */
export function CostHistoryCard({ fetchHistory }: CostHistoryCardProps) {
  const [range, setRange] = useState<CostHistoryRange>("month");
  const [customFrom, setCustomFrom] = useState("");
  const [customTo, setCustomTo] = useState("");
  const load = fetchHistory ?? defaultFetchHistory;
  const customComplete = Boolean(customFrom && customTo);
  const customError = range === "custom" && customComplete
    ? !isValidDateInput(customFrom) || !isValidDateInput(customTo)
      ? "Usa fechas válidas en formato AAAA-MM-DD."
      : customFrom > customTo
        ? "La fecha de inicio debe ser anterior o igual a la fecha de término."
        : undefined
    : undefined;
  const canFetch = range !== "custom" || (customComplete && !customError);
  const queryKey = range === "custom" ? `custom:${customFrom}:${customTo}` : range;
  const fetcher = useCallback(() => {
    if (range === "custom" && customFrom && customTo) {
      return load(range, { from: customFrom, to: customTo });
    }
    return load(range);
  }, [customFrom, customTo, load, range]);
  const history = useAsyncData(fetcher, canFetch, queryKey);
  const response = history.data;
  const matchesSelection = Boolean(
    response
    && response.range === range
    && (range !== "custom" || (response.from === customFrom && response.to === customTo)),
  );
  const state = !canFetch
    ? "idle"
    : history.state === "ready" && !matchesSelection
      ? "loading"
      : history.state;
  const data = state === "ready" && response && matchesSelection ? response : null;
  const selectRange = (next: CostHistoryRange) => {
    if (next === "custom" && !customFrom && !customTo && history.data) {
      setCustomFrom(history.data.from);
      setCustomTo(history.data.to);
    }
    setRange(next);
  };
  const retry = history.retry;

  return (
    <Card
      className="cost-history"
      title="Histórico de gasto"
      icon={History}
      description="Gasto estimado por periodo en la zona horaria del negocio. Es una estimación informativa distinta del gasto usado para los límites."
      headerAction={data?.coverage.partial ? <Badge tone="warning">Cobertura parcial</Badge> : undefined}
    >
      <div className="cost-history__controls">
        <div className="cost-history__periods" role="group" aria-label="Periodo del histórico">
          {PERIOD_OPTIONS.map((option) => (
            <Button
              key={option.value}
              variant={range === option.value ? "primary" : "tertiary"}
              aria-pressed={range === option.value}
              onClick={() => selectRange(option.value)}
            >
              {option.label}
            </Button>
          ))}
        </div>
        {range === "custom" ? (
          <div className="cost-history__custom">
            <Input
              label="Desde"
              type="date"
              value={customFrom}
              onChange={(event) => setCustomFrom(event.target.value)}
              error={customError}
            />
            <Input
              label="Hasta"
              type="date"
              value={customTo}
              onChange={(event) => setCustomTo(event.target.value)}
            />
          </div>
        ) : null}
        <p className="cost-history__range-help">{RANGE_HELP[range]}</p>
      </div>

      {range === "custom" && !customComplete ? (
        <p className="cost-history__custom-hint" role="status">Elige la fecha de inicio y de término para consultar el rango.</p>
      ) : null}

      {state === "loading" ? (
        <div className="cost-history__loading" role="status" aria-live="polite">
          <span className="visually-hidden">Cargando histórico de gasto</span>
          <div className="cost-history__loading-grid" aria-hidden="true">
            <Skeleton height="4.5rem" />
            <Skeleton height="4.5rem" />
            <Skeleton height="4.5rem" />
          </div>
          <Skeleton height="10rem" />
          <Skeleton height="6rem" />
        </div>
      ) : null}

      {state === "denied" ? (
        <StateMessage tone="danger" role="alert" title="No tienes permiso para ver el histórico de gasto" />
      ) : null}

      {state === "error" ? (
        <div className="cost-history__state">
          <StateMessage
            tone="danger"
            role="alert"
            title="No pudimos cargar el histórico de gasto"
            detail="Revisa tu conexión o intenta nuevamente."
          />
          <div className="cost-history__state-action">
            <Button variant="secondary" onClick={retry}>Reintentar</Button>
          </div>
        </div>
      ) : null}

      {state === "ready" && data && isEmptyHistory(data) ? (
        <>
          <EmptyState
            variant="dashed"
            icon={Coins}
            title="Sin consumo registrado"
            description="No hay gasto estimado registrado en el periodo seleccionado."
          />
          <CoverageNotes data={data} />
        </>
      ) : null}

      {state === "ready" && data && !isEmptyHistory(data) ? <HistoryData data={data} /> : null}
    </Card>
  );
}
