import type * as alphaTab from "@coderline/alphatab";

export type ChordDisplayMode = "none" | "diagram" | "name" | "degree";

export type ChordEvent = {
  pc: number;
  quality: string;
  startBeat?: number;
  startRatio?: number;
  confidence?: number;
};

export type ChordBar = {
  index: number;
  start?: number;
  end?: number;
  chords: ChordEvent[];
};

export type ChordsData = {
  version?: number;
  sourceKey?: string | null;
  sourceKeyMode?: string | null;
  source?: string;
  bars: ChordBar[];
};

export type ChordKeyInfo = {
  pc: number;
  mode: "major" | "minor";
  /** Prefer flats (Db/Ab) over sharps (C#/G#) for chord root spelling. */
  flat: boolean;
};

export const CHORD_MODES: { value: ChordDisplayMode; label: string }[] = [
  { value: "none", label: "无" },
  { value: "name", label: "和弦名" },
  { value: "degree", label: "级数" },
];

const SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
const FLAT_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"];

const QUALITY_SUFFIX: Record<string, string> = {
  "": "",
  m: "m",
  "5": "5",
  dim: "dim",
  aug: "aug",
  sus2: "sus2",
  sus4: "sus4",
  "7": "7",
  maj7: "maj7",
  m7: "m7",
  m7b5: "m7b5",
  dim7: "dim7",
  "6": "6",
  m6: "m6",
};

const QUALITY_INTERVALS: Record<string, number[]> = {
  "": [0, 4, 7],
  m: [0, 3, 7],
  "5": [0, 7],
  dim: [0, 3, 6],
  aug: [0, 4, 8],
  sus2: [0, 2, 7],
  sus4: [0, 5, 7],
  "7": [0, 4, 7, 10],
  maj7: [0, 4, 7, 11],
  m7: [0, 3, 7, 10],
  m7b5: [0, 3, 6, 10],
  dim7: [0, 3, 6, 9],
  "6": [0, 4, 7, 9],
  m6: [0, 3, 7, 9],
};

// Semitone offset -> scale-degree label.  Major keys use the major scale;
// minor keys number the natural-minor tonic as 1 (A minor: Am=1m, C=3, E=5).
const MAJOR_DEGREES = [
  "1", "b2", "2", "b3", "3", "4", "#4", "5", "b6", "6", "b7", "7",
];
const MINOR_DEGREES = [
  "1", "b2", "2", "3", "#3", "4", "#4", "5", "6", "#6", "7", "#7",
];

export function qualitySuffix(quality: string): string {
  if (Object.prototype.hasOwnProperty.call(QUALITY_SUFFIX, quality)) {
    return QUALITY_SUFFIX[quality];
  }
  return quality;
}

export function chordName(pc: number, quality: string, flat: boolean): string {
  const names = flat ? FLAT_NAMES : SHARP_NAMES;
  const root = names[((pc % 12) + 12) % 12];
  return `${root}${qualitySuffix(quality)}`;
}

export function degreeName(
  pc: number,
  quality: string,
  key: ChordKeyInfo,
): string {
  const offset = (((pc - key.pc) % 12) + 12) % 12;
  const table = key.mode === "minor" ? MINOR_DEGREES : MAJOR_DEGREES;
  return `${table[offset]}${qualitySuffix(quality)}`;
}

export function parseKeyName(
  keyName?: string | null,
  modeHint?: string | null,
): { pc: number; mode: "major" | "minor"; flat: boolean } | null {
  if (!keyName || typeof keyName !== "string") return null;
  const raw = keyName.trim().replace("♯", "#").replace("♭", "b");
  if (!raw) return null;
  const minorSuffix = raw.endsWith("m");
  const root = minorSuffix ? raw.slice(0, -1) : raw;
  let pc = SHARP_NAMES.indexOf(root);
  let flat = false;
  if (pc < 0) {
    pc = FLAT_NAMES.indexOf(root);
    flat = pc >= 0;
  }
  if (pc < 0) return null;
  const mode: "major" | "minor" =
    modeHint === "minor" || modeHint === "major"
      ? modeHint
      : minorSuffix
        ? "minor"
        : "major";
  return { pc, mode, flat: flat || root.includes("b") };
}

