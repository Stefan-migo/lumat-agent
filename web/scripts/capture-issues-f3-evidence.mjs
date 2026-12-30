// Capture desktop/mobile visual evidence for ISSUES-F3 (pending emergency gate and
// the post-acknowledgement state) from the locally built Storybook static bundle.
//
// Reproducible and offline: serves `web/storybook-static` on an ephemeral local port,
// opens each story in iframe.html, verifies the expected surface actually rendered
// (never captures a 404 or Storybook error page) and screenshots it into
// `docs/evidence-issues-f3/`.
//
// Usage (from `web/`):
//   npm run build-storybook && node scripts/capture-issues-f3-evidence.mjs
import http from "node:http";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDir, "../..");
const staticRoot = path.resolve(scriptDir, "../storybook-static");
const outputDir = path.join(repoRoot, "docs/evidence-issues-f3");

const CAPTURES = [
  { file: "gate-desktop.png", storyId: "pages-conversationthread--emergency-gate-desktop", viewport: { width: 1280, height: 900 }, expect: "dialog[open] .emergency-gate__facts" },
  { file: "gate-mobile.png", storyId: "pages-conversationthread--emergency-gate-mobile", viewport: { width: 390, height: 844 }, expect: "dialog[open] .emergency-gate__facts" },
  { file: "acknowledged-desktop.png", storyId: "pages-conversationthread--acknowledged-desktop", viewport: { width: 1280, height: 900 }, clicks: [{ role: "button", name: "Acciones de la conversación" }, { role: "menuitem", name: "Detalles del cliente" }], expect: "text=Emergencia reconocida por" },
  { file: "acknowledged-mobile.png", storyId: "pages-conversationthread--acknowledged-mobile", viewport: { width: 390, height: 844 }, clicks: [{ role: "button", name: "Acciones de la conversación" }, { role: "menuitem", name: "Información del chat" }], expect: "text=Emergencia reconocida por" },
];

const MIME = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".ico": "image/x-icon", ".map": "application/json" };

function startStaticServer(root) {
  const server = http.createServer(async (request, response) => {
    try {
      const pathname = decodeURIComponent(new URL(request.url, "http://127.0.0.1").pathname);
      const relative = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
      const filePath = path.resolve(root, relative);
      if (!filePath.startsWith(root + path.sep) && filePath !== root) { response.writeHead(403).end("forbidden"); return; }
      const body = await readFile(filePath);
      response.writeHead(200, { "Content-Type": MIME[path.extname(filePath)] ?? "application/octet-stream" });
      response.end(body);
    } catch { response.writeHead(404).end("not found"); }
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve({ server, origin: `http://127.0.0.1:${server.address().port}` }));
  });
}

async function launchBrowser() {
  const channel = process.env.BROWSER_CHANNEL;
  if (channel) return chromium.launch({ channel });
  try { return await chromium.launch({ channel: "chrome" }); } catch { return chromium.launch(); }
}

async function waitForStableLayout(page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    const nextFrame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));
    let previous = -1;
    for (let attempt = 0; attempt < 30; attempt += 1) {
      await nextFrame(); await nextFrame();
      const current = document.body.scrollHeight;
      if (current === previous) return;
      previous = current;
    }
  });
}

let serverHandle = null;
let browserHandle = null;
try {
  serverHandle = await startStaticServer(staticRoot);
  const browser = await launchBrowser();
  browserHandle = browser;
  for (const capture of CAPTURES) {
    const page = await browser.newPage({ viewport: capture.viewport });
    const url = `${serverHandle.origin}/iframe.html?id=${capture.storyId}&viewMode=story`;
    const response = await page.goto(url, { waitUntil: "networkidle" });
    if (!response?.ok()) throw new Error(`${capture.storyId}: navigation failed at ${url} (run "npm run build-storybook" first)`);
    for (const click of capture.clicks ?? []) {
      await page.getByRole(click.role, { name: click.name }).first().click();
    }
    try {
      await page.locator(capture.expect).first().waitFor({ state: "visible", timeout: 15000 });
    } catch {
      throw new Error(`${capture.storyId}: expected surface (${capture.expect}) did not render at ${url}`);
    }
    await waitForStableLayout(page);
    const filePath = path.join(outputDir, capture.file);
    await page.screenshot({ path: filePath, fullPage: false });
    console.log(`${capture.storyId} → ${path.relative(repoRoot, filePath)} (${capture.viewport.width}x${capture.viewport.height})`);
    await page.close();
  }
} catch (error) {
  console.error(`ISSUES-F3 evidence capture failed: ${error.message}`);
  process.exitCode = 1;
} finally {
  await browserHandle?.close();
  await new Promise((resolve) => (serverHandle ? serverHandle.server.close(resolve) : resolve()));
}
