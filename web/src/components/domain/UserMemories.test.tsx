import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { UserMemories } from "./UserMemories";

afterEach(() => vi.restoreAllMocks());

const memories = [
  { id: 12, titulo: "Prefiere mensajes breves", contenido: "Prefiere que le escriban de forma directa.", tipo: "preference", topic_key: "communication-style", created_at: "2026-10-29T12:00:00Z", updated_at: "2026-10-29T12:00:00Z", review_after: null },
  { id: 11, titulo: "Vive en Ñuñoa", contenido: "Su casa está en Ñuñoa.", tipo: "discovery", topic_key: "home-location", created_at: "2026-10-28T12:00:00Z", updated_at: "2026-10-28T12:00:00Z", review_after: null },
];

const projectMemory = (id: number, titulo: string, contenido: string, slug = "ops") => ({
  id, titulo, contenido, tipo: "decision", topic_key: `${slug}-${id}`,
  created_at: "2026-10-27T12:00:00Z", updated_at: "2026-10-27T12:00:00Z", review_after: null,
  axis: "project" as const, proyecto: slug,
});

function mockFetch(handler: (input: RequestInfo | URL, init?: RequestInit) => Response | Promise<Response>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => handler(input, init));
}

describe("UserMemories", () => {
  it("loads and renders title, content, type, and date for each memory", async () => {
    const fetchMock = mockFetch(() => new Response(JSON.stringify({ memories }), { status: 200 }));
    render(<UserMemories />);

    expect(await screen.findByText("Prefiere mensajes breves")).toBeInTheDocument();
    expect(screen.getByText("Prefiere que le escriban de forma directa.")).toBeInTheDocument();
    expect(screen.getByText("Preferencia")).toBeInTheDocument();
    expect(screen.getByText("29 oct 2026")).toBeInTheDocument();
    expect(screen.getByText("Vive en Ñuñoa")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/assistant/memories", expect.objectContaining({ credentials: "include" }));
  });

  it("lists the person's memories and the active project's memories separately", async () => {
    mockFetch(() => new Response(JSON.stringify({
      memories,
      project: { slug: "ops", name: "Operaciones", memories: [projectMemory(31, "Usa el plan de octubre", "El proyecto sigue el plan de octubre.")] },
    }), { status: 200 }));

    render(<UserMemories projectSlug="ops" />);

    const aboutYou = await screen.findByRole("region", { name: "Memorias sobre ti" });
    const aboutProject = screen.getByRole("region", { name: "Memorias del proyecto Operaciones" });
    expect(within(aboutYou).getByText("Prefiere mensajes breves")).toBeInTheDocument();
    expect(within(aboutYou).queryByText("Usa el plan de octubre")).not.toBeInTheDocument();
    expect(within(aboutProject).getByText("Usa el plan de octubre")).toBeInTheDocument();
    expect(within(aboutProject).getByText("El proyecto sigue el plan de octubre.")).toBeInTheDocument();
    expect(within(aboutProject).queryByText("Prefiere mensajes breves")).not.toBeInTheDocument();
  });

  it("shows an honest empty state when no project is active", async () => {
    mockFetch(() => new Response(JSON.stringify({ memories }), { status: 200 }));
    render(<UserMemories />);

    expect(await screen.findByText("Sin proyecto activo")).toBeInTheDocument();
    expect(screen.getByText("Selecciona un proyecto para ver sus memorias.")).toBeInTheDocument();
    expect(screen.getByText("Prefiere mensajes breves")).toBeInTheDocument();
  });

  it("shows an honest empty state when the active project has no memories", async () => {
    mockFetch(() => new Response(JSON.stringify({
      memories,
      project: { slug: "ops", name: "Operaciones", memories: [] },
    }), { status: 200 }));
    render(<UserMemories projectSlug="ops" />);

    expect(await screen.findByText("Sin memorias del proyecto todavía")).toBeInTheDocument();
    expect(screen.getByText("Prefiere mensajes breves")).toBeInTheDocument();
  });

  it("switches the listed project when the active project changes, without a reload", async () => {
    const fetchMock = mockFetch((input) => {
      const url = String(input);
      const project = url.endsWith("?project=ventas")
        ? { slug: "ventas", name: "Ventas", memories: [projectMemory(42, "Meta de ventas", "La meta es mensual.", "ventas")] }
        : { slug: "ops", name: "Operaciones", memories: [projectMemory(31, "Usa el plan de octubre", "El proyecto sigue el plan de octubre.")] };
      return new Response(JSON.stringify({ memories, project }), { status: 200 });
    });

    const { rerender } = render(<UserMemories projectSlug="ops" />);
    expect(await screen.findByText("Usa el plan de octubre")).toBeInTheDocument();

    rerender(<UserMemories projectSlug="ventas" />);

    expect(await screen.findByText("Meta de ventas")).toBeInTheDocument();
    expect(screen.queryByText("Usa el plan de octubre")).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/panel/api/assistant/memories?project=ventas", expect.anything());
  });

  it("shows an error state when memories cannot be loaded", async () => {
    mockFetch(() => new Response(JSON.stringify({ detail: "failure" }), { status: 500 }));
    render(<UserMemories />);

    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos cargar tus memorias");
  });

  it("deletes a memory through the API and removes it from the list", async () => {
    const fetchMock = mockFetch((_, init) => {
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return new Response(JSON.stringify({ memories }), { status: 200 });
    });
    render(<UserMemories />);

    const row = await screen.findByText("Prefiere mensajes breves");
    const article = row.closest("article");
    expect(article).not.toBeNull();
    fireEvent.click(within(article!).getByRole("button", { name: "Eliminar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/assistant/memories/12",
      expect.objectContaining({ method: "DELETE", credentials: "include" }),
    ));
    await waitFor(() => expect(screen.queryByText("Prefiere mensajes breves")).not.toBeInTheDocument());
    expect(screen.getByText("Vive en Ñuñoa")).toBeInTheDocument();
  });

  it("deletes a project memory through the API and removes it from the project group", async () => {
    const fetchMock = mockFetch((_, init) => {
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return new Response(JSON.stringify({
        memories,
        project: { slug: "ops", name: "Operaciones", memories: [projectMemory(31, "Usa el plan de octubre", "El proyecto sigue el plan de octubre.")] },
      }), { status: 200 });
    });
    render(<UserMemories projectSlug="ops" />);

    const projectGroup = await screen.findByRole("region", { name: "Memorias del proyecto Operaciones" });
    const row = await within(projectGroup).findByText("Usa el plan de octubre");
    fireEvent.click(within(row.closest("article")!).getByRole("button", { name: "Eliminar" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/panel/api/assistant/memories/31",
      expect.objectContaining({ method: "DELETE" }),
    ));
    await waitFor(() => expect(screen.queryByText("Usa el plan de octubre")).not.toBeInTheDocument());
    expect(screen.getByText("Prefiere mensajes breves")).toBeInTheDocument();
  });

  it("clears a failed delete error after a successful reload shows fresh rows", async () => {
    let loads = 0;
    const fetchMock = mockFetch((_, init) => {
      if (init?.method === "DELETE") return new Response(JSON.stringify({ detail: "failure" }), { status: 500 });
      loads += 1;
      if (loads === 1) return new Response(JSON.stringify({ memories }), { status: 200 });
      return new Response(JSON.stringify({
        memories: [{ ...memories[0], id: 13, titulo: "Memoria fresca", contenido: "Recién cargada." }],
      }), { status: 200 });
    });
    const { rerender } = render(<UserMemories />);

    const row = await screen.findByText("Prefiere mensajes breves");
    fireEvent.click(within(row.closest("article")!).getByRole("button", { name: "Eliminar" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos eliminar esta memoria. Inténtalo nuevamente.");

    rerender(<UserMemories refreshKey={1} />);

    expect(await screen.findByText("Memoria fresca")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(fetchMock.mock.calls.filter(([input]) => String(input) === "/panel/api/assistant/memories")).toHaveLength(2);
  });

  it("keeps a delete error that failed while a reload was already in flight", async () => {
    let loads = 0;
    let failDelete: (() => void) | null = null;
    let releaseReload: (() => void) | null = null;
    mockFetch((_, init) => {
      if (init?.method === "DELETE") {
        return new Promise<Response>((resolve) => {
          failDelete = () => resolve(new Response(JSON.stringify({ detail: "failure" }), { status: 500 }));
        });
      }
      loads += 1;
      if (loads === 1) return new Response(JSON.stringify({ memories }), { status: 200 });
      return new Promise<Response>((resolve) => {
        releaseReload = () => resolve(new Response(JSON.stringify({
          memories: [{ ...memories[0], id: 13, titulo: "Memoria fresca", contenido: "Recién cargada." }],
        }), { status: 200 }));
      });
    });
    const { rerender } = render(<UserMemories />);
    const row = await screen.findByText("Prefiere mensajes breves");

    fireEvent.click(within(row.closest("article")!).getByRole("button", { name: "Eliminar" }));
    rerender(<UserMemories refreshKey={1} />);
    await act(async () => { failDelete?.(); });
    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos eliminar esta memoria. Inténtalo nuevamente.");

    await act(async () => { releaseReload?.(); });

    expect(await screen.findByText("Memoria fresca")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("No pudimos eliminar esta memoria. Inténtalo nuevamente.");
  });
});
