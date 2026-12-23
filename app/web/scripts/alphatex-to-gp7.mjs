#!/usr/bin/env node
/**
 * alphaTex -> Guitar Pro 7 (.gp) using alphaTab's headless JS exporter.
 *
 * Usage:
 *   node scripts/alphatex-to-gp7.mjs input.alphatex output.gp
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { importer, exporter, Settings } from "@coderline/alphatab";
import { strFromU8, strToU8, unzipSync, zipSync } from "fflate";

const VERSION = String(
  JSON.parse(
    fs.readFileSync(new URL("../package.json", import.meta.url), "utf8"),
  ).version || "0.0.0",
);
const FOOTER = `由 XBass v${VERSION} 本地转谱生成`;

// Keep in sync with app/web/src/gpFooter.ts. alphaTab has no page footer API, so
// fill the empty GPIF footer fields after export for both first and later pages.
// Guitar Pro expects Qt rich-text HTML in these fields, not plain text.
function footerRichText(footer) {
  const text = footer
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
  return (
    `<html><head><meta name="qrichtext" content="1" />` +
    `<style type="text/css">p, li { white-space: pre-wrap; }</style></head>` +
    `<body style=" font-family:'Sans Serif'; font-size:9pt; font-weight:400; font-style:normal;">` +
    `<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; -qt-block-indent:0; text-indent:0px; font-family:'Sans Serif'; font-size:9pt;">` +
    `${text}</p></body></html>`
  );
}

function addGpFooter(bytes) {
  const entries = unzipSync(bytes);
  const gpif = entries["Content/score.gpif"];
  if (!gpif) throw new Error("GP7 missing Content/score.gpif");
  const cdata = `<![CDATA[${footerRichText(FOOTER).replaceAll("]]>", "]]]]><![CDATA[>")}]]>`;
  let xml = strFromU8(gpif);
  for (const field of ["FirstPageFooter", "PageFooter"]) {
    const element = `<${field}>${cdata}</${field}>`;
    const pattern = new RegExp(`<${field}>[\\s\\S]*?</${field}>`);
    xml = pattern.test(xml)
      ? xml.replace(pattern, element)
      : xml.replace("</Score>", `${element}</Score>`);
  }
  entries["Content/score.gpif"] = strToU8(xml);
  return zipSync(entries, { level: 6 });
}

const [, , input, output] = process.argv;
if (!input || !output) {
  console.error("usage: node scripts/alphatex-to-gp7.mjs <input.alphatex> <output.gp>");
  process.exit(2);
}

const tex = fs.readFileSync(input, "utf8");
const settings = new Settings();
const score = importer.ScoreLoader.loadAlphaTex(tex, settings);

if (!score.tracks || score.tracks.length === 0) {
  console.error("no tracks parsed from alphaTex");
  process.exit(1);
}

const gp7 = new exporter.Gp7Exporter();
const bytes = addGpFooter(gp7.export(score, settings));
fs.mkdirSync(path.dirname(output), { recursive: true });
fs.writeFileSync(output, Buffer.from(bytes));
console.log(`wrote ${output} (${bytes.length} bytes, ${score.tracks.length} track(s))`);