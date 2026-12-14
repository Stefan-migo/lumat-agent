import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { preserveAssistantModeParam, resolveAssistantMode } from "../domain/assistantTabs";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

/** `GET /panel/api/projects` always carries the caller's own General folder
 *  (`app/services/projects.py` provisions it idempotently). */
const project = (id: number, slug: string, name: string) => ({
  id,
  slug,
  name,
  purpose: "Trabajo",
  status: "active",
  created_at: null,
  updated_at: null,
});

const file = (id: number, projectId: number, filename: string) => ({
  id,
  project_id: projectId,
  filename,
  content_type: "application/pdf",
  size: 10,
  sha256: "hash",
  status: "ready",
  kb_document_id: null,
  folder_id: null,
  created_at: null,
});

// Projects are organizational now (S1, S5): the rail names them. What the simple
// experience still never names is the configuration the owner does not administer.
const FORBIDDEN_CONCEPTS = /contexto|skill|pol[ií]tica/i;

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

  it("U1 — shows the conversation and the organizational rail without naming context, skill or policy", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [summary(4, "Hilo general", "general")] });
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" }, messages: [{ id: 5, author: "agent", content: "Listo, agendé la visita.", status: "processed" }] }));
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByText("Listo, agendé la visita.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Mensaje" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Hilo general" }, { timeout: 3000 })).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(FORBIDDEN_CONCEPTS);
    // The rail is organizational: the projects block and its visible create action
    // replace nothing the owner administers (S5, S16).
    expect(await screen.findByRole("button", { name: "Nuevo proyecto" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Operaciones" })).toBeInTheDocument();
    // The classic project rail, the thread detail panel and the tool-selection
    // control do not reach the accessibility tree in this mode.
    expect(document.querySelector("#assistant-workspace-projects")).toBeNull();
    expect(document.querySelector("#assistant-workspace-context")).toBeNull();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/projects", expect.anything());
  });

  it("U1 — the empty conversation state does not name configuration either", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General")] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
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

  it("U3 — creating a thread from the empty state uses the rail's selection with no picker", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") return jsonResponse(threadResponse({ thread: { id: 8, proyecto: "general" } }), 201);
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat role="operador" />);
    fireEvent.click(await screen.findByRole("button", { name: "Iniciar conversación" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ proyecto: "general" }) }),
    ));
    expect(screen.queryByRole("dialog", { name: /elegir proyecto/i })).not.toBeInTheDocument();
  });

  it("P3 — the thread list asks for the selected space and never lists another one", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) {
        // A server answer that carries another space must still not leak into the rail.
        return jsonResponse({
          threads: [summary(4, "Hilo general", "general"), summary(9, "Hilo de operaciones", "ops")],
        });
      }
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByRole("button", { name: "Hilo general" }, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hilo de operaciones" })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads?limit=20&proyecto=general",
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

  it("S6 — selecting a project filters its threads, moves the worktree and files new conversations there", async () => {
    const posts: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") {
        posts.push(String(init.body));
        return jsonResponse(threadResponse({ thread: { id: 12, proyecto: "ops" } }), 201);
      }
      if (url.includes("/chat/threads?") && url.includes("proyecto=ops")) return jsonResponse({ threads: [summary(9, "Hilo de operaciones", "ops")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [summary(4, "Hilo general", "general")] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [file(31, 1, "carta.pdf")] });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);

    // One selection drives the three blocks, so the rail opens on the thread's own
    // space with its threads and its worktree.
    expect(await screen.findByRole("button", { name: "Hilo general" })).toBeInTheDocument();
    expect(await screen.findByText("carta.pdf")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hilo de operaciones" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Operaciones" }));

    expect(await screen.findByRole("button", { name: "Hilo de operaciones" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hilo general" })).not.toBeInTheDocument();
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();
    expect(screen.queryByText("carta.pdf")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Operaciones" })).toHaveAttribute("aria-pressed", "true");
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads?limit=20&proyecto=ops", expect.anything());

    fireEvent.click(screen.getByRole("button", { name: "Nueva conversación" }));
    await waitFor(() => expect(posts).toEqual([JSON.stringify({ proyecto: "ops" })]));
  });

  it("S6 — a thread list that lands after another project was selected never overwrites it", async () => {
    // Two list requests can be in flight at once. The rail shows the threads of the
    // selection, never those of the project whose answer happened to arrive last.
    const pending = new Map<string, Array<(response: Response) => void>>();
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?")) {
        const slug = new URLSearchParams(url.split("?")[1]).get("proyecto") ?? "default";
        return new Promise<Response>((resolve) => { pending.set(slug, [...(pending.get(slug) ?? []), resolve]); });
      }
      if (url.endsWith("/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);

    // Project A (general) owns the first request and is still waiting for its answer.
    await waitFor(() => expect(pending.get("general")?.length).toBe(1));
    fireEvent.click(await screen.findByRole("button", { name: "Operaciones" }));
    await waitFor(() => expect(pending.get("ops")?.length).toBe(1));

    // B answers first …
    pending.get("ops")![0](jsonResponse({ threads: [summary(9, "Hilo de operaciones", "ops")] }));
    expect(await screen.findByRole("button", { name: "Hilo de operaciones" })).toBeInTheDocument();

    // … and A lands afterwards, without the right to replace the pane.
    pending.get("general")![0](jsonResponse({ threads: [summary(4, "Hilo general", "general")] }));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByRole("button", { name: "Hilo general" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hilo de operaciones" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Operaciones" })).toHaveAttribute("aria-pressed", "true");
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads?limit=20&proyecto=ops", expect.anything());
  });

  it("S6 — selecting another project never leaves the previous project's threads under the new selection", async () => {
    // The gap between the click and the new answer is part of the selection: the previous
    // project's threads are gone the moment another project is chosen, without a race.
    const pendingOps: Array<(response: Response) => void> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?") && url.includes("proyecto=ops")) return new Promise<Response>((resolve) => { pendingOps.push(resolve); });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [summary(4, "Hilo general", "general")] });
      if (url.endsWith("/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);
    expect(await screen.findByRole("button", { name: "Hilo general" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Operaciones" }));

    // Before B answers, the rail already belongs to B.
    expect(screen.queryByRole("button", { name: "Hilo general" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Operaciones" })).toHaveAttribute("aria-pressed", "true");

    await waitFor(() => expect(pendingOps.length).toBe(1));
    pendingOps[0](jsonResponse({ threads: [summary(9, "Hilo de operaciones", "ops")] }));

    expect(await screen.findByRole("button", { name: "Hilo de operaciones" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hilo general" })).not.toBeInTheDocument();
  });

  it("S6 — an opened thread selects its project in the rail", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?") && url.includes("proyecto=ops")) return jsonResponse({ threads: [summary(9, "Hilo de operaciones", "ops")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [summary(4, "Hilo general", "general")] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 9, proyecto: "ops" } }));
    });

    // A thread of Operaciones is open; the rail must show Operaciones, its threads
    // and its worktree instead of staying on General.
    render(<AgentChat role="operador" threadId={9} />);

    expect(await screen.findByRole("button", { name: "Hilo de operaciones" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Operaciones" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "General" })).toHaveAttribute("aria-pressed", "false");
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads?limit=20&proyecto=ops", expect.anything());
  });

  it("R4 — an archived project's worktree reads its files and offers no write control", async () => {
    // Opening a thread of an archived project selects it in the rail, and the rail's
    // projects block only lists active ones. The worktree still shows that project,
    // because it is the thread's own space: it reads, and it writes nothing.
    window.history.pushState({}, "", "/panel/app/chat?thread_id=9");
    const createObjectURL = vi.fn(() => "blob:test-download");
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), { ...project(2, "ops", "Operaciones"), status: "archived" }] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/projects/ops/files/41/download")) return new Response(new Blob(["bytes"]), { status: 200 });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/projects/ops/folders")) return jsonResponse({ folders: [{ id: 7, project_id: 2, parent_id: null, name: "Informes", created_at: null }] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 9, proyecto: "ops" } }));
    });

    render(<AgentChat role="operador" threadId={9} />);

    // Reading stays: the archived project's own folder and file are listed …
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Informes/ })).toBeInTheDocument();

    // No control that writes is offered: no upload, no new folder, no replace, no delete.
    expect(screen.queryByRole("button", { name: "Subir archivo" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Acciones de archivos" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Acciones de carpeta/ })).not.toBeInTheDocument();
    expect(document.querySelector('.assistant-project-resources input[type="file"]')).toBeNull();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Acciones de presupuesto.pdf" }));
    expect(await screen.findByRole("menuitem", { name: "Abrir" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Descargar" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Eliminar archivo" })).not.toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Crear carpeta" })).not.toBeInTheDocument();
    await user.keyboard("{Escape}");

    // … and downloading the owner's own content is a read path that still works.
    await user.click(screen.getByRole("button", { name: "Acciones de presupuesto.pdf" }));
    await user.click(await screen.findByRole("menuitem", { name: "Descargar" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/panel/api/projects/ops/files/41/download", expect.anything()));

    // The state is explicit instead of looking broken.
    const worktree = document.querySelector(".assistant-workspace__simple-worktree")!;
    expect(worktree).toHaveTextContent(/archivado/i);

    // Opening the thread never reactivates the project.
    expect(fetchMock).not.toHaveBeenCalledWith(expect.stringContaining("reactivate"), expect.anything());
  });

  it("R4 — an active project's worktree keeps every write control", async () => {
    // Control twin for the test above: the same worktree with an active project keeps
    // its upload, new-folder, replace and delete paths, so their absence in the
    // archived state is a real state and not a fixture that never rendered them.
    window.history.pushState({}, "", "/panel/app/chat?thread_id=9");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/projects/ops/folders")) return jsonResponse({ folders: [{ id: 7, project_id: 2, parent_id: null, name: "Informes", created_at: null }] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 9, proyecto: "ops" } }));
    });

    render(<AgentChat role="operador" threadId={9} />);

    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Subir archivo" })).toBeInTheDocument();
    expect(document.querySelector('.assistant-project-resources input[type="file"]')).not.toBeNull();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Acciones de archivos" }));
    expect(await screen.findByRole("menuitem", { name: "Crear carpeta" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menuitem", { name: "Crear carpeta" })).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Acciones de presupuesto.pdf" }));
    expect(await screen.findByRole("menuitem", { name: "Eliminar archivo" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menuitem", { name: "Eliminar archivo" })).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Acciones de carpeta Informes" }));
    expect(await screen.findByRole("menuitem", { name: "Subir aquí" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Eliminar carpeta" })).toBeInTheDocument();
  });

  it("R4 — a worktree keyed to its project never paints the previous project's files", async () => {
    // The worktree belongs to the selected project, like the thread list belongs to it.
    // A slow answer for project A cannot land under project B: the tree carries its
    // project, so switching selection drops A's pane instead of repainting it.
    const pendingReload: Array<(response: Response) => void> = [];
    let generalReads = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url === "/panel/api/projects/general/files" && init?.method === "POST") return jsonResponse({ file: file(31, 1, "carta.pdf") }, 201);
      if (url === "/panel/api/projects/general/files") {
        generalReads += 1;
        // The first read answers; the reload a write triggers stays in flight.
        return generalReads === 1 ? jsonResponse({ files: [] }) : new Promise<Response>((resolve) => { pendingReload.push(resolve); });
      }
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 4, proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);
    await waitFor(() => expect(generalReads).toBe(1));
    await waitFor(() => expect(document.querySelector('.assistant-project-resources input[type="file"]')).not.toBeNull());

    // A write into project A triggers a tree reload that has not answered yet.
    fireEvent.change(document.querySelector('.assistant-project-resources input[type="file"]')!, {
      target: { files: [new File(["%PDF"], "carta.pdf", { type: "application/pdf" })] },
    });
    await waitFor(() => expect(pendingReload.length).toBe(1));

    fireEvent.click(screen.getByRole("button", { name: "Operaciones" }));
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();

    // A's late answer belongs to A, and Operaciones is the selection.
    pendingReload[0](jsonResponse({ files: [file(31, 1, "carta.pdf")] }));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("carta.pdf")).not.toBeInTheDocument();
    expect(screen.getByText("presupuesto.pdf")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Operaciones" })).toHaveAttribute("aria-pressed", "true");
  });

  it("R4 — a file list that lands after another project was selected never paints under it", async () => {
    // The read path answers asynchronously too. The pane belongs to the selection, so an
    // answer for the project the owner already left is dropped, not rendered.
    const pendingGeneral: Array<(response: Response) => void> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url === "/panel/api/projects/general/files") return new Promise<Response>((resolve) => { pendingGeneral.push(resolve); });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 4, proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);
    await waitFor(() => expect(pendingGeneral.length).toBe(1));

    fireEvent.click(screen.getByRole("button", { name: "Operaciones" }));
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();

    // General answers last, without the right to paint in Operaciones' pane.
    pendingGeneral[0](jsonResponse({ files: [file(31, 1, "carta.pdf")] }));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByText("carta.pdf")).not.toBeInTheDocument();
    expect(screen.getByText("presupuesto.pdf")).toBeInTheDocument();
  });

  it("S9 — any role creates a project with a name only", async () => {
    window.history.pushState({}, "", "/panel/app/chat?modo=simple");
    const posts: Array<{ url: string; body: string }> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects" && init?.method === "POST") {
        posts.push({ url, body: String(init.body) });
        return jsonResponse({ project: project(3, "compras", "Compras") }, 201);
      }
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
    });

    // A technician in the simple mode creates projects too (S9); the override is explicit
    // here so the test pins the surface it exercises.
    render(<AgentChat role="tecnico" />);
    fireEvent.click(await screen.findByRole("button", { name: "Nuevo proyecto" }));
    const dialog = await screen.findByRole("dialog", { name: "Crear proyecto" });
    fireEvent.change(within(dialog).getByLabelText("Nombre"), { target: { value: "Compras" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Crear proyecto" }));

    await waitFor(() => expect(posts).toEqual([
      { url: "/panel/api/projects", body: JSON.stringify({ slug: "compras", name: "Compras", purpose: "Compras" }) },
    ]));
  });

  it("S16 — no rename, archive, merge, delete or configure affordance reaches the simple mode", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { proyecto: "general" } }));
    });

    render(<AgentChat role="operador" threadId={4} />);

    expect(await screen.findByRole("button", { name: "Operaciones" })).toBeInTheDocument();
    const forbiddenAdmin = /renombrar|archivar|fusionar|fusiona|eliminar|administrar|configurar/i;
    expect(screen.queryByRole("button", { name: forbiddenAdmin })).not.toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: forbiddenAdmin })).not.toBeInTheDocument();
    // The worktree is files only: project knowledge and skills are configuration.
    expect(screen.queryByText("Conocimiento")).not.toBeInTheDocument();
    expect(screen.queryByText("Habilidades")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Nuevo proyecto" }));
    const dialog = await screen.findByRole("dialog", { name: "Crear proyecto" });
    expect(within(dialog).getByLabelText("Nombre")).toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Slug")).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Propósito")).not.toBeInTheDocument();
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

