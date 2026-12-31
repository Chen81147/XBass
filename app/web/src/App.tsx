import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import * as alphaTab from "@coderline/alphatab";
import { jsPDF } from "jspdf";
import StemMixer, { type StemMixerHandle } from "./StemMixer";
import { BrandMark } from "./branding";
import { EXPORT_FOOTER, addGpFooter } from "./gpFooter";
import PreferencesModal, {
  DEFAULT_APP_PREFS,
  type AppPreferences,
} from "./Preferences";
import {
  CHORD_MODES,
  applyChordsToScore,
  canonicalizeScoreChords,
  modeFromStored,
  type ChordDisplayMode,
  type ChordsData,
  type ChordKeyInfo,
} from "./chords";
import {
  DEFAULT_SHORTCUTS,
  SHORTCUT_DEFS,
  bindingFromKeyboardEvent,
  normalizeShortcutMap,
  type ShortcutAction,
  type ShortcutMap,
} from "./shortcuts";
import {
  clearLoopOverlay,
  findBarIndexAtPoint,
  loopTicksForRange,
  normalizeBarRange,
  renderLoopOverlay,
  sameBarRange,
  type BarLoopRange,
} from "./barLoop";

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
  timeSignature?: string | null;
  bpmSource?: string;
  key?: string | null;
  requestedKey?: string | null;
  tuning?: string | null;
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
    bpm?: number | null;
    timeSignature?: string | null;
    key?: string | null;
    keyMode?: string | null;
    sourceKey?: string | null;
    sourceKeyMode?: string | null;
    transposeSemitones?: number | null;
    tuning?: string | null;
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
const THEME_KEY = "xbass:theme";
const KEY_PREFIX = "xbass:key:";
const STAVE_KEY = "xbass:staveProfile";
// Bumped from xbass:chordDisplay so the old auto-saved "name" default does
// not keep overriding the new "none" default for returning users.
const CHORD_MODE_KEY = "xbass:chordDisplayV2";
const JIANPU_OCTAVE_KEY = "xbass:jianpuOctave";
const JIANPU_OCTAVE_DEFAULT = -1;
const JIANPU_OCTAVE_MIN = -2;
const JIANPU_OCTAVE_MAX = 2;
const JIANPU_OCTAVE_GLOBAL = "__XBASS_JIANPU_OCTAVE_SHIFT__";
const PLAYBACK_KEY = "xbass:playback";
const SIDEBAR_KEY = "xbass:sidebarCollapsed";
const RAIL_KEY = "xbass:railCollapsed";
const STEM_SYNC_KEY = "xbass:stemSync";
const APP_PREFS_KEY = "xbass:preferences";
const SHORTCUTS_KEY = "xbass:shortcuts";
const PLAYBACK_VERSION = 2;

// How the stem preview relates to the score: no link at all, locate only when
// the user scrubs the waveform, or also follow the audio while it plays.
type StemSyncMode = "off" | "scrub" | "follow";
type BassTuning = 4 | 5;
type TuningDowngradeCounts = { dropped: number; moved: number };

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

// The note editor is still under development. Keep the implementation below
// intact but hide it until the remaining issues are fixed.
const NOTE_EDITOR_ENABLED = false;

// alphaTab renders staves in the order Slash → Score → Numbered → Tab. XBass
// keeps jianpu at the very bottom, below the tablature, so move the numbered
// renderer to the end of the shared factory list. Rendering must stay on the
// main thread for this ordering to apply (see core.useWorkers: false below and
// in renderScorePdf); otherwise the worker keeps alphaTab's default order.
{
  const factories = (alphaTab.Environment as any)?.defaultRenderers;
  if (Array.isArray(factories)) {
    const numbered = factories.find((factory: any) => factory?.staffId === "numbered");
    if (numbered) {
      const index = factories.indexOf(numbered);
      if (index >= 0 && index !== factories.length - 1) {
        factories.splice(index, 1);
        factories.push(numbered);
      }
    }
  }
}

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

const TIMBRE_OPTIONS = TIMBRES.map((item) => ({
  value: String(item.program),
  label: item.label,
}));

const TIMBRE_IDS = new Set(TIMBRE_OPTIONS.map((item) => item.value));

const TIMBRE_COLORS: Record<string, string> = {
  "33": "#5aa2ff",
  "32": "#f5a524",
  "35": "#c084fc",
  "36": "#fb7185",
  "38": "#2dd4bf",
};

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

function loadAppPreferences(): AppPreferences {
  try {
    const raw = localStorage.getItem(APP_PREFS_KEY);
    if (!raw) return { ...DEFAULT_APP_PREFS };
    const data = JSON.parse(raw) as Partial<AppPreferences> | null;
    return {
      restoreLastProject: data?.restoreLastProject !== false,
      completionSound: data?.completionSound !== false,
    };
  } catch {
    return { ...DEFAULT_APP_PREFS };
  }
}

