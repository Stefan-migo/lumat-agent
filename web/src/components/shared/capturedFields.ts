import type { CustomerProfileUpdateRequest } from "../../types";

export interface CapturedFieldRow {
  label: string;
  value: string;
}

/** The canonical captured keys the backend allow-list writes (`app/services/captured_fields.py`). */
export type CapturedField = "name" | "email" | "phone" | "comuna" | "address" | "equipment" | "failure";

/** The contact fields `PATCH /panel/api/clients/{id}` accepts. Deliberately without `phone`: the
 *  endpoint takes name, e-mail, comuna and address only, and the phone is the client's identity. */
export type CapturedUpdateField = "name" | "email" | "comuna" | "address";

interface CapturedFieldContract {
  label: string;
  field: CapturedField;
  aliases: readonly string[];
  /** The `Customer` key this value can be compared against, or null when the ficha has no
   *  counterpart: equipment and problem are facts about the job, not a copy of the record. */
  counterpart: "name" | "email" | "phone_e164" | "comuna" | "address" | null;
  /** The `PATCH` field that writes this value, or null when nothing here can be written. */
  update: CapturedUpdateField | null;
}

const CAPTURED_FIELD_CONTRACT: readonly CapturedFieldContract[] = [
  { label: "Nombre", field: "name", aliases: ["nombre"], counterpart: "name", update: "name" },
  { label: "Correo", field: "email", aliases: ["correo"], counterpart: "email", update: "email" },
  { label: "Teléfono", field: "phone", aliases: ["telefono", "phone_e164"], counterpart: "phone_e164", update: null },
  { label: "Comuna", field: "comuna", aliases: [], counterpart: "comuna", update: "comuna" },
  { label: "Dirección", field: "address", aliases: ["direccion"], counterpart: "address", update: "address" },
  { label: "Equipo", field: "equipment", aliases: ["tipo_equipo"], counterpart: null, update: null },
  { label: "Problema", field: "failure", aliases: [], counterpart: null, update: null },
];

function scalarText(value: unknown): string | null {
  if (typeof value !== "string" && typeof value !== "number" && typeof value !== "boolean") return null;
  const text = String(value).trim();
  return text.length ? text : null;
}

/** The first usable value for a contract entry, honouring canonical-first alias precedence. */
function contractValue(
  captured: Record<string, unknown>,
  entry: { field: CapturedField; aliases: readonly string[] },
): string | null {
  for (const key of [entry.field, ...entry.aliases]) {
    const value = scalarText(captured[key]);
    if (value !== null) return value;
  }
  return null;
}

const isCapturedMap = (captured?: Record<string, unknown> | null): captured is Record<string, unknown> =>
  !!captured && typeof captured === "object" && !Array.isArray(captured);

export function capturedFieldRows(captured?: Record<string, unknown> | null): CapturedFieldRow[] {
  if (!isCapturedMap(captured)) return [];

  return CAPTURED_FIELD_CONTRACT.flatMap((entry) => {
    const value = contractValue(captured, entry);
    return value === null ? [] : [{ label: entry.label, value }];
  });
}

/** What a captured value can be compared against: the ficha's own contact record. */
export type CapturedCustomerSnapshot = {
  name?: string | null;
  email?: string | null;
  phone_e164?: string | null;
  comuna?: string | null;
  address?: string | null;
};

export interface CapturedDifferenceRow {
  field: CapturedField;
  label: string;
  /** The value the conversation captured. */
  value: string;
  /** The value the ficha holds today, or null when it holds none. */
  current: string | null;
  /** False for equipment and problem: the ficha has no such field, so they are always listed. */
  counterpart: boolean;
  /** The `PATCH` field that writes this value, or null when it cannot be written from here. */
  update: CapturedUpdateField | null;
}

/**
 * The same text, so two spellings of one value are not reported as a difference: case and
 * whitespace are not meaning, a trailing period is not a different address, and a phone is its
 * digits — `+56 9 8765 4321` and `+56987654321` are one number.
 */
function comparable(value: string, field: CapturedField): string {
  const text = value.normalize("NFC").replace(/\s+/gu, " ").trim().replace(/[.,;]+$/u, "");
  const digits = text.replace(/\D+/gu, "");
  if (field === "phone" && digits.length >= 6) return digits;
  return text.toLocaleLowerCase("es-CL");
}

/**
 * S5: what the conversation captured, reduced to what the ficha does not already say. A value equal
 * to the ficha's is dropped — restating it is the duplication the redesign removes — while a field
 * the ficha cannot answer for (equipment, problem) stays, because it is information, not a copy.
 */
export function capturedDifferenceRows(
  captured?: Record<string, unknown> | null,
  customer?: CapturedCustomerSnapshot | null,
): CapturedDifferenceRow[] {
  if (!isCapturedMap(captured)) return [];

  return CAPTURED_FIELD_CONTRACT.flatMap((entry) => {
    const value = contractValue(captured, entry);
    if (value === null) return [];
    const current = entry.counterpart ? scalarText(customer?.[entry.counterpart]) : null;
    if (entry.counterpart !== null && current !== null && comparable(current, entry.field) === comparable(value, entry.field)) return [];
    return [{
      field: entry.field,
      label: entry.label,
      value,
      current,
      counterpart: entry.counterpart !== null,
      update: entry.update,
    }];
  });
}

/** The `PATCH` body for the rows that differ: only those fields travel, never an unchanged one. */
export function capturedUpdatePayload(rows: CapturedDifferenceRow[]): CustomerProfileUpdateRequest {
  const writable = rows.filter((row): row is CapturedDifferenceRow & { update: CapturedUpdateField } => row.update !== null);
  return Object.fromEntries(writable.map((row) => [row.update, row.value])) as CustomerProfileUpdateRequest;
}