/** Semitone shift from the audio's original key to the score's current key. */
export function sourceToScoreDelta(data: ChordsData | null, key: ChordKeyInfo): number {
  if (!data) return 0;
  const src = parseKeyName(data.sourceKey, data.sourceKeyMode);
  if (!src) return 0;
  return (((key.pc - src.pc) % 12) + 12) % 12;
}

export function modeFromStored(raw: string | null): ChordDisplayMode {
  if (raw === "none" || raw === "name" || raw === "degree") return raw;
  // 和弦图 option was removed for now; old saved values fall back to off.
  return "none";
}

function cartesian(options: number[][]): number[][] {
  let result: number[][] = [[]];
  for (const values of options) {
    const next: number[][] = [];
    for (const prefix of result) {
      for (const value of values) next.push([...prefix, value]);
    }
    result = next;
  }
  return result;
}

type Voicing = { strings: number[]; firstFret: number };

const voicingCache = new Map<string, Voicing>();

/** Build a compact bass chord diagram on the staff's actual tuning. */
export function buildChordVoicing(
  rootPc: number,
  quality: string,
  tuning: number[],
): Voicing {
  // Staff tuning arrives high string -> low string, matching Chord.strings.
  const openStrings = tuning.map((value) => Number(value));
  const qualityKey = quality in QUALITY_INTERVALS ? quality : "";
  const intervals = QUALITY_INTERVALS[qualityKey] ?? QUALITY_INTERVALS[""];
  const cacheKey = `${rootPc}:${qualityKey}:${openStrings.join(",")}`;
  const cached = voicingCache.get(cacheKey);
  if (cached) return cached;

  const chordPcs = new Set(intervals.map((step) => (rootPc + step) % 12));
  const options = openStrings.map((open) => {
    const frets: number[] = [-1];
    for (let fret = 0; fret <= 12; fret += 1) {
      if (chordPcs.has((open + fret) % 12)) frets.push(fret);
    }
    return frets;
  });

  const all = cartesian(options);
  let best: { strings: number[]; firstFret: number; score: number } | null = null;
  for (const candidate of all) {
    const played: { index: number; fret: number; pc: number; pitch: number }[] = [];
    for (let i = 0; i < candidate.length; i += 1) {
      const fret = candidate[i];
      if (fret < 0) continue;
      const pitch = openStrings[i] + fret;
      played.push({ index: i, fret, pc: pitch % 12, pitch });
    }
    if (played.length === 0) continue;
    const pcs = new Set(played.map((item) => item.pc));
    if (!pcs.has(rootPc)) continue;
    let covered = 0;
    for (const step of intervals) {
      if (pcs.has((rootPc + step) % 12)) covered += 1;
    }
    // Require at least root + two other chord tones for 3+ note chords, but
    // still allow a root/fifth-only "5" chord.
    const minCover = Math.min(intervals.length, 3);
    if (covered < minCover) continue;
    const frets = played.map((item) => item.fret);
    const positive = frets.filter((fret) => fret > 0);
    const hasOpen = frets.some((fret) => fret === 0);
    const maxFret = Math.max(...frets);
    // Open strings only belong to nut-position diagrams; never mix an open
    // string with a high fret (that stretches the grid to 6-10 rows).
    if (hasOpen && maxFret > 4) continue;
    // Open shapes start at the nut; closed shapes higher up show their base
    // fret at the left (standard chord-diagram convention).
    const firstFret = hasOpen || positive.length === 0 ? 1 : Math.min(...positive);
    const span = maxFret - Math.min(...positive.length ? positive : [0]);
    if (span > 5) continue;
    const rows = Math.max(3, maxFret - firstFret + 1);
    if (rows > 5) continue;
    const playedIndices = played.map((item) => item.index);
    const lowest = playedIndices[playedIndices.length - 1];
    const lowestPlayed = played[played.length - 1];
    let score = 0;
    score += frets.reduce((sum, fret) => sum + Math.max(0, fret), 0) * 0.24;
    score += maxFret * 0.16;
    score += span * 0.35;
    score += (rows - 3) * 0.55;
    if (firstFret > 1) score += firstFret * 0.22;
    score += (candidate.length - played.length) * 0.9;
    score += (intervals.length - covered) * 1.8;
    if (lowestPlayed.pc !== rootPc) score += 2.4;
    if (lowest !== candidate.length - 1) score += 0.7;
    // Muting a middle string while playing lower-pitched strings is awkward.
    for (let i = 0; i < candidate.length - 1; i += 1) {
      if (candidate[i] < 0 && played.some((item) => item.index > i)) {
        score += 0.8;
      }
    }
    if (candidate.every((fret) => fret <= 0)) score -= 0.4;
    if (!best || score < best.score) {
      best = { strings: candidate, firstFret, score };
    }
  }

  if (!best) {
    // Extremely defensive fallback: root on the lowest string, others muted.
    const index = openStrings.length - 1;
    const rootFret = (((rootPc - (openStrings[index] % 12)) % 12) + 12) % 12;
    const strings = openStrings.map(() => -1);
    if (index >= 0) strings[index] = rootFret;
    const voicing = { strings, firstFret: rootFret > 1 ? rootFret : 1 };
    voicingCache.set(cacheKey, voicing);
    return voicing;
  }
  const voicing = { strings: best.strings, firstFret: best.firstFret };
  voicingCache.set(cacheKey, voicing);
  return voicing;
}

