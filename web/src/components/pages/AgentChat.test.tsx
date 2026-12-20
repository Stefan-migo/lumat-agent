import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { AgentChat as AgentChatView, COMMAND_CENTER_BREAKPOINTS, commandCenterTier, PlanCard, type AgentChatProps } from "./AgentChat";

vi.mock("../../api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../api")>(),
  listActiveRuns: vi.fn().mockResolvedValue({ active_runs: [] }),
}));

/** The classic assistant is opt-in since S1/T7: it is reached with `?modo=clasico`,
 *  so every test in this file asks for it through the same override a user would. */
const classicPath = (search?: string) => search ? `/panel/app/chat?${search}&modo=clasico` : "/panel/app/chat?modo=clasico";

function AgentChat(props: Omit<AgentChatProps, "role"> & { role?: AgentChatProps["role"] }) {
  const role = Object.hasOwn(props, "role") ? props.role : "admin";
  return <AgentChatView {...props} role={role as AgentChatProps["role"]} />;
}

const makeThread = (id = 4) => ({
  id,
  status: "open",
  assistant_state: {},
  messages: [],
});

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status });

const sseResponse = (events: unknown[]) => {
  const body = events
    .map((event) => `data: ${JSON.stringify(event)}\n\n`)
    .join("");
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
};

describe("command center tier metadata", () => {
  it("marks the compact boundary below CC-compactMax", () => {
    expect(commandCenterTier(COMMAND_CENTER_BREAKPOINTS.compactMax - 1)).toBe(
      "compact",
    );
    expect(commandCenterTier(COMMAND_CENTER_BREAKPOINTS.compactMax)).toBe(
      "tablet",
    );
  });

  it("marks the desktop boundary at CC-desktopMin", () => {
    expect(commandCenterTier(COMMAND_CENTER_BREAKPOINTS.desktopMin - 1)).toBe(
      "tablet",
    );
    expect(commandCenterTier(COMMAND_CENTER_BREAKPOINTS.desktopMin)).toBe(
      "desktop",
    );
  });

  it("keeps the reference breakpoints stable", () => {
    expect(COMMAND_CENTER_BREAKPOINTS).toEqual({
      compactMax: 640,
      desktopMin: 1024,
    });
  });
});

