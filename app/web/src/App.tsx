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

type DrumTaskStatus = "idle" | "queued" | "running" | "done" | "error" | "cancelled";

type DrumTask = {
  status: DrumTaskStatus;
  progress?: number;
  detail?: string;
  error?: string | null;
  available?: boolean;
  cancelRequested?: boolean;
  elapsed?: number;
  stats?: {
    notes?: number;
    bars?: number;
    bpm?: number;
    droppedUnsupported?: number;
    empty?: boolean;
    model?: string;
    elapsed?: number;
    composition?: Array<{ pitch: number; label: string; hits: number }>;
  } | null;
  gpUrl?: string;
  alphatexUrl?: string;
  midiUrl?: string;
};

type Job = {
  id?: string;
  status: JobStatus;
  title?: string;
  artist?: string;
  metaEditedAt?: number;
  drum?: DrumTask | null;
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
  separate?: boolean;
  inputMode?: "auto" | "stems";
  bpmInput?: string;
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
    bpm?: number | null;
    key?: string | null;
    keyMode?: string | null;
    sourceKey?: string | null;
    sourceKeyMode?: string | null;
    transposeSemitones?: number | null;
  };
};

type HistoryItem = { note: any; fret: number; string: number };

type StemInfo = {
  name: string;
  label: string;
  ext: string;
  bytes: number;
  lossless?: boolean;
};

const LAST_JOB_KEY = "xbass:lastJobId";
const SCORE_KEY_PREFIX = "xbass:score:";
const THEME_KEY = "xbass:theme";
const KEY_PREFIX = "xbass:key:";
const STAVE_KEY = "xbass:staveProfile";
const PLAYBACK_KEY = "xbass:playback";
const SIDEBAR_KEY = "xbass:sidebarCollapsed";
const RAIL_KEY = "xbass:railCollapsed";
const STEM_HIDDEN_KEY = "xbass:stemHidden";
const STEM_BAR_KEY = "xbass:stemBarHidden";
const STEM_SYNC_KEY = "xbass:stemSync";
const STEM_MENU_WIDTH = 212;
const PLAYBACK_VERSION = 2;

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

// Demucs/UVR/Moises all put "bass" somewhere in the stem filename; Chinese
// exports use 贝斯/低音. Only the bass stem is needed to skip separation.
const BASS_STEM_RE = /(^|[^a-z])(bass|bassline)([^a-z]|$)|贝斯|低音/i;

function fileStem(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(0, dot) : name;
}

function pickBassIndex(files: File[]): number {
  if (files.length <= 1) return 0;
  const named = files.findIndex((file) => BASS_STEM_RE.test(fileStem(file.name)));
  return named >= 0 ? named : 0;
}

// The note editor is still under development. Keep the implementation below
// intact but hide it until the remaining issues are fixed.
const NOTE_EDITOR_ENABLED = false;

type StaveMode = "scoreTab" | "tab";
type RailTab = "score" | "note" | "settings";

type PlaybackPrefs = {
  timbre: string;
  metronome: boolean;
  countIn: boolean;
  looping: boolean;
  speed: number;
};

// General MIDI bass programs (0-based) with clearly different sounds in the
// bundled Sonivox soundfont. Similar variants (picked/slap 2/synth 2) were
// dropped so the menu only keeps tones the user can actually tell apart.
const TIMBRES: { program: number; label: string }[] = [
  { program: 33, label: "指弹电贝斯" },
  { program: 32, label: "原声贝斯" },
  { program: 35, label: "无品贝斯" },
  { program: 36, label: "Slap 贝斯" },
  { program: 38, label: "合成贝斯" },
];

const TIMBRE_IDS = new Set(["auto", ...TIMBRES.map((item) => String(item.program))]);

const DEFAULT_PLAYBACK: PlaybackPrefs = {
  timbre: "33",
  metronome: false,
  countIn: false,
  looping: false,
  speed: 1,
};

function loadPlaybackPrefs(): PlaybackPrefs {
  try {
    const raw = localStorage.getItem(PLAYBACK_KEY);
    if (!raw) return { ...DEFAULT_PLAYBACK };
    const data = JSON.parse(raw) as Partial<PlaybackPrefs> & { version?: number };
    const savedTimbre = typeof data.timbre === "string" ? data.timbre : "";
    return {
      // Older builds exposed timbres that no longer exist; fall back to the
      // default instead of leaving the select with an unknown value.
      timbre: TIMBRE_IDS.has(savedTimbre) ? savedTimbre : DEFAULT_PLAYBACK.timbre,
      // Migration: older builds could leave the metronome enabled. Reset it
      // once, then keep respecting the user's explicit toggle.
      metronome: data.version === PLAYBACK_VERSION && data.metronome === true,
      countIn: data.countIn === true,
      looping: data.looping === true,
      speed: snapSpeed(
        typeof data.speed === "number" ? data.speed : DEFAULT_PLAYBACK.speed,
      ),
    };
  } catch {
    return { ...DEFAULT_PLAYBACK };
  }
}

const NOTE_HIGHLIGHT_COLOR = new alphaTab.model.Color(220, 38, 38);
const NOTE_HIGHLIGHT_ELEMENTS = [
  alphaTab.model.NoteSubElement.StandardNotationNoteHead,
  alphaTab.model.NoteSubElement.StandardNotationAccidentals,
  alphaTab.model.NoteSubElement.StandardNotationEffects,
  alphaTab.model.NoteSubElement.GuitarTabFretNumber,
  alphaTab.model.NoteSubElement.GuitarTabEffects,
];

type NoteHighlight = {
  note: any;
  hadStyle: boolean;
  colors: Map<number, any>;
};

function clearNoteHighlight(highlight: NoteHighlight | null) {
  if (!highlight) return;
  const style = highlight.note?.style;
  if (style?.colors) {
    for (const [element, color] of highlight.colors) {
      if (color == null) style.colors.delete(element);
      else style.colors.set(element, color);
    }
    if (!highlight.hadStyle && style.colors.size === 0) {
      highlight.note.style = undefined;
    }
  }
}

function applyNoteHighlight(note: any): NoteHighlight {
  // NoteStyle is optional in alphaTab; create it when the imported score
  // has none so the selected note can be highlighted without throwing.
  const hadStyle = Boolean(note.style);
  if (!note.style) note.style = new alphaTab.model.NoteStyle();
  const colors = new Map<number, any>();
  for (const element of NOTE_HIGHLIGHT_ELEMENTS) {
    colors.set(
      element,
      note.style.colors.has(element) ? note.style.colors.get(element) : null,
    );
    note.style.colors.set(element, NOTE_HIGHLIGHT_COLOR);
  }
  return { note, hadStyle, colors };
}

function playCountInClick(
  context: AudioContext,
  when: number,
  accent: boolean,
) {
  const level = 0.3;
  if (level <= 0) return;
  const oscillator = context.createOscillator();
  const gain = context.createGain();
  oscillator.type = "triangle";
  oscillator.frequency.setValueAtTime(accent ? 1320 : 880, when);
  gain.gain.setValueAtTime(0.0001, when);
  gain.gain.exponentialRampToValueAtTime(level, when + 0.004);
  gain.gain.exponentialRampToValueAtTime(0.0001, when + 0.07);
  oscillator.connect(gain);
  gain.connect(context.destination);
  oscillator.start(when);
  oscillator.stop(when + 0.09);
}

// Natural major and minor keys the UI offers. `sig` matches alphaTab's
// KeySignature enum (number of sharps/flats, not the tonic) and `mode` maps to
// KeySignatureType.Major/Minor.
type KeyMode = "major" | "minor";
type KeyOption = { id: string; root: string; mode: KeyMode; pc: number; sig: number };

const MAJOR_KEYS: KeyOption[] = [
  { id: "C", root: "C", mode: "major", pc: 0, sig: 0 },
  { id: "G", root: "G", mode: "major", pc: 7, sig: 1 },
  { id: "D", root: "D", mode: "major", pc: 2, sig: 2 },
  { id: "A", root: "A", mode: "major", pc: 9, sig: 3 },
  { id: "E", root: "E", mode: "major", pc: 4, sig: 4 },
  { id: "B", root: "B", mode: "major", pc: 11, sig: 5 },
  { id: "F#", root: "F#", mode: "major", pc: 6, sig: 6 },
  { id: "C#", root: "C#", mode: "major", pc: 1, sig: 7 },
  { id: "F", root: "F", mode: "major", pc: 5, sig: -1 },
  { id: "Bb", root: "Bb", mode: "major", pc: 10, sig: -2 },
  { id: "Eb", root: "Eb", mode: "major", pc: 3, sig: -3 },
  { id: "Ab", root: "Ab", mode: "major", pc: 8, sig: -4 },
];

