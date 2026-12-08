import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { preserveAssistantModeParam } from "../domain/assistantTabs";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AgentChat } from "./AgentChat";

vi.mock("../../api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../api")>(),
  listActiveRuns: vi.fn().mockResolvedValue({ active_runs: [] }),
}));

const jsonResponse = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const makeThread = (overrides: Record<string, unknown> = {}) => ({
  id: 4,
  status: "open",
  proyecto: "default",
  assistant_state: {},
  messages: [],
  ...overrides,
});

/** Tool policy payload: `inherited === false` means the thread stores its own
 *  selection instead of following its owner's (project_config.py). */
const policy = (overrides: Partial<{ available: string[]; opt_in_enabled: string[]; inherited: boolean }> = {}) => ({
  available: [] as string[],
  opt_in_enabled: [] as string[],
  inherited: true,
  ...overrides,
});

const threadResponse = (overrides: { thread?: Record<string, unknown>; messages?: unknown[] } = {}) => ({
  thread: makeThread(overrides.thread),
  messages: overrides.messages ?? [],
});

const summary = (id: number, title: string, proyecto: string) => ({
  id,
  title,
  proyecto,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
  run_status: null,
  approval_status: null,
  preview: null,
});

const FORBIDDEN_CONCEPTS = /proyecto|contexto|skill|pol[ií]tica/i;

