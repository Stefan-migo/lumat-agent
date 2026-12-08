import type { ReactNode } from "react";
import { capturedFieldRows } from "./capturedFields";

interface SummaryToken {
  label: string;
  value: string;
  start: number;
  end: number;
}

export interface SummarySegment {
  label: string;
  value: string;
}

const CAPTURED_LABEL = "Datos capturados";

/** Every `Label:` the stored summary may carry. `Cliente` is still listed because summaries written
 *  before F2a (S5) kept the identity inside the text, and segmentation must not break on them. */
const SUMMARY_LABELS = "Cliente|Motivo|Intenci[oó]n|Conversaci[oó]n|Datos capturados|Clasificaci[oó]n(?: del caso)?|Siguiente paso|Escalada";
const SUMMARY_MARKER = new RegExp(`(?:^|[\\s,;.!?])(${SUMMARY_LABELS})\\s*:\\s*`, "giu");
/** The identity clause itself (`Cliente: <name> (telefono <phone>)`), the one line the screen never
 *  prints: `Datos del cliente` is its only surface (S3, S5). */
const IDENTITY_CLAUSE = new RegExp(`(?:^|[\\s,;.!?])cliente\\s*:\\s*[^.;\\n]*(?:[.;][^\\S\\n]*|\\n|$)`, "giu");
const IDENTITY_LABEL = /^cliente$/iu;
/** The metadata line the prompt writes first (`Conversacion <id>, turno <n>`); it is not the report. */
const CONVERSATION_REFERENCE = /^\s*conversaci[oó]n\s+\d+(?:\s*,\s*turno\s+\d+)?[^\S\n]*\n?/iu;

function displayLabel(marker: string) {
  if (/^intenci[oó]n$/iu.test(marker)) return "Motivo";
  if (/^clasificaci[oó]n/iu.test(marker)) return "Clasificación";
  return marker.charAt(0).toLocaleUpperCase("es-CL") + marker.slice(1);
}

/** The labelled sections of a stored summary, with their offsets, or nothing when it is free prose. */
function tokenize(summary: string): SummaryToken[] {
  const text = summary.replace(CONVERSATION_REFERENCE, "");
  const markers = [...text.matchAll(SUMMARY_MARKER)];
  // Only segment when the text starts with a known marker. Otherwise the caller falls back to the
  // full text, so leading prose is never dropped.
  if (!markers.length || (markers[0].index ?? 0) !== 0) return [];
  return markers.flatMap((marker, index) => {
    const start = marker.index ?? 0;
    const valueStart = start + marker[0].length;
    const end = markers[index + 1]?.index ?? text.length;
    const value = text.slice(valueStart, end).trim().replace(/[\s,;.!?]+$/u, "");
    return value ? [{ label: marker[1], value, start, end }] : [];
  });
}

/**
 * The summary as rows, one label and one value each. The client identity is never one of them: the
 * contract stopped writing it at its origin (F2a), and a summary stored before that still has to
 * read as a report instead of repeating what `Datos del cliente` already shows.
 */
export function parseSummary(summary: string): SummarySegment[] {
  return tokenize(summary)
    .filter((token) => !IDENTITY_LABEL.test(token.label))
    .map(({ label, value }) => ({ label: displayLabel(label), value }));
}

/** The stored text without the identity clause and the conversation reference line it may carry. */
export function withoutClientIdentity(summary: string): string {
  const text = summary.replace(CONVERSATION_REFERENCE, "");
  const identity = tokenize(text).filter((token) => IDENTITY_LABEL.test(token.label));
  let stripped = text;
  for (const token of [...identity].reverse()) {
    stripped = stripped.slice(0, token.start) + stripped.slice(token.end);
  }
  // A summary that does not start with a marker can still keep the clause inside its prose.
  return stripped.replace(IDENTITY_CLAUSE, " ").replace(/[^\S\n]{2,}/gu, " ").trim();
}

/** The evidence that makes a `Cliente:` clause an identity clause rather than an operational note.
 *  It is the shape the prompt wrote (`(telefono <phone>)`), an email, or a `+`-prefixed number — a
 *  bare long number is not identity evidence: `Cliente: autoriza un presupuesto de 1500000 CLP` is
 *  an operational agreement and must stay. */
const IDENTITY_EVIDENCE = /\btel[eé]fonos?\b|@|\+\d[\d\s().-]{5,}/iu;

/**
 * The stored text without the identity a legacy memo still carries.
 *
 * A memo stores the case summary verbatim, so one written before F2a still opens with
 * `Cliente: <name> (telefono <phone>)`. Unlike the summary, a memo is operator prose: a `Cliente:`
 * clause is removed only when it carries identity evidence, so `Cliente: prefiere contacto por la
 * tarde` keeps the operational note it is. Nothing is migrated or rewritten in storage.
 */
export function withoutStoredIdentity(text: string): string {
  const stripped = text
    .replace(CONVERSATION_REFERENCE, "")
    .replace(IDENTITY_CLAUSE, (match) => (IDENTITY_EVIDENCE.test(match) ? " " : match))
    // In a legacy memo the identity line came first, so the prompt's own reference line only becomes
    // the start of the text once that line is gone.
    .replace(CONVERSATION_REFERENCE, "");
  return stripped.replace(/[^\S\n]{2,}/gu, " ").replace(/\n{3,}/gu, "\n\n").trim();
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
    // The prose is all we have, so it stays verbatim — minus the identity clause, which the screen
    // never prints in either shape.
    const prose = withoutClientIdentity(summary);
    if (!capturedRows.length) return fallback ?? <p className="conversation-summary__fallback">{prose}</p>;
    // ...and the fields we do know must still render, because a summary that omits the block is not
    // a reason to hide them.
    const proseNode = prose ? fallback ?? <p className="conversation-summary__fallback">{prose}</p> : null;
    return <>
      {proseNode}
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