const MINOR_KEYS: KeyOption[] = [
  { id: "Am", root: "A", mode: "minor", pc: 9, sig: 0 },
  { id: "Em", root: "E", mode: "minor", pc: 4, sig: 1 },
  { id: "Bm", root: "B", mode: "minor", pc: 11, sig: 2 },
  { id: "F#m", root: "F#", mode: "minor", pc: 6, sig: 3 },
  { id: "C#m", root: "C#", mode: "minor", pc: 1, sig: 4 },
  { id: "G#m", root: "G#", mode: "minor", pc: 8, sig: 5 },
  { id: "Ebm", root: "Eb", mode: "minor", pc: 3, sig: -6 },
  { id: "Bbm", root: "Bb", mode: "minor", pc: 10, sig: -5 },
  { id: "Dm", root: "D", mode: "minor", pc: 2, sig: -1 },
  { id: "Gm", root: "G", mode: "minor", pc: 7, sig: -2 },
  { id: "Cm", root: "C", mode: "minor", pc: 0, sig: -3 },
  { id: "Fm", root: "F", mode: "minor", pc: 5, sig: -4 },
];

const KEY_OPTIONS: KeyOption[] = [...MAJOR_KEYS, ...MINOR_KEYS];
const KEY_BY_NAME = new Map(KEY_OPTIONS.map((item) => [item.id, item]));
const KEY_BY_SIG_TYPE = new Map(
  KEY_OPTIONS.map((item) => [`${item.sig}:${item.mode === "minor" ? 1 : 0}`, item]),
);

function keyLabel(keyName: string): string {
  const meta = KEY_BY_NAME.get(keyName);
  if (!meta) return keyName;
  return `${meta.root} ${meta.mode === "minor" ? "小调" : "大调"}`;
}

// Stats store the detected key as `root` + mode ("D" / "minor"), while the UI
// uses ids like "D" / "Dm". Build the id without inventing a key that the list
// cannot render.
function keyIdFromParts(
  root?: string | null,
  mode?: string | null,
): string | null {
  if (!root) return null;
  const id = `${root}${mode === "minor" ? "m" : ""}`;
  return KEY_BY_NAME.has(id) ? id : null;
}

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
  const bar = score?.tracks?.[0]?.staves?.[0]?.bars?.[0];
  const sig = bar?.keySignature ?? 0;
  const type = bar?.keySignatureType === 1 ? 1 : 0;
  return KEY_BY_SIG_TYPE.get(`${sig}:${type}`)?.id ?? (type === 1 ? "Am" : "C");
}

function KeyOptions({
  mode,
  origin,
}: {
  mode?: KeyMode;
  origin?: string | null;
}) {
  const label = (item: KeyOption) =>
    `${item.root} ${item.mode === "minor" ? "小调" : "大调"}${
      item.id === origin ? "（原调）" : ""
    }`;
  // After a score is loaded the list only shows the 12 keys of the score's
  // mode. Before that (pending upload) no mode is known, so both groups stay.
  if (mode === "major" || mode === "minor") {
    const keys = mode === "major" ? MAJOR_KEYS : MINOR_KEYS;
    return (
      <>
        {keys.map((item) => (
          <option key={item.id} value={item.id}>
            {label(item)}
          </option>
        ))}
      </>
    );
  }
  return (
    <>
      <optgroup label="大调">
        {MAJOR_KEYS.map((item) => (
          <option key={item.id} value={item.id}>
            {label(item)}
          </option>
        ))}
      </optgroup>
      <optgroup label="小调">
        {MINOR_KEYS.map((item) => (
          <option key={item.id} value={item.id}>
            {label(item)}
          </option>
        ))}
      </optgroup>
    </>
  );
}

function keyStorage(jobId: string): string {
  return `${KEY_PREFIX}${jobId}`;
}

type ScoreId = "bass" | "drums";

type SelectedLocator = {
  track: number;
  staff: number;
  bar: number;
  voice: number;
  beat: number;
  note: number;
};

type ScoreSession = {
  positionMs: number;
  scrollTop: number;
  looping: boolean;
  selected: SelectedLocator | null;
};

function locateNote(score: any, note: any): SelectedLocator | null {
  if (!score || !note) return null;
  const tracks: any[] = score.tracks ?? [];
  for (let track = 0; track < tracks.length; track += 1) {
    const staves: any[] = tracks[track]?.staves ?? [];
    for (let staff = 0; staff < staves.length; staff += 1) {
      const bars: any[] = staves[staff]?.bars ?? [];
      for (let bar = 0; bar < bars.length; bar += 1) {
        const voices: any[] = bars[bar]?.voices ?? [];
        for (let voice = 0; voice < voices.length; voice += 1) {
          const beats: any[] = voices[voice]?.beats ?? [];
          for (let beat = 0; beat < beats.length; beat += 1) {
            const notes: any[] = beats[beat]?.notes ?? [];
            for (let noteIndex = 0; noteIndex < notes.length; noteIndex += 1) {
              if (notes[noteIndex] === note) {
                return { track, staff, bar, voice, beat, note: noteIndex };
              }
            }
          }
        }
      }
    }
  }
  return null;
}

function findLocatedNote(score: any, locator: SelectedLocator | null): any {
  if (!score || !locator) return null;
  return (
    score.tracks?.[locator.track]?.staves?.[locator.staff]?.bars?.[locator.bar]
      ?.voices?.[locator.voice]?.beats?.[locator.beat]?.notes?.[locator.note] ?? null
  );
}

function scoreStorage(jobId: string): string {
  return `${SCORE_KEY_PREFIX}${jobId}`;
}

function savedScoreChoice(jobId: string): ScoreId {
  try {
    return localStorage.getItem(scoreStorage(jobId)) === "drums" ? "drums" : "bass";
  } catch {
    return "bass";
  }
}

const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];

function noteName(midi: number): string {
  return `${NOTE_NAMES[((midi % 12) + 12) % 12]}${Math.floor(midi / 12) - 1}`;
}

function isActiveJob(item?: Job | null): boolean {
  return item?.status === "running" || item?.status === "queued";
}

function isDrumActive(item?: Job | null): boolean {
  return item?.drum?.status === "running" || item?.drum?.status === "queued";
}

