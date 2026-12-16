import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { alphaTab } from "@coderline/alphatab-vite";

// scripts/dev.py writes the backend port it picked; the packaged app keeps a
// backend on :8000, so a hardcoded proxy would silently talk to that install
// instead of this checkout.
const DEV_STATE = fileURLToPath(new URL("../../.cache/xdrumer-dev/server.json", import.meta.url));
const REPO_ROOT = fileURLToPath(new URL("../../", import.meta.url));
const DEFAULT_API = "http://127.0.0.1:8000";

function apiTarget(): string {
  const fromEnv = process.env.XDRUMER_API?.trim();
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
    name: "xdrumer-api-identity",
    async configureServer() {
      try {
        const res = await fetch(`${target}/api/health`, { signal: AbortSignal.timeout(2000) });
        const info = (await res.json()) as { service?: string; root?: string; version?: string };
        if (info?.service !== "xdrumer") {
          console.warn(`[xdrumer] ${target}/api/health 不是 XDrumer 后端，/api 可能不可用。`);
          return;
        }
        if (info.root && normalizePath(info.root) !== normalizePath(REPO_ROOT)) {
          console.warn(
            `[xdrumer] /api 代理到 ${target}，但它是另一个安装（root=${info.root}）。` +
              " 用 `python scripts/dev.py` 启动，或设置 XDRUMER_API 指向本仓库的后端。",
          );
          return;
        }
        console.log(`[xdrumer] /api → ${target}（本仓库${info.version ? ` v${info.version}` : ""}）`);
      } catch {
        console.warn(`[xdrumer] 连不上 ${target}/api/health，请确认后端已启动。`);
      }
    },
  };
}

export default defineConfig(() => {
  const target = apiTarget();
  return {
    plugins: [react(), alphaTab(), apiIdentityPlugin(target)],
    server: {
      port: 5173,
      // Silently moving to 5174 is how "extra ports" appear; fail loudly instead.
      strictPort: true,
      proxy: {
        "/api": target,
      },
    },
    build: {
      chunkSizeWarningLimit: 1500,
    },
  };
});
