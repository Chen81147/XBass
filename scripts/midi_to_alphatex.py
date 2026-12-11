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
import bisect
import json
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

# Natural major and minor keys the UI offers.
# (display root, pitch class, alphaTex key-signature token, mode)
MAJOR_KEYS: list[tuple[str, int, str, str]] = [
    ("C", 0, "cmajor", "major"),
    ("G", 7, "gmajor", "major"),
    ("D", 2, "dmajor", "major"),
    ("A", 9, "amajor", "major"),
    ("E", 4, "emajor", "major"),
    ("B", 11, "bmajor", "major"),
    ("F#", 6, "f#major", "major"),
    ("C#", 1, "c#major", "major"),
    ("F", 5, "fmajor", "major"),
    ("Bb", 10, "bbmajor", "major"),
    ("Eb", 3, "ebmajor", "major"),
    ("Ab", 8, "abmajor", "major"),
]

MINOR_KEYS: list[tuple[str, int, str, str]] = [
    ("A", 9, "aminor", "minor"),
    ("E", 4, "eminor", "minor"),
    ("B", 11, "bminor", "minor"),
    ("F#", 6, "f#minor", "minor"),
    ("C#", 1, "c#minor", "minor"),
    ("G#", 8, "g#minor", "minor"),
    ("Eb", 3, "ebminor", "minor"),
    ("Bb", 10, "bbminor", "minor"),
    ("D", 2, "dminor", "minor"),
    ("G", 7, "gminor", "minor"),
    ("C", 0, "cminor", "minor"),
    ("F", 5, "fminor", "minor"),
]

KEY_OPTIONS = MAJOR_KEYS + MINOR_KEYS

# Krumhansl-Schmuckler key profiles. The same note histogram is correlated with
# all 24 rotations so the detected key can be major or minor.
_MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MINOR_PROFILE = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def midi_name(pitch: int) -> str:
    return f"{NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}"


def _key_by_name(name: str) -> tuple[str, int, str, str] | None:
    raw = name.strip().replace("♯", "#").replace("♭", "b")
    low = raw.lower().replace(" ", "")
    minor = False
    if low.endswith("小调"):
        minor = True
        low = low[:-2]
    elif low.endswith("minor"):
        minor = True
        low = low[:-5]
    elif low.endswith("major"):
        low = low[:-5]
    elif low.endswith("m") and len(low) > 1:
        # Bare "am" / "f#m" means minor; no major root ends with "m".
        minor = True
        low = low[:-1]

    aliases = (
        {"db": "c#", "gb": "f#", "a#": "bb", "d#": "eb", "ab": "g#"}
        if minor
        else {"db": "c#", "gb": "f#", "a#": "bb", "d#": "eb", "g#": "ab"}
    )
    low = aliases.get(low, low)
    suffix = "minor" if minor else "major"
    for key in MINOR_KEYS if minor else MAJOR_KEYS:
        if key[0].lower() == low or key[2] == low + suffix:
            return key
    return None


def _correlation(a: list[float], b: list[float]) -> float:
    mean_a = sum(a) / len(a)
    mean_b = sum(b) / len(b)
    num = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b))
    den_a = math.sqrt(sum((x - mean_a) ** 2 for x in a))
    den_b = math.sqrt(sum((y - mean_b) ** 2 for y in b))
    return num / (den_a * den_b) if den_a and den_b else 0.0


def detect_key(notes: list[Note]) -> tuple[str, int, str, str]:
    """Estimate the major or minor key of the bass line (best-effort)."""
    if not notes:
        return MAJOR_KEYS[0]
    histogram = [0.0] * 12
    for note in notes:
        histogram[note.pitch % 12] += max(0.05, note.end - note.start)
    best_key = MAJOR_KEYS[0]
    best_score = -2.0
    for key in KEY_OPTIONS:
        tonic = key[1]
        source = _MINOR_PROFILE if key[3] == "minor" else _MAJOR_PROFILE
        profile = [source[(pc - tonic) % 12] for pc in range(12)]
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


