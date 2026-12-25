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
const DEFAULT_PREFERENCES = JSON.stringify({
  tonality: { isActive: false, value: 0 },
  tempo: {
    isActive: false,
    mode: "Constant",
    constantTempo: 100,
    fromTempo: 70,
    toTempo: 100,
    step: 10,
    repeatCount: 1,
  },
  view: { globalViewHeight: -1 },
});

const encoder = new TextEncoder();
const decoder = new TextDecoder();

// Keep in sync with app/web/src/gpFooter.ts. alphaTab has no page footer API,
// and Guitar Pro needs both the GPIF rich-text footer and legacy GP7 stylesheet
// records before it renders one.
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

function concatBytes(chunks) {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

function u32(value) {
  return new Uint8Array([
    (value >>> 24) & 0xff,
    (value >>> 16) & 0xff,
    (value >>> 8) & 0xff,
    value & 0xff,
  ]);
}

function u16(value) {
  return new Uint8Array([(value >>> 8) & 0xff, value & 0xff]);
}

function parseStylesheet(data) {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  let offset = 0;
  const count = view.getInt32(offset);
  offset += 4;
  const entries = [];
  for (let i = 0; i < count && offset < data.length; i += 1) {
    const start = offset;
    const keyLength = data[offset];
    offset += 1;
    const key = decoder.decode(data.subarray(offset, offset + keyLength));
    offset += keyLength;
    const type = data[offset];
    offset += 1;
    let valueLength = 0;
    switch (type) {
      case 0:
        valueLength = 1;
        break;
      case 1:
      case 2:
      case 7:
        valueLength = 4;
        break;
      case 3:
        valueLength = view.getUint16(offset);
        offset += 2;
        break;
      case 4:
      case 5:
        valueLength = 8;
        break;
      case 6:
        valueLength = 16;
        break;
      default:
        throw new Error(`unknown BinaryStylesheet type: ${type}`);
    }
    offset += valueLength;
    entries.push({ key, raw: data.slice(start, offset) });
  }
  return entries;
}

function stylesheetBool(key, value) {
  const keyBytes = encoder.encode(key);
  return {
    key,
    raw: concatBytes([
      new Uint8Array([keyBytes.length]),
      keyBytes,
      new Uint8Array([0, value ? 1 : 0]),
    ]),
  };
}

function stylesheetInt(key, value) {
  const keyBytes = encoder.encode(key);
  return {
    key,
    raw: concatBytes([
      new Uint8Array([keyBytes.length]),
      keyBytes,
      new Uint8Array([1]),
      u32(value),
    ]),
  };
}

function stylesheetString(key, value) {
  const keyBytes = encoder.encode(key);
  const valueBytes = encoder.encode(value);
  return {
    key,
    raw: concatBytes([
      new Uint8Array([keyBytes.length]),
      keyBytes,
      new Uint8Array([3]),
      u16(valueBytes.length),
      valueBytes,
    ]),
  };
}

function patchStylesheet(data, footer) {
  const previous = parseStylesheet(data);
  const overrides = [
    stylesheetBool("Footer/drawPageNumber", true),
    stylesheetString("Footer/PageNumber", footer),
    stylesheetInt("Footer/PageNumberAlignment", 1),
    stylesheetBool("Odd/drawOddFooter", true),
    stylesheetString("Odd/OddFooter", footer),
    stylesheetInt("Odd/OddFooterAlignment", 1),
    stylesheetBool("Even/drawEvenFooter", true),
    stylesheetString("Even/EvenFooter", footer),
    stylesheetInt("Even/EvenFooterAlignment", 1),
  ];
  const overridden = new Set(overrides.map((entry) => entry.key));
  const kept = previous.filter((entry) => !overridden.has(entry.key));
  const entries = [...kept, ...overrides];
  return concatBytes([u32(entries.length), ...entries.map((entry) => entry.raw)]);
}

function injectFooter(xml, footer) {
  const cdata = `<![CDATA[${footerRichText(footer).replaceAll("]]>", "]]]]><![CDATA[>")}]]>`;
  let next = xml;
  for (const field of ["FirstPageFooter", "PageFooter"]) {
    const element = `<${field}>${cdata}</${field}>`;
    const pattern = new RegExp(`<${field}>[\\s\\S]*?</${field}>`);
    next = pattern.test(next)
      ? next.replace(pattern, element)
      : next.replace("</Score>", `${element}</Score>`);
  }
  // alphaTab labels its container as GP8 while only writing GP7 files.
  return next
    .replace(/<GPVersion>[^<]*<\/GPVersion>/, "<GPVersion>7</GPVersion>")
    .replace(
      /<GPRevision[^>]*>[^<]*<\/GPRevision>/,
      '<GPRevision required="12021" recommended="12023">12025</GPRevision>',
    )
    .replace(
      /<EncodingDescription>[^<]*<\/EncodingDescription>/,
      "<EncodingDescription>GP7</EncodingDescription>",
    );
}

function addGpFooter(bytes) {
  const entries = unzipSync(bytes);
  const gpif = entries["Content/score.gpif"];
  if (!gpif) throw new Error("GP7 missing Content/score.gpif");
  entries["Content/score.gpif"] = strToU8(injectFooter(strFromU8(gpif), FOOTER));
  const sheet = entries["Content/BinaryStylesheet"];
  if (!sheet) throw new Error("GP7 missing Content/BinaryStylesheet");
  entries["Content/BinaryStylesheet"] = patchStylesheet(sheet, FOOTER);
  if (!entries["Content/Preferences.json"]) {
    entries["Content/Preferences.json"] = strToU8(DEFAULT_PREFERENCES);
  }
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