describe("assistant simple mode (operator)", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 375 });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.history.replaceState({}, "", "/");
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
  });

  it("U1 — shows the conversation without naming project, context, skill or policy", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [summary(4, "Hilo general", "default")] });
      if (url === "/panel/api/projects") return jsonResponse({ projects: [{ id: 1, slug: "ops", name: "Operaciones", purpose: "Trabajo", status: "active" }] });
      return jsonResponse(threadResponse({
        messages: [{ id: 5, author: "agent", content: "Listo, agendé la visita.", status: "processed" }],
      }));
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByText("Listo, agendé la visita.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Mensaje" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Hilo general" }, { timeout: 3000 })).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(FORBIDDEN_CONCEPTS);
    // The simple pane replaces the project rail, the thread detail panel and the
    // tool-selection control, so none of them reaches the accessibility tree.
    expect(document.querySelector("#assistant-workspace-projects")).toBeNull();
    expect(document.querySelector("#assistant-workspace-context")).toBeNull();
    expect(screen.queryByRole("button", { name: /Administrar proyectos/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith("/panel/api/projects", expect.anything());
  });

  it("U1 — the empty conversation state does not name a project either", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      return jsonResponse(threadResponse());
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" })).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(FORBIDDEN_CONCEPTS);
  });

  it("S8 — the classic override survives the shell's canonical URL rewrite", () => {
    const canonical = "/panel/app/chat";

    window.history.replaceState({}, "", canonical);
    expect(preserveAssistantModeParam(canonical)).toBe(canonical);

    window.history.replaceState({}, "", "/panel/app/chat?modo=clasico");
    expect(preserveAssistantModeParam(canonical)).toBe("/panel/app/chat?modo=clasico");

    window.history.replaceState({}, "", "/panel/app/chat?thread_id=126&modo=clasico");
    expect(preserveAssistantModeParam("/panel/app/chat?thread_id=126")).toBe("/panel/app/chat?thread_id=126&modo=clasico");
  });

  it("U1 — the mobile rail can be closed with its own control and with Escape", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      return jsonResponse(threadResponse());
    });

    render(<AgentChat role="operador" threadId={4} />);

    const root = () => document.querySelector("[data-simple-nav]");
    const toggle = await screen.findByRole("button", { name: "Conversaciones" });
    expect(root()).toHaveAttribute("data-simple-nav", "closed");

    fireEvent.click(toggle);
    expect(root()).toHaveAttribute("data-simple-nav", "open");

    // The scrim alone is not an affordance: the rail must carry a visible way out.
    fireEvent.click(screen.getByRole("button", { name: "Cerrar conversaciones" }));
    expect(root()).toHaveAttribute("data-simple-nav", "closed");

    fireEvent.click(toggle);
    expect(root()).toHaveAttribute("data-simple-nav", "open");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(root()).toHaveAttribute("data-simple-nav", "closed");
  });

  it("U3 — creating a thread takes the default path with no picker", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/chat/threads" && init?.method === "POST") return jsonResponse(threadResponse({ thread: { id: 8 } }), 201);
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat role="operador" />);
    fireEvent.click(await screen.findByRole("button", { name: "Iniciar conversación" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ proyecto: "default" }) }),
    ));
    expect(screen.queryByRole("dialog", { name: /elegir proyecto/i })).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith("/panel/api/projects", expect.anything());
  });

  it("P3 — the thread list asks for the default space and never lists another one", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) {
        return jsonResponse({
          threads: [summary(4, "Hilo general", "default"), summary(9, "Hilo de operaciones", "ops")],
        });
      }
      return jsonResponse(threadResponse());
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByRole("button", { name: "Hilo general" }, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hilo de operaciones" })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads?limit=20&proyecto=default",
      expect.anything(),
    );
  });

  it("P4 — a thread with its own stored tool selection warns and runs nothing", async () => {
    // Same payload in both modes: the classic view exposes the approval card and
    // the retry, so their absence in simple mode is a real absence and not a
    // fixture that never rendered them (S6).
    const blockedThread = () => threadResponse({
      thread: {
        active_run_id: "run-1",
        assistant_state: {
          approval: { token: "token-1", status: "pending" },
          events: [{ run_id: "run-1", plan: { tool: "agenda.create", status: "pending" } }],
        },
      },
      messages: [
        { id: 5, author: "operador", content: "Agenda la visita", status: "failed", error: "temporary", assistant_metadata: { run_id: "run-1" } },
        { id: 6, author: "agent", content: "Listo, dejé el resumen en `/panel/api/chat/threads/4/artifacts/9/download`", status: "processed", assistant_metadata: { run_id: "run-1" } },
      ],
    });
    const artifact = { id: 9, thread_id: 4, filename: "resumen.pdf", content_type: "application/pdf", size: 10, root_id: 9, version: 1, versions: [{ version: 1, id: 9, size: 10 }] };
    const withArtifacts = () => ({ ...blockedThread(), artifacts: [artifact] });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy({ inherited: false }));
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      return jsonResponse(withArtifacts());
    });

    // Classic: the controls exist there, so the assertions below are meaningful.
    window.history.pushState({}, "", "/panel/app/chat?modo=clasico&thread_id=4");
    const classic = render(<AgentChat role="operador" threadId={4} />);
    expect(await screen.findByRole("button", { name: "Aprobar" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reintentar mensaje" })).toBeInTheDocument();
    classic.unmount();

    window.history.pushState({}, "", "/panel/app/chat?thread_id=4");
    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByRole("link", { name: /vista clásica/i })).toHaveAttribute(
      "href",
      expect.stringContaining("modo=clasico"),
    );
    expect(document.body.textContent ?? "").toMatch(/ajustes propios/i);
    expect(screen.getByRole("textbox", { name: "Mensaje" })).toBeDisabled();
    // Nothing of this thread stays actionable: no approval, no artifact download,
    // no retry, and no send/stop for a turn that will not run.
    expect(screen.queryByRole("button", { name: "Aprobar" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Rechazar" })).not.toBeInTheDocument();
    expect(screen.queryByText("Plan de acción")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Descargar/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reintentar mensaje" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enviar" })).toBeDisabled();
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/messages",
      expect.anything(),
    );
  });

  it("S6 — a blocked thread leaves no upload path", async () => {
    // A thread with stored tools is not run from the simple experience, so it is
    // not written either: dropping a file, the hidden picker and the attach path
    // stay shut, exactly like the composer tray and the send guard.
    const posts: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy({ inherited: false }));
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/attachments") && init?.method === "POST") {
        posts.push(url);
        return jsonResponse({ attachment: { id: 11, filename: "extra.pdf", kind: "document", content_type: "application/pdf" } });
      }
      return jsonResponse(threadResponse());
    });

    const { container } = render(<AgentChat role="operador" threadId={4} />);
    expect(await screen.findByRole("link", { name: /vista clásica/i })).toBeInTheDocument();

    fireEvent.drop(container.querySelector(".assistant-chat__conversation")!, {
      dataTransfer: { types: ["Files"], files: [new File(["%PDF"], "extra.pdf", { type: "application/pdf" })] },
    });
    // Let the async attach chain settle before asserting the absence.
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(posts).toEqual([]);
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/attachments",
      expect.anything(),
    );
    expect((document.querySelector("#assistant-chat-file-picker") as HTMLInputElement).disabled).toBe(true);
  });

  it("S6 — the same drop does upload on a thread without stored tools", async () => {
    // Control twin for the test above: the drop zone is alive here, so its
    // silence in the blocked case is a real guard and not a dead fixture.
    const posts: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/attachments") && init?.method === "POST") {
        posts.push(url);
        return jsonResponse({ attachment: { id: 11, filename: "extra.pdf", kind: "document", content_type: "application/pdf" } });
      }
      return jsonResponse(threadResponse());
    });

    const { container } = render(<AgentChat role="operador" threadId={4} />);
    expect(await screen.findByRole("textbox", { name: "Mensaje" })).toBeEnabled();

    fireEvent.drop(container.querySelector(".assistant-chat__conversation")!, {
      dataTransfer: { types: ["Files"], files: [new File(["%PDF"], "extra.pdf", { type: "application/pdf" })] },
    });

    await waitFor(() => expect(posts).toEqual(["/panel/api/chat/threads/4/attachments"]));
    expect((document.querySelector("#assistant-chat-file-picker") as HTMLInputElement).disabled).toBe(false);
  });

  it("P6 — ?modo=clasico restores the current experience for the same role", async () => {
    window.history.pushState({}, "", "/panel/app/chat?modo=clasico");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      return jsonResponse(threadResponse());
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByText("Consulta o trabaja en tus proyectos con el asistente Lumat.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "General" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "+" })).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__tools-summary")).not.toBeNull();
    expect(document.querySelector("#assistant-workspace-projects")).not.toBeNull();
    expect(document.querySelector("#assistant-workspace-context")).not.toBeNull();
    expect(screen.queryByRole("link", { name: /vista clásica/i })).not.toBeInTheDocument();
  });
});
