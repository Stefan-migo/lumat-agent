// Reproducible visual evidence for ISSUES-F4 (Configuración -> Costos).
//
// It resolves every story id from the built Storybook index (never from a
// guessed slug), asserts that the expected component and functional state are
// actually rendered, rejects Storybook error pages, console/render errors and
// any horizontal overflow, and only then writes the PNG. Any failed check
// aborts with exit code 1, so invalid evidence can never be produced silently.
//
// Usage (from web/):  node scripts/capture-cost-history.mjs
// Requires:           npm run build-storybook   (writes storybook-static/)

import { createServer } from "node:http";
import { mkdir, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const WEB_ROOT = path.resolve(fileURLToPath(new URL("..", import.meta.url)));
const STATIC_DIR = path.join(WEB_ROOT, "storybook-static");
const OUT_DIR = path.resolve(WEB_ROOT, "..", "odd", "analysis", "f4");
const STORYBOOK_PORT = Number(process.env.STORYBOOK_CAPTURE_PORT ?? 6018);

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ico": "image/x-icon",
  ".map": "application/json",
};

const VIEWPORTS = {
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
};
/** Widths where the page must never scroll horizontally. */
const OVERFLOW_CHECK_WIDTHS = [320, 375, 390, 768, 1280];

/** Storybook error page markers (story missing, render crash, docs error). */
const STORYBOOK_ERROR_SELECTORS = [
  "#error-message",
  ".sb-errordisplay",
  "[data-testid='storybook-error']",
  ".sb-show-errordisplay",
];
const STORYBOOK_ERROR_TEXT = [
  "Couldn't find story",
  "No story matched",
  "Storybook failed to render",
  "Cannot read properties of undefined",
];

function fail(message) {
  throw new Error(message);
}

async function startStaticServer() {
  const index = await readFile(path.join(STATIC_DIR, "index.json"), "utf8").catch(() => {
    fail(`storybook-static/index.json is missing. Run "npm run build-storybook" in web/ first.`);
  });
  const server = createServer(async (req, res) => {
    try {
      const url = new URL(req.url, "http://127.0.0.1");
      let filePath = path.join(STATIC_DIR, decodeURIComponent(url.pathname));
      if (url.pathname === "/") filePath = path.join(STATIC_DIR, "index.html");
      const body = await readFile(filePath);
      res.writeHead(200, { "Content-Type": MIME[path.extname(filePath)] ?? "application/octet-stream" });
      res.end(body);
    } catch {
      res.writeHead(404);
      res.end("not found");
    }
  });
  await new Promise((resolve) => server.listen(STORYBOOK_PORT, "127.0.0.1", resolve));
  return { server, index: JSON.parse(index) };
}

function resolveStoryId(index, id) {
  const entry = index.entries?.[id];
  if (!entry) fail(`story "${id}" is not registered in storybook-static/index.json`);
  if (entry.type !== "story") fail(`"${id}" is registered as "${entry.type}", not as a story`);
  return entry;
}

async function assertNoStorybookError(page, label) {
  for (const selector of STORYBOOK_ERROR_SELECTORS) {
    // Storybook keeps an empty #error-message container in every page, so only
    // a visible, non-empty error element proves a real error page.
    const locator = page.locator(selector).first();
    if (!(await locator.count())) continue;
    if (!(await locator.isVisible().catch(() => false))) continue;
    const message = ((await locator.innerText().catch(() => "")) ?? "").trim();
    if (message) fail(`${label}: Storybook rendered an error page (${selector}): ${message.slice(0, 200)}`);
  }
  const text = (await page.locator("body").innerText().catch(() => "")) ?? "";
  for (const marker of STORYBOOK_ERROR_TEXT) {
    if (text.includes(marker)) fail(`${label}: Storybook error text detected: "${marker}"`);
  }
}

async function assertNoRenderErrors(page, label, consoleErrors) {
  if (consoleErrors.length) fail(`${label}: console/render errors: ${consoleErrors.slice(0, 3).join(" | ")}`);
  await assertNoStorybookError(page, label);
}

