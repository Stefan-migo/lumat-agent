import { expect, test, type Page } from "@playwright/test";

// Rendered verification for the assistant sidebar: hover/keyboard/touch
// visibility and overflow are CSS behavior, so unit tests cannot prove them.
const LONG_NAME = "Mantenimiento preventivo de terreno, zona sur extendida";

async function stubBackend(page: Page) {
  await page.route("**/panel/ws", (route) => route.abort());
  await page.route("**/panel/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    let body: unknown = {};
    if (path === "/panel/api/me") body = { id: 1, username: "admin", role: "admin" };
    else if (path === "/panel/api/notifications") body = { notifications: [] };
    else if (path === "/panel/api/projects") body = { projects: [
      { id: 1, slug: "operaciones", name: "Operaciones", purpose: "Gestión", status: "active", created_at: null, updated_at: null },
      { id: 2, slug: "sur", name: LONG_NAME, purpose: "Registro", status: "active", created_at: null, updated_at: null },
    ] };
    else if (path === "/panel/api/chat/threads") body = { threads: url.searchParams.get("proyecto") === "operaciones"
      ? [{ id: 81, title: "Agenda semanal", proyecto: "operaciones", created_at: null, updated_at: null, run_status: null, approval_status: null }]
      : [] };
    else if (path === "/panel/api/chat/active-runs") body = { active_runs: [] };
    else if (path === "/panel/api/assistant/capabilities") body = { tools: [], personas: [], prompts: [], kb_available: true, memory_available: true };
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
}

test.describe("assistant sidebar — desktop pointer", () => {
  test.use({ viewport: { width: 1280, height: 900 } });

  test("row actions stay hidden at rest and appear on hover, focus and open menu", async ({ page }) => {
    await stubBackend(page);
    await page.goto("chat");

    const row = page.locator(".assistant-workspace__project-row").first();
    const actions = row.locator(".assistant-workspace__project-actions");
    await expect(actions).toHaveCSS("opacity", "0");

    await row.hover();
    await expect(actions).toHaveCSS("opacity", "1");

    await page.mouse.move(0, 0);
    await expect(actions).toHaveCSS("opacity", "0");

    await row.getByRole("button", { name: "Acciones de Operaciones" }).focus();
    await expect(actions).toHaveCSS("opacity", "1");

    await row.getByRole("button", { name: "Acciones de Operaciones" }).click();
    await expect(page.getByRole("menuitem", { name: "Contexto y archivos" })).toBeVisible();
    await expect(actions).toHaveCSS("opacity", "1");
    await page.keyboard.press("Escape");
    await expect(actions).toHaveCSS("opacity", "1");
    expect(await row.getByRole("button", { name: "Expandir Operaciones" }).getAttribute("aria-expanded")).toBe("false");
  });

  test("project search and history disclosure keep their rendered shape", async ({ page }) => {
    await stubBackend(page);
    await page.goto("chat");

    await expect(page.getByRole("searchbox", { name: "Buscar proyectos" })).toHaveCount(0);
    await page.getByRole("button", { name: "Buscar proyectos" }).click();
    const field = page.getByRole("searchbox", { name: "Buscar proyectos" });
    await expect(field).toBeFocused();
    const list = page.locator(".assistant-workspace__projects-list");
    await field.fill("sur");
    await expect(list.getByText("Operaciones", { exact: true })).toHaveCount(0);
    await expect(list.getByText(LONG_NAME, { exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(field).toHaveValue("");
    await page.keyboard.press("Escape");
    await expect(field).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Buscar proyectos" })).toBeFocused();

    await page.getByRole("button", { name: "Expandir Operaciones" }).click();
    const disclosure = page.getByRole("button", { name: "Historial de hilos" });
    expect(await disclosure.getAttribute("aria-expanded")).toBe("false");
    await disclosure.click();
    expect(await disclosure.getAttribute("aria-expanded")).toBe("true");
    await expect(page.getByRole("button", { name: "Agenda semanal", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Buscar hilos de Operaciones" }).click();
    await page.getByRole("searchbox", { name: "Buscar hilos de Operaciones" }).fill("sin-resultados");
    await expect(page.getByText("No encontramos hilos. Prueba con otro nombre.")).toBeVisible();
  });

  test("the sidebar never overflows horizontally, even with long project names", async ({ page }) => {
    await stubBackend(page);
    await page.goto("chat");
    await page.getByRole("button", { name: `Expandir ${LONG_NAME}` }).click();
    await page.getByRole("button", { name: "Historial de hilos" }).click();
    const overflow = await page.evaluate(() => {
      const aside = document.querySelector(".assistant-workspace__projects") as HTMLElement;
      return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, aside: aside.scrollWidth - aside.clientWidth };
    });
    expect(overflow.doc).toBeLessThanOrEqual(0);
    expect(overflow.aside).toBeLessThanOrEqual(0);
  });
});

test.describe("assistant sidebar — touch pointer", () => {
  // Real coarse-pointer emulation at a desktop width: the pane is expanded and
  // the touch media query decides visibility, with no hover available.
  test.use({ viewport: { width: 1280, height: 900 }, hasTouch: true });

  test("row actions stay available without hover", async ({ page }) => {
    await stubBackend(page);
    await page.goto("chat");
    const actions = page.locator(".assistant-workspace__project-row").first().locator(".assistant-workspace__project-actions");
    await expect(actions).toHaveCSS("opacity", "1");
    await expect(actions.getByRole("button").first()).toBeVisible();
    await expect(actions.getByRole("button").last()).toBeVisible();
  });
});
