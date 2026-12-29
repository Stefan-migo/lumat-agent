import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BackupsPanel } from "./BackupsPanel";
import type { BackupsStatus } from "../../types";
import { ToastProvider } from "../primitives/Toast";

const json = (payload: unknown, status = 200) => new Response(JSON.stringify(payload), {
  status,
  headers: { "Content-Type": "application/json" },
});

const backupStatus = (overrides: Partial<BackupsStatus> = {}): BackupsStatus => ({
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
  key: {
    configured: true,
    public_key: "age13aqvttdk3ujkyjh9kg2w5an6dmy5mq5a84a4uxk3hfhnugfc9p0sy5p2wh",
    fingerprint: "SHA256:huella-demo",
    registered_at: "2026-11-01T10:00:00Z",
    version: 2,
  },
  backups: [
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
  ],
  ...overrides,
});

const renderPanel = (ui = <BackupsPanel />) => render(<ToastProvider>{ui}</ToastProvider>);

beforeEach(() => {
  vi.restoreAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("BackupsPanel access and loading states (S9/S11)", () => {
  it("locks on 401, shows owner-only access restriction, posts the passphrase only to the gateway session endpoint, clears it, and never persists it", async () => {
    const user = userEvent.setup();
    let unlocked = false;
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const log = vi.spyOn(console, "log");
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/backups/status") {
        return unlocked ? json(backupStatus()) : json({ detail: "owner only" }, 401);
      }
      if (url === "/panel/api/backups/session") {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({ passphrase: "llave-gateway" });
        unlocked = true;
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected request ${url}`);
    });

    renderPanel();

    const heading = await screen.findByRole("heading", { name: "Acceso restringido al propietario" });
    expect(heading).toBeInTheDocument();
    expect(screen.getByText(/solo el propietario de la cuenta puede acceder/i)).toBeInTheDocument();
    expect(screen.getByText(/contraseña con la que inicias sesión en el panel no sirve aquí/i)).toBeInTheDocument();

    const passphrase = screen.getByLabelText("Passphrase de respaldos");
    expect(passphrase).toHaveAttribute("type", "password");
    expect(screen.getByText(/Es independiente de tu contraseña del panel/i)).toBeInTheDocument();
    expect(screen.getByText(/no se guarda ni se comparte/i)).toBeInTheDocument();
    await user.type(passphrase, "llave-gateway");
    await user.click(screen.getByRole("button", { name: "Desbloquear" }));

    expect(passphrase).toHaveValue("");
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith("/panel/api/backups/session", expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ passphrase: "llave-gateway" }),
    })));
    expect(await screen.findByText("Operativo")).toBeInTheDocument();
    expect(screen.queryByLabelText("Passphrase de respaldos")).not.toBeInTheDocument();
    expect(setItem).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
  });

  it("rejects a wrong backup passphrase without leaving it in the field", async () => {
    const user = userEvent.setup();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input) === "/panel/api/backups/status") return json({ detail: "restricted" }, 401);
      return json({ detail: "invalid_passphrase" }, 401);
    });
    renderPanel();

    const input = await screen.findByLabelText("Passphrase de respaldos");
    await user.type(input, "equivocada");
    await user.click(screen.getByRole("button", { name: "Desbloquear" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/passphrase/i);
    expect(input).toHaveValue("");
  });

  it("shows the owner-only permission state on 403 without a passphrase form", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json({ detail: "owner required" }, 403));
    renderPanel();
    expect(await screen.findByRole("alert")).toHaveTextContent(/propietario/i);
    expect(screen.getByText(/Un administrador común no puede ver ni descargar respaldos/i)).toBeInTheDocument();
    expect(screen.queryByLabelText("Passphrase de respaldos")).not.toBeInTheDocument();
  });

  it("supports controlled loading, error, locked and denied states without calling the gateway", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");

    const loading = renderPanel(<BackupsPanel state="loading" />);
    expect(loading.getByText("Cargando respaldos")).toBeInTheDocument();
    loading.unmount();

    const error = renderPanel(<BackupsPanel state="error" errorMessage="El servicio de respaldos no respondió a tiempo." />);
    expect(error.getByRole("alert")).toHaveTextContent("El servicio de respaldos no respondió a tiempo.");
    expect(error.getByRole("button", { name: "Reintentar" })).toBeInTheDocument();
    error.unmount();

    const locked = renderPanel(<BackupsPanel state="locked" />);
    expect(locked.getByRole("heading", { name: "Acceso restringido al propietario" })).toBeInTheDocument();
    expect(locked.getByLabelText("Passphrase de respaldos")).toBeInTheDocument();
    locked.unmount();

    const denied = renderPanel(<BackupsPanel state="denied" />);
    expect(denied.getByRole("alert")).toHaveTextContent(/exclusiva del propietario/i);
    denied.unmount();

    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("shows loading, then a recoverable error state when status cannot be loaded", async () => {
    let resolveFirst!: (value: Response) => void;
    let attempts = 0;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      attempts += 1;
      if (attempts === 1) return new Promise<Response>((resolve) => { resolveFirst = resolve; });
      return Promise.resolve(json(backupStatus()));
    });
    renderPanel();
    expect(screen.getByText("Cargando respaldos")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Cargando respaldos");
    resolveFirst(json({ detail: "service down" }, 503));
    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos cargar el estado de los respaldos");
    await userEvent.setup().click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText("Operativo")).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("reports network failures as a comprehensible error", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));
    renderPanel();
    expect(await screen.findByRole("alert")).toHaveTextContent(/No pudimos comunicarnos con el servicio de respaldos/);
  });
});

describe("BackupsPanel status, key and history (S9/S11)", () => {
  it("renders the complete healthy status with evidence, key metadata, history and coverage", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(backupStatus()));
    renderPanel();

    expect(await screen.findByText("Operativo")).toBeInTheDocument();
    const update = screen.getByText("Operativo").closest(".card") as HTMLElement;
    expect(within(update).getByText("Último respaldo exitoso")).toBeInTheDocument();
    expect(within(update).getByText("hace 30 min")).toBeInTheDocument();
    expect(within(update).getAllByText(/1 MB/).length).toBeGreaterThan(0);
    expect(within(update).getByText(/0 3 \* \* \*/)).toBeInTheDocument();
    expect(within(update).getByText("14 días")).toBeInTheDocument();
    expect(within(update).getByText("Próxima ejecución")).toBeInTheDocument();
    expect(within(update).getByText("Última prueba de restauración")).toBeInTheDocument();
    expect(within(update).getByText(/Restauración de PostgreSQL en un ambiente de prueba/)).toBeInTheDocument();
    expect(within(update).getByText("2")).toBeInTheDocument();
    expect(within(update).getAllByText(/2 MB/).length).toBeGreaterThan(0);

    const keyCard = screen.getByRole("heading", { name: "Seguridad de descargas" }).closest(".card") as HTMLElement;
    expect(within(keyCard).getByText("Clave configurada")).toBeInTheDocument();
    expect(within(keyCard).getByText("age13aqvttdk3ujkyjh9kg2w5an6dmy5mq5a84a4uxk3hfhnugfc9p0sy5p2wh")).toBeInTheDocument();
    expect(within(keyCard).getByText("SHA256:huella-demo")).toBeInTheDocument();
    expect(within(keyCard).getByText(/LUMAT no conserva la clave privada/i)).toBeInTheDocument();
    expect(within(keyCard).getByText(/una clave nueva no recupera descargas antiguas/i)).toBeInTheDocument();
    expect(within(keyCard).getByText(/segunda copia segura separada/i)).toBeInTheDocument();
    expect(within(keyCard).getByRole("button", { name: "Reemplazar clave pública" })).toBeInTheDocument();

    const table = screen.getByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent("respaldo-2026-11-12.sql.gz.age");
    expect(rows[2]).toHaveTextContent("respaldo-2026-11-10.sql.gz.age");
    expect(within(rows[1]).getByText("Verificado")).toBeInTheDocument();
    expect(within(rows[1]).getByText(".sql.gz.age")).toBeInTheDocument();

    const coverage = screen.getByRole("heading", { name: "Cobertura" }).closest(".card") as HTMLElement;
    expect(within(coverage).getByText(/únicamente la base de datos PostgreSQL/i)).toBeInTheDocument();
    expect(within(coverage).getByText(/No incluye archivos multimedia externos/i)).toBeInTheDocument();
    expect(within(coverage).getByText(/No reconstruye toda la infraestructura/i)).toBeInTheDocument();
    expect(within(coverage).getByText(/no garantiza una recuperación integral/i)).toBeInTheDocument();
    expect(screen.getByText(/age -d -i lumat-backup-key.txt/)).toBeInTheDocument();
  });

  it("explains the two files, encrypted download limits, key loss consequences and independent passphrase", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(backupStatus()));
    renderPanel();
    await screen.findByText("Operativo");

    const update = screen.getByText("Operativo").closest(".card") as HTMLElement;
    expect(within(update).getByText(/respaldo operativo se genera y conserva en el servidor/i)).toBeInTheDocument();

    const keyCard = screen.getByRole("heading", { name: "Seguridad de descargas" }).closest(".card") as HTMLElement;
    expect(within(keyCard).getAllByText(/lumat-backup-key\.txt/).length).toBeGreaterThan(0);
    expect(within(keyCard).getAllByText(/\.sql\.gz\.age/).length).toBeGreaterThan(0);
    expect(within(keyCard).getByText(/Descargarla no es suficiente/i)).toBeInTheDocument();
    expect(within(keyCard).getByText(/las descargas antiguas no se pueden recuperar/i)).toBeInTheDocument();
    expect(within(keyCard).getAllByText(/respaldos aún disponibles/i).length).toBeGreaterThan(0);
    expect(within(keyCard).getByText(/contraseña del panel/i)).toBeInTheDocument();
    expect(within(keyCard).getByText(/passphrase de respaldos es independiente/i)).toBeInTheDocument();
  });

  it("shows every degraded state distinctly and never claims healthy without backup evidence", async () => {
    const cases: Array<[string, BackupsStatus, string]> = [
      ["stale", backupStatus({ system_state: "stale" }), "Respaldo atrasado"],
      ["generation_failed", backupStatus({ system_state: "generation_failed" }), "Fallo de generación"],
      ["unconfigured", backupStatus({ system_state: "unconfigured", key: { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null } }), "Sistema no configurado"],
      ["unavailable", backupStatus({ system_state: "unavailable" }), "Información no disponible"],
      ["partial healthy", backupStatus({ generation: { last_success_at: null, filename: null, size_bytes: null, age_seconds: null, last_attempt: null } }), "Información parcial"],
      ["partial missing sections", backupStatus({ schedule: undefined, storage: undefined }), "Información parcial"],
    ];

    for (const [, payload, expected] of cases) {
      vi.spyOn(globalThis, "fetch").mockResolvedValue(json(payload));
      const { unmount } = renderPanel();
      expect(await screen.findByText(expected)).toBeInTheDocument();
      if (expected === "Información parcial") {
        expect(screen.queryByText("Operativo")).not.toBeInTheDocument();
      }
      unmount();
      vi.restoreAllMocks();
    }
  });

  it("shows unconfigured key, empty history, missing next run and restoration without a drill", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(backupStatus({
      system_state: "unconfigured",
      generation: { last_success_at: null, filename: null, size_bytes: null, age_seconds: null, last_attempt: null },
      schedule: { backup_schedule: null, backup_timezone: null, restore_schedule: null, restore_timezone: null, retention_days: 14, next_run_at: null },
      restore_test: null,
      storage: { available_backups: 0, total_bytes: 0, retention_days: 14 },
      key: { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null },
      backups: [],
    })));
    renderPanel();

    expect(await screen.findByText("Clave no configurada")).toBeInTheDocument();
    expect(screen.getByText("Aún no hay respaldos disponibles")).toBeInTheDocument();
    expect(screen.getByText("Sin prueba de restauración registrada")).toBeInTheDocument();
    expect(screen.queryByText("Próxima ejecución")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Configurar clave pública" })).toBeInTheDocument();
  });

  it("keeps only complete available rows downloadable and explains blocked rows", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(backupStatus({
      backups: [
        {
          id: "3",
          filename: "incompleto.sql.gz.age",
          created_at: "2026-11-11T08:00:00Z",
          size_bytes: 0,
          format: ".sql.gz.age",
          integrity: "invalid",
          restore_verified: false,
          download_available: false,
          blocked_reason: "Archivo incompleto o expirado",
        },
        {
          id: "4",
          filename: "disponible.sql.gz.age",
          created_at: "2026-11-12T08:00:00Z",
          size_bytes: 2048,
          format: ".sql.gz.age",
          integrity: "verified",
          restore_verified: false,
          download_available: true,
          blocked_reason: null,
        },
      ],
    })));
    renderPanel();

    const blockedRow = (await screen.findByText("incompleto.sql.gz.age")).closest("tr") as HTMLElement;
    expect(within(blockedRow).getByRole("button", { name: /Descargar respaldo cifrado incompleto/ })).toBeDisabled();
    expect(within(blockedRow).getByText("Archivo incompleto o expirado")).toBeInTheDocument();
    expect(within(blockedRow).getByText("Inválida")).toBeInTheDocument();

    const availableRow = screen.getByText("disponible.sql.gz.age").closest("tr") as HTMLElement;
    expect(within(availableRow).getByRole("button", { name: /Descargar respaldo cifrado disponible/ })).toBeEnabled();
  });
});

describe("BackupsPanel key security wizard (S4/S13/S21C)", () => {
  it("generates the pair in-browser, downloads the private key file, requires download and custody confirmation, registers only the public key with reauth, clears the passphrase, and never persists or logs the private key", async () => {
    const user = userEvent.setup();
    const blobs: Blob[] = [];
    const downloaded: Array<{ href: string; download: string }> = [];
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn((blob: Blob) => { blobs.push(blob); return "blob:llave"; }),
      revokeObjectURL: vi.fn(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function capture(this: HTMLAnchorElement) {
      downloaded.push({ href: this.getAttribute("href") ?? "", download: this.getAttribute("download") ?? "" });
    });
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const log = vi.spyOn(console, "log");
    const warn = vi.spyOn(console, "warn");
    const errorLog = vi.spyOn(console, "error");
    const info = vi.spyOn(console, "info");
    const indexedOpen = typeof indexedDB !== "undefined" ? vi.spyOn(indexedDB, "open") : null;
    let registeredKey: { public_key: string; fingerprint: string; registered_at: string; version: number } | null = null;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/backups/status") {
        return json(backupStatus({
          key: registeredKey
            ? { configured: true, ...registeredKey }
            : { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null },
        }));
      }
      if (url === "/panel/api/backups/key") {
        const body = JSON.parse(String(init?.body)) as { public_key: string };
        expect(String(init?.body)).not.toContain("AGE-SECRET-KEY-");
        registeredKey = { public_key: body.public_key, fingerprint: "SHA256:nueva", registered_at: "2026-11-12T10:00:00Z", version: 1 };
        return json({ configured: true, ...registeredKey });
      }
      throw new Error(`Unexpected request ${url}`);
    });

    renderPanel();
    await screen.findByText("Clave no configurada");
    await user.click(screen.getByRole("button", { name: "Configurar clave pública" }));

    const dialog = screen.getByRole("dialog", { name: "Configurar clave pública" });
    expect(within(dialog).getByRole("button", { name: "Registrar clave pública" })).toBeDisabled();
    expect(within(dialog).getByText(/LUMAT no conserva la clave privada/i)).toBeInTheDocument();
    expect(dialog).toHaveTextContent(/El archivo lumat-backup-key\.txt contiene tu clave privada/i);

    await user.click(within(dialog).getByRole("button", { name: "Generar par de claves" }));
    const publicKey = within(dialog).getByLabelText("Clave pública generada").textContent ?? "";
    expect(publicKey).toMatch(/^age1/);

    await user.click(within(dialog).getByRole("button", { name: "Descargar clave privada" }));
    expect(downloaded).toHaveLength(1);
    expect(downloaded[0].download).toBe("lumat-backup-key.txt");
    expect(blobs).toHaveLength(1);
    const fileContent = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error);
      reader.readAsText(blobs[0]);
    });
    expect(fileContent).toContain("AGE-SECRET-KEY-1");
    expect(fileContent).toContain(publicKey);
    expect(fileContent).toContain("age -d -i lumat-backup-key.txt");
    const privateKeyLine = fileContent.split("\n").find((line) => line.startsWith("AGE-SECRET-KEY-")) ?? "";
    expect(privateKeyLine).not.toBe("");

    const register = within(dialog).getByRole("button", { name: "Registrar clave pública" });
    expect(register).toBeDisabled();
    await user.click(within(dialog).getByLabelText(/Confirmo que descargué y guardé la clave privada/i));
    expect(register).toBeEnabled();
    const passphrase = within(dialog).getByLabelText("Passphrase de respaldos");
    expect(within(dialog).getByText(/Es independiente de tu contraseña del panel/i)).toBeInTheDocument();
    await user.type(passphrase, "pass-gateway");
    await user.click(register);

    await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith("/panel/api/backups/key", expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ passphrase: "pass-gateway", public_key: publicKey, confirm_custody: true, rotate: false }),
    })));
    expect(passphrase).toHaveValue("");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Configurar clave pública" })).not.toBeInTheDocument());
    expect(await screen.findByText("SHA256:nueva")).toBeInTheDocument();
    expect(setItem).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
    expect(warn).not.toHaveBeenCalled();
    expect(errorLog).not.toHaveBeenCalled();
    expect(info).not.toHaveBeenCalled();
    if (indexedOpen) expect(indexedOpen).not.toHaveBeenCalled();
    const serializedCalls = JSON.stringify(fetchSpy.mock.calls);
    expect(serializedCalls).not.toContain("AGE-SECRET-KEY");
    expect(serializedCalls).not.toContain(privateKeyLine);
    expect(fetchSpy.mock.calls.map(([url]) => String(url))).not.toContain("/panel/api/settings");

    await user.click(screen.getByRole("button", { name: "Reemplazar clave pública" }));
    const reopened = screen.getByRole("dialog", { name: "Reemplazar clave pública" });
    expect(within(reopened).queryByLabelText("Clave pública generada")).not.toBeInTheDocument();
    expect(within(reopened).queryByRole("button", { name: "Descargar clave privada" })).not.toBeInTheDocument();
  });

  it("requires downloading the private key before enabling custody and blocks registration without explicit confirmation", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:llave"), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const unconfigured = backupStatus({ key: { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null } });
    renderPanel(<BackupsPanel status={unconfigured} />);

    await user.click(screen.getByRole("button", { name: "Configurar clave pública" }));
    const dialog = screen.getByRole("dialog", { name: "Configurar clave pública" });
    await user.click(within(dialog).getByRole("button", { name: "Generar par de claves" }));
    await within(dialog).findByLabelText("Clave pública generada");

    const checkbox = within(dialog).getByLabelText(/Confirmo que descargué y guardé la clave privada/i);
    expect(checkbox).toBeDisabled();
    const passphrase = within(dialog).getByLabelText("Passphrase de respaldos");
    await user.type(passphrase, "pass");
    const form = dialog.querySelector("form") as HTMLFormElement;
    fireEvent.submit(form);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/descarga lumat-backup-key\.txt/i);
    expect(passphrase).toHaveValue("pass");
    expect(fetchSpy).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "Descargar clave privada" }));
    expect(checkbox).toBeEnabled();
    expect(checkbox).not.toBeChecked();
    fireEvent.submit(form);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/Confirma que descargaste y guardaste/i);
    expect(passphrase).toHaveValue("pass");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("warns on rotation, invalidates pending authorizations, and submits rotate=true", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:llave"), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/backups/status") return json(backupStatus());
      if (url === "/panel/api/backups/key") return json({ ...backupStatus().key, version: 3 });
      throw new Error(`Unexpected request ${url} ${init?.method}`);
    });
    renderPanel();
    await screen.findByText("Operativo");
    await user.click(screen.getByRole("button", { name: "Reemplazar clave pública" }));

    const dialog = screen.getByRole("dialog", { name: "Reemplazar clave pública" });
    expect(within(dialog).getByText(/se invalidan las autorizaciones de descarga pendientes/i)).toBeInTheDocument();
    expect(within(dialog).getByText(/clave privada anterior/i)).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Generar par de claves" }));
    const publicKey = within(dialog).getByLabelText("Clave pública generada").textContent ?? "";
    await user.click(within(dialog).getByRole("button", { name: "Descargar clave privada" }));
    await user.click(within(dialog).getByLabelText(/Confirmo que descargué y guardé la clave privada/i));
    await user.type(within(dialog).getByLabelText("Passphrase de respaldos"), "pass-rotacion");
    await user.click(within(dialog).getByRole("button", { name: "Registrar clave pública" }));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith("/panel/api/backups/key", expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ passphrase: "pass-rotacion", public_key: publicKey, confirm_custody: true, rotate: true }),
    })));
  });

  it("keeps the generated public key on registration failure and clears the private key when the wizard closes", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:llave"), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url === "/panel/api/backups/status") return json(backupStatus({ key: { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null } }));
      return json({ detail: "invalid_public_key" }, 400);
    });
    renderPanel();
    await screen.findByText("Clave no configurada");
    await user.click(screen.getByRole("button", { name: "Configurar clave pública" }));
    const dialog = screen.getByRole("dialog", { name: "Configurar clave pública" });
    await user.click(within(dialog).getByRole("button", { name: "Generar par de claves" }));
    const publicKey = within(dialog).getByLabelText("Clave pública generada").textContent;
    await user.click(within(dialog).getByRole("button", { name: "Descargar clave privada" }));
    await user.click(within(dialog).getByLabelText(/Confirmo que descargué y guardé la clave privada/i));
    const pass = within(dialog).getByLabelText("Passphrase de respaldos");
    await user.type(pass, "pass");
    await user.click(within(dialog).getByRole("button", { name: "Registrar clave pública" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/clave pública|no pudimos registrar/i);
    expect(within(dialog).getByLabelText("Clave pública generada")).toHaveTextContent(publicKey ?? "");
    expect(pass).toHaveValue("");

    await user.click(within(dialog).getByRole("button", { name: "Cancelar" }));
    await user.click(screen.getByRole("button", { name: "Configurar clave pública" }));
    const reopened = screen.getByRole("dialog", { name: "Configurar clave pública" });
    expect(within(reopened).queryByLabelText("Clave pública generada")).not.toBeInTheDocument();
    expect(within(reopened).queryByRole("button", { name: "Descargar clave privada" })).not.toBeInTheDocument();
  });

  it("shows an actionable inline error and never registers when secure randomness fails", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("crypto", { getRandomValues: () => { throw new Error("denied"); } });
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const unconfigured = backupStatus({ key: { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null } });
    renderPanel(<BackupsPanel status={unconfigured} />);

    await user.click(screen.getByRole("button", { name: "Configurar clave pública" }));
    const dialog = screen.getByRole("dialog", { name: "Configurar clave pública" });
    await user.click(within(dialog).getByRole("button", { name: "Generar par de claves" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/No pudimos generar el par de claves/i);
    expect(within(dialog).queryByLabelText("Clave pública generada")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Descargar clave privada" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Registrar clave pública" })).toBeDisabled();
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe("BackupsPanel encrypted download flow (S7/S12)", () => {
  const mockDownloadEnv = () => {
    const clicked: Array<{ href: string; download: string }> = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function capture(this: HTMLAnchorElement) {
      clicked.push({ href: this.getAttribute("href") ?? "", download: this.getAttribute("download") ?? "" });
    });
    return clicked;
  };

  it("warns about sensitive data, reauthenticates, authorizes, streams via same-origin navigation without fetching the file into JS memory, and never claims it was saved", async () => {
    const user = userEvent.setup();
    const clicked = mockDownloadEnv();
    let resolveAuthorize!: (value: Response) => void;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url === "/panel/api/backups/status") return Promise.resolve(json(backupStatus()));
      if (url === "/panel/api/backups/2/authorize") {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({ passphrase: "pass-descarga" });
        return new Promise<Response>((resolve) => { resolveAuthorize = resolve; });
      }
      throw new Error(`Unexpected request ${url}`);
    });

    renderPanel();
    const row = (await screen.findByText("respaldo-2026-11-12.sql.gz.age")).closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: /Descargar/ }));

    const dialog = screen.getByRole("dialog", { name: "Descargar respaldo cifrado" });
    expect(within(dialog).getByText(/contiene datos sensibles del sistema/i)).toBeInTheDocument();
    expect(within(dialog).getByText(/Descargarlo no es suficiente para recuperarlo/i)).toBeInTheDocument();
    expect(within(dialog).getByText(/lumat-backup-key\.txt/i)).toBeInTheDocument();
    expect(within(dialog).getByText(/lugar seguro/i)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Autorizar y descargar" })).toBeDisabled();

    await user.click(within(dialog).getByLabelText(/Entiendo que este archivo contiene datos sensibles/i));
    const pass = within(dialog).getByLabelText("Passphrase de respaldos");
    expect(within(dialog).getByText(/Es independiente de tu contraseña del panel/i)).toBeInTheDocument();
    await user.type(pass, "pass-descarga");
    await user.click(within(dialog).getByRole("button", { name: "Autorizar y descargar" }));

    expect(pass).toHaveValue("");
    expect(await within(dialog).findByText("Preparando descarga…")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Preparando descarga…" })).toBeDisabled();

    resolveAuthorize(json({ ok: true, expires_in: 60, filename: "respaldo-2026-11-12.sql.gz.age" }));
    await waitFor(() => expect(clicked).toHaveLength(1));
    expect(clicked[0].href).toBe("/panel/api/backups/2/download");
    expect(await screen.findByRole("status")).toHaveTextContent(/Descarga iniciada/i);
    expect(screen.getByRole("status")).toHaveTextContent(/no podemos confirmar que el archivo se guardó/i);
    expect(screen.getByRole("status")).toHaveTextContent(/clave privada/i);
    expect(fetchSpy.mock.calls.some(([url]) => String(url).includes("/download"))).toBe(false);
    expect(fetchSpy).not.toHaveBeenCalledWith("/panel/api/backups/2/download", expect.anything());
  });

  it("handles expired, missing, rate-limited, rotated-key, auth and gateway errors without starting a download", async () => {
    const user = userEvent.setup();
    const cases: Array<{ status: number; detail?: string; expected: RegExp }> = [
      { status: 404, expected: /ya no está disponible|no existe/i },
      { status: 410, expected: /expirado|ya no está disponible/i },
      { status: 429, expected: /límite de 5 descargas/i },
      { status: 409, detail: "key_rotated", expected: /clave pública cambió/i },
      { status: 409, detail: "ticket_expired", expected: /autorización.*expir/i },
      { status: 401, detail: "invalid_passphrase", expected: /passphrase|sesión/i },
      { status: 500, expected: /servicio de respaldos/i },
    ];

    for (const { status, detail, expected } of cases) {
      const clicked = mockDownloadEnv();
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url === "/panel/api/backups/status") return json(backupStatus());
        return json({ detail: detail ?? "error" }, status);
      });
      const { unmount } = renderPanel();
      const row = (await screen.findByText("respaldo-2026-11-12.sql.gz.age")).closest("tr") as HTMLElement;
      await user.click(within(row).getByRole("button", { name: /Descargar/ }));
      const dialog = screen.getByRole("dialog", { name: "Descargar respaldo cifrado" });
      await user.click(within(dialog).getByLabelText(/Entiendo que este archivo contiene datos sensibles/i));
      const pass = within(dialog).getByLabelText("Passphrase de respaldos");
      await user.type(pass, "pass");
      await user.click(within(dialog).getByRole("button", { name: "Autorizar y descargar" }));
      expect(await within(dialog).findByRole("alert")).toHaveTextContent(expected);
      expect(pass).toHaveValue("");
      expect(clicked).toHaveLength(0);
      expect(screen.getByRole("dialog", { name: "Descargar respaldo cifrado" })).toBeInTheDocument();
      unmount();
      vi.restoreAllMocks();
    }
  });

  it("reports a network error while authorizing without claiming a download started", async () => {
    const user = userEvent.setup();
    const clicked = mockDownloadEnv();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input) === "/panel/api/backups/status") return json(backupStatus());
      throw new TypeError("network down");
    });
    renderPanel();
    const row = (await screen.findByText("respaldo-2026-11-12.sql.gz.age")).closest("tr") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: /Descargar/ }));
    const dialog = screen.getByRole("dialog", { name: "Descargar respaldo cifrado" });
    await user.click(within(dialog).getByLabelText(/Entiendo que este archivo contiene datos sensibles/i));
    await user.type(within(dialog).getByLabelText("Passphrase de respaldos"), "pass");
    await user.click(within(dialog).getByRole("button", { name: "Autorizar y descargar" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/No pudimos comunicarnos con el servicio de respaldos/);
    expect(clicked).toHaveLength(0);
  });

  it("copies the recovery guide and keeps the help non-terminal and explicit about key loss", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(backupStatus()));
    renderPanel();

    await screen.findByText("Operativo");
    const guide = screen.getByText("Guía de recuperación local").closest("details") as HTMLElement;
    expect(guide).toHaveTextContent(/Si pierdes la clave privada no podrás descifrar las descargas antiguas/i);
    expect(guide).toHaveTextContent("age -d -i lumat-backup-key.txt");
    expect(guide).toHaveTextContent("psql");
    await user.click(within(guide).getByRole("button", { name: "Copiar guía de recuperación" }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(String(writeText.mock.calls[0][0])).toContain("age -d -i lumat-backup-key.txt");
  });
});

describe("BackupsPanel controlled story states (S11/S20)", () => {
  it("opens the generated key wizard, download reauth dialog and recovery guide from controlled props", async () => {
    const unconfigured = backupStatus({ key: { configured: false, public_key: null, fingerprint: null, registered_at: null, version: null } });
    const wizard = renderPanel(
      <BackupsPanel status={unconfigured} initialWizard={{ generated: true, downloaded: true, custodyConfirmed: true }} />,
    );
    const wizardDialog = wizard.getByRole("dialog", { name: "Configurar clave pública" });
    expect(await within(wizardDialog).findByLabelText("Clave pública generada")).toHaveTextContent(/^age1/);
    expect(within(wizardDialog).getByLabelText(/Confirmo que descargué y guardé la clave privada/i)).toBeChecked();
    wizard.unmount();

    const download = renderPanel(<BackupsPanel status={backupStatus()} initialDownload={{ backupId: "2", confirmed: true, error: "La autorización de descarga expiró. Intenta nuevamente." }} />);
    const downloadDialog = download.getByRole("dialog", { name: "Descargar respaldo cifrado" });
    expect(downloadDialog).toHaveTextContent("respaldo-2026-11-12.sql.gz.age");
    expect(within(downloadDialog).getByRole("alert")).toHaveTextContent(/autorización de descarga expiró/i);
    expect(within(downloadDialog).getByLabelText(/Entiendo que este archivo contiene datos sensibles/i)).toBeChecked();
    download.unmount();

    const rotation = renderPanel(
      <BackupsPanel status={backupStatus()} initialWizard={{ rotate: true, generated: true, downloaded: true }} />,
    );
    const rotationDialog = rotation.getByRole("dialog", { name: "Reemplazar clave pública" });
    expect(await within(rotationDialog).findByLabelText("Clave pública generada")).toHaveTextContent(/^age1/);
    expect(within(rotationDialog).getByText(/se invalidan las autorizaciones de descarga pendientes/i)).toBeInTheDocument();
    rotation.unmount();

    const guide = renderPanel(<BackupsPanel status={backupStatus()} initialGuideOpen />);
    expect(guide.getByText("Guía de recuperación local").closest("details")).toHaveAttribute("open");
  });
});

describe("BackupsPanel design-system structure (S11)", () => {
  it("declares its own tokenized block CSS for responsive light surfaces without raw colors or theme overrides", () => {
    const css = readFileSync(join(process.cwd(), "src/components/pages/BackupsPanel.css"), "utf8");
    expect(css).toMatch(/\.backups-panel\b/);
    expect(css).toMatch(/\.backups-panel__stats\b/);
    expect(css).toMatch(/\.backups-panel__download-warning\b/);
    expect(css).toMatch(/@media \(max-width:\s*40rem\)/);
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(css).not.toMatch(/prefers-color-scheme|data-theme/);
  });

  it("renders with its block class and named landmarks", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(json(backupStatus()));
    const { container } = renderPanel();
    await screen.findByText("Operativo");
    expect(container.querySelector(".backups-panel")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Respaldos" })).toBeInTheDocument();
  });
});
