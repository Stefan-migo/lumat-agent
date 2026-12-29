import type { BackupsStatus } from "../../../../types";

const configuredKey = {
  configured: true,
  public_key: "age13aqvttdk3ujkyjh9kg2w5an6dmy5mq5a84a4uxk3hfhnugfc9p0sy5p2wh",
  fingerprint: "SHA256:huella-demo",
  registered_at: "2026-11-01T10:00:00Z",
  version: 2,
};

const unconfiguredKey = {
  configured: false,
  public_key: null,
  fingerprint: null,
  registered_at: null,
  version: null,
};

const historyEntries: NonNullable<BackupsStatus["backups"]> = [
  {
    id: "2",
    filename: "respaldo-2026-11-12.sql.gz.age",
    created_at: "2026-11-12T08:00:00Z",
    size_bytes: 2048,
    format: ".sql.gz.age",
    integrity: "verified",
    restore_verified: false,
    download_available: true,
    blocked_reason: null,
  },
  {
    id: "1",
    filename: "respaldo-2026-11-10.sql.gz.age",
    created_at: "2026-11-10T08:00:00Z",
    size_bytes: 1024,
    format: ".sql.gz.age",
    integrity: "verified",
    restore_verified: true,
    download_available: true,
    blocked_reason: null,
  },
];

export const backupsStatus: BackupsStatus = {
  generated_at: "2026-11-12T09:00:00Z",
  system_state: "healthy",
  generation: {
    last_success_at: "2026-11-12T08:30:00Z",
    filename: "respaldo-2026-11-12.sql.gz.age",
    size_bytes: 1_048_576,
    age_seconds: 1_800,
    last_attempt: { at: "2026-11-12T08:30:00Z", status: "ok", filename: "lumat-20261112T083000Z.sql.gz", stage: "complete", error: null },
  },
  schedule: {
    backup_schedule: "0 3 * * *",
    backup_timezone: "America/Santiago",
    restore_schedule: "0 4 * * 0",
    restore_timezone: "America/Santiago",
    retention_days: 14,
    next_run_at: "2026-11-13T03:00:00Z",
  },
  restore_test: {
    last_success_at: "2026-11-10T04:00:00Z",
    backup_filename: "respaldo-2026-11-09.sql.gz",
    scope: "Restauración de PostgreSQL en un ambiente de prueba, sin archivos externos.",
  },
  storage: { available_backups: 2, total_bytes: 2_097_152, retention_days: 14 },
  key: configuredKey,
  backups: historyEntries,
};

export const backupsStaleStatus: BackupsStatus = {
  ...backupsStatus,
  system_state: "stale",
  generation: {
    ...backupsStatus.generation,
    age_seconds: 172_800,
  },
};

/** Backwards-compatible alias kept for existing story consumers. */
export const backupsLockedStatus = backupsStaleStatus;

export const backupsUnconfiguredStatus: BackupsStatus = {
  ...backupsStatus,
  system_state: "unconfigured",
  generation: { last_success_at: null, filename: null, size_bytes: null, age_seconds: null, last_attempt: null },
  schedule: {
    backup_schedule: null,
    backup_timezone: null,
    restore_schedule: null,
    restore_timezone: null,
    retention_days: 14,
    next_run_at: null,
  },
  restore_test: null,
  storage: { available_backups: 0, total_bytes: 0, retention_days: 14 },
  key: unconfiguredKey,
  backups: [],
};

export const backupsUnavailableStatus: BackupsStatus = {
  ...backupsStatus,
  system_state: "unavailable",
};

export const backupsGenerationFailedStatus: BackupsStatus = {
  ...backupsStatus,
  system_state: "generation_failed",
  generation: {
    last_success_at: "2026-11-10T08:30:00Z",
    filename: "respaldo-2026-11-10.sql.gz.age",
    size_bytes: 1_048_576,
    age_seconds: 259_200,
    last_attempt: {
      at: "2026-11-12T08:30:00Z",
      status: "failed",
      filename: "lumat-20261112T083000Z.sql.gz",
      stage: "pg_dump",
      error: "pg_dump_failed",
    },
  },
};

export const backupsPartialStatus: BackupsStatus = {
  ...backupsStatus,
  system_state: "healthy",
  generation: { last_success_at: null, filename: null, size_bytes: null, age_seconds: null, last_attempt: null },
};

export const backupsHistoryStatus: BackupsStatus = {
  ...backupsStatus,
  storage: { available_backups: 4, total_bytes: 3_500_000, retention_days: 14 },
  backups: [
    {
      id: "4",
      filename: "respaldo-2026-11-12.sql.gz.age",
      created_at: "2026-11-12T08:00:00Z",
      size_bytes: 2048,
      format: ".sql.gz.age",
      integrity: "verified",
      restore_verified: false,
      download_available: true,
      blocked_reason: null,
    },
    {
      id: "3",
      filename: "respaldo-2026-11-11.sql.gz.age",
      created_at: "2026-11-11T08:00:00Z",
      size_bytes: 0,
      format: ".sql.gz.age",
      integrity: "invalid",
      restore_verified: false,
      download_available: false,
      blocked_reason: "Archivo incompleto o expirado",
    },
    {
      id: "2",
      filename: "respaldo-2026-11-10.sql.gz.age",
      created_at: "2026-11-10T08:00:00Z",
      size_bytes: 1024,
      format: ".sql.gz.age",
      integrity: "historical_gzip_only",
      restore_verified: false,
      download_available: true,
      blocked_reason: null,
    },
    {
      id: "1",
      filename: "respaldo-2026-11-09.sql.gz.age",
      created_at: "2026-11-09T08:00:00Z",
      size_bytes: 1024,
      format: ".sql.gz.age",
      integrity: "verified",
      restore_verified: true,
      download_available: true,
      blocked_reason: null,
    },
  ],
};

export const backupsErrorMessage = "El servicio de respaldos no respondió a tiempo. Revisa el servicio e intenta nuevamente.";
