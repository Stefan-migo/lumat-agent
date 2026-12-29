// Capture the four missing mobile visual-evidence screenshots for the Configuración →
// Operación → Respaldos section (F2 S20 / stabilization S7).
//
// Reproducible and offline: it serves the locally built Storybook static bundle
// (`web/storybook-static`, synthetic mock fixtures only — no backend, no credentials,
// no network beyond 127.0.0.1) on an ephemeral local port, opens each story in a
// 539×923 viewport (same pane size as the existing `docs/evidence-f2/mobile-*.png`
// captures, below the project `40rem` mobile breakpoint) and screenshots it to
// `docs/evidence-f2/mobile-light-<state>.png`.
//
// Usage (from `web/`, after `npm run build-storybook` has produced `storybook-static/`):
//
//   node scripts/capture-backups-storybook-evidence.mjs
//
// Environment:
//   STORYBOOK_URL  optional already-serving Storybook origin (e.g. http://127.0.0.1:6006);
//                  when set, the script does not start its own static server.
//   BROWSER_CHANNEL optional Playwright channel (default: try "chrome", then bundled chromium).
import http from "node:http";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const VIEWPORT = { width: 539, height: 923 };

// Story ids are derived from the Storybook title `pages/Settings` plus the export
// name in `web/src/stories/pages/Settings.stories.tsx`
// (BackupsError → backups-error, BackupsHistory → backups-history, …).
const STORIES = [
  { state: "error", storyId: "pages-settings--backups-error" },
  // The history story is taller than the pane; scroll the history card into view so the
  // capture shows the table (same "scrolled" convention as `mobile-light-key-loss.png`).
  { state: "history", storyId: "pages-settings--backups-history", scrollTo: ".backups-panel__history" },
  { state: "rotation", storyId: "pages-settings--backups-rotation" },
  { state: "locked", storyId: "pages-settings--backups-locked" },
];

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".ttf": "font/ttf",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".ico": "image/x-icon",
  ".webmanifest": "application/manifest+json",
  ".map": "application/json",
};

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDir, "../..");
const staticRoot = path.resolve(scriptDir, "../storybook-static");
const outputDir = path.join(repoRoot, "docs/evidence-f2");

function startStaticServer(root) {
  const server = http.createServer(async (request, response) => {
    try {
      const pathname = decodeURIComponent(new URL(request.url, "http://127.0.0.1").pathname);
      const relative = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
      const filePath = path.resolve(root, relative);
      if (!filePath.startsWith(root + path.sep) && filePath !== root) {
        response.writeHead(403).end("forbidden");
        return;
      }
      const body = await readFile(filePath);
      response.writeHead(200, {
        "Content-Type": MIME[path.extname(filePath)] ?? "application/octet-stream",
      });
      response.end(body);
    } catch {
      response.writeHead(404).end("not found");
    }
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolve({ server, origin: `http://127.0.0.1:${port}` });
    });
  });
}

// Wait for fonts and for a layout that is stable across two animation frames instead of a
// fixed delay that can capture a half-updated layout (same rule as `capture-section.mjs`).
async function waitForStableLayout(page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    const nextFrame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));
    let previous = -1;
    for (let attempt = 0; attempt < 30; attempt += 1) {
      await nextFrame();
      await nextFrame();
      const current = document.body.scrollHeight;
      if (current === previous) return;
      previous = current;
    }
  });
}

async function launchBrowser() {
  const channel = process.env.BROWSER_CHANNEL;
  if (channel) {
    return { browser: await chromium.launch({ channel }), channel };
  }
  try {
    return { browser: await chromium.launch({ channel: "chrome" }), channel: "chrome" };
  } catch {
    return { browser: await chromium.launch(), channel: "bundled-chromium" };
  }
}

let serverHandle = null;
let browserHandle = null;
try {
  let origin = process.env.STORYBOOK_URL?.replace(/\/$/, "");
  if (!origin) {
    serverHandle = await startStaticServer(staticRoot);
    origin = serverHandle.origin;
  }
  const { browser, channel } = await launchBrowser();
  browserHandle = browser;
  const page = await browser.newPage({ viewport: VIEWPORT });
  console.log(`storybook origin: ${origin} (browser: ${channel}, viewport ${VIEWPORT.width}x${VIEWPORT.height})`);

  for (const { state, storyId, scrollTo } of STORIES) {
    const url = `${origin}/iframe.html?id=${storyId}&viewMode=story`;
    const response = await page.goto(url, { waitUntil: "networkidle" });
    if (!response?.ok()) {
      throw new Error(`${storyId}: navigation failed at ${url} (run "npm run build-storybook" first)`);
    }
    const panel = page.locator("#storybook-root .backups-panel").first();
    try {
      await panel.waitFor({ state: "visible", timeout: 15000 });
    } catch {
      throw new Error(`${storyId}: expected Backups panel did not render at ${url}`);
    }
    await waitForStableLayout(page);
    if (scrollTo) {
      await page.locator(scrollTo).first().evaluate((element) =>
        element.scrollIntoView({ block: "start" }),
      );
      await waitForStableLayout(page);
    }
    const metrics = await page.evaluate(() => ({
      scrollHeight: document.documentElement.scrollHeight,
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
      scrollY: Math.round(window.scrollY),
    }));
    const filePath = path.join(outputDir, `mobile-light-${state}.png`);
    // Viewport-only screenshot (539×923), matching the existing mobile captures in
    // docs/evidence-f2/. Content taller than the pane is reported below.
    await page.screenshot({ path: filePath, fullPage: false });
    console.log(
      `${state}: ${storyId} → ${path.relative(repoRoot, filePath)} ` +
        `(page ${metrics.scrollWidth}x${metrics.scrollHeight}, clientWidth ${metrics.clientWidth}, scrollY ${metrics.scrollY})`,
    );
  }
} catch (error) {
  console.error(`Storybook evidence capture failed: ${error.message}`);
  process.exitCode = 1;
} finally {
  await browserHandle?.close();
  await new Promise((resolve) => (serverHandle ? serverHandle.server.close(resolve) : resolve()));
}
