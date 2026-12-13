import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpConnection, McpDenialReason } from "../../api";
import { McpConnections } from "./McpConnections";

const live: McpConnection = {
  id: 11, client_id: "chatgpt", client_name: "ChatGPT", project: null, owner: null,
  created_at: "2026-01-01T10:00:00Z", last_used_at: "2026-01-02T11:30:00Z", revoked_at: null, state: "live",
};
const revoked: McpConnection = {
  ...live, id: 12, client_name: "ChatGPT (trabajo)", project: { id: 3, slug: "proyecto-norte", name: "Proyecto Norte" },
  revoked_at: "2026-01-03T09:00:00Z", state: "revoked",
};

function response(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });
}

const own = (payload: unknown, status = 200) => vi.spyOn(globalThis, "fetch").mockResolvedValue(response(payload, status));
const byMethod = (handlers: { delete?: unknown; put?: unknown }, list: unknown) =>
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) =>
    response(init?.method === "DELETE" ? handlers.delete : init?.method === "PUT" ? handlers.put : list));

beforeEach(() => { vi.restoreAllMocks(); });

describe("McpConnections — the caller's own connections (Perfil)", () => {
  const mine = (overrides: Record<string, unknown> = {}) => ({
    role: "operador", mcp_enabled: true, eligible: true, denial_reason: null, connections: [], ...overrides,
  });

  it("lists only the caller's connections with client, project, dates and text state", async () => {
    const fetchSpy = own(mine({ connections: [live, revoked] }));
    render(<McpConnections />);

    expect(await screen.findByText("ChatGPT")).toBeInTheDocument();
    expect(screen.getByText("ChatGPT (trabajo)")).toBeInTheDocument();
    // `default` is the inherited business space: it has no project row (S18).
    expect(screen.getByText("General")).toBeInTheDocument();
    expect(screen.getByText("Proyecto Norte")).toBeInTheDocument();
    expect(screen.getByText("Activa")).toBeInTheDocument();
    expect(screen.getByText("Revocada")).toBeInTheDocument();
    expect(fetchSpy.mock.calls[0][0]).toBe("/panel/api/mcp/connections/mine");
    // Perfil never offers the eligibility control; that belongs to Usuarios.
    expect(screen.queryByRole("button", { name: /acceso/i })).not.toBeInTheDocument();
    const old = within(screen.getByText("ChatGPT (trabajo)").closest("tr")!).queryByRole("button", { name: "Revocar" });
    expect(old).not.toBeInTheDocument();
  });

  it("says the access is disabled instead of showing an empty list with no reason", async () => {
    own(mine({ mcp_enabled: false, eligible: false, denial_reason: "flag_disabled" }));
    render(<McpConnections />);

    expect(await screen.findByText("El acceso MCP está deshabilitado")).toBeInTheDocument();
    expect(screen.getByText(/Un administrador debe habilitarlo/)).toBeInTheDocument();
    expect(screen.getByText("Sin conexiones MCP")).toBeInTheDocument();
  });

  it("tells a tecnico the rule instead of sending them to ask for a flag that cannot help", async () => {
    // S13: the refusal is a rule. Asking an admin to enable it would be a dead end.
    own(mine({ role: "tecnico", mcp_enabled: false, eligible: false, denial_reason: "role_not_eligible" }));
    render(<McpConnections />);

    expect(await screen.findByText("El MCP no está disponible para tu rol")).toBeInTheDocument();
    expect(screen.getByText(/Sólo admin y operador pueden conectar clientes MCP/)).toBeInTheDocument();
    expect(screen.queryByText(/Un administrador debe habilitarlo/)).not.toBeInTheDocument();
  });

  it("renders a connection that was never used as a dash, not as 1970", async () => {
    // `last_used_at` is null until the first call; `new Date(null)` is the epoch.
    own(mine({ connections: [{ ...live, last_used_at: null }] }));
    render(<McpConnections />);

    const row = (await screen.findByText("ChatGPT")).closest("tr")!;
    expect(row).toHaveTextContent("—");
    expect(row).not.toHaveTextContent("1970");
  });

  it("confirms before revoking, names the client and refetches the list", async () => {
    const fetchSpy = byMethod({ delete: { connection: { ...live, state: "revoked" } } }, mine({ connections: [live] }));
    const user = userEvent.setup();
    render(<McpConnections />);

    await user.click(within((await screen.findByText("ChatGPT")).closest("tr")!).getByRole("button", { name: "Revocar" }));
    const dialog = screen.getByRole("dialog", { name: "Revocar conexión MCP" });
    expect(dialog).toHaveTextContent("ChatGPT");
    expect(dialog).toHaveTextContent("el acceso termina de inmediato");
    expect(dialog).toHaveTextContent("volver a conectarla exige autorizarla de nuevo");
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    await user.click(within(dialog).getByRole("button", { name: "Confirmar revocación" }));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(3));
    expect(fetchSpy.mock.calls[1][0]).toBe("/panel/api/mcp/connections/11");
    expect(fetchSpy.mock.calls[1][1]).toEqual(expect.objectContaining({ method: "DELETE" }));
    expect(fetchSpy.mock.calls[2][0]).toBe("/panel/api/mcp/connections/mine");
  });

  it("shows an error state when the list cannot be loaded", async () => {
    own({ detail: "fallo" }, 500);
    render(<McpConnections />);
    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos cargar las conexiones MCP");
  });
});

