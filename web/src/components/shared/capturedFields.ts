export interface CapturedFieldRow {
  label: string;
  value: string;
}

const CAPTURED_FIELD_CONTRACT = [
  { label: "Nombre", canonical: "name", aliases: ["nombre"] },
  { label: "Correo", canonical: "email", aliases: ["correo"] },
  { label: "Teléfono", canonical: "phone", aliases: ["telefono", "phone_e164"] },
  { label: "Comuna", canonical: "comuna", aliases: [] },
  { label: "Dirección", canonical: "address", aliases: ["direccion"] },
  { label: "Equipo", canonical: "equipment", aliases: ["tipo_equipo"] },
  { label: "Problema", canonical: "failure", aliases: [] },
] as const;

function scalarText(value: unknown): string | null {
  if (typeof value !== "string" && typeof value !== "number" && typeof value !== "boolean") return null;
  const text = String(value).trim();
  return text.length ? text : null;
}

export function capturedFieldRows(captured?: Record<string, unknown> | null): CapturedFieldRow[] {
  if (!captured || typeof captured !== "object" || Array.isArray(captured)) return [];

  return CAPTURED_FIELD_CONTRACT.flatMap(({ label, canonical, aliases }) => {
    for (const key of [canonical, ...aliases]) {
      const value = scalarText(captured[key]);
      if (value !== null) return [{ label, value }];
    }
    return [];
  });
}
