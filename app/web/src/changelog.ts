// Changelog entries live as plain Markdown files in docs/changelog so they are
// easy to edit and ship with release notes. Vite inlines them into the bundle
// at build time, which keeps the packaged app offline and self-contained.
const RAW_MODULES = import.meta.glob("../../../docs/changelog/*.md", {
  eager: true,
  query: "?raw",
  import: "default",
}) as Record<string, string>;

export type ChangelogGroupKind = "added" | "improved" | "fixed" | "other";

export type ChangelogGroup = {
  title: string;
  kind: ChangelogGroupKind;
  items: string[];
};

export type ChangelogRelease = {
  version: string;
  date: string;
  groups: ChangelogGroup[];
};

function groupKind(title: string): ChangelogGroupKind {
  if (/新增|新功能/.test(title)) return "added";
  if (/改进|优化|调整/.test(title)) return "improved";
  if (/修复/.test(title)) return "fixed";
  return "other";
}

function parseRelease(path: string, raw: string): ChangelogRelease {
  let version = path.match(/V?(\d+(?:\.\d+)+)\.md$/i)?.[1] ?? "0.0.0";
  let date = "";
  const groups: ChangelogGroup[] = [];
  let current: ChangelogGroup | null = null;

  for (const rawLine of raw.replace(/\r\n/g, "\n").split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;

    const h1 = line.match(/^#\s+(.+)$/);
    if (h1) {
      const found = h1[1].match(/v?(\d+(?:\.\d+)+)/i);
      if (found) version = found[1];
      continue;
    }

    if (/^[-*]\s*发布日期[：:]/.test(line)) {
      const dateMatch = line.match(/发布日期[：:]\s*(\d{4}-\d{2}-\d{2})/);
      if (dateMatch) date = dateMatch[1];
      continue;
    }
    if (/^[-*]\s*版本号[：:]/.test(line)) continue;

    const h2 = line.match(/^##\s+(.+)$/);
    if (h2) {
      const title = h2[1].trim();
      current = { title, kind: groupKind(title), items: [] };
      groups.push(current);
      continue;
    }

    const bullet = line.match(/^[-*]\s+(.+)$/);
    if (bullet) {
      if (!current) {
        current = { title: "更新", kind: "other", items: [] };
        groups.push(current);
      }
      current.items.push(bullet[1].trim());
    }
  }

  return {
    version,
    date,
    groups: groups.filter((group) => group.items.length > 0),
  };
}

function compareVersion(a: string, b: string): number {
  const pa = a.split(".").map(Number);
  const pb = b.split(".").map(Number);
  const length = Math.max(pa.length, pb.length);
  for (let i = 0; i < length; i += 1) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return 0;
}

export const CHANGELOG: ChangelogRelease[] = Object.entries(RAW_MODULES)
  .map(([path, raw]) => parseRelease(path, raw))
  .sort((a, b) => compareVersion(b.version, a.version));

export function normalizeVersion(version: string | null | undefined): string {
  return (version ?? "").trim().replace(/^v/i, "");
}

export function findRelease(version: string | null | undefined): ChangelogRelease | undefined {
  const target = normalizeVersion(version);
  if (!target) return undefined;
  return CHANGELOG.find((release) => release.version === target);
}
