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

function conversation(id: number, state: string, name: string, replyWindowOpen = false) {
  return {
    id, customer_id: id, wa_phone: `+569000000${id}`, state, responsible_id: null, version: 1,
    summary: `Historial de ${name}`, latest_inbound_at: "2026-01-02T12:00:00Z", reply_window_open: replyWindowOpen,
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
        : [conversation(3, "bot", "Conversación abierta"), conversation(2, "human", "Conversación en atención humana", true)];
      body = { items, total: state === "closed" ? 11 : 2, offset, limit: 10, counts: { all: 2, human: 1, emergency: 0, case: 0, closed: 11 } };
    } else if (/^\/panel\/api\/conversations\/\d+$/.test(url.pathname)) {
      const id = Number(url.pathname.split("/").at(-1));
      // The thread below 80rem is measured on a human conversation whose reply window is open: that
      // is the only shape that renders the composer this spec measures (S10).
      // 3 is the queue's takeable (`bot`) row, and its 20-character customer name is the S9b acceptance:
      // the header renders it in full at 1440 instead of truncating it.
      body = {
        conversation: id === 2
          ? conversation(2, "human", "Conversación en atención humana", true)
          : id === 3
            ? conversation(3, "bot", "María José Rodríguez")
            : conversation(id, "closed", "Conversación cerrada antigua"),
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

    // ODD conversaciones-tabla-escritorio S8/S9/S10 (T9). One measurement pass over the open thread:
    // the queue is pinned to its 40rem table minimum, the header is a single band, and the composer is
    // one row of icon-only controls.
    await page.goto("conversations/2");
    await expect(page.locator(".conversation-thread__header")).toBeVisible();
    await expect(page.locator(".ai-agent-grammar__composer-row")).toBeVisible();
    const threadGeometry = await page.evaluate(() => {
      const round = (value: number) => Math.round(value * 10) / 10;
      const box = (element: Element | null) => (element ? { width: round(element.getBoundingClientRect().width), height: round(element.getBoundingClientRect().height) } : null);
      const header = document.querySelector(".conversation-thread__header") as HTMLElement | null;
      const composer = document.querySelector(".ai-agent-grammar__composer-row") as HTMLElement | null;
      const composerControls = composer
        ? [composer.querySelector(".ai-agent-grammar__composer-field"), ...composer.querySelectorAll(".conversation-thread__media-tools .btn"), composer.querySelector(":scope > .btn")]
          .filter((control): control is HTMLElement => control instanceof HTMLElement)
        : [];
      return {
        queue: box(document.querySelector(".conversations-inbox__queue")),
        thread: box(document.querySelector(".conversations-inbox__thread")),
        header: box(header),
        /* Only the children the band actually lays out: the tier hides the leading avatar in the
           narrowest split pane, and a `display: none` child still reports offsetTop 0. */
        headerChildTops: header ? [...header.children].filter((child) => (child as HTMLElement).offsetParent !== null).map((child) => (child as HTMLElement).offsetTop) : [],
        headerMenus: header ? header.querySelectorAll(".menu__trigger").length : 0,
        headerMenuLabel: header?.querySelector(".menu__trigger")?.getAttribute("aria-label") ?? null,
        composer: box(composer),
        composerControlTops: composerControls.map((control) => control.offsetTop),
        composerControlLabels: composerControls.map((control) => control.getAttribute("aria-label")),
        composerControlText: composerControls.map((control) => control.textContent?.trim() ?? ""),
      };
    });
    console.log(`${viewport.name} thread geometry: ${JSON.stringify(threadGeometry)}`);
    // S9: one overflow menu in the header at every tier.
    expect(threadGeometry.headerMenus, `header overflow menus; measurement=${JSON.stringify(threadGeometry)}`).toBe(1);
    expect(threadGeometry.headerMenuLabel, `header menu label; measurement=${JSON.stringify(threadGeometry)}`).toBe("Acciones de la conversación");
    // S10: field plus the three icon-only controls on one row, and no visible text label.
    // The field carries no label of its own; the three controls keep their accessible names.
    expect(threadGeometry.composerControlLabels, `composer controls; measurement=${JSON.stringify(threadGeometry)}`).toEqual([null, "Adjuntar archivo", "Grabar audio", "Enviar respuesta"]);
    // The field's own label is visually hidden; the three controls carry no text at all.
    expect(threadGeometry.composerControlText.slice(1), `composer visible labels; measurement=${JSON.stringify(threadGeometry)}`).toEqual(["", "", ""]);
    expect(new Set(threadGeometry.composerControlTops).size, `composer one row; measurement=${JSON.stringify(threadGeometry)}`).toBe(1);
    if (viewport.split) {
      // S8: the queue column is exactly 40rem and the thread takes everything else.
      expect(threadGeometry.queue?.width, `split queue width; measurement=${JSON.stringify(threadGeometry)}`).toBe(640);
      if (viewport.width === 1440) expect(threadGeometry.thread?.width, `split thread width; measurement=${JSON.stringify(threadGeometry)}`).toBeGreaterThanOrEqual(480);
      // S9: one header row, nothing wrapping, at most 56px tall.
      expect(threadGeometry.header?.height, `header height; measurement=${JSON.stringify(threadGeometry)}`).toBeLessThanOrEqual(56);
      expect(new Set(threadGeometry.headerChildTops).size, `header one row; measurement=${JSON.stringify(threadGeometry)}`).toBe(1);
    }
  });
}

