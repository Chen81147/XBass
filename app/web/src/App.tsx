import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import * as alphaTab from "@coderline/alphatab";
import { jsPDF } from "jspdf";
import StemMixer, { STEM_COLORS, type StemMixerHandle } from "./StemMixer";

type JobStatus = "queued" | "running" | "done" | "error" | "interrupted" | "cancelled";
type StageStatus = "pending" | "running" | "success" | "failed" | "aborted" | "skipped" | "warn";

type StageInfo = {
  key: string;
  label: string;
  status: StageStatus;
  startedAt?: number;
  endedAt?: number;
  duration?: number;
  detail?: string;
  fraction?: number;
};

type StemInfo = {
  name: string;
  label: string;
  ext: string;
  bytes: number;
  lossless?: boolean;
};

type Job = {
  id?: string;
  status: JobStatus;
  title?: string;
  artist?: string;
  metaEditedAt?: number;
  message?: string;
  stage?: string;
  stageLabel?: string;
  progress?: number;
  detail?: string;
  eta?: number | null;
  elapsed?: number;
  audioSeconds?: number;
  audioBytes?: number;
  audioName?: string;
  peakMemoryMB?: number;
  createdAt?: number;
  error?: string;
  bpm?: number | null;
  bpmSource?: string;
  trashed?: boolean;
  trashedAt?: number;
  stages?: StageInfo[];
  separate?: boolean;
  separationFailed?: string | null;
  stems?: StemInfo[] | null;
  separation?: {
    source?: string;
    model?: string;
    device?: string;
    elapsed?: number;
    peakMemoryMB?: number;
    seconds?: number;
  } | null;
  result?: {
    title: string;
    gp: string;
    alphatex: string;
    midi: string;
    stats?: string;
    bpm?: number | null;
    notes?: number | null;
    bars?: number | null;
    droppedUnsupported?: number | null;
    droppedAuxiliary?: number | null;
    drumKit?: {
      recommended?: string;
      label?: string;
      reason?: string;
    } | null;
    empty?: boolean | null;
    composition?: Array<{ pitch: number; label: string; hits: number }> | null;
  };
};

const LAST_JOB_KEY = "xdrumer:lastJobId";
const THEME_KEY = "xdrumer:theme";
const PLAYBACK_KEY = "xdrumer:playback";
const SIDEBAR_KEY = "xdrumer:sidebarCollapsed";
const RAIL_KEY = "xdrumer:railCollapsed";
const STEM_HIDDEN_KEY = "xdrumer:stemHidden";
const STEM_BAR_KEY = "xdrumer:stemBarHidden";
const STEM_SYNC_KEY = "xdrumer:stemSync";
const STEM_MENU_WIDTH = 212;
const PLAYBACK_VERSION = 3;
const DRUM_KIT_KEY_PREFIX = "xdrumer:drumKit:";

type DrumKitId = "standard" | "room" | "jazz" | "brush";
type DrumKitPref = "auto" | DrumKitId;

// The bundled SONiVOX SoundFont has four GM drum kits on bank 128. alphaTab
// selects the percussion preset by the track's MIDI program (Channel 10).
const DRUM_KITS: ReadonlyArray<{
  id: DrumKitId;
  label: string;
  zh: string;
}> = [
  { id: "standard", label: "Standard", zh: "标准" },
  { id: "room", label: "Room", zh: "房间" },
  { id: "jazz", label: "Jazz", zh: "爵士" },
  { id: "brush", label: "Brush", zh: "刷奏" },
];

const DRUM_KIT_PROGRAMS: Record<DrumKitId, number> = {
  standard: 0,
  room: 8,
  jazz: 32,
  brush: 40,
};

function asDrumKitId(value: unknown): DrumKitId | null {
  return value === "standard" || value === "room" || value === "jazz" || value === "brush"
    ? value
    : null;
}

function loadDrumKitPref(jobId: string | null): DrumKitPref {
  if (!jobId) return "auto";
  try {
    const raw = localStorage.getItem(`${DRUM_KIT_KEY_PREFIX}${jobId}`);
    if (raw === "auto") return "auto";
    return asDrumKitId(raw) ?? "auto";
  } catch {
    return "auto";
  }
}

function recommendedDrumKit(job: Job | null | undefined): DrumKitId {
  return asDrumKitId(job?.result?.drumKit?.recommended) ?? "standard";
}

function resolveDrumKit(pref: DrumKitPref, job: Job | null | undefined): DrumKitId {
  return pref === "auto" ? recommendedDrumKit(job) : pref;
}

function drumKitOption(id: DrumKitId) {
  return DRUM_KITS.find((kit) => kit.id === id) ?? DRUM_KITS[0];
}

// alphaTex emits `\instrument percussion` on the first beat, which leaves an
// explicit MIDI program automation (25) in the model. The MIDI generator writes
// both `track.playbackInfo.program` and that automation at tick 0, and the
// later automation wins. Apply the chosen kit to both places before loading the
// generated MIDI.
function applyDrumKitProgram(score: any, program: number): boolean {
  let changed = false;
  for (const track of score?.tracks ?? []) {
    if (track.playbackInfo && track.playbackInfo.program !== program) {
      track.playbackInfo.program = program;
      changed = true;
    }
    for (const staff of track.staves ?? []) {
      for (const bar of staff.bars ?? []) {
        for (const voice of bar.voices ?? []) {
          for (const beat of voice.beats ?? []) {
            for (const automation of beat.automations ?? []) {
              if (automation.type === 2 && automation.value !== program) {
                automation.value = program;
                changed = true;
              }
            }
          }
        }
      }
    }
  }
  return changed;
}

// How the stem preview relates to the score: no link at all, locate only when
// the user scrubs the waveform, or also follow the audio while it plays.
type StemSyncMode = "off" | "scrub" | "follow";

function loadStemSync(): StemSyncMode {
  try {
    const raw = localStorage.getItem(STEM_SYNC_KEY);
    if (raw === "off" || raw === "scrub" || raw === "follow") return raw;
  } catch {
    // Storage is best-effort.
  }
  return "follow";
}

// The top-bar speed control offers these fixed steps; anything else loaded from
// storage snaps to the nearest one so the dropdown never shows a blank value.
const SPEED_OPTIONS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2] as const;

function snapSpeed(value: number): number {
  if (!Number.isFinite(value)) return 1;
  const clamped = Math.min(2, Math.max(0.5, value));
  return SPEED_OPTIONS.reduce((best, option) =>
    Math.abs(option - clamped) < Math.abs(best - clamped) ? option : best,
  );
}

function speedLabel(value: number): string {
  return `${value}x`;
}

type PlaybackPrefs = {
  metronome: boolean;
  countIn: boolean;
  looping: boolean;
  speed: number;
};

const DEFAULT_PLAYBACK: PlaybackPrefs = {
  metronome: false,
  countIn: false,
  looping: false,
  speed: 1,
};

function loadPlaybackPrefs(): PlaybackPrefs {
  try {
    const raw = localStorage.getItem(PLAYBACK_KEY);
    if (!raw) return DEFAULT_PLAYBACK;
    const saved = JSON.parse(raw) as Partial<PlaybackPrefs>;
    return {
      metronome: saved.metronome === true,
      countIn: saved.countIn === true,
      looping: saved.looping === true,
      speed: snapSpeed(Number(saved.speed ?? 1)),
    };
  } catch {
    return DEFAULT_PLAYBACK;
  }
}

function playCountInClick(context: AudioContext, at: number, accent: boolean) {
  const level = 0.3;
  const oscillator = context.createOscillator();
  const gain = context.createGain();
  oscillator.frequency.value = accent ? 1320 : 880;
  oscillator.type = "sine";
  gain.gain.setValueAtTime(0, at);
  gain.gain.linearRampToValueAtTime(level, at + 0.002);
  gain.gain.exponentialRampToValueAtTime(0.001, at + 0.07);
  oscillator.connect(gain).connect(context.destination);
  oscillator.start(at);
  oscillator.stop(at + 0.08);
}

function isActiveJob(item?: Job | null): boolean {
  return item?.status === "running" || item?.status === "queued";
}

function hexColor(value: string): any {
  const hex = value.replace("#", "");
  return new alphaTab.model.Color(
    Number.parseInt(hex.slice(0, 2), 16),
    Number.parseInt(hex.slice(2, 4), 16),
    Number.parseInt(hex.slice(4, 6), 16),
  );
}

const SCORE_COLORS = {
  dark: {
    main: "#e7ecf5",
    secondary: "#9aa8bd",
    staffLine: "#46536a",
    barSeparator: "#37445a",
    barNumber: "#93a1b6",
    scoreInfo: "#c8d2e2",
  },
  light: {
    main: "#101828",
    secondary: "#475569",
    staffLine: "#8d9aad",
    barSeparator: "#64748b",
    barNumber: "#475569",
    scoreInfo: "#1e293b",
  },
} as const;

function applyDrumStaveMode(api: any) {
  // The drum score renders only on the neutral-clef percussion staff, with a
  // fixed four-bar layout modeled by the score instead of width-dependent wraps.
  api.settings.display.staveProfile = alphaTab.StaveProfile.Score;
  api.settings.display.systemsLayoutMode = alphaTab.SystemsLayoutMode.UseModelLayout;
  api.settings.notation.rhythmMode = alphaTab.TabRhythmMode.Automatic;
}

function applyScoreColors(api: any, mode: "dark" | "light") {
  const resources = api?.settings?.display?.resources;
  if (!resources) return;
  const palette = SCORE_COLORS[mode];
  resources.mainGlyphColor = hexColor(palette.main);
  resources.secondaryGlyphColor = hexColor(palette.secondary);
  resources.staffLineColor = hexColor(palette.staffLine);
  resources.barSeparatorColor = hexColor(palette.barSeparator);
  resources.barNumberColor = hexColor(palette.barNumber);
  resources.scoreInfoColor = hexColor(palette.scoreInfo);
}

const STATUS_LABEL: Record<JobStatus, string> = {
  queued: "排队中",
  running: "处理中",
  done: "完成",
  error: "失败",
  interrupted: "已中断",
  cancelled: "已取消",
};

const TERMINAL = new Set<JobStatus>(["done", "error", "interrupted", "cancelled"]);

const PIPELINE: { key: string; label: string }[] = [
  { key: "separate", label: "分轨" },
  { key: "transcribe", label: "鼓点识别" },
  { key: "beat", label: "检测 BPM" },
  { key: "midi", label: "鼓谱记谱" },
  { key: "export", label: "生成 GP 文件" },
];

const STAGE_GROUP: Record<string, string> = {
  queued: "separate",
  upload: "separate",
  separate: "separate",
  load: "transcribe",
  audio: "transcribe",
  transcribe: "transcribe",
  save: "transcribe",
  beat: "beat",
  midi: "midi",
  alphatex: "export",
  gp7: "export",
};

const GROUP_RANGES: Record<string, [number, number]> = {
  separate: [0, 37],
  transcribe: [37, 88],
  beat: [88, 91],
  midi: [91, 95],
  export: [95, 100],
};

