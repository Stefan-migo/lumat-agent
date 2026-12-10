import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ProjectSkills } from "./ProjectSkills";

const response = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

describe("ProjectSkills", () => {
  afterEach(() => vi.restoreAllMocks());

  it("shows the read-only global catalogue and offers no project-skills writer", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ skills: [{ name: "catalog", description: "Global entry", scope: "global", body: "## Global body" }] }));
    render(<ProjectSkills />);

    expect(await screen.findByText("Global entry")).toBeInTheDocument();
    expect(screen.getByText("Global")).toBeInTheDocument();
    expect(screen.getByText("Solo lectura")).toBeInTheDocument();
    // S1/S16: project skills left the surface with `PATCH /projects/{slug}/config`.
    expect(screen.queryByRole("button", { name: "Agregar habilidad" })).not.toBeInTheDocument();
    expect(screen.queryByText("Habilidades del proyecto")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.every(([, init]) => init?.method === undefined)).toBe(true);
  });

  it("expands a global skill into its read-only content", async () => {
    const user = userEvent.setup();
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ skills: [{ name: "catalog", description: "Global entry", scope: "global", body: "## Propósito\n\nOrganizar la memoria." }] }));
    render(<ProjectSkills />);

    const row = await screen.findByRole("button", { name: /catalog/ });
    expect(row).toHaveAttribute("aria-expanded", "false");

    await user.click(row);

    expect(row).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Contenido de la habilidad")).toBeInTheDocument();
    expect(screen.getByText("Vista de lectura")).toBeInTheDocument();
    expect(screen.getByText("Propósito")).toBeInTheDocument();
  });

  it("filters the catalogue by the search query", async () => {
    const user = userEvent.setup();
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ skills: [{ name: "catalog", description: "Global entry", scope: "global", body: null }] }));
    render(<ProjectSkills />);

    await screen.findByText("Global entry");
    await user.type(screen.getByLabelText("Buscar habilidad"), "sin-coincidencia");

    expect((await screen.findAllByText("Sin coincidencias", {}, { timeout: 2000 })).length).toBe(1);
  });

  it("shows the honest empty state for an empty catalogue", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ skills: [] }));
    render(<ProjectSkills />);

    expect(await screen.findByText("Catálogo global vacío")).toBeInTheDocument();
    expect(screen.queryByText("Aún no hay habilidades en este proyecto")).not.toBeInTheDocument();
  });
});
