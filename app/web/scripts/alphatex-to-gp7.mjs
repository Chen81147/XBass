#!/usr/bin/env node
/**
 * alphaTex -> Guitar Pro 7 (.gp) using alphaTab's headless JS exporter.
 *
 * Usage:
 *   node scripts/alphatex-to-gp7.mjs input.alphatex output.gp [--kit standard|room|jazz|brush]
 */
import fs from "node:fs";
import path from "node:path";
import { importer, exporter, Settings } from "@coderline/alphatab";

// GM drum kit programs on the percussion channel, matching the bundled
// SONiVOX SoundFont bank 128 presets.
const KIT_PROGRAMS = { standard: 0, room: 8, jazz: 32, brush: 40 };

const args = process.argv.slice(2);
let input = "";
let output = "";
let kit = "standard";
for (let i = 0; i < args.length; i += 1) {
  const arg = args[i];
  if (arg === "--kit") {
    kit = args[i + 1] ?? "";
    i += 1;
  } else if (!input) {
    input = arg;
  } else if (!output) {
    output = arg;
  }
}
if (!input || !output) {
  console.error(
    "usage: node scripts/alphatex-to-gp7.mjs <input.alphatex> <output.gp> [--kit standard|room|jazz|brush]",
  );
  process.exit(2);
}
if (!Object.hasOwn(KIT_PROGRAMS, kit)) {
  console.error(`unknown drum kit: ${kit}`);
  process.exit(2);
}

const tex = fs.readFileSync(input, "utf8");
const settings = new Settings();
const score = importer.ScoreLoader.loadAlphaTex(tex, settings);

if (!score.tracks || score.tracks.length === 0) {
  console.error("no tracks parsed from alphaTex");
  process.exit(1);
}

// alphaTex writes `\instrument percussion` as an explicit program automation
// on the first beat (program 25), and percussion tracks are reset to program 0
// while the score model finishes. Apply the chosen kit to both the track and
// its instrument automations so the GPIF/sound automation carries the kit
// (0 Standard, 8 Room, 32 Jazz, 40 Brush) instead of falling back to 25.
const program = KIT_PROGRAMS[kit];
for (const track of score.tracks) {
  if (!track.isPercussion) continue;
  track.playbackInfo.program = program;
  for (const staff of track.staves) {
    for (const bar of staff.bars) {
      for (const voice of bar.voices) {
        for (const beat of voice.beats) {
          for (const automation of beat.automations ?? []) {
            if (automation.type === 2) automation.value = program;
          }
        }
      }
    }
  }
}

const gp7 = new exporter.Gp7Exporter();
const bytes = gp7.export(score, settings);
fs.mkdirSync(path.dirname(output), { recursive: true });
fs.writeFileSync(output, Buffer.from(bytes));
console.log(
  `wrote ${output} (${bytes.length} bytes, ${score.tracks.length} track(s), kit=${kit})`,
);
