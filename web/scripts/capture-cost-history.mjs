// Reproducible visual evidence for ISSUES-F4 (Configuración -> Costos).
//
// It resolves every story id from the built Storybook index (never from a
// guessed slug), asserts that the expected component and functional state are
// actually rendered, rejects Storybook error pages and console/render errors,
// and only then writes the PNG. Any failed check aborts with exit code 1, so
// invalid evidence can never be produced silently.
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

const SECTION_STORY_ID = "pages-settings--costs";

async function assertIntegratedSection(page, label) {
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
  const text = await page.locator(".settings-costs").innerText();
  if (!text.includes("Histórico de gasto")) fail(`${label}: history card title missing`);
  if (!text.includes("Gasto actual")) fail(`${label}: existing Gasto actual card missing`);
  if (!text.includes("Límites de gasto")) fail(`${label}: existing limits card missing`);
  if (!text.includes("Precio Meta")) fail(`${label}: existing Meta price card missing`);
  if (!text.includes("Total estimado")) fail(`${label}: history breakdown missing`);
  if (text.includes("No pudimos cargar el histórico de gasto")) fail(`${label}: history card rendered its error state`);
  if (text.includes("Sin consumo registrado")) fail(`${label}: history card rendered the empty state`);
}

/** Capture the page at the viewport width; mobile clips to 390 px so the PNG
 *  reflects what the user actually sees, and records any horizontal overflow. */
async function capture(page, viewport, file) {
  const metrics = await page.evaluate(() => ({
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    scrollHeight: document.documentElement.scrollHeight,
  }));
  if (metrics.scrollWidth > metrics.clientWidth) {
    console.warn(
      `  WARN ${path.basename(file)}: horizontal overflow ${metrics.scrollWidth}px > ${metrics.clientWidth}px viewport`,
    );
  }
  // Grow the viewport vertically only: the PNG keeps the exact viewport width,
  // so a horizontal-overflow defect never leaks into the evidence as a wide strip.
  await page.setViewportSize({
    width: viewport.width,
    height: Math.max(metrics.scrollHeight, viewport.height),
  });
  await page.screenshot({ path: file });
  return metrics;
}

async function main() {
  await mkdir(OUT_DIR, { recursive: true });
  const { server, index } = await startStaticServer();
  const browser = await chromium.launch();
  const written = [];
  try {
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
        consoleErrors.length = 0;
        await page.goto(
          `http://127.0.0.1:${STORYBOOK_PORT}/iframe.html?id=${encodeURIComponent(entry.id)}&viewMode=story`,
          { waitUntil: "networkidle" },
        );
        await page.waitForSelector(".cost-history", { timeout: 15000 }).catch(() => {
          fail(`${label}: component root .cost-history was not rendered`);
        });
        await state.assert(page, label);
        await assertNoRenderErrors(page, label, consoleErrors);
        const file = path.join(OUT_DIR, `cost-history-${state.key}-${viewportName}.png`);
        await capture(page, viewport, file);
        written.push(file);
      }

      const sectionEntry = resolveStoryId(index, SECTION_STORY_ID);
      const sectionLabel = `settings-costs/${viewportName}`;
      consoleErrors.length = 0;
      await page.goto(
        `http://127.0.0.1:${STORYBOOK_PORT}/iframe.html?id=${encodeURIComponent(sectionEntry.id)}&viewMode=story`,
        { waitUntil: "networkidle" },
      );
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