describe("S6 — the rail keeps the open thread's own project", () => {
  // Opening a thread URL carries no project, so the thread answers after the projects
  // list. The rail must still land on that thread's project: an archived one keeps its
  // read-only worktree instead of falling back to an active project's write controls.
  it("R4 — a thread whose project arrives after the projects list keeps its own archived worktree", async () => {
    window.history.pushState({}, "", "/panel/app/chat?thread_id=9");
    let releaseThread: () => void = () => {};
    const threadGate = new Promise<void>((resolve) => { releaseThread = resolve; });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") {
        return jsonResponse({ projects: [project(1, "general", "General"), { ...project(2, "ops", "Operaciones"), status: "archived" }] });
      }
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      await threadGate;
      return jsonResponse(threadResponse({ thread: { id: 9, proyecto: "ops" } }));
    });

    render(<AgentChat role="operador" threadId={9} />);
    releaseThread();

    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();
    expect(screen.getByText("Solo lectura")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Subir archivo" })).not.toBeInTheDocument();
  });

  it("R4 — an archived project selected in the rail offers no new conversation and names why", async () => {
    // A new conversation in the selected project is what the backend rejects for an
    // archived one (only General is revived), so the rail must not offer the action:
    // the control stays visible but unavailable, and one line names the state.
    window.history.pushState({}, "", "/panel/app/chat?thread_id=9");
    const posts: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), { ...project(2, "ops", "Operaciones"), status: "archived" }] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") {
        posts.push(String(init.body));
        return jsonResponse(threadResponse({ thread: { id: 12, proyecto: "ops" } }), 201);
      }
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 9, proyecto: "ops" } }));
    });

    render(<AgentChat role="operador" threadId={9} />);

    // The archived project is really the selection: its worktree still reads its file.
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();

    // The action is offered as unavailable, not as one that would fail.
    const newConversation = screen.getByRole("button", { name: "Nueva conversación" });
    expect(newConversation).toBeDisabled();

    // Trying it anyway starts nothing: no thread is created for the archived project.
    fireEvent.click(newConversation);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(posts).toEqual([]);
    expect(fetchMock).not.toHaveBeenCalledWith("/panel/api/chat/threads", expect.objectContaining({ method: "POST" }));

    // The state is named next to the action, in this surface's own vocabulary.
    const header = document.querySelector(".assistant-workspace__simple-header")!;
    expect(header).toHaveTextContent("Archivado");
    expect(header).toHaveTextContent(/no se pueden crear conversaciones/i);
  });

  it("R4 — an active project selected in the rail keeps the new conversation action", async () => {
    // Control twin for the test above: the same setup with `status: "active"` keeps the
    // enabled action and creates the thread in the selected project, so the state
    // asserted there is the project's archive and not a fixture that never rendered.
    window.history.pushState({}, "", "/panel/app/chat?thread_id=9");
    const posts: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General"), project(2, "ops", "Operaciones")] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") {
        posts.push(String(init.body));
        return jsonResponse(threadResponse({ thread: { id: 12, proyecto: "ops" } }), 201);
      }
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/projects/ops/files")) return jsonResponse({ files: [file(41, 2, "presupuesto.pdf")] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse(threadResponse({ thread: { id: 9, proyecto: "ops" } }));
    });

    render(<AgentChat role="operador" threadId={9} />);
    expect(await screen.findByText("presupuesto.pdf")).toBeInTheDocument();

    const newConversation = screen.getByRole("button", { name: "Nueva conversación" });
    expect(newConversation).toBeEnabled();
    const header = document.querySelector(".assistant-workspace__simple-header")!;
    expect(header).not.toHaveTextContent(/archivado/i);

    fireEvent.click(newConversation);
    await waitFor(() => expect(posts).toEqual([JSON.stringify({ proyecto: "ops" })]));
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads", expect.objectContaining({ method: "POST" }));
  });
});