describe("McpConnections — the admin block inside a user's ficha (Usuarios)", () => {
  const block = (role: string, enabled: boolean, reason: McpDenialReason | null = enabled ? null : "flag_disabled") =>
    ({ user_id: 5, role, mcp_enabled: enabled, eligible: reason === null, denial_reason: reason, connections: [] });

  it("states the eligibility and enables it through the API", async () => {
    const fetchSpy = byMethod({ put: block("operador", true) }, block("operador", false));
    const user = userEvent.setup();
    render(<McpConnections userId={5} userLabel="Marcela Pérez" />);

    expect(await screen.findByText("Acceso deshabilitado")).toBeInTheDocument();
    expect(fetchSpy.mock.calls[0][0]).toBe("/panel/api/users/5/mcp");

    await user.click(screen.getByRole("button", { name: "Habilitar acceso" }));

    await waitFor(() => expect(screen.getByText("Acceso habilitado")).toBeInTheDocument());
    expect(fetchSpy.mock.calls[1][1]).toEqual(expect.objectContaining({ method: "PUT", body: JSON.stringify({ enabled: true }) }));
    expect(screen.getByRole("button", { name: "Deshabilitar acceso" })).toBeInTheDocument();
  });

  it("omits the control for a tecnico and names the rule instead", async () => {
    own(block("tecnico", false, "role_not_eligible"));
    render(<McpConnections userId={9} userLabel="Pedro Técnico" />);

    expect(await screen.findByText(/Sólo admin y operador pueden usar MCP/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Habilitar acceso|Deshabilitar acceso/ })).not.toBeInTheDocument();
    expect(screen.getByText("No disponible")).toBeInTheDocument();
    expect(screen.getByText("Sin conexiones MCP")).toBeInTheDocument();
  });

  it("does not call a deactivated account's access enabled, and offers no control", async () => {
    // The flag is on, but eligibility is not: the flag alone is not the state (S14).
    own({ ...block("operador", true, "user_inactive") });
    render(<McpConnections userId={5} userLabel="Marcela Pérez" />);

    expect(await screen.findByText("No disponible")).toBeInTheDocument();
    expect(screen.queryByText("Acceso habilitado")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Habilitar acceso|Deshabilitar acceso/ })).not.toBeInTheDocument();
    expect(screen.getByText(/La cuenta está desactivada/)).toBeInTheDocument();
  });

  it("names the affected user in the revocation confirmation", async () => {
    const fetchSpy = byMethod({ delete: { connection: { ...live, state: "revoked" } } }, { ...block("operador", true), connections: [live] });
    const user = userEvent.setup();
    render(<McpConnections userId={5} userLabel="Marcela Pérez" />);

    await user.click(within((await screen.findByText("ChatGPT")).closest("tr")!).getByRole("button", { name: "Revocar" }));
    const dialog = screen.getByRole("dialog", { name: "Revocar conexión MCP" });
    expect(dialog).toHaveTextContent("Al revocar la conexión de Marcela Pérez");
    expect(dialog).toHaveTextContent("ChatGPT");

    await user.click(within(dialog).getByRole("button", { name: "Cancelar" }));
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it("surfaces a server refusal beside the control instead of hiding it", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) =>
      init?.method === "PUT"
        ? response({ detail: "tecnico users cannot hold an MCP connection; only admin and operador can" }, 409)
        : response(block("operador", false)));
    const user = userEvent.setup();
    render(<McpConnections userId={5} userLabel="Marcela Pérez" />);

    await user.click(await screen.findByRole("button", { name: "Habilitar acceso" }));

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("tecnico users cannot hold an MCP connection"));
  });
});
