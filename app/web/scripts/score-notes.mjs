#!/usr/bin/env node
/**
 * Dump performance-ordered notes from a Guitar Pro or alphaTex score as JSON.
 *
 * Usage:
 *   node scripts/score-notes.mjs score.gp|score.alphatex
 *
 * Output: { "bars": n, "notes": [{ "bar": i, "beat": q, "pitch": m, "dur": d }] }
 * where beat/dur are quarter-note beats in performance order (repeats unrolled,
 * alternate endings ignored) and pitch is the sounding MIDI note number.
 */
import fs from "node:fs";
import path from "node:path";
import { importer } from "@coderline/alphatab";

const file = process.argv[2];
if (!file) {
  console.error("usage: node scripts/score-notes.mjs <score.gp|score.alphatex>");
  process.exit(2);
}
const bytes = fs.readFileSync(file);
const text = path.extname(file).toLowerCase() === ".alphatex"
  ? bytes.toString("utf8")
  : null;
const score = text !== null
  ? importer.ScoreLoader.loadAlphaTex(text)
  : importer.ScoreLoader.loadScoreFromBytes(new Uint8Array(bytes));
const staff = score.tracks?.[0]?.staves?.[0];
if (!staff) {
  console.error("no staff found");
  process.exit(1);
}

const notes = [];
let beatPos = 0;
let playedBars = 0;
let repeatStart = 0;

function emitBar(mbIndex) {
  const bar = staff.bars[mbIndex];
  if (!bar) return;
  let local = 0;
  for (const beat of bar.voices[0].beats) {
    const dur = beat.playbackDuration / 960;
    if (beat.graceType === 0) {
      for (const note of beat.notes) {
        if (note.isTieDestination) continue;
        notes.push({
          bar: playedBars,
          beat: beatPos + local,
          pitch: note.realValue,
          dur: Math.max(dur, 0),
        });
      }
    }
    local += dur;
  }
  beatPos += local;
  playedBars += 1;
}

for (const mb of score.masterBars) {
  if (mb.isRepeatStart) repeatStart = mb.index;
  emitBar(mb.index);
  const extra = Math.max(0, (mb.repeatCount || 1) - 1);
  for (let r = 0; r < extra; r += 1) {
    for (let i = repeatStart; i <= mb.index; i += 1) emitBar(i);
  }
}

process.stdout.write(JSON.stringify({ bars: playedBars, notes }) + "\n");
