#!/usr/bin/env node
/** Editor interaction smoke test. Requires dev servers + a finished project. */
import fs from "node:fs";
import nodePath from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const CHROME =
  process.env.CHROME_PATH ||
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PROJECT = process.env.E2E_PROJECT || "05482624";
const URL = process.env.XBASS_WEB_URL || "http://127.0.0.1:5173/";
const ROOT = nodePath.resolve(nodePath.dirname(fileURLToPath(import.meta.url)), "../../..");

const browser = await chromium.launch({ executablePath: CHROME, headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => {
  if (m.type() === "error" && !m.text().includes("404")) errors.push(m.text());
});

await page.goto(URL, { waitUntil: "domcontentloaded" });
await page.waitForFunction(() => !!window.__xbassApi, null, { timeout: 15000 });
await page.evaluate((id) => window.__xbassApi.load(`/api/projects/${id}/gp`), PROJECT);
await page.waitForTimeout(2500);

const editorEnabled = await page.evaluate(() =>
  Boolean(window.__xbassNoteEditorEnabled),
);
let editOk = true;
if (editorEnabled) {
  const picked = await page.evaluate(() => {
    const api = window.__xbassApi;
    const staff = api.score.tracks[0].staves[0];
    const bar = staff.bars.find((b) =>
      b.voices[0].beats.some((x) => x.notes.length > 0),
    );
    const beat = bar.voices[0].beats.find((x) => x.notes.length > 0);
    const note = beat.notes[0];
    window.__xbassSelectNote(note);
    return { fret: note.fret, string: note.string, bar: bar.index + 1 };
  });
  console.log("picked:", picked);
  await page.waitForTimeout(500);

  const newFret = (picked.fret + 2) % 12;
  await page.locator(".inspector input[type=number]").nth(1).fill(String(newFret));
  await page.getByRole("button", { name: "应用" }).click();
  await page.waitForTimeout(300);

  const after = await page.evaluate(() => {
    const api = window.__xbassApi;
    const staff = api.score.tracks[0].staves[0];
    const bar = staff.bars.find((b) =>
      b.voices[0].beats.some((x) => x.notes.length > 0),
    );
    const beat = bar.voices[0].beats.find((x) => x.notes.length > 0);
    return beat.notes[0].fret;
  });
  console.log("after edit:", after);

  await page.getByRole("button", { name: "撤销" }).click();
  await page.waitForTimeout(300);
  const restored = await page.evaluate(() => {
    const api = window.__xbassApi;
    const staff = api.score.tracks[0].staves[0];
    const bar = staff.bars.find((b) =>
      b.voices[0].beats.some((x) => x.notes.length > 0),
    );
    const beat = bar.voices[0].beats.find((x) => x.notes.length > 0);
    return beat.notes[0].fret;
  });
  console.log("restored:", restored);
  editOk = after === newFret && restored === picked.fret;
} else {
  console.log("note editor disabled; skipping note edit checks");
}

await page.locator(".export-trigger").click();
const [download] = await Promise.all([
  page.waitForEvent("download", { timeout: 30000 }),
  page.getByRole("menuitem", { name: /\.gp/ }).click(),
]);
const filePath = await download.path();
const size = filePath ? fs.statSync(filePath).size : 0;
console.log("download:", download.suggestedFilename(), size, "bytes");

await page.getByRole("button", { name: "应用" }).scrollIntoViewIfNeeded().catch(() => {});
await page.screenshot({ path: nodePath.join(ROOT, "docs/ui-editor.png"), fullPage: true });
console.log("errors:", errors);
await browser.close();

const ok = editOk && size > 1000 && errors.length === 0;
process.exit(ok ? 0 : 1);