function isJobBusy(item?: Job | null): boolean {
  return isActiveJob(item) || isDrumActive(item);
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

function savedStaveMode(): StaveMode {
  return localStorage.getItem(STAVE_KEY) === "tab" ? "tab" : "scoreTab";
}

function applyStaveMode(api: any, mode: StaveMode) {
  api.settings.display.staveProfile =
    mode === "tab" ? alphaTab.StaveProfile.Tab : alphaTab.StaveProfile.ScoreTab;
  // StaveProfile only filters renderers: staff.showStandardNotation stays true,
  // so TabRhythmMode.Automatic would wrongly hide tab rhythm in tab-only view.
  api.settings.notation.rhythmMode =
    mode === "tab"
      ? alphaTab.TabRhythmMode.ShowWithBars
      : alphaTab.TabRhythmMode.Automatic;
}

function applyDrumStaveMode(api: any) {
  // Drums render on the percussion standard staff only; the bass tab/score
  // preference never applies to them.
  api.settings.display.staveProfile = alphaTab.StaveProfile.Score;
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

type TimbreBase = {
  tracks: Array<{ playbackInfo: any; program: number }>;
  automations: Array<{ automation: any; value: number }>;
};

function forEachInstrumentAutomation(score: any, callback: (automation: any) => void) {
  for (const track of score?.tracks ?? []) {
    for (const staff of track.staves ?? []) {
      for (const bar of staff.bars ?? []) {
        for (const voice of bar.voices ?? []) {
          for (const beat of voice.beats ?? []) {
            for (const automation of beat.automations ?? []) {
              if (automation.type === alphaTab.model.AutomationType.Instrument) {
                callback(automation);
              }
            }
          }
        }
      }
    }
  }
}

function captureTimbreBase(score: any): TimbreBase {
  const base: TimbreBase = { tracks: [], automations: [] };
  for (const track of score?.tracks ?? []) {
    if (track.playbackInfo) {
      base.tracks.push({
        playbackInfo: track.playbackInfo,
        program: track.playbackInfo.program,
      });
    }
  }
  forEachInstrumentAutomation(score, (automation) => {
    base.automations.push({ automation, value: automation.value });
  });
  return base;
}

// alphaTab writes the first beat's instrument into a beat automation and the
// MIDI generator prefers that over track.playbackInfo.program. Updating both
// is the only way to make the timbre selector actually change the sound.
function applyTimbreToScore(score: any, program: number) {
  for (const track of score?.tracks ?? []) {
    if (track.playbackInfo) track.playbackInfo.program = program;
  }
  forEachInstrumentAutomation(score, (automation) => {
    automation.value = program;
  });
}

function restoreTimbreBase(base: TimbreBase | null) {
  if (!base) return;
  for (const entry of base.tracks) entry.playbackInfo.program = entry.program;
  for (const entry of base.automations) entry.automation.value = entry.value;
}

function applyKeySignature(score: any, keyName: string) {
  const meta = KEY_BY_NAME.get(keyName);
  if (!meta) return;
  for (const track of score.tracks ?? []) {
    for (const staff of track.staves ?? []) {
      for (const bar of staff.bars ?? []) {
        bar.keySignature = meta.sig;
        bar.keySignatureType = meta.mode === "minor" ? 1 : 0;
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
  cancelled: "已取消",
};

const TERMINAL = new Set<JobStatus>(["done", "error", "interrupted", "cancelled"]);

const PIPELINE: { key: string; label: string }[] = [
  { key: "separate", label: "分轨" },
  { key: "transcribe", label: "转录" },
  { key: "beat", label: "检测 BPM" },
  { key: "midi", label: "指法转谱" },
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
      node.fraction = Math.max(0, Math.min(100, ((progress - lo) / Math.max(0.1, hi - lo)) * 100));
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
      return elapsed ? `${Math.round(job.bpm)} BPM · ${elapsed}` : `${Math.round(job.bpm)} BPM`;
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

// Export files carry the uploaded track's name plus an "xbass" marker so they
// stay recognisable next to the source audio.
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
    const visible = chunks.filter((chunk) => chunk.inner && chunk.width > 0 && chunk.height > 0);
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
  const selectedRef = useRef<any>(null);
  const highlightRef = useRef<{
    note: any;
    hadStyle: boolean;
    colors: Map<number, any>;
  } | null>(null);
  const barSyncRef = useRef<number | null>(null);
  const barHighlightRef = useRef<HTMLDivElement | null>(null);
  const historyRef = useRef<HistoryItem[]>([]);
  const jobRef = useRef<Job | null>(null);
  const jobIdRef = useRef<string | null>(null);
  const currentKeyRef = useRef("C");
  const lastPositionRef = useRef(0);
  const timbreBaseRef = useRef<TimbreBase | null>(null);
  const countInTimersRef = useRef<number[]>([]);
  const countInAudioRef = useRef<AudioContext | null>(null);
  const countInTokenRef = useRef(0);
  const activeScoreRef = useRef<ScoreId>("bass");
  const loadedScoreRef = useRef<ScoreId | null>(null);
  const loadingScoreRef = useRef<ScoreId | null>(null);
  const scoreRequestRef = useRef(0);
  const scoreSessionsRef = useRef<Record<ScoreId, ScoreSession | null>>({
    bass: null,
    drums: null,
  });
  const pendingRestoreRef = useRef<{
    scoreId: ScoreId;
    positionMs: number;
    scrollTop: number;
    positionApplied: boolean;
    expiresAt: number;
  } | null>(null);
  const staveModeRef = useRef<StaveMode>("scoreTab");
  const initialLoopingRef = useRef(loadPlaybackPrefs().looping);

  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [recentJobs, setRecentJobs] = useState<Job[]>([]);
  const [trashJobs, setTrashJobs] = useState<Job[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [activeScore, setActiveScore] = useState<ScoreId>("bass");
  const [scoreLoading, setScoreLoading] = useState(false);
  const [scoreLoadError, setScoreLoadError] = useState<string | null>(null);
  const [drumActionError, setDrumActionError] = useState<string | null>(null);
  const [drumActionBusy, setDrumActionBusy] = useState(false);
  const drumActionRef = useRef(false);
  const [score, setScore] = useState<any>(null);
  const [selected, setSelected] = useState<any>(null);
  const [fret, setFret] = useState(0);
  const [string, setString] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(() => loadPlaybackPrefs().speed);
  const [timbre, setTimbre] = useState(() => loadPlaybackPrefs().timbre);
  const timbreRef = useRef(timbre);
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
  const [pendingKey, setPendingKey] = useState("auto");
  const [inputMode, setInputMode] = useState<"auto" | "bass">("auto");
  const [stemFiles, setStemFiles] = useState<File[]>([]);
  const [bassIndex, setBassIndex] = useState(0);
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
  const stemMixerRef = useRef<StemMixerHandle | null>(null);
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
  const [staveMode, setStaveMode] = useState<StaveMode>(savedStaveMode);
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
    staveModeRef.current = staveMode;
    localStorage.setItem(STAVE_KEY, staveMode);
    const api = apiRef.current;
    if (!api || activeScoreRef.current === "drums") return;
    applyStaveMode(api, staveMode);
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
    if (!NOTE_EDITOR_ENABLED) return;
    const api = apiRef.current;
    if (selectedRef.current !== note) {
      clearNoteHighlight(highlightRef.current);
      highlightRef.current = applyNoteHighlight(note);
    }
    selectedRef.current = note;
    setSelected(note);
    if (activeScoreRef.current !== "drums") setRailTab("note");
    setFret(note.fret ?? 0);
    setString(note.string ?? 1);
    api?.render();
  }, []);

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
        element.className = "xbass-bar-highlight";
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
      if (
        !api?.score ||
        !loadedScoreRef.current ||
        loadedScoreRef.current !== activeScoreRef.current
      ) {
        return;
      }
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
      if (
        !api?.score ||
        !loadedScoreRef.current ||
        loadedScoreRef.current !== activeScoreRef.current
      ) {
        return;
      }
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
    if (
      !api?.score ||
      !loadedScoreRef.current ||
      loadedScoreRef.current !== activeScoreRef.current
    ) {
      return;
    }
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
    if (
      !api?.score ||
      !loadedScoreRef.current ||
      loadedScoreRef.current !== activeScoreRef.current
    ) {
      return;
    }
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
  // shortcut always means play/pause. Native selects are blurred after a mouse
  // pick below, so Space reaches this handler again.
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
      // Another capture-stage handler may already have dealt with the event.
      if (event.defaultPrevented) return;
      // Modal overlays (trash / log / confirms) own the keyboard while they are
      // open. Non-modal menus such as the stem popover must not block playback.
      if (document.querySelector('[aria-modal="true"]')) return;
      if (
        !apiRef.current?.score ||
        !loadedScoreRef.current ||
        loadedScoreRef.current !== activeScoreRef.current
      ) {
        return;
      }
      event.preventDefault();
      // Capture phase: stop a focused task card / button from also acting on
      // Space, so the shortcut always means play/pause.
      event.stopPropagation();
      togglePlay();
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [togglePlay]);

  // macOS keeps focus on a native <select> after a mouse pick, so the next
  // Space opens the option list instead of playing. Drop focus once the value
  // was committed with the pointer; keyboard use (tab + Space) stays untouched.
  useEffect(() => {
    let pointerSelect: HTMLSelectElement | null = null;
    const onPointerDown = (event: PointerEvent) => {
      pointerSelect =
        event.target instanceof Element
          ? (event.target.closest("select") as HTMLSelectElement | null)
          : null;
    };
    const onChange = (event: Event) => {
      if (!(event.target instanceof HTMLSelectElement)) return;
      if (event.target !== pointerSelect) return;
      pointerSelect = null;
      // The native option list is already closed when the change lands.
      event.target.blur();
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("change", onChange, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("change", onChange, true);
    };
  }, []);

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
  // job is done so old projects (no stems) simply show nothing.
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

    const savedStave = savedStaveMode();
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
          savedStave === "tab"
            ? alphaTab.StaveProfile.Tab
            : alphaTab.StaveProfile.ScoreTab,
      },
      notation: {
        rhythmMode:
          savedStave === "tab"
            ? alphaTab.TabRhythmMode.ShowWithBars
            : alphaTab.TabRhythmMode.Automatic,
      },
    } as any);

    apiRef.current = api;
    if (import.meta.env.DEV) {
      (window as any).__xbassApi = api;
    }
    applyScoreColors(api, document.documentElement.dataset.theme === "light" ? "light" : "dark");

    api.scoreLoaded.on((s: any) => {
      const loadedScoreId = loadingScoreRef.current;
      // A newer switch may have started while the old GP was still decoding.
      if (!loadedScoreId || loadedScoreId !== activeScoreRef.current) return;
      const isDrums = loadedScoreId === "drums";
      // A new score invalidates any bar highlight from the previous project.
      clearBarHighlight();
      // Shared title/artist edits are stored on the job so both scores agree.
      const currentJob = jobRef.current;
      if (currentJob?.metaEditedAt) {
        if (typeof currentJob.title === "string") s.title = currentJob.title;
        if (typeof currentJob.artist === "string") s.artist = currentJob.artist;
      }
      if (!isDrums) {
        // The score is loaded before the player generates its MIDI, so applying
        // the saved timbre here is enough for playback to pick it up.
        const tracks: any[] = s.tracks ?? [];
        if (tracks.length > 0) {
          // Remember the score's own timbre so "跟随乐谱" can restore it.
          timbreBaseRef.current = captureTimbreBase(s);
          if (timbreRef.current !== "auto") {
            const program = Number(timbreRef.current);
            if (Number.isFinite(program)) applyTimbreToScore(s, program);
          }
        }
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
        currentKeyRef.current = targetKey;
        setCurrentKey(targetKey);
        applyStaveMode(api, staveModeRef.current);
      } else {
        applyDrumStaveMode(api);
      }
      // The settings-level value is not always copied into the loaded score;
      // set it on the score itself so every bar gets a number like Guitar Pro.
      s.stylesheet.barNumberDisplay = 0;
      if (s.stylesheet.scoreConfig) s.stylesheet.scoreConfig.barNumber = 0;
      if (s.stylesheet.tabConfig) s.stylesheet.tabConfig.barNumber = 0;
      const session = scoreSessionsRef.current[loadedScoreId] ?? {
        positionMs: 0,
        scrollTop: 0,
        looping: initialLoopingRef.current,
        selected: null,
      };
      scoreSessionsRef.current[loadedScoreId] = session;
      pendingRestoreRef.current = {
        scoreId: loadedScoreId,
        positionMs: session.positionMs,
        scrollTop: session.scrollTop,
        positionApplied: false,
        expiresAt: Date.now() + 1600,
      };
      api.isLooping = session.looping;
      setLooping(session.looping);
      loadedScoreRef.current = loadedScoreId;
      loadingScoreRef.current = null;
      setScoreLoading(false);
      setScoreLoadError(null);
      setPositionMs(session.positionMs);
      setDurationMs(scoreDurationMs(s));
      setTitleDraft(s.title ?? "");
      setArtistDraft(s.artist ?? "");
      const restoredNote = findLocatedNote(s, session.selected);
      if (restoredNote) {
        highlightRef.current = applyNoteHighlight(restoredNote);
        selectedRef.current = restoredNote;
        setSelected(restoredNote);
        setFret(restoredNote.fret ?? 0);
        setString(restoredNote.string ?? 1);
      } else {
        highlightRef.current = null;
        selectedRef.current = null;
        setSelected(null);
      }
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
      const restoreScroll = () => {
        const restore = pendingRestoreRef.current;
        if (
          restore?.scoreId === loadedScoreId &&
          activeScoreRef.current === loadedScoreId &&
          loadedScoreRef.current === loadedScoreId &&
          viewerRef.current
        ) {
          viewerRef.current.scrollTop = restore.scrollTop;
        }
      };
      window.requestAnimationFrame(() => {
        try {
          api.render();
        } catch {
          // The renderer may still be shutting down; the next load retries.
        }
        restoreScroll();
      });
      // Fonts and lazy layout chunks can grow the score after the first frame;
      // re-apply the saved scroll position a few times while the load settles.
      for (const delay of [80, 220, 450, 800]) {
        window.setTimeout(restoreScroll, delay);
      }
      window.setTimeout(() => {
        const restore = pendingRestoreRef.current;
        if (restore?.scoreId === loadedScoreId && Date.now() >= restore.expiresAt) {
          pendingRestoreRef.current = null;
        }
      }, 1700);
    });
    api.playerStateChanged.on((args: any) => {
      const isPlaying = args.state === alphaTab.synth.PlayerState.Playing;
      // Once the score player runs, its own bar cursor takes over.
      if (isPlaying) clearBarHighlight();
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
    if (NOTE_EDITOR_ENABLED) {
      api.noteMouseDown.on((note: any) => selectNote(note));
    }
    api.error.on((e: any) => setError(String(e)));
    // A re-render (theme, stave profile, edited note) changes the layout, so
    // keep the bar highlight glued to the freshly rendered bounds.
    api.renderFinished.on(() => {
      const pending = barSyncRef.current;
      if (pending != null) placeBarHighlight(api, pending, false);
      const restore = pendingRestoreRef.current;
      if (
        restore &&
        restore.scoreId === activeScoreRef.current &&
        loadedScoreRef.current === restore.scoreId
      ) {
        if (!restore.positionApplied) {
          try {
            api.timePosition = Math.max(0, restore.positionMs);
            setPositionMs(Math.max(0, restore.positionMs));
            restore.positionApplied = true;
          } catch {
            // The player may still be preparing the new MIDI.
          }
        }
        if (viewerRef.current) {
          viewerRef.current.scrollTop = restore.scrollTop;
        }
        if (Date.now() >= restore.expiresAt) {
          pendingRestoreRef.current = null;
        }
      }
    });

    return () => {
      clearBarHighlight();
      api.destroy();
      apiRef.current = null;
      if (import.meta.env.DEV && (window as any).__xbassApi === api) {
        delete (window as any).__xbassApi;
      }
    };
  }, [clearBarHighlight, placeBarHighlight, selectNote]);

  useEffect(() => {
    if (import.meta.env.DEV) {
      (window as any).__xbassSelectNote = selectNote;
      (window as any).__xbassNoteEditorEnabled = NOTE_EDITOR_ENABLED;
    }
    return () => {
      if (import.meta.env.DEV) {
        delete (window as any).__xbassSelectNote;
        delete (window as any).__xbassNoteEditorEnabled;
      }
    };
  }, [selectNote]);

  useEffect(() => {
    if (apiRef.current) {
      apiRef.current.playbackSpeed = speed;
    }
  }, [speed]);

  useEffect(() => {
    timbreRef.current = timbre;
  }, [timbre]);

  useEffect(() => {
    localStorage.setItem(
      PLAYBACK_KEY,
      JSON.stringify({
        version: PLAYBACK_VERSION,
        timbre,
        metronome,
        countIn,
        looping,
        speed,
      }),
    );
  }, [timbre, metronome, countIn, looping, speed]);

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
    const onPointerDown = (event: MouseEvent) => {      if (!stemMenuRef.current?.contains(event.target as Node)) setStemMenuOpen(false);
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

  const getScoreSession = useCallback((scoreId: ScoreId): ScoreSession => {
    let session = scoreSessionsRef.current[scoreId];
    if (!session) {
      session = {
        positionMs: 0,
        scrollTop: 0,
        looping: initialLoopingRef.current,
        selected: null,
      };
      scoreSessionsRef.current[scoreId] = session;
    }
    return session;
  }, []);

  const rememberScoreSession = useCallback(
    (scoreId: ScoreId, loopingValue: boolean) => {
      const session = getScoreSession(scoreId);
      session.looping = loopingValue;
      if (loadedScoreRef.current === scoreId) {
        const api = apiRef.current;
        const position = api?.score ? Number(api.timePosition) : Number.NaN;
        if (Number.isFinite(position)) {
          session.positionMs = Math.max(0, position);
        }
        if (viewerRef.current) {
          session.scrollTop = Math.max(0, viewerRef.current.scrollTop);
        }
        session.selected = api?.score
          ? locateNote(api.score, selectedRef.current)
          : null;
      }
    },
    [getScoreSession],
  );

  const loadScore = useCallback(async (id: string, scoreId: ScoreId) => {
    const token = ++scoreRequestRef.current;
    setScore(null);
    setSelected(null);
    selectedRef.current = null;
    highlightRef.current = null;
    loadedScoreRef.current = null;
    loadingScoreRef.current = null;
    setScoreLoading(true);
    setScoreLoadError(null);
    try {
      const url =
        scoreId === "drums"
          ? `/api/projects/${encodeURIComponent(id)}/scores/drums/gp`
          : `/api/projects/${encodeURIComponent(id)}/gp`;
      const res = await fetch(url);
      if (!res.ok) {
        throw new Error((await res.text()) || `HTTP ${res.status}`);
      }
      const bytes = new Uint8Array(await res.arrayBuffer());
      if (token !== scoreRequestRef.current || activeScoreRef.current !== scoreId) {
        return;
      }
      const api = apiRef.current;
      if (!api) throw new Error("谱面渲染器未就绪");
      loadingScoreRef.current = scoreId;
      api.load(bytes);
    } catch (e) {
      if (token !== scoreRequestRef.current) return;
      loadingScoreRef.current = null;
      loadedScoreRef.current = null;
      setScoreLoading(false);
      const message = e instanceof Error ? e.message : String(e);
      setScoreLoadError(message);
      setError(`加载${scoreId === "drums" ? "鼓谱" : "贝斯谱"}失败：${message}`);
    }
  }, []);

  const openScoreForJob = useCallback(
    async (id: string, data: Job) => {
      scoreRequestRef.current += 1;
      const drum = data.drum;
      const canChooseDrums = Boolean(
        drum && (drum.status === "done" || drum.available),
      );
      const target: ScoreId =
        data.status === "done" &&
        savedScoreChoice(id) === "drums" &&
        canChooseDrums
          ? "drums"
          : "bass";
      activeScoreRef.current = target;
      setActiveScore(target);
      if (data.status !== "done") return;
      if (target === "bass" || drum?.status === "done") {
        await loadScore(id, target);
      } else {
        const session = getScoreSession(target);
        setLooping(session.looping);
        setPositionMs(session.positionMs);
        setDurationMs(0);
      }
    },
    [getScoreSession, loadScore],
  );

  const changeScore = useCallback(
    (next: ScoreId) => {
      const id = jobIdRef.current;
      const data = jobRef.current;
      if (!id || !data || data.status !== "done") return;
      if (next === activeScoreRef.current) return;
      const drum = data.drum;
      if (next === "drums" && !(drum?.status === "done" || drum?.available)) {
        return;
      }
      const current = activeScoreRef.current;
      rememberScoreSession(current, looping);
      if (loadedScoreRef.current === current) {
        cancelCountIn();
        apiRef.current?.pause();
        apiRef.current?.stop();
        clearBarHighlight();
        setPlaying(false);
      }
      const targetSession = getScoreSession(next);
      activeScoreRef.current = next;
      loadedScoreRef.current = null;
      loadingScoreRef.current = null;
      pendingRestoreRef.current = null;
      scoreRequestRef.current += 1;
      historyRef.current = [];
      setHistoryLen(0);
      highlightRef.current = null;
      setActiveScore(next);
      setScore(null);
      setSelected(null);
      selectedRef.current = null;
      setScoreLoading(false);
      setScoreLoadError(null);
      setDrumActionError(null);
      if (next === "drums" && railTab === "note") setRailTab("score");
      setLooping(targetSession.looping);
      try {
        localStorage.setItem(scoreStorage(id), next);
      } catch {
        // Storage is best-effort.
      }
      if (next === "bass" || drum?.status === "done") {
        void loadScore(id, next);
      } else {
        setPositionMs(targetSession.positionMs);
        setDurationMs(0);
      }
    },
    [
      cancelCountIn,
      clearBarHighlight,
      getScoreSession,
      loadScore,
      looping,
      railTab,
      rememberScoreSession,
    ],
  );

  const refreshCurrentJob = useCallback(async (id: string): Promise<Job | null> => {
    try {
      const res = await fetchWithTimeout(
        `/api/jobs/${encodeURIComponent(id)}`,
        {},
        8000,
      );
      if (!res.ok) return null;
      const next = (await res.json()) as Job;
      if (jobIdRef.current !== id) return next;
      jobRef.current = next;
      setJob(next);
      return next;
    } catch {
      return null;
    }
  }, []);

  const startDrumJob = useCallback(async () => {
    const id = jobIdRef.current;
    if (!id || drumActionRef.current) return;
    drumActionRef.current = true;
    setDrumActionBusy(true);
    setDrumActionError(null);
    setError(null);
    try {
      const res = await fetchWithTimeout(
        `/api/jobs/${encodeURIComponent(id)}/drums`,
        { method: "POST" },
      );
      if (!res.ok) {
        const raw = await res.text();
        let detail = raw;
        try {
          const parsed = JSON.parse(raw) as { detail?: string };
          if (parsed?.detail) detail = parsed.detail;
        } catch {
          // Keep the raw body.
        }
        throw new Error(detail || `HTTP ${res.status}`);
      }
      const data = (await res.json()) as { drum?: DrumTask };
      if (data?.drum && jobIdRef.current === id) {
        setJob((current) => {
          if (!current || jobIdRef.current !== id) return current;
          const next = { ...current, drum: data.drum as DrumTask };
          jobRef.current = next;
          return next;
        });
      } else {
        await refreshCurrentJob(id);
      }
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      setDrumActionError(message);
      setError(`生成鼓谱失败：${message}`);
      void refreshCurrentJob(id);
    } finally {
      drumActionRef.current = false;
      setDrumActionBusy(false);
    }
  }, [refreshCurrentJob]);

  const cancelDrumJob = useCallback(async () => {
    const id = jobIdRef.current;
    if (!id || drumActionRef.current) return;
    drumActionRef.current = true;
    setDrumActionBusy(true);
    setDrumActionError(null);
    try {
      const res = await fetchWithTimeout(
        `/api/jobs/${encodeURIComponent(id)}/drums/cancel`,
        { method: "POST" },
      );
      if (!res.ok && res.status !== 409) {
        const raw = await res.text();
        throw new Error(raw || `HTTP ${res.status}`);
      }
      await refreshCurrentJob(id);
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      setDrumActionError(message);
      setError(`取消鼓谱生成失败：${message}`);
      void refreshCurrentJob(id);
    } finally {
      drumActionRef.current = false;
      setDrumActionBusy(false);
    }
  }, [refreshCurrentJob]);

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
      activeScoreRef.current = "bass";
      loadedScoreRef.current = null;
      loadingScoreRef.current = null;
      pendingRestoreRef.current = null;
      scoreSessionsRef.current = { bass: null, drums: null };
      setActiveScore("bass");
      setScoreLoading(false);
      setScoreLoadError(null);
      setDrumActionError(null);
      jobIdRef.current = id;
      setJobId(id);
      setError(null);
      setLogOpen(false);
      setLogText("");
      localStorage.setItem(LAST_JOB_KEY, id);
      setPendingFile(null);
      setStemFiles([]);
      setBassIndex(0);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setRailTab("score");
      setSelected(null);
      selectedRef.current = null;
      highlightRef.current = null;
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
      activeScoreRef.current = "bass";
      loadedScoreRef.current = null;
      loadingScoreRef.current = null;
      pendingRestoreRef.current = null;
      scoreSessionsRef.current = { bass: null, drums: null };
      setActiveScore("bass");
      setScoreLoading(false);
      setScoreLoadError(null);
      setDrumActionError(null);
      setError(null);
      setPendingFile(file);
      setPendingKey("auto");
      setStemFiles([]);
      setBassIndex(0);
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
      highlightRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);
      setBusy(false);
      setUploadPct(0);
      setLogOpen(false);
      setLogText("");
    },
    [busy, cancelCountIn, stopPolling],
  );

  const prepareBassFiles = useCallback(
    (files: File[]) => {
      if (busy || files.length === 0) return;
      const index = pickBassIndex(files);
      prepareFile(files[index]);
      setStemFiles(files);
      setBassIndex(index);
    },
    [busy, prepareFile],
  );

  const chooseBassFile = useCallback(
    (index: number) => {
      const file = stemFiles[index];
      if (!file || busy) return;
      prepareFile(file);
      // prepareFile clears the candidate list; restore it so the selector can
      // still switch between the other files the user dropped.
      setStemFiles(stemFiles);
      setBassIndex(index);
    },
    [busy, prepareFile, stemFiles],
  );

  const changeInputMode = useCallback(
    (mode: "auto" | "bass") => {
      if (busy || mode === inputMode) return;
      setInputMode(mode);
      setPendingFile(null);
      setStemFiles([]);
      setBassIndex(0);
      setError(null);
    },
    [busy, inputMode],
  );

  const startJob = useCallback(() => {
    if (!pendingFile || busy) return;
    const file = pendingFile;
    const key = pendingKey;

    setError(null);
    setBusy(true);
    setUploadPct(0);
    setPendingFile(null);
    setStemFiles([]);
    scoreRequestRef.current += 1;
    activeScoreRef.current = "bass";
    loadedScoreRef.current = null;
    loadingScoreRef.current = null;
    pendingRestoreRef.current = null;
    scoreSessionsRef.current = { bass: null, drums: null };
    setActiveScore("bass");
    setScoreLoading(false);
    setScoreLoadError(null);
    setDrumActionError(null);
    setScore(null);
    setPositionMs(0);
    setDurationMs(0);
    setStems([]);
    stemMixerRef.current?.pause();
    setRailTab("score");
    setSelected(null);
    selectedRef.current = null;
    highlightRef.current = null;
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
    if (inputMode !== "bass") fd.append("separate", "1");

    const xhr = new XMLHttpRequest();
    xhrRef.current = xhr;
    xhr.open("POST", inputMode === "bass" ? "/api/transcribe/bass" : "/api/transcribe");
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
  }, [busy, inputMode, pendingFile, pendingKey, pollJob, refreshRecent]);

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

  // The drum sub-task polls independently so the bass score stays interactive
  // while drums are queued or transcribing.
  useEffect(() => {
    if (!jobId || job?.status !== "done") return;
    const drumStatus = job.drum?.status;
    if (drumStatus !== "queued" && drumStatus !== "running") return;
    let cancelled = false;
    let timer = 0;
    const id = jobId;
    const tick = async () => {
      if (cancelled) return;
      try {
        const res = await fetch(`/api/jobs/${encodeURIComponent(id)}`);
        if (!res.ok) throw new Error(await res.text());
        const next = (await res.json()) as Job;
        if (cancelled || jobIdRef.current !== id) return;
        jobRef.current = next;
        setJob(next);
        if (next.drum?.status === "queued" || next.drum?.status === "running") {
          timer = window.setTimeout(tick, 800);
        } else {
          void refreshRecent();
        }
      } catch {
        if (!cancelled) timer = window.setTimeout(tick, 1200);
      }
    };
    timer = window.setTimeout(tick, 600);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [jobId, job?.status, job?.drum?.status, refreshRecent]);

  useEffect(() => {
    if (activeScore !== "drums" || !jobId || job?.status !== "done") return;
    if (job.drum?.status !== "done") return;
    if (score || scoreLoading || scoreLoadError) return;
    void loadScore(jobId, "drums");
  }, [
    activeScore,
    jobId,
    job?.status,
    job?.drum?.status,
    score,
    scoreLoading,
    scoreLoadError,
    loadScore,
  ]);

  const onFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []);
    if (inputMode === "bass") {
      prepareBassFiles(files);
    } else if (files[0]) {
      prepareFile(files[0]);
    }
    e.target.value = "";
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (busy) return;
    const files = Array.from(e.dataTransfer.files ?? []);
    if (inputMode === "bass") {
      prepareBassFiles(files);
    } else if (files[0]) {
      prepareFile(files[0]);
    }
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
    const scoreId = loadedScoreRef.current ?? activeScoreRef.current;
    try {
      const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
        api.score,
        api.settings,
      );
      await fetch(`/api/projects/${id}/scores/${scoreId}/gp`, {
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
      }
    } catch {
      // Shared metadata is best-effort; the current score is already saved.
    }
  }, [artistDraft, titleDraft]);

  const playFromNote = useCallback(() => {
    const api = apiRef.current;
    const note = selectedRef.current;
    if (!api?.score || !note || loadedScoreRef.current !== "bass") return;
    const tick = note.beat?.absolutePlaybackStart;
    api.stop();
    stemMixerRef.current?.pause();
    if (Number.isFinite(tick)) {
      api.tickPosition = tick;
    }
    api.play();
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
      activeScoreRef.current = "bass";
      loadedScoreRef.current = null;
      loadingScoreRef.current = null;
      pendingRestoreRef.current = null;
      scoreSessionsRef.current = { bass: null, drums: null };
      setActiveScore("bass");
      setScoreLoading(false);
      setScoreLoadError(null);
      setDrumActionError(null);
      setScore(null);
      setPositionMs(0);
      setDurationMs(0);
      setRailTab("score");
      setSelected(null);
      selectedRef.current = null;
      highlightRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);
      setCurrentKey("C");
      currentKeyRef.current = "C";
      setTitleDraft("");
      setArtistDraft("");
      localStorage.removeItem(LAST_JOB_KEY);
    },
    [cancelCountIn, clearBarHighlight, stopPolling],
  );

  const requestTrash = useCallback(
    async (item: Job) => {
      if (!item.id) return;
      if (isJobBusy(item)) {
        setError(
          isDrumActive(item)
            ? "鼓谱正在生成，暂时不能移入垃圾桶。"
            : "任务进行中，暂时不能移入垃圾桶。",
        );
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
      localStorage.removeItem(scoreStorage(id));
      clearCurrentJob(id);
    }
    setTrashJobs([]);
    setTrashOpen(false);
    void refreshRecent();
    void refreshTrash();
  }, [clearCurrentJob, refreshRecent, refreshTrash, trashJobs]);

  const onJobDragStart = (event: React.DragEvent, item: Job) => {
    if (!item.id || isJobBusy(item)) {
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
      if (activeScoreRef.current !== "bass" || loadedScoreRef.current !== "bass") {
        return;
      }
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

  const changeTimbre = useCallback((value: string) => {
    setTimbre(value);
    timbreRef.current = value;
    const api = apiRef.current;
    if (!api?.score || loadedScoreRef.current !== "bass") return;
    if (value === "auto") {
      restoreTimbreBase(timbreBaseRef.current);
    } else {
      const program = Number(value);
      if (!Number.isFinite(program)) return;
      applyTimbreToScore(api.score, program);
    }
    try {
      api.loadMidiForScore();
    } catch {
      // The player may still be starting up; the next load applies the program.
    }
  }, []);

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
      left: Math.min(
        Math.max(8, rect.left),
        window.innerWidth - STEM_MENU_WIDTH - 8,
      ),
      top: rect.bottom + 6,
    });
    setStemMenuOpen(true);
  }, []);

  const setStemMixerVisible = useCallback(
    (visible: boolean) => {
      if (!visible) {
        setStemBarHidden(true);
        return;
      }
      setStemBarHidden(false);
      // Turning the master switch back on must reveal something even when the
      // user unchecked every track earlier.
      setHiddenStems([]);
    },
    [],
  );

  const downloadGp = async () => {
    const api = apiRef.current;
    if (!api?.score) return;
    const scoreId = loadedScoreRef.current ?? activeScoreRef.current;
    const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
      api.score,
      api.settings,
    );
    // Drums are read-only; keep the server copy independent and avoid
    // overwriting the bass edited GP.
    if (jobId && scoreId === "bass") {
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
    const suffix = scoreId === "drums" ? "xbass-鼓谱.gp" : "xbass.gp";
    a.download = `${exportBaseName(job, jobId)}${suffix}`;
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
      const suffix =
        (loadedScoreRef.current ?? activeScoreRef.current) === "drums"
          ? "xbass-鼓谱.pdf"
          : "xbass.pdf";
      a.download = `${exportBaseName(job, jobId)}${suffix}`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) {
      setError(`生成 PDF 失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setPdfBusy(false);
    }
  }, [job, jobId, pdfBusy]);

  const maxString = selected?.beat?.voice?.bar?.staff?.tuning?.length ?? 4;
  const barNumber = selected ? selected.beat.voice.bar.index + 1 : null;

  const stages = deriveStages(job);
  const eta = job?.eta;
  const canStart = Boolean(pendingFile) && !busy;

  // Where the song was in before the user started transposing. New jobs carry
  // the detected key in stats; older auto-detected jobs used the detected key
  // as their score key, so it doubles as the original.
  const originalKey = (() => {
    const detected = keyIdFromParts(
      job?.result?.sourceKey,
      job?.result?.sourceKeyMode,
    );
    if (detected) return detected;
    if (!job || job.requestedKey) return null;
    const scoreKey = job.result?.key ?? job.key ?? null;
    return scoreKey && KEY_BY_NAME.has(scoreKey) ? scoreKey : null;
  })();
  const keyMode: KeyMode = KEY_BY_NAME.get(currentKey)?.mode ?? "major";
  const keyShift =
    originalKey && originalKey !== currentKey
      ? keyDelta(originalKey, currentKey)
      : 0;
  const originalKeyLabel = originalKey ? keyLabel(originalKey) : "";
  const currentKeyLabel = keyLabel(currentKey);
  const keyHint = originalKey
    ? keyShift !== 0
      ? `原调 ${originalKeyLabel} · ${
          keyShift > 0 ? `+${keyShift}` : `${keyShift}`
        }`
      : `原调 ${originalKeyLabel}`
    : "";
  const keyTitle = originalKey
    ? `${keyHint}（当前 ${currentKeyLabel}${
        keyShift !== 0 && stems.length > 0 ? "；分轨仍为原调" : ""
      }）`
    : "";

  const uploading = job?.stage === "upload" && job.status === "running";
  const stemHiddenCount = stems.filter((stem) =>
    hiddenStems.includes(stem.name),
  ).length;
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
      : (job?.detail ?? (job?.message && job.message !== statusMain ? job.message : ""));
  const playbackProgress =
    durationMs > 0 ? Math.min(100, Math.max(0, (positionMs / durationMs) * 100)) : 0;

  const isDrumsView = activeScore === "drums";
  const drumTask = job?.drum ?? null;
  const drumStatus = drumTask?.status ?? "idle";
  const drumRunning = drumStatus === "queued" || drumStatus === "running";
  const drumAvailable = Boolean(
    drumTask?.available ||
      drumStatus === "done" ||
      stems.some((stem) => stem.name === "drums"),
  );
  const drumTabEnabled = Boolean(drumStatus === "done" || drumAvailable);
  const drumDisabledReason =
    job?.inputMode === "stems"
      ? "没有分轨鼓轨（使用上传的贝斯轨），无法生成鼓谱"
      : job?.separationFailed
        ? "分轨失败，未产生鼓轨，无法生成鼓谱"
        : "没有分轨鼓轨，无法生成鼓谱";
  const showScoreTabs = Boolean(jobId && job?.status === "done");
  const drumProgress = Math.max(0, Math.min(100, Number(drumTask?.progress) || 0));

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
          <div
            className={`speed-menu ${speedOpen ? "open" : ""}`}
            ref={speedRef}
          >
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
              multiple={inputMode === "bass"}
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
            <div className="input-mode">
              <span className="input-mode-label">输入</span>
              <div
                className="segmented input-mode-switch"
                role="group"
                aria-label="输入方式"
              >
                <button
                  type="button"
                  className={inputMode === "auto" ? "active" : ""}
                  disabled={busy}
                  onClick={() => changeInputMode("auto")}
                >
                  自动分轨
                </button>
                <button
                  type="button"
                  className={inputMode === "bass" ? "active" : ""}
                  disabled={busy}
                  onClick={() => changeInputMode("bass")}
                >
                  已有贝斯轨
                </button>
              </div>
            </div>
            <div
              className={`dropzone ${busy ? "disabled" : ""}`}
              role="button"
              tabIndex={0}
              aria-label={inputMode === "bass" ? "选择贝斯轨文件" : "选择音频文件"}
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
                {pendingFile
                  ? pendingFile.name
                  : inputMode === "bass"
                    ? "拖入贝斯轨"
                    : "拖入音频"}
              </p>
              <p className="hint">
                {pendingFile
                  ? inputMode === "bass" && stemFiles.length > 1
                    ? `${fmtBytes(pendingFile.size)} · 已选 ${stemFiles.length} 个，使用第 ${bassIndex + 1} 个 · 点击更换`
                    : `${fmtBytes(pendingFile.size)} · 点击更换文件`
                  : inputMode === "bass"
                    ? "只使用贝斯轨，跳过分轨 · 可多选自动识别"
                    : "mp3 / wav / flac · 点击也可以选择"}
              </p>
            </div>
            {inputMode === "bass" && (
              <div className="bass-mode">
                <p className="bass-mode-hint">
                  跳过分轨，BPM 用贝斯轨检测，结果可能偏快或偏慢。
                </p>
                {stemFiles.length > 1 && (
                  <label className="bass-pick">
                    <span>贝斯轨</span>
                    <select
                      value={bassIndex}
                      disabled={busy}
                      onChange={(event) => chooseBassFile(Number(event.target.value))}
                    >
                      {stemFiles.map((file, index) => (
                        <option key={`${file.name}-${index}`} value={index}>
                          {file.name}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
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
                      draggable={!isJobBusy(item)}
                      className={`recent-item ${item.status} ${
                        draggingJob === item.id ? "dragging" : ""
                      } ${isDrumActive(item) ? "drum-active" : ""}`}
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
                          title={
                            isJobBusy(item)
                              ? isDrumActive(item)
                                ? "鼓谱正在生成，不能移入垃圾桶"
                                : "任务进行中，不能移入垃圾桶"
                              : "移入垃圾桶"
                          }
                          aria-label="移入垃圾桶"
                          disabled={isJobBusy(item)}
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
                    {job?.bpmInput === "bass" && (
                      <span className="chip" title="没有用原曲/鼓轨测速，BPM 可能偏快或偏慢">
                        BPM 来自贝斯轨
                      </span>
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
                  {NOTE_EDITOR_ENABLED && !isDrumsView && (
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
                  )}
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
                      <div className={`score-line ${isDrumsView ? "is-drums" : ""}`}>
                        <span className="score-stat">
                          <i>BPM</i>
                          <b>{Math.round(score.tempo)}</b>
                        </span>
                        <span className="score-stat">
                          <i>小节</i>
                          <b>{score.masterBars.length}</b>
                        </span>
                        {!isDrumsView && (
                          <label className="score-key">
                            <i>
                              调式
                              {originalKey && (
                                <span
                                  className={`key-origin ${
                                    keyShift !== 0 ? "is-transposed" : ""
                                  }`}
                                  title={keyTitle}
                                >
                                  {keyHint}
                                </span>
                              )}
                            </i>
                            <span className="score-key-control">
                              <select
                                value={currentKey}
                                aria-label="调式"
                                onChange={(e) => changeKey(e.target.value)}
                              >
                                <KeyOptions mode={keyMode} origin={originalKey} />
                              </select>
                              {originalKey && keyShift !== 0 && (
                                <button
                                  type="button"
                                  className="score-key-reset"
                                  title={`还原原调 ${originalKeyLabel}`}
                                  aria-label={`还原原调 ${originalKeyLabel}`}
                                  onClick={() => changeKey(originalKey)}
                                >
                                  ↺
                                </button>
                              )}
                            </span>
                          </label>
                        )}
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
                          <KeyOptions />
                        </select>
                      </div>
                    </>
                  ) : (
                    <p className="muted rail-empty">生成后显示乐谱信息</p>
                  )}
                </div>
              ) : railTab === "note" && !isDrumsView ? (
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
              ) : (
                <div className="rail-section settings-panel">
                  {!isDrumsView && (
                    <>
                      <div className="settings-pair">
                        <label className="setting-field">
                          <span>音色</span>
                          <select
                            value={timbre}
                            aria-label="贝斯音色"
                            onChange={(e) => changeTimbre(e.target.value)}
                          >
                            <option value="auto">跟随乐谱</option>
                            {TIMBRES.map((item) => (
                              <option key={item.program} value={String(item.program)}>
                                {item.label}
                              </option>
                            ))}
                          </select>
                        </label>

                        <div className="setting-field">
                          <span>谱面显示</span>
                          <div className="segmented setting-segmented">
                            <button
                              type="button"
                              className={staveMode === "scoreTab" ? "active" : ""}
                              onClick={() => setStaveMode("scoreTab")}
                            >
                              谱+四线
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
                      </div>

                      <div className="settings-divider" aria-hidden="true" />
                    </>
                  )}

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
                                  onClick={() =>
                                    setStemMixerVisible(!stemMixerVisible)
                                  }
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
                              {!isDrumsView && originalKey && keyShift !== 0 && (
                                <p className="stem-popover-note">
                                  分轨试听保持原调 {originalKeyLabel}
                                </p>
                              )}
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

          {showScoreTabs && (
            <div className="score-switch">
              <div
                className="score-switch-tabs"
                role="tablist"
                aria-label="谱面切换"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeScore === "bass"}
                  className={activeScore === "bass" ? "active" : ""}
                  onClick={() => changeScore("bass")}
                >
                  贝斯谱
                </button>
                <span
                  className="score-tab-wrap"
                  title={drumTabEnabled ? undefined : drumDisabledReason}
                >
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeScore === "drums"}
                    className={`${activeScore === "drums" ? "active" : ""} ${
                      drumRunning ? "is-busy" : ""
                    }`}
                    disabled={!drumTabEnabled}
                    aria-label={
                      drumTabEnabled ? "鼓谱" : `鼓谱不可用：${drumDisabledReason}`
                    }
                    onClick={() => changeScore("drums")}
                  >
                    <span>鼓谱</span>
                    {drumRunning && (
                      <span className="score-tab-meta">
                        {drumStatus === "queued"
                          ? "排队"
                          : `${Math.round(drumProgress)}%`}
                      </span>
                    )}
                    {drumStatus === "error" && (
                      <span className="score-tab-dot" aria-hidden="true" />
                    )}
                  </button>
                </span>
              </div>
              {!drumTabEnabled && (
                <span className="score-switch-hint">{drumDisabledReason}</span>
              )}
            </div>
          )}

          <div
            ref={viewerRef}
            className={`viewer ${score ? "has-score" : "is-empty"}`}
          >
            <div ref={hostRef} className="alphaTab" />
            {!score && (
              <div className="empty">
                {activeScore === "drums" && job?.status === "done" ? (
                  <div className="hero drum-panel">
                    <p className="eyebrow">DRUM SCORE</p>
                    {drumRunning ? (
                      <>
                        <h2>
                          {drumStatus === "queued"
                            ? "鼓谱排队中"
                            : "正在生成鼓谱"}
                        </h2>
                        <p className="hero-detail">
                          {drumTask?.detail || "正在识别鼓点…"}
                        </p>
                        <div
                          className="drum-progress"
                          role="progressbar"
                          aria-valuemin={0}
                          aria-valuemax={100}
                          aria-valuenow={Math.round(drumProgress)}
                        >
                          <i style={{ width: `${drumProgress}%` }} />
                        </div>
                        <p className="drum-progress-meta">
                          {Math.round(drumProgress)}%
                          {drumTask?.cancelRequested ? " · 正在取消…" : ""}
                        </p>
                        {drumActionError && (
                          <pre className="error drum-error">{drumActionError}</pre>
                        )}
                        <button
                          type="button"
                          className="drum-cancel"
                          disabled={drumActionBusy || drumTask?.cancelRequested}
                          onClick={() => void cancelDrumJob()}
                        >
                          {drumTask?.cancelRequested || drumActionBusy
                            ? "取消中…"
                            : "取消生成"}
                        </button>
                        <p className="hero-hint">
                          生成期间可切换到贝斯谱继续查看、播放和导出。
                        </p>
                      </>
                    ) : drumStatus === "done" ? (
                      <>
                        <h2>
                          {scoreLoading ? "正在加载鼓谱…" : "鼓谱加载失败"}
                        </h2>
                        {scoreLoadError ? (
                          <pre className="error drum-error">{scoreLoadError}</pre>
                        ) : (
                          <p className="hero-detail">正在读取鼓谱文件…</p>
                        )}
                        {!scoreLoading && (
                          <button
                            className="primary hero-button"
                            type="button"
                            onClick={() => jobId && void loadScore(jobId, "drums")}
                          >
                            重新加载
                          </button>
                        )}
                      </>
                    ) : drumStatus === "error" ? (
                      <>
                        <h2>鼓谱生成失败</h2>
                        <p className="hero-detail">贝斯谱不受影响，可以直接重试。</p>
                        {(drumActionError || drumTask?.error) && (
                          <pre className="error drum-error">
                            {drumActionError || drumTask?.error}
                          </pre>
                        )}
                        <button
                          className="primary hero-button"
                          type="button"
                          disabled={drumActionBusy}
                          onClick={() => void startDrumJob()}
                        >
                          {drumActionBusy ? "提交中…" : "重试"}
                        </button>
                        <p className="hero-hint">
                          鼓谱按 4/4、16 分网格记谱，不处理三连音、摇摆和 32 分滚奏。
                        </p>
                      </>
                    ) : drumStatus === "cancelled" ? (
                      <>
                        <h2>鼓谱生成已取消</h2>
                        <p className="hero-detail">
                          贝斯谱不受影响，可以重新生成。
                        </p>
                        {drumActionError && (
                          <pre className="error drum-error">{drumActionError}</pre>
                        )}
                        <button
                          className="primary hero-button"
                          type="button"
                          disabled={drumActionBusy}
                          onClick={() => void startDrumJob()}
                        >
                          {drumActionBusy ? "提交中…" : "重新生成"}
                        </button>
                      </>
                    ) : (
                      <>
                        <h2>生成鼓谱</h2>
                        <p className="hero-detail">
                          基于分轨鼓轨单独转写，不影响已完成的贝斯谱。生成期间仍可切换到贝斯谱继续查看、播放和导出。
                        </p>
                        <p className="hero-hint">
                          第一版按 4/4、16 分网格记谱，不处理三连音、摇摆、32 分滚奏与装饰音。
                        </p>
                        {drumActionError && (
                          <pre className="error drum-error">{drumActionError}</pre>
                        )}
                        <button
                          className="primary hero-button"
                          type="button"
                          disabled={drumActionBusy}
                          onClick={() => void startDrumJob()}
                        >
                          {drumActionBusy ? "提交中…" : "生成鼓谱"}
                        </button>
                      </>
                    )}
                  </div>
                ) : job?.status === "done" ? (
                  scoreLoadError ? (
                    <div className="hero drum-panel">
                      <h2>贝斯谱加载失败</h2>
                      <pre className="error drum-error">{scoreLoadError}</pre>
                      <button
                        className="primary hero-button"
                        type="button"
                        onClick={() => jobId && void loadScore(jobId, "bass")}
                      >
                        重新加载
                      </button>
                    </div>
                  ) : (
                    <p className="pending-note">正在加载谱面…</p>
                  )
                ) : pendingFile ? (
                  <p className="pending-note">
                    {inputMode === "bass" ? "已选择贝斯轨" : "已选择"} “
                    {pendingFile.name}”，点上方「开始转谱」后开始处理。
                    {inputMode === "bass" ? "（跳过分轨，BPM 用贝斯轨检测）" : ""}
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
                    <h2>
                      {inputMode === "bass"
                        ? "导入贝斯轨，直接生成谱面"
                        : "导入一首歌，先出贝斯草稿"}
                    </h2>
                    <p className="hero-detail">
                      {inputMode === "bass"
                        ? "已有贝斯轨 · 跳过分轨 · BPM 用贝斯轨检测"
                        : "mp3 / wav / flac · 本机处理 · 长音频自动分段"}
                    </p>
                    <button
                      className="primary hero-button"
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      {inputMode === "bass" ? "选择贝斯轨" : "选择音频"}
                    </button>
                    <p className="hero-hint">
                      或把文件拖到左侧
                      {inputMode === "bass" ? "“拖入贝斯轨”" : "“拖入音频”"}区域
                    </p>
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