#!/usr/bin/env python3
"""Convert a General MIDI drum MIDI file into a publication-style drum score.

The notation follows standard drum-kit publishing conventions:

* neutral clef, 4/4, 16th-note quantization (no triplets/swing in this version);
* two independent voices:
  - upper voice (hands): cymbals, hi-hat, snare, toms and percussion, stems up;
  - lower voice (feet): kick drum and hi-hat pedal, stems down;
* each voice gets its own durations, rests, ties-by-rhythm and beat beaming;
* empty bars are written as a whole-bar rest;
* no automatic dynamics, accents, ghost notes or ornaments are inferred from
  model confidence: the score only encodes the recognized drum hits.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import mido

# GM drum key -> alphaTab built-in articulation name (``\articulation defaults``).
# Only the core acoustic drum kit is engraved. Auxiliary/latin percussion
# (tambourine, cabasa, maracas, shakers, cowbell, timbales, ...) is discarded
# from the score: Dettato tends to predict those classes for hi-hat/cymbal
# bleed, and alphaTab scatters them across the staff with huge ledger lines.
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
    55: "Splashhit",
    57: "Crashmediumhit",
    59: "Rideedge",
}

DRUM_NAMES_ZH: dict[int, str] = {
    35: "底鼓",
    36: "底鼓",
    37: "军鼓边击",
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
    60: "高音邦戈",
    61: "低音邦戈",
    62: "高音康加（闷）",
    63: "高音康加",
    64: "低音康加",
    65: "高音天巴",
    66: "低音天巴",
    67: "高音阿狗狗",
    68: "低音阿狗狗",
    69: "Cabasa",
    70: "Maraca",
    71: "高音哨",
    72: "低音哨",
    73: "Guiro",
    74: "Guiro 刮奏",
    75: "Claves",
    76: "高音木鱼",
    77: "低音木鱼",
    78: "Cuica（闷）",
    79: "Cuica（开）",
    80: "三角铁",
    81: "三角铁（开）",
    82: "Shaker",
    83: "Jingle Bell",
    84: "Bell Tree",
    85: "响板",
    86: "Surdo（闷）",
    87: "Surdo（开）",
}

# Drum families used to pick a playback kit automatically from the recognized
# performance (the score itself is identical for all kits).
KIT_ROLES: dict[str, frozenset[int]] = {
    "kick": frozenset({35, 36}),
    "snare": frozenset({37, 38, 39, 40}),
    "hat": frozenset({42, 44, 46}),
    "ride": frozenset({51, 52, 53, 59}),
    "crash": frozenset({49, 55, 57}),
    "tom": frozenset({41, 43, 45, 47, 48, 50}),
}

DRUM_KIT_LABELS: dict[str, str] = {
    "standard": "Standard",
    "room": "Room",
    "jazz": "Jazz",
    "brush": "Brush",
}

# Feet are notated in the lower voice with stems down; everything else belongs
# to the upper (hands) voice with stems up.
FOOT_PITCHES = frozenset({35, 36, 44})

BAR_SLOTS = 16  # 4/4 on a 16th grid
BEAT_SLOTS = 4  # four 16th notes per quarter note


@dataclass
class DrumHit:
    start: float
    pitch: int
    velocity: int


# --------------------------------------------------------------------------- MIDI timing


def tempo_map(mid: mido.MidiFile) -> list[tuple[int, int]]:
    """(absolute tick, microseconds per beat) for every tempo change."""
    events: list[tuple[int, int]] = []
    tick = 0
    for msg in mido.merge_tracks(mid.tracks):
        tick += msg.time
        if msg.type == "set_tempo":
            events.append((tick, msg.tempo))
    if not events:
        events = [(0, 500000)]
    return events


def tick_to_seconds(tick: int, ticks_per_beat: int, tempos: list[tuple[int, int]]) -> float:
    seconds = 0.0
    last_tick = 0
    tempo = tempos[0][1]
    for change_tick, new_tempo in tempos:
        if change_tick >= tick:
            break
        seconds += mido.tick2second(change_tick - last_tick, ticks_per_beat, tempo)
        last_tick = change_tick
        tempo = new_tempo
    seconds += mido.tick2second(tick - last_tick, ticks_per_beat, tempo)
    return seconds


class BeatGrid:
    """Map seconds to beat positions on a regularised beat grid.

    Beat This! timestamps follow the performance, but they can contain extra
    half-beat entries. Detected beats are folded onto integer beat slots,
    missing slots are interpolated, and the first downbeat anchors bar lines to
    the recording. ``position`` can be negative for pickup hits; the builder
    prepends whole empty bars so they still land before bar 1.
    """

    def __init__(self, tempo: dict | None, hits: list[DrumHit], bpm: float):
        tempo = tempo or {}
        self.period = float(
            tempo.get("beatPeriod") or (60.0 / bpm if bpm else 0.5)
        )
        raw_beats = [float(x) for x in (tempo.get("beats") or [])]
        raw_downbeats = [float(x) for x in (tempo.get("downbeats") or [])]
        earliest = min((hit.start for hit in hits), default=0.0)

        anchor = raw_downbeats[0] if raw_downbeats else (
            raw_beats[0] if raw_beats else earliest
        )
        # Extend the detected bar grid backwards to t=0 so an intro without
        # detected beats becomes leading empty measures instead of vanishing.
        if (raw_beats or raw_downbeats) and self.period > 0 and anchor > 0:
            bar_span = self.period * 4.0
            anchor -= math.floor(anchor / bar_span) * bar_span
        self.anchor = anchor

        self.beat_times: list[float] = []
        self.beat_indices: list[int] = []
        self.folded = 0
        self.filled = 0
        if len(raw_beats) < 2 or self.period <= 0:
            return

        slots: dict[int, float] = {}
        for t in raw_beats:
            slot = round((t - anchor) / self.period)
            expected = anchor + slot * self.period
            current = slots.get(slot)
            if current is None or abs(t - expected) < abs(current - expected):
                slots[slot] = t
        keys = sorted(slots)
        self.folded = len(raw_beats) - len(keys)
        self.filled = (keys[-1] - keys[0] + 1) - len(keys)
        if len(keys) < 2:
            return

        times: list[float] = []
        indices: list[int] = []
        for left, right in zip(keys, keys[1:]):
            start, end = slots[left], slots[right]
            span = right - left
            for slot in range(left, right):
                times.append(start + (end - start) * (slot - left) / span)
                indices.append(slot)
        times.append(slots[keys[-1]])
        indices.append(keys[-1])

        clean_times: list[float] = []
        clean_indices: list[int] = []
        for slot, t in zip(indices, times):
            if clean_times and t <= clean_times[-1]:
                continue
            clean_times.append(t)
            clean_indices.append(slot)
        if len(clean_times) >= 2:
            self.beat_times = clean_times
            self.beat_indices = clean_indices

    def position(self, t: float) -> float:
        if not self.beat_times:
            return (t - self.anchor) / self.period

        i = bisect.bisect_right(self.beat_times, t) - 1
        if i < 0:
            return self.beat_indices[0] + (t - self.beat_times[0]) / self.period
        if i >= len(self.beat_times) - 1:
            return self.beat_indices[-1] + (t - self.beat_times[-1]) / self.period
        start = self.beat_times[i]
        span = self.beat_times[i + 1] - start
        if span <= 0:
            return float(self.beat_indices[i])
        return self.beat_indices[i] + (t - start) / span


def _tex_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


# --------------------------------------------------------------------------- input / quantization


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


def build_grid(
    tempo: dict | None, hits: list[DrumHit], bpm: float
) -> dict[str, object]:
    """Quantize hits to 16th slots and group simultaneous hits per articulation."""
    grid = BeatGrid(tempo, hits, bpm)
    raw: list[tuple[int, DrumHit, str]] = []
    dropped = 0
    dropped_auxiliary = 0
    dropped_by_pitch: dict[int, int] = {}
    for hit in hits:
        name = DRUM_ARTICULATIONS.get(hit.pitch)
        if not name:
            if 27 <= hit.pitch <= 87:
                dropped_auxiliary += 1
            else:
                dropped += 1
            dropped_by_pitch[hit.pitch] = dropped_by_pitch.get(hit.pitch, 0) + 1
            continue
        slot = int(round(grid.position(hit.start) * 4))
        raw.append((slot, hit, name))

    if raw:
        min_slot = min(item[0] for item in raw)
        lead = max(0, -(min_slot // BAR_SLOTS)) * BAR_SLOTS
    else:
        lead = 0

    grouped: dict[int, dict[str, DrumHit]] = {}
    collisions = 0
    for slot, hit, name in raw:
        bucket = grouped.setdefault(slot + lead, {})
        previous = bucket.get(name)
        if previous is None:
            bucket[name] = hit
        else:
            collisions += 1
            if hit.velocity > previous.velocity:
                bucket[name] = hit
    return {
        "grouped": grouped,
        "dropped": dropped,
        "dropped_auxiliary": dropped_auxiliary,
        "dropped_by_pitch": dropped_by_pitch,
        "collisions": collisions,
        "grid": grid,
    }


# --------------------------------------------------------------------------- drum kits


def recommend_drum_kit(
    grouped: dict[int, dict[str, DrumHit]], total_bars: int, bpm: float
) -> dict[str, object]:
    """Pick a fitting GM playback kit from the recognized drum performance.

    The heuristic looks at tempo, note density, average velocity and which
    families of the kit carry the groove. It only chooses the playback timbre:
    the engraved drum positions and rhythms never depend on this choice.
    """
    hits = [hit for bucket in grouped.values() for hit in bucket.values()]
    total = len(hits)
    bars = max(1, total_bars)
    if total == 0:
        return {
            "recommended": "standard",
            "label": DRUM_KIT_LABELS["standard"],
            "reason": "没有套鼓鼓点，使用标准鼓组",
            "metrics": {"hits": 0, "perBar": 0.0, "avgVelocity": 0.0},
        }

    avg_velocity = sum(hit.velocity for hit in hits) / total
    density = total / bars
    counts = {role: 0 for role in KIT_ROLES}
    for hit in hits:
        for role, pitches in KIT_ROLES.items():
            if hit.pitch in pitches:
                counts[role] += 1
                break
    ratios = {role: count / total for role, count in counts.items()}

    kit = "standard"
    reason = "节奏型和力度适中，适合标准鼓组"
    if avg_velocity <= 68.0 and density <= 8.0:
        kit = "brush"
        reason = "力度轻柔、鼓点较稀疏，适合 Brush 刷奏鼓组"
    elif ratios["ride"] >= 0.22 and ratios["kick"] <= 0.18:
        kit = "jazz"
        reason = "叮叮镲占比高、底鼓克制，适合 Jazz 爵士鼓组"
    elif (
        avg_velocity >= 84.0
        and density >= 10.0
        and (ratios["kick"] + ratios["snare"]) >= 0.40
    ):
        kit = "room"
        reason = "鼓点密集、军鼓与底鼓突出，适合 Room 房间鼓组"

    metrics = {
        "hits": total,
        "perBar": round(density, 2),
        "bpm": round(float(bpm), 2),
        "avgVelocity": round(avg_velocity, 1),
        "kickRatio": round(ratios["kick"], 3),
        "snareRatio": round(ratios["snare"], 3),
        "hatRatio": round(ratios["hat"], 3),
        "rideRatio": round(ratios["ride"], 3),
        "crashRatio": round(ratios["crash"], 3),
        "tomRatio": round(ratios["tom"], 3),
    }
    return {
        "recommended": kit,
        "label": DRUM_KIT_LABELS[kit],
        "reason": reason,
        "metrics": metrics,
    }


# --------------------------------------------------------------------------- notation


# Duration in 16th-note slots -> (alphaTex duration token, dotted flag).
_REST_DURATION: dict[int, tuple[str, bool]] = {
    1: (":16", False),
    2: (":8", False),
    3: (":8", True),
    4: (":4", False),
}


def _beat_token(
    duration_slots: int,
    names: list[str] | None,
) -> str:
    """One alphaTex beat: either a chord/single note or a rest."""
    duration, dotted = _REST_DURATION[duration_slots]
    content = "r" if not names else (
        names[0] if len(names) == 1 else "(" + " ".join(names) + ")"
    )
    dot = "{d}" if dotted else ""
    return f"{duration} {content}{dot}"


def _voice_start(names: list[str]) -> list[str]:
    """Order simultaneous articulations consistently (low staff line first)."""
    return sorted(names)


def _bar_events(
    slots: dict[int, list[str]],
) -> list[str]:
    """Build one bar of a single voice with independent beats and rests."""
    if not slots:
        return [":1 r"]

    tokens: list[str] = []
    for beat in range(4):
        base = beat * BEAT_SLOTS
        positions = sorted(p for p in slots if base <= p < base + BEAT_SLOTS)
        if not positions:
            tokens.append(":4 r")
            continue
        offset = 0
        while offset < BEAT_SLOTS:
            absolute = base + offset
            if absolute in slots:
                following = [p for p in positions if p > absolute]
                next_offset = (following[0] - base) if following else BEAT_SLOTS
                length = next_offset - offset
                tokens.append(_beat_token(length, _voice_start(slots[absolute])))
                offset = next_offset
            else:
                following = [p for p in positions if p >= absolute]
                next_offset = (following[0] - base) if following else BEAT_SLOTS
                length = next_offset - offset
                tokens.append(_beat_token(length, None))
                offset = next_offset
    return tokens


def _split_slots(
    grouped: dict[int, dict[str, DrumHit]], total_bars: int
) -> tuple[list[dict[int, list[str]]], list[dict[int, list[str]]]]:
    """Split quantized hits into per-bar hand (upper) and foot (lower) voices."""
    hands: list[dict[int, list[str]]] = [{} for _ in range(total_bars)]
    feet: list[dict[int, list[str]]] = [{} for _ in range(total_bars)]
    for slot, bucket in grouped.items():
        bar = slot // BAR_SLOTS
        if bar < 0 or bar >= total_bars:
            continue
        rel = slot % BAR_SLOTS
        for hit in bucket.values():
            name = DRUM_ARTICULATIONS[hit.pitch]
            target = feet if hit.pitch in FOOT_PITCHES else hands
            names = target[bar].setdefault(rel, [])
            if name not in names:
                names.append(name)
    return hands, feet


def to_alphatex(
    grouped: dict[int, dict[str, DrumHit]],
    bpm: float,
    title: str,
    artist: str,
    total_bars: int,
) -> str:
    hands, feet = _split_slots(grouped, total_bars)
    lines = [
        f'\\title "{_tex_string(title)}"',
        f'\\artist "{_tex_string(artist)}"',
        f"\\tempo {bpm:.0f}",
        "\\defaultsystemslayout 4",
        "\\defaultbarnumberdisplay firstofsystem",
        "\\ts (4 4)",
        '\\track "Drums"',
        "\\instrument percussion",
        "\\clef neutral",
        "\\articulation defaults",
        "\\hidedynamics",
        "\\voice",
    ]
    for bar in range(total_bars):
        lines.append(" ".join(_bar_events(hands[bar])) + " |")
    lines.append("\\voice")
    for bar in range(total_bars):
        lines.append(" ".join(_bar_events(feet[bar])) + " |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- CLI


def main() -> None:
    ap = argparse.ArgumentParser(description="XDrumer drum MIDI -> alphaTex")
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
    dropped_auxiliary: int = built["dropped_auxiliary"]  # type: ignore[assignment]
    dropped_by_pitch: dict[int, int] = built["dropped_by_pitch"]  # type: ignore[assignment]
    collisions: int = built["collisions"]  # type: ignore[assignment]

    emitted = sum(len(bucket) for bucket in grouped.values())
    last_slot = max(grouped, default=-1)
    total_bars = max(1, last_slot // BAR_SLOTS + 1) if last_slot >= 0 else 1
    tex = to_alphatex(grouped, bpm, args.title, args.artist, total_bars)

    by_pitch: dict[int, int] = {}
    by_articulation: dict[str, int] = {}
    hands_hits = 0
    feet_hits = 0
    for bucket in grouped.values():
        for hit in bucket.values():
            by_pitch[hit.pitch] = by_pitch.get(hit.pitch, 0) + 1
            name = DRUM_ARTICULATIONS[hit.pitch]
            by_articulation[name] = by_articulation.get(name, 0) + 1
            if hit.pitch in FOOT_PITCHES:
                feet_hits += 1
            else:
                hands_hits += 1

    drum_kit = recommend_drum_kit(grouped, total_bars, bpm)
    stats = {
        "notes": emitted,
        "bars": total_bars,
        "bpm": round(bpm, 2),
        "sourceHits": len(hits),
        "droppedUnsupported": dropped,
        "droppedAuxiliary": dropped_auxiliary,
        "droppedPitches": [
            {
                "pitch": pitch,
                "label": DRUM_NAMES_ZH.get(pitch, f"GM {pitch}"),
                "hits": count,
            }
            for pitch, count in sorted(
                dropped_by_pitch.items(), key=lambda item: (-item[1], item[0])
            )
        ],
        "mergedCollisions": collisions,
        "empty": emitted == 0,
        "drumKit": drum_kit,
        "handsHits": hands_hits,
        "feetHits": feet_hits,
        "voices": 2,
        "barsPerSystem": 4,
        "composition": [
            {
                "pitch": pitch,
                "label": DRUM_NAMES_ZH.get(pitch, f"GM {pitch}"),
                "hits": count,
            }
            for pitch, count in sorted(
                by_pitch.items(), key=lambda item: (-item[1], item[0])
            )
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
            f"dropped unsupported={dropped}, auxiliary={dropped_auxiliary}, "
            f"kit={drum_kit['recommended']})"
        )
    else:
        print(tex)


if __name__ == "__main__":
    main()
