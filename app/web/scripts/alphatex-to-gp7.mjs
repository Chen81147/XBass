#!/usr/bin/env node
/**
 * alphaTex -> Guitar Pro 7 (.gp) using alphaTab's headless JS exporter.
 *
 * Usage:
 *   node scripts/alphatex-to-gp7.mjs input.alphatex output.gp
 */
import fs from "node:fs";
import path from "node:path";
import { importer, exporter, Settings } from "@coderline/alphatab";

const [, , input, output] = process.argv;
if (!input || !output) {
  console.error("usage: node scripts/alphatex-to-gp7.mjs <input.alphatex> <output.gp>");
  process.exit(2);
}

const tex = fs.readFileSync(input, "utf8");
const settings = new Settings();
const score = importer.ScoreLoader.loadAlphaTex(tex, settings);

if (!score.tracks || score.tracks.length === 0) {
  console.error("no tracks parsed from alphaTex");
  process.exit(1);
}

const gp7 = new exporter.Gp7Exporter();
const bytes = gp7.export(score, settings);
fs.mkdirSync(path.dirname(output), { recursive: true });
fs.writeFileSync(output, Buffer.from(bytes));
console.log(`wrote ${output} (${bytes.length} bytes, ${score.tracks.length} track(s))`);