import { useCallback, useEffect, useRef, useState } from "react";
import * as alphaTab from "@coderline/alphatab";

type JobStatus = "queued" | "running" | "done" | "error" | "interrupted";
type StageStatus = "pending" | "running" | "success" | "failed" | "aborted" | "skipped";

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

type Job = {
  id?: string;
  status: JobStatus;
  title?: string;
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
  key?: string | null;
  requestedKey?: string | null;
  trashed?: boolean;
  trashedAt?: number;
  stages?: StageInfo[];
  result?: {
    title: string;
    gp: string;
    alphatex: string;
    midi: string;
    bpm?: number | null;
    key?: string | null;
  };
};

type HistoryItem = { note: any; fret: number; string: number };

const LAST_JOB_KEY = "xbass:lastJobId";
const THEME_KEY = "xbass:theme";
const KEY_PREFIX = "xbass:key:";
const STAVE_KEY = "xbass:staveProfile";

type StaveMode = "scoreTab" | "tab";
type RailTab = "score" | "note";

// The 12 natural-major keys the UI offers. `sig` matches alphaTab's
// KeySignature enum (circle of fifths, C = 0).
const MAJOR_KEYS: { name: string; pc: number; sig: number }[] = [
  { name: "C", pc: 0, sig: 0 },
  { name: "G", pc: 7, sig: 1 },
  { name: "D", pc: 2, sig: 2 },
  { name: "A", pc: 9, sig: 3 },
  { name: "E", pc: 4, sig: 4 },
  { name: "B", pc: 11, sig: 5 },
  { name: "F#", pc: 6, sig: 6 },
  { name: "C#", pc: 1, sig: 7 },
  { name: "F", pc: 5, sig: -1 },
  { name: "Bb", pc: 10, sig: -2 },
  { name: "Eb", pc: 3, sig: -3 },
  { name: "Ab", pc: 8, sig: -4 },
];

const KEY_BY_NAME = new Map(MAJOR_KEYS.map((item) => [item.name, item]));
const KEY_BY_SIG = new Map(MAJOR_KEYS.map((item) => [item.sig, item]));

function keyDelta(from: string, to: string): number {
  const a = KEY_BY_NAME.get(from);
  const b = KEY_BY_NAME.get(to);
  if (!a || !b) return 0;
  let delta = (b.pc - a.pc) % 12;
  if (delta > 6) delta -= 12;
  if (delta < -6) delta += 12;
  return delta;
}

function keyFromScore(score: any): string {
  const sig = score?.tracks?.[0]?.staves?.[0]?.bars?.[0]?.keySignature;
  return KEY_BY_SIG.get(sig)?.name ?? "C";
}

function keyStorage(jobId: string): string {
  return `${KEY_PREFIX}${jobId}`;
}

const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];

