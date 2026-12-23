import { strFromU8, strToU8, unzipSync, zipSync } from "fflate";
import pkg from "../package.json";

export const APP_VERSION = String(pkg.version || "0.0.0");
export const EXPORT_FOOTER = `由 XBass v${APP_VERSION} 本地转谱生成`;

const FOOTER_FIELDS = ["FirstPageFooter", "PageFooter"] as const;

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
  return zipSync(entries, { level: 6 });
}
