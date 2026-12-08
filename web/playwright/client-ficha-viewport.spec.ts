import { expect, test, type Page } from "@playwright/test";

// Small-viewport regression probe for the client ficha (320 / 390 / 1280).
//
// The ficha used to overflow its content box at 320px: the tab bar and the identity row
// both kept their intrinsic min-content width, so every card was cut at the right edge
// while the document itself refused to scroll. These tests pin the fix from the outside:
// no element of the page may cross the viewport, and the tab bar plus its actions must
// stay reachable and tappable at every width.
const WIDTHS = [
  { width: 320, height: 720 },
  { width: 390, height: 844 },
  { width: 1280, height: 900 },
];

const ficha = {
  customer: {
    id: 7,
    name: "Marcela Fuentes",
    phone_e164: "+56912345678",
    email: "marcela@example.com",
    comuna: "Ñuñoa",
    address: "Av. Italia 123",
    state: "contactado",
    allowed_transitions: ["pendiente", "agendado"],
    consent_status: true,
    consent_at: null,
    created_at: "2026-07-15T12:00:00Z",
  },
  history: {
    conversations: [{ id: 1, state: "human", summary: "Coordinar visita y revisar el calefón de la cocina", created_at: "2026-07-15T12:00:00Z", closed_at: null }],
    cases: [
      { id: 2, conversation_id: 1, customer_id: 7, created_at: "2026-07-15T12:00:00Z", service: "Reparación de calefón", amount: null, priority: "alta", status: "open", summary: "El calefón no enciende desde ayer y no hay agua caliente", captured: { email: "marcela@example.com", tipo_equipo: "Calefón" }, emergency: true, responsible_id: 9, escalated_at: null, closed_at: null, acknowledged_at: null, ack_by: null, is_open: true },
      { id: 1, conversation_id: 1, customer_id: 7, created_at: "2026-07-14T12:00:00Z", service: "Gasfitería", amount: 45000, priority: "normal", status: "cerrado", summary: "Llave de paso con filtración", emergency: false, responsible_id: null, escalated_at: null, closed_at: "2026-07-14T14:00:00Z", acknowledged_at: null, ack_by: null, is_open: false },
    ],
    messages: [{ id: 3, conversation_id: 1, direction: "inbound", msg_type: "text", text: "Necesito ayuda con el calefón", media_url: null, created_at: "2026-07-15T12:00:00Z" }],
    messages_total: 12,
    appointments: [],
    appointments_total: 0,
    upcoming_appointments: [],
    conversations_total: 1,
  },
  users: [{ id: 9, username: "operador" }],
  notes: [{ id: 4, customer_id: 7, note: "Confirmar por WhatsApp antes de la visita", author: "operador", created_at: "2026-09-11T12:00:00Z" }],
  memo: "Prefiere contacto por la tarde.",
  states: ["nuevo", "contactado", "pendiente", "agendado", "en_evaluacion", "finalizado", "cancelado", "postventa"],
};

const equipment = {
  equipment: [
    { id: 11, customer_id: 7, equipment_type: "calefont", brand: "Bosch", model: "Therm 5600", age: "5 años", details: "Calefont Bosch instalado hace cinco años", source_conversation_id: 4, identification_status: "confirmed", merged_into_id: null, merged_by: null, created_at: "2026-07-15T12:00:00Z", updated_at: null },
    { id: 12, customer_id: 7, equipment_type: "calefón", brand: null, model: null, age: null, details: "Mención de una caldera antigua en la cocina", source_conversation_id: 5, identification_status: "unverified", merged_into_id: null, merged_by: null, created_at: "2026-07-15T12:00:00Z", updated_at: null },
  ],
};

const memories = {
  memories: [{ id: 5, scope: "customer", entity_id: "7", tipo: "customer_memo", titulo: "Horario", contenido: "Prefiere contacto por la tarde.", topic_key: "customer_memo", pin: true, status: "active", created_at: null, updated_at: null }],
};