describe("AgentChat", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 375 });
    window.history.replaceState({}, "", classicPath());
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.history.replaceState({}, "", "/");
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
  });

  const policy = (overrides: Partial<{ available: string[]; opt_in_enabled: string[]; inherited: boolean }> = {}) => ({
    available: ["tool.one", "tool.two"],
    opt_in_enabled: ["tool.one"],
    inherited: true,
    ...overrides,
  });

  it("reattaches to the processing run on mount and renders its final response", async () => {
    const run = "run-reconnect";
    const streamUrl = `/panel/api/chat/threads/4/stream?run_id=${run}`;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    let threadReads = 0;
    let sendFinalResponse: () => void = () => undefined;
    // Once the stream closes, openStream reloads the persisted thread.
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === streamUrl) {
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            sendFinalResponse = () => {
              controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({
                type: "response",
                thread_id: 4,
                run_id: run,
                sequence: 0,
                content: "Respuesta final recuperada",
              })}\n\n`));
              controller.close();
            };
          },
        });
        return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      threadReads += 1;
      return jsonResponse(threadReads === 1
        ? {
            thread: { ...makeThread(), active_run_id: run, assistant_state: { live: { run_id: run, status: "processing" } } },
            messages: [{
              id: 1,
              author: "admin",
              content: "Consulta pendiente",
              status: "processing",
              assistant_metadata: { run_id: run },
            }],
          }
        : {
            thread: { ...makeThread(), active_run_id: run },
            messages: [{
              id: 2,
              author: "agent",
              content: "Respuesta final recuperada",
              status: "processed",
              assistant_metadata: { run_id: run },
            }],
          });
    });

    render(<AgentChat threadId={4} />);

    expect(await screen.findByRole("article", { name: "El agente está trabajando" })).toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls.filter(([input]) => String(input) === streamUrl)).toHaveLength(1));
    await act(async () => sendFinalResponse());
    expect(await screen.findByText("Respuesta final recuperada")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(streamUrl, { credentials: "include" });
  });

  it("does not reattach to a settled completed run", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).endsWith("/tool-policy")
        ? jsonResponse(policy())
        : jsonResponse({
            thread: { ...makeThread(), active_run_id: "run-complete", assistant_state: { execution_status: "completed" } },
            messages: [{
              id: 1,
              author: "admin",
              content: "Consulta terminada",
              status: "processed",
              assistant_metadata: { run_id: "run-complete" },
            }],
          }),
    );

    render(<AgentChat threadId={4} />);

    expect(await screen.findByText("Consulta terminada")).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/stream?"))).toBe(false);
  });

  it("does not open a stream for an empty thread", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).endsWith("/tool-policy")
        ? jsonResponse(policy())
        : jsonResponse({ thread: makeThread(), messages: [] }),
    );

    render(<AgentChat threadId={4} />);

    expect(await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" })).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/stream?"))).toBe(false);
  });

  it("keeps the desktop welcome greeting and original copy", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ threads: [] }));
    render(<AgentChat userName="Ana" />);

    const hour = new Date().getHours();
    const greeting = `${hour < 12 ? "Buenos días" : hour < 20 ? "Buenas tardes" : "Buenas noches"}, Ana`;
    expect(await screen.findByRole("heading", { name: greeting })).toBeInTheDocument();
    expect(screen.getByText("¿En qué trabajamos hoy?")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__hero-icon")).toBeNull();
    expect(screen.getByRole("button", { name: "Iniciar conversación" })).toBeInTheDocument();
  });

  it("shows the desktop welcome copy on a phone without an icon", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 375 });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ threads: [] }));
    render(<AgentChat userName="Ana" />);

    const hour = new Date().getHours();
    const greeting = `${hour < 12 ? "Buenos días" : hour < 20 ? "Buenas tardes" : "Buenas noches"}, Ana`;
    expect(await screen.findByRole("heading", { name: greeting })).toBeInTheDocument();
    expect(screen.getByText("¿En qué trabajamos hoy?")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__hero-icon")).toBeNull();
    expect(screen.getByRole("button", { name: "Iniciar conversación" })).toBeInTheDocument();
  });

  it("keeps the original desktop copy for an empty thread", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ thread: makeThread(), messages: [] }));
    render(<AgentChat threadId={4} />);

    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(screen.getByText("Consulta o trabaja en tus proyectos con el asistente Lumat.")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__hero-icon")).toBeNull();
  });

  it("shows the desktop copy for an empty phone thread without an icon", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 375 });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ thread: makeThread(), messages: [] }));
    render(<AgentChat threadId={4} />);

    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(screen.getByText("Consulta o trabaja en tus proyectos con el asistente Lumat.")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__hero-icon")).toBeNull();
  });

  it("shows the thread tools read-only and offers no tool-selection control", async () => {
    const methods: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      methods.push(String(init?.method ?? "GET"));
      return String(input).endsWith("/tool-policy")
        ? jsonResponse(policy({ available: ["web.search", "web.fetch"], opt_in_enabled: ["web.search"] }))
        : jsonResponse({ thread: makeThread(), messages: [] });
    });
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    await waitFor(() => expect(document.querySelector(".assistant-chat__tools-summary")).toHaveTextContent("Herramientas 1"));
    fireEvent.click(screen.getByRole("button", { name: "+" }));
    const dialog = screen.getByRole("dialog", { name: "Herramientas del hilo" });
    expect(dialog).toHaveTextContent("Adjuntar archivo");
    expect(dialog).toHaveTextContent("Sube un documento o una imagen");
    expect(dialog).toHaveTextContent("Solo lectura");
    // S13: the policy is read-only, but it has to be readable as a policy: the names the
    // thread may execute are shown, not just how many there are.
    expect(dialog).toHaveTextContent("web.search");
    expect(dialog).not.toHaveTextContent("web.fetch");
    expect(dialog).not.toHaveTextContent(/\d+ de \d+ activadas/);
    expect(dialog).not.toHaveTextContent("CONSULTAR INFORMACIÓN");
    expect(dialog).not.toHaveTextContent("ACCIONES DEL ASISTENTE");
    // S12: no control may write this ceiling, so no checkbox and no reset action is left.
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Usar la selección del proyecto/ })).not.toBeInTheDocument();
    expect(methods).not.toContain("PUT");
    expect(methods).not.toContain("DELETE");
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads/4/tool-policy", expect.anything());
  });

  it("accepts docx, xlsx and markdown files in the attachment picker", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ thread: makeThread(), messages: [] }));
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });

    const picker = document.querySelector("#assistant-chat-file-picker") as HTMLInputElement;

    expect(picker.accept).toBe("image/*,.pdf,.csv,.txt,.docx,.xlsx,.md");
  });

  it("shows stop only for an active run and sends its current run id", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/tool-policy")) return jsonResponse(policy());
      if (String(input).endsWith("/stop")) return jsonResponse({ status: "stopping", run_id: "run-live" });
      return jsonResponse({
        thread: { ...makeThread(), active_run_id: "run-live" },
        messages: [{ id: 1, author: "admin", content: "Working", status: "processing", assistant_metadata: { run_id: "run-live" } }],
      });
    });
    render(<AgentChat threadId={4} />);
    const stop = await screen.findByRole("button", { name: /detener ejecución/i });
    expect(stop).toBeEnabled();
    fireEvent.click(stop);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/stop",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ run_id: "run-live" }) }),
    ));
    expect(await screen.findByRole("button", { name: "Deteniendo…" })).toBeInTheDocument();
    expect(screen.queryByText("Cancelado")).not.toBeInTheDocument();
  });

  it("loads the assistant capabilities into the context sidebar", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1280 });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.includes("/assistant/capabilities")) {
        return jsonResponse({
          tools: [{ name: "kb.retrieve", description: "Retrieve KB", read_only: true, write: false }],
          personas: ["assistant"],
          prompts: ["plan"],
          kb_available: true,
          memory_available: true,
        });
      }
      return jsonResponse({ thread: makeThread(), messages: [] });
    });

    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: /¿En qué trabajamos hoy\?|Buenos días|Buenas tardes|Buenas noches/ });
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/assistant/capabilities", expect.anything());

    fireEvent.click(await screen.findByRole("button", { name: /Capacidades del asistente/ }));

    expect(await screen.findByText("1 disponible")).toBeInTheDocument();
    const capabilitiesSection = screen.getByRole("button", { name: /Capacidades del asistente/ }).closest("section") as HTMLElement;
    expect(within(capabilitiesSection).getByText("Herramientas")).toBeInTheDocument();
    expect(within(capabilitiesSection).getByText("Base de conocimiento")).toBeInTheDocument();
    expect(within(capabilitiesSection).getByText("Disponible")).toBeInTheDocument();
    expect(screen.queryByText("Sin datos")).not.toBeInTheDocument();
  });

  it("does not show stop when no run is active", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).endsWith("/tool-policy") ? jsonResponse(policy()) : jsonResponse({ thread: makeThread(), messages: [] }),
    );
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(screen.queryByRole("button", { name: /detener ejecución/i })).not.toBeInTheDocument();
  });

  it("renders the reference composer actions and thread-context triggers", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => String(input).endsWith("/tool-policy")
      ? jsonResponse(policy())
      : jsonResponse({ thread: { ...makeThread(), proyecto: "default" }, messages: [] }));
    render(<AgentChat threadId={4} />);

    expect(await screen.findByRole("heading", { name: /¿En qué trabajamos hoy\?|Buenos días|Buenas tardes|Buenas noches/ })).toBeInTheDocument();
    expect(screen.getByText("Consulta o trabaja en tus proyectos con el asistente Lumat.")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__hero-icon")).toBeNull();
    expect(screen.getByRole("button", { name: "+" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enviar" })).toBeInTheDocument();
    expect(screen.queryByText("@ Agente · Próximamente")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Mensaje" })).toHaveAttribute("placeholder", "Escribe un mensaje al asistente…");
    expect(screen.getByRole("button", { name: "General" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Archivos 0" })).toBeInTheDocument();
    await waitFor(() => expect(document.querySelector(".assistant-chat__tools-summary > span")).toHaveTextContent("1"));
    expect(document.querySelector(".assistant-chat__tools-summary .badge")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Archivos 0" }).querySelector(".badge")).not.toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__active-chips")).toBeNull();
    expect(screen.queryByRole("button", { name: /Herramientas/ })).not.toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__composer-bottom-row")).toHaveClass("assistant-chat__composer-bottom-row--grouped");
  });

  it("hides the tray and applies compact active styling when messages exist", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: makeThread(),
      messages: [{ id: 1, author: "admin", content: "Hola", status: "processed" }],
    }));
    render(<AgentChat threadId={4} />);

    expect(await screen.findByText("Hola")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__composer-stack")).toHaveClass(
      "assistant-chat__composer-stack--active",
    );
    expect(document.querySelector(".assistant-chat__composer-tray")).not.toBeInTheDocument();
  });

  it("keeps the tray rendered when the conversation has no messages", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ thread: makeThread(), messages: [] }));
    render(<AgentChat threadId={4} />);

    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(document.querySelector(".assistant-chat__composer-tray")).toBeInTheDocument();
    expect(document.querySelector(".assistant-chat__composer-stack")).not.toHaveClass(
      "assistant-chat__composer-stack--active",
    );
  });

  it("accepts multiple dropped files across the conversation area", async () => {
    const uploads: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/attachments") && init?.method === "POST") {
        const form = init.body as FormData;
        const file = form.get("file") as File;
        uploads.push(file.name);
        return jsonResponse({ attachment: { id: uploads.length, filename: file.name, kind: "document", content_type: "text/plain" } });
      }
      return jsonResponse({ thread: makeThread(), messages: [] });
    });
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });

    const zone = screen.getByRole("region", { name: "Conversación" });
    expect(zone.querySelector(".assistant-chat__messages")).toBeInTheDocument();
    expect(zone.querySelector(".assistant-chat__composer-stack")).toBeInTheDocument();
    const files = [new File(["one"], "one.txt", { type: "text/plain" }), new File(["two"], "two.txt", { type: "text/plain" })];
    fireEvent.drop(zone, { dataTransfer: { types: ["Files"], files } });
    await waitFor(() => expect(uploads).toEqual(["one.txt", "two.txt"]));
  });

  it("shows project names without slugs and keeps selection functional", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [{ id: 1, slug: "ops-private-slug", name: "Operations" }] });
      if (url === "/panel/api/chat/threads/4" && init?.method === "PATCH") return jsonResponse({ thread: { ...makeThread(), proyecto: "ops-private-slug" } });
      return jsonResponse({ thread: { ...makeThread(), proyecto: "default" }, messages: [] });
    });
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    fireEvent.click(screen.getByRole("button", { name: "General" }));
    const projectOption = await screen.findByRole("button", { name: "Operations" });
    expect(projectOption).not.toHaveTextContent("ops-private-slug");
    fireEvent.click(projectOption);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4",
      expect.objectContaining({ method: "PATCH", body: JSON.stringify({ proyecto: "ops-private-slug" }) }),
    ));
  });

  it("locks the workspace project control once the thread has messages", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      return jsonResponse({
        thread: { ...makeThread(), proyecto: "default" },
        messages: [{ id: 1, author: "admin", content: "Hola", status: "processed" }],
      });
    });
    render(<AgentChat threadId={4} />);
    await screen.findByText("Hola");

    expect(screen.getByRole("button", { name: /^Elegir proyecto:/ })).toBeDisabled();
  });

  it("attaches a project file dropped from the project resources panel", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/attachments/from-project") && init?.method === "POST") {
        return jsonResponse({ attachment: { id: 12, thread_id: 4, filename: "plan.pdf", kind: "document", content_type: "application/pdf", size: 20 } });
      }
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      return jsonResponse({ thread: { ...makeThread(), proyecto: "ops" }, messages: [] });
    });
    render(<AgentChat threadId={4} />);
    const zone = await screen.findByRole("region", { name: "Conversación" });

    fireEvent.drop(zone, {
      dataTransfer: {
        types: ["application/x-lumat-project-file"],
        getData: () => JSON.stringify({ slug: "ops", fileId: 31, filename: "plan.pdf" }),
      },
    });

    // The owner chose the artifact chip as the default affordance: a project file
    // dragged in is named for the message, not copied into the thread.
    expect(await screen.findByRole("button", { name: "Quitar referencia plan.pdf" })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/attachments/from-project",
      expect.anything(),
    );
  });

  it("renders a persisted cancelled message distinctly", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).endsWith("/tool-policy") ? jsonResponse(policy()) : jsonResponse({
        thread: { ...makeThread(), assistant_state: { execution_status: "cancelled" } },
        messages: [{ id: 1, author: "admin", content: "Stopped", status: "cancelled" }],
      }),
    );
    render(<AgentChat threadId={4} />);
    expect(await screen.findByText("Cancelado")).toBeInTheDocument();
  });

  it("shows policy loading errors without inventing toggles", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).endsWith("/tool-policy") ? jsonResponse({ detail: "denied" }, 403) : jsonResponse({ thread: makeThread(), messages: [] }),
    );
    render(<AgentChat threadId={4} />);
    expect(await screen.findAllByRole("alert")).toEqual(expect.arrayContaining([expect.objectContaining({ textContent: "denied" })]));
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("shows an honest empty state when no opt-in tools are available", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input).endsWith("/tool-policy") ? jsonResponse(policy({ available: [], opt_in_enabled: [] })) : jsonResponse({ thread: makeThread(), messages: [] }),
    );
    render(<AgentChat threadId={4} />);
    expect(await screen.findAllByText("No hay herramientas opcionales disponibles.")).not.toHaveLength(0);
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("opens empty without creating a thread", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse({ threads: [] }));

    render(<AgentChat role={undefined} />);

    expect(
      await screen.findByRole("heading", { name: /¿En qué trabajamos hoy\?|Buenos días|Buenas tardes|Buenas noches/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("¿En qué trabajamos hoy?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Iniciar conversación" })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.anything(),
    );
  });

  it("offers no empty-state conversation while the selected project is archived", async () => {
    // «Iniciar conversación» is the rail's «Nueva conversación» from the other surface,
    // so it answers to the same condition the rail reads: an archived project takes no
    // new thread. The selection defaults to General, which is the only project whose
    // archive the rail and the empty state can show at the same time: the rail's project
    // block lists active projects only, so a non-General archived project is reachable
    // there only through a thread of its own, and an open thread renders no empty state.
    const posts: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/projects") return jsonResponse({ projects: [
        { id: 1, slug: "general", name: "General", purpose: "Hogar", status: "archived", created_at: null, updated_at: null },
        { id: 2, slug: "ops", name: "Operaciones", purpose: "Trabajo", status: "active", created_at: null, updated_at: null },
      ] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") {
        posts.push(String(init.body));
        return jsonResponse({ thread: { ...makeThread(8), proyecto: "general" }, messages: [] }, 201);
      }
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse({ threads: [] });
    });

    // Every role opens in the simple mode (S1, T7), so this surface asks for no override.
    window.history.replaceState({}, "", "/panel/app/chat");
    render(<AgentChat role="operador" />);

    const conversation = await screen.findByRole("region", { name: "Conversación" });
    const start = await within(conversation).findByRole("button", { name: "Iniciar conversación" });
    await waitFor(() => expect(start).toBeDisabled());
    expect(conversation).toHaveTextContent("Archivado");
    expect(conversation).toHaveTextContent(/no se pueden crear conversaciones/i);

    fireEvent.click(start);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(posts).toEqual([]);
    expect(fetchMock).not.toHaveBeenCalledWith("/panel/api/chat/threads", expect.objectContaining({ method: "POST" }));
  });

  it("keeps the empty-state conversation for an active project", async () => {
    // Control twin: the same setup with `status: "active"` keeps the action and still
    // creates the thread, so the archived assertions above describe the project state
    // and not a fixture that never rendered.
    const posts: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/projects") return jsonResponse({ projects: [
        { id: 1, slug: "general", name: "General", purpose: "Hogar", status: "active", created_at: null, updated_at: null },
        { id: 2, slug: "ops", name: "Operaciones", purpose: "Trabajo", status: "active", created_at: null, updated_at: null },
      ] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") {
        posts.push(String(init.body));
        return jsonResponse({ thread: { ...makeThread(8), proyecto: "general" }, messages: [] }, 201);
      }
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse({ threads: [] });
    });

    // The simple surface again (S1, T7): the twin differs only in the project status.
    window.history.replaceState({}, "", "/panel/app/chat");
    render(<AgentChat role="operador" />);

    const conversation = await screen.findByRole("region", { name: "Conversación" });
    const start = await within(conversation).findByRole("button", { name: "Iniciar conversación" });
    expect(start).toBeEnabled();
    expect(conversation).not.toHaveTextContent(/no se pueden crear conversaciones/i);

    fireEvent.click(start);
    await waitFor(() => expect(posts).toEqual([JSON.stringify({ proyecto: "general" })]));
  });

  it("requires a project selection before creating a new chat", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/panel/api/projects") return jsonResponse({ projects: [{ id: 1, slug: "ops", name: "Operations", purpose: "Run operations", status: "active" }] });
      if (String(input) === "/panel/api/chat/threads" && init?.method === "POST") return jsonResponse({ thread: { ...makeThread(), proyecto: "ops" }, messages: [] }, 201);
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat role={undefined} />);
    fireEvent.click(await screen.findByRole("button", { name: "Iniciar conversación" }));

    expect(await screen.findByRole("dialog", { name: /elegir proyecto/i })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith("/panel/api/chat/threads", expect.objectContaining({ method: "POST" }));
    fireEvent.click(screen.getByRole("button", { name: "Operations" }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/panel/api/chat/threads",
        expect.objectContaining({ method: "POST", body: JSON.stringify({ proyecto: "ops" }) }),
      ),
    );
    expect(await screen.findByRole("textbox", { name: /mensaje/i })).toBeEnabled();
  });

  it("does not create a chat when the user has no projects", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async () => jsonResponse({ projects: [], threads: [] }));
    render(<AgentChat role={undefined} />);
    fireEvent.click(await screen.findByRole("button", { name: "Iniciar conversación" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/proyecto primero/i);
    expect(fetchMock).not.toHaveBeenCalledWith("/panel/api/chat/threads", expect.objectContaining({ method: "POST" }));
  });

  it("creates a projectless chat for admins without opening the project picker", async () => {
    const onThreadOpened = vi.fn();
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/panel/api/chat/threads" && init?.method === "POST") {
        return jsonResponse({ thread: makeThread(8), messages: [] }, 201);
      }
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat role="admin" onThreadOpened={onThreadOpened} />);
    fireEvent.click(await screen.findByRole("button", { name: "Nueva conversación" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ proyecto: "default" }) }),
    ));
    expect(screen.queryByRole("dialog", { name: /elegir proyecto/i })).not.toBeInTheDocument();
    expect(screen.queryByText("default")).not.toBeInTheDocument();
    expect(onThreadOpened).toHaveBeenCalledWith(8);
  });

  it("keeps the project picker for technicians without a project", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      String(input) === "/panel/api/projects"
        ? jsonResponse({ projects: [{ id: 1, slug: "ops", name: "Operations", purpose: "Run operations", status: "active" }] })
        : jsonResponse({ threads: [] }),
    );

    render(<AgentChat role="tecnico" />);
    fireEvent.click(await screen.findByRole("button", { name: "Iniciar conversación" }));

    expect(await screen.findByRole("dialog", { name: /elegir proyecto/i })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ proyecto: "default" }) }),
    );
  });

  it("loads an owned deep link without creating a thread", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse({ thread: makeThread(9), messages: [] }));

    render(<AgentChat threadId={9} />);

    await screen.findByRole("heading", { name: /¿En qué trabajamos hoy\?|Buenos días|Buenas tardes|Buenas noches/ });
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/9",
      expect.anything(),
    );
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.anything(),
    );
  });

  it("keeps the existing thread deep link working from the URL", async () => {
    window.history.pushState({}, "", classicPath("thread_id=9"));
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse({ thread: makeThread(9), messages: [] }));

    render(<AgentChat />);

    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/9",
      expect.anything(),
    );
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.anything(),
    );
  });

  it("creates a project-bound thread from the project deep link", async () => {
    window.history.pushState({}, "", classicPath("proyecto=ops"));
    const onThreadOpened = vi.fn((id: number) => {
      window.history.replaceState({}, "", classicPath(`thread_id=${id}`));
    });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/panel/api/chat/threads") {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({ proyecto: "ops" });
        return jsonResponse({ thread: { ...makeThread(7), proyecto: "ops" }, messages: [] }, 201);
      }
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat onThreadOpened={onThreadOpened} />);

    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(onThreadOpened).toHaveBeenCalledWith(7);
    expect(window.location.search).toBe("?thread_id=7&modo=clasico");
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("does not create a second thread after following the created thread URL", async () => {
    window.history.pushState({}, "", classicPath("proyecto=ops"));
    let creates = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/panel/api/chat/threads" && init?.method === "POST") {
        creates += 1;
        return jsonResponse({ thread: { ...makeThread(7), proyecto: "ops" }, messages: [] }, 201);
      }
      if (String(input) === "/panel/api/chat/threads/7") {
        return jsonResponse({ thread: { ...makeThread(7), proyecto: "ops" }, messages: [] });
      }
      return jsonResponse({ threads: [] });
    });

    const first = render(
      <AgentChat
        onThreadOpened={(id) => window.history.replaceState({}, "", classicPath(`thread_id=${id}`))}
      />,
    );
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    first.unmount();
    render(<AgentChat />);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads/7", expect.anything()));
    expect(creates).toBe(1);
  });

  it("keeps the project binding when Nuevo chat is pressed from a project thread", async () => {
    window.history.pushState({}, "", classicPath("thread_id=4"));
    let createdPayload: unknown;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/panel/api/chat/threads" && init?.method === "POST") {
        createdPayload = JSON.parse(String(init.body));
        return jsonResponse({ thread: { ...makeThread(5), proyecto: "ops" }, messages: [] }, 201);
      }
      return jsonResponse({ thread: { ...makeThread(4), proyecto: "ops" }, messages: [] });
    });

    render(<AgentChat />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    fireEvent.click(screen.getByRole("button", { name: "Crear nuevo hilo" }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/panel/api/chat/threads",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    expect(createdPayload).toEqual({ proyecto: "ops" });
  });

  it("removes the redundant inline context panel", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ threads: [] }));
    render(<AgentChat />);
    await screen.findByRole("heading", { name: /Buenos días|Buenas tardes|Buenas noches/ });
    expect(screen.queryByRole("button", { name: "Contexto" })).not.toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Contexto" })).not.toBeInTheDocument();
  });

  it("renders directional messages with exact timestamps and copy controls", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({
        thread: makeThread(),
        messages: [
          {
            id: 1,
            author: "agent",
            content: "Respuesta",
            status: "processed",
            created_at: "2026-09-15T12:00:00Z",
          },
          {
            id: 2,
            author: "admin",
            content: "Consulta",
            status: "processed",
            created_at: "2026-09-15T12:01:00Z",
          },
        ],
      }),
    );

    render(<AgentChat threadId={4} />);

    expect(await screen.findByText("Respuesta")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Copiar mensaje" })).toHaveLength(2);
    expect(screen.getAllByRole("time")).toHaveLength(2);
  });

  it("renders role-authored human messages as outbound and agent messages as inbound", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({
        thread: makeThread(),
        messages: [
          { id: 1, author: "tecnico", content: "Consulta técnica", status: "processed" },
          { id: 2, author: "agent", content: "Respuesta", status: "processed" },
        ],
      }),
    );

    render(<AgentChat role="tecnico" threadId={4} />);

    const human = await screen.findByLabelText("Mensaje de técnico");
    expect(human).toHaveClass("ai-agent-grammar__bubble-row--outbound");
    expect(within(human).getByText("Técnico")).toBeInTheDocument();
    expect(screen.getByLabelText("Mensaje de agente")).not.toHaveClass(
      "ai-agent-grammar__bubble-row--outbound",
    );
  });

  it("auto-grows the composer and keeps Shift+Enter as a newline", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ thread: makeThread(), messages: [] }),
    );
    render(<AgentChat threadId={4} />);

    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    Object.defineProperty(composer, "scrollHeight", {
      configurable: true,
      value: 96,
    });
    fireEvent.change(composer, { target: { value: "Hola" } });
    expect(composer).toHaveStyle({ height: "96px" });

    fireEvent.keyDown(composer, { key: "Enter", shiftKey: true });
    expect(composer).toHaveValue("Hola\n");
    expect(composer).not.toBeDisabled();
    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(2);
  });

  it("renders approval and evidence inside the producing message", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run",
          current_plan: { tool: "agenda.create", arguments: { cliente: "calefont", nota: "Usa solo evidencia local." }, status: "pending" },
          assistant_state: {
            approval: { token: "token", status: "pending" },
            events: [{ evidence: [{ tool: "agenda", status: "completed", detail: "Creado" }] }],
          },
        },
         messages: [
           { id: 1, author: "agent", content: "Necesito aprobación", status: "processed", assistant_metadata: { run_id: "run" } },
         ],
      }),
    );

    render(<AgentChat threadId={4} />);
    const message = await screen.findByRole("article", { name: "Mensaje de agente" });

    expect(message).toContainElement(screen.getByRole("button", { name: "Aprobar" }));
    expect(message.querySelector("details")).toBeTruthy();
    expect(message).toHaveTextContent("calefont");
    expect(message).toHaveTextContent("Usa solo evidencia local.");
    // S15: proposing skills is not a user capability any more, so a plan carries no
    // bespoke skill-proposal card even when an old plan names that tool.
    expect(message).not.toHaveTextContent("Propuesta de habilidad");
  });

  it("keeps processing until the SSE stream closes", async () => {
    let closeStream: () => void = () => undefined;
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(
            `data: ${JSON.stringify({
              type: "response",
              thread_id: 4,
              run_id: "run-4",
              sequence: 0,
              content: "Still streaming",
            })}\n\n`,
          ),
        );
        closeStream = () => controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(
        jsonResponse({
          message: {
            id: 2,
            author: "admin",
            content: "Hello",
            status: "processing",
            assistant_metadata: { run_id: "run-4" },
          },
        }, 201),
      )
      .mockResolvedValueOnce(
        new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }),
      );

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    expect(await screen.findByText("Still streaming")).toBeInTheDocument();
    expect(composer).toBeDisabled();
    closeStream();
    await waitFor(() => expect(composer).toBeEnabled());
  });

  it("keeps watching after a timeout until the persisted run settles", async () => {
    vi.useFakeTimers();
    try {
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(
            new TextEncoder().encode(
              `data: ${JSON.stringify({
                type: "timeout",
                thread_id: 4,
                run_id: "run-timeout",
              })}\n\n`,
            ),
          );
          controller.close();
        },
      });
      const fetchMock = vi.spyOn(globalThis, "fetch")
        .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
        .mockResolvedValueOnce(jsonResponse(policy()))
        .mockResolvedValueOnce(jsonResponse({
          message: {
            id: 2,
            author: "admin",
            content: "Hello",
            status: "processing",
            assistant_metadata: { run_id: "run-timeout" },
          },
        }, 201))
        .mockResolvedValueOnce(new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }))
        .mockResolvedValueOnce(jsonResponse({
          thread: makeThread(),
          messages: [{
            id: 2,
            author: "admin",
            content: "Hello",
            status: "processing",
            assistant_metadata: { run_id: "run-timeout" },
          }],
        }))
        .mockResolvedValueOnce(jsonResponse({
          thread: makeThread(),
          messages: [{ id: 3, author: "agent", content: "Persisted answer", status: "processed", assistant_metadata: { run_id: "run-timeout" } }],
        }))
        .mockResolvedValueOnce(jsonResponse({
          thread: makeThread(),
          messages: [{ id: 3, author: "agent", content: "Persisted answer", status: "processed", assistant_metadata: { run_id: "run-timeout" } }],
        }));

      render(<AgentChat threadId={4} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const composer = screen.getByRole("textbox", { name: /mensaje/i });
      fireEvent.change(composer, { target: { value: "Hello" } });
      fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(fetchMock).toHaveBeenCalledTimes(4);
      expect(composer).toBeDisabled();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3_000);
        await vi.advanceTimersByTimeAsync(0);
        await vi.advanceTimersByTimeAsync(3_000);
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText("Persisted answer")).toBeInTheDocument();
      expect(fetchMock).toHaveBeenCalledTimes(7);
      expect(screen.getAllByText("Persisted answer")).toHaveLength(1);
      expect(composer).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not poll after a normally closed stream", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(jsonResponse({
        message: {
          id: 2,
          author: "admin",
          content: "Hello",
          status: "processing",
          assistant_metadata: { run_id: "run-normal" },
        },
      }, 201))
      .mockResolvedValueOnce(sseResponse([]))
      .mockResolvedValueOnce(jsonResponse({
        thread: makeThread(),
        messages: [{ id: 3, author: "agent", content: "Normal answer", status: "processed" }],
      }));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await waitFor(() => expect(screen.getByText("Normal answer")).toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(composer).toBeEnabled();
  });

  it("keeps watching after a timeout under StrictMode", async () => {
    vi.useFakeTimers();
    try {
      let streamServed = false;
      let threadReadsAfterStream = 0;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        const url = typeof input === "string" ? input : String((input as Request).url);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.includes("/stream")) {
          streamServed = true;
          return sseResponse([{ type: "timeout", thread_id: 4, run_id: "run-strict" }]);
        }
        if (method === "POST" && url.includes("/messages")) {
          return jsonResponse({
            message: {
              id: 2,
              author: "admin",
              content: "Hello",
              status: "processing",
              assistant_metadata: { run_id: "run-strict" },
            },
          }, 201);
        }
        if (streamServed) {
          threadReadsAfterStream += 1;
          if (threadReadsAfterStream === 1) {
            return jsonResponse({
              thread: makeThread(),
              messages: [{
                id: 2,
                author: "admin",
                content: "Hello",
                status: "processing",
                assistant_metadata: { run_id: "run-strict" },
              }],
            });
          }
          return jsonResponse({
            thread: makeThread(),
            messages: [{
              id: 3,
              author: "agent",
              content: "Persisted answer",
              status: "processed",
              assistant_metadata: { run_id: "run-strict" },
            }],
          });
        }
        return jsonResponse({ thread: makeThread(), messages: [] });
      });

      render(
        <StrictMode>
          <AgentChat threadId={4} />
        </StrictMode>,
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const composer = screen.getByRole("textbox", { name: /mensaje/i });
      fireEvent.change(composer, { target: { value: "Hello" } });
      fireEvent.click(screen.getByRole("button", { name: "Enviar" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3_000);
        await vi.advanceTimersByTimeAsync(0);
        await vi.advanceTimersByTimeAsync(3_000);
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText("Persisted answer")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("switches a settled stream from literal text to markdown", async () => {
    let closeStream: () => void = () => undefined;
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(
            `data: ${JSON.stringify({
              type: "response",
              thread_id: 4,
              run_id: "run-markdown",
              sequence: 0,
              content: "**respuesta en curso**",
            })}\n\n`,
          ),
        );
        closeStream = () => controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(jsonResponse({
        message: {
          id: 2,
          author: "admin",
          content: "Hello",
          status: "processing",
          assistant_metadata: { run_id: "run-markdown" },
        },
      }, 201))
      .mockResolvedValueOnce(new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }))
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    expect(await screen.findByText("**respuesta en curso**")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("respuesta en curso").tagName).toBe("STRONG"), {
      timeout: 500,
    });
    closeStream();
    await waitFor(() => expect(composer).toBeEnabled());
  });

  it("renders new stream content while a previous markdown snapshot is stale", async () => {
    let pushEvent: (content: string) => void = () => undefined;
    let closeStream: () => void = () => undefined;
    const stream = new ReadableStream({
      start(controller) {
        pushEvent = (content) =>
          controller.enqueue(
            new TextEncoder().encode(
              `data: ${JSON.stringify({
                type: "response",
                thread_id: 4,
                run_id: "run-stale-markdown",
                sequence: 0,
                content,
              })}\n\n`,
            ),
          );
        pushEvent("**respuesta inicial**");
        closeStream = () => controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(jsonResponse({
        message: {
          id: 2,
          author: "admin",
          content: "Hello",
          status: "processing",
          assistant_metadata: { run_id: "run-stale-markdown" },
        },
      }, 201))
      .mockResolvedValueOnce(new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }))
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await waitFor(() => expect(screen.getByText("respuesta inicial").tagName).toBe("STRONG"), {
      timeout: 500,
    });
    pushEvent("**respuesta inicial** y contenido nuevo");
    await waitFor(
      () => expect(screen.getByText("**respuesta inicial** y contenido nuevo")).toBeInTheDocument(),
      { timeout: 150 },
    );
    closeStream();
    await waitFor(() => expect(composer).toBeEnabled());
  });

  it("does not call a disconnected stream successful and exposes recovery state", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(
        jsonResponse({
          message: {
            id: 2,
            author: "admin",
            content: "Hello",
            status: "processing",
            assistant_metadata: { run_id: "run-fail" },
          },
        }, 201),
      )
      .mockRejectedValueOnce(new Error("socket closed"));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/stream del asistente falló/i);
    expect(screen.getByRole("status", { name: /recuperable/i })).toHaveTextContent(
      /recuperable/i,
    );
    expect(screen.queryByText("Cancelado")).not.toBeInTheDocument();
  });

  it("keeps persisted history authoritative when a transient stream is present", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(
        jsonResponse({
          message: {
            id: 2,
            author: "admin",
            content: "Hello",
            status: "processing",
            assistant_metadata: { run_id: "run-persist" },
          },
        }, 201),
      )
      .mockResolvedValueOnce(
        sseResponse([
          {
            type: "response",
            thread_id: 4,
            run_id: "run-persist",
            sequence: 0,
            content: "Transient only",
          },
        ]),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          thread: makeThread(),
          messages: [{ id: 9, author: "agent", content: "Persisted answer", status: "processed" }],
        }),
      );

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    expect(await screen.findByText("Persisted answer")).toBeInTheDocument();
    expect(screen.queryByText("Transient only")).not.toBeInTheDocument();
  });

  it("allows approving and rejecting a persisted pending plan after reload", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/approval")) {
        return jsonResponse({
          status: "rejected",
          message: { id: 3, author: "admin", content: "Write rule", status: "rejected" },
        });
      }
      return jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-2",
          current_plan: {
            tool: "automation.create_rule",
            arguments: { name: "Notify" },
            status: "pending",
          },
          assistant_state: {
            stage: "approval_pending",
            approval: { token: "secret", status: "pending" },
          },
        },
        messages: [
         { id: 1, author: "agent", content: "Plan pendiente", status: "processed", assistant_metadata: { run_id: "run-2" } },
        ],
      });
    });

    render(<AgentChat threadId={4} />);
    expect(await screen.findByText("automation.create_rule")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /rechazar/i }));

    await waitFor(() => expect(screen.getByText(/rechazado/i)).toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/approval",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ run_id: "run-2", token: "secret", reject: true }),
      }),
    );
  });

  it("renders plan arguments as a readable list instead of raw JSON", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-args",
          current_plan: {
            tool: "service.create",
            arguments: { date: "tomorrow", notes: "Puerta azul" },
            status: "pending",
          },
          assistant_state: {
            stage: "approval_pending",
            approval: { token: "secret", status: "pending" },
          },
        },
        messages: [
          { id: 1, author: "agent", content: "Plan pendiente", status: "processed", assistant_metadata: { run_id: "run-args" } },
        ],
      }),
    );

    render(<AgentChat threadId={4} />);
    expect(await screen.findByText("service.create")).toBeInTheDocument();
    expect(screen.getByText("tomorrow")).toBeInTheDocument();
    expect(screen.getByText("Puerta azul")).toBeInTheDocument();
    expect(screen.queryByText(/\{"date":"tomorrow"/)).not.toBeInTheDocument();
  });

  it("approves a create decision only after selecting the offered distinct-project option", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) return jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-create-decision",
          current_plan: { tool: "project.create", status: "pending" },
          assistant_state: { approval: { token: "secret", status: "pending", project_decision: { operation: "create", options: ["create_distinct"] } } },
        },
        messages: [{ id: 1, author: "agent", content: "Crear proyecto", status: "processed", assistant_metadata: { run_id: "run-create-decision" } }],
      });
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/approval")) return jsonResponse({ status: "consumed", message: { id: 2, author: "agent", content: "Aprobado", status: "processed" } });
      if (url.includes("/stream?")) return sseResponse([]);
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<AgentChat threadId={4} />);
    expect(await screen.findByRole("group", { name: "Decisión requerida" })).toBeInTheDocument();
    expect(screen.getByText("Se creará un proyecto nuevo y distinto. Si ya existe uno con el mismo propósito, el asistente te lo va a mostrar antes de crearlo.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/approval",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ run_id: "run-create-decision", token: "secret", reject: false, decision: { create_distinct: true } }) }),
    ));
  });

  it("requires an explicit choice at the second project gate and submits its candidate", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) return jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-second-gate",
          current_plan: { tool: "project.create", status: "pending" },
          assistant_state: { approval: { token: "secret", status: "pending", project_decision: {
            operation: "create",
            options: ["selected_slug", "create_anyway"],
            candidates: [{ slug: "caldera", name: "Caldera", similarity: 0.93 }],
          } } },
        },
        messages: [{ id: 1, author: "agent", content: "Resolver conflicto", status: "processed", assistant_metadata: { run_id: "run-second-gate" } }],
      });
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/approval")) return jsonResponse({ status: "consumed", message: { id: 2, author: "agent", content: "Aprobado", status: "processed" } });
      if (url.includes("/stream?")) return sseResponse([]);
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<AgentChat threadId={4} />);
    const approve = await screen.findByRole("button", { name: "Aprobar" });
    expect(await screen.findByRole("group", { name: "Decisión requerida" })).toBeInTheDocument();
    expect(approve).toBeDisabled();
    expect(screen.getByText("Elegí una opción para poder aprobar.")).toHaveAttribute("role", "status");
    expect(screen.getByRole("radio", { name: "Crear igualmente un proyecto con el mismo propósito" })).not.toBeChecked();
    const candidate = screen.getByRole("radio", { name: "Reusar «Caldera» (caldera) · 0.93" });
    expect(candidate).not.toBeChecked();
    fireEvent.click(candidate);
    expect(approve).toBeEnabled();
    fireEvent.click(approve);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/approval",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ run_id: "run-second-gate", token: "secret", reject: false, decision: { selected_slug: "caldera" } }) }),
    ));
  });

  it("approves a pending plan without a project decision when no envelope is present", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) return jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-no-decision",
          current_plan: { tool: "agenda", status: "pending" },
          assistant_state: { approval: { token: "secret", status: "pending" } },
        },
        messages: [{ id: 1, author: "agent", content: "Confirmar agenda", status: "processed", assistant_metadata: { run_id: "run-no-decision" } }],
      });
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/approval")) return jsonResponse({ status: "consumed", message: { id: 2, author: "agent", content: "Aprobado", status: "processed" } });
      if (url.includes("/stream?")) return sseResponse([]);
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<AgentChat threadId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Aprobar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/approval",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ run_id: "run-no-decision", token: "secret", reject: false }) }),
    ));
    expect(screen.queryByRole("group", { name: "Decisión requerida" })).not.toBeInTheDocument();
  });

  it("submits the approval verb for a persisted pending plan", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) return jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-approve",
          current_plan: { tool: "agenda", status: "pending" },
          assistant_state: { approval: { token: "secret", status: "pending" } },
        },
        messages: [{ id: 1, author: "agent", content: "Confirma la agenda", status: "processed", assistant_metadata: { run_id: "run-approve" } }],
      });
      if (url === "/panel/api/chat/threads/4/tool-policy") return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/approval" && init?.method === "POST") return jsonResponse({
        status: "consumed",
        message: { id: 2, author: "agent", content: "Aprobado", status: "processed" },
      });
      if (url.includes("/panel/api/chat/threads/4/stream")) return sseResponse([]);
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<AgentChat threadId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Aprobar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/approval",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ run_id: "run-approve", token: "secret", reject: false }),
      }),
    ));
  });

  it("prevents a double approval submit while in flight and ignores a replayed pending approval", async () => {
    let resolveApproval: (response: Response) => void = () => undefined;
    let approvalRequests = 0;
    let threadReads = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) {
        threadReads += 1;
        const settled = threadReads > 1;
        return jsonResponse({
          thread: {
            ...makeThread(),
            active_run_id: "run-double",
            current_plan: { tool: "agenda", status: settled ? "completed" : "pending" },
            assistant_state: {
              stage: settled ? "completed" : "approval_pending",
              approval: { token: "secret", status: settled ? "consumed" : "pending" },
              events: [
                { type: "plan", thread_id: 4, run_id: "run-double", sequence: 0, plan: { tool: "agenda", status: "pending" } },
                {
                  type: "approval",
                  thread_id: 4,
                  run_id: "run-double",
                  sequence: 1,
                  approval: { token: "secret", status: "pending" },
                  status: "approval_pending",
                },
              ],
            },
          },
          messages: [
            {
              id: 1,
              author: "admin",
              content: "Confirma la agenda",
              status: settled ? "processed" : "approval_pending",
              assistant_metadata: { run_id: "run-double" },
            },
            ...(settled
              ? [{ id: 2, author: "agent", content: "Aprobado", status: "processed", assistant_metadata: { run_id: "run-double" } }]
              : []),
          ],
        });
      }
      if (url === "/panel/api/chat/threads/4/tool-policy") return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/approval" && init?.method === "POST") {
        approvalRequests += 1;
        return new Promise<Response>((resolve) => {
          resolveApproval = resolve;
        });
      }
      if (url.includes("/panel/api/chat/threads/4/stream")) {
        return sseResponse([
          {
            type: "approval",
            thread_id: 4,
            run_id: "run-double",
            sequence: 0,
            approval: { token: "secret", status: "pending" },
            status: "approval_pending",
          },
          { type: "status", thread_id: 4, run_id: "run-double", sequence: 1, status: "completed" },
          { type: "response", thread_id: 4, run_id: "run-double", sequence: 2, content: "Aprobado" },
        ]);
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<AgentChat threadId={4} />);
    const approve = await screen.findByRole("button", { name: "Aprobar" });
    fireEvent.click(approve);
    fireEvent.click(approve);
    expect(approvalRequests).toBe(1);

    resolveApproval(jsonResponse({
      status: "processed",
      message: {
        id: 1,
        author: "admin",
        content: "Confirma la agenda",
        status: "processed",
        assistant_metadata: { run_id: "run-double" },
      },
    }));

    await waitFor(() => expect(threadReads).toBeGreaterThanOrEqual(2));
    await waitFor(() => expect(screen.getAllByText("Aprobado").length).toBeGreaterThan(0));
    expect(fetchMock.mock.calls.filter(([input]) => String(input) === "/panel/api/chat/threads/4/approval")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Aprobar" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("reconciles a 409 on approval replay without painting an error for a taken decision", async () => {
    let threadReads = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) {
        threadReads += 1;
        const settled = threadReads > 1;
        return jsonResponse({
          thread: {
            ...makeThread(),
            active_run_id: "run-replay",
            current_plan: { tool: "agenda", status: "pending" },
            assistant_state: {
              stage: settled ? "completed" : "approval_pending",
              approval: { token: "secret", status: settled ? "consumed" : "pending" },
              events: [
                { type: "plan", thread_id: 4, run_id: "run-replay", sequence: 0, plan: { tool: "agenda", status: "pending" } },
                {
                  type: "approval",
                  thread_id: 4,
                  run_id: "run-replay",
                  sequence: 1,
                  approval: { token: "secret", status: "pending" },
                  status: "approval_pending",
                },
              ],
            },
          },
          messages: [
            {
              id: 1,
              author: "admin",
              content: "Confirma la agenda",
              status: settled ? "processed" : "approval_pending",
              assistant_metadata: { run_id: "run-replay" },
            },
          ],
        });
      }
      if (url === "/panel/api/chat/threads/4/tool-policy") return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/approval" && init?.method === "POST") {
        return jsonResponse({ detail: "approval is invalid, expired, or already consumed" }, 409);
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<AgentChat threadId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Aprobar" }));

    await waitFor(() => expect(threadReads).toBeGreaterThanOrEqual(2));
    expect(fetchMock.mock.calls.filter(([input]) => String(input) === "/panel/api/chat/threads/4/approval")).toHaveLength(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Aprobar" })).not.toBeInTheDocument();
  });

  it("recovers a persisted plan by thread id without creating a new thread", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({
        thread: {
          ...makeThread(),
          active_run_id: "run-3",
          current_plan: { tool: "automation.create_rule", arguments: { name: "Notify" }, status: "pending" },
          assistant_state: {
            stage: "approval_pending",
            recoverable: true,
            execution_status: "pending",
            approval: { token: "secret", status: "pending" },
            events: [],
          },
        },
        messages: [
           { id: 1, author: "agent", content: "Plan recuperado", status: "processed", assistant_metadata: { run_id: "run-3" } },
        ],
      }),
    );

    render(<AgentChat threadId={4} />);
    expect(await screen.findByText("automation.create_rule")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4",
      expect.anything(),
    );
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/panel/api/chat/threads",
      expect.anything(),
    );
    expect(screen.getByRole("button", { name: /aprobar/i })).toBeEnabled();
  });

  it("uploads an attachment, adds it to the library and selects it for the next message", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1280 });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      if (url === "/panel/api/chat/threads/4" && !init?.method) {
        return jsonResponse({ thread: makeThread(), messages: [] });
      }
      if (url === "/panel/api/chat/threads/4/tool-policy") return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/attachments" && init?.method === "POST") {
        return jsonResponse({
          attachment: { id: 9, thread_id: 4, filename: "photo.png", kind: "image", size: 3 },
        }, 201);
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    const { container } = render(<AgentChat threadId={4} />);
    await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(screen.getByLabelText(/adjuntar/i), {
      target: { files: [new File(["png"], "photo.png", { type: "image/png" })] },
    });

    const tray = await waitFor(() => {
      const node = container.querySelector(".assistant-chat__attachment-tray");
      expect(node).toBeInTheDocument();
      return node as HTMLElement;
    });
    expect(within(tray).getByTitle("photo.png")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/attachments",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("keeps long thread filenames on a titled single-line row", async () => {
    const filename = "screenshot-localhost-1234567890-with-a-very-long-name.png";
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/tool-policy")) return jsonResponse(policy());
      return jsonResponse({
        thread: makeThread(),
        messages: [],
        attachments: [{ id: 1, thread_id: 4, filename, kind: "image", content_type: "image/png", size: 10 }],
      });
    });
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    fireEvent.click(screen.getByRole("button", { name: "Archivos 1" }));
    await screen.findAllByText(filename);
    const name = document.querySelector(`.assistant-chat__filename[title="${filename}"]`);
    expect(name).not.toBeNull();
    expect(name!).toHaveClass("assistant-chat__filename");
    expect(name!).toHaveAttribute("title", filename);
    expect(screen.getByRole("dialog", { name: "Archivos de este hilo" }).querySelector(`.assistant-chat__filename[title="${filename}"]`)?.parentElement?.querySelector("small")).toHaveTextContent("IMAGE · Adjuntado");
  });

  it("keeps thread files in the library and only the selected ones in the tray", async () => {
    const filename = "manual-larguísimo-documento.pdf";
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url.endsWith("/attachments/12") && init?.method === "DELETE") return new Response(null, { status: 204 });
      return jsonResponse({ thread: makeThread(), messages: [], attachments: [{ id: 12, thread_id: 4, filename, kind: "document", content_type: "application/pdf", size: 10 }] });
    });
    const { container } = render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });

    // The thread file lives in the library, not in the composer tray.
    expect(container.querySelector(".assistant-chat__attachment-tray")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Archivos 1" }));
    const popover = screen.getByRole("dialog", { name: "Archivos de este hilo" });
    expect(popover).toHaveTextContent(filename);

    // Selecting it for the next message moves it into the tray.
    fireEvent.click(within(popover).getByRole("button", { name: `Seleccionar ${filename} para el próximo mensaje` }));
    const tray = container.querySelector(".assistant-chat__attachment-tray");
    expect(tray).toBeInTheDocument();
    const trayName = tray!.querySelector(".assistant-chat__filename");
    expect(trayName).toHaveAttribute("title", filename);
    expect(trayName).toHaveClass("assistant-chat__filename");

    // Deleting from the library removes the thread file and empties the tray.
    fireEvent.click(within(popover).getByRole("button", { name: `Eliminar ${filename}` }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/panel/api/chat/threads/4/attachments/12", expect.objectContaining({ method: "DELETE" })));
    await waitFor(() => expect(container.querySelector(".assistant-chat__attachment-tray")).not.toBeInTheDocument());
    expect(popover).not.toHaveTextContent(filename);
  });

  it("sends only the files selected for the next message and clears the selection after sending", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1280 });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/messages" && init?.method === "POST") {
        return jsonResponse({ message: { id: 3, author: "admin", content: "Hola", status: "processed" } }, 201);
      }
      if (url === "/panel/api/chat/threads/4" && !init?.method) {
        return jsonResponse({ thread: makeThread(), messages: [], attachments: [
          { id: 11, thread_id: 4, filename: "primero.txt", kind: "document", content_type: "text/plain", size: 1 },
          { id: 12, thread_id: 4, filename: "segundo.txt", kind: "document", content_type: "text/plain", size: 2 },
        ] });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    const { container } = render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.click(screen.getByRole("button", { name: "Archivos 2" }));
    const popover = screen.getByRole("dialog", { name: "Archivos de este hilo" });
    fireEvent.click(within(popover).getByRole("button", { name: "Seleccionar primero.txt para el próximo mensaje" }));
    expect(container.querySelector(".assistant-chat__attachment-tray")).toBeInTheDocument();

    fireEvent.change(composer, { target: { value: "Hola" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/messages",
      expect.objectContaining({ body: JSON.stringify({ content: "Hola", attachment_ids: [11] }) }),
    ));
    await waitFor(() => expect(container.querySelector(".assistant-chat__attachment-tray")).not.toBeInTheDocument());
  });

  it("adds a thread file dragged from the sidebar as a message reference and sends it", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1280 });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/projects") return jsonResponse({ projects: [] });
      if (url.endsWith("/tool-policy")) return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/messages" && init?.method === "POST") {
        return jsonResponse({ message: { id: 3, author: "admin", content: "Revisá esto", status: "processed" } }, 201);
      }
      if (url === "/panel/api/chat/threads/4" && !init?.method) {
        return jsonResponse({ thread: makeThread(), messages: [], artifacts: [{ id: 5, thread_id: 4, filename: "reporte.csv", content_type: "text/csv", size: 10 }] });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    const { container } = render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    const conversation = container.querySelector(".assistant-chat__conversation")!;
    const dragData = {
      types: ["application/x-lumat-thread-reference"],
      getData: () => JSON.stringify({ kind: "artifact", id: 5, filename: "reporte.csv" }),
      setData: vi.fn(),
      effectAllowed: "",
      files: [],
    };
    fireEvent.drop(conversation, { dataTransfer: dragData });

    const chip = await screen.findByRole("button", { name: "Quitar referencia reporte.csv" });
    expect(chip).toBeInTheDocument();

    fireEvent.change(composer, { target: { value: "Revisá esto" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) => String(url) === "/panel/api/chat/threads/4/messages");
      expect(call).toBeTruthy();
      const body = JSON.parse(String((call![1] as RequestInit).body)) as { content: string };
      expect(body.content).toBe("Referencia: reporte.csv\n\nRevisá esto");
    });
    await waitFor(() => expect(screen.queryByRole("button", { name: "Quitar referencia reporte.csv" })).not.toBeInTheDocument());
  });

  it("does not render an attachment tray for an empty thread", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => String(input).endsWith("/tool-policy")
      ? jsonResponse(policy())
      : jsonResponse({ thread: makeThread(), messages: [], attachments: [] }));
    const { container } = render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    expect(container.querySelector(".assistant-chat__attachment-tray")).not.toBeInTheDocument();
  });

  it("opens image preview but keeps non-image filenames non-clickable", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => String(input).endsWith("/tool-policy")
      ? jsonResponse(policy())
      : jsonResponse({ thread: makeThread(), messages: [], attachments: [
        { id: 21, thread_id: 4, filename: "foto.png", kind: "image", content_type: "image/png", size: 10 },
        { id: 22, thread_id: 4, filename: "manual.pdf", kind: "document", content_type: "application/pdf", size: 10 },
      ] }));
    render(<AgentChat threadId={4} />);
    await screen.findByRole("heading", { name: "¿En qué trabajamos hoy?" });
    fireEvent.click(screen.getByRole("button", { name: "Archivos 2" }));
    const files = screen.getByRole("dialog", { name: "Archivos de este hilo" });
    fireEvent.click(files.querySelector(".assistant-chat__file-preview")!);
    const preview = await screen.findByRole("dialog", { name: "foto.png" });
    expect(preview.querySelector("img")).toHaveAttribute("src", "/panel/api/chat/threads/4/attachments/21/content");
    expect(preview.querySelector("img")).toHaveAttribute("alt", "foto.png");
    expect(files.querySelector('.assistant-chat__file-row:has([title="manual.pdf"]) .assistant-chat__file-preview')).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalled();
  });

  it("sends the retired planning command as ordinary chat text", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) return jsonResponse({ thread: makeThread(), messages: [] });
      if (url === "/panel/api/chat/threads/4/tool-policy") return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/messages" && init?.method === "POST") {
        return jsonResponse({ message: { id: 2, author: "admin", content: "/planning budget", status: "processed" } }, 201);
      }
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "/planning budget" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/chat/threads/4/messages",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ content: "/planning budget", attachment_ids: [] }) }),
    ));
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/planning/sessions"))).toBe(false);
  });

  it("keeps the current thread open when a settled run contains a legacy planning event", async () => {
    const onThreadOpened = vi.fn();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4" && !init?.method) {
        return jsonResponse({
          thread: {
            ...makeThread(),
            assistant_state: {
              events: [
                { type: "planning", thread_id: 4, run_id: "run-plan", sequence: 6, planning_thread_id: 9 },
              ],
            },
          },
          messages: [{ id: 3, author: "agent", content: "Session opened", status: "processed", assistant_metadata: { run_id: "run-plan" } }],
        });
      }
      if (url === "/panel/api/chat/threads/4/tool-policy") return jsonResponse(policy());
      if (url === "/panel/api/chat/threads/4/messages" && init?.method === "POST") {
        return jsonResponse({
          message: {
            id: 2,
            author: "admin",
            content: "Open the session",
            status: "processing",
            assistant_metadata: { run_id: "run-plan" },
          },
        }, 201);
      }
      if (url.includes("/stream")) return sseResponse([]);
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat threadId={4} onThreadOpened={onThreadOpened} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Open the session" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await waitFor(() => expect(screen.getByText("Session opened")).toBeInTheDocument());
    expect(onThreadOpened).not.toHaveBeenCalled();
  });

  it("resubmits a failed message in place and preserves an unsent draft", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(
        jsonResponse({
         message: { id: 3, author: "admin", content: "Retry me", status: "failed", error: "temporary" },
        }, 201),
       )
      .mockResolvedValueOnce(
        jsonResponse({
          message: { id: 4, author: "admin", content: "Retry me", status: "failed", error: "temporary" },
        }, 201),
      );

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Retry me" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    expect((await screen.findAllByRole("alert")).some((item) =>
      item.textContent?.includes("No se pudo procesar el mensaje"),
    )).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /reintentar/i }));
    await waitFor(() => expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/panel/api/chat/threads/4/messages",
      expect.objectContaining({ body: JSON.stringify({ content: "Retry me", attachment_ids: [] }) }),
    ));

    fireEvent.change(composer, { target: { value: "draft" } });
    fireEvent.click(screen.getAllByRole("button", { name: /reintentar/i })[0]);
    expect(composer).toHaveValue("draft");
  });

  it("keeps plan and evidence with the message that owns their run", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: {
        ...makeThread(),
        active_run_id: "run-two",
        current_plan: { tool: "new.tool", status: "pending" },
        assistant_state: {
          events: [
            { run_id: "run-one", evidence: [{ tool: "old.tool", status: "completed", detail: "Old evidence" }] },
            { run_id: "run-two", evidence: [{ tool: "new.tool", status: "completed", detail: "New evidence" }], plan: { tool: "new.tool", status: "pending" } },
          ],
          approval: { token: "token", status: "pending" },
        },
      },
      messages: [
        { id: 1, author: "admin", content: "Old request", status: "processed", assistant_metadata: { run_id: "run-one" } },
        { id: 2, author: "admin", content: "New request", status: "processed", assistant_metadata: { run_id: "run-two" } },
      ],
    }));

    render(<AgentChat threadId={4} />);
    const messages = await screen.findAllByRole("article");
    expect(messages).toHaveLength(2);
    expect(messages[0]).toContainElement(screen.getByText("Old evidence"));
    expect(messages[1]).toContainElement(screen.getByText("New evidence"));
    expect(messages[1]).toHaveTextContent("new.tool");
  });

  it("offers the planning handoff and sends it with sdb_requested", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({
        thread: {
          ...makeThread(),
          assistant_state: {
            events: [{ type: "handoff", run_id: "run-close", handoff: { actions: ["Crear el proyecto X"] } }],
          },
        },
        messages: [],
      }))
      .mockResolvedValueOnce(jsonResponse({
        message: { id: 5, author: "admin", content: "Crear el proyecto X", status: "processing", assistant_metadata: { run_id: "run-h" } },
      }))
      .mockResolvedValueOnce(sseResponse([]))
      .mockResolvedValue(jsonResponse({ thread: makeThread(), messages: [] }));

    render(<AgentChat threadId={4} />);

    expect(await screen.findByText("Llevar a ejecución")).toBeInTheDocument();
    expect(screen.getByText("Crear el proyecto X")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /confirmar y ejecutar/i }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/panel/api/chat/threads/4/messages",
        expect.objectContaining({ body: expect.stringContaining('"sdb_requested":true') }),
      ),
    );
  });

  it("hides the handoff control from a non-admin", async () => {
    // The simple rail lists projects and threads too, so every request needs its own
    // response: a single mocked `Response` can be read only once.
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => jsonResponse({
      thread: {
        ...makeThread(),
        assistant_state: {
          events: [{ type: "handoff", run_id: "run-close", handoff: { actions: ["Crear el proyecto X"] } }],
        },
      },
      messages: [],
    }));

    render(<AgentChat threadId={4} role="operador" />);

    await screen.findByRole("textbox", { name: "Mensaje" });
    expect(screen.queryByText("Llevar a ejecución")).not.toBeInTheDocument();
  });

  it("does not inherit earlier run artifacts when a later run has none", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: {
        ...makeThread(),
        active_run_id: "run-live",
        assistant_state: {
          events: [{
            run_id: "run-a",
            plan: { tool: "agenda.create", status: "completed" },
            evidence: [{ tool: "agenda.create", status: "completed", detail: "Cita creada" }],
          }],
        },
      },
      messages: [
        { id: 1, author: "agent", content: "Respuesta anterior", status: "processed", assistant_metadata: { run_id: "run-a" } },
        { id: 2, author: "agent", content: "Respuesta posterior", status: "processed", assistant_metadata: { run_id: "run-b" } },
      ],
    }));

    render(<AgentChat threadId={4} />);
    const messages = await screen.findAllByRole("article");
    const later = within(messages[1]);

    expect(messages[0]).toHaveTextContent("agenda.create");
    expect(messages[0]).toHaveTextContent("Cita creada");
    expect(messages[1]).not.toHaveTextContent("agenda.create");
    expect(messages[1]).not.toHaveTextContent("Cita creada");
    expect(later.queryByText("Plan de acción")).not.toBeInTheDocument();
    expect(later.queryByText(/Evidencia de herramientas/)).not.toBeInTheDocument();
  });

  it("keeps the authorized refusal text without escalation copy", async () => {
    const refusal = "No puedo realizar esa acción fuera del approved operational workflow.";
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({
        thread: makeThread(),
        messages: [{ id: 5, author: "agent", content: refusal, status: "processed" }],
      }),
    );

    render(<AgentChat threadId={4} />);
    expect(await screen.findByText(refusal)).toBeInTheDocument();
    expect(screen.queryByText(/herramientas privilegiadas|escalamiento nuevo/i)).not.toBeInTheDocument();
  });

  it("renders an actionable permission error without internal thread content", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ detail: "No tienes permiso para ver el chat interno" }, 403),
    );

    render(<AgentChat threadId={4} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No tienes permiso para ver el chat interno",
    );
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(screen.queryByText("No hay mensajes todavía")).not.toBeInTheDocument();
  });

  it("renders a streamed plan, evidence, and final response in event order", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(jsonResponse(policy()))
      .mockResolvedValueOnce(
        jsonResponse({
          message: {
            id: 2,
            thread_id: 4,
            author: "admin",
            content: "Schedule it",
            status: "processing",
            assistant_metadata: { run_id: "run-1" },
          },
        }, 201),
      )
      .mockResolvedValueOnce(
        sseResponse([
          {
            type: "plan",
            thread_id: 4,
            run_id: "run-1",
            sequence: 0,
            plan: { tool: "appointments.create", arguments: { date: "tomorrow" }, status: "pending" },
          },
          { type: "status", thread_id: 4, run_id: "run-1", sequence: 1, status: "streaming" },
          { type: "tool", thread_id: 4, run_id: "run-1", sequence: 2, tool: "appointments.create", status: "completed" },
          {
            type: "evidence",
            thread_id: 4,
            run_id: "run-1",
            sequence: 3,
            evidence: [{ tool: "appointments.create", status: "completed", detail: "Appointment created" }],
          },
          { type: "response", thread_id: 4, run_id: "run-1", sequence: 4, content: "Done." },
        ]),
      );

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Schedule it" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    expect((await screen.findAllByText("appointments.create")).length).toBeGreaterThan(0);
    expect(screen.getByText("Appointment created")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Done.")).toBeInTheDocument());
    expect(screen.getByText("Completado")).toBeInTheDocument();
  });

  it("renders a run's artifacts once, on the agent reply, not on both messages", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: {
        ...makeThread(),
        active_run_id: "run-1",
        assistant_state: {
          events: [{
            run_id: "run-1",
            plan: { tool: "agenda.create", status: "completed" },
            evidence: [{ tool: "agenda.create", status: "completed", detail: "Cita creada" }],
          }],
        },
      },
      messages: [
        { id: 1, author: "admin", content: "Agenda una visita", status: "processed", assistant_metadata: { run_id: "run-1" } },
        { id: 2, author: "agent", content: "Listo", status: "processed", assistant_metadata: { run_id: "run-1" } },
      ],
    }));

    render(<AgentChat threadId={4} />);
    const messages = await screen.findAllByRole("article");

    expect(messages).toHaveLength(2);
    expect(messages[0]).not.toHaveTextContent("Cita creada");
    expect(messages[1]).toHaveTextContent("Cita creada");
    expect(screen.getAllByText(/Actividad del agente/)).toHaveLength(1);
  });

  it("renders no activity block for a plain answer with no tool work", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: {
        ...makeThread(),
        active_run_id: "run-1",
        assistant_state: {
          events: [{
            run_id: "run-1",
            plan: { tool: null, arguments: {}, summary: "hey chat estas disponible" },
          }],
        },
      },
      messages: [
        { id: 2, author: "agent", content: "Sí, estoy disponible.", status: "processed", assistant_metadata: { run_id: "run-1" } },
      ],
    }));

    render(<AgentChat threadId={4} />);
    const message = await screen.findByRole("article", { name: "Mensaje de agente" });

    expect(message).toHaveTextContent("Sí, estoy disponible.");
    expect(message).not.toHaveTextContent("Actividad del agente");
    expect(screen.queryByText("Plan de acción")).not.toBeInTheDocument();
  });

  it("shows a working indicator while the agent is thinking", async () => {
    let closeStream: () => void = () => undefined;
    const stream = new ReadableStream({
      start(controller) {
        closeStream = () => controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ thread: makeThread(), messages: [] }))
      .mockResolvedValueOnce(
        jsonResponse({
          message: {
            id: 2,
            author: "admin",
            content: "Hola",
            status: "processing",
            assistant_metadata: { run_id: "run-4" },
          },
        }, 201),
      )
      .mockResolvedValueOnce(
        new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }),
      );

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hola" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar" }));

    await screen.findByRole("article", { name: "El agente está trabajando" });
    expect(screen.getByText("Analizando tu solicitud…")).toBeInTheDocument();
    closeStream();
    await waitFor(() => expect(composer).toBeEnabled());
  });

  it("renders known artifact references as downloadable filenames only", async () => {
    const downloadPath = "/panel/api/chat/threads/4/artifacts/9/download";
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/tool-policy")) return jsonResponse(policy());
      if (String(input) === downloadPath) return new Response(new Blob(["artifact"]));
      return jsonResponse({
        thread: makeThread(),
        artifacts: [{ id: 9, thread_id: 4, filename: "resultado.md", content_type: "text/markdown", size: 8 }],
        messages: [
          { id: 1, author: "agent", content: `Descarga \`${downloadPath}\``, status: "processed" },
          { id: 2, author: "agent", content: "Respuesta sin artefactos", status: "processed" },
        ],
      });
    });
    const TestURL = class extends globalThis.URL {};
    Object.assign(TestURL, {
      createObjectURL: vi.fn().mockReturnValue("blob:artifact"),
      revokeObjectURL: vi.fn(),
    });
    vi.stubGlobal("URL", TestURL);

    render(<AgentChat threadId={4} />);
    const [message, plainMessage] = await screen.findAllByRole("article", { name: "Mensaje de agente" });
    expect(within(message).queryByText(downloadPath)).not.toBeInTheDocument();
    expect(within(message).getByText("resultado.md")).toBeInTheDocument();
    const download = within(message).getByRole("button", { name: "Descargar resultado.md" });
    fireEvent.click(download);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(downloadPath, { credentials: "include" }));
    expect(plainMessage).not.toHaveTextContent("Descargar");
    expect(screen.getAllByRole("button", { name: /Descargar/ })).toHaveLength(1);
  });

  it("resolves a reference written before an edit to the artifact's current version", async () => {
    // S4: the message kept the path of revision 1, but the chip and the download follow the current one.
    const oldPath = "/panel/api/chat/threads/4/artifacts/5/download";
    const currentPath = "/panel/api/chat/threads/4/artifacts/12/download";
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/tool-policy")) return jsonResponse(policy());
      if (String(input) === currentPath) return new Response(new Blob(["v2"]));
      return jsonResponse({
        thread: makeThread(),
        artifacts: [{
          id: 12, thread_id: 4, filename: "reporte.csv", content_type: "text/csv", size: 2, created_at: null,
          root_id: 5, version: 2,
          versions: [
            { version: 1, id: 5, size: 2, created_at: null },
            { version: 2, id: 12, size: 2, created_at: null },
          ],
        }],
        messages: [{ id: 1, author: "agent", content: `Descarga \`${oldPath}\``, status: "processed" }],
      });
    });
    const TestURL = class extends globalThis.URL {};
    Object.assign(TestURL, {
      createObjectURL: vi.fn().mockReturnValue("blob:artifact"),
      revokeObjectURL: vi.fn(),
    });
    vi.stubGlobal("URL", TestURL);

    render(<AgentChat threadId={4} />);
    const message = await screen.findByRole("article", { name: "Mensaje de agente" });
    expect(within(message).queryByText(oldPath)).not.toBeInTheDocument();
    expect(within(message).getByText("reporte.csv")).toBeInTheDocument();
    fireEvent.click(within(message).getByRole("button", { name: "Descargar reporte.csv" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(currentPath, { credentials: "include" }));
    expect(fetchMock).not.toHaveBeenCalledWith(oldPath, { credentials: "include" });
  });

  it("renders agent replies as markdown and leaves the operator text literal", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: makeThread(),
      messages: [
        { id: 1, author: "admin", content: "**esto** no debe formatearse", status: "processed" },
        { id: 2, author: "agent", content: "**esto sí** debe formatearse", status: "processed" },
      ],
    }));

    render(<AgentChat threadId={4} />);
    const admin = await screen.findByRole("article", { name: "Mensaje de administrador" });
    const agent = screen.getByRole("article", { name: "Mensaje de agente" });

    expect(within(agent).getByText("esto sí").tagName).toBe("STRONG");
    expect(within(agent).queryByText("*esto sí*")).not.toBeInTheDocument();
    expect(admin).toHaveTextContent("**esto** no debe formatearse");
    expect(within(admin).queryByText("esto")).not.toBeInTheDocument();
  });

  it("confirms a copy with a transient label", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({
      thread: makeThread(),
      messages: [{ id: 1, author: "agent", content: "Copia esto", status: "processed" }],
    }));

    render(<AgentChat threadId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Copiar mensaje" }));

    expect(writeText).toHaveBeenCalledWith("Copia esto");
    expect(screen.getByText("Copiado")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Mensaje copiado al portapapeles" }),
    ).toBeInTheDocument();
  });
});

  it("reattaches again after leaving the thread and coming back to it", async () => {
    const run = "run-back";
    const streamUrl = `/panel/api/chat/threads/4/stream?run_id=${run}`;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/tool-policy")) return jsonResponse({ available: [], opt_in_enabled: [], inherited: false });
      if (url === streamUrl) {
        // The run stays in flight for the whole test: the stream never closes.
        return new Response(new ReadableStream<Uint8Array>({ start() {} }), {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      if (url.includes("/chat/threads/5")) {
        return jsonResponse({ thread: { ...makeThread(5) }, messages: [] });
      }
      return jsonResponse({
        thread: { ...makeThread(), active_run_id: run, assistant_state: { live: { run_id: run, status: "processing" } } },
        messages: [{
          id: 1,
          author: "admin",
          content: "Consulta pendiente",
          status: "processing",
          assistant_metadata: { run_id: run },
        }],
      });
    });
    const streamCalls = () => fetchMock.mock.calls.filter(([input]) => String(input) === streamUrl);

    const { rerender } = render(<AgentChat threadId={4} />);
    await waitFor(() => expect(streamCalls()).toHaveLength(1));

    rerender(<AgentChat threadId={5} />);
    await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/chat/threads/5"))).toBe(true));

    rerender(<AgentChat threadId={4} />);
    await waitFor(() => expect(streamCalls()).toHaveLength(2));
  });

describe("PlanCard approval arguments (S4)", () => {
  it("clamps a 200 000-character argument with a visible indicator and expands the full value on demand", () => {
    const prefix = "# Archivo de trabajo\n\n";
    const marker = "FIN-DEL-ARCHIVO";
    const content = `${prefix}${"x".repeat(200_000 - prefix.length - marker.length)}${marker}`;
    expect(content).toHaveLength(200_000);
    const { container } = render(
      <PlanCard
        plan={{ tool: "project_file.update", arguments: { filename: "plan.md", content }, status: "pending" }}
        approval={{ token: "token", status: "pending" }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );

    expect(screen.getByText("filename")).toBeInTheDocument();
    expect(screen.getByText("content")).toBeInTheDocument();
    expect(container).not.toHaveTextContent(marker);
    expect(screen.getByText(/Mostrando 800 de 200\.000 caracteres\. Se ocultaron 199\.200\./)).toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: "Ver valor completo" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(toggle);

    expect(container).toHaveTextContent(marker);
    expect(screen.getByText("Valor completo visible: 200.000 caracteres.")).toBeInTheDocument();
    const collapse = screen.getByRole("button", { name: "Ocultar valor completo" });
    expect(collapse).toHaveAttribute("aria-expanded", "true");
  });

  it("renders a multi-line argument as readable text through the shared markdown renderer", () => {
    const { container } = render(
      <PlanCard
        plan={{ tool: "prompt.update", arguments: { prompt: "# Plan de trabajo\n\n- Revisar archivo\n- Confirmar cambios" }, status: "pending" }}
      />,
    );

    const value = container.querySelector(".assistant-chat__argument-value");
    expect(value?.querySelector(".markdown")).not.toBeNull();
    expect(within(value as HTMLElement).getByRole("heading", { name: "Plan de trabajo" })).toBeInTheDocument();
    expect(within(value as HTMLElement).getAllByRole("listitem")).toHaveLength(2);
    expect(within(value as HTMLElement).getByText("Revisar archivo")).toBeInTheDocument();
  });

  it("renders structured arguments as labeled data blocks instead of prose or one-line JSON", () => {
    const { container } = render(
      <PlanCard
        plan={{
          tool: "batch.update",
          arguments: {
            items: [{ name: "Uno", active: true }, { name: "Dos", active: false }],
            meta: { project: "ops" },
          },
          status: "pending",
        }}
      />,
    );

    expect(screen.getByText("Datos estructurados · Lista de 2 elementos")).toBeInTheDocument();
    expect(screen.getByText("Datos estructurados · Objeto de 1 campo")).toBeInTheDocument();
    const blocks = container.querySelectorAll("pre.assistant-chat__argument-json");
    expect(blocks).toHaveLength(2);
    expect(blocks[0].textContent).toContain("{\n");
    expect(blocks[0].textContent).toContain('"name": "Uno"');
    expect(container.querySelector(".assistant-chat__argument-structured .markdown")).toBeNull();
    expect(container).not.toHaveTextContent('[{"name":"Uno","active":true}');
  });
});

describe("PlanCard new-cycle effects (F2 S14)", () => {
  const plan = {
    tool: "cases.create",
    arguments: { customer_id: 7, service: "Mantención" },
    status: "pending",
  };

  it("renders the server new_cycle_message before the single approval action", () => {
    const onApprove = vi.fn();
    render(
      <PlanCard
        plan={plan}
        approval={{
          token: "token",
          status: "pending",
          effects: {
            entity: "case",
            operation: "create",
            new_cycle: true,
            new_cycle_message: "El cliente está finalizado. Para crear el caso se iniciará un nuevo ciclo de atención.",
          },
        }}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );

    const message = screen.getByText("El cliente está finalizado. Para crear el caso se iniciará un nuevo ciclo de atención.");
    const approve = screen.getByRole("button", { name: "Aprobar" });
    expect(screen.getAllByRole("button", { name: /Aprobar/ })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Rechazar" })).toBeInTheDocument();
    expect(message.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(approve);
    expect(onApprove).toHaveBeenCalledTimes(1);
  });

  it("hides the new-cycle message when effects are absent or new_cycle is false", () => {
    const { rerender } = render(
      <PlanCard
        plan={plan}
        approval={{ token: "token", status: "pending" }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );
    expect(screen.queryByText(/nuevo ciclo de atención/i)).not.toBeInTheDocument();

    rerender(
      <PlanCard
        plan={plan}
        approval={{
          token: "token",
          status: "pending",
          effects: { entity: "case", operation: "create", new_cycle: false, new_cycle_message: "No debe mostrarse" },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );
    expect(screen.queryByText("No debe mostrarse")).not.toBeInTheDocument();
  });

  it("never derives the warning from plan arguments when the server omits the effect message", () => {
    render(
      <PlanCard
        plan={{ ...plan, arguments: { ...plan.arguments, new_cycle_message: "Texto generado por el LLM" } }}
        approval={{
          token: "token",
          status: "pending",
          effects: { entity: "case", operation: "create", new_cycle: true },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );

    expect(screen.queryByText("Nuevo ciclo de atención")).not.toBeInTheDocument();
    expect(screen.queryByText(/se iniciará un nuevo ciclo de atención/i)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Aprobar" })).toBeInTheDocument();
  });
});

describe("S5 — a deep link into an archived project never creates a thread", () => {
  // A bookmark from when the project was active still opens its URL. Only General is
  // revived, so creating the thread there is a predictable rejection the page can avoid;
  // it must resolve the status first and leave the action unavailable instead.
  it("opens the empty state without posting into the archived project", async () => {
    window.history.pushState({}, "", "/panel/app/chat?proyecto=ops");
    const posts: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/projects") return jsonResponse({ projects: [
        { id: 2, slug: "ops", name: "Operaciones", purpose: "Trabajo", status: "archived", created_at: null, updated_at: null },
        { id: 1, slug: "general", name: "General", purpose: "Hogar", status: "active", created_at: null, updated_at: null },
      ] });
      if (url === "/panel/api/chat/threads" && init?.method === "POST") {
        posts.push(String(init.body));
        return jsonResponse({ detail: "project 'ops' is not an active project" }, 400);
      }
      if (url.includes("/chat/threads?")) return jsonResponse({ threads: [] });
      if (url.endsWith("/files")) return jsonResponse({ files: [] });
      if (url.endsWith("/folders")) return jsonResponse({ folders: [] });
      return jsonResponse({ threads: [] });
    });

    render(<AgentChat role="operador" />);

    const conversation = await screen.findByRole("region", { name: "Conversación" });
    const start = await within(conversation).findByRole("button", { name: "Iniciar conversación" });
    await waitFor(() => expect(start).toBeDisabled());
    await waitFor(() => expect(start).toBeDisabled());
    expect(conversation).toHaveTextContent(/no se pueden crear conversaciones/i);
    expect(posts).toEqual([]);
    expect(screen.queryByText(/is not an active project/)).not.toBeInTheDocument();
  });
});

describe("T4 — dictado por micrófono en el composer del asistente (S1)", () => {
  // The browser recording stack is not part of jsdom, so every case installs the same
  // double: a recorder that reports one supported mime and flushes a chunk on stop, and a
  // stream whose tracks record whether the microphone was released.
  let recorderMimes: string[] = ["audio/ogg;codecs=opus"];
  let trackStop: ReturnType<typeof vi.fn>;
  let getUserMedia: ReturnType<typeof vi.fn>;
  let recorderInstances: FakeDictationRecorder[] = [];

  class FakeDictationRecorder {
    static isTypeSupported = (mime: string) => recorderMimes.includes(mime);
    state = "inactive";
    mimeType: string;
    ondataavailable: ((event: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;
    constructor(_stream: MediaStream, options?: MediaRecorderOptions) {
      this.mimeType = options?.mimeType ?? "";
      recorderInstances.push(this);
    }
    start = () => { this.state = "recording"; };
    stop = () => {
      this.state = "inactive";
      this.ondataavailable?.({ data: new Blob(["audio-bytes"]) });
      this.onstop?.();
    };
  }

  const installRecorder = (mimes: string[] = ["audio/ogg;codecs=opus"]) => {
    recorderMimes = mimes;
    recorderInstances = [];
    trackStop = vi.fn();
    getUserMedia = vi.fn().mockResolvedValue({ getTracks: () => [{ stop: trackStop }] });
    vi.stubGlobal("MediaRecorder", FakeDictationRecorder);
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
  };

  /** Panel reads answer like the real page; the transcribe answer is per case. */
  const mockPanel = (transcribe?: () => Response) =>
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/panel/api/chat/threads/4/transcribe" && init?.method === "POST") {
        return transcribe ? transcribe() : jsonResponse({ text: "" });
      }
      if (url.endsWith("/tool-policy")) {
        return jsonResponse({ available: [], opt_in_enabled: [], inherited: true });
      }
      return jsonResponse({ thread: makeThread(), messages: [] });
    });

  const callsTo = (fetchMock: { mock: { calls: Array<[unknown, (RequestInit | undefined)?]> } }, fragment: string) =>
    fetchMock.mock.calls.filter(([input]) => String(input).includes(fragment));

  const startDictation = async () => {
    fireEvent.click(await screen.findByRole("button", { name: "Dictar por micrófono" }));
    return screen.findByRole("button", { name: "Detener y transcribir" });
  };

  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1280 });
    window.history.replaceState({}, "", classicPath());
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    Reflect.deleteProperty(navigator, "mediaDevices");
    recorderMimes = ["audio/ogg;codecs=opus"];
    recorderInstances = [];
    window.history.replaceState({}, "", "/");
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
  });

  it("appends the transcript to the composer text and never sends it", async () => {
    installRecorder();
    const fetchMock = mockPanel(() => jsonResponse({ text: "revisar la caldera del edificio" }));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Hola equipo" } });

    const stopButton = await startDictation();
    // Recording is an honest, timed state, not a silent one.
    expect(screen.getByRole("timer", { name: "Tiempo de grabación" })).toHaveTextContent("0:00");
    fireEvent.click(stopButton);

    await waitFor(() =>
      expect(composer).toHaveValue("Hola equipo revisar la caldera del edificio"),
    );

    const transcribeCalls = callsTo(fetchMock, "/panel/api/chat/threads/4/transcribe");
    expect(transcribeCalls).toHaveLength(1);
    const body = transcribeCalls[0][1]?.body;
    expect(body).toBeInstanceOf(FormData);
    const audio = (body as FormData).get("audio");
    expect(audio).toBeInstanceOf(File);
    expect((audio as File).type).toBe("audio/ogg;codecs=opus");
    // The transcript is editable draft text: the message is not sent for the operator.
    expect(callsTo(fetchMock, "/messages")).toHaveLength(0);
    expect(composer).toBeEnabled();
    // The microphone is released once the recording ends.
    expect(trackStop).toHaveBeenCalled();
    expect(recorderInstances[0].mimeType).toBe("audio/ogg;codecs=opus");
  });

  it("cancels the recording without any request and releases the microphone", async () => {
    installRecorder();
    const fetchMock = mockPanel(() => jsonResponse({ text: "no debería llegar" }));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.change(composer, { target: { value: "Sin cambios" } });

    await startDictation();
    fireEvent.click(screen.getByRole("button", { name: "Cancelar grabación" }));

    expect(trackStop).toHaveBeenCalled();
    expect(callsTo(fetchMock, "/transcribe")).toHaveLength(0);
    expect(composer).toHaveValue("Sin cambios");
    expect(await screen.findByRole("button", { name: "Dictar por micrófono" })).toBeInTheDocument();
    expect(screen.queryByRole("timer")).not.toBeInTheDocument();
  });

  it("releases the microphone when the browser refuses the request", async () => {
    installRecorder();
    getUserMedia.mockRejectedValue(new Error("Permiso de micrófono denegado"));
    const fetchMock = mockPanel();

    render(<AgentChat threadId={4} />);
    fireEvent.click(await screen.findByRole("button", { name: "Dictar por micrófono" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Permiso de micrófono denegado");
    expect(callsTo(fetchMock, "/transcribe")).toHaveLength(0);
    expect(screen.queryByRole("timer")).not.toBeInTheDocument();
  });

  it("releases the microphone when the composer unmounts while recording", async () => {
    installRecorder();
    const fetchMock = mockPanel(() => jsonResponse({ text: "no debería llegar" }));

    const { unmount } = render(<AgentChat threadId={4} />);
    await startDictation();
    unmount();

    expect(trackStop).toHaveBeenCalled();
    expect(callsTo(fetchMock, "/transcribe")).toHaveLength(0);
  });

  it("explains a 413 as an audio that is too long", async () => {
    installRecorder();
    mockPanel(() => jsonResponse({ detail: "audio exceeds the duration limit" }, 413));

    render(<AgentChat threadId={4} />);
    const composer = await screen.findByRole("textbox", { name: /mensaje/i });
    fireEvent.click(await startDictation());

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/demasiado larga/i);
    expect(composer).toHaveValue("");
  });

  it("explains a 422 as audio that could not be transcribed", async () => {
    installRecorder();
    mockPanel(() => jsonResponse({ detail: "audio could not be transcribed" }, 422));

    render(<AgentChat threadId={4} />);
    fireEvent.click(await startDictation());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No se pudo transcribir el audio",
    );
  });

  it("explains a 404 as a thread that no longer exists", async () => {
    installRecorder();
    mockPanel(() => jsonResponse({ detail: "thread not found" }, 404));

    render(<AgentChat threadId={4} />);
    fireEvent.click(await startDictation());

    expect(await screen.findByRole("alert")).toHaveTextContent(/ya no existe/i);
  });

  it("disables the microphone with an explanation when MediaRecorder is unavailable", async () => {
    mockPanel();

    render(<AgentChat threadId={4} />);
    const mic = await screen.findByRole("button", { name: "Dictar por micrófono" });

    expect(mic).toBeDisabled();
    expect(mic).toHaveAttribute(
      "title",
      "La grabación de audio no está disponible en este navegador.",
    );
  });

  it("disables the microphone with the same explanation when no accepted mime is supported", async () => {
    installRecorder([]);
    mockPanel();

    render(<AgentChat threadId={4} />);
    const mic = await screen.findByRole("button", { name: "Dictar por micrófono" });

    expect(mic).toBeDisabled();
    expect(mic).toHaveAttribute(
      "title",
      "La grabación de audio no está disponible en este navegador.",
    );
  });
});