def drop_out_of_range(
    notes: list[Note], tuning: list[int], max_fret: int = 24
) -> tuple[list[Note], int]:
    """Discard notes that no string can play.

    Bleed from guitars/keys often survives transcription as very high or very
    low notes. Clamping them to fret 0/24 writes a pitch the bass cannot make,
    which is worse than dropping them: the surrounding bar still keeps its
    timing and the wrong note simply disappears.

    Returns ``(kept, dropped_count)`` so callers can report a quality signal.
    """
    low = tuning[0]
    high = tuning[-1] + max_fret
    kept = [note for note in notes if low <= note.pitch <= high]
    dropped = len(notes) - len(kept)
    if dropped:
        sample = ", ".join(midi_name(note.pitch) for note in notes if not low <= note.pitch <= high)
        print(
            f"dropped {dropped} out-of-range note(s) outside "
            f"{midi_name(low)}..{midi_name(high)}: {sample[:120]}",
            file=sys.stderr,
        )
    return kept, dropped


def assign_fret(notes: list[Note], tuning: list[int], max_fret: int = 24) -> list[tuple[int, int]]:
    """DP: choose (string, fret) with low frets, open strings and small hand moves."""
    if not notes:
        return []
    candidates: list[list[tuple[int, int, int]]] = []
    for n in notes:
        opts = []
        for idx, open_pitch in enumerate(tuning):
            fret = n.pitch - open_pitch
            if 0 <= fret <= max_fret:
                string = len(tuning) - idx  # alphaTex string 1 = highest
                opts.append((string, fret, idx))
        if not opts:
            # Defensive fallback only: callers should have removed notes outside
            # the instrument range before asking for a fingering.
            idx = min(range(len(tuning)), key=lambda i: abs(n.pitch - tuning[i]))
            string = len(tuning) - idx
            opts = [(string, max(0, min(max_fret, n.pitch - tuning[idx])), idx)]
        candidates.append(opts)

    def static_cost(fret: int) -> float:
        cost = fret * 0.06
        if fret == 0:
            cost -= 0.6          # an open string is easy and rings clearly
        elif fret <= 4:
            cost -= 0.1
        elif fret >= 12:
            cost += (fret - 11) * 0.12
        return cost

    # dp[i][c] = (cost, previous candidate index)
    dp: list[list[tuple[float, int]]] = []
    for i, opts in enumerate(candidates):
        row: list[tuple[float, int]] = []
        for si, (string, fret, idx) in enumerate(opts):
            base = static_cost(fret)
            if i == 0:
                row.append((base, -1))
                continue
            best_cost = math.inf
            best_prev = 0
            for pi, (pstring, pfret, pidx) in enumerate(candidates[i - 1]):
                shift = abs(fret - pfret)
                cost = dp[i - 1][pi][0] + base
                # Small position moves are cheap; leaps and big cross-string
                # jumps are what make a bass line hard to play.
                cost += shift * (0.3 if shift <= 4 else 0.55)
                if string != pstring:
                    cost += 0.18
                    if shift > 7:
                        cost += 0.25
                if idx != pidx:
                    cost += 0.06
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


def emit_note(fret: int, string: int, n16: int, *, tied: bool = False) -> list[str]:
    chunks = split_powers(n16)
    if not chunks:
        return []
    first = f"-.{string}.{tex_duration(chunks[0])}" if tied else f"{fret}.{string}.{tex_duration(chunks[0])}"
    parts = [first]
    for c in chunks[1:]:
        # alphaTex ties: "-.<string>.<duration>" (the fret is implied by the
        # previous note on the same string). "-.<fret>.<string>..." is parsed
        # as an articulation and fails.
        parts.append(f"-.{string}.{tex_duration(c)}")
    return parts


def emit_rest(n16: int) -> list[str]:
    return [f"r.{tex_duration(c)}" for c in split_powers(n16)]


