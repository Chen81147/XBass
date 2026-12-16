#!/usr/bin/env python3
"""Convert a General MIDI drum MIDI file into read-only alphaTex percussion.

The bass converter assumes a monophonic pitched instrument.  Drums are a
different notation problem: several pieces hit at once, every piece maps to a
fixed percussion articulation, and hits are quantized straight onto a 16th
grid aligned with Beat This! downbeats.  Triplets/swing are intentionally not
interpreted in this first version.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import mido

from midi_to_alphatex import BeatGrid, _tex_string, tempo_map, tick_to_seconds

# GM drum key -> alphaTab built-in articulation name (``\articulation defaults``).
# Keys 27-34 are percussion effects alphaTab's default kit does not define;
# they are counted as unsupported and left out of the score.
DRUM_ARTICULATIONS: dict[int, str] = {
    35: "KickHit",
    36: "KickHit2",
    37: "SnareSidestick",
    38: "SnareHit",
    39: "HandClapHit",
    40: "SnareHit",
    41: "LowFloorTomHit",
    42: "HiHatClosed",
    43: "VeryLowTomHit",
    44: "PedalHiHathit",
    45: "LowTomHit",
    46: "HiHatOpen",
    47: "MidTomHit",
    48: "HighTomHit",
    49: "Crashhighhit",
    50: "HighFloorTomHit",
    51: "Ridemiddle",
    52: "Chinahit",
    53: "Ridebell",
    54: "Tambourinehit",
    55: "Splashhit",
    56: "Cowbellmediumhit",
    57: "Crashmediumhit",
    58: "Vibraslaphit",
    59: "Rideedge",
    60: "HandHit",
    61: "HandSlap",
    62: "Congahighmute",
    63: "Congahighhit",
    64: "Congalowhit",
    65: "Timbalehighhit",
    66: "Timbalelowhit",
    67: "Agogohighhit",
    68: "Agogotowhit",
    69: "Cabasahit",
    70: "LeftMaracahit",
    71: "Whistlehighhit",
    72: "Whistlelowhit",
    73: "Guirohit",
    74: "Guiroscrapreturn",
    75: "Claveshit",
    76: "Woodblockhighhit",
    77: "Woodblocklowhit",
    78: "Cuicamute",
    79: "Cuicaopen",
    80: "Trianglehit",
    81: "Trianglehit",
    82: "Shakerhit",
    83: "JingleBellhit",
    84: "BellTreehit",
    85: "Castanetshit",
    86: "Surdohit",
    87: "Surdomute",
}

DRUM_NAMES_ZH: dict[int, str] = {
    35: "底鼓",
    36: "底鼓",
    38: "军鼓",
    39: "拍手",
    40: "军鼓",
    41: "落地通鼓",
    42: "踩镲",
    43: "极低通鼓",
    44: "踩镲（踩踏板）",
    45: "低通鼓",
    46: "开镲",
    47: "中通鼓",
    48: "高通鼓",
    49: "强音镲",
    50: "高通鼓",
    51: "叮叮镲",
    52: "中国镲",
    53: "叮叮镲镲帽",
    54: "铃鼓",
    55: "水镲",
    56: "牛铃",
    57: "强音镲",
    58: "响环",
    59: "叮叮镲镲边",
}


@dataclass
class DrumHit:
    start: float
    pitch: int
    velocity: int


def parse_drum_hits(path: Path) -> list[DrumHit]:
    mid = mido.MidiFile(path)
    tempos = tempo_map(mid)
    hits: list[DrumHit] = []
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if (
                msg.type == "note_on"
                and getattr(msg, "channel", 0) == 9
                and msg.velocity > 0
            ):
                hits.append(
                    DrumHit(
                        start=tick_to_seconds(tick, mid.ticks_per_beat, tempos),
                        pitch=int(msg.note),
                        velocity=int(msg.velocity),
                    )
                )
    return sorted(hits, key=lambda hit: (hit.start, hit.pitch))


def build_grid(tempo: dict | None, hits: list[DrumHit], bpm: float) -> dict[int, dict[str, DrumHit]]:
    """Quantize hits to 16th slots and group simultaneous hits per articulation."""
    grid = BeatGrid(tempo, hits, bpm)  # type: ignore[arg-type] - only needs .start
    raw: list[tuple[int, DrumHit, str]] = []
    dropped = 0
    for hit in hits:
        name = DRUM_ARTICULATIONS.get(hit.pitch)
        if not name:
            dropped += 1
            continue
        slot = int(round(grid.position(hit.start) * 4))
        raw.append((slot, hit, name))

    if raw:
        min_slot = min(item[0] for item in raw)
        lead = max(0, -(min_slot // 16)) * 16  # ceil to whole bars
    else:
        lead = 0

    grouped: dict[int, dict[str, DrumHit]] = {}
    dropped = 0
    collisions = 0
    for slot, hit, name in raw:
        slot += lead
        bucket = grouped.setdefault(slot, {})
        previous = bucket.get(name)
        if previous is None:
            bucket[name] = hit
        else:
            collisions += 1
            if hit.velocity > previous.velocity:
                bucket[name] = hit
    return {"grouped": grouped, "dropped": dropped, "collisions": collisions, "grid": grid}


def to_alphatex(
    grouped: dict[int, dict[str, DrumHit]],
    bpm: float,
    title: str,
    artist: str,
    total_bars: int,
) -> str:
    lines = [
        f'\\title "{_tex_string(title)}"',
        f'\\artist "{_tex_string(artist)}"',
        f"\\tempo {bpm:.0f}",
        "\\ts (4 4)",
        '\\track "Drums" { instrument percussion }',
        "\\clef neutral",
        "\\articulation defaults",
        ":16",
    ]
    for bar in range(total_bars):
        tokens: list[str] = []
        for slot in range(bar * 16, bar * 16 + 16):
            bucket = grouped.get(slot)
            if not bucket:
                tokens.append("r")
                continue
            ordered = sorted(bucket.values(), key=lambda hit: (hit.pitch, hit.velocity))
            names = [DRUM_ARTICULATIONS[hit.pitch] for hit in ordered]
            tokens.append(names[0] if len(names) == 1 else f"({' '.join(names)})")
        lines.append(" ".join(tokens) + " |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="XBass drum MIDI -> alphaTex")
    ap.add_argument("midi", type=Path)
    ap.add_argument("-o", "--output", type=Path, default=None)
    ap.add_argument("--title", default="Untitled")
    ap.add_argument("--artist", default="Unknown")
    ap.add_argument("--bpm", type=float, default=None)
    ap.add_argument(
        "--tempo-json",
        type=Path,
        default=None,
        help="Beat This! tempo.json with beat/downbeat timestamps for bar alignment",
    )
    ap.add_argument(
        "--stats-json",
        type=Path,
        default=None,
        help="write a machine-readable drum score summary",
    )
    args = ap.parse_args()

    hits = parse_drum_hits(args.midi)
    tempo: dict | None = None
    if args.tempo_json:
        try:
            tempo = json.loads(args.tempo_json.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"tempo-json ignored: {exc}", file=sys.stderr)
    bpm = float(
        args.bpm
        or (float(tempo["bpm"]) if tempo and tempo.get("bpm") else 120.0)
    )
    built = build_grid(tempo, hits, bpm)
    grouped: dict[int, dict[str, DrumHit]] = built["grouped"]  # type: ignore[assignment]
    grid: BeatGrid = built["grid"]  # type: ignore[assignment]
    dropped: int = built["dropped"]  # type: ignore[assignment]
    collisions: int = built["collisions"]  # type: ignore[assignment]

    emitted = sum(len(bucket) for bucket in grouped.values())
    last_slot = max(grouped, default=-1)
    total_bars = max(1, last_slot // 16 + 1) if last_slot >= 0 else 1
    tex = to_alphatex(grouped, bpm, args.title, args.artist, total_bars)

    by_pitch: dict[int, int] = {}
    by_articulation: dict[str, int] = {}
    for bucket in grouped.values():
        for hit in bucket.values():
            by_pitch[hit.pitch] = by_pitch.get(hit.pitch, 0) + 1
            name = DRUM_ARTICULATIONS[hit.pitch]
            by_articulation[name] = by_articulation.get(name, 0) + 1

    stats = {
        "notes": emitted,
        "bars": total_bars,
        "bpm": round(bpm, 2),
        "sourceHits": len(hits),
        "droppedUnsupported": dropped,
        "mergedCollisions": collisions,
        "empty": emitted == 0,
        "composition": [
            {
                "pitch": pitch,
                "label": DRUM_NAMES_ZH.get(pitch, f"GM {pitch}"),
                "hits": count,
            }
            for pitch, count in sorted(by_pitch.items(), key=lambda item: (-item[1], item[0]))
        ],
        "articulations": by_articulation,
        "beatGrid": {"folded": grid.folded, "filled": grid.filled},
        "title": args.title,
        "artist": args.artist,
    }
    if args.stats_json:
        args.stats_json.parent.mkdir(parents=True, exist_ok=True)
        args.stats_json.write_text(
            json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(tex, encoding="utf-8")
        print(
            f"wrote {args.output} ({emitted} hits, {total_bars} bars, {bpm:.1f} BPM, "
            f"dropped unsupported={dropped})"
        )
    else:
        print(tex)


if __name__ == "__main__":
    main()