// S1 (T7): the simple mode is the default for every role, and `?modo=clasico` is the one
// way back to the classic experience (S8). The role no longer decides anything.
describe("S1 — the simple mode is the default for every role", () => {
  const roles = ["admin", "operador", "tecnico", undefined] as const;

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.history.replaceState({}, "", "/");
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
  });

  const simpleMocks = () => vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.endsWith("/tool-policy")) return jsonResponse(policy());
    if (url.includes("/chat/threads?")) return jsonResponse({ threads: [summary(4, "Hilo general", "general")] });
    if (url === "/panel/api/projects") return jsonResponse({ projects: [project(1, "general", "General")] });
    if (url.endsWith("/projects/general/files")) return jsonResponse({ files: [] });
    if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
    return jsonResponse(threadResponse({ thread: { proyecto: "general" }, messages: [{ id: 5, author: "agent", content: "Listo, agendé la visita.", status: "processed" }] }));
  });

  it("resolves every role to the simple mode and honours only a known override", () => {
    for (const role of roles) {
      expect(resolveAssistantMode(role, "")).toBe("simple");
      expect(resolveAssistantMode(role, "?modo=simple")).toBe("simple");
      expect(resolveAssistantMode(role, "?modo=otro")).toBe("simple");
      expect(resolveAssistantMode(role, "?modo=clasico")).toBe("classic");
    }
  });

  for (const role of ["admin", "tecnico"] as const) {
    it(`opens ${role} in the simple mode with no override in the URL`, async () => {
      simpleMocks();

      render(<AgentChat role={role} threadId={4} />);

      expect(await screen.findByText("Listo, agendé la visita.")).toBeInTheDocument();
      // The simple rail answers instead of the classic project/context panes.
      expect(await screen.findByRole("button", { name: "Nuevo proyecto" })).toBeInTheDocument();
      expect(document.querySelector("#assistant-workspace-projects")).toBeNull();
      expect(document.querySelector("#assistant-workspace-context")).toBeNull();
      expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
      expect(document.body.textContent ?? "").not.toMatch(FORBIDDEN_CONCEPTS);
    });
  }

  it("S8 — ?modo=clasico keeps the classic experience for a role that used to open there", async () => {
    window.history.pushState({}, "", "/panel/app/chat?modo=clasico");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      return jsonResponse(threadResponse());
    });

    render(<AgentChat role="admin" threadId={4} />);

    expect(await screen.findByText("Consulta o trabaja en tus proyectos con el asistente Lumat.")).toBeInTheDocument();
    expect(document.querySelector("#assistant-workspace-projects")).not.toBeNull();
    expect(document.querySelector("#assistant-workspace-context")).not.toBeNull();
    expect(document.querySelector(".assistant-chat__tools-summary")).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Nuevo proyecto" })).not.toBeInTheDocument();
  });
});