function loadShortcuts(): ShortcutMap {
  try {
    const raw = localStorage.getItem(SHORTCUTS_KEY);
    if (!raw) return { ...DEFAULT_SHORTCUTS };
    return normalizeShortcutMap(JSON.parse(raw));
  } catch {
    return { ...DEFAULT_SHORTCUTS };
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

function playTaskDoneChime() {
  const AudioContextCtor =
    window.AudioContext ?? (window as any).webkitAudioContext;
  let context: AudioContext | null = null;
  try {
    context = AudioContextCtor ? new AudioContextCtor() : null;
  } catch {
    context = null;
  }
  if (!context) return;
  const play = () => {
    if (!context) return;
    const start = context.currentTime + 0.03;
    // Two soft rising tones; generated locally so no audio asset is needed.
    [659.25, 880].forEach((frequency, index) => {
      const when = start + index * 0.13;
      const oscillator = context!.createOscillator();
      const gain = context!.createGain();
      oscillator.type = "sine";
      oscillator.frequency.setValueAtTime(frequency, when);
      gain.gain.setValueAtTime(0.0001, when);
      gain.gain.exponentialRampToValueAtTime(0.085, when + 0.025);
      gain.gain.exponentialRampToValueAtTime(0.0001, when + 0.38);
      oscillator.connect(gain);
      gain.connect(context!.destination);
      oscillator.start(when);
      oscillator.stop(when + 0.42);
    });
  };
  if (context.state === "suspended") {
    void context
      .resume()
      .then(play)
      .catch(() => {
        // Autoplay policy or missing audio device; the chime is optional.
      });
  } else {
    play();
  }
  window.setTimeout(() => {
    void context?.close().catch(() => {});
  }, 1000);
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
      // Always mark the detected original key in the option list.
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
    main: "#f5f5f7",
    secondary: "#a1a1a6",
    staffLine: "#48484a",
    barSeparator: "#3a3a3c",
    barNumber: "#8e8e93",
    scoreInfo: "#d1d1d6",
  },
  light: {
    main: "#1d1d1f",
    secondary: "#6e6e73",
    staffLine: "#c7c7cc",
    barSeparator: "#aeaeb2",
    barNumber: "#6e6e73",
    scoreInfo: "#3a3a3c",
  },
} as const;

function savedStaveMode(): StaveMode {
  try {
    return localStorage.getItem(STAVE_KEY) === "tab" ? "tab" : "scoreTab";
  } catch {
    return "scoreTab";
  }
}

function savedChordMode(): ChordDisplayMode {
  try {
    return modeFromStored(localStorage.getItem(CHORD_MODE_KEY));
  } catch {
    return "none";
  }
}

function chordKeyInfoFor(keyName: string): ChordKeyInfo {
  const meta = KEY_BY_NAME.get(keyName) ?? KEY_BY_NAME.get("C")!;
  return {
    pc: meta.pc,
    mode: meta.mode,
    flat: meta.sig < 0 || meta.root.includes("b"),
  };
}

function applyChordLayer(
  score: any,
  data: ChordsData | null,
  keyName: string,
  mode: ChordDisplayMode,
) {
  applyChordsToScore(score, data, chordKeyInfoFor(keyName), mode, alphaTab.model);
}

function applyChordNotation(api: any) {
  try {
    const elements = api?.settings?.notation?.elements;
    if (!elements) return;
    elements.set(alphaTab.NotationElement.EffectChordNames, true);
    elements.set(alphaTab.NotationElement.ChordDiagramFretboardNumbers, true);
    // Hide the summary chord-diagram list shown above the score.
    elements.set(alphaTab.NotationElement.ChordDiagrams, false);
  } catch {
    // Older renderer/settings shape; chords still render with defaults.
  }
}

function savedJianpuOctave(): number {
  try {
    const value = Number(localStorage.getItem(JIANPU_OCTAVE_KEY));
    if (
      Number.isInteger(value) &&
      value >= JIANPU_OCTAVE_MIN &&
      value <= JIANPU_OCTAVE_MAX
    ) {
      return value;
    }
  } catch {
    // Storage is best-effort.
  }
  return JIANPU_OCTAVE_DEFAULT;
}

// The patched alphaTab numbered renderer reads this global while laying out.
// `octave` is the reference-octave offset shown in the UI, so a lower
// reference (e.g. C3 -> C2) shifts the rendered octave dots up.
function applyJianpuOctave(octave: number) {
  (globalThis as any)[JIANPU_OCTAVE_GLOBAL] = -octave;
}

// The numbered staff labels the tonic as 1 in major keys and as 6 in minor
// keys, matching alphaTab's "1 = C" / "6 = a" key signature glyph.
function jianpuReferenceLabel(keyName: string, octaveOffset: number): string {
  const key = KEY_BY_NAME.get(keyName) ?? KEY_BY_NAME.get("C")!;
  const degree = key.mode === "minor" ? "6" : "1";
  return `${degree}=${key.root}${3 + octaveOffset}`;
}

// Display flags live on the score itself because alphaTab's GP7 exporter and
// PDF renderer both serialize the score. Keeping them there means the exported
// GP/PDF matches what is on screen (including numbered notation).
function applyScoreDisplay(score: any, mode: StaveMode, jianpu: boolean) {
  for (const track of score?.tracks ?? []) {
    for (const staff of track.staves ?? []) {
      staff.showStandardNotation = mode !== "tab";
      staff.showTablature = true;
      staff.showNumbered = jianpu;
    }
  }
}

function applyStaveMode(api: any, mode: StaveMode, jianpu: boolean) {
  // Let the per-staff flags decide which renderers are visible. The profile
  // itself stays on Default so tab-only + jianpu can show both Tab and
  // Numbered renderers (StaveProfile.Tab would filter the numbered staff out).
  api.settings.display.staveProfile = alphaTab.StaveProfile.Default;
  // TabRhythmMode.Automatic derives the tab rhythm from the score flag:
  // score hidden -> ShowWithBars, so tab-only and tab+jianpu keep rhythm.
  api.settings.notation.rhythmMode = alphaTab.TabRhythmMode.Automatic;
  applyScoreDisplay(api.score, mode, jianpu);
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

function bassStaff(score: any): any {
  return score?.tracks?.[0]?.staves?.[0] ?? null;
}

function scoreBassTuning(score: any): BassTuning {
  return (bassStaff(score)?.tuning?.length ?? 4) >= 5 ? 5 : 4;
}

function scoreTuningDowngrade(score: any): TuningDowngradeCounts {
  const staff = bassStaff(score);
  if (!staff || (staff.tuning?.length ?? 0) < 5) {
    return { dropped: 0, moved: 0 };
  }
  let dropped = 0;
  let moved = 0;
  for (const bar of staff.bars ?? []) {
    for (const voice of bar.voices ?? []) {
      for (const beat of voice.beats ?? []) {
        for (const note of beat.notes ?? []) {
          if (note.string !== 1) continue;
          if (note.fret >= 5) moved += 1;
          else dropped += 1;
        }
      }
    }
  }
  return { dropped, moved };
}

function clearRemovedNoteTechniques(notes: any[], removed: Set<any>) {
  const broken = (ref: any) => Boolean(ref && removed.has(ref));
  for (const note of notes) {
    // A tie/hammer/slide origin or destination that is no longer in the score
    // must not keep a dangling flag: GP7 export serializes flags, not links.
    if (broken(note.tieOrigin)) {
      note.tieOrigin = null;
      note.isTieDestination = false;
    }
    if (broken(note.tieDestination)) note.tieDestination = null;
    if (broken(note.bendOrigin)) {
      note.bendOrigin = null;
      note.isContinuedBend = false;
    }
    if (broken(note.hammerPullOrigin)) note.hammerPullOrigin = null;
    if (broken(note.hammerPullDestination)) {
      note.hammerPullDestination = null;
      note.isHammerPullOrigin = false;
    }
    if (broken(note.slideOrigin)) note.slideOrigin = null;
    if (broken(note.slideTarget)) {
      note.slideTarget = null;
      if (note.slideOutType === 1 || note.slideOutType === 2) {
        note.slideOutType = 0;
      }
    }
    if (broken(note.slurOrigin)) {
      note.slurOrigin = null;
      note.isSlurDestination = false;
    }
    if (broken(note.slurDestination)) note.slurDestination = null;
    if (broken(note.letRingDestination)) {
      note.letRingDestination = null;
      note.isLetRing = false;
    }
    if (broken(note.palmMuteDestination)) {
      note.palmMuteDestination = null;
      note.isPalmMute = false;
    }
    if (broken(note.effectSlurOrigin)) note.effectSlurOrigin = null;
    if (broken(note.effectSlurDestination)) {
      note.effectSlurDestination = null;
      note.isEffectSlurOrigin = false;
      note.hasEffectSlur = false;
      note.effectSlur = null;
      note.effectSlurSegment = null;
    }
  }
}

function convertScoreTuning(
  score: any,
  target: BassTuning,
): TuningDowngradeCounts & { changed: boolean } {
  const staff = bassStaff(score);
  if (!staff) return { changed: false, dropped: 0, moved: 0 };
  const current = staff.tuning?.length ?? 0;

  if (target === 5 && current === 4) {
    const tunings = staff.stringTuning?.tunings;
    if (!Array.isArray(tunings)) return { changed: false, dropped: 0, moved: 0 };
    // Standard five-string adds low B0; existing strings shift one position
    // away from the top, keeping fret and pitch unchanged.
    tunings.push(23);
    staff.stringTuning.name = "Bass 5 Strings Tuning";
    for (const bar of staff.bars ?? []) {
      for (const voice of bar.voices ?? []) {
        for (const beat of voice.beats ?? []) {
          for (const note of beat.notes ?? []) note.string += 1;
        }
      }
    }
    return { changed: true, dropped: 0, moved: 0 };
  }

  if (target === 4 && current === 5) {
    const removed = new Set<any>();
    const keptNotes: any[] = [];
    let dropped = 0;
    let moved = 0;
    for (const bar of staff.bars ?? []) {
      for (const voice of bar.voices ?? []) {
        for (const beat of voice.beats ?? []) {
          const original: any[] = beat.notes ?? [];
          const kept: any[] = [];
          for (const note of original) {
            if (note.string === 1) {
              // Notes on the low B string at fret >= 5 are the same pitch on
              // the four-string's low E string five frets lower.
              if (note.fret >= 5) {
                note.fret -= 5;
                note.string = 1;
                kept.push(note);
                moved += 1;
              } else {
                removed.add(note);
                dropped += 1;
              }
            } else {
              note.string -= 1;
              kept.push(note);
            }
          }
          if (kept.length !== original.length) {
            beat.notes = kept;
            if (kept.length === 0) beat.isEmpty = true;
          }
          keptNotes.push(...kept);
        }
      }
    }
    staff.stringTuning.tunings.pop();
    staff.stringTuning.name = "Bass Standard Tuning";
    if (removed.size > 0) clearRemovedNoteTechniques(keptNotes, removed);
    return { changed: true, dropped, moved };
  }

  return { changed: false, dropped: 0, moved: 0 };
}

function transposeScore(score: any, semitones: number) {
  if (!semitones) return;
  for (const track of score.tracks ?? []) {
    for (const staff of track.staves ?? []) {
      const tuning: number[] = staff.tuning ?? [];
      const capo = staff.capo ?? 0;
      const removed = new Set<any>();
      const keptNotes: any[] = [];
      for (const bar of staff.bars ?? []) {
        for (const voice of bar.voices ?? []) {
          for (const beat of voice.beats ?? []) {
            const original: any[] = beat.notes ?? [];
            const kept: any[] = [];
            for (const note of original) {
              if (note.isPercussion) {
                kept.push(note);
                continue;
              }
              const midi = note.realValue + semitones;
              if (!tuning.length) {
                // Pitched notes (non-stringed): keep it simple and move the
                // written octave/tone directly.
                note.octave = Math.floor(midi / 12) - 1;
                note.tone = ((midi % 12) + 12) % 12;
                kept.push(note);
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
                kept.push(note);
              } else {
                // No playable string/fret for the transposed pitch: drop the
                // note rather than clamping it to a wrong pitch.
                removed.add(note);
              }
            }
            if (kept.length !== original.length) {
              beat.notes = kept;
              if (kept.length === 0) beat.isEmpty = true;
            }
            keptNotes.push(...kept);
          }
        }
      }
      if (removed.size > 0) clearRemovedNoteTechniques(keptNotes, removed);
    }
  }
}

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

const TIMBRE_PREVIEW_MS = 2700;
const TIMBRE_PREVIEW_END_TICK = 4860;

// A short bass phrase for auditioning a timbre without touching the loaded
// score or the player's main MIDI. One-time playback keeps the main cursor,
// playback position and scroll unchanged (alphaTab documents this for playBeat
// / playOneTimeMidiFile).
function buildTimbreAuditionMidi(program: number): any {
  const midi = new alphaTab.midi.MidiFile();
  midi.division = 960;
  midi.addEvent(new alphaTab.midi.ProgramChangeEvent(0, 0, 0, program));
  const notes: [number, number, number][] = [
    [40, 0, 420],
    [40, 480, 420],
    [43, 960, 420],
    [45, 1440, 420],
    [47, 1920, 420],
    [45, 2400, 720],
    [43, 3120, 420],
    [40, 3600, 900],
  ];
  for (const [pitch, start, duration] of notes) {
    midi.addEvent(new alphaTab.midi.NoteOnEvent(0, start, 0, pitch, 105));
    midi.addEvent(new alphaTab.midi.NoteOffEvent(0, start + duration, 0, pitch, 0));
  }
  midi.addEvent(new alphaTab.midi.EndOfTrackEvent(0, TIMBRE_PREVIEW_END_TICK));
  return midi;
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
  { key: "beat", label: "检测 BPM&拍号" },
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
      const sig = job.timeSignature || job.result?.timeSignature || "4/4";
      const label = `${Math.round(job.bpm)} BPM · ${sig}`;
      return elapsed ? `${label} · ${elapsed}` : label;
    }
    if (stage.key === "separate" && stage.detail) {
      return stage.detail.replace(/^分轨完成 · /, "");
    }
    return elapsed || "完成";
  }
  if (stage.status === "failed") return "失败";
  if (stage.status === "aborted") return "已中断";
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

function formatJobTime(ts?: number): string {
  if (!ts) return "";
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const clock = `${String(date.getHours()).padStart(2, "0")}:${String(
    date.getMinutes(),
  ).padStart(2, "0")}`;
  if (date.toDateString() === now.toDateString()) return `今天 ${clock}`;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return `昨天 ${clock}`;
  const dayMonth = `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, "0")}`;
  if (date.getFullYear() === now.getFullYear()) return `${dayMonth} ${clock}`;
  return `${date.getFullYear()}-${dayMonth}`;
}

function formatHttpError(status: number, text: string): string {
  const trimmed = (text || "").trim();
  if (!trimmed) return `HTTP ${status}`;
  try {
    const data = JSON.parse(trimmed) as { detail?: unknown };
    if (data && typeof data.detail === "string" && data.detail.trim()) {
      return `HTTP ${status}：${data.detail}`;
    }
  } catch {
    // Plain-text response (e.g. a proxy error page); show its start.
  }
  return `HTTP ${status}：${trimmed.slice(0, 500)}`;
}

function reportClientError(context: string, info: Record<string, unknown> = {}) {
  const payload = {
    context,
    ...info,
    page: typeof location !== "undefined" ? location.pathname : "",
    userAgent: typeof navigator !== "undefined" ? navigator.userAgent : "",
    at: new Date().toISOString(),
  };
  try {
    void fetch("/api/client-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      keepalive: true,
    }).catch(() => {});
  } catch {
    // Reporting must never break the UI.
  }
}

function fmtMemory(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return "";
  return value >= 1024 ? `${(value / 1024).toFixed(1)} GB` : `${Math.round(value)} MB`;
}

const EXPORT_BASE_MAX = 40; // Keep in sync with backend PROJECT_SLUG_MAX.