function noteName(midi: number): string {
  return `${NOTE_NAMES[((midi % 12) + 12) % 12]}${Math.floor(midi / 12) - 1}`;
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

function transposeScore(score: any, semitones: number) {
  if (!semitones) return;
  for (const track of score.tracks ?? []) {
    for (const staff of track.staves ?? []) {
      const tuning: number[] = staff.tuning ?? [];
      const capo = staff.capo ?? 0;
      for (const bar of staff.bars ?? []) {
        for (const voice of bar.voices ?? []) {
          for (const beat of voice.beats ?? []) {
            for (const note of beat.notes ?? []) {
              if (note.isPercussion) continue;
              const midi = note.realValue + semitones;
              if (!tuning.length) {
                // Pitched notes (non-stringed): keep it simple and move the
                // written octave/tone directly.
                note.octave = Math.floor(midi / 12) - 1;
                note.tone = ((midi % 12) + 12) % 12;
                continue;
              }
              let best: { string: number; fret: number; cost: number } | null = null;
              for (let stringNo = 1; stringNo <= tuning.length; stringNo += 1) {
                const open = capo + tuning[tuning.length - stringNo];
                const fret = midi - open;
                if (fret < 0 || fret > 24) continue;
                const cost =
                  Math.abs(fret - note.fret) * 0.5 +
                  (stringNo === note.string ? 0 : 0.75) +
                  fret * 0.01;
                if (!best || cost < best.cost) {
                  best = { string: stringNo, fret, cost };
                }
              }
              if (best) {
                note.string = best.string;
                note.fret = best.fret;
              } else {
                note.fret = Math.max(0, Math.min(24, note.fret + semitones));
              }
            }
          }
        }
      }
    }
  }
}

function applyKeySignature(score: any, keyName: string) {
  const meta = KEY_BY_NAME.get(keyName);
  if (!meta) return;
  for (const track of score.tracks ?? []) {
    for (const staff of track.staves ?? []) {
      for (const bar of staff.bars ?? []) {
        bar.keySignature = meta.sig;
        bar.keySignatureType = 0;
      }
    }
  }
}

const STATUS_LABEL: Record<JobStatus, string> = {
  queued: "排队中",
  running: "处理中",
  done: "完成",
  error: "失败",
  interrupted: "已中断",
};

const TERMINAL = new Set<JobStatus>(["done", "error", "interrupted"]);

const PIPELINE: { key: string; label: string }[] = [
  { key: "upload", label: "上传" },
  { key: "prepare", label: "准备" },
  { key: "transcribe", label: "转录 / 分轨" },
  { key: "beat", label: "检测 BPM" },
  { key: "midi", label: "指法转谱" },
  { key: "export", label: "导出 GP7" },
];

const STAGE_GROUP: Record<string, string> = {
  queued: "upload",
  upload: "upload",
  load: "prepare",
  audio: "prepare",
  transcribe: "transcribe",
  save: "transcribe",
  beat: "beat",
  midi: "midi",
  alphatex: "export",
  gp7: "export",
};

const GROUP_RANGES: Record<string, [number, number]> = {
  upload: [0, 3],
  prepare: [3, 10],
  transcribe: [10, 90],
  beat: [90, 93],
  midi: [93, 96],
  export: [96, 100],
};

function clampProgress(value?: number): number {
  if (value == null || !Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function deriveStages(
  job: Job | null,
  uploadPct = 0,
  uploadSeconds: number | null = null,
): StageInfo[] {
  if (job?.stages?.length) {
    return job.stages.map((stage) => {
      let next = stage;
      if (stage.key === "upload" && job.stage === "upload") {
        next = { ...next, status: "running", fraction: uploadPct };
      }
      if (stage.key === "upload" && uploadSeconds != null) {
        next = { ...next, duration: uploadSeconds };
      }
      return next;
    });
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
    } else if (key === current) {
      stageStatus =
        status === "error" ? "failed" : status === "interrupted" ? "aborted" : "running";
    } else if (progress >= hi) {
      stageStatus = "success";
    }

    const node: StageInfo = { key, label, status: stageStatus };
    if (stageStatus === "running") {
      node.fraction =
        key === "upload" && job.stage === "upload"
          ? uploadPct
          : Math.max(0, Math.min(100, ((progress - lo) / Math.max(0.1, hi - lo)) * 100));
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
  if (stage.status === "success") {
    const elapsed = fmtStageDuration(stage.duration);
    if (stage.key === "beat" && job?.bpm != null) {
      return elapsed ? `${Math.round(job.bpm)} BPM · ${elapsed}` : `${Math.round(job.bpm)} BPM`;
    }
    return elapsed || "完成";
  }
  if (stage.status === "failed") return "失败";
  if (stage.status === "aborted") return "中断";
  if (stage.status === "skipped") return "跳过";
  return "等待";
}

function PipelineOverview({ stages, job }: { stages: StageInfo[]; job: Job | null }) {
  return (
    <ol className={`pipeline ${job?.status ?? "queued"}`} aria-label="任务流程">
      {stages.map((stage, index) => (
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
            <span className="pipe-sub">{stageSub(stage, job)}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

function MiniPipeline({ job }: { job: Job }) {
  const stages = deriveStages(job);
  return (
    <span className="mini-pipe" aria-hidden="true">
      {stages.map((stage) => (
        <i key={stage.key} className={stage.status} title={stage.label} />
      ))}
    </span>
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

export default function App() {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const apiRef = useRef<any>(null);
  const pollRef = useRef<number | null>(null);
  const xhrRef = useRef<XMLHttpRequest | null>(null);
  const selectedRef = useRef<any>(null);
  const originalColorRef = useRef<any>(undefined);
  const historyRef = useRef<HistoryItem[]>([]);
  const jobRef = useRef<Job | null>(null);
  const jobIdRef = useRef<string | null>(null);
  const currentKeyRef = useRef("C");
  const lastPositionRef = useRef(0);

  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [recentJobs, setRecentJobs] = useState<Job[]>([]);
  const [trashJobs, setTrashJobs] = useState<Job[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [score, setScore] = useState<any>(null);
  const [selected, setSelected] = useState<any>(null);
  const [fret, setFret] = useState(0);
  const [string, setString] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [busy, setBusy] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [uploadSeconds, setUploadSeconds] = useState<number | null>(null);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [pendingKey, setPendingKey] = useState("auto");
  const [currentKey, setCurrentKey] = useState("C");
  const [logOpen, setLogOpen] = useState(false);
  const [logText, setLogText] = useState("");
  const [logCopied, setLogCopied] = useState(false);
  const [historyLen, setHistoryLen] = useState(0);
  const [positionMs, setPositionMs] = useState(0);
  const [durationMs, setDurationMs] = useState(0);
  const [confirmClearTrash, setConfirmClearTrash] = useState(false);
  const [trashOpen, setTrashOpen] = useState(false);
  const [trashActive, setTrashActive] = useState(false);
  const [draggingJob, setDraggingJob] = useState<string | null>(null);
  const [railTab, setRailTab] = useState<RailTab>("score");
  const [titleDraft, setTitleDraft] = useState("");
  const [artistDraft, setArtistDraft] = useState("");
  const [staveMode, setStaveMode] = useState<StaveMode>(() =>
    localStorage.getItem(STAVE_KEY) === "tab" ? "tab" : "scoreTab",
  );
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
    localStorage.setItem(STAVE_KEY, staveMode);
    const api = apiRef.current;
    if (!api) return;
    api.settings.display.staveProfile =
      staveMode === "tab" ? alphaTab.StaveProfile.Tab : alphaTab.StaveProfile.ScoreTab;
    try {
      api.updateSettings();
      if (api.score) api.render();
    } catch {
      // The renderer may be between loads; settings stay applied for next time.
    }
  }, [staveMode]);

  useEffect(() => {
    jobRef.current = job;
  }, [job]);

  useEffect(() => {
    jobIdRef.current = jobId;
  }, [jobId]);

  const selectNote = useCallback((note: any) => {
    const api = apiRef.current;
    if (selectedRef.current !== note) {
      if (selectedRef.current) {
        selectedRef.current.style.color = originalColorRef.current;
      }
      originalColorRef.current = note.style?.color;
      if (note.style) {
        note.style.color = new alphaTab.model.Color(220, 38, 38);
      }
    }
    selectedRef.current = note;
    setSelected(note);
    setRailTab("note");
    setFret(note.fret);
    setString(note.string);
    api?.render();
  }, []);

  useEffect(() => {
    if (!hostRef.current) return;

    const api = new alphaTab.AlphaTabApi(hostRef.current, {
      core: {
        fontDirectory: `${import.meta.env.BASE_URL}font/`,
        // Required for the noteMouseDown / noteMouseUp hit-testing events.
        includeNoteBounds: true,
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
        staveProfile:
          localStorage.getItem(STAVE_KEY) === "tab"
            ? alphaTab.StaveProfile.Tab
            : alphaTab.StaveProfile.ScoreTab,
      },
    } as any);

    apiRef.current = api;
    if (import.meta.env.DEV) {
      (window as any).__xbassApi = api;
    }
    applyScoreColors(api, document.documentElement.dataset.theme === "light" ? "light" : "dark");

    api.scoreLoaded.on((s: any) => {
      // Treat the loaded score as the source of truth for the key so that an
      // already-transposed edited GP is not shifted twice on reload.
      const baseKey = keyFromScore(s);
      const savedKey = jobIdRef.current
        ? localStorage.getItem(keyStorage(jobIdRef.current))
        : null;
      const targetKey = savedKey && KEY_BY_NAME.has(savedKey) ? savedKey : baseKey;
      if (targetKey !== baseKey) {
        transposeScore(s, keyDelta(baseKey, targetKey));
      }
      applyKeySignature(s, targetKey);
      // The settings-level value is not always copied into the loaded score;
      // set it on the score itself so every bar gets a number like Guitar Pro.
      s.stylesheet.barNumberDisplay = 0;
      if (s.stylesheet.scoreConfig) s.stylesheet.scoreConfig.barNumber = 0;
      if (s.stylesheet.tabConfig) s.stylesheet.tabConfig.barNumber = 0;
      currentKeyRef.current = targetKey;
      setCurrentKey(targetKey);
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
      });
    });
    api.playerStateChanged.on((args: any) =>
      setPlaying(args.state === alphaTab.synth.PlayerState.Playing),
    );
    api.playerPositionChanged.on((args: any) => {
      if (args.endTime) setDurationMs(args.endTime);
      // The position event fires very often; keep the React tree at ~8 fps.
      const now = performance.now();
      if (args.isSeek || now - lastPositionRef.current > 120) {
        lastPositionRef.current = now;
        setPositionMs(args.currentTime ?? 0);
      }
    });
    api.noteMouseDown.on((note: any) => selectNote(note));
    api.error.on((e: any) => setError(String(e)));

    return () => {
      api.destroy();
      apiRef.current = null;
      if (import.meta.env.DEV && (window as any).__xbassApi === api) {
        delete (window as any).__xbassApi;
      }
    };
  }, [selectNote]);

  useEffect(() => {
    if (import.meta.env.DEV) {
      (window as any).__xbassSelectNote = selectNote;
    }
    return () => {
      if (import.meta.env.DEV) {
        delete (window as any).__xbassSelectNote;
      }
    };
  }, [selectNote]);

  useEffect(() => {
    if (apiRef.current) {
      apiRef.current.playbackSpeed = speed;
    }
  }, [speed]);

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

  const loadProject = useCallback(async (id: string) => {
    const res = await fetch(`/api/projects/${id}/gp`);
    if (!res.ok) {
      setError(`加载 GP 失败：${res.status}`);
      return;
    }
    const bytes = new Uint8Array(await res.arrayBuffer());
    apiRef.current?.load(bytes);
  }, []);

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
            await loadProject(id);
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
    [loadProject, refreshRecent, stopPolling],
  );

  const restoreJob = useCallback(
    async (id: string, known?: Job) => {
      stopPolling();
      if (xhrRef.current) {
        xhrRef.current.abort();
        xhrRef.current = null;
      }
      jobIdRef.current = id;
      setJobId(id);
      setError(null);
      setLogOpen(false);
      setLogText("");
      localStorage.setItem(LAST_JOB_KEY, id);
      setPendingFile(null);
      setUploadSeconds(null);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setRailTab("score");
      setSelected(null);
      selectedRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);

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
        await loadProject(id);
      } else if (!TERMINAL.has(next.status)) {
        pollJob(id);
      }
    },
    [loadProject, pollJob, stopPolling],
  );

  const prepareFile = useCallback(
    (file: File) => {
      if (busy) return;
      stopPolling();
      apiRef.current?.stop();
      if (xhrRef.current) {
        xhrRef.current.abort();
        xhrRef.current = null;
      }
      setError(null);
      setPendingFile(file);
      setPendingKey("auto");
      setJob(null);
      setJobId(null);
      jobRef.current = null;
      jobIdRef.current = null;
      localStorage.removeItem(LAST_JOB_KEY);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setRailTab("score");
      setSelected(null);
      selectedRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);
      setBusy(false);
      setUploadPct(0);
      setUploadSeconds(null);
      setLogOpen(false);
      setLogText("");
    },
    [busy, stopPolling],
  );

  const startJob = useCallback(() => {
    if (!pendingFile || busy) return;
    const file = pendingFile;
    const key = pendingKey;
    const startedAt = performance.now();

    setError(null);
    setBusy(true);
    setUploadPct(0);
    setUploadSeconds(null);
    setScore(null);
    setPositionMs(0);
    setDurationMs(0);
    setRailTab("score");
    setSelected(null);
    selectedRef.current = null;
    historyRef.current = [];
    setHistoryLen(0);
    setLogOpen(false);
    setLogText("");
    setJobId(null);
    jobIdRef.current = null;
    setJob({
      status: "running",
      stage: "upload",
      stageLabel: "上传中",
      progress: 0,
      detail: `${file.name}${file.size ? ` · ${fmtBytes(file.size)}` : ""}`,
    });

    const fd = new FormData();
    fd.append("file", file);
    if (key !== "auto") fd.append("key", key);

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
      setUploadSeconds(Math.max(0, (performance.now() - startedAt) / 1000));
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
  }, [busy, pendingFile, pendingKey, pollJob, refreshRecent]);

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
    const file = e.target.files?.[0];
    if (file) prepareFile(file);
    e.target.value = "";
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (busy) return;
    const file = e.dataTransfer.files?.[0];
    if (file) prepareFile(file);
  };

  const toggleLog = () => {
    const next = !logOpen;
    setLogOpen(next);
    if (next && jobId) void loadLog(jobId);
  };

  const applyEdit = () => {
    const note = selectedRef.current;
    const api = apiRef.current;
    if (!note || !api) return;
    const maxString = note.beat?.voice?.bar?.staff?.tuning?.length ?? 4;
    const nextString = Math.max(1, Math.min(maxString, string));
    historyRef.current.push({ note, fret: note.fret, string: note.string });
    setHistoryLen(historyRef.current.length);
    note.fret = Math.max(0, Math.min(24, fret));
    note.string = nextString;
    setString(nextString);
    setFret(note.fret);
    api.render();
  };

  const undo = () => {
    const item = historyRef.current.pop();
    const api = apiRef.current;
    if (!item || !api) return;
    setHistoryLen(historyRef.current.length);
    item.note.fret = item.fret;
    item.note.string = item.string;
    setSelected(item.note);
    setFret(item.fret);
    setString(item.string);
    api.render();
  };

  const commitSongInfo = useCallback(async () => {
    const api = apiRef.current;
    if (!api?.score) return;
    const nextTitle = titleDraft.trim();
    const nextArtist = artistDraft.trim();
    if (nextTitle === (api.score.title ?? "") && nextArtist === (api.score.artist ?? "")) {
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
  }, [artistDraft, titleDraft]);

  const playFromNote = useCallback(() => {
    const api = apiRef.current;
    const note = selectedRef.current;
    if (!api?.score || !note) return;
    const tick = note.beat?.absolutePlaybackStart;
    api.stop();
    if (Number.isFinite(tick)) {
      api.tickPosition = tick;
    }
    api.play();
  }, []);

  const clearCurrentJob = useCallback(
    (id: string) => {
      if (jobIdRef.current !== id) return;
      stopPolling();
      apiRef.current?.stop();
      jobIdRef.current = null;
      setJobId(null);
      setJob(null);
      jobRef.current = null;
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setRailTab("score");
      setSelected(null);
      selectedRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);
      setCurrentKey("C");
      currentKeyRef.current = "C";
      setTitleDraft("");
      setArtistDraft("");
      localStorage.removeItem(LAST_JOB_KEY);
    },
    [stopPolling],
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
    const ids = trashJobs
      .map((item) => item.id)
      .filter((id): id is string => Boolean(id));
    try {
      const res = await fetch("/api/trash", { method: "DELETE" });
      if (!res.ok) {
        throw new Error((await res.text()) || `HTTP ${res.status}`);
      }
    } catch (e) {
      setError(`清空垃圾桶失败：${String(e)}`);
      return;
    }
    for (const id of ids) {
      localStorage.removeItem(keyStorage(id));
      clearCurrentJob(id);
    }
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
    event.dataTransfer.setData("application/x-xbass-job", item.id);
    setDraggingJob(item.id);
  };

  const onTrashDrop = (event: React.DragEvent) => {
    event.preventDefault();
    setTrashActive(false);
    setDraggingJob(null);
    const id = event.dataTransfer.getData("application/x-xbass-job");
    const item = recentJobs.find((entry) => entry.id === id);
    if (item) void requestTrash(item);
  };

  const changeKey = useCallback(
    (nextKey: string) => {
      if (!KEY_BY_NAME.has(nextKey)) return;
      const api = apiRef.current;
      if (!api?.score) {
        setPendingKey(nextKey);
        return;
      }
      const previous = currentKeyRef.current || keyFromScore(api.score);
      const delta = keyDelta(previous, nextKey);
      if (delta !== 0) transposeScore(api.score, delta);
      applyKeySignature(api.score, nextKey);
      currentKeyRef.current = nextKey;
      setCurrentKey(nextKey);
      const currentJob = jobIdRef.current;
      if (currentJob) {
        localStorage.setItem(keyStorage(currentJob), nextKey);
      }
      if (selectedRef.current) {
        setFret(selectedRef.current.fret);
        setString(selectedRef.current.string);
      }
      api.render();
    },
    [],
  );

  const downloadGp = async () => {
    const api = apiRef.current;
    if (!api?.score) return;
    const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
      api.score,
      api.settings,
    );
    if (jobId) {
      try {
        await fetch(`/api/projects/${jobId}/gp`, {
          method: "PUT",
          body: bytes as unknown as BodyInit,
        });
      } catch {
        // Download still works even if saving the edited copy fails.
      }
    }
    const blob = new Blob([bytes.buffer as ArrayBuffer], {
      type: "application/octet-stream",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `xbass-${jobId ?? "score"}.gp`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const maxString = selected?.beat?.voice?.bar?.staff?.tuning?.length ?? 4;
  const barNumber = selected ? selected.beat.voice.bar.index + 1 : null;

  const stages = deriveStages(job, uploadPct, uploadSeconds);
  const eta = job?.eta;
  const canStart = Boolean(pendingFile) && !busy;
  const statusMain =
    job?.status === "done"
      ? "处理完成"
      : job?.stageLabel && job.stageLabel !== STATUS_LABEL[job.status]
        ? job.stageLabel
        : (job?.message ?? (job ? STATUS_LABEL[job.status] : ""));
  const statusSub =
    job?.status === "error" || job?.status === "interrupted"
      ? ""
      : (job?.detail ?? (job?.message && job.message !== statusMain ? job.message : ""));

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">XB</span>
          <div className="brand-copy">
            <div className="brand-title">
              <h1>XBass</h1>
              <span className="local-badge">LOCAL</span>
            </div>
            <p>音频 → 贝斯谱 → Guitar Pro</p>
          </div>
        </div>
        <div className="transport" aria-label="播放控制">
          <span className="transport-time" aria-live="off">
            {fmtDuration(positionMs / 1000)}
            <i>/</i>
            {fmtDuration(durationMs / 1000)}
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
            className={`transport-btn play ${playing ? "is-playing" : ""}`}
            title={playing ? "暂停" : "播放"}
            aria-label={playing ? "暂停" : "播放"}
            disabled={!score}
            onClick={() => apiRef.current?.playPause()}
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
              apiRef.current?.stop();
              setPositionMs(0);
            }}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="6" y="6" width="12" height="12" rx="1.5" />
            </svg>
          </button>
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
          <button className="primary" onClick={downloadGp} disabled={!score}>
            导出 GP7
          </button>
        </div>
      </header>

      <div className="layout">
        <aside className="sidebar">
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
              <span className="panel-hint">本机处理</span>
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
              <p className="dropzone-title">
                {pendingFile ? pendingFile.name : "拖入音频"}
              </p>
              <p className="hint">
                {pendingFile
                  ? `${fmtBytes(pendingFile.size)} · 点击更换文件`
                  : "mp3 / wav / flac · 点击也可以选择"}
              </p>
            </div>
            {pendingFile && !busy && (
              <p className="hint pending-hint">
                选好调式后，点流程栏左侧的“开始转谱”。
              </p>
            )}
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
                        <MiniPipeline job={item} />
                      </span>
                      <span className="recent-actions">
                        <span className="recent-arrow" aria-hidden="true">
                          ›
                        </span>
                        <button
                          type="button"
                          className="recent-delete"
                          title={
                            isActiveJob(item) ? "任务进行中，不能移入垃圾桶" : "移入垃圾桶"
                          }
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
                if (!event.dataTransfer.types.includes("application/x-xbass-job")) return;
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
          <div className="overview-grid">
            <section className="flow-card" aria-live="polite">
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
                  {jobId && (
                    <button className="log-toggle" type="button" onClick={toggleLog}>
                      任务日志
                    </button>
                  )}
                </div>
              </div>

              <div className="flow-track">
                <button
                  className="primary start-button"
                  type="button"
                  onClick={startJob}
                  disabled={!canStart}
                >
                  {busy ? "处理中…" : "开始转谱"}
                </button>
                <PipelineOverview stages={stages} job={job} />
              </div>

              <div className="flow-status">
                <span className="now-status">
                  {statusMain || (busy ? "处理中" : pendingFile ? "待开始" : "等待任务")}
                </span>
                <span className="now-detail">{statusSub}</span>
              </div>
              {job?.error && <pre className="error pipeline-error">{job.error}</pre>}
            </section>

            <section className="score-card">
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
                  aria-selected={railTab === "note"}
                  className={railTab === "note" ? "active" : ""}
                  onClick={() => setRailTab("note")}
                  disabled={!score}
                >
                  选中音符
                  {selected && <i className="tab-dot" aria-hidden="true" />}
                </button>
              </div>

              {railTab === "score" ? (
                <div className="rail-section">
                  {score ? (
                    <>
                      <div className="song-fields">
                        <input
                          value={titleDraft}
                          placeholder="歌曲名"
                          aria-label="歌曲名"
                          onChange={(e) => setTitleDraft(e.target.value)}
                          onBlur={() => void commitSongInfo()}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") e.currentTarget.blur();
                          }}
                        />
                        <input
                          value={artistDraft}
                          placeholder="作者"
                          aria-label="作者"
                          onChange={(e) => setArtistDraft(e.target.value)}
                          onBlur={() => void commitSongInfo()}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") e.currentTarget.blur();
                          }}
                        />
                      </div>
                      <div className="score-line">
                        <span>
                          <b>{Math.round(score.tempo)}</b> BPM
                        </span>
                        <span>
                          <b>{score.masterBars.length}</b> 小节
                        </span>
                        <select
                          value={currentKey}
                          aria-label="调式"
                          onChange={(e) => changeKey(e.target.value)}
                        >
                          {MAJOR_KEYS.map((item) => (
                            <option key={item.name} value={item.name}>
                              {item.name} 大调
                            </option>
                          ))}
                        </select>
                      </div>
                    </>
                  ) : pendingFile ? (
                    <>
                      <p className="muted rail-empty">待开始 · 选好调式后开始</p>
                      <div className="score-line">
                        <select
                          value={pendingKey}
                          aria-label="调式"
                          onChange={(e) => setPendingKey(e.target.value)}
                          disabled={busy}
                        >
                          <option value="auto">原调（自动检测）</option>
                          {MAJOR_KEYS.map((item) => (
                            <option key={item.name} value={item.name}>
                              {item.name} 大调
                            </option>
                          ))}
                        </select>
                      </div>
                    </>
                  ) : (
                    <p className="muted rail-empty">生成后显示乐谱信息</p>
                  )}

                  <div className={`rail-speed ${score ? "" : "disabled"}`}>
                    <div className="rail-speed-head">
                      <span>播放速度</span>
                      <b>{speed.toFixed(1)}x</b>
                    </div>
                    <input
                      type="range"
                      min={0.5}
                      max={1.5}
                      step={0.1}
                      value={speed}
                      disabled={!score}
                      aria-label="播放速度"
                      onChange={(e) => setSpeed(Number(e.target.value))}
                    />
                  </div>
                </div>
              ) : (
                <div className="rail-section">
                  {selected ? (
                    <div className="inspector">
                      <div className="selected-line">
                        <strong>{noteName(selected.realValue)}</strong>
                        <span>
                          第 {barNumber} 小节 · 第 {selected.beat.index + 1} 拍
                        </span>
                      </div>
                      <div className="inspector-grid">
                        <label>
                          弦
                          <input
                            type="number"
                            min={1}
                            max={maxString}
                            value={string}
                            onChange={(e) => setString(Number(e.target.value))}
                          />
                        </label>
                        <label>
                          品
                          <input
                            type="number"
                            min={0}
                            max={24}
                            value={fret}
                            onChange={(e) => setFret(Number(e.target.value))}
                          />
                        </label>
                      </div>
                      <div className="row inspector-actions">
                        <button
                          type="button"
                          className="play-from-note"
                          onClick={playFromNote}
                        >
                          从该音播放
                        </button>
                        <button className="primary" onClick={applyEdit}>
                          应用
                        </button>
                        <button
                          type="button"
                          className="icon-button"
                          onClick={undo}
                          disabled={historyLen === 0}
                          title="撤销"
                          aria-label="撤销"
                        >
                          <svg viewBox="0 0 24 24" aria-hidden="true">
                            <path d="M3 2v6h6" />
                            <path d="M3.5 15a9 9 0 1 0 2.2-9.4L3 8" />
                          </svg>
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="muted rail-empty">
                      {score ? "点击谱面中的音符" : "生成乐谱后可编辑"}
                    </p>
                  )}
                </div>
              )}
            </section>
          </div>

          <div
            ref={viewerRef}
            className={`viewer ${score ? "has-score" : "is-empty"}`}
          >
            {score && (
              <div className="viewer-toolbar">
                <div className="segmented">
                  <button
                    type="button"
                    className={staveMode === "scoreTab" ? "active" : ""}
                    onClick={() => setStaveMode("scoreTab")}
                  >
                    谱 + 四线
                  </button>
                  <button
                    type="button"
                    className={staveMode === "tab" ? "active" : ""}
                    onClick={() => setStaveMode("tab")}
                  >
                    仅四线谱
                  </button>
                </div>
              </div>
            )}
            <div ref={hostRef} className="alphaTab" />
            {!score && (
              <div className="empty">
                {pendingFile ? (
                  <p className="pending-note">
                    已选择 “{pendingFile.name}”，点上方流程栏左侧的“开始转谱”后开始处理。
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
                    <p className="eyebrow">LOCAL TRANSCRIPTION</p>
                    <h2>导入一首歌，先出贝斯草稿</h2>
                    <p className="hero-detail">
                      mp3 / wav / flac · 本机处理 · 长音频自动分段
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
          <div className="log-modal-card trash-modal-card" onClick={(e) => e.stopPropagation()}>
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
                <button type="button" className="primary" onClick={() => setLogOpen(false)}>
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