class BeatGrid:
    """Map seconds to beat positions on a regularised beat grid.

    Beat This! timestamps follow the performance, but they can contain extra
    half-beat entries (e.g. a detected eighth note between two quarter notes).
    Interpolating through every timestamp treats those extras as full beats,
    so a handful of them can push the whole tab several bars late. We therefore
    fold detected beats onto integer beat slots first: duplicates collapse,
    missing slots are interpolated, and only then do we map seconds to beats.
    The first downbeat keeps bar lines aligned with the recording.

    ``position`` can be slightly negative for pickup notes; the emitter adds
    whole lead bars so those notes still land before the first downbeat.
    """

    def __init__(self, tempo: dict | None, notes: list[Note], bpm: float):
        tempo = tempo or {}
        self.period = float(
            tempo.get("beatPeriod") or (60.0 / bpm if bpm else 0.5)
        )
        raw_beats = [float(x) for x in (tempo.get("beats") or [])]
        raw_downbeats = [float(x) for x in (tempo.get("downbeats") or [])]
        earliest = min((note.start for note in notes), default=0.0)

        anchor = raw_downbeats[0] if raw_downbeats else (
            raw_beats[0] if raw_beats else earliest
        )
        # Bass-only files can open with a long silence, and Beat This! then
        # starts its beat list only when the bass enters. Keeping that literal
        # anchor would make bar 1 begin at the entrance and silently delete the
        # intro. Extend the detected bar grid backwards instead (same phase,
        # whole bars), so those empty measures stay in the score.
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

        # Snap each detected beat to the nearest integer beat slot. Extra
        # eighth-note beats land in a slot already taken by a real beat; keep
        # the entry closest to the ideal slot time.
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

        # Deduplication can occasionally leave a slot slightly out of order
        # when the detection drifts; drop those so interpolation stays valid.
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