/** Horizontal overflow is a failure: the page must fit its viewport. */
async function assertNoHorizontalOverflow(page, label) {
  const metrics = await page.evaluate(() => ({
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    scrollHeight: document.documentElement.scrollHeight,
  }));
  if (metrics.scrollWidth > metrics.clientWidth) {
    fail(`${label}: horizontal overflow ${metrics.scrollWidth}px > ${metrics.clientWidth}px viewport`);
  }
  return metrics;
}

const goToStory = (page, entry) =>
  page.goto(
    `http://127.0.0.1:${STORYBOOK_PORT}/iframe.html?id=${encodeURIComponent(entry.id)}&viewMode=story`,
    { waitUntil: "networkidle" },
  );

/** Per-state functional assertions: the component must show the requested state. */
const CARD_STATES = [
  {
    key: "data",
    storyId: "domain-costhistorycard--data",
    async assert(page, label) {
      await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
      await page.waitForSelector(".cost-history__breakdown", { timeout: 5000 });
      await page.waitForSelector(".cost-history__summary", { timeout: 5000 });
      if (await page.locator(".empty-state").count()) fail(`${label}: data story rendered the empty state`);
      if (await page.locator(".skeleton").count()) fail(`${label}: data story still shows skeletons`);
      const text = await page.locator(".cost-history").innerText();
      if (!text.includes("Gasto estimado del periodo")) fail(`${label}: summary metric missing`);
      if (!text.includes("Total estimado")) fail(`${label}: breakdown total missing`);
      // A full month: 30 daily bars, not a three-bar sample.
      const bars = await page.locator(".cost-history__bar-column").count();
      if (bars !== 30) fail(`${label}: expected 30 daily bars for the month, got ${bars}`);
    },
  },
  {
    key: "week",
    storyId: "domain-costhistorycard--week",
    async prepare(page, label) {
      await page.getByRole("button", { name: "Semana" }).click();
      await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
    },
    async assert(page, label) {
      await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
      const bars = await page.locator(".cost-history__bar-column").count();
      if (bars !== 7) fail(`${label}: expected 7 daily bars for the week, got ${bars}`);
      const text = await page.locator(".cost-history__summary").innerText();
      if (!text.includes("Del 24 dic 2026 al 30 dic 2026")) fail(`${label}: week range context missing`);
    },
  },
  {
    key: "year",
    storyId: "domain-costhistorycard--year",
    async prepare(page, label) {
      await page.getByRole("button", { name: "Año" }).click();
      await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
    },
    async assert(page, label) {
      await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
      const bars = await page.locator(".cost-history__bar-column").count();
      if (bars !== 12) fail(`${label}: expected 12 monthly bars for the year, got ${bars}`);
      const text = await page.locator(".cost-history__summary").innerText();
      if (!text.includes("Del 1 ene 2026 al 30 dic 2026")) fail(`${label}: year range context missing`);
      // The year window and the accumulated total cover the same span
      // (2026-01-01..2026-12-30), so both figures must be equal.
      const hero = (await page.locator(".cost-history__hero-value").innerText()).trim();
      const accumulated = (
        await page
          .locator(".cost-history__secondary-item")
          .nth(1)
          .locator(".cost-history__secondary-value")
          .innerText()
      ).trim();
      if (hero !== "USD 179.4500") fail(`${label}: expected the year period total USD 179.4500, got ${hero}`);
      if (accumulated !== hero) {
        fail(`${label}: accumulated ${accumulated} does not match the period total ${hero}`);
      }
    },
  },
  {
    key: "empty",
    storyId: "domain-costhistorycard--empty",
    async assert(page, label) {
      await page.waitForSelector(".cost-history .empty-state", { timeout: 15000 });
      const text = await page.locator(".cost-history").innerText();
      if (!text.includes("Sin consumo registrado")) fail(`${label}: empty state copy missing`);
      if (await page.locator(".cost-history__chart").count()) fail(`${label}: empty story rendered a chart`);
    },
  },
  {
    key: "partial-coverage",
    storyId: "domain-costhistorycard--partial-coverage",
    async assert(page, label) {
      await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
      const text = await page.locator(".cost-history").innerText();
      if (!text.includes("Cobertura parcial")) fail(`${label}: partial coverage badge missing`);
      if (!text.includes("Cobertura parcial:")) fail(`${label}: partial coverage note missing`);
      if (!text.includes("sin tarifa conocida")) fail(`${label}: unknown-rate note missing`);
    },
  },
  {
    key: "error",
    storyId: "domain-costhistorycard--error",
    async assert(page, label) {
      await page.waitForSelector(".cost-history .dashboard-state", { timeout: 15000 });
      const text = await page.locator(".cost-history").innerText();
      if (!text.includes("No pudimos cargar el histórico de gasto")) fail(`${label}: error title missing`);
      if (!(await page.getByRole("button", { name: "Reintentar" }).count())) fail(`${label}: retry action missing`);
      if (await page.locator(".cost-history__chart").count()) fail(`${label}: error story rendered a chart`);
    },
  },
  {
    key: "loading",
    storyId: "domain-costhistorycard--loading",
    async assert(page, label) {
      await page.waitForSelector(".cost-history .skeleton", { timeout: 15000 });
      if (await page.locator(".cost-history__chart").count()) fail(`${label}: loading story rendered a chart`);
      const text = await page.locator(".cost-history").innerText();
      if (!text.includes("Cargando histórico de gasto")) fail(`${label}: loading status text missing`);
    },
  },
];

