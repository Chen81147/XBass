import { strFromU8, strToU8, unzipSync, zipSync } from "fflate";
import pkg from "../package.json";

export const APP_VERSION = String(pkg.version || "0.0.0");
export const EXPORT_FOOTER = `由 XBass v${APP_VERSION} 本地转谱生成`;

const FOOTER_FIELDS = ["FirstPageFooter", "PageFooter"] as const;

function escapeCdata(text: string): string {
  return text.replaceAll("]]>", "]]]]><![CDATA[>");
}

function injectFooter(xml: string, footer: string): string {
  const cdata = `<![CDATA[${escapeCdata(footer)}]]>`;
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