async function stubBackend(page: Page) {
  await page.route("**/panel/ws", (route) => route.abort());
  await page.route("**/panel/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown = {};
    if (path === "/panel/api/me") body = { id: 1, username: "admin", role: "admin" };
    else if (path === "/panel/api/notifications") body = { notifications: [] };
    else if (path === "/panel/api/clients") body = { clients: [{ id: 7, name: "Marcela Fuentes", phone_e164: "+56912345678", state: "contactado", comuna: "Ñuñoa", email: "marcela@example.com", consent_status: true, created_at: "2026-07-15T12:00:00Z", last_contact_at: null, open_cases: 1 }], total: 1 };
    else if (path === "/panel/api/clients/7") body = ficha;
    else if (path === "/panel/api/clients/7/memories") body = memories;
    else if (path === "/panel/api/clients/7/memory-relations/pending") body = { relations: [] };
    else if (path === "/panel/api/clients/7/equipment") body = equipment;
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
}

/** Every element of the ficha that crosses the viewport's right edge, innermost last. */
async function overflowingElements(page: Page) {
  return page.evaluate(() => {
    const viewport = document.documentElement.clientWidth;
    const offenders: { selector: string; right: number; width: number; text: string }[] = [];
    for (const element of document.querySelectorAll(".client-ficha-page, .client-ficha-page *")) {
      // Icon internals are clipped by their own <svg>; only the icon box is a layout participant.
      if (element.closest("svg")) continue;
      const box = element.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      if (box.right <= viewport + 1) continue;
      const className = typeof element.className === "string" ? element.className.split(/\s+/).filter(Boolean).slice(0, 2).join(".") : "";
      offenders.push({
        selector: `${element.tagName.toLowerCase()}${className ? `.${className}` : ""}`,
        right: Math.round(box.right),
        width: Math.round(box.width),
        text: (element.textContent ?? "").trim().slice(0, 40),
      });
    }
    return offenders;
  });
}

async function measure(page: Page) {
  return page.evaluate(() => {
    const content = document.querySelector(".page-frame__content") as HTMLElement | null;
    return {
      viewport: document.documentElement.clientWidth,
      documentScrollWidth: document.documentElement.scrollWidth,
      contentScrollWidth: content?.scrollWidth ?? 0,
      contentClientWidth: content?.clientWidth ?? 0,
    };
  });
}

test.beforeEach(async ({ page }) => {
  await stubBackend(page);
});

for (const viewport of WIDTHS) {
  test(`the ficha fits ${viewport.width}px without cutting its cards`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto("clients/7");
    await expect(page.getByRole("heading", { level: 1, name: "Marcela Fuentes" })).toBeVisible();

    const measured = await measure(page);
    expect.soft(measured.viewport).toBe(viewport.width);
    // The document must never be wider than itself: the excess used to be clipped instead.
    expect.soft(measured.documentScrollWidth, `document at ${viewport.width}px`).toBeLessThanOrEqual(measured.viewport + 1);
    expect.soft(measured.contentScrollWidth, `page-frame content at ${viewport.width}px`).toBeLessThanOrEqual(measured.contentClientWidth + 1);

    const offenders = await overflowingElements(page);
    expect(offenders, `elements crossing the ${viewport.width}px viewport edge`).toEqual([]);
  });
}

test("the ficha tab bar stays reachable and tappable down to 320px", async ({ page }) => {
  for (const viewport of WIDTHS) {
    await page.setViewportSize(viewport);
    await page.goto("clients/7");
    const tablist = page.locator('.client-ficha-page [role="tablist"]');
    await expect(tablist).toBeVisible();

    const bar = (await tablist.boundingBox())!;
    // 44px is the touch-target floor below 640px; the desktop bar is a text row by design.
    expect(bar.height, `tab bar height at ${viewport.width}px`).toBeGreaterThanOrEqual(viewport.width < 640 ? 44 : 32);
    expect(bar.x + bar.width, `tab bar right edge at ${viewport.width}px`).toBeLessThanOrEqual(viewport.width + 1);

    // Every tab keeps a 44px target and is either visible or reachable by scrolling the bar.
    const tabs = page.locator('.client-ficha-page [role="tab"]');
    const count = await tabs.count();
    expect(count).toBe(4);
    for (let index = 0; index < count; index += 1) {
      const tab = tabs.nth(index);
      await tab.scrollIntoViewIfNeeded();
      const box = (await tab.boundingBox())!;
      expect(box.height, `tab ${index} height at ${viewport.width}px`).toBeGreaterThanOrEqual(viewport.width < 640 ? 44 : 32);
      expect(box.x + box.width, `tab ${index} right edge at ${viewport.width}px`).toBeLessThanOrEqual(viewport.width + 1);
      await expect(tab).toBeInViewport();
    }
  }
});

test("the ficha primary actions stay tappable at 320px", async ({ page }) => {
  await page.setViewportSize(WIDTHS[0]);
  await page.goto("clients/7");

  for (const name of ["Agendar visita", "Ver conversación", `Acciones para Marcela Fuentes`]) {
    const control = page.getByRole("button", { name, exact: false }).first();
    await expect(control, name).toBeVisible();
    const box = (await control.boundingBox())!;
    expect(box.x, `${name} left edge`).toBeGreaterThanOrEqual(-1);
    expect(box.x + box.width, `${name} right edge`).toBeLessThanOrEqual(WIDTHS[0].width + 1);
    expect(box.height, `${name} height`).toBeGreaterThanOrEqual(32);
  }
});
