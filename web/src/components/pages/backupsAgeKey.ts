import { x25519 } from "@noble/curves/ed25519";
import { bech32 } from "@scure/base";

export const AGE_KEY_FILENAME = "lumat-backup-key.txt";

export interface AgeKeypair {
  /** age secret key (`AGE-SECRET-KEY-1...`). Browser-only; never sent to LUMAT. */
  privateKey: string;
  /** age recipient/public key (`age1...`). Safe to register with the gateway. */
  publicKey: string;
}

function encodeAgeKey(hrp: string, bytes: Uint8Array): string {
  return bech32.encode(hrp, bech32.toWords(bytes), 1024);
}

function randomSeed(): Uint8Array {
  const cryptoObj = globalThis.crypto;
  if (!cryptoObj || typeof cryptoObj.getRandomValues !== "function") {
    throw new Error("Este navegador no tiene un generador de aleatoriedad segura (crypto.getRandomValues).");
  }
  const seed = new Uint8Array(32);
  try {
    cryptoObj.getRandomValues(seed);
  } catch {
    throw new Error("No se pudo obtener aleatoriedad segura del navegador para generar la clave.");
  }
  return seed;
}

/** Generates an age-compatible X25519 keypair in the browser using maintained
 *  primitives. The optional seed exists for deterministic known-vector tests. */
export function generateAgeKeypair(seed: Uint8Array = randomSeed()): AgeKeypair {
  if (seed.length !== 32) throw new Error("age X25519 seed must be 32 bytes");
  const publicKeyBytes = x25519.getPublicKey(seed);
  return {
    privateKey: encodeAgeKey("AGE-SECRET-KEY-", seed).toUpperCase(),
    publicKey: encodeAgeKey("age", publicKeyBytes),
  };
}

/** Private key file content kept entirely client-side. Includes the public key
 *  and non-terminal recovery instructions; age accepts leading `#` comments. */
export function buildBackupKeyFile(keys: AgeKeypair): string {
  return [
    "# Lumat — clave privada de respaldos (age)",
    "# LUMAT no conserva esta clave privada ni puede recuperarla.",
    "# Guarda este archivo en un lugar seguro y conserva una segunda copia segura separada.",
    `# Clave pública: ${keys.publicKey}`,
    "#",
    "# Recuperación local sin depender de LUMAT:",
    "# 1. Descarga una copia cifrada .age desde el panel y guárdala en un equipo de confianza.",
    "# 2. Descifra con age y esta clave privada:",
    "#    age -d -i lumat-backup-key.txt respaldo.sql.gz.age > respaldo.sql.gz",
    "# 3. Descomprime y restaura únicamente la base de datos PostgreSQL:",
    "#    gzip -dc respaldo.sql.gz > respaldo.sql",
    "#    psql \"$DATABASE_URL\" -f respaldo.sql",
    "#",
    "# Si pierdes esta clave privada no podrás descifrar las descargas antiguas.",
    "# Puedes generar una clave nueva y nuevas descargas de respaldos aún disponibles.",
    keys.privateKey,
    "",
  ].join("\n");
}

export function downloadBackupKeyFile(keys: AgeKeypair): void {
  const content = buildBackupKeyFile(keys);
  const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
  const url = typeof URL.createObjectURL === "function"
    ? URL.createObjectURL(blob)
    : `data:text/plain;charset=utf-8,${encodeURIComponent(content)}`;
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = AGE_KEY_FILENAME;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  if (typeof URL.revokeObjectURL === "function") URL.revokeObjectURL(url);
}
