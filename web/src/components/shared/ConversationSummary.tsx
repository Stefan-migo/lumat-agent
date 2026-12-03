import type { ReactNode } from "react";
import { capturedFieldRows } from "./capturedFields";

interface SummarySegment {
  label: string;
  value: string;
}

const CAPTURED_LABEL = "Datos capturados";

const SUMMARY_MARKER = /(?:^|[\s,;.!?])(Cliente|Motivo|Intenci[oó]n|Conversaci[oó]n|Datos capturados|Clasificaci[oó]n(?: del caso)?|Siguiente paso|Escalada)\s*:\s*/giu;

function displayLabel(marker: string) {
  if (/^intenci[oó]n$/iu.test(marker)) return "Motivo";
  if (/^clasificaci[oó]n/iu.test(marker)) return "Clasificación";
  return marker.charAt(0).toLocaleUpperCase("es-CL") + marker.slice(1);
}

function parseSummary(summary: string): SummarySegment[] {
  const text = summary.trim();
  const markers = [...text.matchAll(SUMMARY_MARKER)];
  // Only segment when the text starts with a known marker. Otherwise the caller
  // falls back to the full text, so leading prose is never dropped.
  if (!markers.length || (markers[0].index ?? 0) !== 0) return [];
  return markers.flatMap((marker, index) => {
    const matchStart = marker.index ?? 0;
    const label = marker[1];
    const valueStart = matchStart + marker[0].length;
    const valueEnd = markers[index + 1]?.index ?? text.length;
    const value = text.slice(valueStart, valueEnd).trim().replace(/[\s,;.!?]+$/u, "");
    return value ? [{ label: displayLabel(label), value }] : [];
  });
}

/** One label and one value per captured field, in the shared contract order. */
function CapturedRows({ rows }: { rows: { label: string; value: string }[] }) {
  return <dl className="conversation-summary__segments">{rows.map((row) => (
    <div className="conversation-summary__segment" key={row.label}>
      <dt className="conversation-summary__label">{row.label}</dt>
      <dd className="conversation-summary__value">{row.value}</dd>
    </div>
  ))}</dl>;
}

export function ConversationSummary({ summary, fallback, captured }: { summary: string; fallback?: ReactNode; captured?: Record<string, unknown> | null }) {
  const segments = parseSummary(summary);
  const capturedRows = capturedFieldRows(captured);

  if (!segments.length) {
    if (!capturedRows.length) return fallback ?? <p className="conversation-summary__fallback">{summary}</p>;
    // The prose is all we have, so it stays verbatim; the fields we do know must still render,
    // because a summary that omits the block is not a reason to hide them.
    const prose = summary.trim() ? fallback ?? <p className="conversation-summary__fallback">{summary}</p> : null;
    return <>
      {prose}
      <dl className="conversation-summary__segments">
        <div className="conversation-summary__segment">
          <dt className="conversation-summary__label">{CAPTURED_LABEL}</dt>
          <dd className="conversation-summary__value"><CapturedRows rows={capturedRows} /></dd>
        </div>
      </dl>
    </>;
  }

  const capturedBlock = capturedRows.length ? (
    <div className="conversation-summary__segment" key="captured">
      <dt className="conversation-summary__label">{CAPTURED_LABEL}</dt>
      <dd className="conversation-summary__value"><CapturedRows rows={capturedRows} /></dd>
    </div>
  ) : null;

  const rendered = segments.map((segment, index) => (
    <div className="conversation-summary__segment" key={`${segment.label}-${index}`}>
      <dt className="conversation-summary__label">{segment.label}</dt>
      <dd className="conversation-summary__value">{segment.label === CAPTURED_LABEL && capturedBlock ? <CapturedRows rows={capturedRows} /> : segment.value}</dd>
    </div>
  ));

  if (capturedBlock && !segments.some((segment) => segment.label === CAPTURED_LABEL)) {
    // The summary contract reads motive first and captured data right after it, so that is where
    // the block goes; without a motive the top is the only place that order allows.
    const motiveIndex = segments.findIndex((segment) => segment.label === "Motivo");
    rendered.splice(motiveIndex === -1 ? 0 : motiveIndex + 1, 0, capturedBlock);
  }

  return <dl className="conversation-summary__segments">{rendered}</dl>;
}