type XbassChordMeta = {
  canonicalName: string;
  displayName: string;
};

function chordMeta(chord: any): XbassChordMeta | null {
  return (chord?.__xbassChord as XbassChordMeta | undefined) ?? null;
}

function allStaves(score: any): any[] {
  const staves: any[] = [];
  for (const track of score?.tracks ?? []) {
    for (const staff of track.staves ?? []) staves.push(staff);
  }
  return staves;
}

export function clearScoreChords(score: any): void {
  for (const staff of allStaves(score)) {
    for (const bar of staff.bars ?? []) {
      for (const voice of bar.voices ?? []) {
        for (const beat of voice.beats ?? []) {
          if (beat.chordId) beat.chordId = null;
        }
      }
    }
    if (staff.chords) staff.chords = null;
  }
}

function barDurationTicks(bar: any): number {
  try {
    const value = bar?.masterBar?.calculateDuration?.();
    if (typeof value === "number" && value > 0) return value;
  } catch {
    // Fall through to summing beat durations.
  }
  let total = 0;
  for (const voice of bar?.voices ?? []) {
    for (const beat of voice.beats ?? []) {
      const duration = Number(beat?.playbackDuration);
      if (Number.isFinite(duration) && duration > 0) total += duration;
    }
  }
  return total > 0 ? total : 3840;
}

function pickBeatForRatio(bar: any, ratio: number): any | null {
  const barTicks = barDurationTicks(bar);
  const target = Math.round(Math.max(0, Math.min(1, ratio)) * barTicks);
  let best: { beat: any; distance: number; voiceRank: number } | null = null;
  const voices = bar?.voices ?? [];
  for (let voiceIndex = 0; voiceIndex < voices.length; voiceIndex += 1) {
    const voice = voices[voiceIndex];
    for (const beat of voice.beats ?? []) {
      const start = Number(beat?.playbackStart) || 0;
      const distance = Math.abs(start - target);
      // Prefer the first voice on ties, then the earliest beat when two beats
      // are equally close (keeps the chord anchored before the change).
      if (
        !best ||
        distance < best.distance - 0.5 ||
        (Math.abs(distance - best.distance) <= 0.5 &&
          (voiceIndex < best.voiceRank ||
            (voiceIndex === best.voiceRank &&
              start < (Number(best.beat?.playbackStart) || 0))))
      ) {
        best = { beat, distance, voiceRank: voiceIndex };
      }
    }
  }
  return best?.beat ?? null;
}