const METHOD_OPEN = {
  key: "method-open",
  storyId: "domain-costhistorycard--data",
  async prepare(page, label) {
    await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
    const summary = page.locator(".cost-history__method > summary");
    if (!(await summary.count())) fail(`${label}: disclosure summary missing`);
    if (!((await summary.innerText()) ?? "").includes("Cómo calculamos estos costos")) {
      fail(`${label}: disclosure title is not "Cómo calculamos estos costos"`);
    }
    await summary.click();
    const open = await page.locator(".cost-history__method").evaluate((el) => el.hasAttribute("open"));
    if (!open) fail(`${label}: disclosure did not open`);
    const text = await page.locator(".cost-history__method").innerText();
    if (!text.includes("zona horaria del negocio")) fail(`${label}: method notes not rendered`);
    if (!text.includes("consumo externo a Lumat")) fail(`${label}: external-usage note not rendered`);
  },
};

const SECTION_STORY_ID = "pages-settings--costs";

async function openCostsSection(page, label) {
  // Desktop uses the group tab rail; mobile replaces it with the group Menu
  // selector (DESIGN_SYSTEM.md: mobile keeps the two Menu selectors).
  const groupTab = page.getByRole("tab", { name: "Costos" }).first();
  const tabVisible = (await groupTab.count()) && (await groupTab.isVisible().catch(() => false));
  if (tabVisible) {
    await groupTab.click();
  } else {
    const groupMenu = page.getByRole("button", { name: "Grupo de configuración" }).first();
    if (!(await groupMenu.count())) fail(`${label}: group selector not found (neither rail tab nor mobile menu)`);
    await groupMenu.click();
    await page.getByRole("menuitem", { name: "Costos" }).click();
  }
  await page.waitForSelector(".settings-costs .cost-history", { timeout: 15000 });
  await page.waitForSelector(".settings-costs .cost-history__chart", { timeout: 15000 });
}

async function assertIntegratedSection(page, label) {
  const text = await page.locator(".settings-costs").innerText();
  if (!text.includes("Histórico de gasto")) fail(`${label}: history card title missing`);
  if (!text.includes("Gasto actual")) fail(`${label}: existing Gasto actual card missing`);
  if (!text.includes("Límites de gasto")) fail(`${label}: existing limits card missing`);
  if (!text.includes("Precio Meta")) fail(`${label}: existing Meta price card missing`);
  if (!text.includes("Total estimado")) fail(`${label}: history breakdown missing`);
  if (text.includes("No pudimos cargar el histórico de gasto")) fail(`${label}: history card rendered its error state`);
  if (text.includes("Sin consumo registrado")) fail(`${label}: history card rendered the empty state`);
}

