// S18 recovery verification helper: generate an age keypair via the REAL
// frontend module (web/src/components/pages/backupsAgeKey.ts) and write the
// private key file to a caller-provided temp path. Prints ONLY the public key.
//
// Usage:
//   node --experimental-strip-types scripts/f2_keygen_recovery.mjs <key-file-out>
//
// The private key is never written to stdout/stderr and never leaves the temp
// file passed by scripts/verify_f2_recovery.py.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const outPath = process.argv[2];
if (!outPath) {
  process.stderr.write("usage: f2_keygen_recovery.mjs <key-file-out>\n");
  process.exit(2);
}

const frontendModule = pathToFileURL(
  path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    "../web/src/components/pages/backupsAgeKey.ts",
  ),
).href;

const { generateAgeKeypair, buildBackupKeyFile } = await import(frontendModule);
const keys = generateAgeKeypair();
const keyFileContent = buildBackupKeyFile(keys);

fs.mkdirSync(path.dirname(outPath), { recursive: true });
try {
  fs.writeFileSync(outPath, keyFileContent, {
    encoding: "utf8",
    mode: 0o600,
    flag: "wx",
  });
} catch (error) {
  process.stderr.write(
    `f2_keygen_recovery: refusing to write key file (${error.code ?? "error"}); path must not exist\n`,
  );
  process.exit(1);
}

process.stdout.write(JSON.stringify({ publicKey: keys.publicKey }) + "\n");