export function applyChordsToScore(
  score: any,
  data: ChordsData | null,
  key: ChordKeyInfo,
  mode: ChordDisplayMode,
  alphaTabModel: typeof alphaTab.model,
): void {
  if (!score) return;
  if (mode === "none") {
    clearScoreChords(score);
    if (score.stylesheet) {
      score.stylesheet.globalDisplayChordDiagramsInScore = false;
      score.stylesheet.globalDisplayChordDiagramsOnTop = false;
    }
    return;
  }
  if (!data) return;
  clearScoreChords(score);
  if (score.stylesheet) {
    score.stylesheet.globalDisplayChordDiagramsInScore = mode === "diagram";
    // The all-chords diagram list at the top of the score wastes vertical
    // space; keep it off for now (a future toggle can expose this again).
    score.stylesheet.globalDisplayChordDiagramsOnTop = false;
  }
  const staff = score?.tracks?.[0]?.staves?.[0];
  if (!staff || !Array.isArray(data.bars)) return;
  const delta = sourceToScoreDelta(data, key);
  const tuning = Array.isArray(staff.tuning) ? staff.tuning.map(Number) : [];
  const bars: any[] = staff.bars ?? [];
  const ChordCtor = (alphaTabModel as any)?.Chord;
  if (!ChordCtor) return;

  let idCounter = 0;
  for (const barData of data.bars) {
    const bar = bars[barData.index];
    if (!bar || !Array.isArray(barData.chords) || barData.chords.length === 0) {
      continue;
    }
    for (const chordData of barData.chords) {
      const ratio =
        typeof chordData.startRatio === "number" && Number.isFinite(chordData.startRatio)
          ? chordData.startRatio
          : 0;
      const beat = pickBeatForRatio(bar, ratio);
      if (!beat) continue;
      const rootPc = (((Number(chordData.pc) || 0) + delta) % 12 + 12) % 12;
      const quality = String(chordData.quality ?? "");
      const canonicalName = chordName(rootPc, quality, key.flat);
      const displayName =
        mode === "degree" ? degreeName(rootPc, quality, key) : canonicalName;

      const chord = new ChordCtor();
      chord.name = displayName;
      chord.showName = true;
      chord.showDiagram = mode === "diagram";
      if (mode === "diagram" && tuning.length > 0) {
        const voicing = buildChordVoicing(rootPc, quality, tuning);
        chord.strings = voicing.strings;
        chord.firstFret = voicing.firstFret;
      }
      (chord as any).__xbassChord = { canonicalName, displayName } as XbassChordMeta;

      idCounter += 1;
      const chordId = `xbass_${staff.index ?? 0}_${barData.index}_${idCounter}`;
      staff.addChord(chordId, chord);
      beat.chordId = chordId;
    }
  }
}

/** Temporarily swap display names (e.g. degrees) back to standard chord names. */
export function canonicalizeScoreChords(score: any): () => void {
  const saved: { chord: any; name: string }[] = [];
  for (const staff of allStaves(score)) {
    const chords = staff.chords;
    if (!chords) continue;
    for (const chord of chords.values()) {
      const meta = chordMeta(chord);
      if (!meta || chord.name === meta.canonicalName) continue;
      saved.push({ chord, name: chord.name });
      chord.name = meta.canonicalName;
    }
  }
  return () => {
    for (const item of saved) {
      item.chord.name = item.name;
    }
  };
}

export function scoreHasChords(score: any): boolean {
  for (const staff of allStaves(score)) {
    if (staff.chords && staff.chords.size > 0) return true;
  }
  return false;
}
