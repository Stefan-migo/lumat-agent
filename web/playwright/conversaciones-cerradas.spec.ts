import { expect, test, type Page } from "@playwright/test";

// One row per presentation tier: split view from 80rem, the five-column table on its own from the
// shared 40rem table switch, and the compact cards below it.
const viewports = [
  { name: "split view", width: 1440, height: 900, split: true },
  { name: "split view minimum", width: 1280, height: 900, split: true },
  { name: "full-width table", width: 1000, height: 900, split: false },
  { name: "mobile", width: 390, height: 844, split: false },
];
const tabLabels = ["Todas", "Atención humana", "Emergencias", "Con caso", "Cerradas"];
const requests: Array<{ method: string; url: string }> = [];

function conversation(id: number, state: string, name: string) {
  return {
    id, customer_id: id, wa_phone: `+569000000${id}`, state, responsible_id: null, version: 1,
    summary: `Historial de ${name}`, latest_inbound_at: "2026-01-02T12:00:00Z", reply_window_open: false,
    delivery_summary: { failed: 0, pending: 0, sending: 0, sent: 0, unknown: 0 },
    last_message_at: "2026-01-02T12:00:00Z", created_at: "2026-01-01T12:00:00Z", closed_at: "2026-01-02T12:01:00Z",
    customer: { id, name, phone_e164: `+569000000${id}` }, case: null, case_id: null, emergency: false,
    acknowledged_at: null, case_status: null, case_priority: null, captured_data: null,
  };
}

