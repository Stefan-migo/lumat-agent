import type { ReactNode } from "react";
import { capturedFieldRows } from "./capturedFields";

interface SummarySegment {
  label: string;
  value: string;
}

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

export function ConversationSummary({ summary, fallback, captured }: { summary: string; fallback?: ReactNode; captured?: Record<string, unknown> | null }) {
  const segments = parseSummary(summary);
  const capturedRows = capturedFieldRows(captured);
  if (!segments.length) return fallback ?? <p className="conversation-summary__fallback">{summary}</p>;

  return <dl className="conversation-summary__segments">{segments.map((segment, index) => (
    <div className="conversation-summary__segment" key={`${segment.label}-${index}`}>
      <dt className="conversation-summary__label">{segment.label}</dt>
      <dd className="conversation-summary__value">{segment.label === "Datos capturados" && capturedRows.length ? <dl className="conversation-summary__segments">{capturedRows.map((row) => <div className="conversation-summary__segment" key={row.label}><dt className="conversation-summary__label">{row.label}</dt><dd className="conversation-summary__value">{row.value}</dd></div>)}</dl> : segment.value}</dd>
    </div>
  ))}</dl>;
}
