import { strFromU8, strToU8, unzipSync, zipSync } from "fflate";
import pkg from "../package.json";

declare const __XBASS_BUILD_VERSION__: string | undefined;

export const APP_VERSION = String(
  (typeof __XBASS_BUILD_VERSION__ === "string" && __XBASS_BUILD_VERSION__) ||
    pkg.version ||
    "0.0.0",
);
export const EXPORT_FOOTER = `由 XBass v${APP_VERSION} 本地转谱生成`;

const FOOTER_FIELDS = ["FirstPageFooter", "PageFooter"] as const;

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

function escapeCdata(text: string): string {
  return text.replaceAll("]]>", "]]]]><![CDATA[>");
}

function escapeHtml(text: string): string {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

// Guitar Pro stores page headers/footers as Qt rich-text HTML, not plain text.
function footerRichText(footer: string): string {
  const text = escapeHtml(footer);
  return (
    `<html><head><meta name="qrichtext" content="1" />` +
    `<style type="text/css">p, li { white-space: pre-wrap; }</style></head>` +
    `<body style=" font-family:'Sans Serif'; font-size:9pt; font-weight:400; font-style:normal;">` +
    `<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; -qt-block-indent:0; text-indent:0px; font-family:'Sans Serif'; font-size:9pt;">` +
    `${text}</p></body></html>`
  );
}

type StylesheetEntry = { key: string; raw: Uint8Array };

const utf8Encoder = new TextEncoder();
const utf8Decoder = new TextDecoder();

function concatBytes(chunks: Uint8Array[]): Uint8Array {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

function u32(value: number): Uint8Array {
  return new Uint8Array([
    (value >>> 24) & 0xff,
    (value >>> 16) & 0xff,
    (value >>> 8) & 0xff,
    value & 0xff,
  ]);
}

function u16(value: number): Uint8Array {
  return new Uint8Array([(value >>> 8) & 0xff, value & 0xff]);
}

function parseStylesheet(data: Uint8Array): StylesheetEntry[] {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  let offset = 0;
  const count = view.getInt32(offset);
  offset += 4;
  const entries: StylesheetEntry[] = [];
  for (let i = 0; i < count && offset < data.length; i += 1) {
    const start = offset;
    const keyLength = data[offset];
    offset += 1;
    const key = utf8Decoder.decode(data.subarray(offset, offset + keyLength));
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
        throw new Error(`未知 BinaryStylesheet 类型：${type}`);
    }
    offset += valueLength;
    entries.push({ key, raw: data.slice(start, offset) });
  }
  return entries;
}

function stylesheetBool(key: string, value: boolean): StylesheetEntry {
  const keyBytes = utf8Encoder.encode(key);
  const raw = concatBytes([
    new Uint8Array([keyBytes.length]),
    keyBytes,
    new Uint8Array([0, value ? 1 : 0]),
  ]);
  return { key, raw };
}

function stylesheetInt(key: string, value: number): StylesheetEntry {
  const keyBytes = utf8Encoder.encode(key);
  const raw = concatBytes([
    new Uint8Array([keyBytes.length]),
    keyBytes,
    new Uint8Array([1]),
    u32(value),
  ]);
  return { key, raw };
}

function stylesheetString(key: string, value: string): StylesheetEntry {
  const keyBytes = utf8Encoder.encode(key);
  const valueBytes = utf8Encoder.encode(value);
  const raw = concatBytes([
    new Uint8Array([keyBytes.length]),
    keyBytes,
    new Uint8Array([3]),
    u16(valueBytes.length),
    valueBytes,
  ]);
  return { key, raw };
}

// Legacy GP7 stylesheets carry the footer visibility/template records that
// Guitar Pro checks before drawing a page footer. alphaTab's exporter omits
// them, so mirror the relevant records from a real GP7 file.
function patchStylesheet(data: Uint8Array, footer: string): Uint8Array {
  const previous = parseStylesheet(data);
  const overrides: StylesheetEntry[] = [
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

function injectFooter(xml: string, footer: string): string {
  const cdata = `<![CDATA[${escapeCdata(footerRichText(footer))}]]>`;
  let next = xml;
  for (const field of FOOTER_FIELDS) {
    const element = `<${field}>${cdata}</${field}>`;
    const pattern = new RegExp(`<${field}>[\\s\\S]*?</${field}>`);
    next = pattern.test(next)
      ? next.replace(pattern, element)
      : next.replace("</Score>", `${element}</Score>`);
  }
  // alphaTab labels its container as GP8 while only writing GP7 files. Make
  // the declaration match the actual container so Guitar Pro reads the legacy
  // header/footer style records above instead of the missing GP8 stylesheets.
  next = next
    .replace(/<GPVersion>[^<]*<\/GPVersion>/, "<GPVersion>7</GPVersion>")
    .replace(
      /<GPRevision[^>]*>[^<]*<\/GPRevision>/,
      '<GPRevision required="12021" recommended="12023">12025</GPRevision>',
    )
    .replace(
      /<EncodingDescription>[^<]*<\/EncodingDescription>/,
      "<EncodingDescription>GP7</EncodingDescription>",
    );
  return next;
}

/** Add the XBass source footer to a GP7 archive (both first-page and later pages). */
export function addGpFooter(
  bytes: Uint8Array,
  footer: string = EXPORT_FOOTER,
): Uint8Array {
  const entries = unzipSync(bytes);
  const gpif = entries["Content/score.gpif"];
  if (!gpif) throw new Error("GP7 缺少 Content/score.gpif");
  entries["Content/score.gpif"] = strToU8(injectFooter(strFromU8(gpif), footer));
  const sheet = entries["Content/BinaryStylesheet"];
  if (!sheet) throw new Error("GP7 缺少 Content/BinaryStylesheet");
  entries["Content/BinaryStylesheet"] = patchStylesheet(
    sheet,
    footer,
  ) as Uint8Array<ArrayBuffer>;
  if (!entries["Content/Preferences.json"]) {
    entries["Content/Preferences.json"] = strToU8(DEFAULT_PREFERENCES);
  }
  return zipSync(entries, { level: 6 });
}
