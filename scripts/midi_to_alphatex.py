#!/usr/bin/env python3
"""Convert a (mostly monophonic) bass MIDI file into alphaTex tablature.

This is a POC bridge, not the final fingerings engine:
  MIDI -> notes -> simple DP string/fret assignment -> alphaTex -> alphaTab (GP7)

Usage:
  uv run --python 3.11 --with mido python scripts/midi_to_alphatex.py \
      data/output/demo.mid -o data/output/demo.alphatex --title "Demo"
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import mido

# MIDI note numbers, low string -> high string.
TUNINGS: dict[str, list[int]] = {
    "4": [28, 33, 38, 43],          # E1 A1 D2 G2
    "5": [23, 28, 33, 38, 43],      # B0 E1 A1 D2 G2
    "6": [23, 28, 33, 38, 43, 48],  # B0 E1 A1 D2 G2 C3 (rare)
}

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# The 12 major keys the UI offers, ordered around the circle of fifths.
# (display name, pitch class, alphaTex key-signature token)
MAJOR_KEYS: list[tuple[str, int, str]] = [
    ("C", 0, "c"),
    ("G", 7, "g"),
    ("D", 2, "d"),
    ("A", 9, "a"),
    ("E", 4, "e"),
    ("B", 11, "b"),
    ("F#", 6, "f#"),
    ("C#", 1, "c#"),
    ("F", 5, "f"),
    ("Bb", 10, "bb"),
    ("Eb", 3, "eb"),
    ("Ab", 8, "ab"),
]

# Krumhansl-Schmuckler major-key profile. Used to find the *source* key of the
# transcription so that changing the key in the UI is a real transposition
# rather than an arbitrary shift from C.
_MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]


def midi_name(pitch: int) -> str:
    return f"{NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}"


def _key_by_name(name: str) -> tuple[str, int, str] | None:
    wanted = name.strip().lower().replace("♯", "#").replace("♭", "b")
    aliases = {
        "db": "c#", "c#": "c#",
        "gb": "f#", "f#": "f#",
        "a#": "bb", "bb": "bb",
        "d#": "eb", "eb": "eb",
        "g#": "ab", "ab": "ab",
    }
    wanted = aliases.get(wanted, wanted)
    for key in MAJOR_KEYS:
        if key[0].lower() == wanted or key[2] == wanted:
            return key
    return None


def _correlation(a: list[float], b: list[float]) -> float:
    mean_a = sum(a) / len(a)
    mean_b = sum(b) / len(b)
    num = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b))
    den_a = math.sqrt(sum((x - mean_a) ** 2 for x in a))
    den_b = math.sqrt(sum((y - mean_b) ** 2 for y in b))
    return num / (den_a * den_b) if den_a and den_b else 0.0


def detect_key(notes: list[Note]) -> tuple[str, int, str]:
    """Estimate the major key of the bass line (best-effort)."""
    if not notes:
        return MAJOR_KEYS[0]
    histogram = [0.0] * 12
    for note in notes:
        histogram[note.pitch % 12] += max(0.05, note.end - note.start)
    best_key = MAJOR_KEYS[0]
    best_score = -2.0
    for key in MAJOR_KEYS:
        tonic = key[1]
        profile = [_MAJOR_PROFILE[(pc - tonic) % 12] for pc in range(12)]
        score = _correlation(histogram, profile)
        if score > best_score:
            best_score = score
            best_key = key
    return best_key


def transpose_notes(notes: list[Note], semitones: int) -> list[Note]:
    if semitones == 0:
        return notes
    return [
        Note(note.start, note.end, note.pitch + semitones, note.velocity)
        for note in notes
    ]


@dataclass
class Note:
    start: float  # seconds
    end: float
    pitch: int
    velocity: int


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


def first_bpm(tempos: list[tuple[int, int]]) -> float:
    return 60_000_000 / tempos[0][1]


BASS_PROGRAMS = set(range(32, 40))  # GM acoustic/electric/fretless/slap bass


def _track_info(track) -> tuple[str, int | None, bool, list[int]]:
    name = ""
    program: int | None = None
    is_drum = False
    pitches: list[int] = []
    for msg in track:
        if msg.type == "track_name":
            name = msg.name or ""
        elif msg.type == "program_change":
            program = msg.program
        elif msg.type in ("note_on", "note_off") and getattr(msg, "channel", 0) == 9:
            is_drum = True
        if msg.type == "note_on" and msg.velocity > 0:
            pitches.append(msg.note)
    return name, program, is_drum, pitches


def select_tracks(tracks, wanted: str | None):
    """Pick the bass track even if chunked grouping named it differently.

    Priority: name contains "bass" -> GM bass program -> lowest median pitch
    among pitched, non-drum tracks -> any non-drum track -> everything.
    """
    if not wanted:
        return list(tracks)
    wanted_l = wanted.lower()
    infos = [(track, *_track_info(track)) for track in tracks]

    by_name = [track for track, name, _, _, _ in infos if wanted_l in name.lower()]
    if by_name:
        return by_name

    by_program = [
        track for track, _, program, is_drum, _ in infos
        if program in BASS_PROGRAMS and not is_drum
    ]
    if by_program:
        return by_program

    pitched = [
        (track, pitches) for track, _, _, is_drum, pitches in infos
        if not is_drum and pitches
    ]
    if pitched:
        return [min(pitched, key=lambda item: sum(item[1]) / len(item[1]))[0]]

    non_drum = [track for track, _, _, is_drum, _ in infos if not is_drum]
    return non_drum or [track for track, *_ in infos]


def parse_notes(path: Path, track_filter: str | None) -> tuple[list[Note], float]:
    mid = mido.MidiFile(path)
    tempos = tempo_map(mid)

    tracks = select_tracks(mid.tracks, track_filter)
    names = [name or "(unnamed)" for name, _, _, _ in (_track_info(t) for t in tracks)]
    print(f"selected track(s): {', '.join(names)}", file=sys.stderr)

    notes: list[Note] = []
    for track in tracks:
        active: dict[tuple[int, int], tuple[int, int]] = {}
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                key = (msg.channel, msg.note)
                if key in active:
                    start_tick, vel = active.pop(key)
                    notes.append(Note(
                        tick_to_seconds(start_tick, mid.ticks_per_beat, tempos),
                        tick_to_seconds(tick, mid.ticks_per_beat, tempos),
                        msg.note, vel,
                    ))
                active[key] = (tick, msg.velocity)
            elif msg.type in ("note_off", "note_on"):
                key = (msg.channel, msg.note)
                if key in active:
                    start_tick, vel = active.pop(key)
                    notes.append(Note(
                        tick_to_seconds(start_tick, mid.ticks_per_beat, tempos),
                        tick_to_seconds(tick, mid.ticks_per_beat, tempos),
                        msg.note, vel,
                    ))
        for (_, pitch), (start_tick, vel) in active.items():
            notes.append(Note(
                tick_to_seconds(start_tick, mid.ticks_per_beat, tempos),
                tick_to_seconds(tick, mid.ticks_per_beat, tempos),
                pitch, vel,
            ))

    notes = [n for n in notes if n.end > n.start and 20 <= n.pitch <= 72]
    notes.sort(key=lambda n: (n.start, n.pitch))

    # Keep the lowest note when several notes start together (bass root).
    merged: list[Note] = []
    for n in notes:
        if merged and abs(n.start - merged[-1].start) < 0.03:
            if n.pitch < merged[-1].pitch:
                merged[-1] = n
        else:
            merged.append(n)

    # Force monophonic: a new note cuts the previous one.
    for prev, nxt in zip(merged, merged[1:]):
        if prev.end > nxt.start:
            prev.end = nxt.start
    merged = [n for n in merged if n.end > n.start]

    return merged, first_bpm(tempos)


def assign_fret(notes: list[Note], tuning: list[int], max_fret: int = 24) -> list[tuple[int, int]]:
    """Simple DP: choose (string, fret) with low fret and little hand movement."""
    candidates: list[list[tuple[int, int, int]]] = []
    for n in notes:
        opts = []
        for idx, open_pitch in enumerate(tuning):
            fret = n.pitch - open_pitch
            if 0 <= fret <= max_fret:
                string = len(tuning) - idx  # alphaTex string 1 = highest
                opts.append((string, fret, idx))
        if not opts:
            # Out of range: put it on the closest string, clamped.
            idx = min(range(len(tuning)), key=lambda i: abs(n.pitch - tuning[i]))
            string = len(tuning) - idx
            opts = [(string, max(0, min(max_fret, n.pitch - tuning[idx])), idx)]
        candidates.append(opts)

    # dp[i][c] = (cost, previous candidate index)
    dp: list[list[tuple[float, int]]] = []
    for i, opts in enumerate(candidates):
        row: list[tuple[float, int]] = []
        for si, (string, fret, idx) in enumerate(opts):
            base = fret * 0.08 + (0.05 if fret == 0 else 0.0)
            if i == 0:
                row.append((base, -1))
                continue
            best_cost = math.inf
            best_prev = 0
            for pi, (pstring, pfret, pidx) in enumerate(candidates[i - 1]):
                cost = dp[i - 1][pi][0] + base
                cost += abs(fret - pfret) * 0.5
                if string != pstring:
                    cost += 0.25
                if idx != pidx:
                    cost += 0.05
                if cost < best_cost:
                    best_cost, best_prev = cost, pi
            row.append((best_cost, best_prev))
        dp.append(row)

    # Backtrack.
    choice = min(range(len(candidates[-1])), key=lambda c: dp[-1][c][0])
    result: list[tuple[int, int]] = []
    for i in range(len(candidates) - 1, -1, -1):
        string, fret, _ = candidates[i][choice]
        result.append((string, fret))
        choice = dp[i][choice][1]
    result.reverse()
    return result


def tex_duration(n16: int) -> int | None:
    """Map a length in sixteenths to an alphaTex duration, or None."""
    return {16: 1, 8: 2, 4: 4, 2: 8, 1: 16}.get(n16)


def split_powers(n16: int) -> list[int]:
    """Split a length in sixteenths into descending powers of two."""
    out = []
    while n16 > 0:
        p = 1 << (n16.bit_length() - 1)
        out.append(p)
        n16 -= p
    return out


def emit_note(fret: int, string: int, n16: int) -> list[str]:
    chunks = split_powers(n16)
    if not chunks:
        return []
    parts = [f"{fret}.{string}.{tex_duration(chunks[0])}"]
    for c in chunks[1:]:
        # alphaTex ties: "-.<string>.<duration>" (the fret is implied by the
        # previous note on the same string). "-.<fret>.<string>..." is parsed
        # as an articulation and fails.
        parts.append(f"-.{string}.{tex_duration(c)}")
    return parts


def emit_rest(n16: int) -> list[str]:
    return [f"r.{tex_duration(c)}" for c in split_powers(n16)]


def to_alphatex(notes: list[Note], frets: list[tuple[int, int]], tuning: list[int],
                bpm: float, title: str, artist: str, key_token: str) -> str:
    high_to_low = list(reversed(tuning))
    lines = [
        f'\\title "{title}"',
        f'\\artist "{artist}"',
        f"\\tempo {bpm:.0f}",
        "\\ts (4 4)",
        # Natural-major key signature. alphaTex's \ks takes a single token that
        # encodes both the tonic and the mode ("d" == D major, "bb" == Bb major).
        # The score is transposed so the accidentals match the sounding notes.
        f"\\ks {key_token}",
        f"\\tuning ({' '.join(midi_name(p) for p in high_to_low)})",
        '\\track ("Bass" "Bass") { instrument electricbassfinger }',
        # Bass parts belong on the bass (F) clef. alphaTab inherits the clef
        # for all following bars, so one directive is enough.
        "\\clef bass",
    ]

    # Quantize to a 16th grid. 1 beat = 4 sixteenths.
    qnotes = []
    for n, (string, fret) in zip(notes, frets):
        start = round(n.start * bpm / 60 * 4) / 4
        end = round(n.end * bpm / 60 * 4) / 4
        if end <= start:
            end = start + 0.25
        qnotes.append((start, end, string, fret))

    if not qnotes:
        return "\n".join(lines) + "\n"

    last_beat = max(e for _, e, _, _ in qnotes)
    total_bars = max(1, math.ceil(last_beat / 4))
    bar = 0
    i = 0
    while bar < total_bars:
        bar_start = bar * 4
        bar_end = bar_start + 4
        cursor = bar_start
        tokens: list[str] = []

        while i < len(qnotes):
            start, end, string, fret = qnotes[i]
            if start >= bar_end:
                break
            if end <= bar_start:
                i += 1
                continue
            s = max(start, bar_start)
            e = min(end, bar_end)
            if s > cursor:
                tokens += emit_rest(round((s - cursor) * 4))
                cursor = s
            length = max(1, round((e - cursor) * 4))
            tokens += emit_note(fret, string, length)
            cursor = e
            if end <= bar_end:
                i += 1
            else:
                # Continue the same note in the next bar as a fresh attack.
                qnotes[i] = (bar_end, end, string, fret)
                break

        if cursor < bar_end:
            tokens += emit_rest(round((bar_end - cursor) * 4))
        lines.append(" ".join(tokens) + " |")
        bar += 1

    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("midi", type=Path)
    ap.add_argument("-o", "--output", type=Path, default=None)
    ap.add_argument("--title", default="Untitled")
    ap.add_argument("--artist", default="Unknown")
    ap.add_argument("--tuning", default="4", choices=sorted(TUNINGS))
    ap.add_argument("--track", default="bass", help="track name filter, empty = all")
    ap.add_argument("--bpm", type=float, default=None, help="override detected tempo")
    ap.add_argument(
        "--key",
        default=None,
        help="target major key (C, G, D, A, E, B, F#, C#, F, Bb, Eb, Ab); "
        "omit to keep the detected original key",
    )
    args = ap.parse_args()

    notes, bpm = parse_notes(args.midi, args.track or None)
    if args.bpm:
        bpm = args.bpm

    source_key = detect_key(notes)
    target_key = _key_by_name(args.key) if args.key else source_key
    if target_key is None:
        raise SystemExit(f"unknown major key: {args.key!r}")

    delta = (target_key[1] - source_key[1]) % 12
    if delta > 6:
        delta -= 12
    notes = transpose_notes(notes, delta)
    print(
        f"key: {source_key[0]} major -> {target_key[0]} major "
        f"({delta:+d} semitones)",
        file=sys.stderr,
    )

    tuning = TUNINGS[args.tuning]
    frets = assign_fret(notes, tuning)
    tex = to_alphatex(
        notes, frets, tuning, bpm, args.title, args.artist, target_key[2]
    )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(tex, encoding="utf-8")
        print(
            f"wrote {args.output} ({len(notes)} notes, {bpm:.1f} BPM, "
            f"{target_key[0]} major)"
        )
    else:
        print(tex)


if __name__ == "__main__":
    main()