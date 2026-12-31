import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { alphaTab } from "@coderline/alphatab-vite";

// scripts/dev.py writes the backend port it picked; the packaged app keeps a
// backend on :8000, so a hardcoded proxy would silently talk to that install
// instead of this checkout.
const DEV_STATE = fileURLToPath(new URL("../../.cache/xbass-dev/server.json", import.meta.url));
const REPO_ROOT = fileURLToPath(new URL("../../", import.meta.url));
const DEFAULT_API = "http://127.0.0.1:8000";

function apiTarget(): string {
  const fromEnv = process.env.XBASS_API?.trim();
  if (fromEnv) return fromEnv;
  try {
    const state = JSON.parse(readFileSync(DEV_STATE, "utf8")) as { api?: string };
    if (state.api) return state.api;
  } catch {
    // No dev state yet: fall back to the documented default.
  }
  return DEFAULT_API;
}

function normalizePath(value: string): string {
  return value.replace(/\/+$/, "");
}

function apiIdentityPlugin(target: string) {
  return {
    name: "xbass-api-identity",
    async configureServer() {
      try {
        const res = await fetch(`${target}/api/health`, { signal: AbortSignal.timeout(2000) });
        const info = (await res.json()) as { service?: string; root?: string; version?: string };
        if (info?.service !== "xbass") {
          console.warn(`[xbass] ${target}/api/health 不是 XBass 后端，/api 可能不可用。`);
          return;
        }
        if (info.root && normalizePath(info.root) !== normalizePath(REPO_ROOT)) {
          console.warn(
            `[xbass] /api 代理到 ${target}，但它是另一个安装（root=${info.root}）。` +
              " 用 `python scripts/dev.py` 启动，或设置 XBASS_API 指向本仓库的后端。",
          );
          return;
        }
        console.log(`[xbass] /api → ${target}（本仓库${info.version ? ` v${info.version}` : ""}）`);
      } catch {
        console.warn(`[xbass] 连不上 ${target}/api/health，请确认后端已启动。`);
      }
    },
  };
}

// alphaTab 1.9 hard-codes jianpu's no-dot reference to C4 in its numbered
// renderer (after the bass staff's display transposition that means C3).
// XBass lets the user move only the numbered staff's octave reference, which
// alphaTab has no setting for. Patch that one expression at build/dev time;
// the scale is read from a global set by App.tsx before rendering so score,
// tablature, playback and GP export are untouched.
const JIANPU_OCTAVE_GLOBAL = "__XBASS_JIANPU_OCTAVE_SHIFT__";
const JIANPU_OCTAVE_NEEDLE = "octaveDots = Math.floor(noteValue / 12);";
const JIANPU_UNDERLINE_DOTS_NEEDLE =
  "else if (dotCount < 0) this._octaveDotsY = this.height / 2 + dotHeight + res.engravingSettings.glyphTop.get(57831);";
const JIANPU_UNDERLINE_DOTS_PATCH = `else if (dotCount < 0) {
			const underlineBars = this._beat.graceType === 0 ? Math.max(0, ModelUtils.getIndex(this._beat.duration) - 2) : 0;
			const underlineHeight = underlineBars > 0 ? res.engravingSettings.numberedBarRendererBarSpacing + underlineBars * (res.engravingSettings.numberedBarRendererBarSpacing + res.engravingSettings.numberedBarRendererBarSize) : 0;
			this._octaveDotsY = this.height / 2 + dotHeight + res.engravingSettings.glyphTop.get(57831) + underlineHeight;
		}`;
const JIANPU_UNDERLINE_ANCHOR_NEEDLE =
  "if (direction === 1) return container.getBoundingBoxBottom() + barHeight;";
const JIANPU_UNDERLINE_ANCHOR_PATCH =
  "if (direction === 1) return container.getLowestNoteY(3) + barHeight;";

// alphaTab 1.9 always draws chord diagrams with 5 fret rows, which makes tall
// empty boxes for chords that only use 2-3 frets.  Use 3 rows by default and
// grow only as far as the chord actually reaches.
const CHORD_GLYPH_HEAD_NEEDLE = `class ChordDiagramGlyph extends EffectGlyph {
	static _frets = 5;
	_chord;`;
const CHORD_GLYPH_HEAD_PATCH = `class ChordDiagramGlyph extends EffectGlyph {
	static _frets = 5;
	_chord;
	_fretCount() {
		let maxFret = 0;
		for (const fret of this._chord.strings ?? []) if (fret > maxFret) maxFret = fret;
		const firstFret = Math.max(1, this._chord.firstFret || 1);
		return Math.max(3, maxFret - firstFret + 1);
	}`;
const CHORD_GLYPH_HEIGHT_NEEDLE =
  "ChordDiagramGlyph._frets * this.renderer.smuflMetrics.chordDiagramFretSpacing";