/** Capture the page at the viewport width, full height, never wider than the viewport. */
async function capture(page, viewport, file) {
  const metrics = await assertNoHorizontalOverflow(page, path.basename(file));
  await page.setViewportSize({
    width: viewport.width,
    height: Math.max(metrics.scrollHeight ?? 0, viewport.height),
  });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.mouse.move(0, 0);
  await page.screenshot({ path: file });
}

async function checkOverflowWidths(browser, index) {
  const cardEntry = resolveStoryId(index, CARD_STATES[0].storyId);
  const sectionEntry = resolveStoryId(index, SECTION_STORY_ID);
  for (const width of OVERFLOW_CHECK_WIDTHS) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 1 });
    const page = await context.newPage();
    console.log(`overflow check width ${width}`);
    await goToStory(page, cardEntry);
    await page.waitForSelector(".cost-history__chart", { timeout: 15000 });
    await assertNoHorizontalOverflow(page, `card@${width}`);
    await goToStory(page, sectionEntry);
    await openCostsSection(page, `section@${width}`);
    await assertNoHorizontalOverflow(page, `section@${width}`);
    await context.close();
  }
}

async function main() {
  await mkdir(OUT_DIR, { recursive: true });
  const { server, index } = await startStaticServer();
  const browser = await chromium.launch();
  const written = [];
  try {
    await checkOverflowWidths(browser, index);
    for (const [viewportName, viewport] of Object.entries(VIEWPORTS)) {
      const context = await browser.newContext({ viewport, deviceScaleFactor: 1 });
      const page = await context.newPage();
      const consoleErrors = [];
      page.on("console", (message) => {
        if (message.type() === "error") consoleErrors.push(message.text());
      });
      page.on("pageerror", (error) => consoleErrors.push(String(error)));

      for (const state of CARD_STATES) {
        const entry = resolveStoryId(index, state.storyId);
        const label = `${state.key}/${viewportName}`;
        console.log(`checking ${label}`);
        consoleErrors.length = 0;
        await goToStory(page, entry);
        await page.waitForSelector(".cost-history", { timeout: 15000 }).catch(() => {
          fail(`${label}: component root .cost-history was not rendered`);
        });
        if (state.prepare) await state.prepare(page, label);
        await state.assert(page, label);
        await assertNoRenderErrors(page, label, consoleErrors);
        const file = path.join(OUT_DIR, `cost-history-${state.key}-${viewportName}.png`);
        await capture(page, viewport, file);
        written.push(file);
      }

      const methodEntry = resolveStoryId(index, METHOD_OPEN.storyId);
      const methodLabel = `${METHOD_OPEN.key}/${viewportName}`;
      console.log(`checking ${methodLabel}`);
      consoleErrors.length = 0;
      await goToStory(page, methodEntry);
      await METHOD_OPEN.prepare(page, methodLabel);
      await assertNoRenderErrors(page, methodLabel, consoleErrors);
      const methodFile = path.join(OUT_DIR, `cost-history-${METHOD_OPEN.key}-${viewportName}.png`);
      await capture(page, viewport, methodFile);
      written.push(methodFile);

      const sectionEntry = resolveStoryId(index, SECTION_STORY_ID);
      const sectionLabel = `settings-costs/${viewportName}`;
      console.log(`checking ${sectionLabel}`);
      consoleErrors.length = 0;
      await goToStory(page, sectionEntry);
      await openCostsSection(page, sectionLabel);
      await assertIntegratedSection(page, sectionLabel);
      await assertNoRenderErrors(page, sectionLabel, consoleErrors);
      const sectionFile = path.join(OUT_DIR, `settings-costs-${viewportName}.png`);
      await capture(page, viewport, sectionFile);
      written.push(sectionFile);
      await context.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  console.log(`captured ${written.length} verified screenshots into ${OUT_DIR}`);
  for (const file of written) console.log(`  ${path.basename(file)}`);
}

main().catch((error) => {
  console.error(`CAPTURE FAILED: ${error.message}`);
  process.exit(1);
});