def to_alphatex(
    notes: list[Note],
    frets: list[tuple[int, int]],
    tuning: list[int],
    bpm: float,
    title: str,
    artist: str,
    key_token: str,
    grid: BeatGrid,
) -> str:
    high_to_low = list(reversed(tuning))
    lines = [
        f'\\title "{_tex_string(title)}"',
        f'\\artist "{_tex_string(artist)}"',
        f"\\tempo {bpm:.0f}",
        "\\ts (4 4)",
        # alphaTex's \ks token encodes both tonic and mode, e.g. "dmajor" or
        # "aminor". The score is transposed so accidentals match the notes.
        f"\\ks {key_token}",
        f"\\tuning ({' '.join(midi_name(p) for p in high_to_low)})",
        '\\track ("Bass" "Bass") { instrument electricbassfinger }',
        # Bass parts belong on the bass (F) clef. alphaTab inherits the clef
        # for all following bars, so one directive is enough.
        "\\clef bass",
    ]

    # Quantize to the song's own beat grid and snap to a 16th note.
    qnotes: list[list[float | int | bool]] = []
    for note, (string, fret) in zip(notes, frets):
        start = round(grid.position(note.start) * 4) / 4
        end = round(grid.position(note.end) * 4) / 4
        if end <= start:
            end = start + 0.25
        qnotes.append([start, end, string, fret, False])

    if not qnotes:
        return "\n".join(lines) + "\n"

    # Pickup notes can sit before the first downbeat. Add whole lead bars so
    # every bar starts on a downbeat instead of dropping those notes.
    min_start = min(float(item[0]) for item in qnotes)
    lead = max(0, math.ceil(-min_start / 4)) * 4
    if lead:
        for item in qnotes:
            item[0] = float(item[0]) + lead
            item[1] = float(item[1]) + lead

    qnotes.sort(key=lambda item: (float(item[0]), int(item[3])))

    last_beat = max(float(item[1]) for item in qnotes)
    total_bars = max(1, math.ceil(last_beat / 4))
    bar = 0
    i = 0
    while bar < total_bars:
        bar_start = bar * 4
        bar_end = bar_start + 4
        cursor = float(bar_start)
        tokens: list[str] = []

        while i < len(qnotes):
            start, end, string, fret, tied = qnotes[i]  # type: ignore[misc]
            start = float(start)
            end = float(end)
            if start >= bar_end - 1e-6:
                break
            if end <= bar_start + 1e-6:
                i += 1
                continue
            s = max(start, cursor)
            e = min(end, float(bar_end))
            if s > cursor + 1e-6:
                gap = int(round((s - cursor) * 4))
                if gap > 0:
                    tokens += emit_rest(gap)
                    cursor += gap / 4
            length = int(round((e - cursor) * 4))
            if length <= 0:
                # Too short after snapping: borrow the next 16th if possible.
                if cursor + 0.25 <= bar_end + 1e-6:
                    length = 1
                else:
                    if end <= bar_end + 1e-6:
                        i += 1
                    break
            tokens += emit_note(int(fret), int(string), length, tied=bool(tied))
            cursor += length / 4
            if end <= bar_end + 1e-6:
                i += 1
            else:
                # Carry the note into the next bar as a tie, not a new attack.
                qnotes[i] = [float(bar_end), end, string, fret, True]
                break

        if cursor < bar_end - 1e-6:
            gap = int(round((bar_end - cursor) * 4))
            if gap > 0:
                tokens += emit_rest(gap)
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
        "--tempo-json",
        type=Path,
        default=None,
        help="Beat This! tempo.json with beat/downbeat timestamps for bar alignment",
    )
    ap.add_argument(
        "--key",
        default=None,
        help="target key id such as C, F#, Bb (major) or Am, F#m, Bbm (minor); "
        "omit to keep the detected original key",
    )
    ap.add_argument(
        "--stats-json",
        type=Path,
        default=None,
        help="write a machine-readable summary (notes, bars, key, range, dropped)",
    )
    args = ap.parse_args()

    notes, midi_bpm = parse_notes(args.midi, args.track or None)
    tempo: dict | None = None
    if args.tempo_json:
        try:
            tempo = json.loads(args.tempo_json.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"tempo-json ignored: {exc}", file=sys.stderr)
    bpm = args.bpm or (float(tempo["bpm"]) if tempo and tempo.get("bpm") else midi_bpm)

    source_key = detect_key(notes)
    target_key = _key_by_name(args.key) if args.key else source_key
    if target_key is None:
        raise SystemExit(f"unknown key: {args.key!r}")

    delta = (target_key[1] - source_key[1]) % 12
    if delta > 6:
        delta -= 12
    notes = transpose_notes(notes, delta)
    print(
        f"key: {source_key[0]} {source_key[3]} -> "
        f"{target_key[0]} {target_key[3]} ({delta:+d} semitones)",
        file=sys.stderr,
    )

    tuning = TUNINGS[args.tuning]
    # Transposition may push a note past the highest fret, and the source MIDI
    # already contains bleed above the bass register. Drop both before the DP
    # so a wrong octave never turns into a fake 24th-fret note.
    notes, dropped_notes = drop_out_of_range(notes, tuning)
    frets = assign_fret(notes, tuning)
    grid = BeatGrid(tempo, notes, bpm)
    if grid.folded or grid.filled:
        print(
            f"beat grid: folded {grid.folded} duplicate beat(s), "
            f"filled {grid.filled} gap slot(s)",
            file=sys.stderr,
        )
    tex = to_alphatex(
        notes, frets, tuning, bpm, args.title, args.artist, target_key[2], grid
    )

    if args.stats_json:
        bars = sum(1 for line in tex.splitlines() if line.rstrip().endswith("|"))
        stats = {
            "notes": len(notes),
            "bars": bars,
            "bpm": round(float(bpm), 2),
            "key": target_key[0],
            "keyMode": target_key[3],
            "keyToken": target_key[2],
            "sourceKey": source_key[0],
            "sourceKeyMode": source_key[3],
            "transposeSemitones": delta,
            "droppedNotes": dropped_notes,
            "sourceNotes": len(notes) + dropped_notes,
            "pitchLow": min((n.pitch for n in notes), default=None),
            "pitchHigh": max((n.pitch for n in notes), default=None),
            "pitchLowName": midi_name(min((n.pitch for n in notes))) if notes else None,
            "pitchHighName": midi_name(max((n.pitch for n in notes))) if notes else None,
            "tuning": args.tuning,
            "beatGrid": {"folded": grid.folded, "filled": grid.filled},
            "title": args.title,
            "artist": args.artist,
        }
        args.stats_json.parent.mkdir(parents=True, exist_ok=True)
        args.stats_json.write_text(
            json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8"
        )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(tex, encoding="utf-8")
        print(
            f"wrote {args.output} ({len(notes)} notes, {bpm:.1f} BPM, "
            f"{target_key[0]} {target_key[3]})"
        )
    else:
        print(tex)


if __name__ == "__main__":
    main()