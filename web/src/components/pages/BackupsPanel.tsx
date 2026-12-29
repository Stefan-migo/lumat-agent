import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Archive,
  Copy,
  Database,
  Download,
  Info,
  KeyRound,
  Lock,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import {
  ApiError,
  authorizeBackupDownload,
  backupDownloadUrl,
  getBackupsStatus,
  registerBackupPublicKey,
  unlockBackupsSession,
} from "../../api";
import type { BackupEntry, BackupsStatus } from "../../types";
import { Badge, type BadgeTone } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Dialog } from "../primitives/Dialog";
import { Input } from "../primitives/Input";
import { useToast } from "../primitives/Toast";
import { DataTable, tabularNum, type Column } from "../shared/DataTable";
import { EmptyState } from "../shared/EmptyState";
import { StatCard } from "../shared/StatCard";
import { StateMessage } from "../shared/StateMessage";
import { downloadBackupKeyFile, generateAgeKeypair, type AgeKeypair } from "./backupsAgeKey";
import "./BackupsPanel.css";

export type BackupsPanelState = "loading" | "ready" | "locked" | "denied" | "error";

export interface BackupsPanelInitialWizard {
  rotate?: boolean;
  generated?: boolean;
  downloaded?: boolean;
  custodyConfirmed?: boolean;
}

export interface BackupsPanelInitialDownload {
  backupId: string;
  confirmed?: boolean;
  error?: string;
}

export interface BackupsPanelProps {
  /** Page-first Storybook/test override; omitted in production so the panel fetches the gateway. */
  status?: BackupsStatus | null;
  state?: BackupsPanelState;
  /** Storybook/test controlled error copy for the status load failure state. */
  errorMessage?: string;
  /** Storybook/test controlled dialog state; production opens dialogs from user actions. */
  initialWizard?: BackupsPanelInitialWizard | null;
  initialDownload?: BackupsPanelInitialDownload | null;
  /** Storybook/test controlled disclosure state for the local recovery guide. */
  initialGuideOpen?: boolean;
}

type LoadState = BackupsPanelState;
type SystemView = { label: string; tone: BadgeTone; description: string; partial: boolean };

const KEY_GENERATION_ERROR = "No pudimos generar el par de claves en este navegador. Verifica que la generación segura de claves (crypto.getRandomValues) esté disponible e intenta nuevamente.";
const KEY_DOWNLOAD_ERROR = "No pudimos descargar lumat-backup-key.txt en este navegador. Verifica las descargas del navegador e intenta nuevamente.";
const PASSPHRASE_HELPER = "Es independiente de tu contraseña del panel. Se envía solo al servicio de respaldos y no se guarda ni se comparte.";

const RECOVERY_GUIDE = [
  "age -d -i lumat-backup-key.txt respaldo.sql.gz.age > respaldo.sql.gz",
  "gzip -dc respaldo.sql.gz > respaldo.sql",
  "psql \"$DATABASE_URL\" -f respaldo.sql",
].join("\n");

const RECOVERY_GUIDE_COPY = [
  "Guía de recuperación local de respaldos Lumat",
  "",
  "1. Guarda lumat-backup-key.txt y el archivo .age en un equipo de confianza.",
  "2. LUMAT no conserva ni puede recuperar la clave privada.",
  "3. Si pierdes la clave privada no podrás descifrar las descargas antiguas.",
  "   Una clave nueva no recupera descargas antiguas; puedes generar descargas",
  "   nuevas de los respaldos aún disponibles y conservar una segunda copia segura separada.",
  "4. Descifra sin depender de LUMAT con la herramienta age:",
  "",
  RECOVERY_GUIDE,
].join("\n");