async function stubBackend(page: Page) {
  requests.length = 0;
  await page.route("**/panel/ws", (route) => route.abort());
  await page.route("**/panel/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    requests.push({ method: request.method(), url: request.url() });
    let body: unknown = {};
    if (url.pathname === "/panel/api/me") body = { id: 1, username: "admin", role: "admin" };
    else if (url.pathname === "/panel/api/notifications") body = { notifications: [] };
    else if (url.pathname === "/panel/api/conversations") {
      const state = url.searchParams.get("state");
      const offset = Number(url.searchParams.get("offset") ?? "0");
      const items = state === "closed"
        ? offset === 10 ? [conversation(12, "closed", "Conversación cerrada antigua")] : [conversation(1, "closed", "Conversación cerrada reciente")]
        : [conversation(3, "bot", "Conversación abierta")];
      body = { items, total: state === "closed" ? 11 : 1, offset, limit: 10, counts: { all: 1, human: 0, emergency: 0, case: 0, closed: 11 } };
    } else if (/^\/panel\/api\/conversations\/\d+$/.test(url.pathname)) {
      const id = Number(url.pathname.split("/").at(-1));
      body = {
        conversation: conversation(id, "closed", "Conversación cerrada antigua"),
        messages: [
          { id: 1, conversation_id: id, direction: "inbound", msg_type: "text", text: "Necesito revisar mi conversación anterior.", created_at: "2026-01-01T12:00:00Z" },
          { id: 2, conversation_id: id, direction: "outbound", msg_type: "text", text: "La conversación quedó cerrada.", created_at: "2026-01-02T12:00:00Z" },
        ], messages_total: 2,
      };
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
}

async function expectTabsInView(page: Page) {
  const tablist = page.getByRole("tablist", { name: "Cola de conversaciones" });
  await expect(tablist).toBeVisible();
  const listBox = await tablist.evaluate((list) => {
    const rect = list.getBoundingClientRect();
    return { left: rect.left, right: rect.right, width: rect.width, clientWidth: list.clientWidth, scrollWidth: list.scrollWidth };
  });
  const tabs = await tablist.getByRole("tab").evaluateAll((items) => items.map((tab) => {
    const box = tab.getBoundingClientRect();
    return { label: (tab as HTMLElement).innerText.replace(/\s+/g, " ").trim(), left: box.left, right: box.right, width: box.width };
  }));
  const measurement = { tablist: listBox, tabs };
  expect(measurement.tabs.map((tab) => tab.label)).toEqual(tabLabels.map((label) => expect.stringContaining(label)));
  for (const tab of measurement.tabs) {
    expect(tab.left, `${tab.label} left edge; measurement=${JSON.stringify(measurement)}`).toBeGreaterThanOrEqual(measurement.tablist.left - 1);
    expect(tab.right, `${tab.label} right edge; measurement=${JSON.stringify(measurement)}`).toBeLessThanOrEqual(measurement.tablist.left + measurement.tablist.clientWidth + 1);
  }
  expect(measurement.tablist.scrollWidth, `tablist horizontal overflow; measurement=${JSON.stringify(measurement)}`).toBeLessThanOrEqual(measurement.tablist.clientWidth + 1);
  return measurement;
}

for (const viewport of viewports) {
  test(`${viewport.name}: all five conversation queue tabs are visible and closed history is read-only`, async ({ page }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await stubBackend(page);
    await page.goto("conversations");

    const desktopTable = viewport.width > 640;
    if (desktopTable) {
      await expect(page.locator(".table-card__desktop")).toBeVisible();
      await expect(page.locator(".table-cards--mobile")).toBeHidden();
    } else {
      await expect(page.locator(".table-card__desktop")).toBeHidden();
      await expect(page.locator(".table-cards--mobile")).toBeVisible();
    }

    const after = await expectTabsInView(page);
    console.log(`${viewport.name} tab geometry: ${JSON.stringify(after)}`);
    const closedTab = page.getByRole("tab", { name: "Cerradas" });
    await closedTab.click();
    await expect(closedTab).toHaveAttribute("aria-selected", "true");
    await expect.poll(() => requests.some(({ url }) => {
      const parsed = new URL(url);
      return parsed.pathname === "/panel/api/conversations" && parsed.searchParams.get("state") === "closed";
    })).toBe(true);
    const closedListRequest = requests.map(({ url }) => new URL(url)).find((url) => url.pathname === "/panel/api/conversations" && url.searchParams.get("state") === "closed");
    expect(closedListRequest?.searchParams.has("exclude_closed")).toBe(false);
    await expect(page.getByTestId("conversation-card-1")).toContainText("Conversación cerrada reciente");
    await expect(page.getByTestId("conversation-card-3")).toHaveCount(0);
    await page.getByRole("button", { name: "Página siguiente" }).click();
    await expect(page.getByTestId("conversation-card-12")).toContainText("Conversación cerrada antigua");
    expect(requests.some(({ url }) => new URL(url).pathname === "/panel/api/conversations" && new URL(url).searchParams.get("offset") === "10" && new URL(url).searchParams.get("state") === "closed")).toBe(true);
    const geometry = await page.evaluate(() => {
      const queue = document.querySelector(".conversations-inbox__queue") as HTMLElement;
      const inbox = document.querySelector(".conversations-inbox") as HTMLElement;
      const card = document.querySelector(".conversations-list__card") as HTMLElement;
      const tracks = getComputedStyle(inbox).gridTemplateColumns;
      return {
        queueClientWidth: queue.clientWidth,
        queueScrollWidth: queue.scrollWidth,
        queueWidth: Math.round(queue.getBoundingClientRect().width),
        cardWidth: Math.round(card.getBoundingClientRect().width),
        trackCount: tracks === "none" ? 1 : tracks.split(" ").length,
        scrollbarWidth: getComputedStyle(queue).scrollbarWidth,
      };
    });
    expect(geometry.queueScrollWidth, `queue horizontal overflow; measurement=${JSON.stringify(geometry)}`).toBeLessThanOrEqual(geometry.queueClientWidth + 1);
    expect(geometry.cardWidth, `card wider than its column; measurement=${JSON.stringify(geometry)}`).toBeLessThanOrEqual(geometry.queueWidth);
    expect(geometry.trackCount, `split columns; measurement=${JSON.stringify(geometry)}`).toBe(viewport.split ? 2 : 1);
    if (viewport.split) expect(geometry.queueWidth, `split queue width; measurement=${JSON.stringify(geometry)}`).toBeGreaterThanOrEqual(640);
    expect(geometry.scrollbarWidth, `queue scroll affordance; measurement=${JSON.stringify(geometry)}`).not.toBe("none");

    if (desktopTable) await page.getByTestId("conversation-row-12").click();
    else await page.getByTestId("conversation-card-12").locator(".conversations-list__open").click();
    await expect(page.getByText("Necesito revisar mi conversación anterior.", { exact: true })).toBeVisible();
    const backToQueue = page.getByRole("button", { name: "Volver a conversaciones" });
    if (viewport.split) {
      await expect(backToQueue).toBeHidden();
      await expect(page.locator(".conversations-inbox__queue")).toBeVisible();
    } else {
      await expect(backToQueue).toBeVisible();
      await expect(page.locator(".conversations-inbox__queue")).toHaveCount(0);
    }
    await expect(page.getByText("La conversación quedó cerrada.", { exact: true })).toBeVisible();
    await expect.poll(() => requests.some(({ url }) => new URL(url).pathname === "/panel/api/conversations/12")).toBe(true);
    expect(requests.filter(({ method }) => ["POST", "PUT", "PATCH", "DELETE"].includes(method))).toEqual([]);
    await page.goBack();
    await expect(closedTab).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("conversation-card-12")).toContainText("Conversación cerrada antigua");

    await page.getByRole("tab", { name: "Todas" }).press("End");
    await expect(closedTab).toBeFocused();
    await expect(closedTab).toHaveCSS("outline-style", "solid");
    await page.keyboard.press("Enter");
    await expect(closedTab).toHaveAttribute("aria-selected", "true");
    expect(after.tabs).toHaveLength(5);
  });
}
