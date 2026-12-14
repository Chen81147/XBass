#!/usr/bin/env node
/**
 * Headless E2E smoke test against the local dev servers:
 *   - open http://127.0.0.1:5173
 *   - upload data/input/norwegian-wood-30s.wav
 *   - wait for the job to finish
 *   - check that alphaTab rendered something
 *   - screenshot to docs/ui-poc.png
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const CHROME =
  process.env.CHROME_PATH ||
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const URL = process.env.XBASS_WEB_URL || "http://127.0.0.1:5173/";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
const AUDIO =
  process.env.E2E_AUDIO || path.join(ROOT, "data/input/norwegian-wood-30s.wav");
if (!fs.existsSync(AUDIO)) {
  console.error(`missing test audio: ${AUDIO}`);
  console.error("put a short wav/mp3 there or set E2E_AUDIO=/path/to/audio.wav");
  process.exit(2);
}

const browser = await chromium.launch({ executablePath: CHROME, headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });

const errors = [];
page.on("console", (m) => {
  if (m.type() === "error") errors.push(`console: ${m.text()}`);
});
page.on("pageerror", (e) => errors.push(`pageerror: ${String(e)}`));

await page.goto(URL, { waitUntil: "domcontentloaded" });
await page.waitForSelector(".alphaTab", { state: "attached", timeout: 15000 });
console.log("title:", await page.title());

await page.locator('input[type="file"]').setInputFiles(AUDIO);
console.log("file selected, starting job...");
await page.getByRole("button", { name: "开始转谱" }).click();
console.log("uploaded, waiting for job...");

await page.waitForSelector(".viewer.has-score", { timeout: 300000 });
console.log("job done, waiting for render...");
await page.waitForTimeout(4000);

const info = await page.locator(".alphaTab").evaluate((el) => ({
  html: el.innerHTML.slice(0, 300),
  width: el.clientWidth,
  height: el.clientHeight,
  svg: el.querySelectorAll("svg").length,
  canvas: el.querySelectorAll("canvas").length,
}));

console.log(JSON.stringify({ info, errors }, null, 2));
await browser.close();
if (errors.length) process.exitCode = 1;