function formatDateTime(value?: string | null): string {
  if (!value) return "Sin registro";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("es-CL", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function formatAge(seconds?: number | null): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "Sin registro";
  const safe = Math.max(0, seconds);
  if (safe < 60) return `hace ${Math.round(safe)} s`;
  if (safe < 3600) return `hace ${Math.round(safe / 60)} min`;
  if (safe < 86_400) return `hace ${Math.round(safe / 3600)} h`;
  return `hace ${Math.round(safe / 86_400)} días`;
}

function formatBytes(bytes?: number | null): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "Sin registro";
  if (bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const exponent = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** exponent;
  const formatted = exponent === 0 ? String(Math.round(value)) : new Intl.NumberFormat("es-CL", { maximumFractionDigits: 1 }).format(value);
  return `${formatted} ${units[exponent]}`;
}

function formatSchedule(schedule: BackupsStatus["schedule"]): string {
  const value = schedule?.backup_schedule?.trim();
  if (!value) return "Sin registro";
  const timezone = schedule?.backup_timezone?.trim();
  return timezone ? `${value} · ${timezone}` : value;
}

function formatRetention(days?: number | null): string {
  return days === null || days === undefined ? "Sin registro" : `${days} días`;
}

function integrityDisplay(raw?: string | null): { label: string; tone: BadgeTone } {
  const value = (raw ?? "").trim().toLowerCase();
  if (["verified", "valid", "ok", "sha256", "sha256_verified", "checksum_ok"].includes(value)) {
    return { label: "Verificado", tone: "success" };
  }
  if (["invalid", "corrupt", "failed", "checksum_failed"].includes(value)) {
    return { label: "Inválida", tone: "danger" };
  }
  if (value === "historical_gzip_only") {
    return { label: "Histórico (gzip verificado)", tone: "warning" };
  }
  if (!value || ["missing", "unknown", "unverified", "not_recorded"].includes(value)) {
    return { label: "Sin verificar", tone: "neutral" };
  }
  return { label: raw ?? "Sin verificar", tone: "neutral" };
}

function missingSections(status: BackupsStatus): string[] {
  const missing: string[] = [];
  if (!status.generation) missing.push("generación");
  if (!status.schedule) missing.push("horarios");
  if (!status.storage) missing.push("almacenamiento");
  if (status.key == null) missing.push("clave");
  if (!status.backups) missing.push("historial");
  return missing;
}

function deriveSystemView(status: BackupsStatus): SystemView {
  const missing = missingSections(status);
  const raw = status.system_state;
  const hasEvidence = Boolean(status.generation?.last_success_at);

  if (!raw) {
    return {
      label: "Información parcial",
      tone: "warning",
      description: "El servicio de respaldos no informó un estado completo. Revisa los datos disponibles antes de asumir que el respaldo está actualizado.",
      partial: true,
    };
  }
  if (raw === "healthy") {
    if (!hasEvidence) {
      return {
        label: "Información parcial",
        tone: "warning",
        description: "El estado informa operativo, pero falta la evidencia del último respaldo exitoso. No mostramos salud sin evidencia.",
        partial: true,
      };
    }
    if (missing.length > 0) {
      return {
        label: "Información parcial",
        tone: "warning",
        description: `Falta información de ${missing.join(", ")}. El respaldo exitoso está registrado, pero el estado general no está completo.`,
        partial: true,
      };
    }
    return {
      label: "Operativo",
      tone: "success",
      description: "Respaldo actualizado: último respaldo exitoso registrado y monitoreo al día. Esto no prueba por sí solo una recuperación integral.",
      partial: false,
    };
  }
  if (raw === "stale") {
    return {
      label: "Respaldo atrasado",
      tone: "warning",
      description: "El último respaldo exitoso está más atrasado que lo esperado. Revisa el monitoreo operativo antes de confiar en una copia reciente.",
      partial: missing.length > 0,
    };
  }
  if (raw === "generation_failed") {
    return {
      label: "Fallo de generación",
      tone: "danger",
      description: "El último intento de generación falló. No asumas que hay un respaldo nuevo; revisa el monitoreo operativo.",
      partial: missing.length > 0,
    };
  }
  if (raw === "unconfigured") {
    return {
      label: "Sistema no configurado",
      tone: "warning",
      description: "El sistema de respaldos aún no tiene una configuración completa. Configura la clave pública y revisa el estado operativo.",
      partial: missing.length > 0,
    };
  }
  if (raw === "unavailable") {
    return {
      label: "Información no disponible",
      tone: "danger",
      description: "El servicio de respaldos no pudo entregar el estado. No mostramos salud sin evidencia; reintenta o revisa el servicio.",
      partial: missing.length > 0,
    };
  }
  return {
    label: "Información parcial",
    tone: "warning",
    description: "El servicio de respaldos informó un estado desconocido. Revisa los datos disponibles con cautela.",
    partial: true,
  };
}

function readAndClearPassphrase(form: HTMLFormElement): string {
  const data = new FormData(form);
  const value = String(data.get("passphrase") ?? "");
  const field = form.elements.namedItem("passphrase");
  if (field instanceof HTMLInputElement) field.value = "";
  return value;
}

function errorMessage(error: unknown, context: "status" | "session" | "key" | "download"): string {
  if (error instanceof ApiError) {
    const code = (error.structuredDetail?.code ?? error.detail ?? "").trim();
    const normalized = code.toLowerCase();
    if (error.status === 429) return "Alcanzaste el límite de 5 descargas por hora. Intenta nuevamente más tarde.";
    if (error.status === 404) return "El respaldo ya no está disponible o no existe.";
    if (error.status === 410) return "El archivo expiró o ya no está disponible.";
    if (error.status === 401) {
      return context === "session"
        ? "Passphrase incorrecta o acceso no autorizado. Intenta nuevamente."
        : "Tu sesión del servicio de respaldos expiró o la passphrase no es válida. Ingresa la passphrase nuevamente.";
    }
    if (error.status === 403) return "Esta sección está restringida exclusivamente al propietario de la cuenta.";
    if (error.status === 409) {
      if (normalized.includes("key") || normalized.includes("rotat")) {
        return "La clave pública cambió y la autorización pendiente quedó invalidada. Vuelve a intentar la descarga.";
      }
      if (normalized.includes("ticket") || normalized.includes("expir")) {
        return "La autorización de descarga expiró o ya fue utilizada. Intenta nuevamente.";
      }
      if (normalized.includes("progress") || normalized.includes("concurrent")) {
        return "Ya hay una descarga en curso para tu usuario. Espera a que termine.";
      }
      return error.detail?.trim() || "La autorización de descarga ya no es válida o la clave cambió. Intenta nuevamente.";
    }
    if (error.status >= 500) return "El servicio de respaldos no está disponible en este momento. Intenta nuevamente en unos minutos.";
    if (normalized.includes("invalid_passphrase")) return "Passphrase incorrecta.";
    if (normalized.includes("invalid_public_key") || normalized.includes("public_key")) {
      return "La clave pública no es válida. Genera una clave nueva en el navegador.";
    }
    if (normalized.includes("custody")) return "Debes confirmar explícitamente la custodia de la clave privada.";
    return error.detail?.trim() || (
      context === "key"
        ? "No pudimos registrar la clave pública. Intenta nuevamente."
        : context === "download"
          ? "No pudimos autorizar la descarga. Intenta nuevamente."
          : "Ocurrió un error al consultar el servicio de respaldos."
    );
  }
  return "No pudimos comunicarnos con el servicio de respaldos. Revisa tu conexión e intenta nuevamente.";
}

function startStreamingDownload(id: string, filename: string): void {
  const anchor = document.createElement("a");
  anchor.href = backupDownloadUrl(id);
  anchor.download = filename;
  anchor.rel = "noopener";
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

export function BackupsPanel({
  status: controlledStatus,
  state: controlledState,
  errorMessage: controlledErrorMessage,
  initialWizard,
  initialDownload,
  initialGuideOpen,
}: BackupsPanelProps = {}) {
  const controlled = controlledStatus !== undefined || controlledState !== undefined;
  const initialWizardConfig = useRef(initialWizard).current;
  const initialDownloadConfig = useRef(initialDownload).current;
  const [loadState, setLoadState] = useState<LoadState>(controlledStatus !== undefined ? "ready" : controlledState ?? "loading");
  const [data, setData] = useState<BackupsStatus | null>(controlledStatus ?? null);
  const [loadError, setLoadError] = useState<string | null>(controlledErrorMessage ?? null);
  const [unlockBusy, setUnlockBusy] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [keyNotice, setKeyNotice] = useState<string | null>(null);
  const [wizardOpen, setWizardOpen] = useState(Boolean(initialWizardConfig));
  const [wizardRotate, setWizardRotate] = useState(Boolean(initialWizardConfig?.rotate));
  const [generatedPublicKey, setGeneratedPublicKey] = useState<string | null>(null);
  const privateKeyRef = useRef<AgeKeypair | null>(null);
  const [privateKeyDownloaded, setPrivateKeyDownloaded] = useState(Boolean(initialWizardConfig?.downloaded));
  const [custodyConfirmed, setCustodyConfirmed] = useState(Boolean(initialWizardConfig?.custodyConfirmed && initialWizardConfig?.downloaded));
  const [wizardBusy, setWizardBusy] = useState(false);
  const [wizardError, setWizardError] = useState<string | null>(null);
  const [downloadTarget, setDownloadTarget] = useState<BackupEntry | null>(() => {
    if (!initialDownloadConfig || !controlledStatus?.backups) return null;
    return controlledStatus.backups.find((backup) => String(backup.id) === initialDownloadConfig.backupId) ?? null;
  });
  const [downloadConfirmed, setDownloadConfirmed] = useState(Boolean(initialDownloadConfig?.confirmed));
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(initialDownloadConfig?.error ?? null);
  const [downloadNotice, setDownloadNotice] = useState<string | null>(null);
  const [guideOpen, setGuideOpen] = useState(Boolean(initialGuideOpen));
  const toast = useToast();

  useEffect(() => {
    if (controlledErrorMessage !== undefined) setLoadError(controlledErrorMessage);
  }, [controlledErrorMessage]);

  useEffect(() => {
    if (!initialWizardConfig?.generated) return;
    try {
      const keys = generateAgeKeypair();
      privateKeyRef.current = keys;
      setGeneratedPublicKey(keys.publicKey);
    } catch {
      privateKeyRef.current = null;
      setGeneratedPublicKey(null);
      setWizardError(KEY_GENERATION_ERROR);
    }
  }, [initialWizardConfig]);

  useEffect(() => {
    if (controlledStatus === undefined) return;
    setData(controlledStatus);
    if (controlledState === undefined) setLoadState(controlledStatus ? "ready" : "loading");
  }, [controlledStatus, controlledState]);

  useEffect(() => {
    if (controlledState === undefined) return;
    setLoadState(controlledState);
  }, [controlledState]);

  const requestStatus = useCallback(async (showLoading = true) => {
    if (showLoading) setLoadState("loading");
    setLoadError(null);
    try {
      const result = await getBackupsStatus();
      setData(result);
      setLoadState("ready");
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setLoadState("locked");
      } else if (error instanceof ApiError && error.status === 403) {
        setLoadState("denied");
      } else {
        setLoadError(errorMessage(error, "status"));
        setLoadState("error");
      }
    }
  }, []);

  useEffect(() => {
    if (controlled) return;
    void requestStatus();
  }, [controlled, requestStatus]);

  const handleUnlock = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const passphrase = readAndClearPassphrase(form);
    if (!passphrase.trim()) {
      setSessionError("Ingresa la passphrase de respaldos.");
      return;
    }
    setUnlockBusy(true);
    setSessionError(null);
    try {
      await unlockBackupsSession(passphrase);
      await requestStatus(false);
    } catch (error) {
      setSessionError(errorMessage(error, "session"));
    } finally {
      setUnlockBusy(false);
    }
  };

  const openKeyWizard = () => {
    setWizardRotate(Boolean(data?.key?.configured && data?.key?.public_key));
    setGeneratedPublicKey(null);
    privateKeyRef.current = null;
    setPrivateKeyDownloaded(false);
    setCustodyConfirmed(false);
    setWizardError(null);
    setWizardOpen(true);
  };

  const closeKeyWizard = () => {
    if (wizardBusy) return;
    setWizardOpen(false);
    setGeneratedPublicKey(null);
    privateKeyRef.current = null;
    setPrivateKeyDownloaded(false);
    setCustodyConfirmed(false);
    setWizardError(null);
  };

  const handleGenerateKeys = () => {
    try {
      const keys = generateAgeKeypair();
      privateKeyRef.current = keys;
      setGeneratedPublicKey(keys.publicKey);
      setPrivateKeyDownloaded(false);
      setCustodyConfirmed(false);
      setWizardError(null);
    } catch {
      privateKeyRef.current = null;
      setGeneratedPublicKey(null);
      setPrivateKeyDownloaded(false);
      setCustodyConfirmed(false);
      setWizardError(KEY_GENERATION_ERROR);
    }
  };

  const handleDownloadPrivateKey = () => {
    const keys = privateKeyRef.current;
    if (!keys) return;
    try {
      downloadBackupKeyFile(keys);
      setPrivateKeyDownloaded(true);
      setWizardError(null);
    } catch {
      setPrivateKeyDownloaded(false);
      setWizardError(KEY_DOWNLOAD_ERROR);
    }
  };

  const handleRegisterKey = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!generatedPublicKey || !privateKeyRef.current) {
      setWizardError("Genera un par de claves en este navegador antes de registrar.");
      return;
    }
    if (!privateKeyDownloaded) {
      setWizardError("Primero descarga lumat-backup-key.txt y guarda la clave privada en un lugar seguro.");
      return;
    }
    if (!custodyConfirmed) {
      setWizardError("Confirma que descargaste y guardaste la clave privada en un lugar seguro.");
      return;
    }
    const passphrase = readAndClearPassphrase(event.currentTarget);
    if (!passphrase.trim()) {
      setWizardError("Ingresa la passphrase de respaldos para registrar la clave pública.");
      return;
    }
    setWizardBusy(true);
    setWizardError(null);
    try {
      await registerBackupPublicKey({
        passphrase,
        public_key: generatedPublicKey,
        confirm_custody: true,
        rotate: wizardRotate,
      });
      privateKeyRef.current = null;
      setGeneratedPublicKey(null);
      setPrivateKeyDownloaded(false);
      setCustodyConfirmed(false);
      setWizardOpen(false);
      setDownloadNotice(null);
      setKeyNotice("Clave pública registrada. Las descargas nuevas usarán esta clave; conserva tu clave privada.");
      await requestStatus(false);
    } catch (error) {
      setWizardError(errorMessage(error, "key"));
    } finally {
      setWizardBusy(false);
    }
  };

  const openDownload = (backup: BackupEntry) => {
    if (!backup.download_available) return;
    setDownloadTarget(backup);
    setDownloadConfirmed(false);
    setDownloadError(null);
    setDownloadBusy(false);
    setKeyNotice(null);
  };

  const closeDownload = () => {
    if (downloadBusy) return;
    setDownloadTarget(null);
    setDownloadConfirmed(false);
    setDownloadError(null);
  };

  const handleAuthorizeDownload = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!downloadTarget) return;
    if (!downloadConfirmed) {
      setDownloadError("Confirma que guardarás el archivo en un lugar seguro antes de descargar.");
      return;
    }
    const passphrase = readAndClearPassphrase(event.currentTarget);
    if (!passphrase.trim()) {
      setDownloadError("Ingresa la passphrase de respaldos para autorizar la descarga.");
      return;
    }
    setDownloadBusy(true);
    setDownloadError(null);
    const target = downloadTarget;
    try {
      const result = await authorizeBackupDownload(target.id, passphrase);
      const filename = result.filename || target.filename;
      startStreamingDownload(target.id, filename);
      setDownloadTarget(null);
      setDownloadConfirmed(false);
      setDownloadNotice(`Descarga iniciada para ${filename}. El navegador continúa la transferencia; no podemos confirmar que el archivo se guardó. Necesitarás tu clave privada lumat-backup-key.txt para recuperarlo.`);
    } catch (error) {
      setDownloadError(errorMessage(error, "download"));
    } finally {
      setDownloadBusy(false);
    }
  };

  const copyRecoveryGuide = async () => {
    if (!navigator.clipboard?.writeText) {
      toast.show("No pudimos copiar la guía. Selecciónala manualmente.", "danger");
      return;
    }
    try {
      await navigator.clipboard.writeText(RECOVERY_GUIDE_COPY);
      toast.show("Guía de recuperación copiada.");
    } catch {
      toast.show("No pudimos copiar la guía. Selecciónala manualmente.", "danger");
    }
  };

  if (loadState === "loading") {
    return (
      <section className="backups-panel" aria-label="Respaldos">
        <Card title="Estado de respaldos" description="Estado del servicio de respaldos y descargas cifradas." icon={Database}>
          <StateMessage tone="info" role="status" spinner title="Cargando respaldos" detail="Consultando el estado al servicio de respaldos." />
        </Card>
      </section>
    );
  }

  if (loadState === "locked") {
    return (
      <section className="backups-panel" aria-label="Respaldos">
        <Card
          className="backups-panel__locked"
          title="Acceso restringido al propietario"
          description="Solo el propietario de la cuenta puede acceder a los respaldos y sus descargas cifradas."
          icon={Lock}
        >
          <StateMessage
            tone="warning"
            role="status"
            title="Acceso restringido"
            detail="El acceso a los respaldos está restringido exclusivamente al propietario de la cuenta. Ingresa la passphrase de respaldos para continuar."
          />
          <div className="backups-panel__custody backups-panel__custody--compact">
            <p><Lock aria-hidden="true" /><span>La contraseña con la que inicias sesión en el panel no sirve aquí. La passphrase de respaldos es independiente: se usa solo para desbloquear esta sección, se envía directamente al servicio de respaldos y no se guarda en el panel.</span></p>
          </div>
          <form className="backups-panel__unlock" onSubmit={handleUnlock}>
            <Input
              label="Passphrase de respaldos"
              name="passphrase"
              type="password"
              autoComplete="current-password"
              disabled={unlockBusy}
              helper={PASSPHRASE_HELPER}
            />
            {sessionError ? <p className="backups-panel__error" role="alert">{sessionError}</p> : null}
            <div className="backups-panel__actions">
              <Button type="submit" disabled={unlockBusy}>{unlockBusy ? "Desbloqueando…" : "Desbloquear"}</Button>
            </div>
          </form>
        </Card>
      </section>
    );
  }

  if (loadState === "denied") {
    return (
      <section className="backups-panel" aria-label="Respaldos">
        <Card title="Acceso restringido" description="Sección exclusiva del propietario de la cuenta." icon={Lock}>
          <StateMessage
            tone="danger"
            role="alert"
            title="Acceso restringido"
            detail="Esta sección es exclusiva del propietario de la cuenta. Un administrador común no puede ver ni descargar respaldos. Si crees que deberías tener acceso, pide al propietario de la cuenta que transfiera la propiedad."
          />
        </Card>
      </section>
    );
  }

  if (loadState === "error" || !data) {
    return (
      <section className="backups-panel" aria-label="Respaldos">
        <Card title="Estado de respaldos" description="Estado del servicio de respaldos y descargas cifradas." icon={Database}>
          <StateMessage
            tone="danger"
            role="alert"
            title="No pudimos cargar el estado de los respaldos"
            detail={loadError ?? "El servicio de respaldos no respondió."}
          />
          <div className="backups-panel__actions">
            <Button variant="secondary" onClick={() => void requestStatus()}><RefreshCw aria-hidden="true" />Reintentar</Button>
          </div>
        </Card>
      </section>
    );
  }

  const status = data;
  const systemView = deriveSystemView(status);
  const missing = missingSections(status);
  const generation = status.generation ?? {};
  const schedule = status.schedule ?? {};
  const storage = status.storage ?? {};
  const key = status.key ?? {};
  const keyConfigured = Boolean(key.configured && key.public_key);
  const backupList = Array.isArray(status.backups) ? status.backups : [];
  const sortedBackups = [...backupList].sort((left, right) => {
    const leftTime = Date.parse(left.created_at);
    const rightTime = Date.parse(right.created_at);
    const safeLeft = Number.isNaN(leftTime) ? 0 : leftTime;
    const safeRight = Number.isNaN(rightTime) ? 0 : rightTime;
    return safeRight - safeLeft;
  });
  const restoreTest = status.restore_test ?? null;
  const retentionDays = schedule.retention_days ?? storage.retention_days;
  const availableCount = storage.available_backups ?? backupList.length;

  const columns: Column<BackupEntry>[] = [
    {
      key: "created",
      header: "Fecha y hora",
      render: (backup) => (
        <span className="backups-panel__file">
          <time dateTime={backup.created_at}>{formatDateTime(backup.created_at)}</time>
          <span className="backups-panel__filename">{backup.filename}</span>
        </span>
      ),
    },
    {
      key: "size",
      header: "Tamaño",
      align: "right",
      render: (backup) => tabularNum(formatBytes(backup.size_bytes)),
    },
    {
      key: "format",
      header: "Formato",
      render: (backup) => <code className="backups-panel__format">{backup.format || ".sql.gz.age"}</code>,
    },
    {
      key: "integrity",
      header: "Integridad",
      render: (backup) => {
        const integrity = integrityDisplay(backup.integrity);
        return <Badge tone={integrity.tone}>{integrity.label}</Badge>;
      },
    },
  ];

  return (
    <section className="backups-panel" aria-label="Respaldos">
      {downloadNotice ? <p className="backups-panel__notice" role="status">{downloadNotice}</p> : null}
      {keyNotice ? <p className="backups-panel__notice" role="status">{keyNotice}</p> : null}

      <div className="backups-panel__grid">
        <Card
          className="backups-panel__status-card"
          title="Estado general"
          description="Estado real del respaldo operativo, su frecuencia y su última verificación."
          icon={Database}
          headerAction={<Button variant="secondary" onClick={() => void requestStatus()}><RefreshCw aria-hidden="true" />Actualizar estado</Button>}
        >
          <div className="backups-panel__state-line">
            <Badge tone={systemView.tone}>{systemView.label}</Badge>
            {systemView.partial && systemView.label !== "Información parcial" ? <Badge tone="warning">Información parcial</Badge> : null}
            <p>{systemView.description}</p>
          </div>
          {systemView.partial && missing.length > 0 && systemView.label === "Información parcial" ? (
            <StateMessage
              tone="warning"
              role="status"
              title="Datos incompletos"
              detail={`Faltan datos de ${missing.join(", ")}. Mostramos solo la información disponible.`}
            />
          ) : null}
          <p className="backups-panel__meta">El respaldo operativo se genera y conserva en el servidor; las descargas cifradas son copias adicionales que solo tú puedes abrir con tu clave privada.</p>
          <div className="backups-panel__stats">
            <StatCard
              label="Último respaldo exitoso"
              value={generation.last_success_at
                ? <time dateTime={generation.last_success_at}>{formatDateTime(generation.last_success_at)}</time>
                : "Sin registro"}
            />
            <StatCard label="Antigüedad" value={formatAge(generation.age_seconds)} />
            <StatCard label="Tamaño" value={formatBytes(generation.size_bytes)} />
            <StatCard label="Frecuencia" value={formatSchedule(schedule)} />
            <StatCard label="Retención" value={formatRetention(retentionDays)} />
            {schedule.next_run_at ? (
              <StatCard
                label="Próxima ejecución"
                value={<time dateTime={schedule.next_run_at}>{formatDateTime(schedule.next_run_at)}</time>}
              />
            ) : null}
            <StatCard
              label="Última prueba de restauración"
              value={restoreTest?.last_success_at
                ? <time dateTime={restoreTest.last_success_at}>{formatDateTime(restoreTest.last_success_at)}</time>
                : "Sin prueba de restauración registrada"}
              context={restoreTest?.last_success_at
                ? [restoreTest.backup_filename, Array.isArray(restoreTest.scope) ? restoreTest.scope.join(", ") : restoreTest.scope].filter(Boolean).join(" · ") || undefined
                : "No se afirma que exista una restauración verificada."}
            />
            <StatCard label="Respaldos disponibles" value={availableCount} context="Solo las filas completas se pueden descargar." />
            <StatCard label="Espacio total" value={formatBytes(storage.total_bytes)} />
          </div>
          {(() => {
            const attempt = generation.last_attempt;
            const attemptAt = typeof attempt === "string" ? attempt : attempt?.at ?? null;
            return attemptAt ? (
              <p className="backups-panel__meta">Último intento de generación: <time dateTime={attemptAt}>{formatDateTime(attemptAt)}</time></p>
            ) : null;
          })()}
          {schedule.restore_schedule ? (
            <p className="backups-panel__meta">Programación de restauración: {schedule.restore_schedule}{schedule.restore_timezone ? ` · ${schedule.restore_timezone}` : ""}</p>
          ) : null}
        </Card>

        <Card
          className="backups-panel__key-card"
          title="Seguridad de descargas"
          description="Custodia de la clave privada, registro de la clave pública y recuperación de los archivos cifrados."
          icon={ShieldCheck}
          headerAction={<Badge tone={keyConfigured ? "success" : "warning"}>{keyConfigured ? "Clave configurada" : "Clave no configurada"}</Badge>}
        >
          <div className="backups-panel__key">
            {keyConfigured ? (
              <>
                <dl className="backups-panel__key-meta">
                  <div><dt>Clave pública</dt><dd><code>{key.public_key}</code></dd></div>
                  <div><dt>Fingerprint</dt><dd><code>{key.fingerprint || "Sin registro"}</code></dd></div>
                  <div><dt>Registrada</dt><dd>{key.registered_at ? <time dateTime={key.registered_at}>{formatDateTime(key.registered_at)}</time> : "Sin registro"}</dd></div>
                  {key.version !== null && key.version !== undefined ? <div><dt>Versión</dt><dd>{key.version}</dd></div> : null}
                </dl>
                <p className="backups-panel__muted">Las descargas nuevas se cifran con esta clave pública. Solo tu clave privada puede descifrarlas.</p>
              </>
            ) : (
              <p className="backups-panel__muted">No hay una clave pública autorizada. Sin ella no se pueden generar descargas cifradas. Configura una clave en este navegador para empezar.</p>
            )}

            <div className="backups-panel__actions">
              <Button variant={keyConfigured ? "secondary" : "primary"} onClick={openKeyWizard}>
                <KeyRound aria-hidden="true" />{keyConfigured ? "Reemplazar clave pública" : "Configurar clave pública"}
              </Button>
            </div>

            <div className="backups-panel__custody">
              <p><KeyRound aria-hidden="true" /><span><code>lumat-backup-key.txt</code> es tu clave privada: se genera en este navegador, se descarga una sola vez y no se envía a LUMAT. Guárdala fuera del panel y conserva una segunda copia segura separada.</span></p>
              <p><Archive aria-hidden="true" /><span><code>respaldo-…sql.gz.age</code> es la copia cifrada del respaldo. Descargarla no es suficiente para recuperar: necesitas tu clave privada junto con el archivo cifrado.</span></p>
              <p><ShieldCheck aria-hidden="true" /><span>LUMAT no conserva la clave privada ni puede recuperarla. Si pierdes la clave privada, las descargas antiguas no se pueden recuperar. Una clave nueva no recupera descargas antiguas, pero puedes generar descargas nuevas de los respaldos aún disponibles.</span></p>
              <p><Info aria-hidden="true" /><span>Tu contraseña del panel inicia sesión en el panel. La passphrase de respaldos es independiente: solo se usa para desbloquear, registrar la clave y autorizar cada descarga; no se guarda ni se comparte.</span></p>
            </div>

            <details className="backups-panel__guide" open={guideOpen} onToggle={(event) => setGuideOpen(event.currentTarget.open)}>
              <summary>Guía de recuperación local</summary>
              <p>Guarda <code>lumat-backup-key.txt</code> y los archivos <code>.sql.gz.age</code> en un equipo de confianza. Descargar el archivo cifrado no es suficiente para recuperarlo: necesitas tu clave privada para descifrarlo.</p>
              <p>Si pierdes la clave privada no podrás descifrar las descargas antiguas: genera una clave nueva y nuevas descargas de los respaldos aún disponibles. Conserva una segunda copia en un lugar seguro separado.</p>
              <p>Para recuperar sin depender de LUMAT, usa la herramienta <a href="https://github.com/FiloSottile/age" target="_blank" rel="noreferrer">age</a> con tu clave privada en un equipo seguro. La restauración cubre solo PostgreSQL; no incluye archivos multimedia externos ni reconstruye toda la infraestructura.</p>
              <ol className="backups-panel__guide-steps">
                <li>Conserva la clave privada fuera de este panel y una segunda copia en un lugar seguro separado.</li>
                <li>Descarga el archivo <code>.sql.gz.age</code> y descífralo con <code>age</code> y <code>lumat-backup-key.txt</code>.</li>
                <li>Descomprime el <code>.sql.gz</code> y restaura el SQL en una instancia PostgreSQL de confianza.</li>
              </ol>
              <pre className="backups-panel__code"><code>{RECOVERY_GUIDE}</code></pre>
              <div className="backups-panel__actions">
                <Button variant="secondary" onClick={() => void copyRecoveryGuide()}><Copy aria-hidden="true" />Copiar guía de recuperación</Button>
              </div>
            </details>
          </div>
        </Card>
      </div>

      <Card
        className="backups-panel__history"
        title="Historial de respaldos"
        description="Solo los respaldos completos y disponibles se pueden descargar cifrados. Necesitarás tu clave privada lumat-backup-key.txt para recuperarlos."
        icon={Archive}
        headerAction={<Badge tone="neutral">{backupList.length} respaldos</Badge>}
      >
        {sortedBackups.length === 0 ? (
          <EmptyState
            title="Aún no hay respaldos disponibles"
            description="Cuando el respaldo operativo se genere y esté disponible, aparecerá aquí para descargarlo cifrado."
            icon={Archive}
          />
        ) : (
          <div className="backups-panel__table-wrap">
            <DataTable
              columns={columns}
              rows={sortedBackups}
              rowKey={(backup) => String(backup.id)}
              actionsHeader="Descarga"
              actions={(backup) => {
                const available = Boolean(backup.download_available);
                const reason = backup.blocked_reason?.trim() || "No disponible para descarga";
                return (
                  <div className="backups-panel__download-action">
                    <Button
                      variant="secondary"
                      disabled={!available}
                      aria-label={`Descargar respaldo cifrado ${backup.filename}`}
                      onClick={() => openDownload(backup)}
                    >
                      <Download aria-hidden="true" />Descargar cifrado
                    </Button>
                    {!available ? <span className="backups-panel__blocked">{reason}</span> : null}
                  </div>
                );
              }}
            />
          </div>
        )}
      </Card>

      <Card
        className="backups-panel__coverage"
        title="Cobertura"
        description="Qué incluye y qué no incluye este respaldo."
        icon={Database}
      >
        <ul className="backups-panel__coverage-list">
          <li>Incluye únicamente la base de datos PostgreSQL.</li>
          <li>No incluye archivos multimedia externos ni componentes fuera de la base de datos.</li>
          <li>No reconstruye toda la infraestructura.</li>
          <li>La integridad verificable de un archivo o un registro de prueba no garantiza una recuperación integral.</li>
        </ul>
      </Card>

      {wizardOpen ? (
        <Dialog
          open
          onClose={closeKeyWizard}
          title={wizardRotate ? "Reemplazar clave pública" : "Configurar clave pública"}
          description="Genera la clave privada en este navegador y registra solo la clave pública."
          icon={KeyRound}
          size="wide"
        >
          <form className="backups-panel__wizard" onSubmit={handleRegisterKey}>
            <div className="backups-panel__custody">
              <p><ShieldCheck aria-hidden="true" /><span>LUMAT no conserva la clave privada ni puede recuperarla. La clave privada nunca se envía al servidor.</span></p>
              <p><AlertTriangle aria-hidden="true" /><span>El archivo <code>lumat-backup-key.txt</code> contiene tu clave privada; los archivos <code>.sql.gz.age</code> son los respaldos cifrados. Necesitas ambos para recuperar.</span></p>
              <p><AlertTriangle aria-hidden="true" /><span>Una clave nueva no recupera descargas antiguas: las descargas antiguas no se pueden descifrar sin la clave privada anterior. Puedes generar descargas nuevas de los respaldos aún disponibles y debes conservar una segunda copia segura separada.</span></p>
              {wizardRotate ? <p role="note"><AlertTriangle aria-hidden="true" /><span>Al registrar una clave nueva se invalidan las autorizaciones de descarga pendientes.</span></p> : null}
            </div>

            <div className="backups-panel__key-pair">
              <div className="backups-panel__actions">
                <Button variant="secondary" onClick={handleGenerateKeys} disabled={wizardBusy}><KeyRound aria-hidden="true" />Generar par de claves</Button>
              </div>
              {generatedPublicKey ? (
                <div className="backups-panel__generated">
                  <code className="backups-panel__public-key" aria-label="Clave pública generada">{generatedPublicKey}</code>
                  <Button variant="secondary" onClick={handleDownloadPrivateKey} disabled={wizardBusy}><Download aria-hidden="true" />Descargar clave privada</Button>
                  {privateKeyDownloaded ? (
                    <p className="backups-panel__notice" role="status">Descarga de <code>lumat-backup-key.txt</code> iniciada. Verifica que el archivo esté en tu equipo antes de confirmar.</p>
                  ) : null}
                  <p className="backups-panel__muted">El archivo <code>lumat-backup-key.txt</code> contiene tu clave privada. Primero descárgalo y guárdalo en un lugar seguro; conserva una segunda copia segura separada. LUMAT no recibe ni conserva este archivo.</p>
                </div>
              ) : (
                <p className="backups-panel__muted">Genera un par de claves age X25519 en este navegador. La clave privada no se envía al servidor.</p>
              )}
            </div>

            <label className="backups-panel__check">
              <input
                type="checkbox"
                checked={custodyConfirmed}
                disabled={!generatedPublicKey || !privateKeyDownloaded || wizardBusy}
                onChange={(event) => setCustodyConfirmed(event.target.checked)}
              />
              <span>Confirmo que descargué y guardé la clave privada en un lugar seguro. Entiendo que LUMAT no la conserva y que sin ella no podré descifrar los respaldos descargados.</span>
            </label>
            {!privateKeyDownloaded && generatedPublicKey ? (
              <p className="backups-panel__muted">Primero descarga <code>lumat-backup-key.txt</code> para habilitar la confirmación de custodia.</p>
            ) : null}

            <Input
              label="Passphrase de respaldos"
              name="passphrase"
              type="password"
              autoComplete="current-password"
              disabled={wizardBusy}
              helper="Se requiere para registrar o rotar la clave pública. Es independiente de tu contraseña del panel y no se guarda."
            />
            {wizardError ? <p className="backups-panel__error" role="alert">{wizardError}</p> : null}
            <div className="dialog__actions">
              <Button variant="secondary" disabled={wizardBusy} onClick={closeKeyWizard}>Cancelar</Button>
              <Button type="submit" disabled={wizardBusy || !generatedPublicKey || !privateKeyDownloaded || !custodyConfirmed}>
                {wizardBusy ? "Registrando…" : "Registrar clave pública"}
              </Button>
            </div>
          </form>
        </Dialog>
      ) : null}

      {downloadTarget ? (
        <Dialog
          open
          onClose={closeDownload}
          title="Descargar respaldo cifrado"
          description={downloadTarget.filename}
          icon={Download}
        >
          <form className="backups-panel__download" onSubmit={handleAuthorizeDownload}>
            <p className="backups-panel__download-warning">
              <AlertTriangle aria-hidden="true" />
              <span>Este archivo contiene datos sensibles del sistema. Está cifrado (<code>.sql.gz.age</code>): descargarlo no es suficiente para recuperarlo, también necesitas tu clave privada (<code>lumat-backup-key.txt</code>). Guárdalo en un lugar seguro y no lo compartas.</span>
            </p>
            <label className="backups-panel__check">
              <input
                type="checkbox"
                checked={downloadConfirmed}
                disabled={downloadBusy}
                onChange={(event) => setDownloadConfirmed(event.target.checked)}
              />
              <span>Entiendo que este archivo contiene datos sensibles y que necesitaré mi clave privada para recuperarlo.</span>
            </label>
            <Input
              label="Passphrase de respaldos"
              name="passphrase"
              type="password"
              autoComplete="current-password"
              disabled={downloadBusy}
              helper="Se solicita nuevamente para cada descarga. Es independiente de tu contraseña del panel y no se guarda."
            />
            {downloadError ? <p className="backups-panel__error" role="alert">{downloadError}</p> : null}
            <div className="dialog__actions">
              <Button variant="secondary" disabled={downloadBusy} onClick={closeDownload}>Cancelar</Button>
              <Button type="submit" disabled={downloadBusy || !downloadConfirmed}>
                {downloadBusy ? "Preparando descarga…" : "Autorizar y descargar"}
              </Button>
            </div>
          </form>
        </Dialog>
      ) : null}
    </section>
  );
}