// ODD conversaciones-tabla-escritorio S11/S9b (T10). The measurement above runs on `Cerradas`, where no
// row is takeable and the `Acciones` cell is therefore empty — the widest queue state hides the defect.
// This pass measures the `Todas` tab, whose `bot` row carries the labelled action, and then the thread
// header of that same conversation.
for (const viewport of viewports.filter((candidate) => candidate.width > 640)) {
  test(`${viewport.name}: the takeable queue rows fit the 40rem card and the thread header keeps the customer name`, async ({ page }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await stubBackend(page);
    await page.goto("conversations");
    await expect(page.locator(".table-card__desktop")).toBeVisible();
    await expect(page.getByTestId("conversation-row-3")).toBeVisible();

    const fit = await page.evaluate(() => {
      const card = document.querySelector(".conversations-list__card") as HTMLElement;
      const queue = document.querySelector(".conversations-inbox__queue") as HTMLElement;
      const style = getComputedStyle(card);
      const rect = card.getBoundingClientRect();
      const contentLeft = rect.left + parseFloat(style.paddingLeft) + parseFloat(style.borderLeftWidth);
      const contentRight = rect.right - parseFloat(style.paddingRight) - parseFloat(style.borderRightWidth);
      const outside = [...card.querySelectorAll("*")]
        .filter((element) => {
          const box = element.getBoundingClientRect();
          return (box.width > 0 || box.height > 0) && (box.right > contentRight + 0.5 || box.left < contentLeft - 0.5);
        })
        .map((element) => ({
          tag: element.tagName,
          className: String(element.className).slice(0, 60),
          left: Math.round(element.getBoundingClientRect().left - contentLeft),
          right: Math.round(element.getBoundingClientRect().right - contentRight),
        }));
      const take = card.querySelector(".table-card__desktop .conversations-list__actions .btn") as HTMLElement | null;
      const label = take?.querySelector(".conversations-list__action-label") as HTMLElement | null;
      const table = card.querySelector(".table-card__desktop .table") as HTMLElement | null;
      return {
        queueClientWidth: queue.clientWidth,
        queueScrollWidth: queue.scrollWidth,
        cardContentLeft: Math.round(contentLeft),
        cardContentRight: Math.round(contentRight),
        cardWidth: Math.round(rect.width),
        outside,
        tableLayout: table ? getComputedStyle(table).tableLayout : null,
        tableWidth: table ? Math.round(table.getBoundingClientRect().width) : null,
        rowAction: take ? {
          width: Math.round(take.getBoundingClientRect().width),
          height: Math.round(take.getBoundingClientRect().height),
          label: take.getAttribute("aria-label"),
          title: take.getAttribute("title"),
          labelWidth: label ? Math.round(label.getBoundingClientRect().width) : null,
        } : null,
      };
    });
    console.log(`${viewport.name} queue fit: ${JSON.stringify(fit)}`);

    // S11: the queue does not scroll horizontally, and nothing inside the card runs past its content box.
    expect(fit.queueScrollWidth, `queue horizontal overflow; measurement=${JSON.stringify(fit)}`).toBe(fit.queueClientWidth);
    expect(fit.outside, `clipped content inside the card; measurement=${JSON.stringify(fit)}`).toEqual([]);
    expect(fit.tableWidth!, `table wider than the card; measurement=${JSON.stringify(fit)}`).toBeLessThanOrEqual(fit.cardContentRight - fit.cardContentLeft);
    // S11: the row action keeps its name at every width; the 40rem card shows its icon at a 44px target
    // and the wider card shows the label, never a clipped `Tomar…`.
    expect(fit.rowAction?.label, `row action name; measurement=${JSON.stringify(fit)}`).toBe("Tomar conversación");
    expect(fit.rowAction?.title, `row action tooltip; measurement=${JSON.stringify(fit)}`).toBe("Tomar conversación");
    if (fit.tableLayout === "fixed") {
      expect(fit.rowAction?.labelWidth, `icon-only row action; measurement=${JSON.stringify(fit)}`).toBe(0);
      expect(fit.rowAction?.width, `row action target width; measurement=${JSON.stringify(fit)}`).toBe(44);
      expect(fit.rowAction?.height, `row action target height; measurement=${JSON.stringify(fit)}`).toBe(44);
    } else {
      expect(fit.rowAction?.labelWidth!, `labelled row action; measurement=${JSON.stringify(fit)}`).toBeGreaterThan(0);
    }

    if (!viewport.split) return;

    // S9b: inside the header the name wins. The phone/id line steps out and the state chip shortens to
    // its compact label, so a 20-character customer name still renders in full at 1440.
    await page.getByTestId("conversation-row-3").click();
    await expect(page.locator(".conversation-thread__header")).toBeVisible();
    const header = await page.evaluate(() => {
      const round = (value: number) => Math.round(value * 10) / 10;
      const band = document.querySelector(".conversation-thread__header") as HTMLElement;
      const name = band.querySelector("h1") as HTMLElement;
      const meta = band.querySelector(".conversation-thread__header-meta") as HTMLElement | null;
      const chip = band.querySelector(".conversation-thread__state") as HTMLElement;
      const visible = (wrapper: Element | null | undefined) => {
        const badge = wrapper?.querySelector(".badge");
        return badge ? badge.getBoundingClientRect().width > 0 : false;
      };
      const chips = [...band.querySelectorAll(".conversation-thread__state .badge")].map((badge) => ({
        text: badge.textContent?.trim() ?? "",
        width: round(badge.getBoundingClientRect().width),
      }));
      return {
        height: round(band.getBoundingClientRect().height),
        rows: new Set([...band.children].filter((child) => (child as HTMLElement).offsetParent !== null).map((child) => (child as HTMLElement).offsetTop)).size,
        name: name.textContent,
        nameTitle: name.getAttribute("title"),
        nameTruncated: name.scrollWidth > name.clientWidth + 0.5,
        nameWidth: round(name.getBoundingClientRect().width),
        metaVisible: meta ? meta.getBoundingClientRect().width > 0 : false,
        fullChipVisible: visible(chip.querySelector(".conversation-thread__state-long")),
        compactChipVisible: visible(chip.querySelector(".conversation-thread__state-short")),
        chipLabel: chip.getAttribute("aria-label"),
        chips,
      };
    });
    console.log(`${viewport.name} header name priority: ${JSON.stringify(header)}`);

    expect(header.name, `header name; measurement=${JSON.stringify(header)}`).toBe("María José Rodríguez");
    expect(header.nameTitle, `header name title; measurement=${JSON.stringify(header)}`).toBe("María José Rodríguez");
    expect(header.chipLabel, `header chip name; measurement=${JSON.stringify(header)}`).toBe("Agente atendiendo");
    // Nothing wraps and the band keeps the 56px ceiling the one-line header already promised.
    expect(header.height, `header height; measurement=${JSON.stringify(header)}`).toBeLessThanOrEqual(56);
    expect(header.rows, `header one row; measurement=${JSON.stringify(header)}`).toBe(1);
    if (viewport.width === 1440) {
      // The 20-character name renders in full: the phone line stepped out and the chip is the compact one.
      expect(header.nameTruncated, `truncated name; measurement=${JSON.stringify(header)}`).toBe(false);
      expect(header.metaVisible, `phone line still in the header; measurement=${JSON.stringify(header)}`).toBe(false);
      expect(header.compactChipVisible, `compact chip missing; measurement=${JSON.stringify(header)}`).toBe(true);
      expect(header.chips.some((chip) => chip.text === "Agente"), `compact chip label; measurement=${JSON.stringify(header)}`).toBe(true);
    }
  });
}