const CHORD_GLYPH_HEIGHT_PATCH =
  "this._fretCount() * this.renderer.smuflMetrics.chordDiagramFretSpacing";
const CHORD_GLYPH_FRET_LINE_NEEDLE =
  "canvas.fillRect(x, cy, lineWidth, fretSpacing * ChordDiagramGlyph._frets + 1);";
const CHORD_GLYPH_FRET_LINE_PATCH =
  "canvas.fillRect(x, cy, lineWidth, fretSpacing * this._fretCount() + 1);";
const CHORD_GLYPH_FRET_LOOP_NEEDLE =
  "for (let i = 0; i <= ChordDiagramGlyph._frets; i++) {";
const CHORD_GLYPH_FRET_LOOP_PATCH =
  "for (let i = 0; i <= this._fretCount(); i++) {";

function jianpuOctavePlugin() {
  return {
    name: "xbass-jianpu-octave",
    enforce: "pre" as const,
    config() {
      return {
        optimizeDeps: {
          exclude: ["@coderline/alphatab"],
        },
      };
    },
    transform(code: string, id: string) {
      if (
        !id
          .split("?")[0]
          .replace(/\\/g, "/")
          .endsWith("@coderline/alphatab/dist/alphaTab.core.mjs")
      ) {
        return null;
      }
      for (const needle of [
        JIANPU_OCTAVE_NEEDLE,
        JIANPU_UNDERLINE_DOTS_NEEDLE,
        JIANPU_UNDERLINE_ANCHOR_NEEDLE,
        CHORD_GLYPH_HEAD_NEEDLE,
        CHORD_GLYPH_HEIGHT_NEEDLE,
        CHORD_GLYPH_FRET_LINE_NEEDLE,
        CHORD_GLYPH_FRET_LOOP_NEEDLE,
      ]) {
        if (!code.includes(needle)) {
          throw new Error("alphaTab 简谱/和弦图补丁找不到目标代码，请确认 alphaTab 版本。");
        }
      }
      return {
        code: code
          .replace(
            JIANPU_OCTAVE_NEEDLE,
            `octaveDots = Math.floor((noteValue + (Number(globalThis.${JIANPU_OCTAVE_GLOBAL}) || 0) * 12) / 12);`,
          )
          .replace(JIANPU_UNDERLINE_DOTS_NEEDLE, JIANPU_UNDERLINE_DOTS_PATCH)
          .replace(JIANPU_UNDERLINE_ANCHOR_NEEDLE, JIANPU_UNDERLINE_ANCHOR_PATCH)
          .replace(CHORD_GLYPH_HEAD_NEEDLE, CHORD_GLYPH_HEAD_PATCH)
          .replace(CHORD_GLYPH_HEIGHT_NEEDLE, CHORD_GLYPH_HEIGHT_PATCH)
          .replace(CHORD_GLYPH_FRET_LINE_NEEDLE, CHORD_GLYPH_FRET_LINE_PATCH)
          .replace(CHORD_GLYPH_FRET_LOOP_NEEDLE, CHORD_GLYPH_FRET_LOOP_PATCH),
        map: null,
      };
    },
  };
}

const PACKAGE_VERSION = String(
  JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8")).version ||
    "0.0.0",
);
const BUILD_VERSION = process.env.XBASS_BUILD_VERSION?.trim() || PACKAGE_VERSION;

export default defineConfig(() => {
  const target = apiTarget();
  return {
    define: {
      __XBASS_BUILD_VERSION__: JSON.stringify(BUILD_VERSION),
    },
    plugins: [jianpuOctavePlugin(), react(), alphaTab(), apiIdentityPlugin(target)],
    server: {
      port: 5173,
      // Silently moving to 5174 is how "extra ports" appear; fail loudly instead.
      strictPort: true,
      proxy: {
        "/api": {
          target,
          configure(proxy) {
            // Dev-only: never let the browser reuse a stale /api response
            // (e.g. bass.gp after a project is deleted and re-run under the
            // same job id). Production responses keep their own headers.
            proxy.on("proxyRes", (proxyRes) => {
              proxyRes.headers["cache-control"] =
                "no-store, no-cache, must-revalidate";
              proxyRes.headers["pragma"] = "no-cache";
              proxyRes.headers["expires"] = "0";
              delete proxyRes.headers["etag"];
              delete proxyRes.headers["last-modified"];
            });
          },
        },
      },
      // FSEvents can be unavailable to dev servers launched from a sandboxed
      // terminal/background service; polling keeps HMR working there too.
      watch: {
        usePolling: true,
        interval: 250,
        ignored: ["**/node_modules/**", "**/.git/**", "**/dist/**", "**/.cache/**"],
      },
      // Changelog Markdown lives in docs/changelog (outside app/web) and is
      // inlined with ?raw; allow the dev server to read the repository root.
      fs: {
        allow: [REPO_ROOT],
      },
    },
    build: {
      chunkSizeWarningLimit: 1500,
    },
  };
});