function clampProgress(value?: number): number {
  if (value == null || !Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function deriveStages(job: Job | null): StageInfo[] {
  if (job?.stages?.length) {
    return job.stages.map((stage) => stage);
  }
  if (!job) {
    return PIPELINE.map(({ key, label }) => ({ key, label, status: "pending" }));
  }

  const status = job.status;
  const current = STAGE_GROUP[job.stage ?? "queued"];
  const progress = clampProgress(job.progress);

  return PIPELINE.map(({ key, label }) => {
    const [lo, hi] = GROUP_RANGES[key];
    let stageStatus: StageStatus = "pending";
    if (status === "done") {
      stageStatus = "success";
    } else if (status !== "queued" && key === current) {
      stageStatus =
        status === "error"
          ? "failed"
          : status === "interrupted" || status === "cancelled"
            ? "aborted"
            : "running";
    } else if (progress >= hi) {
      stageStatus = "success";
    }

    const node: StageInfo = { key, label, status: stageStatus };
    if (stageStatus === "running") {
      node.fraction = Math.max(
        0,
        Math.min(100, ((progress - lo) / Math.max(0.1, hi - lo)) * 100),
      );
    }
    return node;
  });
}

function fmtStageDuration(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return "";
  const total = Math.max(0, Math.round(value));
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  if (minutes < 60) {
    return seconds ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
  }
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
}

function stageSub(stage: StageInfo, job: Job | null): string {
  if (stage.status === "running") {
    return stage.fraction != null ? `${Math.round(stage.fraction)}%` : "进行中";
  }
  if (stage.status === "warn") return stage.detail || "已回退";
  if (stage.status === "skipped") return stage.detail || "跳过";
  if (stage.status === "success") {
    const elapsed = fmtStageDuration(stage.duration);
    if (stage.key === "beat" && job?.bpm != null) {
      return elapsed
        ? `${Math.round(job.bpm)} BPM · ${elapsed}`
        : `${Math.round(job.bpm)} BPM`;
    }
    if (stage.key === "separate" && stage.detail) {
      return stage.detail.replace(/^分轨完成 · /, "");
    }
    return elapsed || "完成";
  }
  if (stage.status === "failed") return "失败";
  if (stage.status === "aborted") return "中断";
  return "";
}

function PipelineOverview({ stages, job }: { stages: StageInfo[]; job: Job | null }) {
  return (
    <ol className={`pipeline ${job?.status ?? "queued"}`} aria-label="任务流程">
      {stages.map((stage, index) => {
        const sub = stageSub(stage, job);
        return (
          <li key={stage.key} className={`pipe-node ${stage.status}`}>
            <span className="pipe-dot" aria-hidden="true">
              {stage.status === "success" ? (
                <svg viewBox="0 0 24 24">
                  <path d="M5 12.5 10 17l9-9" />
                </svg>
              ) : stage.status === "failed" || stage.status === "aborted" ? (
                <span>!</span>
              ) : index === stages.findIndex((item) => item.status === "running") ? (
                <span className="pipe-spinner" />
              ) : null}
            </span>
            <span className="pipe-copy">
              <span className="pipe-label">{stage.label}</span>
              {sub ? <span className="pipe-sub">{sub}</span> : null}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function fmtDuration(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const total = Math.max(0, Math.round(value));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

function fmtBytes(value?: number): string {
  if (!value) return "";
  const mb = value / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.round(value / 1024)} KB`;
}

function fmtMemory(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return "";
  return value >= 1024 ? `${(value / 1024).toFixed(1)} GB` : `${Math.round(value)} MB`;
}

// Export files carry the uploaded track's name so they stay recognisable next
// to the source audio.
function exportBaseName(job: Job | null, jobId: string | null): string {
  const upload = (job?.audioName || "").trim();
  if (upload) {
    const base = upload
      .replace(/^.*[\\/]/, "")
      .replace(/\.[^./\\]+$/, "")
      .trim();
    if (base) return base;
  }
  const title = (job?.title || "").trim();
  return title || jobId || "score";
}

async function fetchWithTimeout(
  input: RequestInfo | URL,
  init: RequestInit = {},
  timeoutMs = 15000,
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(input, { ...init, signal: controller.signal });
  } catch (e) {
    if (controller.signal.aborted) {
      throw new Error("请求超时，请确认本地服务仍在运行后重试");
    }
    if (e instanceof TypeError) {
      throw new Error("无法连接本地服务，请确认后端仍在运行后重试");
    }
    throw e;
  } finally {
    window.clearTimeout(timer);
  }
}

// alphaTab only opens the browser print dialog. To hand the user a real file we
// render the score off-screen in A4 page layout, rasterise each page and wrap
// the images in a PDF. Rasterising keeps CJK titles intact: embedding text
// would require shipping a CJK font.
const PDF_PAGE_W = 793.7; // 210 mm at 96 dpi
const PDF_PAGE_H = 1122.5; // 297 mm at 96 dpi
const PDF_MARGIN_X = 45.4; // 12 mm
const PDF_MARGIN_Y = 52.9; // 14 mm
const PDF_RASTER_SCALE = 2;

let bravuraFontDataUrl: Promise<string> | null = null;

function loadBravuraFontDataUrl(): Promise<string> {
  if (!bravuraFontDataUrl) {
    bravuraFontDataUrl = (async () => {
      const response = await fetch(`${import.meta.env.BASE_URL}font/Bravura.woff2`);
      if (!response.ok) throw new Error("无法加载乐谱字体");
      const bytes = new Uint8Array(await response.arrayBuffer());
      let binary = "";
      for (let offset = 0; offset < bytes.length; offset += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
      }
      return `data:font/woff2;base64,${btoa(binary)}`;
    })().catch((error) => {
      bravuraFontDataUrl = null;
      throw error;
    });
  }
  return bravuraFontDataUrl;
}

async function renderScorePdf(api: any): Promise<Blob> {
  const host = document.createElement("div");
  host.style.cssText =
    "position:fixed;left:-20000px;top:0;width:210mm;background:#fff;color:#000;pointer-events:none;";
  document.body.appendChild(host);

  const printApi = new alphaTab.AlphaTabApi(host, {
    core: {
      fontDirectory: `${import.meta.env.BASE_URL}font/`,
      includeNoteBounds: false,
      enableLazyLoading: false,
      useWorkers: true,
    },
    display: {
      layoutMode: alphaTab.LayoutMode.Page,
      scale: 0.8,
      stretchForce: 0.8,
      barNumberDisplay: 0,
      systemsLayoutMode: alphaTab.SystemsLayoutMode.UseModelLayout,
      staveProfile: api.settings.display.staveProfile,
      resources: {
        mainGlyphColor: "#000000",
        secondaryGlyphColor: "#333333",
        staffLineColor: "#000000",
        barSeparatorColor: "#000000",
        barNumberColor: "#000000",
        scoreInfoColor: "#000000",
      },
    },
    notation: {
      rhythmMode: api.settings.notation.rhythmMode,
      rhythmHeight: api.settings.notation.rhythmHeight,
    },
    player: { enablePlayer: false },
  } as any);

  try {
    const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
      api.score,
      api.settings,
    );
    printApi.scoreLoaded.on((score: any) => {
      score.defaultSystemsLayout = 4;
      score.stylesheet.hideDynamics = true;
      for (const track of score.tracks ?? []) track.defaultSystemsLayout = 4;
    });
    const rendered = new Promise<void>((resolve, reject) => {
      printApi.renderer.postRenderFinished.on(() => resolve());
      window.setTimeout(() => reject(new Error("渲染超时")), 30000);
    });
    printApi.load(bytes);
    await rendered;
    // Let alphaTab append the rendered chunks to the surface. requestAnimationFrame
    // can be throttled in background tabs, so fall back to a timer.
    await new Promise<void>((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        resolve();
      };
      requestAnimationFrame(() => requestAnimationFrame(finish));
      window.setTimeout(finish, 300);
    });

    const surface = host.querySelector(".at-surface") as HTMLElement | null;
    const chunks = surface
      ? Array.from(surface.children).map((node) => {
          const div = node as HTMLElement;
          const svg = div.querySelector("svg");
          return {
            top: Number.parseFloat(div.style.top) || 0,
            height: Number.parseFloat(div.style.height) || 0,
            width: svg ? Number.parseFloat(svg.getAttribute("width") || "") : 0,
            inner: svg?.innerHTML ?? "",
          };
        })
      : [];
    const visible = chunks.filter(
      (chunk) => chunk.inner && chunk.width > 0 && chunk.height > 0,
    );
    if (visible.length === 0) throw new Error("没有渲染出乐谱");

    const contentW = PDF_PAGE_W - PDF_MARGIN_X * 2;
    const scale = contentW / PDF_PAGE_W;
    const availableH = PDF_PAGE_H - PDF_MARGIN_Y * 2;

    // Group chunks into pages, never splitting a system row in half.
    const pages: { chunk: (typeof visible)[number]; y: number }[][] = [];
    let page: { chunk: (typeof visible)[number]; y: number }[] = [];
    let pageStart = visible[0].top;
    for (const chunk of visible) {
      let y = (chunk.top - pageStart) * scale;
      if (page.length > 0 && y + chunk.height * scale > availableH) {
        pages.push(page);
        page = [];
        pageStart = chunk.top;
        y = 0;
      }
      page.push({ chunk, y });
    }
    if (page.length > 0) pages.push(page);

    const loadImage = (url: string) =>
      new Promise<HTMLImageElement>((resolve, reject) => {
        const image = new Image();
        image.onload = () => resolve(image);
        image.onerror = () => reject(new Error("页面渲染失败"));
        image.src = url;
      });

    // SVG glyphs are private-use characters in the alphaTab music font. An SVG
    // loaded as an <img> cannot see the page's @font-face, so embed the font
    // inside each standalone SVG or every notehead falls back to boxes.
    const fontDataUrl = await loadBravuraFontDataUrl();
    const fontStyle =
      `<style><![CDATA[@font-face{font-family:'alphaTab';src:url("${fontDataUrl}") format('woff2');}` +
      `text{dominant-baseline:alphabetic;white-space:pre;}` +
      `.at{font-family:'alphaTab';speak:none;font-style:normal;font-weight:normal;` +
      `font-variant:normal;text-transform:none;line-height:1;font-size:36px;overflow:visible;}` +
      `]]></style>`;

    const pageImages: string[] = [];
    for (const items of pages) {
      const body = items
        .map(
          ({ chunk, y }) =>
            `<g transform="translate(0,${y.toFixed(2)})"><svg x="0" y="0" width="${chunk.width}" height="${chunk.height}" viewBox="0 0 ${chunk.width} ${chunk.height}" overflow="visible">${chunk.inner}</svg></g>`,
        )
        .join("");
      const svg =
        `<svg xmlns="http://www.w3.org/2000/svg" width="${PDF_PAGE_W}" height="${PDF_PAGE_H}" viewBox="0 0 ${PDF_PAGE_W} ${PDF_PAGE_H}">` +
        fontStyle +
        `<rect width="${PDF_PAGE_W}" height="${PDF_PAGE_H}" fill="#ffffff"/>` +
        `<g transform="translate(${PDF_MARGIN_X},${PDF_MARGIN_Y}) scale(${scale})">${body}</g>` +
        `</svg>`;

      const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
      try {
        const image = await loadImage(url);
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(PDF_PAGE_W * PDF_RASTER_SCALE);
        canvas.height = Math.round(PDF_PAGE_H * PDF_RASTER_SCALE);
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("无法创建画布");
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
        pageImages.push(canvas.toDataURL("image/jpeg", 0.92));
      } finally {
        URL.revokeObjectURL(url);
      }
    }

    const pdf = new jsPDF({ orientation: "portrait", unit: "mm", format: "a4" });
    pageImages.forEach((image, index) => {
      if (index > 0) pdf.addPage();
      pdf.addImage(image, "JPEG", 0, 0, 210, 297);
    });
    return pdf.output("blob");
  } finally {
    printApi.destroy();
    host.remove();
  }
}

// alphaTab uses 960 ticks per quarter note. Sum each bar's tick duration at its
// own tempo so the transport can show the total length before playback starts.
function scoreDurationMs(score: any): number {
  const bars: any[] = score?.masterBars ?? [];
  if (!bars.length) return 0;
  const fallbackTempo = Number(score.tempo) || 120;
  let ms = 0;
  for (const bar of bars) {
    const ticks = bar.calculateDuration ? bar.calculateDuration() : 0;
    const tempo = Number(bar.tempo) || fallbackTempo;
    ms += (ticks / 960) * (60000 / tempo);
  }
  return ms;
}

// Maps an audio position to the master bar that starts at that point. Bars can
// carry their own tempo, so walk the same timeline as scoreDurationMs instead
// of assuming one constant BPM.
function barIndexAtMs(score: any, ms: number): number {
  const bars: any[] = score?.masterBars ?? [];
  if (!bars.length) return 0;
  const fallbackTempo = Number(score.tempo) || 120;
  let elapsed = 0;
  for (let i = 0; i < bars.length; i += 1) {
    const ticks = bars[i].calculateDuration ? bars[i].calculateDuration() : 0;
    const tempo = Number(bars[i].tempo) || fallbackTempo;
    elapsed += (ticks / 960) * (60000 / tempo);
    if (ms < elapsed) return i;
  }
  return bars.length - 1;
}

export default function App() {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const exportRef = useRef<HTMLDivElement>(null);
  const speedRef = useRef<HTMLDivElement>(null);
  const stemMenuRef = useRef<HTMLDivElement>(null);
  const apiRef = useRef<any>(null);
  const pollRef = useRef<number | null>(null);
  const xhrRef = useRef<XMLHttpRequest | null>(null);
  const barSyncRef = useRef<number | null>(null);
  const barHighlightRef = useRef<HTMLDivElement | null>(null);
  const jobRef = useRef<Job | null>(null);
  const jobIdRef = useRef<string | null>(null);
  const lastPositionRef = useRef(0);
  const countInTimersRef = useRef<number[]>([]);
  const countInAudioRef = useRef<AudioContext | null>(null);
  const countInTokenRef = useRef(0);
  const loadedScoreRef = useRef<boolean>(false);
  const loadingScoreRef = useRef(false);
  const scoreRequestRef = useRef(0);
  const stemMixerRef = useRef<StemMixerHandle | null>(null);
  const drumKitPrefRef = useRef<DrumKitPref>("auto");

  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [recentJobs, setRecentJobs] = useState<Job[]>([]);
  const [trashJobs, setTrashJobs] = useState<Job[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [scoreLoading, setScoreLoading] = useState(false);
  const [scoreLoadError, setScoreLoadError] = useState<string | null>(null);
  const [score, setScore] = useState<any>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(() => loadPlaybackPrefs().speed);
  const [metronome, setMetronome] = useState(() => loadPlaybackPrefs().metronome);
  const [countIn, setCountIn] = useState(() => loadPlaybackPrefs().countIn);
  const [looping, setLooping] = useState(() => loadPlaybackPrefs().looping);
  const [countInBeat, setCountInBeat] = useState(0);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(
    () => localStorage.getItem(SIDEBAR_KEY) === "1",
  );
  const [railCollapsed, setRailCollapsed] = useState(
    () => localStorage.getItem(RAIL_KEY) === "1",
  );
  const [exportOpen, setExportOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [pdfBusy, setPdfBusy] = useState(false);
  const [stems, setStems] = useState<StemInfo[]>([]);
  const [hiddenStems, setHiddenStems] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem(STEM_HIDDEN_KEY);
      const list = raw ? (JSON.parse(raw) as unknown) : [];
      return Array.isArray(list)
        ? list.filter((name): name is string => typeof name === "string")
        : [];
    } catch {
      return [];
    }
  });
  const [stemBarHidden, setStemBarHidden] = useState(
    () => localStorage.getItem(STEM_BAR_KEY) === "1",
  );
  const [stemSync, setStemSync] = useState<StemSyncMode>(loadStemSync);
  const [speedOpen, setSpeedOpen] = useState(false);
  const [stemMenuOpen, setStemMenuOpen] = useState(false);
  // The popover is `position: fixed` so the scrollable rail body cannot clip it
  // (and does not grow a scrollbar when it opens). Coordinates come from the
  // trigger's viewport rect at open time.
  const [stemMenuPos, setStemMenuPos] = useState<{ left: number; top: number } | null>(
    null,
  );
  const [logOpen, setLogOpen] = useState(false);
  const [logText, setLogText] = useState("");
  const [logCopied, setLogCopied] = useState(false);
  const [positionMs, setPositionMs] = useState(0);
  const [durationMs, setDurationMs] = useState(0);
  const [confirmClearTrash, setConfirmClearTrash] = useState(false);
  const [trashOpen, setTrashOpen] = useState(false);
  const [trashActive, setTrashActive] = useState(false);
  const [draggingJob, setDraggingJob] = useState<string | null>(null);
  const [railTab, setRailTab] = useState<"score" | "settings">("score");
  const [titleDraft, setTitleDraft] = useState("");
  const [artistDraft, setArtistDraft] = useState("");
  const [drumKitPref, setDrumKitPref] = useState<DrumKitPref>("auto");
  const [theme, setTheme] = useState<"dark" | "light">(() =>
    document.documentElement.dataset.theme === "light" ? "light" : "dark",
  );

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem(THEME_KEY, theme);
    const api = apiRef.current;
    if (api) {
      applyScoreColors(api, theme);
      if (api.score) {
        api.updateSettings();
        api.render();
      }
    }
  }, [theme]);

  useEffect(() => {
    jobRef.current = job;
  }, [job]);

  useEffect(() => {
    jobIdRef.current = jobId;
  }, [jobId]);

  const cancelCountIn = useCallback(() => {
    countInTokenRef.current += 1;
    for (const timer of countInTimersRef.current) window.clearTimeout(timer);
    countInTimersRef.current = [];
    const context = countInAudioRef.current;
    countInAudioRef.current = null;
    if (context) void context.close().catch(() => {});
    setCountInBeat(0);
  }, []);

  const clearBarHighlight = useCallback(() => {
    barSyncRef.current = null;
    barHighlightRef.current?.remove();
    barHighlightRef.current = null;
    // Hand the blue playback cursor back to alphaTab.
    hostRef.current?.classList.remove("has-stem-highlight");
  }, []);

  // Draws a bar-sized rectangle over the rendered notation. alphaTab only
  // exposes element-level highlights for playback, so keep this overlay in the
  // host container and position it from the layout bounds.
  const placeBarHighlight = useCallback(
    (api: any, index: number, animate: boolean) => {
      const host = hostRef.current;
      const bounds = api?.boundsLookup?.findMasterBarByIndex?.(index);
      if (!host || !bounds) return;
      let element = barHighlightRef.current;
      if (!element || !element.isConnected) {
        element = document.createElement("div");
        element.className = "xdrumer-bar-highlight";
        element.setAttribute("aria-hidden", "true");
        host.appendChild(element);
        barHighlightRef.current = element;
      }
      // The amber preview box replaces alphaTab's blue playback cursor while it
      // is visible; two different "current bars" at once are confusing.
      host.classList.add("has-stem-highlight");
      const box = bounds.realBounds;
      element.style.left = `${Math.max(0, box.x)}px`;
      element.style.top = `${Math.max(0, box.y)}px`;
      element.style.width = `${Math.max(0, box.w)}px`;
      element.style.height = `${Math.max(0, box.h)}px`;
      if (animate) {
        element.classList.remove("is-on");
        // Force a reflow so the fade-in replays on consecutive seeks.
        void element.offsetWidth;
        element.classList.add("is-on");
      } else {
        element.classList.add("is-on");
      }
    },
    [],
  );

  const syncScoreToSeconds = useCallback(
    (seconds: number) => {
      const api = apiRef.current;
      if (!api?.score || !loadedScoreRef.current) return;
      const index = barIndexAtMs(api.score, Math.max(0, seconds * 1000));
      barSyncRef.current = index;
      placeBarHighlight(api, index, true);
      const bounds = api.boundsLookup?.findMasterBarByIndex?.(index);
      const ui = api.uiFacade;
      if (!bounds || !ui) return;
      const scroll = ui.getScrollContainer?.();
      if (!scroll) return;
      const offset = ui.getOffset(scroll, api.container);
      // Leave a little breathing room above the bar instead of aligning its
      // top edge with the viewport (alphaTab's own scrollOffsetY pushes the
      // target above the visible area).
      const y = offset.y + bounds.realBounds.y - 28;
      ui.scrollToY(scroll, Math.max(0, y), 280);
    },
    [placeBarHighlight],
  );

  const handleStemSeek = useCallback(
    (seconds: number) => {
      // The preview and the score share the speakers; a scrub is a new
      // listening position, so stop the score player and any count-in first.
      cancelCountIn();
      apiRef.current?.pause();
      if (stemSync === "off") return;
      syncScoreToSeconds(seconds);
    },
    [cancelCountIn, stemSync, syncScoreToSeconds],
  );

  const handleStemTime = useCallback(
    (seconds: number) => {
      if (stemSync !== "follow") return;
      const api = apiRef.current;
      if (!api?.score || !loadedScoreRef.current) return;
      // Only move when the bar actually changes, otherwise the forced scroll
      // fights the user and burns frames at the 120ms callback rate.
      const index = barIndexAtMs(api.score, Math.max(0, seconds * 1000));
      if (barSyncRef.current === index) return;
      syncScoreToSeconds(seconds);
    },
    [stemSync, syncScoreToSeconds],
  );

  const startCountIn = useCallback(() => {
    const api = apiRef.current;
    if (!api?.score || !loadedScoreRef.current) return;
    cancelCountIn();
    // The stem preview and the score player share the speakers.
    stemMixerRef.current?.pause();

    const AudioContextCtor =
      window.AudioContext ?? (window as any).webkitAudioContext;
    let context: AudioContext | null = null;
    try {
      context = AudioContextCtor ? new AudioContextCtor() : null;
    } catch {
      context = null;
    }
    if (!context) {
      api.play();
      return;
    }

    countInAudioRef.current = context;
    void context.resume();

    const tempo = Math.max(20, Number(api.score.tempo) || 120) * speed;
    const firstBar = api.score.masterBars?.[0];
    const numerator = firstBar?.timeSignatureNumerator ?? 4;
    const denominator = firstBar?.timeSignatureDenominator ?? 4;
    // Half a bar, at least one click. 4/4 -> 2 beats.
    const beats = Math.max(1, Math.round(numerator / 2));
    const beatMs = (60000 / tempo) * (4 / denominator);
    const leadMs = 60;
    const token = ++countInTokenRef.current;
    const startAt = context.currentTime + leadMs / 1000;

    setCountInBeat(beats);
    for (let i = 0; i < beats; i += 1) {
      playCountInClick(context, startAt + (i * beatMs) / 1000, i === 0);
      if (i > 0) {
        const timer = window.setTimeout(() => {
          if (countInTokenRef.current === token) setCountInBeat(beats - i);
        }, leadMs + i * beatMs);
        countInTimersRef.current.push(timer);
      }
    }

    const startTimer = window.setTimeout(() => {
      if (countInTokenRef.current !== token) return;
      countInTimersRef.current = [];
      setCountInBeat(0);
      api.play();
    }, leadMs + beats * beatMs);
    countInTimersRef.current.push(startTimer);
  }, [cancelCountIn, speed]);

  const togglePlay = useCallback(() => {
    const api = apiRef.current;
    if (!api?.score || !loadedScoreRef.current) return;
    if (countInBeat > 0) {
      cancelCountIn();
      return;
    }
    if (playing) {
      api.pause();
      return;
    }
    if (countIn && positionMs < 40) {
      startCountIn();
      return;
    }
    // The stem preview and the score player share the speakers; never both.
    stemMixerRef.current?.pause();
    api.playPause();
  }, [cancelCountIn, countIn, countInBeat, playing, positionMs, startCountIn]);

  // Space anywhere on the page mirrors the transport play/pause button. Text
  // fields keep their native behavior; focused buttons are overridden so the
  // shortcut always means play/pause.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== "Space" || event.repeat || event.isComposing) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (event.defaultPrevented) return;
      if (document.querySelector('[aria-modal="true"]')) return;
      if (!apiRef.current?.score || !loadedScoreRef.current) return;
      event.preventDefault();
      event.stopPropagation();
      togglePlay();
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [togglePlay]);

  useEffect(() => () => cancelCountIn(), [cancelCountIn]);

  useEffect(() => {
    localStorage.setItem(SIDEBAR_KEY, sidebarCollapsed ? "1" : "0");
  }, [sidebarCollapsed]);

  useEffect(() => {
    localStorage.setItem(RAIL_KEY, railCollapsed ? "1" : "0");
  }, [railCollapsed]);

  useEffect(() => {
    try {
      localStorage.setItem(STEM_HIDDEN_KEY, JSON.stringify(hiddenStems));
    } catch {
      // Storage is best-effort.
    }
  }, [hiddenStems]);

  useEffect(() => {
    localStorage.setItem(STEM_BAR_KEY, stemBarHidden ? "1" : "0");
  }, [stemBarHidden]);

  useEffect(() => {
    localStorage.setItem(STEM_SYNC_KEY, stemSync);
    // Turning the link off leaves the last amber bar behind otherwise.
    if (stemSync === "off") clearBarHighlight();
  }, [clearBarHighlight, stemSync]);

  // Stems live in the project directory, not in job.json: fetch them once the
  // job is done. The backend exposes the original plus every separated stem.
  useEffect(() => {
    if (!jobId || job?.status !== "done") {
      setStems([]);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const res = await fetch(`/api/projects/${jobId}/stems`);
        if (!res.ok) return;
        const data = (await res.json()) as { stems?: StemInfo[] };
        if (cancelled) return;
        const list = Array.isArray(data.stems) ? data.stems : [];
        setStems(list);
      } catch {
        // Preview is optional; the score stays usable when it fails.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [jobId, job?.status]);

  useEffect(() => {
    if (!hostRef.current) return;

    const api = new alphaTab.AlphaTabApi(hostRef.current, {
      core: {
        fontDirectory: `${import.meta.env.BASE_URL}font/`,
        includeNoteBounds: false,
      },
      player: {
        enablePlayer: true,
        soundFont: `${import.meta.env.BASE_URL}soundfont/sonivox.sf2`,
        enableCursor: true,
        enableAnimatedBeatCursor: true,
        enableElementHighlighting: true,
        scrollElement: ".viewer",
        scrollMode: alphaTab.ScrollMode.OffScreen,
        scrollOffsetY: 48,
      },
      display: {
        layoutMode: alphaTab.LayoutMode.Page,
        scale: 1.0,
        // alphaTab.BarNumberDisplay.AllBars (the enum is not exported).
        barNumberDisplay: 0,
        staveProfile: alphaTab.StaveProfile.Score,
      },
      notation: {
        rhythmMode: alphaTab.TabRhythmMode.Automatic,
      },
    } as any);

    apiRef.current = api;
    if (import.meta.env.DEV) {
      (window as any).__xdrumerApi = api;
    }
    applyScoreColors(
      api,
      document.documentElement.dataset.theme === "light" ? "light" : "dark",
    );

    api.scoreLoaded.on((s: any) => {
      if (!loadingScoreRef.current) return;
      // A new score invalidates any bar highlight from the previous project.
      clearBarHighlight();
      if (hostRef.current) hostRef.current.classList.remove("has-played");
      const currentJob = jobRef.current;
      if (currentJob?.metaEditedAt) {
        if (typeof currentJob.title === "string") s.title = currentJob.title;
        if (typeof currentJob.artist === "string") s.artist = currentJob.artist;
      }
      applyDrumStaveMode(api);
      // The settings-level value is not always copied into the loaded score;
      // set it on the score itself so every bar gets a number like Guitar Pro.
      // The score is engraved as four bars per system, and alphaTab's default
      // Forte dynamic must not show up as an inferred marking.
      s.defaultSystemsLayout = 4;
      const kitProgram =
        DRUM_KIT_PROGRAMS[resolveDrumKit(drumKitPrefRef.current, currentJob)];
      for (const track of s.tracks ?? []) track.defaultSystemsLayout = 4;
      applyDrumKitProgram(s, kitProgram);
      if (s.stylesheet) {
        s.stylesheet.barNumberDisplay = 0;
        s.stylesheet.hideDynamics = true;
        if (s.stylesheet.scoreConfig) s.stylesheet.scoreConfig.barNumber = 0;
        if (s.stylesheet.tabConfig) s.stylesheet.tabConfig.barNumber = 0;
      }
      loadingScoreRef.current = false;
      loadedScoreRef.current = true;
      setScoreLoading(false);
      setScoreLoadError(null);
      setPositionMs(0);
      setDurationMs(scoreDurationMs(s));
      setTitleDraft(s.title ?? "");
      setArtistDraft(s.artist ?? "");
      setScore(s);
      // The renderer may briefly use its default (dark-theme) glyph colors when
      // a new score replaces the old one. Re-apply the current palette right
      // before this render so light mode never keeps white notes.
      applyScoreColors(
        api,
        document.documentElement.dataset.theme === "light" ? "light" : "dark",
      );
      try {
        api.updateSettings();
      } catch {
        // Settings can only be refreshed once the renderer is ready.
      }
      window.requestAnimationFrame(() => {
        try {
          api.render();
        } catch {
          // The renderer may still be shutting down; the next load retries.
        }
        if (viewerRef.current) viewerRef.current.scrollTop = 0;
      });
    });
    api.playerStateChanged.on((args: any) => {
      const isPlaying = args.state === alphaTab.synth.PlayerState.Playing;
      // Once the score player runs, its own bar cursor takes over.
      if (isPlaying) {
        clearBarHighlight();
        hostRef.current?.classList.add("has-played");
      }
      setPlaying(isPlaying);
    });
    api.playerPositionChanged.on((args: any) => {
      if (args.endTime) setDurationMs(args.endTime);
      // The position event fires very often; keep the React tree at ~8 fps.
      const now = performance.now();
      if (args.isSeek || now - lastPositionRef.current > 120) {
        lastPositionRef.current = now;
        setPositionMs(args.currentTime ?? 0);
      }
    });
    api.error.on((e: any) => setError(String(e)));
    // A re-render (theme, metadata) changes the layout, so keep the bar
    // highlight glued to the freshly rendered bounds.
    api.renderFinished.on(() => {
      const pending = barSyncRef.current;
      if (pending != null) placeBarHighlight(api, pending, false);
    });

    return () => {
      clearBarHighlight();
      api.destroy();
      apiRef.current = null;
      if (import.meta.env.DEV && (window as any).__xdrumerApi === api) {
        delete (window as any).__xdrumerApi;
      }
    };
  }, [clearBarHighlight, placeBarHighlight]);

  useEffect(() => {
    if (apiRef.current) {
      apiRef.current.playbackSpeed = speed;
    }
  }, [speed]);

  useEffect(() => {
    localStorage.setItem(
      PLAYBACK_KEY,
      JSON.stringify({
        version: PLAYBACK_VERSION,
        metronome,
        countIn,
        looping,
        speed,
      }),
    );
  }, [metronome, countIn, looping, speed]);

  useEffect(() => {
    const api = apiRef.current;
    if (!api) return;
    api.masterVolume = 1;
    api.metronomeVolume = metronome ? 0.5 : 0;
    // The built-in count-in is always one full bar; the custom count-in above
    // implements the requested half-bar instead.
    api.countInVolume = 0;
    api.isLooping = looping;
  }, [metronome, looping, score]);

  useEffect(() => {
    if (!exportOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!exportRef.current?.contains(event.target as Node)) setExportOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setExportOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [exportOpen]);

  useEffect(() => {
    if (!speedOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!speedRef.current?.contains(event.target as Node)) setSpeedOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setSpeedOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [speedOpen]);

  useEffect(() => {
    if (!stemMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!stemMenuRef.current?.contains(event.target as Node)) setStemMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setStemMenuOpen(false);
    };
    // Fixed coordinates go stale as soon as anything scrolls, so dismiss
    // instead of trying to chase the trigger.
    const onScroll = () => setStemMenuOpen(false);
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onScroll);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onScroll);
    };
  }, [stemMenuOpen]);

  // The popover uses viewport coordinates captured on open; a new project or
  // tab invalidates them, so never carry it across.
  useEffect(() => {
    setStemMenuOpen(false);
  }, [jobId, railTab]);

  const stopPolling = useCallback(() => {
    if (pollRef.current !== null) {
      window.clearTimeout(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const refreshRecent = useCallback(async () => {
    try {
      const res = await fetch("/api/jobs?limit=50");
      if (!res.ok) return;
      const data = await res.json();
      setRecentJobs(Array.isArray(data.jobs) ? data.jobs : []);
    } catch {
      // The recent list is optional; polling still shows the current job.
    }
  }, []);

  const refreshTrash = useCallback(async () => {
    try {
      const res = await fetch("/api/trash?limit=100");
      if (!res.ok) return;
      const data = await res.json();
      setTrashJobs(Array.isArray(data.jobs) ? data.jobs : []);
    } catch {
      // The trash count is optional; task actions still work.
    }
  }, []);

  const loadLog = useCallback(async (id: string) => {
    try {
      const res = await fetch(`/api/jobs/${id}/log?tail=250`);
      setLogText(res.ok ? (await res.text()) || "（日志为空）" : `日志不可用（${res.status}）`);
    } catch (e) {
      setLogText(String(e));
    }
  }, []);

  const copyLog = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(logText || "");
      setLogCopied(true);
      window.setTimeout(() => setLogCopied(false), 1400);
    } catch {
      // Clipboard permission is optional; the text remains selectable.
    }
  }, [logText]);

  const loadScore = useCallback(async (id: string) => {
    const token = ++scoreRequestRef.current;
    setScore(null);
    loadedScoreRef.current = false;
    loadingScoreRef.current = false;
    setScoreLoading(true);
    setScoreLoadError(null);
    try {
      const res = await fetch(`/api/projects/${encodeURIComponent(id)}/gp`);
      if (!res.ok) {
        throw new Error((await res.text()) || `HTTP ${res.status}`);
      }
      const bytes = new Uint8Array(await res.arrayBuffer());
      if (token !== scoreRequestRef.current) return;
      const api = apiRef.current;
      if (!api) throw new Error("谱面渲染器未就绪");
      loadingScoreRef.current = true;
      api.load(bytes);
    } catch (e) {
      if (token !== scoreRequestRef.current) return;
      loadingScoreRef.current = false;
      loadedScoreRef.current = false;
      setScoreLoading(false);
      const message = e instanceof Error ? e.message : String(e);
      setScoreLoadError(message);
      setError(`加载鼓谱失败：${message}`);
    }
  }, []);

  const openScoreForJob = useCallback(
    async (id: string, data: Job) => {
      scoreRequestRef.current += 1;
      if (data.status !== "done") return;
      await loadScore(id);
    },
    [loadScore],
  );

  const pollJob = useCallback(
    (id: string) => {
      stopPolling();
      const tick = async () => {
        pollRef.current = null;
        try {
          const res = await fetch(`/api/jobs/${id}`);
          if (res.status === 404) {
            setJob({
              status: "interrupted",
              message: "任务状态已丢失（服务可能重启过）",
            });
            setBusy(false);
            localStorage.removeItem(LAST_JOB_KEY);
            void refreshRecent();
            return;
          }
          if (!res.ok) throw new Error(await res.text());
          const next = (await res.json()) as Job;
          jobRef.current = next;
          jobIdRef.current = id;
          setJob(next);
          if (next.status === "done") {
            setBusy(false);
            localStorage.setItem(LAST_JOB_KEY, id);
            await openScoreForJob(id, next);
            void refreshRecent();
            return;
          }
          if (TERMINAL.has(next.status)) {
            setBusy(false);
            void refreshRecent();
            return;
          }
          pollRef.current = window.setTimeout(tick, 800);
        } catch (e) {
          setError(String(e));
          setBusy(false);
        }
      };
      pollRef.current = window.setTimeout(tick, 200);
    },
    [openScoreForJob, refreshRecent, stopPolling],
  );

  const restoreJob = useCallback(
    async (id: string, known?: Job) => {
      stopPolling();
      cancelCountIn();
      if (xhrRef.current) {
        xhrRef.current.abort();
        xhrRef.current = null;
      }
      scoreRequestRef.current += 1;
      loadedScoreRef.current = false;
      loadingScoreRef.current = false;
      setScoreLoading(false);
      setScoreLoadError(null);
      jobIdRef.current = id;
      setJobId(id);
      const kitPref = loadDrumKitPref(id);
      drumKitPrefRef.current = kitPref;
      setDrumKitPref(kitPref);
      setError(null);
      setLogOpen(false);
      setLogText("");
      localStorage.setItem(LAST_JOB_KEY, id);
      setPendingFile(null);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setRailTab("score");

      let next = known;
      if (!next) {
        try {
          const res = await fetch(`/api/jobs/${id}`);
          if (!res.ok) {
            setJob({ status: "interrupted", message: "任务不存在" });
            setBusy(false);
            return;
          }
          next = (await res.json()) as Job;
        } catch (e) {
          setError(String(e));
          setBusy(false);
          return;
        }
      }
      jobRef.current = next;
      setJob(next);
      setBusy(next.status === "queued" || next.status === "running");
      if (next.status === "done") {
        await openScoreForJob(id, next);
      } else if (!TERMINAL.has(next.status)) {
        pollJob(id);
      }
    },
    [cancelCountIn, openScoreForJob, pollJob, stopPolling],
  );

  const prepareFile = useCallback(
    (file: File) => {
      if (busy) return;
      stopPolling();
      cancelCountIn();
      apiRef.current?.stop();
      if (xhrRef.current) {
        xhrRef.current.abort();
        xhrRef.current = null;
      }
      scoreRequestRef.current += 1;
      loadedScoreRef.current = false;
      loadingScoreRef.current = false;
      setScoreLoading(false);
      setScoreLoadError(null);
      setError(null);
      setPendingFile(file);
      setJob(null);
      setJobId(null);
      jobRef.current = null;
      jobIdRef.current = null;
      drumKitPrefRef.current = "auto";
      setDrumKitPref("auto");
      localStorage.removeItem(LAST_JOB_KEY);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setStems([]);
      setRailTab("score");
      setBusy(false);
      setUploadPct(0);
      setLogOpen(false);
      setLogText("");
    },
    [busy, cancelCountIn, stopPolling],
  );

  const startJob = useCallback(() => {
    if (!pendingFile || busy) return;
    const file = pendingFile;

    setError(null);
    setBusy(true);
    setUploadPct(0);
    setPendingFile(null);
    scoreRequestRef.current += 1;
    loadedScoreRef.current = false;
    loadingScoreRef.current = false;
    setScoreLoading(false);
    setScoreLoadError(null);
    setScore(null);
    setPositionMs(0);
    setDurationMs(0);
    setStems([]);
    stemMixerRef.current?.pause();
    setRailTab("score");
    setLogOpen(false);
    setLogText("");
    setJobId(null);
    jobIdRef.current = null;
    const startInfo: Job = {
      status: "running",
      stage: "upload",
      stageLabel: "上传中",
      progress: 0,
      detail: `${file.name}${file.size ? ` · ${fmtBytes(file.size)}` : ""}`,
    };
    jobRef.current = startInfo;
    setJob(startInfo);

    const fd = new FormData();
    fd.append("file", file);

    const xhr = new XMLHttpRequest();
    xhrRef.current = xhr;
    xhr.open("POST", "/api/transcribe");
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      const pct = Math.round((event.loaded / event.total) * 100);
      setUploadPct(pct);
      setJob({
        status: "running",
        stage: "upload",
        stageLabel: "上传中",
        progress: Math.round(pct * 0.03),
        detail: `${file.name}${file.size ? ` · ${fmtBytes(file.size)}` : ""}`,
      });
    };
    xhr.onload = () => {
      xhrRef.current = null;
      if (xhr.status < 200 || xhr.status >= 300) {
        setError(xhr.responseText || `上传失败：${xhr.status}`);
        setBusy(false);
        return;
      }
      try {
        const data = JSON.parse(xhr.responseText) as { jobId?: string };
        if (!data.jobId) throw new Error("服务器没有返回 jobId");
        setPendingFile(null);
        setJobId(data.jobId);
        jobIdRef.current = data.jobId;
        const kitPref = loadDrumKitPref(data.jobId);
        drumKitPrefRef.current = kitPref;
        setDrumKitPref(kitPref);
        localStorage.setItem(LAST_JOB_KEY, data.jobId);
        void refreshRecent();
        pollJob(data.jobId);
      } catch (e) {
        setError(String(e));
        setBusy(false);
      }
    };
    xhr.onerror = () => {
      xhrRef.current = null;
      setError("上传失败：网络错误");
      setBusy(false);
    };
    xhr.onabort = () => {
      xhrRef.current = null;
    };
    xhr.send(fd);
  }, [busy, pendingFile, pollJob, refreshRecent]);

  useEffect(() => {
    const saved = localStorage.getItem(LAST_JOB_KEY);
    if (saved) void restoreJob(saved);
    void refreshRecent();
    void refreshTrash();
    return () => {
      stopPolling();
      xhrRef.current?.abort();
    };
  }, [refreshRecent, refreshTrash, restoreJob, stopPolling]);

  useEffect(() => {
    if (!logOpen || !jobId || !busy) return;
    const timer = window.setInterval(() => void loadLog(jobId), 2500);
    return () => window.clearInterval(timer);
  }, [busy, jobId, loadLog, logOpen]);

  useEffect(() => {
    if (!logOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setLogOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [logOpen]);

  const onFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []);
    if (files[0]) prepareFile(files[0]);
    e.target.value = "";
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (busy) return;
    const files = Array.from(e.dataTransfer.files ?? []);
    if (files[0]) prepareFile(files[0]);
  };

  const toggleLog = () => {
    const next = !logOpen;
    setLogOpen(next);
    if (next && jobId) void loadLog(jobId);
  };

  const cancelJob = useCallback(async () => {
    const id = jobIdRef.current || localStorage.getItem(LAST_JOB_KEY);
    if (!id) return;
    setCancelling(true);
    try {
      const res = await fetch(`/api/jobs/${encodeURIComponent(id)}/cancel`, {
        method: "POST",
      });
      if (!res.ok && res.status !== 409) {
        setError(`取消失败：${res.status} ${await res.text()}`);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setCancelling(false);
    }
  }, []);

  const commitSongInfo = useCallback(async () => {
    const api = apiRef.current;
    if (!api?.score) return;
    const nextTitle = titleDraft.trim();
    const nextArtist = artistDraft.trim();
    if (
      nextTitle === (api.score.title ?? "") &&
      nextArtist === (api.score.artist ?? "")
    ) {
      return;
    }
    api.score.title = nextTitle;
    api.score.artist = nextArtist;
    setTitleDraft(nextTitle);
    setArtistDraft(nextArtist);
    api.render();
    const id = jobIdRef.current;
    if (!id) return;
    try {
      const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
        api.score,
        api.settings,
      );
      await fetch(`/api/projects/${id}/gp`, {
        method: "PUT",
        body: bytes as unknown as BodyInit,
      });
    } catch {
      // The render is already updated; saving is best-effort.
    }
    try {
      const res = await fetch(`/api/projects/${id}/meta`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: nextTitle, artist: nextArtist }),
      });
      if (res.ok) {
        const meta = (await res.json()) as {
          title?: string;
          artist?: string;
          metaEditedAt?: number;
        };
        setJob((current) => {
          if (!current || jobIdRef.current !== id) return current;
          const next = {
            ...current,
            title: meta.title ?? nextTitle,
            artist: meta.artist ?? nextArtist,
            metaEditedAt: meta.metaEditedAt ?? Date.now() / 1000,
          };
          jobRef.current = next;
          return next;
        });
        void refreshRecent();
      }
    } catch {
      // Metadata is best-effort; the current score is already saved.
    }
  }, [artistDraft, refreshRecent, titleDraft]);

  const changeDrumKit = useCallback((value: string) => {
    const next: DrumKitPref = value === "auto" ? "auto" : (asDrumKitId(value) ?? "auto");
    drumKitPrefRef.current = next;
    setDrumKitPref(next);
    const id = jobIdRef.current;
    if (id) {
      try {
        localStorage.setItem(`${DRUM_KIT_KEY_PREFIX}${id}`, next);
      } catch {
        // Storage is best-effort.
      }
    }
    const api = apiRef.current;
    if (!api?.score || !loadedScoreRef.current) return;
    const program = DRUM_KIT_PROGRAMS[resolveDrumKit(next, jobRef.current)];
    if (!applyDrumKitProgram(api.score, program)) return;
    api.pause();
    try {
      api.loadMidiForScore();
    } catch {
      // The player may not be ready yet; the next play uses the updated score.
    }
  }, []);

  const clearCurrentJob = useCallback(
    (id: string) => {
      if (jobIdRef.current !== id) return;
      stopPolling();
      cancelCountIn();
      apiRef.current?.stop();
      clearBarHighlight();
      jobIdRef.current = null;
      setJobId(null);
      setJob(null);
      jobRef.current = null;
      scoreRequestRef.current += 1;
      loadedScoreRef.current = false;
      loadingScoreRef.current = false;
      setScoreLoading(false);
      setScoreLoadError(null);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setStems([]);
      setRailTab("score");
      setTitleDraft("");
      setArtistDraft("");
      localStorage.removeItem(LAST_JOB_KEY);
    },
    [cancelCountIn, clearBarHighlight, stopPolling],
  );

  const requestTrash = useCallback(
    async (item: Job) => {
      if (!item.id) return;
      if (isActiveJob(item)) {
        setError("任务进行中，暂时不能移入垃圾桶。");
        return;
      }
      const id = item.id;
      try {
        const res = await fetch(`/api/projects/${id}/trash`, { method: "POST" });
        if (!res.ok) {
          throw new Error((await res.text()) || `HTTP ${res.status}`);
        }
      } catch (e) {
        setError(`移入垃圾桶失败：${String(e)}`);
        return;
      }
      setRecentJobs((items) => items.filter((entry) => entry.id !== id));
      setTrashJobs((items) => [item, ...items.filter((entry) => entry.id !== id)]);
      clearCurrentJob(id);
      void refreshRecent();
      void refreshTrash();
    },
    [clearCurrentJob, refreshRecent, refreshTrash],
  );

  const restoreTrashJob = useCallback(
    async (item: Job) => {
      if (!item.id) return;
      try {
        const res = await fetch(`/api/projects/${item.id}/restore`, { method: "POST" });
        if (!res.ok) {
          throw new Error((await res.text()) || `HTTP ${res.status}`);
        }
      } catch (e) {
        setError(`恢复任务失败：${String(e)}`);
        return;
      }
      setTrashJobs((items) => items.filter((entry) => entry.id !== item.id));
      void refreshRecent();
      void refreshTrash();
    },
    [refreshRecent, refreshTrash],
  );

  const emptyTrash = useCallback(async () => {
    setConfirmClearTrash(false);
    const ids = trashJobs.map((item) => item.id).filter((id): id is string => Boolean(id));
    try {
      const res = await fetch("/api/trash", { method: "DELETE" });
      if (!res.ok) {
        throw new Error((await res.text()) || `HTTP ${res.status}`);
      }
    } catch (e) {
      setError(`清空垃圾桶失败：${String(e)}`);
      return;
    }
    for (const id of ids) clearCurrentJob(id);
    setTrashJobs([]);
    setTrashOpen(false);
    void refreshRecent();
    void refreshTrash();
  }, [clearCurrentJob, refreshRecent, refreshTrash, trashJobs]);

  const onJobDragStart = (event: React.DragEvent, item: Job) => {
    if (!item.id || isActiveJob(item)) {
      event.preventDefault();
      return;
    }
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/x-xdrumer-job", item.id);
    setDraggingJob(item.id);
  };

  const onTrashDrop = (event: React.DragEvent) => {
    event.preventDefault();
    setTrashActive(false);
    setDraggingJob(null);
    const id = event.dataTransfer.getData("application/x-xdrumer-job");
    const item = recentJobs.find((entry) => entry.id === id);
    if (item) void requestTrash(item);
  };

  const toggleStemVisibility = useCallback((name: string) => {
    setHiddenStems((current) =>
      current.includes(name)
        ? current.filter((item) => item !== name)
        : [...current, name],
    );
  }, []);

  const showAllStems = useCallback(() => {
    setHiddenStems([]);
    setStemBarHidden(false);
  }, []);

  const hideAllStems = useCallback(() => {
    setHiddenStems(stems.map((stem) => stem.name));
  }, [stems]);

  const closeStemMenu = useCallback(() => setStemMenuOpen(false), []);

  const openStemMenu = useCallback(() => {
    const trigger = stemMenuRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    setStemMenuPos({
      left: Math.min(Math.max(8, rect.left), window.innerWidth - STEM_MENU_WIDTH - 8),
      top: rect.bottom + 6,
    });
    setStemMenuOpen(true);
  }, []);

  const setStemMixerVisible = useCallback((visible: boolean) => {
    if (!visible) {
      setStemBarHidden(true);
      return;
    }
    setStemBarHidden(false);
    // Turning the master switch back on must reveal something even when the
    // user unchecked every track earlier.
    setHiddenStems([]);
  }, []);

  const downloadGp = async () => {
    const api = apiRef.current;
    if (!api?.score) return;
    const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
      api.score,
      api.settings,
    );
    const blob = new Blob([bytes.buffer as ArrayBuffer], {
      type: "application/octet-stream",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${exportBaseName(job, jobId)} - XDrumer 鼓谱.gp`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const exportPdf = useCallback(async () => {
    const api = apiRef.current;
    if (!api?.score || pdfBusy) return;
    setPdfBusy(true);
    setError(null);
    try {
      const blob = await renderScorePdf(api);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${exportBaseName(job, jobId)} - XDrumer 鼓谱.pdf`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) {
      setError(`生成 PDF 失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setPdfBusy(false);
    }
  }, [job, jobId, pdfBusy]);

  const stages = deriveStages(job);
  const eta = job?.eta;
  const canStart = Boolean(pendingFile) && !busy;

  const uploading = job?.stage === "upload" && job.status === "running";
  const stemHiddenCount = stems.filter((stem) => hiddenStems.includes(stem.name)).length;
  const allStemsHidden = stems.length > 0 && stemHiddenCount === stems.length;
  const stemMixerVisible = stems.length > 0 && !stemBarHidden && !allStemsHidden;
  const stemMenuSummary =
    stems.length === 0
      ? "无分轨"
      : stemBarHidden
        ? "试听已关"
        : allStemsHidden
          ? "全部隐藏"
          : stemHiddenCount > 0
            ? `隐藏 ${stemHiddenCount} 轨`
            : "全部显示";
  const statusMain =
    uploading && uploadPct > 0
      ? `上传中 ${uploadPct}%`
      : job?.status === "done"
        ? "处理完成"
        : job?.stageLabel && job.stageLabel !== STATUS_LABEL[job.status]
          ? job.stageLabel
          : (job?.message ?? (job ? STATUS_LABEL[job.status] : ""));
  const statusSub =
    job?.status === "done" ||
    job?.status === "error" ||
    job?.status === "interrupted" ||
    job?.status === "cancelled"
      ? ""
      : (job?.detail ??
        (job?.message && job.message !== statusMain ? job.message : ""));
  const playbackProgress =
    durationMs > 0 ? Math.min(100, Math.max(0, (positionMs / durationMs) * 100)) : 0;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">XD</span>
          <div className="brand-copy">
            <div className="brand-title">
              <h1>XDrumer</h1>
              <span className="local-badge">LOCAL</span>
            </div>
            <p>音频 → 鼓谱 → Guitar Pro</p>
          </div>
        </div>
        <div className="transport" aria-label="播放控制">
          <span
            className={`transport-time ${countInBeat > 0 ? "is-counting" : ""}`}
            style={{ "--progress": `${playbackProgress}%` } as CSSProperties}
            aria-live={countInBeat > 0 ? "polite" : "off"}
          >
            {countInBeat > 0 ? (
              <>
                预备 <b>{countInBeat}</b>
                <i>拍</i>
              </>
            ) : (
              <>
                {fmtDuration(positionMs / 1000)}
                <i>/</i>
                {fmtDuration(durationMs / 1000)}
              </>
            )}
          </span>
          <button
            type="button"
            className="transport-btn"
            title="回到开头"
            aria-label="回到开头"
            disabled={!score}
            onClick={() => {
              const api = apiRef.current;
              if (!api) return;
              cancelCountIn();
              api.stop();
              api.tickPosition = 0;
              setPositionMs(0);
            }}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M6 5h2v14H6zM20 5v14L9.5 12z" />
            </svg>
          </button>
          <button
            type="button"
            className={`transport-btn play ${playing ? "is-playing" : ""} ${
              countInBeat > 0 ? "is-counting" : ""
            }`}
            title={countInBeat > 0 ? "取消预备拍" : playing ? "暂停" : "播放"}
            aria-label={countInBeat > 0 ? "取消预备拍" : playing ? "暂停" : "播放"}
            disabled={!score}
            onClick={togglePlay}
          >
            {playing ? (
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M7 5h3.5v14H7zM13.5 5H17v14h-3.5z" />
              </svg>
            ) : (
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M8 5.2v13.6L19 12z" />
              </svg>
            )}
          </button>
          <button
            type="button"
            className="transport-btn"
            title="停止"
            aria-label="停止"
            disabled={!score}
            onClick={() => {
              cancelCountIn();
              apiRef.current?.stop();
              setPositionMs(0);
            }}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="6" y="6" width="12" height="12" rx="1.5" />
            </svg>
          </button>
          <span className="transport-divider" aria-hidden="true" />
          <button
            type="button"
            className={`transport-option ${metronome ? "active" : ""}`}
            aria-pressed={metronome}
            title={metronome ? "关闭节拍器" : "开启节拍器"}
            onClick={() => setMetronome((value) => !value)}
          >
            节拍器
          </button>
          <button
            type="button"
            className={`transport-option ${countIn ? "active" : ""}`}
            aria-pressed={countIn}
            title={countIn ? "关闭预备拍" : "开启预备拍"}
            onClick={() => setCountIn((value) => !value)}
          >
            预备拍
          </button>
          <button
            type="button"
            className={`transport-option ${looping ? "active" : ""}`}
            aria-pressed={looping}
            title={looping ? "关闭循环播放" : "开启循环播放"}
            onClick={() => setLooping((value) => !value)}
          >
            循环
          </button>
          <span className="transport-divider" aria-hidden="true" />
          <div className={`speed-menu ${speedOpen ? "open" : ""}`} ref={speedRef}>
            <button
              type="button"
              className={`speed-trigger ${speed !== 1 ? "is-modified" : ""} ${
                speedOpen ? "is-open" : ""
              }`}
              onClick={() => setSpeedOpen((open) => !open)}
              disabled={!score}
              aria-haspopup="listbox"
              aria-expanded={speedOpen}
              aria-label={`播放速度 ${speedLabel(speed)}`}
              title="播放速度"
            >
              <span className="speed-label">倍速</span>
              {speedLabel(speed)}
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="m6 9 6 6 6-6" />
              </svg>
            </button>
            {speedOpen && (
              <div className="speed-popover" role="listbox" aria-label="播放速度">
                {SPEED_OPTIONS.map((option) => (
                  <button
                    key={option}
                    type="button"
                    role="option"
                    aria-selected={option === speed}
                    className={option === speed ? "active" : ""}
                    onClick={() => {
                      setSpeed(option);
                      setSpeedOpen(false);
                    }}
                  >
                    {speedLabel(option)}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="top-actions">
          <button
            type="button"
            className="theme-toggle"
            onClick={() => setTheme((current) => (current === "dark" ? "light" : "dark"))}
            title={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
            aria-label={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
          >
            {theme === "dark" ? (
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <circle cx="12" cy="12" r="4" />
                <path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
              </svg>
            ) : (
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z" />
              </svg>
            )}
          </button>
          <div className={`export-menu ${exportOpen ? "open" : ""}`} ref={exportRef}>
            <button
              type="button"
              className="primary export-trigger"
              onClick={() => setExportOpen((open) => !open)}
              disabled={!score}
              aria-haspopup="menu"
              aria-expanded={exportOpen}
            >
              导出
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="m6 9 6 6 6-6" />
              </svg>
            </button>
            {exportOpen && (
              <div className="export-popover" role="menu" aria-label="导出格式">
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setExportOpen(false);
                    void downloadGp();
                  }}
                >
                  <span className="export-format">Guitar Pro 7</span>
                  <span className="export-ext">.gp</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  disabled={pdfBusy}
                  onClick={() => {
                    void exportPdf().then(() => setExportOpen(false));
                  }}
                >
                  <span className="export-format">
                    {pdfBusy ? "正在生成 PDF…" : "PDF 乐谱"}
                  </span>
                  <span className="export-ext">.pdf</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      <div className={`layout ${sidebarCollapsed ? "is-sidebar-collapsed" : ""}`}>
        <aside className={`sidebar ${sidebarCollapsed ? "is-collapsed" : ""}`}>
          <button
            type="button"
            className="sidebar-restore"
            title="展开侧栏"
            aria-label="展开侧栏"
            onClick={() => setSidebarCollapsed(false)}
          >
            »
          </button>
          <section className="panel">
            <input
              ref={fileInputRef}
              className="file-input"
              type="file"
              accept="audio/*"
              onChange={onFile}
              disabled={busy}
            />
            <div className="panel-head">
              <h2>项目</h2>
              <div className="panel-head-side">
                <span className="panel-hint">本机处理</span>
                <button
                  type="button"
                  className="panel-collapse"
                  title="收起侧栏"
                  aria-label="收起侧栏"
                  onClick={() => setSidebarCollapsed(true)}
                >
                  «
                </button>
              </div>
            </div>
            <div
              className={`dropzone ${busy ? "disabled" : ""}`}
              role="button"
              tabIndex={0}
              aria-label="选择音频文件"
              onClick={() => !busy && fileInputRef.current?.click()}
              onKeyDown={(e) => {
                if (!busy && (e.key === "Enter" || e.key === " ")) {
                  e.preventDefault();
                  fileInputRef.current?.click();
                }
              }}
              onDragOver={(e) => e.preventDefault()}
              onDrop={onDrop}
            >
              <svg className="dropzone-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 15V3m0 0L8 7m4-4 4 4M5 20h14" />
              </svg>
              <p className="dropzone-title">{pendingFile ? pendingFile.name : "拖入音频"}</p>
              <p className="hint">
                {pendingFile
                  ? `${fmtBytes(pendingFile.size)} · 点击更换文件`
                  : "mp3 / wav / flac · 点击也可以选择"}
              </p>
            </div>
            {error && <pre className="error">{error}</pre>}
          </section>

          <section className="panel jobs-panel">
            <div className="panel-head">
              <h2>任务</h2>
              <span className="panel-hint">{recentJobs.length}</span>
            </div>
            <div className="recent-scroll">
              {recentJobs.length > 0 ? (
                <div className="recent">
                  {recentJobs.map((item) => (
                    <div
                      key={item.id}
                      role="button"
                      tabIndex={0}
                      draggable={!isActiveJob(item)}
                      className={`recent-item ${item.status} ${
                        draggingJob === item.id ? "dragging" : ""
                      }`}
                      onClick={() => item.id && void restoreJob(item.id, item)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          if (item.id) void restoreJob(item.id, item);
                        }
                      }}
                      onDragStart={(event) => onJobDragStart(event, item)}
                      onDragEnd={() => setDraggingJob(null)}
                    >
                      <span className={`status-dot ${item.status}`} />
                      <span className="recent-copy">
                        <span className="recent-title">{item.title || item.id}</span>
                        <span className="recent-meta">
                          {STATUS_LABEL[item.status] ?? item.status}
                          {item.createdAt
                            ? ` · ${new Date(item.createdAt * 1000).toLocaleString()}`
                            : ""}
                        </span>
                      </span>
                      <span className="recent-actions">
                        <span className="recent-arrow" aria-hidden="true">
                          ›
                        </span>
                        <button
                          type="button"
                          className="recent-delete"
                          title={isActiveJob(item) ? "任务进行中，不能移入垃圾桶" : "移入垃圾桶"}
                          aria-label="移入垃圾桶"
                          disabled={isActiveJob(item)}
                          onClick={(event) => {
                            event.stopPropagation();
                            void requestTrash(item);
                          }}
                        >
                          <svg viewBox="0 0 24 24" aria-hidden="true">
                            <path d="M6 7h12M9 7V5h6v2M8 7l1 12h6l1-12" />
                          </svg>
                        </button>
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="muted jobs-empty">暂无任务</p>
              )}
            </div>
            <div
              className={`trash-bin ${trashActive ? "active" : ""} ${
                draggingJob ? "ready" : ""
              }`}
              onDragOver={(event) => {
                if (!event.dataTransfer.types.includes("application/x-xdrumer-job")) return;
                event.preventDefault();
                event.dataTransfer.dropEffect = "move";
                setTrashActive(true);
              }}
              onDragLeave={() => setTrashActive(false)}
              onDrop={onTrashDrop}
              role="button"
              tabIndex={0}
              onClick={() => {
                void refreshTrash();
                setTrashOpen(true);
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  void refreshTrash();
                  setTrashOpen(true);
                }
              }}
              title="拖到这里逻辑删除；点击查看并恢复垃圾桶"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10 11v5M14 11v5" />
              </svg>
              <span className="trash-copy">
                <strong>垃圾桶{trashJobs.length > 0 ? ` · ${trashJobs.length}` : ""}</strong>
                <span>
                  {draggingJob
                    ? "松手移入垃圾桶"
                    : trashJobs.length > 0
                      ? "点击查看并恢复"
                      : "拖动任务移入垃圾桶"}
                </span>
              </span>
              <span className="trash-open" aria-hidden="true">
                ›
              </span>
            </div>
          </section>
        </aside>

        <main className="workbench">
          <div className={`overview-grid ${railCollapsed ? "is-collapsed" : ""}`}>
            <button
              type="button"
              className="overview-restore"
              title="展开流程与乐谱详情"
              aria-label="展开流程与乐谱详情"
              onClick={() => setRailCollapsed(false)}
            >
              <span className="overview-restore-main">
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M6 10l6 6 6-6" />
                </svg>
                <strong>流程与乐谱详情</strong>
                {(busy || job) && (
                  <span className="overview-restore-status">
                    {busy
                      ? statusMain || "处理中"
                      : job?.status === "done"
                        ? "已完成"
                        : statusMain || ""}
                  </span>
                )}
              </span>
              <span className="overview-restore-hint">展开</span>
            </button>
            <section className="flow-card" aria-live="polite">
              <button
                className="primary start-button"
                type="button"
                onClick={startJob}
                disabled={!canStart}
              >
                {busy ? "处理中…" : "开始转谱"}
              </button>

              <div className="flow-body">
                <div className="flow-head">
                  <div className="pipeline-actions">
                    {job?.bpm != null && (
                      <span className="chip bpm">♪ {Number(job.bpm).toFixed(1)} BPM</span>
                    )}
                    {job?.status === "running" && eta != null && (
                      <span className="chip">
                        {eta <= 10 ? "即将完成" : `预计 ${fmtDuration(eta)}`}
                      </span>
                    )}
                    {job?.audioSeconds != null && (
                      <span className="chip">音频 {fmtDuration(job.audioSeconds)}</span>
                    )}
                    {job?.peakMemoryMB != null && (
                      <span className="chip">内存 {fmtMemory(job.peakMemoryMB)}</span>
                    )}
                    {job?.elapsed != null && (
                      <span className="chip">用时 {fmtStageDuration(job.elapsed)}</span>
                    )}
                    {jobId && (
                      <button className="log-toggle" type="button" onClick={toggleLog}>
                        任务日志
                      </button>
                    )}
                    {busy &&
                      jobId &&
                      (job?.status === "running" || job?.status === "queued") && (
                        <button
                          className="log-toggle cancel-job"
                          type="button"
                          onClick={() => void cancelJob()}
                          disabled={cancelling}
                        >
                          {cancelling ? "取消中…" : "取消任务"}
                        </button>
                      )}
                  </div>
                </div>

                <div className="flow-track">
                  <PipelineOverview stages={stages} job={job} />
                </div>

                {job?.status !== "done" && (statusMain || statusSub) && (
                  <div className="flow-status">
                    <span className="now-status">{statusMain || "处理中"}</span>
                    <span className="now-detail">{statusSub}</span>
                  </div>
                )}
                {job?.error && <pre className="error pipeline-error">{job.error}</pre>}
              </div>
            </section>

            <section className="score-card">
              <div className="rail-head">
                <div className="rail-tabs" role="tablist" aria-label="乐谱详情">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={railTab === "score"}
                    className={railTab === "score" ? "active" : ""}
                    onClick={() => setRailTab("score")}
                  >
                    乐谱信息
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={railTab === "settings"}
                    className={railTab === "settings" ? "active" : ""}
                    onClick={() => setRailTab("settings")}
                  >
                    设置
                  </button>
                </div>
                <button
                  type="button"
                  className="rail-collapse"
                  title="收起上方信息"
                  aria-label="收起上方信息"
                  onClick={() => setRailCollapsed(true)}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M6 14l6-6 6 6" />
                  </svg>
                </button>
              </div>

              {railTab === "score" ? (
                <div className="rail-section">
                  {score ? (
                    <>
                      <div className="song-fields">
                        <label className="song-field">
                          <span>歌曲名</span>
                          <input
                            value={titleDraft}
                            placeholder="未命名"
                            aria-label="歌曲名"
                            onChange={(e) => setTitleDraft(e.target.value)}
                            onBlur={() => void commitSongInfo()}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") e.currentTarget.blur();
                            }}
                          />
                        </label>
                        <label className="song-field">
                          <span>作者</span>
                          <input
                            value={artistDraft}
                            placeholder="未知艺术家"
                            aria-label="作者"
                            onChange={(e) => setArtistDraft(e.target.value)}
                            onBlur={() => void commitSongInfo()}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") e.currentTarget.blur();
                            }}
                          />
                        </label>
                      </div>
                      <div className="score-line is-drums">
                        <span className="score-stat">
                          <i>BPM</i>
                          <b>{Math.round(score.tempo)}</b>
                        </span>
                        <span className="score-stat">
                          <i>小节</i>
                          <b>{score.masterBars.length}</b>
                        </span>
                      </div>
                    </>
                  ) : pendingFile ? (
                    <p className="muted rail-empty">待开始 · 点击「开始转谱」</p>
                  ) : (
                    <p className="muted rail-empty">生成后显示乐谱信息</p>
                  )}
                </div>
              ) : (
                <div className="rail-section settings-panel">
                  <div className="settings-pair">
                    <div className="setting-field">
                      <span title="分轨显示与试听">分轨试听</span>
                      {stems.length > 0 ? (
                        <div className="stem-menu" ref={stemMenuRef}>
                          <button
                            type="button"
                            className={`stem-select ${stemMenuOpen ? "is-open" : ""}`}
                            onClick={() =>
                              stemMenuOpen ? closeStemMenu() : openStemMenu()
                            }
                            aria-haspopup="dialog"
                            aria-expanded={stemMenuOpen}
                            title="分轨显示与试听栏"
                          >
                            <span>{stemMenuSummary}</span>
                            <svg viewBox="0 0 24 24" aria-hidden="true">
                              <path d="m6 9 6 6 6-6" />
                            </svg>
                          </button>
                          {stemMenuOpen && (
                            <div
                              className="stem-popover"
                              role="dialog"
                              aria-label="分轨与试听"
                              style={{
                                left: stemMenuPos?.left ?? 0,
                                top: stemMenuPos?.top ?? 0,
                              }}
                            >
                              <div className="stem-popover-head">
                                <span>试听栏</span>
                                <button
                                  type="button"
                                  role="switch"
                                  aria-checked={stemMixerVisible}
                                  className={`stem-bar-switch ${stemMixerVisible ? "is-on" : ""}`}
                                  title={
                                    stemMixerVisible
                                      ? "隐藏整条分轨试听栏"
                                      : "显示整条分轨试听栏"
                                  }
                                  onClick={() => setStemMixerVisible(!stemMixerVisible)}
                                >
                                  <i aria-hidden="true" />
                                </button>
                              </div>
                              <div className="stem-popover-sep" aria-hidden="true" />
                              {stems.map((stem) => {
                                const visible = !hiddenStems.includes(stem.name);
                                return (
                                  <button
                                    key={stem.name}
                                    type="button"
                                    aria-pressed={visible}
                                    className={`stem-popover-item ${visible ? "" : "is-off"}`}
                                    onClick={() => toggleStemVisibility(stem.name)}
                                  >
                                    <span
                                      className={`stem-check ${visible ? "is-on" : ""}`}
                                      aria-hidden="true"
                                    >
                                      {visible ? "✓" : ""}
                                    </span>
                                    <span
                                      className="stem-dot"
                                      style={{
                                        background:
                                          STEM_COLORS[stem.name] ?? "var(--blue)",
                                      }}
                                      aria-hidden="true"
                                    />
                                    <span>{stem.label}</span>
                                  </button>
                                );
                              })}
                              <div className="stem-popover-sep" aria-hidden="true" />
                              <div className="stem-popover-foot">
                                <button type="button" onClick={showAllStems}>
                                  全部显示
                                </button>
                                <button type="button" onClick={hideAllStems}>
                                  全部隐藏
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      ) : (
                        <p className="muted settings-hint">生成分轨后可配置。</p>
                      )}
                    </div>

                    <div className="setting-field">
                      <span title="分轨乐谱联动">分轨乐谱联动</span>
                      <div
                        className="segmented setting-segmented"
                        role="group"
                        aria-label="分轨乐谱联动"
                      >
                        <button
                          type="button"
                          className={stemSync === "off" ? "active" : ""}
                          aria-pressed={stemSync === "off"}
                          title="关闭：试听不影响谱面"
                          onClick={() => setStemSync("off")}
                        >
                          关闭
                        </button>
                        <button
                          type="button"
                          className={stemSync === "scrub" ? "active" : ""}
                          aria-pressed={stemSync === "scrub"}
                          title="拖动定位：拖动波形才定位，播放时不跟随"
                          onClick={() => setStemSync("scrub")}
                        >
                          拖动
                        </button>
                        <button
                          type="button"
                          className={stemSync === "follow" ? "active" : ""}
                          aria-pressed={stemSync === "follow"}
                          title="跟随播放：拖动定位，并在试听播放时逐小节跟随"
                          onClick={() => setStemSync("follow")}
                        >
                          跟随
                        </button>
                      </div>
                    </div>
                  </div>
                  <div className="settings-pair">
                    <div className="setting-field is-wide">
                      <span title="试听播放使用的鼓组音色">鼓组音色</span>
                      <select
                        value={drumKitPref}
                        disabled={!score}
                        aria-label="鼓组音色"
                        title="自动按鼓点节奏与力度匹配；手动选择仅影响试听音色"
                        onChange={(event) => changeDrumKit(event.target.value)}
                      >
                        <option value="auto">
                          自动 · 推荐 {drumKitOption(recommendedDrumKit(job)).label}
                        </option>
                        {DRUM_KITS.map((kit) => (
                          <option key={kit.id} value={kit.id}>
                            {kit.label} · {kit.zh}
                          </option>
                        ))}
                      </select>
                      <p className="muted settings-hint kit-hint">
                        {drumKitPref === "auto"
                          ? job?.result?.drumKit?.reason || "按鼓点节奏与力度自动匹配鼓组"
                          : `当前 ${drumKitOption(resolveDrumKit(drumKitPref, job)).label} · 手动切换试听音色`}
                      </p>
                    </div>
                  </div>
                </div>
              )}
            </section>
          </div>

          {stemMixerVisible && jobId && (
            <StemMixer
              key={jobId}
              ref={stemMixerRef}
              jobId={jobId}
              stems={stems}
              hidden={hiddenStems}
              onError={setError}
              onSeek={handleStemSeek}
              onTime={handleStemTime}
              onPlay={() => {
                // Stem preview and score playback must not run together.
                apiRef.current?.pause();
                cancelCountIn();
              }}
            />
          )}

          <div ref={viewerRef} className={`viewer ${score ? "has-score" : "is-empty"}`}>
            <div ref={hostRef} className="alphaTab" />
            {!score && (
              <div className="empty">
                {job?.status === "done" ? (
                  <div className="hero drum-panel">
                    <h2>{scoreLoading ? "正在加载鼓谱…" : "鼓谱加载失败"}</h2>
                    {scoreLoadError ? (
                      <pre className="error drum-error">{scoreLoadError}</pre>
                    ) : (
                      <p className="hero-detail">正在读取鼓谱文件…</p>
                    )}
                    {!scoreLoading && (
                      <button
                        className="primary hero-button"
                        type="button"
                        onClick={() => jobId && void loadScore(jobId)}
                      >
                        重新加载
                      </button>
                    )}
                  </div>
                ) : pendingFile ? (
                  <p className="pending-note">
                    已选择 “{pendingFile.name}”，点上方「开始转谱」后开始处理。
                  </p>
                ) : busy ? (
                  <p className="pending-note">流程进行中，完成后自动显示乐谱。</p>
                ) : (
                  <div className="hero">
                    <div className="hero-art" aria-hidden="true">
                      {[14, 26, 40, 22, 48, 30, 18, 38, 24, 12].map((height, index) => (
                        <span key={index} style={{ height }} />
                      ))}
                    </div>
                    <p className="eyebrow">LOCAL DRUM TRANSCRIPTION</p>
                    <h2>导入一首歌，生成标准鼓谱</h2>
                    <p className="hero-detail">
                      分轨 → 鼓点识别 → 检测 BPM → 多声部鼓谱 → GP7 / PDF
                    </p>
                    <p className="hero-hint">
                      mp3 / wav / flac · 本机处理 · 长音频自动分段 · 4/4 · 16 分网格
                    </p>
                    <button
                      className="primary hero-button"
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      选择音频
                    </button>
                    <p className="hero-hint">或把文件拖到左侧“拖入音频”区域</p>
                  </div>
                )}
              </div>
            )}
          </div>
        </main>
      </div>

      {trashOpen && (
        <div
          className="log-modal"
          role="dialog"
          aria-modal="true"
          aria-label="垃圾桶"
          onClick={() => setTrashOpen(false)}
        >
          <div
            className="log-modal-card trash-modal-card"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="log-modal-head">
              <div>
                <p className="eyebrow">TRASH</p>
                <h2>垃圾桶</h2>
                <p className="log-modal-sub">
                  逻辑删除的任务会保留项目文件，恢复后可以直接继续使用。
                </p>
              </div>
              <button type="button" onClick={() => setTrashOpen(false)}>
                关闭
              </button>
            </div>
            <div className="trash-list">
              {trashJobs.length > 0 ? (
                trashJobs.map((item) => (
                  <div className="trash-row" key={item.id}>
                    <div className="trash-row-copy">
                      <strong>{item.title || item.id}</strong>
                      <span>
                        {STATUS_LABEL[item.status] ?? item.status}
                        {item.trashedAt
                          ? ` · 删除于 ${new Date(item.trashedAt * 1000).toLocaleString()}`
                          : ""}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="trash-restore"
                      onClick={() => void restoreTrashJob(item)}
                    >
                      恢复
                    </button>
                  </div>
                ))
              ) : (
                <p className="muted trash-empty">垃圾桶是空的</p>
              )}
            </div>
            <div className="trash-modal-foot">
              <span className="panel-hint">{trashJobs.length} 个逻辑删除任务</span>
              <button
                type="button"
                className="danger"
                disabled={trashJobs.length === 0}
                onClick={() => setConfirmClearTrash(true)}
              >
                清空垃圾桶
              </button>
            </div>
          </div>
        </div>
      )}

      {confirmClearTrash && (
        <div
          className="log-modal"
          role="dialog"
          aria-modal="true"
          aria-label="清空垃圾桶"
          onClick={() => setConfirmClearTrash(false)}
        >
          <div className="confirm-card" onClick={(event) => event.stopPropagation()}>
            <p className="eyebrow">EMPTY TRASH</p>
            <h2>清空垃圾桶？</h2>
            <p className="confirm-copy">
              将永久删除垃圾桶里的 {trashJobs.length} 个任务及其项目文件，无法恢复。
            </p>
            <div className="confirm-actions">
              <button type="button" onClick={() => setConfirmClearTrash(false)}>
                取消
              </button>
              <button type="button" className="danger" onClick={() => void emptyTrash()}>
                清空垃圾桶
              </button>
            </div>
          </div>
        </div>
      )}

      {logOpen && (
        <div
          className="log-modal"
          role="dialog"
          aria-modal="true"
          aria-label="任务日志"
          onClick={() => setLogOpen(false)}
        >
          <div className="log-modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="log-modal-head">
              <div>
                <p className="eyebrow">TASK LOG</p>
                <h2>{job?.title || jobId || "任务日志"}</h2>
                <p className="log-modal-sub">
                  {job ? STATUS_LABEL[job.status] : ""}
                  {jobId ? ` · ${jobId}` : ""}
                </p>
              </div>
              <div className="log-modal-actions">
                <button type="button" onClick={() => void copyLog()}>
                  {logCopied ? "已复制" : "复制"}
                </button>
                <button type="button" onClick={() => jobId && void loadLog(jobId)}>
                  刷新
                </button>
                <button
                  type="button"
                  className="primary"
                  onClick={() => setLogOpen(false)}
                >
                  关闭
                </button>
              </div>
            </div>
            <pre className="job-log modal-log">{logText || "（暂无日志）"}</pre>
          </div>
        </div>
      )}
    </div>
  );
}