// Keep in sync with _clean_export_base in app/backend/main.py so browser
// downloads and /api/projects/{id}/gp return the same filename.
function safeExportBase(value: string): string {
  const cleaned = value
    .replace(/[\x00-\x1f<>:"/\\|?*#%]+/g, "_")
    .replace(/\s+/g, " ")
    .replace(/^[ .]+|[ .]+$/g, "");
  const prefixed = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i.test(cleaned)
    ? `_${cleaned}`
    : cleaned;
  return prefixed.slice(0, EXPORT_BASE_MAX).replace(/[ .]+$/g, "");
}

// Export files use the edited song title (when present) plus an "-xbass"
// marker so they stay recognisable next to the source audio.
function exportBaseName(
  scoreTitle: string | undefined,
  job: Job | null,
  jobId: string | null,
): string {
  const title = safeExportBase(scoreTitle || job?.title || "");
  if (title) return title;
  const upload = (job?.audioName || "").trim();
  if (upload) {
    const base = safeExportBase(
      upload.replace(/^.*[\\/]/, "").replace(/\.[^./\\]+$/, ""),
    );
    if (base) return base;
  }
  return safeExportBase(jobId || "") || "score";
}

function exportGp7(api: any, withFooter = true): Uint8Array {
  const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
    api.score,
    api.settings,
  );
  return withFooter ? addGpFooter(bytes) : bytes;
}

// alphaTab only opens the browser print dialog. To hand the user a real file we
// render the score off-screen in A4 page layout, rasterise each page and wrap
// the images in a PDF. Rasterising keeps CJK titles intact: embedding text
// would require shipping a CJK font.
const PDF_PAGE_W = 793.7; // 210 mm at 96 dpi
const PDF_PAGE_H = 1122.5; // 297 mm at 96 dpi
const PDF_MARGIN_X = 45.4; // 12 mm
const PDF_MARGIN_TOP = 52.9; // 14 mm
// Footer baseline sits ~4 mm from the bottom; content can extend to ~9.5 mm
// from the bottom, leaving a small ~3 mm gap above the footer text.
const PDF_MARGIN_BOTTOM = 36;
const PDF_FOOTER_FROM_BOTTOM = 30; // canvas px at 2x; 15 CSS px ≈ 4 mm
const PDF_RASTER_SCALE = 2;

// alphaTab draws music symbols (clefs, rests, noteheads, flags, dots, ...)
// with the SMuFL font (Bravura). Rasterising the score SVG through an <img>
// isolates it from the page stylesheet and its relative font URL, so all those
// glyphs silently disappear unless the font and `.at` rules are inlined.
let pdfMusicFontPromise: Promise<string> | null = null;

function loadPdfMusicFont(): Promise<string> {
  if (!pdfMusicFontPromise) {
    pdfMusicFontPromise = (async () => {
      const url = `${import.meta.env.BASE_URL}font/Bravura.woff2`;
      const res = await fetch(url);
      if (!res.ok) throw new Error(`音乐字体加载失败 (${res.status})`);
      const bytes = new Uint8Array(await res.arrayBuffer());
      let binary = "";
      const chunk = 0x8000;
      for (let i = 0; i < bytes.length; i += chunk) {
        binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
      }
      return btoa(binary);
    })().catch((err) => {
      pdfMusicFontPromise = null;
      throw err;
    });
  }
  return pdfMusicFontPromise;
}

async function renderScorePdf(api: any): Promise<Blob> {
  const musicFontBase64 = await loadPdfMusicFont();
  const host = document.createElement("div");
  host.style.cssText =
    "position:fixed;left:-20000px;top:0;width:210mm;background:#fff;color:#000;pointer-events:none;";
  document.body.appendChild(host);

  const printApi = new alphaTab.AlphaTabApi(host, {
    core: {
      fontDirectory: `${import.meta.env.BASE_URL}font/`,
      includeNoteBounds: false,
      enableLazyLoading: false,
      // Main-thread rendering keeps the custom staff order (score → tab →
      // numbered) applied for PDF output as well.
      useWorkers: false,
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
  applyChordNotation(printApi);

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
    const availableH = PDF_PAGE_H - PDF_MARGIN_TOP - PDF_MARGIN_BOTTOM;

    // Group chunks into pages, never splitting a system row in half. Keep y in
    // the unscaled alphaTab surface coordinates: the SVG body is already inside
    // the page-level scale(), so scaling y here too would squeeze systems upward.
    const pages: { chunk: (typeof visible)[number]; y: number }[][] = [];
    let page: { chunk: (typeof visible)[number]; y: number }[] = [];
    let pageStart = visible[0].top;
    for (const chunk of visible) {
      let y = chunk.top - pageStart;
      if (page.length > 0 && (y + chunk.height) * scale > availableH) {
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

    const musicFontSize =
      Number(
        printApi.settings?.display?.resources?.engravingSettings?.musicFontSize,
      ) || 36;
    const musicCss =
      `@font-face{font-family:'xbassPdfMusic';src:url("data:font/woff2;base64,${musicFontBase64}") format('woff2');font-weight:normal;font-style:normal;font-display:block;}` +
      `.at{font-family:'xbassPdfMusic';speak:none;font-style:normal;font-weight:normal;font-variant:normal;text-transform:none;line-height:1;font-size:${musicFontSize}px;overflow:visible!important;}` +
      `.at-surface *{vertical-align:top;overflow:visible;}` +
      `.at-surface-svg text{dominant-baseline:alphabetic;white-space:pre;}`;

    const pageImages: string[] = [];
    for (const items of pages) {
      const body = items
        .map(
          ({ chunk, y }) =>
            `<g transform="translate(0,${y.toFixed(2)})"><svg x="0" y="0" width="${chunk.width}" height="${chunk.height}" viewBox="0 0 ${chunk.width} ${chunk.height}" overflow="visible">${chunk.inner}</svg></g>`,
        )
        .join("");
      const svg =
        `<svg xmlns="http://www.w3.org/2000/svg" width="${PDF_PAGE_W}" height="${PDF_PAGE_H}" viewBox="0 0 ${PDF_PAGE_W} ${PDF_PAGE_H}" class="at-surface at-surface-svg">` +
        `<style>${musicCss}</style>` +
        `<rect width="${PDF_PAGE_W}" height="${PDF_PAGE_H}" fill="#ffffff"/>` +
        `<g transform="translate(${PDF_MARGIN_X},${PDF_MARGIN_TOP}) scale(${scale})">${body}</g>` +
        `</svg>`;

      const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
      try {
        const image = await loadImage(url);
        await image.decode().catch(() => undefined);
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(PDF_PAGE_W * PDF_RASTER_SCALE);
        canvas.height = Math.round(PDF_PAGE_H * PDF_RASTER_SCALE);
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("无法创建画布");
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
        // Source footer sits close to the page bottom; content uses the space
        // above it instead of reserving a wide empty band.
        ctx.save();
        ctx.fillStyle = "rgba(60, 60, 67, 0.76)";
        ctx.font =
          '500 20px "PingFang SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
        ctx.textAlign = "center";
        ctx.textBaseline = "alphabetic";
        ctx.fillText(
          EXPORT_FOOTER,
          canvas.width / 2,
          canvas.height - PDF_FOOTER_FROM_BOTTOM,
        );
        ctx.restore();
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
function scoreBarIndexAtSeconds(
  score: any,
  seconds: number,
  barStartSeconds: number[] | null,
): number {
  const bars: any[] = score?.masterBars ?? [];
  if (!bars.length) return 0;
  if (barStartSeconds && barStartSeconds.length === bars.length) {
    if (seconds < barStartSeconds[0]) return -1;
    let lo = 0;
    let hi = barStartSeconds.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (barStartSeconds[mid] <= seconds) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }
  // Fallback for projects without Beat This! timing data.
  const fallbackTempo = Number(score.tempo) || 120;
  let elapsed = 0;
  const ms = seconds * 1000;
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
  const barStartSecondsRef = useRef<number[] | null>(null);
  const loopRangeRef = useRef<BarLoopRange | null>(null);
  const displayLoopRef = useRef<BarLoopRange | null>(null);
  const loopingRef = useRef(false);
  const historyRef = useRef<HistoryItem[]>([]);
  const jobRef = useRef<Job | null>(null);
  const jobIdRef = useRef<string | null>(null);
  const currentKeyRef = useRef("C");
  const lastPositionRef = useRef(0);
  const countInTimersRef = useRef<number[]>([]);
  const countInAudioRef = useRef<AudioContext | null>(null);
  const countInTokenRef = useRef(0);
  const chimeJobRef = useRef<string | null>(null);
  const gpWriteChainRef = useRef<Promise<void>>(Promise.resolve());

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
  const [speed, setSpeed] = useState(() => loadPlaybackPrefs().speed);
  const [timbre, setTimbre] = useState(() => loadPlaybackPrefs().timbre);
  const timbreRef = useRef(timbre);
  const [timbreOpen, setTimbreOpen] = useState(false);
  const timbreMenuRef = useRef<HTMLDivElement>(null);
  const [auditioning, setAuditioning] = useState(false);
  const auditioningRef = useRef(false);
  const auditionTimerRef = useRef<number | null>(null);
  const timbreScrollTokenRef = useRef(0);
  const [metronome, setMetronome] = useState(() => loadPlaybackPrefs().metronome);
  const [countIn, setCountIn] = useState(() => loadPlaybackPrefs().countIn);
  const [looping, setLooping] = useState(() => loadPlaybackPrefs().looping);
  const [loopRange, setLoopRange] = useState<BarLoopRange | null>(null);
  const [previewLoop, setPreviewLoop] = useState<BarLoopRange | null>(null);
  const displayLoop = previewLoop ?? loopRange;
  loopRangeRef.current = loopRange;
  displayLoopRef.current = displayLoop;
  loopingRef.current = looping;
  const [countInBeat, setCountInBeat] = useState(0);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(
    () => localStorage.getItem(SIDEBAR_KEY) === "1",
  );
  const [railCollapsed, setRailCollapsed] = useState(
    () => localStorage.getItem(RAIL_KEY) === "1",
  );
  const [exportOpen, setExportOpen] = useState(false);
  const [prefsOpen, setPrefsOpen] = useState(false);
  const [appPrefs, setAppPrefs] = useState<AppPreferences>(loadAppPreferences);
  const initialPrefsRef = useRef(appPrefs);
  const appPrefsRef = useRef(appPrefs);
  const [shortcuts, setShortcuts] = useState<ShortcutMap>(loadShortcuts);
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [pendingKey, setPendingKey] = useState("auto");
  const [pendingTuning, setPendingTuning] = useState<BassTuning>(4);
  const [scoreTuning, setScoreTuning] = useState<BassTuning>(4);
  const [confirmTuning, setConfirmTuning] = useState<TuningDowngradeCounts | null>(
    null,
  );
  const [pdfBusy, setPdfBusy] = useState(false);
  const [stems, setStems] = useState<StemInfo[]>([]);
  const [stemsReload, setStemsReload] = useState(0);
  const [hiddenStems, setHiddenStems] = useState<string[]>([]);
  const [stemBarHidden, setStemBarHidden] = useState(false);
  const [stemSync, setStemSync] = useState<StemSyncMode>(loadStemSync);
  const [speedOpen, setSpeedOpen] = useState(false);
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
  const [jianpu, setJianpu] = useState(false);
  const [jianpuOctave, setJianpuOctave] = useState(savedJianpuOctave);
  const [chordMode, setChordMode] = useState<ChordDisplayMode>(savedChordMode);
  const chordModeRef = useRef(chordMode);
  const chordsRef = useRef<ChordsData | null>(null);
  const scoreJobRef = useRef<string | null>(null);
  const displayPrefsRef = useRef({ staveMode, jianpu, jianpuOctave });
  const [theme, setTheme] = useState<"dark" | "light">(() =>
    document.documentElement.dataset.theme === "dark" ? "dark" : "light",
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
    displayPrefsRef.current = { staveMode, jianpu, jianpuOctave };
    applyJianpuOctave(jianpuOctave);
    try {
      localStorage.setItem(STAVE_KEY, staveMode);
      localStorage.setItem(JIANPU_OCTAVE_KEY, String(jianpuOctave));
    } catch {
      // Storage is best-effort.
    }
    const api = apiRef.current;
    if (!api) return;
    applyStaveMode(api, staveMode, jianpu);
    try {
      api.updateSettings();
      if (api.score) api.render();
    } catch {
      // The renderer may be between loads; settings stay applied for next time.
    }
  }, [staveMode, jianpu, jianpuOctave]);

  useEffect(() => {
    chordModeRef.current = chordMode;
    try {
      localStorage.setItem(CHORD_MODE_KEY, chordMode);
    } catch {
      // Storage is best-effort.
    }
    const api = apiRef.current;
    if (!api?.score) return;
    applyChordLayer(api.score, chordsRef.current, currentKeyRef.current, chordMode);
    try {
      api.updateSettings();
      api.render();
    } catch {
      // The renderer may be between loads; the next load applies the mode.
    }
  }, [chordMode]);

  useEffect(() => {
    appPrefsRef.current = appPrefs;
    try {
      localStorage.setItem(APP_PREFS_KEY, JSON.stringify(appPrefs));
    } catch {
      // Storage is best-effort.
    }
  }, [appPrefs]);

  useEffect(() => {
    try {
      localStorage.setItem(SHORTCUTS_KEY, JSON.stringify(shortcuts));
    } catch {
      // Storage is best-effort.
    }
  }, [shortcuts]);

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
      const previous = highlightRef.current;
      if (previous) {
        const style = previous.note?.style;
        if (style?.colors) {
          for (const [element, color] of previous.colors) {
            if (color == null) style.colors.delete(element);
            else style.colors.set(element, color);
          }
          if (!previous.hadStyle && style.colors.size === 0) {
            previous.note.style = undefined;
          }
        }
        highlightRef.current = null;
      }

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
      highlightRef.current = { note, hadStyle, colors };
    }
    selectedRef.current = note;
    setSelected(note);
    setRailTab("note");
    setFret(note.fret);
    setString(note.string);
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

  const clearAudition = useCallback(() => {
    if (auditionTimerRef.current !== null) {
      window.clearTimeout(auditionTimerRef.current);
      auditionTimerRef.current = null;
    }
    if (auditioningRef.current) {
      auditioningRef.current = false;
      setAuditioning(false);
    }
  }, []);

  const clearBarHighlight = useCallback(() => {
    barSyncRef.current = null;
    barHighlightRef.current?.remove();
    barHighlightRef.current = null;
    // Hand the blue playback cursor back to alphaTab.
    hostRef.current?.classList.remove("has-stem-highlight");
  }, []);

  const clearLoopRange = useCallback((restoreLooping = loopingRef.current) => {
    const hadRange = loopRangeRef.current !== null;
    loopRangeRef.current = null;
    setPreviewLoop(null);
    if (!hadRange) return;
    setLoopRange(null);
    const api = apiRef.current;
    if (api) {
      api.playbackRange = null;
      api.isLooping = restoreLooping;
    }
  }, []);

  const commitLoopRange = useCallback((range: BarLoopRange) => {
    loopRangeRef.current = range;
    setLoopRange(range);
    setPreviewLoop(null);
    const api = apiRef.current;
    if (!api?.score) return;
    const ticks = loopTicksForRange(api.score, range);
    if (!ticks) return;
    api.playbackRange = { startTick: ticks.startTick, endTick: ticks.endTick };
    api.isLooping = true;
    // alphaTab handles mouseup as a click-seek after our pointerup listener.
    // Put the playhead at the loop start on the next task so the click seek
    // cannot leave it on the end bar of the new range.
    window.setTimeout(() => {
      const current = apiRef.current;
      if (current !== api || loopRangeRef.current !== range) return;
      current.tickPosition = ticks.startTick;
    }, 0);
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
      if (!api?.score) return;
      const clamped = Math.max(0, seconds);
      const index = scoreBarIndexAtSeconds(
        api.score,
        clamped,
        barStartSecondsRef.current,
      );
      if (index < 0) {
        clearBarHighlight();
        barSyncRef.current = -1;
        return;
      }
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
    [clearBarHighlight, placeBarHighlight],
  );

  const handleStemSeek = useCallback(
    (seconds: number) => {
      if (stemSync === "off") return;
      // The preview and the score share the speakers; a linked scrub is a new
      // listening position, so stop the score player and any count-in first.
      cancelCountIn();
      apiRef.current?.pause();
      syncScoreToSeconds(seconds);
    },
    [cancelCountIn, stemSync, syncScoreToSeconds],
  );

  const handleStemTime = useCallback(
    (seconds: number) => {
      if (stemSync !== "follow") return;
      const api = apiRef.current;
      if (!api?.score) return;
      // Only move when the bar actually changes, otherwise the forced scroll
      // fights the user. StemMixer calls this every animation frame.
      const index = scoreBarIndexAtSeconds(
        api.score,
        Math.max(0, seconds),
        barStartSecondsRef.current,
      );
      if (barSyncRef.current === index) return;
      syncScoreToSeconds(seconds);
    },
    [stemSync, syncScoreToSeconds],
  );

  const startCountIn = useCallback(() => {
    const api = apiRef.current;
    if (!api?.score) return;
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
    if (!api?.score) return;
    if (countInBeat > 0) {
      cancelCountIn();
      return;
    }
    if (auditioningRef.current) {
      // The preview occupies the synth in a "playing" state of its own; cut it
      // first so the queued Play starts the main song from the saved position.
      clearAudition();
      try {
        api.player?.pause();
      } catch {
        // Ignore a still-starting player.
      }
      stemMixerRef.current?.pause();
      api.play();
      return;
    }
    if (playing) {
      api.pause();
      return;
    }
    const ticks = loopTicksForRange(api.score, loopRangeRef.current);
    if (ticks) {
      const tick = Number(api.tickPosition) || 0;
      if (tick < ticks.startTick || tick >= ticks.endTick) {
        api.tickPosition = ticks.startTick;
      }
    }
    // Starting at the top of the selected range is a fresh practice pass too,
    // so the half-bar count-in applies there just like at song start. The loop
    // wrap itself is handled by the player and never restarts the count-in.
    const atLoopStart =
      ticks != null && Math.abs((Number(api.tickPosition) || 0) - ticks.startTick) < 24;
    if (countIn && (positionMs < 40 || atLoopStart)) {
      startCountIn();
      return;
    }
    // The stem preview and the score player share the speakers; never both.
    stemMixerRef.current?.pause();
    api.playPause();
  }, [cancelCountIn, clearAudition, countIn, countInBeat, playing, positionMs, startCountIn]);

  const goToStart = useCallback(() => {
    const api = apiRef.current;
    if (!api?.score) return;
    cancelCountIn();
    stemMixerRef.current?.pause();
    api.stop();
    api.tickPosition = 0;
    setPositionMs(0);
  }, [cancelCountIn]);

  const toggleLoop = useCallback(() => {
    // The top button is the whole-song loop toggle, but while a bar range is
    // active it represents that range too. Clicking it always turns looping
    // off and clears the range; the next click enables whole-song looping.
    if (loopRangeRef.current) {
      clearLoopRange(false);
      setLooping(false);
      return;
    }
    setLooping((value) => !value);
  }, [clearLoopRange]);

  const stepSpeed = useCallback((direction: -1 | 1) => {
    setSpeed((current) => {
      const snapped = snapSpeed(current);
      const found = SPEED_OPTIONS.findIndex((option) => option === snapped);
      const safeIndex = found >= 0 ? found : 2;
      const nextIndex = Math.min(
        SPEED_OPTIONS.length - 1,
        Math.max(0, safeIndex + direction),
      );
      return SPEED_OPTIONS[nextIndex];
    });
  }, []);

  // Playback shortcuts are customizable in Preferences. Text fields keep their
  // native behavior; focused buttons are overridden so the shortcut always
  // reaches transport control. Native selects are blurred after a mouse pick
  // below, so shortcuts reach this handler again.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat || event.isComposing) return;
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
      // Keep native Enter and slider navigation on focused controls. Space is
      // deliberately absent: when " " is bound to a shortcut (playPause by
      // default) the capture handler below must win over a focused button or
      // recent-project card; if " " is not bound, the control still gets it.
      const control = target?.closest?.(
        "button, a[href], [role='button'], [role='slider'], [role='switch'], [role='tab'], [role='option'], [role='menuitem']",
      );
      if (control) {
        const nativeKeys = new Set(["Enter"]);
        if (control.getAttribute("role") === "slider") {
          ["Home", "End", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown"].forEach(
            (key) => nativeKeys.add(key),
          );
        }
        if (nativeKeys.has(event.key)) return;
      }
      // Modal overlays (preferences / log / confirm) own the keyboard while
      // they are open. Non-modal menus such as the stem popover must not block
      // playback shortcuts.
      if (document.querySelector('[aria-modal="true"]')) return;
      const pressed = bindingFromKeyboardEvent(event);
      if (!pressed) return;
      const action = SHORTCUT_DEFS.find(
        (def) => shortcuts[def.id] === pressed,
      )?.id;
      if (!action) return;
      if (action === "trackPlayPause") {
        if (!stemMixerRef.current) return;
      } else if (!apiRef.current?.score) {
        return;
      }
      // Drop focus on controls clicked with the mouse before a keyboard
      // shortcut runs. Otherwise the browser switches to :focus-visible on the
      // still-focused project card/button and paints a stray focus ring.
      const focusOwner = document.activeElement;
      if (
        focusOwner instanceof HTMLElement &&
        focusOwner !== document.body &&
        typeof focusOwner.blur === "function"
      ) {
        focusOwner.blur();
      }
      event.preventDefault();
      // Capture phase: stop a focused task card / button from also acting on
      // the same key.
      event.stopPropagation();
      if (action === "playPause") togglePlay();
      else if (action === "trackPlayPause") stemMixerRef.current?.togglePlay();
      else if (action === "goToStart") goToStart();
      else if (action === "speedDown") stepSpeed(-1);
      else if (action === "speedUp") stepSpeed(1);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [goToStart, shortcuts, stepSpeed, togglePlay]);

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

  useEffect(
    () => () => {
      if (auditionTimerRef.current !== null) {
        window.clearTimeout(auditionTimerRef.current);
      }
    },
    [],
  );

  useEffect(() => {
    localStorage.setItem(SIDEBAR_KEY, sidebarCollapsed ? "1" : "0");
  }, [sidebarCollapsed]);

  useEffect(() => {
    localStorage.setItem(RAIL_KEY, railCollapsed ? "1" : "0");
  }, [railCollapsed]);

  // Each project opens with every stem visible, the preview bar shown, and
  // numbered notation off. In-session toggles are still allowed, but nothing
  // carries over to the next project or the next launch.
  useEffect(() => {
    setHiddenStems([]);
    setStemBarHidden(false);
    setJianpu(false);
    barStartSecondsRef.current = null;
  }, [jobId]);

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
        if (cancelled) return;
        if (!res.ok) {
          setStems([]);
          return;
        }
        const data = (await res.json()) as { stems?: StemInfo[] };
        if (cancelled) return;
        const list = Array.isArray(data.stems)
          ? data.stems.filter((stem) => stem.name !== "original")
          : [];
        setStems(list);
      } catch {
        if (!cancelled) setStems([]);
        // Preview is optional; the score stays usable when it fails.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [jobId, job?.status, stemsReload]);

  useEffect(() => {
    if (!hostRef.current) return;

    const saved = displayPrefsRef.current;
    const api = new alphaTab.AlphaTabApi(hostRef.current, {
      core: {
        fontDirectory: `${import.meta.env.BASE_URL}font/`,
        // Required for the noteMouseDown / noteMouseUp hit-testing events.
        includeNoteBounds: true,
        // Keep rendering on the main thread so the jianpu-below-tab factory
        // order above is used (workers have their own default renderer list).
        useWorkers: false,
      },
      player: {
        enablePlayer: true,
        soundFont: `${import.meta.env.BASE_URL}soundfont/sonivox.sf2`,
        enableCursor: true,
        enableAnimatedBeatCursor: true,
        enableElementHighlighting: true,
        enableSeekToClick: true,
        // XBass selects whole bars with its own pointer drag; alphaTab's
        // built-in beat-level range selection would fight it and duplicate the
        // highlight. Keep click-to-seek, disable only the built-in drag range.
        enablePlaybackRangeSelection: false,
        scrollElement: ".viewer",
        scrollMode: alphaTab.ScrollMode.OffScreen,
        scrollOffsetY: 48,
      },
      display: {
        layoutMode: alphaTab.LayoutMode.Page,
        scale: 1.0,
        // alphaTab.BarNumberDisplay.AllBars (the enum is not exported).
        barNumberDisplay: 0,
        staveProfile: alphaTab.StaveProfile.Default,
      },
      notation: {
        rhythmMode: alphaTab.TabRhythmMode.Automatic,
      },
    } as any);
    applyStaveMode(api, saved.staveMode, saved.jianpu);
    applyChordNotation(api);

    apiRef.current = api;
    if (import.meta.env.DEV) {
      (window as any).__xbassApi = api;
    }
    applyScoreColors(api, document.documentElement.dataset.theme === "light" ? "light" : "dark");

    api.scoreLoaded.on((s: any) => {
      // A new score invalidates highlights and the loop range from the
      // previous project.
      clearBarHighlight();
      clearLoopRange();
      clearLoopOverlay(hostRef.current);
      // The score is loaded before the player generates its MIDI, so applying
      // the saved timbre here is enough for playback to pick it up.
      const tracks: any[] = s.tracks ?? [];
      if (tracks.length > 0) {
        const program = Number(timbreRef.current);
        if (Number.isFinite(program)) applyTimbreToScore(s, program);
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
      applyChordLayer(s, chordsRef.current, targetKey, chordModeRef.current);
      scoreJobRef.current = jobIdRef.current;
      // The settings-level value is not always copied into the loaded score;
      // set it on the score itself so every bar gets a number like Guitar Pro.
      s.stylesheet.barNumberDisplay = 0;
      if (s.stylesheet.scoreConfig) s.stylesheet.scoreConfig.barNumber = 0;
      if (s.stylesheet.tabConfig) s.stylesheet.tabConfig.barNumber = 0;
      // Apply the current view preferences after every load (including GP
      // reloads after tuning changes) so the displayed staves match the UI.
      const displayPrefs = displayPrefsRef.current;
      applyScoreDisplay(s, displayPrefs.staveMode, displayPrefs.jianpu);
      currentKeyRef.current = targetKey;
      setCurrentKey(targetKey);
      setPositionMs(0);
      setDurationMs(scoreDurationMs(s));
      setTitleDraft(s.title ?? "");
      setArtistDraft(s.artist && s.artist !== "Unknown" ? s.artist : "");
      setScoreTuning(scoreBassTuning(s));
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
    api.playerStateChanged.on((args: any) => {
      const isPlaying = args.state === alphaTab.synth.PlayerState.Playing;
      // Once the score player runs, its own bar cursor takes over.
      if (isPlaying) {
        clearBarHighlight();
        // Starting the main song ends any running timbre audition and
        // dismisses the timbre menu so the score stays unobstructed.
        clearAudition();
        setTimbreOpen(false);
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
    // Clicking a beat hands "current position" feedback back to the blue
    // playback cursor. The seek that follows the click is alphaTab's own
    // beatMouseUp path, so the same beat-level event is the reliable hook: a
    // lingering amber stem-preview box would otherwise keep the cursor hidden
    // (opacity 0) even after the stem audio stopped, so the seek worked but
    // nothing visible marked the clicked note. noteMouseDown only fires on
    // exact note-head hits and misses most score clicks.
    api.beatMouseDown.on(() => clearBarHighlight());
    if (NOTE_EDITOR_ENABLED) {
      api.noteMouseDown.on((note: any) => selectNote(note));
    }
    api.error.on((e: any) => setError(String(e)));
    // A re-render (theme, stave profile, edited note) changes the layout, so
    // keep the bar highlight and loop range glued to the fresh bounds.
    api.renderFinished.on(() => {
      const pending = barSyncRef.current;
      if (pending != null) placeBarHighlight(api, pending, false);
      renderLoopOverlay(hostRef.current, api, displayLoopRef.current);
    });

    return () => {
      clearBarHighlight();
      clearLoopOverlay(hostRef.current);
      api.destroy();
      apiRef.current = null;
      if (import.meta.env.DEV && (window as any).__xbassApi === api) {
        delete (window as any).__xbassApi;
      }
    };
  }, [clearAudition, clearBarHighlight, clearLoopRange, placeBarHighlight, selectNote]);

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

  // A different project (or a freshly uploaded job) never carries a bar loop
  // from the previous score, even before the next score finishes loading.
  useEffect(() => {
    clearLoopRange();
  }, [jobId, clearLoopRange]);

  // Leaving the current project stops any preview phrase that is still going.
  useEffect(() => {
    if (!auditioningRef.current) return;
    try {
      apiRef.current?.player?.pause();
    } catch {
      // The player may already be shutting down with the old score.
    }
    clearAudition();
  }, [jobId, clearAudition]);

  // Redraw the range overlay whenever the displayed selection, score or
  // layout settings change; renderFinished also refreshes it after async
  // alphaTab layout passes.
  useEffect(() => {
    renderLoopOverlay(hostRef.current, apiRef.current, displayLoop);
  }, [displayLoop, score, theme, staveMode, jianpu]);

  // Width changes trigger alphaTab's own relayout/renderFinished, but observe
  // the host as well so the overlay never sits at stale bounds while a resize
  // is still settling.
  useEffect(() => {
    const host = hostRef.current;
    if (!host || typeof ResizeObserver === "undefined") return;
    let frame: number | null = null;
    const observer = new ResizeObserver(() => {
      if (frame != null) return;
      frame = window.requestAnimationFrame(() => {
        frame = null;
        renderLoopOverlay(hostRef.current, apiRef.current, displayLoopRef.current);
      });
    });
    observer.observe(host);
    return () => {
      observer.disconnect();
      if (frame != null) window.cancelAnimationFrame(frame);
    };
  }, []);

  // Whole-bar loop selection: pointerdown/up are handled here while alphaTab
  // keeps its ordinary click-to-seek behavior. A click without movement clears
  // the range; a drag selects every bar from the start bar to the bar under
  // the pointer, in either direction and across staff systems.
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    type DragSession = {
      pointerId: number;
      startX: number;
      startY: number;
      lastX: number;
      lastY: number;
      startBar: number;
      currentBar: number;
      dragging: boolean;
      cancelled: boolean;
      raf: number | null;
    };

    let active: DragSession | null = null;

    const stopAutoScroll = (session: DragSession) => {
      if (session.raf != null) {
        window.cancelAnimationFrame(session.raf);
        session.raf = null;
      }
    };

    const setPreview = (session: DragSession, bar: number) => {
      session.currentBar = bar;
      const range = normalizeBarRange(session.startBar, bar);
      setPreviewLoop((previous) =>
        sameBarRange(previous, range) ? previous : range,
      );
    };

    const startAutoScroll = (session: DragSession) => {
      if (session.raf != null) return;
      const step = () => {
        if (active !== session) {
          session.raf = null;
          return;
        }
        const viewer = viewerRef.current;
        if (!viewer) {
          session.raf = null;
          return;
        }
        const rect = viewer.getBoundingClientRect();
        const margin = 44;
        const canUp = viewer.scrollTop > 0;
        const canDown =
          viewer.scrollTop + viewer.clientHeight < viewer.scrollHeight - 1;
        const dir =
          session.lastY < rect.top + margin && canUp
            ? -1
            : session.lastY > rect.bottom - margin && canDown
              ? 1
              : 0;
        if (dir === 0) {
          session.raf = null;
          return;
        }
        const depth =
          dir < 0
            ? rect.top + margin - session.lastY
            : session.lastY - (rect.bottom - margin);
        const amount = Math.min(26, Math.max(4, Math.ceil(depth / 2) + 4));
        viewer.scrollTop += dir * amount;
        const bar = findBarIndexAtPoint(
          apiRef.current,
          host,
          session.lastX,
          session.lastY,
          { clamp: true },
        );
        if (bar != null) setPreview(session, bar);
        session.raf = window.requestAnimationFrame(step);
      };
      session.raf = window.requestAnimationFrame(step);
    };

    const onMove = (event: PointerEvent) => {
      const session = active;
      if (!session || event.pointerId !== session.pointerId) return;
      session.lastX = event.clientX;
      session.lastY = event.clientY;
      if (!session.dragging) {
        const dx = event.clientX - session.startX;
        const dy = event.clientY - session.startY;
        if (dx * dx + dy * dy < 25) return;
        session.dragging = true;
        cancelCountIn();
        clearBarHighlight();
        host.classList.add("is-loop-selecting");
        document.body.classList.add("is-loop-dragging");
      }
      const bar = findBarIndexAtPoint(
        apiRef.current,
        host,
        event.clientX,
        event.clientY,
        { clamp: true },
      );
      if (bar != null) setPreview(session, bar);
      startAutoScroll(session);
    };

    const finishSession = () => {
      const session = active;
      if (!session) return null;
      stopAutoScroll(session);
      window.removeEventListener("pointermove", onMove, true);
      window.removeEventListener("pointerup", onUp, true);
      window.removeEventListener("pointercancel", onCancel, true);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("keydown", onKeyDown, true);
      host.classList.remove("is-loop-selecting");
      document.body.classList.remove("is-loop-dragging");
      active = null;
      return session;
    };

    const onUp = (event: PointerEvent) => {
      const session = active;
      if (!session || event.pointerId !== session.pointerId) return;
      if (session.cancelled) {
        // Escape cancelled the selection, but alphaTab still saw the original
        // mousedown. Suppress its click-seek for the matching mouseup so the
        // cancelled drag does not jump the playhead when the button is released.
        const api = apiRef.current;
        if (api?.settings?.player) {
          const previous = api.settings.player.enableSeekToClick;
          api.settings.player.enableSeekToClick = false;
          window.setTimeout(() => {
            api.settings.player.enableSeekToClick = previous;
          }, 0);
        }
        finishSession();
        return;
      }
      session.lastX = event.clientX;
      session.lastY = event.clientY;
      if (!session.dragging) {
        finishSession();
        clearLoopRange();
        return;
      }
      const bar = findBarIndexAtPoint(
        apiRef.current,
        host,
        event.clientX,
        event.clientY,
        { clamp: true },
      );
      if (bar != null) session.currentBar = bar;
      const range = normalizeBarRange(session.startBar, session.currentBar);
      finishSession();
      commitLoopRange(range);
    };

    const cancelDrag = (keepForRelease: boolean) => {
      const session = active;
      if (!session) return;
      setPreviewLoop(null);
      if (!keepForRelease) {
        finishSession();
        return;
      }
      // Keep the pointerup listener to swallow the release, but stop tracking
      // movement and release modifiers immediately.
      session.cancelled = true;
      stopAutoScroll(session);
      window.removeEventListener("pointermove", onMove, true);
      window.removeEventListener("pointercancel", onCancel, true);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("keydown", onKeyDown, true);
      host.classList.remove("is-loop-selecting");
      document.body.classList.remove("is-loop-dragging");
    };

    const onCancel = (event: PointerEvent) => {
      if (!active || event.pointerId !== active.pointerId) return;
      cancelDrag(false);
    };

    const onBlur = () => cancelDrag(false);

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || !active) return;
      event.preventDefault();
      event.stopPropagation();
      cancelDrag(true);
    };

    const onPointerDown = (event: PointerEvent) => {
      if (
        event.button !== 0 ||
        !event.isPrimary ||
        event.pointerType === "touch" ||
        active
      ) {
        return;
      }
      const bar = findBarIndexAtPoint(
        apiRef.current,
        host,
        event.clientX,
        event.clientY,
      );
      if (bar == null) return;
      active = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        lastX: event.clientX,
        lastY: event.clientY,
        startBar: bar,
        currentBar: bar,
        dragging: false,
        cancelled: false,
        raf: null,
      };
      window.addEventListener("pointermove", onMove, true);
      window.addEventListener("pointerup", onUp, true);
      window.addEventListener("pointercancel", onCancel, true);
      window.addEventListener("blur", onBlur);
      window.addEventListener("keydown", onKeyDown, true);
    };

    host.addEventListener("pointerdown", onPointerDown);
    return () => {
      host.removeEventListener("pointerdown", onPointerDown);
      if (active) {
        stopAutoScroll(active);
        active = null;
      }
      window.removeEventListener("pointermove", onMove, true);
      window.removeEventListener("pointerup", onUp, true);
      window.removeEventListener("pointercancel", onCancel, true);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("keydown", onKeyDown, true);
      host.classList.remove("is-loop-selecting");
      document.body.classList.remove("is-loop-dragging");
    };
  }, [cancelCountIn, clearBarHighlight, clearLoopRange, commitLoopRange]);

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
    const ticks = loopTicksForRange(score, loopRange);
    api.playbackRange = ticks
      ? { startTick: ticks.startTick, endTick: ticks.endTick }
      : null;
    // A selected bar range always loops while it exists; clearing it hands
    // control back to the persisted whole-song loop preference.
    api.isLooping = looping || Boolean(ticks);
  }, [metronome, looping, score, loopRange]);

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
    if (!timbreOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!timbreMenuRef.current?.contains(event.target as Node)) {
        setTimbreOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setTimbreOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [timbreOpen]);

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
      setLogText(res.ok ? (await res.text()) || "（暂无日志）" : `日志不可用（${res.status}）`);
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
    scoreJobRef.current = null;
    chordsRef.current = null;
    // Recognize (or read cached) per-bar chords alongside the score so old
    // projects work without re-transcribing. The first call may take a couple
    // of seconds; the score renders immediately and chords appear after.
    void (async () => {
      try {
        const res = await fetch(
          `/api/projects/${encodeURIComponent(id)}/chords`,
          import.meta.env.DEV ? { cache: "no-store" } : undefined,
        );
        if (!res.ok) return;
        const data = (await res.json()) as ChordsData;
        if (jobIdRef.current !== id) return;
        if (!data || !Array.isArray(data.bars)) return;
        chordsRef.current = data;
        if (scoreJobRef.current === id) {
          const api = apiRef.current;
          if (api?.score) {
            applyChordLayer(
              api.score,
              data,
              currentKeyRef.current,
              chordModeRef.current,
            );
            api.render();
          }
        }
      } catch {
        if (jobIdRef.current === id) chordsRef.current = null;
      }
    })();
    // Load the audio-timeline bar starts alongside the score. Old projects
    // are backfilled by the backend into tempo.json on first request.
    void (async () => {
      try {
        const syncRes = await fetch(
          `/api/projects/${encodeURIComponent(id)}/sync`,
          import.meta.env.DEV ? { cache: "no-store" } : undefined,
        );
        if (!syncRes.ok) return;
        const data = (await syncRes.json()) as {
          barStartSeconds?: number[] | null;
        };
        if (jobIdRef.current !== id) return;
        const list = Array.isArray(data.barStartSeconds)
          ? data.barStartSeconds.map(Number)
          : [];
        barStartSecondsRef.current =
          list.length > 0 && list.every((value) => Number.isFinite(value))
            ? list
            : null;
      } catch {
        if (jobIdRef.current === id) barStartSecondsRef.current = null;
      }
    })();
    const res = await fetch(
      `/api/projects/${id}/gp`,
      import.meta.env.DEV ? { cache: "no-store" } : undefined,
    );
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      reportClientError("load-gp", { status: res.status, body: text, jobId: id });
      if (res.status === 404) {
        localStorage.removeItem(LAST_JOB_KEY);
        apiRef.current?.stop();
        scoreJobRef.current = null;
        chordsRef.current = null;
        setScore(null);
        setJob({ status: "interrupted", message: "乐谱文件已丢失，请重新上传" });
        setError("乐谱文件已丢失（项目文件可能已被删除），请重新上传或选择其他任务。");
        return;
      }
      setError(`加载 GP 失败（${formatHttpError(res.status, text)}）`);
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
          if (!res.ok) {
            const text = await res.text().catch(() => "");
            reportClientError("poll-job", { status: res.status, body: text, jobId: id });
            throw new Error(`查询任务失败（${formatHttpError(res.status, text)}）`);
          }
          const next = (await res.json()) as Job;
          jobRef.current = next;
          jobIdRef.current = id;
          setJob(next);
          if (next.status === "done") {
            setBusy(false);
            localStorage.setItem(LAST_JOB_KEY, id);
            if (
              appPrefsRef.current.completionSound &&
              chimeJobRef.current !== id
            ) {
              chimeJobRef.current = id;
              playTaskDoneChime();
            }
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
          reportClientError("poll-job-exception", { jobId: id, body: String(e) });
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
      cancelCountIn();
      if (xhrRef.current) {
        xhrRef.current.abort();
        xhrRef.current = null;
      }
      jobIdRef.current = id;
      setJobId(id);
      setJob(null);
      jobRef.current = null;
      setError(null);
      setLogOpen(false);
      setLogText("");
      localStorage.setItem(LAST_JOB_KEY, id);
      setPendingFile(null);
      stemMixerRef.current?.pause();
      setStems([]);
      setStemsReload((value) => value + 1);
      setHiddenStems([]);
      setStemBarHidden(false);
      setJianpu(false);
      scoreJobRef.current = null;
      chordsRef.current = null;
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
            if (res.status === 404) {
              localStorage.removeItem(LAST_JOB_KEY);
              setJob({ status: "interrupted", message: "任务不存在" });
              setBusy(false);
              void refreshRecent();
              return;
            }
            const text = await res.text().catch(() => "");
            reportClientError("restore-job", {
              status: res.status,
              body: text,
              jobId: id,
            });
            setError(`恢复任务失败（${formatHttpError(res.status, text)}）`);
            setBusy(false);
            return;
          }
          next = (await res.json()) as Job;
        } catch (e) {
          reportClientError("restore-job-exception", { jobId: id, body: String(e) });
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
    [cancelCountIn, loadProject, pollJob, refreshRecent, stopPolling],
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
      setError(null);
      setPendingFile(file);
      setPendingKey("auto");
      setPendingTuning(4);
      setJob(null);
      setJobId(null);
      jobRef.current = null;
      jobIdRef.current = null;
      localStorage.removeItem(LAST_JOB_KEY);
      scoreJobRef.current = null;
      chordsRef.current = null;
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

  const startJob = useCallback(() => {
    if (!pendingFile || busy) return;
    const file = pendingFile;
    const key = pendingKey;

    setError(null);
    setBusy(true);
    setUploadPct(0);
    setPendingFile(null);
    scoreJobRef.current = null;
    chordsRef.current = null;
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
    fd.append("separate", "1");
    fd.append("tuning", String(pendingTuning));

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
        const text = xhr.responseText || "";
        reportClientError("upload", {
          status: xhr.status,
          body: text,
          fileName: file.name,
          fileSize: file.size,
        });
        setError(`上传失败（${formatHttpError(xhr.status, text)}）`);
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
      reportClientError("upload-network", {
        fileName: file.name,
        fileSize: file.size,
      });
      setError("上传失败：网络错误，请确认后端仍在运行，详情见 logs/xbass.err.log");
      setBusy(false);
    };
    xhr.onabort = () => {
      xhrRef.current = null;
    };
    xhr.send(fd);
  }, [busy, pendingFile, pendingKey, pendingTuning, pollJob, refreshRecent]);

  useEffect(() => {
    const saved = localStorage.getItem(LAST_JOB_KEY);
    if (saved && initialPrefsRef.current.restoreLastProject) {
      void restoreJob(saved);
    }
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

  useEffect(() => {
    if (!trashOpen && !confirmTuning && !confirmClearTrash) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (confirmClearTrash) setConfirmClearTrash(false);
      else if (confirmTuning) setConfirmTuning(null);
      else setTrashOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [confirmClearTrash, confirmTuning, trashOpen]);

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

  const queueGpSave = useCallback(
    (
      bytes: Uint8Array,
      id: string | null,
      meta?: { title?: string; artist?: string },
    ) => {
      if (!id) return Promise.resolve();
      const body = bytes as unknown as BodyInit;
      const params = new URLSearchParams();
      if (meta?.title !== undefined) params.set("title", meta.title);
      if (meta?.artist !== undefined) params.set("artist", meta.artist);
      const query = params.toString();
      const run = gpWriteChainRef.current.then(async () => {
        try {
          await fetch(
            `/api/projects/${encodeURIComponent(id)}/gp${query ? `?${query}` : ""}`,
            {
              method: "PUT",
              body,
            },
          );
        } catch {
          // Saving is best-effort; the download/edit still works in memory.
        }
      });
      gpWriteChainRef.current = run;
      return run;
    },
    [],
  );

  const saveEditedGp = useCallback(
    (api: any) => {
      const id = jobIdRef.current;
      if (!id || !api?.score) return Promise.resolve();
      try {
        // Internal GP saves always keep standard chord names even when the
        // screen currently shows scale degrees.
        const restore = canonicalizeScoreChords(api.score);
        let bytes: Uint8Array;
        try {
          bytes = exportGp7(api);
        } finally {
          restore();
        }
        return queueGpSave(bytes, id, {
          title: String(api.score.title ?? ""),
          artist: String(api.score.artist ?? ""),
        });
      } catch {
        return Promise.resolve();
      }
    },
    [queueGpSave],
  );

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
    void saveEditedGp(api);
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
    void saveEditedGp(api);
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
    await saveEditedGp(api);
  }, [artistDraft, saveEditedGp, titleDraft]);

  const playFromNote = useCallback(() => {
    const api = apiRef.current;
    const note = selectedRef.current;
    if (!api?.score || !note) return;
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
      scoreJobRef.current = null;
      chordsRef.current = null;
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
      if (delta !== 0) {
        cancelCountIn();
        if (api.playerState === alphaTab.synth.PlayerState.Playing) {
          api.pause();
        }
        transposeScore(api.score, delta);
      }
      applyKeySignature(api.score, nextKey);
      currentKeyRef.current = nextKey;
      setCurrentKey(nextKey);
      applyChordLayer(api.score, chordsRef.current, nextKey, chordModeRef.current);
      const currentJob = jobIdRef.current;
      if (currentJob) {
        localStorage.setItem(keyStorage(currentJob), nextKey);
      }
      if (selectedRef.current) {
        setFret(selectedRef.current.fret);
        setString(selectedRef.current.string);
      }
      api.render();
      if (delta !== 0) {
        // Rebuild synth MIDI from the transposed score; otherwise playback
        // keeps the old key even though the notation changed.
        const savedTick = api.tickPosition;
        const savedScroll = viewerRef.current?.scrollTop ?? 0;
        try {
          api.loadMidiForScore();
          api.tickPosition = savedTick;
          setPositionMs(api.timePosition);
        } catch {
          // Player may still be starting; the next load regenerates MIDI.
        }
        window.requestAnimationFrame(() => {
          if (viewerRef.current?.isConnected) viewerRef.current.scrollTop = savedScroll;
        });
      }
      void saveEditedGp(api);
    },
    [cancelCountIn, saveEditedGp],
  );

  const applyScoreTuning = useCallback(
    (target: BassTuning) => {
      const api = apiRef.current;
      if (!api?.score) return;
      if (scoreBassTuning(api.score) === target) {
        setScoreTuning(target);
        return;
      }
      setError(null);
      const result = convertScoreTuning(api.score, target);
      if (!result.changed) return;
      setScoreTuning(target);
      selectedRef.current = null;
      setSelected(null);
      highlightRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);
      clearBarHighlight();
      cancelCountIn();
      api.stop();
      stemMixerRef.current?.pause();
      try {
        // Export and reload so alphaTab rebuilds all tie/hammer/slide links
        // and empty beats become proper rests, matching a reopened project.
        // Keep the footer out of the live score and queue the save in order.
        const restoreChords = canonicalizeScoreChords(api.score);
        let cleanBytes: Uint8Array;
        try {
          cleanBytes = exportGp7(api, false);
        } finally {
          restoreChords();
        }
        void queueGpSave(addGpFooter(cleanBytes), jobIdRef.current, {
          title: String(api.score.title ?? ""),
          artist: String(api.score.artist ?? ""),
        });
        api.load(cleanBytes);
      } catch (e) {
        setError(`切换弦数失败：${e instanceof Error ? e.message : String(e)}`);
        api.render();
      }
    },
    [cancelCountIn, clearBarHighlight, queueGpSave],
  );

  const requestTuningChange = useCallback(
    (target: BassTuning) => {
      const api = apiRef.current;
      if (!api?.score || target === scoreTuning) return;
      if (target === 4) {
        const counts = scoreTuningDowngrade(api.score);
        if (counts.dropped > 0) {
          setConfirmTuning(counts);
          return;
        }
      }
      applyScoreTuning(target);
    },
    [applyScoreTuning, scoreTuning],
  );

  const resolveAuditionProgram = useCallback((value: string): number => {
    const program = Number(value);
    return Number.isFinite(program) ? program : 33;
  }, []);

  const startTimbreAudition = useCallback(
    (program?: number) => {
      const api = apiRef.current;
      if (!api?.score || !api.player || !api.isReadyForPlayback) return;
      cancelCountIn();
      // Audition shares the synth with score playback; pause the song in place
      // so the main cursor and scroll position stay untouched.
      if (api.playerState === alphaTab.synth.PlayerState.Playing) {
        api.pause();
      }
      stemMixerRef.current?.pause();
      try {
        api.player.playOneTimeMidiFile(
          buildTimbreAuditionMidi(program ?? resolveAuditionProgram(timbreRef.current)),
        );
      } catch {
        return;
      }
      if (auditionTimerRef.current !== null) {
        window.clearTimeout(auditionTimerRef.current);
      }
      auditioningRef.current = true;
      setAuditioning(true);
      auditionTimerRef.current = window.setTimeout(() => {
        auditionTimerRef.current = null;
        auditioningRef.current = false;
        setAuditioning(false);
      }, TIMBRE_PREVIEW_MS);
    },
    [cancelCountIn, resolveAuditionProgram],
  );

  const toggleTimbreAudition = useCallback(() => {
    if (auditioningRef.current) {
      // Main playback is paused during an audition; pausing the synth cuts the
      // one-time phrase without moving the main tick or cursor.
      try {
        apiRef.current?.player?.pause();
      } catch {
        // Ignore a player that is still shutting down.
      }
      clearAudition();
      return;
    }
    startTimbreAudition();
  }, [clearAudition, startTimbreAudition]);

  const changeTimbre = useCallback(
    (value: string) => {
      setTimbre(value);
      timbreRef.current = value;
      const api = apiRef.current;
      if (!api?.score) return;
      // Regenerating the MIDI file stops the player, so changing the timbre
      // also pauses any running song. Keep the tick, cursor and scroll exactly
      // where they were; the next Play continues from there with the new sound.
      cancelCountIn();
      if (api.playerState === alphaTab.synth.PlayerState.Playing) {
        api.pause();
      }
      const viewer = viewerRef.current;
      const savedTick = api.tickPosition;
      const savedScroll = viewer?.scrollTop ?? 0;
      const program = Number(value);
      if (!Number.isFinite(program)) return;
      applyTimbreToScore(api.score, program);
      const token = ++timbreScrollTokenRef.current;
      const restoreView = () => {
        if (timbreScrollTokenRef.current !== token) return;
        if (viewer?.isConnected) viewer.scrollTop = savedScroll;
      };
      try {
        api.loadMidiForScore();
        api.tickPosition = savedTick;
        setPositionMs(api.timePosition);
        restoreView();
      } catch {
        // The player may still be starting up; the next load applies the program.
      }
      window.requestAnimationFrame(restoreView);
      window.setTimeout(restoreView, 120);
      // If a preview phrase is running, restart it with the newly picked tone.
      if (auditioningRef.current) {
        startTimbreAudition(resolveAuditionProgram(value));
      }
    },
    [cancelCountIn, resolveAuditionProgram, startTimbreAudition],
  );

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

  const closePreferences = useCallback(() => setPrefsOpen(false), []);

  const changePreferences = useCallback((patch: Partial<AppPreferences>) => {
    setAppPrefs((current) => ({ ...current, ...patch }));
  }, []);

  const changeShortcut = useCallback(
    (action: ShortcutAction, binding: string) => {
      setShortcuts((current) => ({ ...current, [action]: binding }));
    },
    [],
  );

  const resetShortcut = useCallback((action: ShortcutAction) => {
    setShortcuts((current) => {
      const def = SHORTCUT_DEFS.find((item) => item.id === action);
      if (!def) return current;
      const target = def.defaultKey;
      const occupied = SHORTCUT_DEFS.find(
        (item) => item.id !== action && current[item.id] === target,
      );
      const next = { ...current, [action]: target };
      if (occupied) next[occupied.id] = current[action];
      return next;
    });
  }, []);

  const resetPreferences = useCallback(() => {
    // Preferences owns only these app-level settings and shortcuts. Theme,
    // playback, right-panel settings and project data stay untouched.
    setAppPrefs({ ...DEFAULT_APP_PREFS });
    setShortcuts({ ...DEFAULT_SHORTCUTS });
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
    const bytes = exportGp7(api);
    const save = queueGpSave(bytes, jobIdRef.current, {
      title: String(api.score.title ?? ""),
      artist: String(api.score.artist ?? ""),
    });
    const blob = new Blob(
      [bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer],
      {
        type: "application/octet-stream",
      },
    );
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${exportBaseName(api.score.title, job, jobId)}-xbass.gp`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 5000);
    await save;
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
      a.download = `${exportBaseName(api.score.title, job, jobId)}-xbass.pdf`;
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
    ? originalKey !== currentKey
      ? `原调 ${originalKeyLabel} · ${
          keyShift > 0 ? `+${keyShift}` : `${keyShift}`
        }`
      : `原调 ${originalKeyLabel}`
    : "";
  const keyTitle = originalKey
    ? `${keyHint}（当前 ${currentKeyLabel}${
        originalKey !== currentKey && stems.length > 0 ? "；分轨仍为原调" : ""
      }）`
    : "";
  const jianpuReference = jianpuReferenceLabel(currentKey, jianpuOctave);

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
  const timbreLabel =
    TIMBRE_OPTIONS.find((option) => option.value === timbre)?.label ?? "指弹电贝斯";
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

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <BrandMark className="logo" />
          <div className="brand-copy">
            <div className="brand-title">
              <h1>XBass</h1>
              <span className="local-badge">LOCAL</span>
            </div>
            <p>音频 → 贝斯谱 → Guitar Pro 7</p>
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
              stemMixerRef.current?.pause();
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
              stemMixerRef.current?.pause();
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
            className={`transport-option ${looping || loopRange ? "active" : ""}`}
            aria-pressed={looping || loopRange !== null}
            title={
              loopRange
                ? "清除片段循环并关闭循环播放"
                : looping
                  ? "关闭循环播放"
                  : "开启循环播放"
            }
            onClick={toggleLoop}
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
          <div
            className={`transport-timbre ${timbreOpen ? "is-open" : ""}`}
            ref={timbreMenuRef}
          >
            <button
              type="button"
              className="transport-timbre-trigger"
              onClick={() => setTimbreOpen((open) => !open)}
              aria-haspopup="listbox"
              aria-expanded={timbreOpen}
              aria-label={`贝斯音色：${timbreLabel}`}
              title="贝斯音色"
            >
              <span className="transport-timbre-label">音色</span>
              <span
                className="timbre-dot"
                style={{ background: TIMBRE_COLORS[timbre] }}
                aria-hidden="true"
              />
              <span className="transport-timbre-value">{timbreLabel}</span>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="m6 9 6 6 6-6" />
              </svg>
            </button>
            {timbreOpen && (
              <div className="timbre-popover" role="listbox" aria-label="贝斯音色">
                {TIMBRE_OPTIONS.map((option) => {
                  const active = timbre === option.value;
                  return (
                    <button
                      key={option.value}
                      type="button"
                      role="option"
                      aria-selected={active}
                      className={`timbre-option ${active ? "is-active" : ""}`}
                      onClick={() => {
                        if (option.value !== timbre) {
                          changeTimbre(option.value);
                        }
                        if (!auditioningRef.current) setTimbreOpen(false);
                      }}
                    >
                      <span className="timbre-option-label">
                        <span
                          className="timbre-dot"
                          style={{ background: TIMBRE_COLORS[option.value] }}
                          aria-hidden="true"
                        />
                        <span>{option.label}</span>
                      </span>
                      {active && (
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d="m5 12.5 4.5 4.5L19 7.5" />
                        </svg>
                      )}
                    </button>
                  );
                })}
                <div className="timbre-popover-sep" aria-hidden="true" />
                <button
                  type="button"
                  className={`timbre-audition-item ${auditioning ? "is-playing" : ""}`}
                  disabled={!score}
                  aria-pressed={auditioning}
                  title={
                    !score
                      ? "生成乐谱后可试听音色"
                      : auditioning
                        ? "停止试听"
                        : "试听当前音色"
                  }
                  onClick={toggleTimbreAudition}
                >
                  {auditioning ? (
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M7 6h10v12H7z" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M8 5.2v13.6L19 12z" />
                    </svg>
                  )}
                  <span>{auditioning ? "停止试听" : "试听当前音色"}</span>
                </button>
              </div>
            )}
          </div>
        </div>
        <div className="top-actions">
          <button
            type="button"
            className="theme-toggle prefs-toggle"
            onClick={() => setPrefsOpen(true)}
            title="首选项"
            aria-label="首选项"
            aria-haspopup="dialog"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
            </svg>
          </button>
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
            title="展开项目栏"
            aria-label="展开项目栏"
            onClick={() => setSidebarCollapsed(false)}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M10 6l6 6-6 6" />
            </svg>
          </button>
          <section className="panel">
            <input
              ref={fileInputRef}
              className="file-input"
              type="file"
              accept=".mp3,.wav,.flac,.m4a,.m4b,.mp4,.aac,.ogg,.oga,.opus,.webm,.mka,.mkv,.wma,.amr,.ape,.wv,.aiff,.aif,audio/*,video/webm,video/x-matroska"
              onChange={onFile}
              disabled={busy}
            />
            <div className="panel-head">
              <h2>项目</h2>
              <div className="panel-head-side">
                <button
                  type="button"
                  className="panel-collapse"
                  title="收起项目栏"
                  aria-label="收起项目栏"
                  onClick={() => setSidebarCollapsed(true)}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M14 6l-6 6 6 6" />
                  </svg>
                  <span>收起</span>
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
              <p className="dropzone-title">
                {pendingFile ? pendingFile.name : "拖入音频"}
              </p>
              <p className="hint">
                {pendingFile
                  ? `${fmtBytes(pendingFile.size)} · 点击更换文件`
                  : "mp3 / wav / flac / m4a / webm 等 · 点击选择"}
              </p>
            </div>
            {pendingFile && !busy && (
              <div className="tuning-picker">
                <span className="tuning-picker-label">贝斯弦数</span>
                <div className="tuning-switch" role="group" aria-label="贝斯弦数">
                  {([4, 5] as const).map((tuning) => (
                    <button
                      key={tuning}
                      type="button"
                      className={pendingTuning === tuning ? "active" : ""}
                      aria-pressed={pendingTuning === tuning}
                      onClick={() => setPendingTuning(tuning)}
                    >
                      <strong>{tuning} 弦</strong>
                      <span>{tuning === 4 ? "EADG" : "BEADG"}</span>
                    </button>
                  ))}
                </div>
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
                      draggable={!isActiveJob(item)}
                      className={`recent-item ${item.status} ${
                        item.id === jobId ? "selected" : ""
                      } ${draggingJob === item.id ? "dragging" : ""}`}
                      aria-current={item.id === jobId ? "true" : undefined}
                      onClick={() => item.id && void restoreJob(item.id, item)}
                      onKeyDown={(event) => {
                        if (event.target !== event.currentTarget) return;
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          if (item.id) void restoreJob(item.id, item);
                        }
                      }}
                      onDragStart={(event) => onJobDragStart(event, item)}
                      onDragEnd={() => setDraggingJob(null)}
                    >
                      <span
                        className={`status-dot ${item.status}`}
                        role="img"
                        aria-label={STATUS_LABEL[item.status] ?? item.status}
                      />
                      <span className="recent-copy">
                        <span className="recent-title" title={item.title || item.id}>
                          {item.title || item.id}
                        </span>
                        <span className="recent-meta">
                          {item.status !== "done"
                            ? `${STATUS_LABEL[item.status] ?? item.status} · `
                            : ""}
                          {formatJobTime(item.createdAt)}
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
                            isActiveJob(item) ? "任务进行中，不能移入垃圾桶" : "移入垃圾桶"
                          }
                          aria-label="移入垃圾桶"
                          disabled={isActiveJob(item)}
                          onKeyDown={(event) => {
                            if (event.key === "Enter" || event.key === " ") {
                              event.stopPropagation();
                            }
                          }}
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
              title="拖到这里移入垃圾桶；点击打开垃圾桶恢复"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10 11v5M14 11v5" />
              </svg>
              <span className="trash-copy">
                <strong>垃圾桶{trashJobs.length > 0 ? ` · ${trashJobs.length}` : ""}</strong>
                {draggingJob ? <span>松手移入垃圾桶</span> : null}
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
                        ? "完成"
                        : statusMain || ""}
                  </span>
                )}
              </span>
              <span className="overview-restore-hint">展开</span>
            </button>
            <section
              className={`flow-card ${!canStart && !busy ? "is-idle" : ""}`}
              aria-live="polite"
            >
              {(canStart || busy) && (
                <button
                  className="primary start-button"
                  type="button"
                  onClick={startJob}
                  disabled={!canStart}
                >
                  {busy ? "处理中…" : "开始转谱"}
                </button>
              )}

              <div className="flow-body">
                <div className="flow-head">
                  <div className="pipeline-actions">
                    {job?.bpm != null && (
                      <span className="chip bpm">
                        ♪ {Math.round(Number(job.bpm))} BPM ·{" "}
                        {job.timeSignature || job.result?.timeSignature || "4/4"}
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
                  {NOTE_EDITOR_ENABLED && (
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
                    乐谱设置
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
                  <span>收起</span>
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
                          <span>歌手</span>
                          <input
                            value={artistDraft}
                            placeholder="未知歌手"
                            aria-label="歌手"
                            onChange={(e) => setArtistDraft(e.target.value)}
                            onBlur={() => void commitSongInfo()}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") e.currentTarget.blur();
                            }}
                          />
                        </label>
                      </div>
                      <div className="score-line">
                        <span className="score-stat">
                          <i>BPM</i>
                          <b>{Math.round(score.tempo)}</b>
                        </span>
                        <span className="score-stat">
                          <i>拍号</i>
                          <b>
                            {job?.result?.timeSignature || job?.timeSignature || "4/4"}
                          </b>
                        </span>
                        <span className="score-stat">
                          <i>小节</i>
                          <b>{score.masterBars.length}</b>
                        </span>
                        <div className="score-key">
                          <div className="score-key-control">
                            <select
                              value={currentKey}
                              aria-label="调式"
                              title={keyTitle}
                              onChange={(e) => changeKey(e.target.value)}
                            >
                              <KeyOptions mode={keyMode} origin={originalKey} />
                            </select>
                            {originalKey && originalKey !== currentKey && (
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
                          </div>
                        </div>
                        <div className="score-tuning">
                          <select
                            value={scoreTuning}
                            aria-label="贝斯弦数"
                            title={
                              scoreTuning === 5
                                ? "标准五弦 BEADG"
                                : "标准四弦 EADG"
                            }
                            onChange={(e) =>
                              requestTuningChange(
                                Number(e.target.value) === 5 ? 5 : 4,
                              )
                            }
                            disabled={busy}
                          >
                            <option value={4} title="标准四弦 EADG">
                              4 弦
                            </option>
                            <option value={5} title="标准五弦 BEADG">
                              5 弦
                            </option>
                          </select>
                        </div>
                      </div>
                    </>
                  ) : pendingFile ? (
                    <>
                      <p className="muted rail-empty">
                        待开始 · 选好调式和弦数后点「开始转谱」
                      </p>
                      <div className="score-line pending-key-line">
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
              ) : railTab === "note" ? (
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
                  <div className="settings-pair">
                    <div className="setting-field">
                      <span>简谱</span>
                      <div
                        className="segmented setting-segmented"
                        role="group"
                        aria-label="简谱显示"
                      >
                        <button
                          type="button"
                          className={!jianpu ? "active" : ""}
                          aria-pressed={!jianpu}
                          title="隐藏简谱"
                          onClick={() => setJianpu(false)}
                        >
                          关闭
                        </button>
                        <button
                          type="button"
                          className={jianpu ? "active" : ""}
                          aria-pressed={jianpu}
                          title="在谱面最下方显示简谱"
                          onClick={() => setJianpu(true)}
                        >
                          显示
                        </button>
                      </div>
                    </div>

                    <div className="setting-field">
                      <span title="调整简谱中无点数字的八度基准">简谱八度调整</span>
                      <div
                        className="segmented setting-segmented jianpu-octave-stepper"
                        role="group"
                        aria-label="简谱八度调整"
                      >
                        <button
                          type="button"
                          className="jianpu-octave-step"
                          disabled={!jianpu || jianpuOctave <= JIANPU_OCTAVE_MIN}
                          title="降低无点数字的八度（下方点数减少）"
                          aria-label="降低简谱八度"
                          onClick={() =>
                            setJianpuOctave((value) =>
                              Math.max(JIANPU_OCTAVE_MIN, value - 1),
                            )
                          }
                        >
                          −
                        </button>
                        <button
                          type="button"
                          className="jianpu-octave-ref"
                          disabled={!jianpu}
                          title={`当前基准 ${jianpuReference}；点击恢复默认 ${
                            jianpuReferenceLabel(currentKey, JIANPU_OCTAVE_DEFAULT)
                          }`}
                          aria-label={`简谱基准 ${jianpuReference}，点击恢复默认`}
                          onClick={() => setJianpuOctave(JIANPU_OCTAVE_DEFAULT)}
                        >
                          {jianpuReference}
                        </button>
                        <button
                          type="button"
                          className="jianpu-octave-step"
                          disabled={!jianpu || jianpuOctave >= JIANPU_OCTAVE_MAX}
                          title="升高无点数字的八度（上方点数减少）"
                          aria-label="升高简谱八度"
                          onClick={() =>
                            setJianpuOctave((value) =>
                              Math.min(JIANPU_OCTAVE_MAX, value + 1),
                            )
                          }
                        >
                          +
                        </button>
                      </div>
                    </div>
                  </div>

                  <div className="settings-divider" aria-hidden="true" />

                  <div className="settings-pair">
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

                    <div className="setting-field">
                      <span>和弦显示</span>
                      <select
                        value={chordMode}
                        aria-label="和弦显示"
                        onChange={(event) =>
                          setChordMode(modeFromStored(event.target.value))
                        }
                      >
                        {CHORD_MODES.map((option) => (
                          <option key={option.value} value={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </select>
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

          <div
            ref={viewerRef}
            className={`viewer ${score ? "has-score" : "is-empty"}`}
          >
            {score && displayLoop && (
              <div className="loop-pill-anchor">
                <div className="loop-pill" role="status" aria-live="polite">
                  <span>
                    循环：第 {displayLoop.startBar + 1}–{displayLoop.endBar + 1} 小节 ·{" "}
                    共 {displayLoop.endBar - displayLoop.startBar + 1} 小节
                  </span>{" "}
                  <button
                    type="button"
                    className="loop-pill-clear"
                    aria-label="清除片段循环"
                    title="清除片段循环"
                    onClick={() => clearLoopRange()}
                  >
                    ×
                  </button>
                </div>
              </div>
            )}
            <div ref={hostRef} className="alphaTab" />
            {!score && (
              <div className="empty">
                {pendingFile ? (
                  <p className="pending-note">
                    已选择「{pendingFile.name}」，点上方「开始转谱」后开始处理。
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
                    <p className="hero-detail">本地处理 · 音频不上传</p>
                    <button
                      className="primary hero-button"
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      选择音频
                    </button>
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
                  移入垃圾桶的任务会保留项目文件，恢复后可以直接继续使用。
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
                          ? ` · 删除于 ${formatJobTime(item.trashedAt)}`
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
              <span className="panel-hint">{trashJobs.length} 个已移入垃圾桶的任务</span>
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

      {confirmTuning && (
        <div
          className="log-modal"
          role="dialog"
          aria-modal="true"
          aria-label="切换为 4 弦谱"
          onClick={() => setConfirmTuning(null)}
        >
          <div className="confirm-card" onClick={(event) => event.stopPropagation()}>
            <p className="eyebrow">CONVERT TUNING</p>
            <h2>切换为 4 弦谱？</h2>
            <p className="confirm-copy">
              当前谱面有 {confirmTuning.dropped} 个音符位于五弦低音 B 弦 0–4
              品，切换为四弦后无法演奏，将移除这些音符；所在拍没有其他音时会转为休止符。
              {confirmTuning.moved > 0
                ? ` 另有 ${confirmTuning.moved} 个音符会移到四弦低音 E 弦（品位降低 5 品，音高不变）。`
                : ""}
              切换后会立即保存到当前项目。
            </p>
            <div className="confirm-actions">
              <button type="button" onClick={() => setConfirmTuning(null)}>
                取消
              </button>
              <button
                type="button"
                className="danger"
                onClick={() => {
                  setConfirmTuning(null);
                  applyScoreTuning(4);
                }}
              >
                移除并切换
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

      {prefsOpen && (
        <PreferencesModal
          prefs={appPrefs}
          shortcuts={shortcuts}
          staveMode={staveMode}
          onChangeStaveMode={setStaveMode}
          stemPreview={{
            stems,
            hidden: hiddenStems,
            summary: stemMenuSummary,
            mixerVisible: stemMixerVisible,
            originalKeyNote:
              originalKey && originalKey !== currentKey
                ? `分轨试听保持原调 ${originalKeyLabel}`
                : null,
            onToggleMixer: setStemMixerVisible,
            onToggleStem: toggleStemVisibility,
            onShowAll: showAllStems,
            onHideAll: hideAllStems,
          }}
          onChangePrefs={changePreferences}
          onChangeShortcut={changeShortcut}
          onResetShortcut={resetShortcut}
          onReset={resetPreferences}
          onClose={closePreferences}
        />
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